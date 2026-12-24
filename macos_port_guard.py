#!/usr/bin/env python3
"""Keep AI agents from using up the ports of macOS's WindowServer.

WindowServer can keep a Mach port for each short program that registered with it. Near 305,834 ports the kernel ends
WindowServer, and the login session with every open app goes with it. This tool shows how far along a Mac is and who
registers, and starts headless browsers (or any other program without a window) so that they cannot register."""
import argparse
import collections
import contextlib
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

__version__ = "0.1.0"
PROG = "macos-port-guard"

# "Num of ports allocated 305834", kernel message quoted in github.com/bessarabov/mac2mqtt/issues/23 (macOS 27.2.1)
LIMIT = 305834
WARN_PERCENT = 50

OK, ATTENTION, USAGE, FAILED = 0, 1, 2, 3

SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = '(version 1)(allow default)(deny mach-lookup (global-name-prefix "com.apple.windowserver"))'
NAMES = ("chrome-headless-shell", "headless_shell")  # Playwright's present name and its older one
REAL = ".real"
MARK = "#!/bin/sh\n# macos-port-guard: "
MACH_O = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
FRONT = MARK + """this headless browser starts without access to WindowServer.
# To take this away: macos-port-guard undo (or move @NAME@.real back to @NAME@)
self=$0
while [ -L "$self" ]; do
    link=$(readlink "$self")
    case $link in
    /*) self=$link ;;
    *) self=$(dirname "$self")/$link ;;
    esac
done
real=$(dirname "$self")/@NAME@.real
profile='@PROFILE@'
for arg in "$@"; do
    case $arg in
    --) break ;;
    --no-sandbox)
        # A sandbox cannot be put inside another one: when an agent's sandbox is already around us, start as before.
        if @SANDBOX@ -p "$profile" /usr/bin/true 2>/dev/null; then
            exec @SANDBOX@ -p "$profile" "$real" "$@"
        fi
        break
        ;;
    esac
done
# Without --no-sandbox the browser sets up its own sandbox, which must stay: start as before.
exec "$real" "$@"
"""

CREATION = re.compile(r"Process creation: \S+ \((.*)\) connectionID: \S+ pid: \d+")
CHROMIUM = re.compile(r"chrom|headless_shell|edge|brave|vivaldi|opera", re.I)
ADVICE = (
    (re.compile(r"^(chrome-headless-shell|headless_shell)$"),
     f"run `{PROG} guard`; starts that keep the browser's own sandbox stay as they are: reuse one browser for those"),
    (re.compile(r"^osascript$"),
     f"do not poll with it: send many events from one process, or try `{PROG} run -- osascript ...`"),
    (re.compile(r"chrom|edge|brave", re.I), "reuse one running browser instead of starting one for each page"),
)


class Problem(Exception):
    def __init__(self, message, code=FAILED):
        super().__init__(message)
        self.code = code


def output(argv, timeout):
    """What a system program prints. Tests replace this function, so they never ask the real machine."""
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Problem(f"{argv[0]} did not answer: {error}")
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip()
        raise Problem(f"{argv[0]} ended with {done.returncode}: {said[:300]}")
    return done.stdout.decode("utf-8", "replace")


# ---- measuring

def seconds(etime):
    """`ps` writes elapsed time as [[days-]hours:]minutes:seconds."""
    days, _, clock = etime.strip().rpartition("-")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return int(days or 0) * 86400 + total


def window_server():
    pid = output(["/usr/bin/pgrep", "-x", "WindowServer"], 10).split()[0]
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
    names = collections.Counter()
    for name in CREATION.findall(text):
        names[name[:-len(REAL)] if name.endswith(REAL) else name] += 1
    return names


# ---- Playwright's headless browsers

def browsers_home(given):
    if given:
        home = Path(given).expanduser()
        if not home.is_dir():
            raise Problem(f"no such folder: {home}", USAGE)
        return home
    path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if path == "0":
        raise Problem("PLAYWRIGHT_BROWSERS_PATH=0 keeps the browsers in each project: "
                      "give --dir <project>/node_modules/playwright-core/.local-browsers", USAGE)
    return Path(path).expanduser() if path else Path.home() / "Library/Caches/ms-playwright"


def front(name, sandbox=SANDBOX):
    return FRONT.replace("@NAME@", name).replace("@PROFILE@", PROFILE).replace("@SANDBOX@", sandbox)


def programs(home):
    return [path for name in NAMES for path in sorted(home.glob(f"chromium_headless_shell-*/*/{name}"))
            if path.is_file() and not path.is_symlink()]


def state(path):
    """guarded, outdated (our script of another version), open, unfinished (still downloading), or other (not ours)."""
    with path.open("rb") as program:
        head = program.read(8192)
    if head.startswith(MARK.encode()):
        return "guarded" if head == front(path.name).encode() else "outdated"
    if not head.startswith(MACH_O):
        return "other"
    real = path.with_name(path.name + REAL)
    if real.exists() and not real.samefile(path):
        return "other"
    return "open" if (path.parents[1] / "INSTALLATION_COMPLETE").is_file() else "unfinished"


def browsers(home):
    return [{"browser": path.parents[1].name, "path": str(path), "state": state(path)} for path in programs(home)]


@contextlib.contextmanager
def alone(home):
    """Two agents may call this at the same time."""
    handle = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def put_front(path):
    """At every moment there is a program at `path`: it gets a second name first, then the script replaces the first."""
    real = path.with_name(path.name + REAL)
    if not real.exists():
        os.link(path, real)
    handle, new = tempfile.mkstemp(prefix=f".{PROG}-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as script:
            script.write(front(path.name))
        os.chmod(new, stat.S_IMODE(real.stat().st_mode))
        os.replace(new, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(new)
        raise


def take_away(path):
    real = path.with_name(path.name + REAL)
    if not real.is_file():
        raise OSError(f"{real.name} is missing; `npx playwright install --force` brings the browser back")
    os.replace(real, path)


def change(home, wanted, act):
    changed, failed = [], []
    if home.is_dir():
        with alone(home):
            for path in programs(home):
                try:
                    if state(path) in wanted:
                        act(path)
                        changed.append(path.parents[1].name)
                except OSError as error:
                    failed.append({"browser": path.parents[1].name, "error": str(error)})
    return changed, failed


# ---- commands: each gives (exit code, facts, lines for people)

def status(args):
    server, found = window_server(), browsers(browsers_home(args.dir))
    todo = [one["browser"] for one in found if one["state"] in ("open", "outdated")]
    hints = []
    if todo:
        hints.append(f"run `{PROG} guard`")
    if server["percent"] >= args.warn:
        hints.append("lost ports come back only when the user logs out and in: tell the user, do not do it for them")
    lines = [f"WindowServer: {server['ports']:,} of about {LIMIT:,} ports ({server['percent']} %), "
             f"up {server['uptime_hours']} h"]
    if server["days_left"] is not None:
        lines.append(f"on average {server['ports_per_day']:,} a day; at that rate {server['days_left']} days are left")
    lines += [f"{one['browser']}: {one['state']}" for one in found] or ["no headless browser of Playwright found"]
    return (ATTENTION if hints else OK), {**server, "browsers": found, "hint": "; ".join(hints) or None}, lines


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
        changed, failed = change(home, wanted, act)
        found = browsers(home)
        lines = [f"{verb}: {name}" for name in changed] or ["nothing to do"]
        lines += [f"failed: {one['browser']}: {one['error']}" for one in failed]
        lines += [f"left alone: {one['browser']} ({one['state']})" for one in found
                  if one["state"] in ("unfinished", "other")]
        hint = "see `failed`" if failed else None
        return (FAILED if failed else OK), {"changed": changed, "failed": failed, "browsers": found, "hint": hint}, lines
    return command


guard = changer("guarded", ("open", "outdated"), put_front)
undo = changer("restored", ("guarded", "outdated"), take_away)


def run(command):
    """Becomes the command: same process, same exit code."""
    if not command:
        raise Problem(f"usage: {PROG} run -- <command> [arguments]", USAGE)
    program = shutil.which(command[0])
    if not program:
        raise Problem(f"command not found: {command[0]}", 127)
    why = None
    name = os.path.basename(program)
    if CHROMIUM.search(name) and name not in NAMES:
        why = "a full browser crashes without WindowServer; use a headless shell, or reuse one running browser"
    elif name in NAMES and "--no-sandbox" not in command:
        why = "this browser sets up its own sandbox, which must stay"
    elif subprocess.run([SANDBOX, "-p", PROFILE, "/usr/bin/true"], capture_output=True).returncode:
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


def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print one JSON object")
    place = argparse.ArgumentParser(add_help=False)
    place.add_argument("--dir", help="Playwright's browser folder (default: $PLAYWRIGHT_BROWSERS_PATH, "
                                     "then ~/Library/Caches/ms-playwright)")
    top = argparse.ArgumentParser(
        prog=PROG, description="Keep AI agents from using up the ports of macOS's WindowServer.",
        epilog="exit codes: 0 fine, 1 something to do (see hint), 2 wrong usage, 3 could not measure or change; "
               "`run` ends with the exit code of its command")
    top.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    commands = top.add_subparsers(dest="command", required=True, metavar="command")
    one = commands.add_parser("status", parents=[common, place], help="ports in use, and which browsers are guarded")
    one.add_argument("--warn", type=float, default=WARN_PERCENT, metavar="PERCENT",
                     help=f"exit 1 from this share of the limit on (default {WARN_PERCENT})")
    one.set_defaults(act=status)
    one = commands.add_parser("who", parents=[common], help="which programs registered with WindowServer lately")
    one.add_argument("--minutes", type=positive, default=60, help="how far back (default 60)")
    one.set_defaults(act=who)
    commands.add_parser("guard", parents=[common, place],
                        help="start Playwright's headless browsers without WindowServer").set_defaults(act=guard)
    commands.add_parser("undo", parents=[common, place], help="take back what guard did").set_defaults(act=undo)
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
        args = parser().parse_args(argv)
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
