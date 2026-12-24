"""No test asks the real machine: system programs are replaced, browsers are small scripts in a temporary folder."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macos_port_guard as tool  # noqa: E402

PROGRAM = b"\xcf\xfa\xed\xfe program"
LOG = """Timestamp               Ty Process[PID:TID]
2026-01-01 10:00:00.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x1 (osascript) connectionID: 1A pid: 11 in session 0x101
2026-01-01 10:00:01.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x2 (chrome-headless-shell) connectionID: 1B pid: 12 in session 0x101
2026-01-01 10:00:02.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x3 (chrome-headless-shell.real) connectionID: 1C pid: 13 in session 0x101
2026-01-01 10:00:03.000 Df WindowServer[1:2] [x] 1[CreateApplication]: Process creation: 0x0-0x4 (An App (beta)) connectionID: 1D pid: 14 in session 0x101
"""


def machine(ports=1000, etime="01-00:00:00", log=LOG):
    def answer(argv, timeout):
        return {"pgrep": "616\n", "ps": f"   {etime}\n", "log": log,
                "top": f"Processes: 5 total\n\nPID  #PORTS\n616  {ports}\n"}[os.path.basename(argv[0])]
    return mock.patch.object(tool, "output", answer)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "a b"
        self.home.mkdir()
        for patch in (mock.patch.object(sys, "platform", "darwin"),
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

    def test_the_script_of_another_version_is_renewed(self):
        path = self.browser()
        self.call("guard")
        path.write_text(tool.MARK + "older\n")
        self.assertEqual(len(self.call("guard")[1]["changed"]), 1)
        self.assertEqual(path.read_text(), tool.front(path.name))
        self.assertEqual(path.with_name(path.name + ".real").read_bytes(), PROGRAM)

    def test_undo_without_the_program_changes_nothing_and_says_so(self):
        path = self.browser()
        self.call("guard")
        path.with_name(path.name + ".real").unlink()
        code, said = self.call("undo")
        self.assertEqual((code, said["ok"], len(said["failed"])), (3, False, 1))
        self.assertTrue(path.exists())

    def test_folder_that_is_missing_or_kept_in_projects(self):
        self.assertEqual(self.call("guard", "--dir", str(self.home / "no"))[0], 2)
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": "0"}):
            self.assertEqual(self.call("guard")[0], 2)
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(self.home / "no")}):
            self.assertEqual(self.call("guard")[0], 0)


class Script(Case):
    """The script itself, with a stand-in for sandbox-exec that says it was used."""

    def start(self, *args, nested=False, through=None):
        path = self.browser()
        fake = self.home / "sandbox"
        fake.write_text("#!/bin/sh\n" + ("exit 71\n" if nested else 'shift 2\n[ "$1" = /usr/bin/true ] || echo GUARDED\nexec "$@"\n'))
        fake.chmod(0o755)
        real = path.with_name(path.name + ".real")
        real.write_text('#!/bin/sh\nprintf "%s|" "$@"\nexit 7\n')
        real.chmod(0o755)
        path.write_text(tool.front(path.name, "'" + str(fake) + "'"))
        if through:
            (self.home / through).symlink_to(os.path.relpath(path, self.home))
            path = self.home / through
        done = subprocess.run([str(path), *args], capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (7, ""))
        return done.stdout

    def test_guarded_when_the_browser_has_no_sandbox(self):
        self.assertEqual(self.start("--no-sandbox", "a  page"), "GUARDED\n--no-sandbox|a  page|")

    def test_the_browser_s_own_sandbox_is_kept(self):
        self.assertEqual(self.start("--headless", "x --no-sandbox y"), "--headless|x --no-sandbox y|")

    def test_what_follows_two_dashes_is_not_a_switch(self):
        self.assertEqual(self.start("--", "--no-sandbox"), "--|--no-sandbox|")

    def test_inside_another_sandbox_it_starts_as_before(self):
        self.assertEqual(self.start("--no-sandbox", nested=True), "--no-sandbox|")

    def test_through_a_link(self):
        self.assertEqual(self.start("--no-sandbox", through="link"), "GUARDED\n--no-sandbox|")


class Measure(Case):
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

    def test_who_counts_by_name(self):
        with machine():
            code, said = self.call("who")
        self.assertEqual((code, said["total"]), (0, 4))
        self.assertEqual([(one["name"], one["count"]) for one in said["programs"]],
                         [("chrome-headless-shell", 2), ("osascript", 1), ("An App (beta)", 1)])

    def test_a_log_that_cannot_be_read_is_not_zero_registrations(self):
        with machine(log=""):
            code, said = self.call("who")
        self.assertEqual((code, said["ok"]), (3, False))

    def test_elapsed_time(self):
        self.assertEqual([tool.seconds(one) for one in ("00:09", "02:01:00", "03-22:49:55")], [9, 7260, 341395])


class Run(Case):
    def start(self, *command, nested=False):
        with mock.patch.object(tool.os, "execv") as become, contextlib.redirect_stderr(io.StringIO()), \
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

    def test_wrong_use(self):
        self.assertEqual((self.start(), self.start("none")), (2, 127))


if __name__ == "__main__":
    unittest.main()
