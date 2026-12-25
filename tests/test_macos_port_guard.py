"""No test starts a browser or measures the real machine: system programs are replaced, browsers are small stand-ins in a
temporary folder. Only `Library` calls the real compiler, where there is one."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macos_port_guard as tool  # noqa: E402

PROGRAM = b"\xcf\xfa\xed\xfe\x0c\0\0\x01" + bytes(24) + b"program"
LOG = """Timestamp               Ty Process[PID:TID]
2026-01-01 10:00:00.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x1 (osascript) connectionID: 1A pid: 11 in session 0x101
2026-01-01 10:00:01.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x2 (chrome-headless-shell) connectionID: 1B pid: 12 in session 0x101
2026-01-01 10:00:02.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x3 (chrome-headless-shell.real) connectionID: 1C pid: 13 in session 0x101
2026-01-01 10:00:03.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x4 (An App (beta)) connectionID: 1D pid: 14 in session 0x101
"""


def machine(ports=1000, etime="01-00:00:00", log=LOG, compiler=True, running=""):
    def answer(argv, timeout, fine=(0,)):
        name = os.path.basename(argv[0])
        if name == "xcode-select" and not compiler:
            raise tool.Problem("no tools")
        if name == "xcrun":
            Path(argv[argv.index("-o") + 1]).write_text(" ".join(argv))
        return {"pgrep": "616\n", "ps": f"   {etime}\n", "log": log, "xcode-select": "", "xcrun": "", "lsof": running,
                "top": f"Processes: 5 total\n\nPID  #PORTS\n616  {ports}\n"}[name]
    return mock.patch.object(tool, "output", answer)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "a b"
        self.home.mkdir()
        for patch in (mock.patch.object(sys, "platform", "darwin"), machine(),
                      mock.patch.object(tool, "loads", return_value=True),
                      mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(self.home)})):
            patch.start()
            self.addCleanup(patch.stop)

    def browser(self, version=1, name="chrome-headless-shell", finished=True, content=PROGRAM):
        path = self.home / f"chromium_headless_shell-{version}" / "chrome-headless-shell-mac-arm64" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        path.chmod(0o755)
        if finished:
            (path.parents[1] / "INSTALLATION_COMPLETE").touch()
        return path

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tool.main([*argv, "--json"])
        return code, json.loads(out.getvalue())


class Guard(Case):
    def test_guard_once_and_undo_gives_the_same_file_back(self):
        path, older = self.browser(1), self.browser(2, "headless_shell")
        inode = path.stat().st_ino
        code, said = self.call("guard")
        self.assertEqual((code, len(said["changed"])), (0, 2))
        self.assertEqual(self.call("guard")[1]["changed"], [])
        self.assertTrue(path.read_bytes().startswith(b"#!/bin/sh") and os.access(path, os.X_OK))
        self.assertIn("/headless_shell.real", older.read_text())
        self.assertIn("-arch arm64 -o", path.with_name(path.name + ".quiet.dylib").read_text())
        self.assertEqual(self.call("undo")[1]["changed"], said["changed"])
        self.assertEqual((path.read_bytes(), path.stat().st_ino), (PROGRAM, inode))
        self.assertEqual([one.name for one in path.parent.iterdir()], [path.name])

    def test_unfinished_and_foreign_files_are_left_alone(self):
        loading, foreign = self.browser(1, finished=False), self.browser(2, content=b"#!/bin/sh\nexit 0\n")
        replaced = self.browser(3)
        replaced.with_name(replaced.name + ".real").write_bytes(b"something else")
        for command in ("guard", "undo"):
            code, said = self.call(command)
            self.assertEqual((code, said["changed"]), (0, []))
            self.assertEqual([one["state"] for one in said["browsers"]], ["unfinished", "other", "other"])
        self.assertEqual((loading.read_bytes(), foreign.read_bytes()[:2]), (PROGRAM, b"#!"))

    def test_a_guard_that_was_cut_short_can_be_finished(self):
        path = self.browser()
        os.link(path, path.with_name(path.name + ".real"))
        self.assertEqual(len(self.call("guard")[1]["changed"]), 1)
        self.assertEqual(len(self.call("undo")[1]["changed"]), 1)
        self.assertEqual(path.read_bytes(), PROGRAM)

    def test_undo_cleans_up_an_interrupted_guard_without_replacing_the_browser(self):
        for version in (1, 2):
            path = self.browser(version)
            inode = path.stat().st_ino
            os.link(path, tool.beside(path, tool.REAL))
            if version == 2:
                tool.beside(path, tool.QUIET).write_bytes(b"library")
            code, said = self.call("undo")
            self.assertEqual((code, said["changed"]), (0, [path.parents[1].name]))
            self.assertEqual((path.read_bytes(), path.stat().st_ino), (PROGRAM, inode))
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(self.call("undo")[1]["changed"], [])

    def test_a_symlink_to_the_browser_is_not_a_backup(self):
        path = self.browser()
        real = tool.beside(path, tool.REAL)
        real.symlink_to(path.name)
        for command in ("guard", "undo"):
            self.assertEqual(self.call(command)[1]["changed"], [])
            self.assertEqual(path.read_bytes(), PROGRAM)
            self.assertTrue(real.is_symlink())

    def test_the_script_of_another_version_is_renewed(self):
        path = self.browser()
        self.call("guard")
        path.write_text(tool.MARK + "older\n")
        self.assertEqual(len(self.call("guard")[1]["changed"]), 1)
        self.assertEqual(path.read_text(), tool.front(path.name))
        self.assertEqual(path.with_name(path.name + ".real").read_bytes(), PROGRAM)

    def test_without_a_library_it_is_guarded_partly_until_there_is_one(self):
        path = self.browser()
        for reason in (machine(compiler=False), mock.patch.object(tool, "loads", return_value=False)):
            with reason:
                for _ in range(2):
                    code, said = self.call("guard")
                    self.assertEqual((code, said["browsers"][0]["state"], len(said["partly"])), (1, "partly", 1))
                self.assertEqual(self.call("status")[0], 1)
                self.assertEqual(self.call("path")[0], 1)
                self.assertEqual(sorted(one.name for one in path.parent.iterdir()), [path.name, path.name + ".real"])
        code, said = self.call("guard")
        self.assertEqual((code, len(said["changed"]), said["browsers"][0]["state"]), (0, 1, "guarded"))

    def test_a_library_in_use_stays_when_a_new_one_cannot_be_built(self):
        path = self.browser()
        self.call("guard")
        path.write_text(tool.MARK + "older\n")
        with machine(compiler=False):
            code, said = self.call("guard")
        self.assertEqual((code, said["browsers"][0]["state"]), (3, "outdated"))
        self.assertTrue(path.with_name(path.name + ".quiet.dylib").exists())

    def test_undo_leaves_a_running_browser_alone(self):
        self.browser()
        self.call("guard")
        with machine(running="123\n"):
            code, said = self.call("undo")
        self.assertEqual((code, len(said["failed"]), said["browsers"][0]["state"]), (3, 1, "guarded"))

    def test_path_gives_the_newest_guarded_browser(self):
        self.assertEqual(self.call("path")[0], 1)
        self.browser(999)
        newest = self.browser(1000)
        self.assertEqual(self.call("path")[0], 1)
        self.call("guard")
        code, said = self.call("path")
        self.assertEqual((code, said["path"]), (0, str(newest)))

    def test_saved_browser_path_works_outside_the_install_directory(self):
        path = self.browser()
        self.call("guard")
        relative = os.path.relpath(self.home)
        for args in (("--dir", relative), ()):
            with self.subTest(args=args), mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": relative}):
                saved = Path(self.call("path", *args)[1]["path"])
                self.assertTrue(saved.is_absolute())
                self.assertTrue(saved.samefile(path))

    def test_without_the_program_nothing_is_changed_and_it_says_so(self):
        path = self.browser()
        self.call("guard")
        path.with_name(path.name + ".real").unlink()
        path.write_text(tool.MARK + "older\n")
        for command in ("guard", "undo"):
            code, said = self.call(command)
            self.assertEqual((code, said["ok"], len(said["failed"])), (3, False, 1))
            self.assertEqual(path.read_text(), tool.MARK + "older\n")

    def test_missing_original_is_not_a_working_browser(self):
        older, newest = self.browser(1), self.browser(2)
        self.call("guard")
        tool.beside(newest, tool.REAL).unlink()
        self.assertEqual(self.call("path")[1]["path"], str(older))
        for command in ("status", "guard", "undo"):
            code, said = self.call(command)
            self.assertEqual(code, 3)
            self.assertIn("install --force", said["error"] or said["failed"][0]["error"])
            self.assertNotEqual(said["browsers"][-1]["state"], "guarded")
        self.assertEqual(older.read_bytes(), PROGRAM)
        self.assertEqual(newest.read_text(), tool.front(newest.name))
        code, said = self.call("path")
        self.assertEqual(code, 3)
        self.assertIn("install --force", said["error"])

    def test_undo_never_restores_a_damaged_original_over_the_launcher(self):
        path = self.browser()
        self.call("guard")
        real = tool.beside(path, tool.REAL)
        real.write_bytes(b"")
        for command in ("undo", "guard"):
            self.assertEqual(self.call(command)[0], 3)
            self.assertEqual(path.read_text(), tool.front(path.name))
            self.assertEqual(real.read_bytes(), b"")

    def test_a_truncated_browser_header_does_not_pass_as_an_executable(self):
        path = self.browser()
        self.call("guard")
        real = tool.beside(path, tool.REAL)
        for prefix in (PROGRAM[:4], PROGRAM[:8], b"\xca\xfe\xba\xbe\0\0\0\x02"):
            real.write_bytes(prefix)
            for command in ("status", "path", "undo"):
                with self.subTest(command=command, prefix=prefix):
                    self.assertEqual(self.call(command)[0], 3)
                    self.assertEqual(path.read_text(), tool.front(path.name))
                    self.assertEqual(real.read_bytes(), prefix)
                    self.assertTrue(tool.beside(path, tool.QUIET).is_file())

    def test_an_unlaunchable_browser_is_never_selected_or_overwritten(self):
        path = self.browser()
        path.chmod(0o644)
        self.assertEqual(self.call("guard")[0], 3)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(path.read_bytes(), PROGRAM)
        path.chmod(0o755)
        self.assertEqual(self.call("guard")[0], 0)
        path.chmod(0o644)
        self.assertNotEqual(self.call("path")[0], 0)
        self.assertEqual(self.call("undo")[0], 0)
        self.assertEqual(path.read_bytes(), PROGRAM)

    def test_folder_that_is_missing_or_kept_in_projects(self):
        self.assertEqual(self.call("guard", "--dir", str(self.home / "no"))[0], 2)
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": "0"}):
            self.assertEqual(self.call("guard")[0], 2)
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(self.home / "no")}):
            self.assertEqual(self.call("guard")[0], 0)


class Script(Case):
    """The script itself, with a stand-in for sandbox-exec that says it was used."""

    def start(self, *args, nested=False, through=None, library=None):
        path = self.browser()
        fake = self.home / "sandbox"
        fake.write_text("#!/bin/sh\n" + ("exit 71\n" if nested else 'shift 2\n[ "$1" = /usr/bin/true ] || echo GUARDED\nexec "$@"\n'))
        fake.chmod(0o755)
        real = path.with_name(path.name + ".real")
        # The stand-in answers for the library: `library` says whether it can be loaded.
        real.write_text(f'#!/bin/sh\n[ -z "$MACOS_PORT_GUARD_PROBE" ] || exit {86 if library else 134}\n'
                        'printf "%s|" "$@"\nexit 7\n')
        real.chmod(0o755)
        path.write_text(tool.front(path.name, "'" + str(fake) + "'"))
        if library is not None:
            path.with_name(path.name + ".quiet.dylib").touch()
        if through:
            (self.home / through).symlink_to(os.path.relpath(path, self.home))
            path = self.home / through
        done = subprocess.run([str(path), *args], capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (7, ""))
        return done.stdout

    def test_guarded_when_the_browser_has_no_sandbox(self):
        self.assertEqual(self.start("--no-sandbox", "a  page"), "GUARDED\n--no-sandbox|a  page|")

    def test_with_the_library_no_sandbox_is_put_around_it(self):
        self.assertEqual(self.start("--no-sandbox", library=True), "--no-sandbox|")

    def test_a_library_that_cannot_be_loaded_is_not_used(self):
        self.assertEqual(self.start("--no-sandbox", library=False), "GUARDED\n--no-sandbox|")

    def test_the_browser_s_own_sandbox_is_kept(self):
        self.assertEqual(self.start("--headless", "x --no-sandbox y"), "--headless|x --no-sandbox y|")

    def test_what_follows_two_dashes_is_not_a_switch(self):
        self.assertEqual(self.start("--", "--no-sandbox"), "--|--no-sandbox|")

    def test_inside_another_sandbox_it_starts_as_before(self):
        self.assertEqual(self.start("--no-sandbox", nested=True), "--no-sandbox|")

    def test_through_a_link(self):
        self.assertEqual(self.start("--no-sandbox", through="link"), "GUARDED\n--no-sandbox|")


LOOKS = """
#include <servers/bootstrap.h>
#include <stdio.h>
#include <string.h>
extern kern_return_t bootstrap_look_up2(mach_port_t, const name_t, mach_port_t *, pid_t, uint64_t);
int main(int count, char **words) {
    mach_port_t port;
    printf("%d %d %d", bootstrap_look_up2(bootstrap_port, "com.apple.windowserver.active", &port, 0, 0) == 1102,
           bootstrap_look_up(bootstrap_port, "com.apple.windowserver.active", &port) == 1102,
           bootstrap_look_up(bootstrap_port, "com.apple.cfprefsd.agent", &port) == 0);
    for (int i = 1; i < count; i++) printf("|%s", words[i]);
}
"""


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcode-select")
                     and not subprocess.run(["xcode-select", "-p"], capture_output=True).returncode, "no compiler")
class Library(Case):
    """The real library in a small program that looks up services. A look-up alone registers nothing."""

    def test_only_the_look_up_of_windowserver_is_refused(self):
        mock.patch.stopall()
        path = self.browser()
        source = self.home / "looks.c"
        source.write_text(LOOKS)
        subprocess.run(["xcrun", "--sdk", "macosx", "clang", "-o", str(path), str(source)], check=True,
                       env={name: value for name, value in os.environ.items() if name != "SDKROOT"})
        self.assertNotIn("1", subprocess.run([str(path)], capture_output=True, text=True).stdout[:3])
        with mock.patch.dict(os.environ, {"SDKROOT": "/none"}):
            self.assertEqual(self.call("guard", "--dir", str(self.home))[0], 0)
        for command in ([str(path), "a  b"], [f"./{path.name}", "a  b"]):
            done = subprocess.run(command, capture_output=True, text=True, cwd=path.parent)
            self.assertEqual((done.stdout, done.stderr), ("1 1 1|a  b", ""))
        path.with_name(path.name + ".quiet.dylib").write_bytes(b"broken")
        self.assertIn("|a  b", subprocess.run([str(path), "a  b"], capture_output=True, text=True).stdout)
        self.assertEqual(self.call("undo", "--dir", str(self.home))[0], 0)
        self.assertEqual([one.name for one in path.parent.iterdir()], [path.name])


class Measure(Case):
    def test_invalid_options_still_give_one_json_error(self):
        for args in (("who", "--minutes", "0"), ("status", "--warn", "nope"), ("guard", "--dir"),
                     ("status", "--warn", "nan"), ("status", "--warn", "inf"), ("who", "--unknown")):
            with self.subTest(args=args):
                code, said = self.call(*args)
                self.assertEqual((code, said["ok"], said["hint"]), (2, False, None))
                self.assertIn(args[1], said["error"])

    def test_plain_usage_error_keeps_argparse_help(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            tool.main(["who", "--minutes", "0"])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("usage:", err.getvalue())
        self.assertIn("--minutes", err.getvalue())

    def test_status_and_its_exit_codes(self):
        with machine():
            code, said = self.call("status")
            self.assertEqual((code, said["ports"], said["ports_per_day"], said["days_left"]), (0, 1000, 1000, 304.8))
            self.browser()
            code, said = self.call("status")
            self.assertEqual((code, said["ok"]), (1, False))
            self.assertIn("guard", said["hint"])
            self.call("guard")
            self.assertEqual(self.call("status")[0], 0)
        with machine(ports=200000):
            self.assertEqual(self.call("status")[0], 1)
            self.assertEqual(self.call("status", "--warn", "90")[0], 0)
        with machine(etime="05:00"):
            self.assertIsNone(self.call("status")[1]["days_left"])

    def test_status_handles_missing_or_malformed_system_output(self):
        for replies, source in (([""], "pgrep"), (["616\n", "616  1000\n", ""], "ps"),
                                (["616\n", "616  1000\n", "??:??"], "ps")):
            with self.subTest(source=source, replies=replies), mock.patch.object(tool, "output", side_effect=replies):
                code, said = self.call("status")
                self.assertEqual((code, said["ok"]), (3, False))
                self.assertIn(source, said["error"])

    def test_status_compares_the_actual_share_before_rounding_for_display(self):
        with machine(ports=tool.LIMIT // 2 - 1):
            self.assertEqual(self.call("status")[0], 0)
        with machine(ports=tool.LIMIT // 2):
            self.assertEqual(self.call("status")[0], 1)
        with machine(ports=tool.LIMIT // 2 + 100):
            self.assertEqual(self.call("status", "--warn", "50.02")[0], 1)

    def test_who_counts_by_name(self):
        with machine():
            code, said = self.call("who")
        self.assertEqual((code, said["total"]), (0, 4))
        self.assertEqual([(one["name"], one["count"]) for one in said["programs"]],
                         [("chrome-headless-shell", 2), ("osascript", 1), ("An App (beta)", 1)])

    def test_who_only_removes_the_guard_suffix_from_browser_names(self):
        with machine(log=LOG.replace("An App (beta)", "osascript.real")):
            code, said = self.call("who")
        self.assertEqual(code, 0)
        self.assertEqual({row["name"]: row["count"] for row in said["programs"]},
                         {"chrome-headless-shell": 2, "osascript": 1, "osascript.real": 1})

    def test_who_distinguishes_an_empty_log_from_unreadable_registrations(self):
        header = LOG.splitlines()[0] + "\n"
        with machine(log=header):
            self.assertEqual(self.call("who")[1]["total"], 0)
        for prefix in (header, LOG):
            with self.subTest(prefix=prefix), machine(log=prefix + "WindowServer: Process creation: <private>\n"):
                code, said = self.call("who")
                self.assertEqual(code, 3)
                self.assertIn("Process creation", said["error"])

    def test_a_log_that_cannot_be_read_is_not_zero_registrations(self):
        with machine(log=""):
            code, said = self.call("who")
        self.assertEqual((code, said["ok"]), (3, False))

    def test_elapsed_time(self):
        self.assertEqual([tool.seconds(one) for one in ("00:09", "02:01:00", "03-22:49:55")], [9, 7260, 341395])


class Run(Case):
    def start(self, *command, nested=False):
        with mock.patch.object(tool.os, "execv") as become, contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(tool, "state", return_value="open"), \
                mock.patch.object(tool.subprocess, "run", return_value=mock.Mock(returncode=71 if nested else 0)), \
                mock.patch.object(tool.shutil, "which", lambda name: "/bin/" + name if name != "none" else None):
            become.side_effect = SystemExit
            try:
                return tool.main(["run", "--", *command])
            except SystemExit:
                return become.call_args[0][0]

    def test_what_is_guarded(self):
        self.assertEqual(self.start("osascript", "--json"), tool.SANDBOX)
        self.assertEqual(self.start("chrome-headless-shell", "--no-sandbox"), tool.SANDBOX)
        self.assertEqual(self.start("chrome-headless-shell"), "/bin/chrome-headless-shell")
        self.assertEqual(self.start("Google Chrome", "--headless", "--no-sandbox"), "/bin/Google Chrome")
        self.assertEqual(self.start("osascript", nested=True), "/bin/osascript")

    def test_a_guarded_browser_starts_as_it_is(self):
        path = self.browser()
        self.call("guard")
        with mock.patch.object(tool.shutil, "which", return_value=str(path)), \
                mock.patch.object(tool.os, "execv", side_effect=SystemExit) as become:
            self.assertRaises(SystemExit, tool.main, ["run", "--", "chrome-headless-shell"])
        self.assertEqual(become.call_args[0], (str(path), ["chrome-headless-shell"]))

    def test_run_only_reads_browser_switches_before_the_separator(self):
        self.assertEqual(self.start("chrome-headless-shell", "--", "--no-sandbox"), "/bin/chrome-headless-shell")
        self.assertEqual(self.start("chrome-headless-shell", "--no-sandbox", "--", "page"), tool.SANDBOX)

    def test_run_bounds_the_sandbox_probe_without_starting_the_command_on_timeout(self):
        err = io.StringIO()
        with mock.patch.object(tool.subprocess, "run", side_effect=subprocess.TimeoutExpired(tool.SANDBOX, 10)) as probe, \
                mock.patch.object(tool.os, "execv") as become, contextlib.redirect_stderr(err):
            self.assertEqual(tool.main(["run", "--", "/usr/bin/true"]), 3)
        self.assertGreater(probe.call_args.kwargs["timeout"], 0)
        self.assertIn("sandbox-exec", err.getvalue())
        become.assert_not_called()

    def test_wrong_use(self):
        self.assertEqual((self.start(), self.start("none")), (2, 127))


if __name__ == "__main__":
    unittest.main()
