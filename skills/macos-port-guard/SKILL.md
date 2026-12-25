---
name: macos-port-guard
description: >-
  Keep a Mac from logging the user out because short programs used up WindowServer's Mach ports. Use on macOS before
  starting headless browsers or osascript many times (test suites, scraping, screenshots, polling loops), after
  `playwright install`, or when the user reports a sudden logout, all apps closing at once, OS_REASON_PORT_SPACE or
  "too many mach ports". 在 macOS 上要大量啟動無頭瀏覽器或 osascript 之前、安裝 Playwright 之後，或使用者說 Mac 突然登出、所有 app 一起關閉時使用。
---

# macOS port guard

WindowServer can keep a Mach port for each short program that registered with it. Near 305,834 ports the kernel ends it, and the user's session with all unsaved work is gone. Ports already lost come back only after a logout.

Reply in the language of the user's message. The command is `macos-port-guard`; without an installation, run `python3 macos_port_guard.py` from its repository.

## Steps

1. Run `macos-port-guard status --json`. Read `percent`, `days_left`, `browsers` and `hint`.
2. Exit 1 and a browser is `open`, `partly` or `outdated`: tell the user what `guard` does (it builds a small library and puts a script in front of Playwright's headless browser; `undo` takes it back). `partly` means the library could not be built, mostly for want of Apple's command line tools; `guard` says why in `partly`. Installing them is the user's decision. If they agree, run `macos-port-guard guard --json`. Run it again after each `playwright install`.
3. Exit 1 and `percent` is at the warning level: tell the user the number and that logging out and in resets it. Never log them out or end WindowServer yourself.
4. To find the cause, run `macos-port-guard who --minutes 60 --json`. Each program has a `count` and often an `advice`. Reading the log can take a while.
5. Exit 2 is wrong usage. Exit 3 means it could not measure or change something: report `error` or `failed`; do not read it as "no leak".

## Habits that avoid the leak

- Start one browser and open many pages or contexts in it. Do not start a browser for each page or test.
- Do not poll with `osascript`. Keep one process that sends many events, or ask less often.
- For a repeated `osascript`, try `macos-port-guard run -- osascript -e '...'` once. If it answers as before, use that form. Questions to System Events are refused there.
- For Playwright's MCP server, or another program that takes a browser's path, use a guarded one: `--headless --isolated --executable-path "$(macos-port-guard path)"`. Without a path the server opens the full Google Chrome, which registers.
- Use `run` only for programs that show nothing on the screen.

## Limits

- Never add `--no-sandbox` to a browser to make the guard work. A `guarded` browser needs no such switch; Chrome's own sandbox stays on.
- `undo` leaves a running browser alone and says so. Do not end it yourself: ask the user, or try again later.
- Browser states `other` (someone else's script) and `unfinished` (still downloading) are left alone. Do not change those files by hand.
- For `interrupted`, the original browser is still in place. Finish with `guard` or roll back with `undo` according to the user's request. For `broken`, report that browser's error. Do not substitute or remove the original by hand.
- Do not tell the user that lost ports make the Mac slow; that is not proven.
