# macos-port-guard

English | [繁體中文](README.zh-TW.md)

Home, issues and releases: [gitlab.com/aa22396584/macos-port-guard](https://gitlab.com/aa22396584/macos-port-guard). The copy on GitHub is a mirror.

Your Mac suddenly logs you out and every app is gone? If AI agents run on it, this may be why, and this tool keeps it from building up.

macOS's WindowServer can keep a Mach port for each short program that registered with it, even after that program ended. At about 305,834 ports the kernel ends WindowServer, and your login session goes with it. Agents start such programs all day: headless browsers, `osascript`.

`macos-port-guard` shows how far along your Mac is and who registers, and starts Playwright's headless browser so that it cannot register at all.

## What was measured

macOS 27.3, Playwright 1.66.1 (headless shell 161), one Mac with several coding agents:

| | registered with WindowServer | WindowServer's ports |
| --- | --- | --- |
| 60 starts of the headless browser, as installed | 60 | 73,524 → 73,602 (+78) |
| 5 starts with Chrome's own sandbox on, as installed | 5 | |
| 60 starts with Chrome's own sandbox on, after `guard` | **0** | 74,070 → 74,070 |
| 2 sessions of Playwright's MCP server, with a guarded browser | **0** | |

Guarded or not, the browser gave the same screenshot, byte for byte, the same PDF apart from its dates, and the same WebGL picture, in software and on the GPU. Uploads and downloads worked. Other programs were running, so the port counts carry some noise.

**Chrome's own sandbox stays on.** We asked macOS (`sandbox_check`) what each process of the browser may do: 18 questions about files, programs, network and services, for the browser, GPU, network, audio and page processes. The answers were the same with and without `guard`; with `--no-sandbox` they were different, so the questions do tell.

On that Mac, 73,000 ports had gone in 4 days, and 437 of the 592 registrations in one hour were `chrome-headless-shell`.

The limit comes from a [kernel message](https://github.com/bessarabov/mac2mqtt/issues/23) ("Num of ports allocated 305834"). More reports, from macOS 26.7.3 to 27.2.1: [hex](https://github.com/anomalyco/hex/issues/1565), [claude-continuity](https://github.com/pqant/claude-continuity/issues/115), [logic-pro-mcp](https://github.com/MongLong0214/logic-pro-mcp/issues/1683), [fleetwatch](https://github.com/daniel-pittman/fleetwatch/issues/153).

Others on the same problem: [vitruvian](https://github.com/VitruvianSoftware/vitruvian-core/pull/6257) and [nix-clan-homelab](https://github.com/deepwatrcreatur/nix-clan-homelab/pull/270) watch the count and warn; [agentproto](https://github.com/agentproto/ts/pull/3660) found that in a sandbox without WindowServer the full Chrome aborts while the headless shell can work.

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
macos-port-guard path                   # where the newest guarded browser is
macos-port-guard run -- osascript -e 'output volume of (get volume settings)'
```

`status` on the Mac above, before `guard`:

```
WindowServer: 73,671 of about 305,834 ports (24.1 %), up 95.0 h
on average 18,610 a day; at that rate 12.5 days are left
chromium_headless_shell-1260: open
next: run `macos-port-guard guard`
```

Playwright brings a new browser with each version, so run `guard` again after `npx playwright install`. Coming from 0.1.0, run `guard` once more too. Run `undo` before you uninstall this tool; it leaves a browser alone while it is running.

If `status` says `interrupted`, the original browser is still in place. Run `guard` to finish or `undo` to remove the leftover files. If it says `broken`, read the error for that browser. When the original is missing or damaged, reinstall it with `npx playwright install --force` before running `guard` again. `path` skips broken copies and returns the absolute path of the newest guarded one.

### Playwright's MCP server

With `--headless` alone it opens the full Google Chrome, which cannot be guarded. Give it a guarded browser:

```sh
claude mcp add playwright -- npx @playwright/mcp@latest --headless --isolated --executable-path "$(macos-port-guard path)"
```

The path contains the browser's version, so set it again when Playwright brings a new one.

### What `guard` does

It works in `~/Library/Caches/ms-playwright` (or `PLAYWRIGHT_BROWSERS_PATH`, or `--dir`) and puts two files beside `chrome-headless-shell`, which stays unchanged as `chrome-headless-shell.real`:

- a small library, built on your Mac from the C source in `macos_port_guard.py`. Inside the browser it refuses one thing: looking up `com.apple.windowserver*`;
- a shell script under the browser's old name, which starts the browser with that library. It first asks whether the library can be loaded, which takes about 10 ms.

Building needs Apple's command line tools (`xcode-select --install`). Without them the browser is guarded `partly`: the script uses macOS's `sandbox-exec` instead, which works only for starts with `--no-sandbox`, because two sandboxes do not stack. No running program is ended.

## For agents

Every command except `run` takes `--json` and prints one object with `ok`, `error` and `hint`. `hint` says what to do next.

| exit code | meaning |
| --- | --- |
| 0 | fine |
| 1 | something to do: a browser is not guarded or only partly, or the ports reached 50 % of the limit (`status --warn`) |
| 2 | wrong usage |
| 3 | could not measure or change something |

`status --warn` uses the unrounded percentage. With `--json`, usage errors also come back as JSON.

`run` ends with the exit code of its command. If the preliminary sandbox check takes longer than 10 seconds, `run` exits with code 3 without starting the command.

A skill teaches the habits that avoid the leak. For Claude Code and Codex:

```sh
mkdir -p ~/.claude/skills ~/.agents/skills
cp -R skills/macos-port-guard ~/.claude/skills/    # Claude Code
cp -R skills/macos-port-guard ~/.agents/skills/    # Codex
```

## What it does not fix

- **The leak itself.** That is in macOS. Ports already lost come back only when WindowServer starts again: log out and in.
- **Browsers inside an agent's own sandbox.** In those of Codex 0.179.0 and of Claude Code (`sandbox-runtime`) the headless shell does not start at all, guarded or not: they forbid a service that Chrome needs.
- **Full browsers**, also with `--headless`. Google Chrome 159 crashed without WindowServer, and it takes in no foreign library, so `run` starts it as usual and says so. Use the headless shell, or reuse one running browser.
- **Browsers from elsewhere**, such as Puppeteer's. `guard` knows only Playwright's folder.
- **Every AppleScript.** The volume query registered 5 times in 5 plain runs and 0 times in 10 under `run`, with the same answer; a question to System Events was refused there (error −10004). Try yours first.
- **Intel Macs** are not tested. The library was built for them, but not run.
- **A slow Mac.** Whether many lost ports make a Mac slow was not tested.

If a later macOS or browser no longer takes the library in, the browser starts as with `partly`. Apple marks `sandbox-exec`, which `run` and `partly` use, as deprecated.

## Tests

```sh
python3 -m unittest discover -s tests
```

They use stand-ins and temporary folders, never your browsers. One test builds the real library and is skipped without a compiler.

MIT licence, see [LICENSE](LICENSE).
