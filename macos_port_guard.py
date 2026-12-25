#!/usr/bin/env python3
"""Keep AI agents from using up the ports of macOS's WindowServer.

WindowServer can keep a Mach port for each short program that registered with it. Near 305,834 ports the kernel ends
WindowServer, and the login session with every open app goes with it. This tool shows how far along a Mac is and who
registers, and starts headless browsers (or any other program without a window) so that they cannot register."""
import argparse
import collections
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

__version__ = "0.2.0"
PROG = "macos-port-guard"

# "Num of ports allocated 305834", kernel message quoted in github.com/bessarabov/mac2mqtt/issues/23 (macOS 27.2.1)
LIMIT = 305834
WARN_PERCENT = 50

OK, ATTENTION, USAGE, FAILED = 0, 1, 2, 3

NAMES = ("chrome-headless-shell", "headless_shell")  # Playwright's present name and its older one
NEEDS_GUARD = ("open", "partly", "outdated", "interrupted")
REAL = ".real"
QUIET = ".quiet.dylib"
MARK = "#!/bin/sh\n# macos-port-guard: "
MACH_O = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
CPUS = {b"\x07\0\0\x01": "x86_64", b"\x0c\0\0\x01": "arm64"}

# Loaded into the browser and its children, this library answers "no such service" to one question and changes nothing
# else. No sandbox is needed for that, so Chrome's own stays as it is.
LIBRARY = """\
#include <servers/bootstrap.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <uuid/uuid.h>

extern kern_return_t bootstrap_look_up2(mach_port_t, const name_t, mach_port_t *, pid_t, uint64_t);
extern kern_return_t bootstrap_look_up3(mach_port_t, const name_t, mach_port_t *, pid_t, const uuid_t, uint64_t);

static int refused(const char *name, mach_port_t *port) {
    if (!name || strncmp(name, "com.apple.windowserver", 22)) return 0;
    if (port) *port = MACH_PORT_NULL;
    return 1;
}

static kern_return_t look_up(mach_port_t from, const name_t name, mach_port_t *port) {
    return refused(name, port) ? BOOTSTRAP_UNKNOWN_SERVICE : bootstrap_look_up(from, name, port);
}

static kern_return_t look_up2(mach_port_t from, const name_t name, mach_port_t *port, pid_t pid, uint64_t flags) {
    return refused(name, port) ? BOOTSTRAP_UNKNOWN_SERVICE : bootstrap_look_up2(from, name, port, pid, flags);
}

static kern_return_t look_up3(mach_port_t from, const name_t name, mach_port_t *port, pid_t pid, const uuid_t instance,
                              uint64_t flags) {
    return refused(name, port) ? BOOTSTRAP_UNKNOWN_SERVICE
                               : bootstrap_look_up3(from, name, port, pid, instance, flags);
}

__attribute__((used, section("__DATA,__interpose"))) static struct { const void *ours, *theirs; } swap[] = {
    {(const void *)look_up, (const void *)bootstrap_look_up},
    {(const void *)look_up2, (const void *)bootstrap_look_up2},
    {(const void *)look_up3, (const void *)bootstrap_look_up3},
};

/* Asked before each start: can this browser load the library? The answer comes before the browser's own code runs. */
__attribute__((constructor)) static void answer(void) {
    if (getenv("MACOS_PORT_GUARD_PROBE")) _exit(86);
}
"""
LOADED = 86

# Where the library cannot be built or loaded, and for programs of macOS itself, which load no foreign library.
SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = '(version 1)(allow default)(deny mach-lookup (global-name-prefix "com.apple.windowserver"))'

FRONT = MARK + """this headless browser starts without access to WindowServer.
# To take this away: macos-port-guard undo (or move @NAME@.real back to @NAME@)
# Library: @HASH@
self=$0
while [ -L "$self" ]; do
    link=$(readlink "$self")
    case $link in
    /*) self=$link ;;
    *) self=$(dirname "$self")/$link ;;
    esac
done
case $self in
/*) ;;
*) self=$PWD/$self ;;
esac
real=$(dirname "$self")/@NAME@.real
quiet=$(dirname "$self")/@NAME@.quiet.dylib
if [ -r "$quiet" ]; then
    # A library that cannot be loaded would end the browser, so ask first. The library itself answers, not the browser.
    (MACOS_PORT_GUARD_PROBE=1 DYLD_INSERT_LIBRARIES="$quiet" "$real" --version) </dev/null >/dev/null 2>&1
    if [ $? -eq @LOADED@ ]; then
        export DYLD_INSERT_LIBRARIES="$quiet"
        exec "$real" "$@"
    fi
fi
# No library: sandbox-exec does the same, but only for a browser without a sandbox of its own, and not inside another.
profile='@PROFILE@'
for arg in "$@"; do
    case $arg in
    --) break ;;
    --no-sandbox)
        if @SANDBOX@ -p "$profile" /usr/bin/true 2>/dev/null; then
            exec @SANDBOX@ -p "$profile" "$real" "$@"
        fi
        break
        ;;
    esac
done
exec "$real" "$@"
"""

CREATION = re.compile(r"Process creation: \S+ \((.*)\) connectionID: \S+ pid: \d+")
CHROMIUM = re.compile(r"chrom|headless_shell|edge|brave|vivaldi|opera", re.I)
ADVICE = (
    (re.compile(r"^(chrome-headless-shell|headless_shell)$"),
     f"run `{PROG} guard`; it knows only Playwright's folder: reuse one browser from elsewhere"),
    (re.compile(r"^osascript$"),
     f"do not poll with it: send many events from one process, or try `{PROG} run -- osascript ...`"),
    (re.compile(r"chrom|edge|brave", re.I), "reuse one running browser instead of starting one for each page; "
     f"Playwright's MCP server can use a guarded one: --executable-path \"$({PROG} path)\""),
)


class Problem(Exception):
    def __init__(self, message, code=FAILED):
        super().__init__(message)
        self.code = code


def output(argv, timeout, fine=(0,)):
    """What a system program prints. Tests replace this function, so they never ask the real machine."""
    env = {**os.environ, "LC_ALL": "C"}
    env.pop("SDKROOT", None)  # may name an SDK that is gone; xcrun finds the present one
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Problem(f"{argv[0]} did not answer: {error}")
    if done.returncode not in fine:
        said = done.stderr.decode("utf-8", "replace").strip()
        raise Problem(f"{argv[0]} ended with {done.returncode}: {said[:300]}")
    return done.stdout.decode("utf-8", "replace")


# ---- measuring

def seconds(etime):
    """`ps` writes elapsed time as [[days-]hours:]minutes:seconds."""
    if not re.fullmatch(r"(?:(?:\d+-)?\d+:)?\d+:[0-5]\d", etime.strip()):
        raise Problem("ps did not show a valid elapsed time for WindowServer")
    days, _, clock = etime.strip().rpartition("-")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return int(days or 0) * 86400 + total


def window_server():
    pids = output(["/usr/bin/pgrep", "-x", "WindowServer"], 10, fine=(0, 1)).split()
    if not pids or not pids[0].isdecimal():
        raise Problem("pgrep did not find a WindowServer process")
    pid = pids[0]
    table = output(["/usr/bin/top", "-l", "1", "-pid", pid, "-stats", "pid,ports"], 30)
    row = re.search(rf"^{pid}\s+(\d+)", table, re.M)
    if not row:
        raise Problem("top did not show WindowServer's ports")
    ports, up = int(row.group(1)), seconds(output(["/bin/ps", "-o", "etime=", "-p", pid], 10))
    found = {"ports": ports, "limit": LIMIT, "percent": round(100 * ports / LIMIT, 1),
             "uptime_hours": round(up / 3600, 1), "ports_per_day": None, "days_left": None}
    if up >= 3600 and ports:
        found["ports_per_day"] = round(ports * 86400 / up)
        found["days_left"] = round(max(LIMIT - ports, 0) * up / ports / 86400, 1)
    return found


def registrations(minutes):
    text = output(["/usr/bin/log", "show", "--last", f"{minutes}m", "--style", "compact", "--predicate",
                   'process == "WindowServer" AND eventMessage CONTAINS "Process creation"'], 300)
    if not text.startswith("Timestamp"):  # an empty answer is not the same as "nobody registered"
        raise Problem("the system log gave no table; can this account read it?")
    names: collections.Counter[str] = collections.Counter()
    for line in text.splitlines():
        if "Process creation:" not in line:
            continue
        match = CREATION.search(line)
        if not match:
            raise Problem("could not read a Process creation entry; the system log may be redacted or have changed")
        name = match.group(1)
        original = name.removesuffix(REAL)
        names[original if original in NAMES else name] += 1
    return names


# ---- Playwright's headless browsers

def browsers_home(given):
    if given:
        home = Path(given).expanduser()
        if not home.is_dir():
            raise Problem(f"no such folder: {home}", USAGE)
        return home.absolute()
    path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if path == "0":
        raise Problem("PLAYWRIGHT_BROWSERS_PATH=0 keeps the browsers in each project: "
                      "give --dir <project>/node_modules/playwright-core/.local-browsers", USAGE)
    return Path(path).expanduser().absolute() if path else Path.home() / "Library/Caches/ms-playwright"


def beside(path, ending):
    return path.with_name(path.name + ending)


def front(name, sandbox=SANDBOX):
    """The hash makes the script of another library `outdated`, so that `guard` builds the library anew."""
    text = FRONT.replace("@HASH@", hashlib.sha256(LIBRARY.encode()).hexdigest()[:16]).replace("@LOADED@", str(LOADED))
    return text.replace("@NAME@", name).replace("@PROFILE@", PROFILE).replace("@SANDBOX@", sandbox)


def programs(home):
    return [path for name in NAMES for path in sorted(home.glob(f"chromium_headless_shell-*/*/{name}"))
            if path.is_file() and not path.is_symlink()]


def check_original(real, head=None):
    """Reject missing files and short headers without launching a browser."""
    if real.is_file() and not real.is_symlink() and os.access(real, os.X_OK):
        if head is None:
            with real.open("rb") as program:
                head = program.read(32)
        # Even a single mach_header_64 needs 32 bytes. Universal binaries also contain a slice table.
        if len(head) >= 32 and head.startswith(MACH_O):
            return
    raise OSError(f"{real.name} is missing, damaged or not executable; "
                  "`npx playwright install --force` brings the browser back")


def state(path):
    """guarded, partly (without the library: only starts with --no-sandbox), outdated (our script of another version),
    open, interrupted (guard made a hard link only), unfinished (still downloading), or other (not ours)."""
    with path.open("rb") as program:
        head = program.read(8192)
    if head.startswith(MARK.encode()):
        check_original(beside(path, REAL))
        if head != front(path.name).encode() or not os.access(path, os.X_OK):
            return "outdated"
        return "guarded" if beside(path, QUIET).is_file() else "partly"
    if not head.startswith(MACH_O):
        return "other"
    real = beside(path, REAL)
    if real.is_symlink() or (real.exists() and not real.samefile(path)):
        return "other"
    if not (path.parents[1] / "INSTALLATION_COMPLETE").is_file():
        return "unfinished"
    check_original(path, head)
    return "interrupted" if real.exists() else "open"


def browsers(home):
    found = []
    for path in programs(home):
        one = {"browser": path.parents[1].name, "path": str(path)}
        try:
            one["state"] = state(path)
        except OSError as error:
            one.update(state="broken", error=str(error))
        found.append(one)
    return found


@contextlib.contextmanager
def alone(home):
    """Two agents may call this at the same time."""
    handle = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


@contextlib.contextmanager
def new_file(path):
    """A file that takes its place in one step, when it is complete, or not at all."""
    handle, new = tempfile.mkstemp(prefix=f".{PROG}-", dir=path.parent)
    os.close(handle)
    try:
        yield Path(new)
        os.replace(new, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(new)
        raise


def loads(real, library):
    """Whether this browser takes the library in. No browser starts: the library answers and ends the process."""
    env = {**os.environ, "MACOS_PORT_GUARD_PROBE": "1", "DYLD_INSERT_LIBRARIES": str(library)}
    try:
        return subprocess.run([str(real), "--version"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=60).returncode == LOADED
    except (OSError, subprocess.TimeoutExpired):
        return False


def put_library(path):
    real = beside(path, REAL)
    with real.open("rb") as program:
        cpu = CPUS.get(program.read(8)[4:])
    try:
        output(["/usr/bin/xcode-select", "-p"], 30)  # without the tools, xcrun would open a window that offers them
    except Problem:
        raise Problem("no compiler: install Apple's command line tools (`xcode-select --install`)")
    with tempfile.TemporaryDirectory(prefix=f"{PROG}-") as folder, new_file(beside(path, QUIET)) as new:
        source = Path(folder) / "quiet.c"
        source.write_text(LIBRARY, encoding="utf-8")
        output(["/usr/bin/xcrun", "--sdk", "macosx", "clang", "-Os", "-dynamiclib", "-mmacosx-version-min=11.0",
                *[word for one in ([cpu] if cpu else CPUS.values()) for word in ("-arch", one)],
                "-o", str(new), str(source)], 300)
        if not loads(real, new):
            raise Problem("this browser does not load the library")


def put_front(path):
    """At every moment there is a program at `path`: it gets a second name first, then the script replaces the first.
    Gives the reason if the browser is guarded only partly."""
    real, why = beside(path, REAL), None
    if not real.exists():
        if state(path) != "open":
            raise OSError(f"{path.name} changed during guard")
        os.link(path, real)
    try:
        put_library(path)
    except Problem as problem:
        if beside(path, QUIET).exists():  # an earlier one is in use: leave everything as it is
            raise
        why = str(problem)
    if state(path) != "partly":
        with new_file(path) as new:
            new.write_text(front(path.name), encoding="utf-8")
            new.chmod(stat.S_IMODE(real.stat().st_mode))
    return why


def take_away(path):
    real = beside(path, REAL)
    check_original(real)
    if output(["/usr/sbin/lsof", "-w", "-t", "--", str(real)], 60, fine=(0, 1)).strip():
        raise OSError("it is running and would lose its next pages; run undo again when it has ended")
    # A rename between two hard links to the same original would do nothing.
    if real.samefile(path):
        real.unlink()
    else:
        os.replace(real, path)
    with contextlib.suppress(FileNotFoundError):
        beside(path, QUIET).unlink()


def change(home, wanted, act):
    changed, partly, failed = [], [], []
    if home.is_dir():
        with alone(home):
            for path in programs(home):
                name = path.parents[1].name
                try:
                    before = state(path)
                    if before in wanted:
                        why = act(path)
                        if why:
                            partly.append({"browser": name, "why": why})
                        if state(path) != before:
                            changed.append(name)
                except (OSError, Problem) as error:
                    failed.append({"browser": name, "error": str(error)})
    return changed, partly, failed


# ---- commands: each gives (exit code, facts, lines for people)

def status(args):
    server, found = window_server(), browsers(browsers_home(args.dir))
    todo = [one["browser"] for one in found if one["state"] in NEEDS_GUARD]
    hints = []
    if todo:
        hints.append(f"run `{PROG} guard`")
    if 100 * server["ports"] / LIMIT >= args.warn:
        hints.append("lost ports come back only when the user logs out and in: tell the user, do not do it for them")
    lines = [f"WindowServer: {server['ports']:,} of about {LIMIT:,} ports ({server['percent']} %), "
             f"up {server['uptime_hours']} h"]
    if server["days_left"] is not None:
        lines.append(f"on average {server['ports_per_day']:,} a day; at that rate {server['days_left']} days are left")
    lines += [f"{one['browser']}: {one['state']}" for one in found] or ["no headless browser of Playwright found"]
    errors = [f"{one['browser']}: {one['error']}" for one in found if "error" in one]
    facts = {**server, "browsers": found, "hint": "; ".join(hints) or None}
    if errors:
        return FAILED, {**facts, "error": "; ".join(errors)}, lines + errors
    return (ATTENTION if hints else OK), facts, lines


def who(args):
    names = registrations(args.minutes)
    rows = [{"name": name, "count": count, "advice": next((text for rule, text in ADVICE if rule.search(name)), None)}
            for name, count in names.most_common()]
    lines = [f"{sum(names.values())} registrations with WindowServer in the last {args.minutes} minutes"]
    lines += [f"{row['count']:6}  {row['name']}" + (f"  -> {row['advice']}" if row["advice"] else "") for row in rows]
    return OK, {"minutes": args.minutes, "total": sum(names.values()), "programs": rows, "hint": None}, lines


def changer(verb, wanted, act):
    def command(args):
        home = browsers_home(args.dir)
        changed, partly, failed = change(home, wanted, act)
        found = browsers(home)
        lines = [f"{verb}: {name}" for name in changed] or ["nothing changed" if partly or failed else "nothing to do"]
        lines += [f"only partly: {one['browser']}: {one['why']}" for one in partly]
        lines += [f"failed: {one['browser']}: {one['error']}" for one in failed]
        lines += [f"left alone: {one['browser']} ({one['state']})" for one in found
                  if one["state"] in ("unfinished", "other")]
        hint = "see `failed`" if failed else None
        if partly and not failed:
            hint = f"starts that keep Chrome's own sandbox still register: see `partly`, then run `{PROG} guard` again"
        return (FAILED if failed else ATTENTION if partly else OK), {
            "changed": changed, "partly": partly, "failed": failed, "browsers": found, "hint": hint}, lines
    return command


guard = changer("guarded", NEEDS_GUARD, put_front)
undo = changer("restored", ("guarded", "partly", "outdated", "interrupted"), take_away)


def guarded_path(args):
    """For other programs that take the path of a browser, such as Playwright's MCP server."""
    found = browsers(browsers_home(args.dir))
    ready = [one["path"] for one in found if one["state"] == "guarded"]
    if not ready:
        for one in found:
            if "error" in one:
                raise Problem(f"{one['browser']}: {one['error']}")
        raise Problem(f"no guarded browser: run `npx playwright install chromium-headless-shell` if there is none, "
                      f"then `{PROG} guard`", ATTENTION)
    newest = max(ready, key=lambda one: [int(number) for number in re.findall(r"\d+", Path(one).parents[1].name)])
    return OK, {"path": newest, "hint": None}, [newest]


def run(command):
    """Becomes the command: same process, same exit code."""
    if not command:
        raise Problem(f"usage: {PROG} run -- <command> [arguments]", USAGE)
    program = shutil.which(command[0])
    if not program:
        raise Problem(f"command not found: {command[0]}", 127)
    why = None
    name = os.path.basename(program)
    if name in NAMES:
        if state(Path(program).resolve()) == "guarded":
            os.execv(program, command)
        switches = command[1:]
        if "--" in switches:
            switches = switches[:switches.index("--")]
        if "--no-sandbox" not in switches:
            why = f"this browser sets up its own sandbox, which must stay; `{PROG} guard` covers it"
    elif CHROMIUM.search(name):
        why = "a full browser crashes without WindowServer; use a headless shell, or reuse one running browser"
    if not why:
        try:
            probe = subprocess.run([SANDBOX, "-p", PROFILE, "/usr/bin/true"], capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            raise Problem("sandbox-exec did not answer within 10 seconds; the command was not started")
        if probe.returncode:
            why = "a sandbox is already around this process"
    if why:
        print(f"{PROG}: started as usual, not guarded: {why}", file=sys.stderr, flush=True)
        os.execv(program, command)
    os.execv(SANDBOX, [SANDBOX, "-p", PROFILE, program, *command[1:]])


def positive(text):
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def percent(text):
    number = float(text)
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError("must be a finite percentage")
    return number


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem(f"{self.prog}: {message}", USAGE)


def parser(as_json=False):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print one JSON object")
    place = argparse.ArgumentParser(add_help=False)
    place.add_argument("--dir", help="Playwright's browser folder (default: $PLAYWRIGHT_BROWSERS_PATH, "
                                     "then ~/Library/Caches/ms-playwright)")
    parser_type = JsonParser if as_json else argparse.ArgumentParser
    top = parser_type(
        prog=PROG, description="Keep AI agents from using up the ports of macOS's WindowServer.",
        epilog="exit codes: 0 fine, 1 something to do (see hint), 2 wrong usage, 3 could not measure or change; "
               "`run` ends with the exit code of its command")
    top.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    commands = top.add_subparsers(dest="command", required=True, metavar="command")
    one = commands.add_parser("status", parents=[common, place], help="ports in use, and which browsers are guarded")
    one.add_argument("--warn", type=percent, default=WARN_PERCENT, metavar="PERCENT",
                     help=f"exit 1 from this share of the limit on (default {WARN_PERCENT})")
    one.set_defaults(act=status)
    one = commands.add_parser("who", parents=[common], help="which programs registered with WindowServer lately")
    one.add_argument("--minutes", type=positive, default=60, help="how far back (default 60)")
    one.set_defaults(act=who)
    commands.add_parser("guard", parents=[common, place],
                        help="start Playwright's headless browsers without WindowServer").set_defaults(act=guard)
    commands.add_parser("undo", parents=[common, place], help="take back what guard did").set_defaults(act=undo)
    commands.add_parser("path", parents=[common, place],
                        help="where the newest guarded browser is, for other programs").set_defaults(act=guarded_path)
    commands.add_parser("run", help="run -- COMMAND: one command without WindowServer", add_help=False)
    return top


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv and argv[:1] != ["run"]
    try:
        if argv[:1] == ["run"] and argv[1:] not in (["-h"], ["--help"]):
            if sys.platform != "darwin":
                raise Problem("this tool is for macOS")
            return run(argv[2:] if argv[1:2] == ["--"] else argv[1:])
        if argv[:1] == ["run"]:
            print(f"usage: {PROG} run -- <command> [arguments]\n\nRuns one command that shows nothing on the screen "
                  "without access to WindowServer.\nIts exit code is the command's own.")
            return OK
        args = parser(as_json).parse_args(argv)
        if sys.platform != "darwin":
            raise Problem("this tool is for macOS")
        code, facts, lines = args.act(args)
    except (Problem, OSError) as error:
        code = getattr(error, "code", FAILED)
        if as_json:
            print(json.dumps({"ok": False, "error": str(error), "hint": None}, ensure_ascii=False))
        else:
            print(f"{PROG}: {error}", file=sys.stderr)
        return code
    if as_json:
        print(json.dumps({"ok": code == OK, "error": None, **facts}, ensure_ascii=False))
    else:
        print("\n".join(lines + ([f"next: {facts['hint']}"] if facts["hint"] else [])))
    return code


if __name__ == "__main__":
    sys.exit(main())
