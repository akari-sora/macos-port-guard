# macos-port-guard

English | [繁體中文](README.zh-TW.md)

Home, issues and releases: [gitlab.com/aa22396584/macos-port-guard](https://gitlab.com/aa22396584/macos-port-guard). The copy on GitHub is a mirror.

Your Mac suddenly logs you out and every app is gone? If AI agents run on it, this may be why, and this tool keeps it from building up.

macOS's WindowServer can keep a Mach port for each short program that registered with it, even after that program ended. At about 305,834 ports the kernel ends WindowServer, and your login session goes with it. Agents start such programs all day: headless browsers, `osascript`.

`macos-port-guard` shows how far along your Mac is and who registers, and starts Playwright's headless browser so that it cannot register at all.

## What was measured

macOS 27.3, Playwright 1.66.1, one Mac with several coding agents:

| | registered with WindowServer | WindowServer's ports |
| --- | --- | --- |
| 60 starts of the headless browser, as installed | 60 | 73,524 → 73,602 (+78) |
| 60 starts after `guard` | **0** | 73,533 → 73,520 (−13) |

Both gave the same screenshot, byte for byte, and the same PDF apart from its dates. Other programs were running, so the port counts carry some noise.

On that Mac, 73,000 ports had gone in 4 days, and 437 of the 592 registrations in one hour were `chrome-headless-shell`.

The limit comes from a [kernel message](https://github.com/bessarabov/mac2mqtt/issues/23) ("Num of ports allocated 305834"). More reports, from macOS 26.7.3 to 27.2.1: [hex](https://github.com/anomalyco/hex/issues/1565), [claude-continuity](https://github.com/pqant/claude-continuity/issues/115), [logic-pro-mcp](https://github.com/MongLong0214/logic-pro-mcp/issues/1683), [fleetwatch](https://github.com/daniel-pittman/fleetwatch/issues/153).

## Install

One Python file, Python 3.9 or newer, no dependencies, no administrator rights, no telemetry, nothing in the background.

```sh
uv tool install git+https://gitlab.com/aa22396584/macos-port-guard.git     # or: pipx install git+https://gitlab.com/aa22396584/macos-port-guard.git
```

Or without installing: clone the repository and run `python3 macos_port_guard.py status`.

## Use

```sh
macos-port-guard status                 # ports in use, days left on average, which browsers are guarded
macos-port-guard who --minutes 60       # which programs registered, and what to do about each
macos-port-guard guard                  # guard Playwright's headless browsers
macos-port-guard undo                   # take that back
macos-port-guard run -- osascript -e 'output volume of (get volume settings)'
```

`status` on the Mac above, before `guard`:

```
WindowServer: 73,671 of about 305,834 ports (24.1 %), up 95.0 h
on average 18,610 a day; at that rate 12.5 days are left
chromium_headless_shell-1260: open
next: run `macos-port-guard guard`
```

Playwright brings a new browser with each version, so run `guard` again after `npx playwright install`. Run `undo` before you uninstall this tool.

`guard` puts a small shell script in front of `chrome-headless-shell` in `~/Library/Caches/ms-playwright` (or `PLAYWRIGHT_BROWSERS_PATH`, or `--dir`). The browser itself stays unchanged beside it as `chrome-headless-shell.real`. The script uses macOS's `sandbox-exec` to block one thing: looking up `com.apple.windowserver*`. No running program is ended.

## For agents

Every command except `run` takes `--json` and prints one object with `ok`, `error` and `hint`. `hint` says what to do next.

| exit code | meaning |
| --- | --- |
| 0 | fine |
| 1 | something to do: a browser is not guarded, or the ports reached 50 % of the limit (`status --warn`) |
| 2 | wrong usage |
| 3 | could not measure or change something |

`run` ends with the exit code of its command.

A skill teaches the habits that avoid the leak. For Claude Code and Codex:

```sh
mkdir -p ~/.claude/skills ~/.agents/skills
cp -R skills/macos-port-guard ~/.claude/skills/    # Claude Code
cp -R skills/macos-port-guard ~/.agents/skills/    # Codex
```

## What it does not fix

- **The leak itself.** That is in macOS. Ports already lost come back only when WindowServer starts again: log out and in.
- **Browsers that keep Chrome's own sandbox**, such as those of Playwright's MCP server. Two sandboxes do not stack, and this tool never switches Chrome's off. They start as before and still register.
- **Commands inside an agent's own sandbox.** For the same reason, the browser starts there as before.
- **Full browsers**, also with `--headless`. Google Chrome 159 crashed without WindowServer, so `run` starts it as usual and says so. Use the headless shell, or reuse one running browser.
- **Browsers from elsewhere**, such as Puppeteer's. `guard` knows only Playwright's folder.
- **Every AppleScript.** The volume query registered 5 times in 5 plain runs and 0 times in 10 under `run`, with the same answer; a question to System Events was refused there (error −10004). Try yours first.
- **A slow Mac.** Whether many lost ports make a Mac slow was not tested.

`sandbox-exec` is marked as deprecated by Apple. If it goes away, the browser starts as before.

## Tests

```sh
python3 -m unittest discover -s tests
```

They use stand-ins and temporary folders, never your browsers.

MIT licence, see [LICENSE](LICENSE).
