# macos-port-guard

[English](README.md) | 繁體中文

正本、問題回報與發行版本：[gitlab.com/aa22396584/macos-port-guard](https://gitlab.com/aa22396584/macos-port-guard)。GitHub 上的是鏡像。

Mac 突然把你登出，所有 app 都不見了？如果這台 Mac 上跑著 AI agent，原因可能就是這個。這個工具讓問題不再一直累積。

短命的程式向 macOS 的 WindowServer 登記後，就算程式已經結束，WindowServer 仍可能留著一個 Mach port 不還。累積到約 305,834 個，核心就會終止 WindowServer，你的登入階段也跟著結束。AI agent 整天都在啟動這種程式：無頭瀏覽器、`osascript`。

`macos-port-guard` 會告訴你這台 Mac 用掉多少、是誰在登記，並讓 Playwright 的無頭瀏覽器啟動時完全無法登記。

## 實測

macOS 27.3、Playwright 1.66.1，一台同時跑好幾個 coding agent 的 Mac：

| | 向 WindowServer 登記 | WindowServer 的 port 數 |
| --- | --- | --- |
| 原樣啟動無頭瀏覽器 60 次 | 60 | 73,524 → 73,602（+78） |
| `guard` 之後啟動 60 次 | **0** | 73,533 → 73,520（−13） |

兩邊的截圖每個位元組都相同，PDF 除了日期也相同。測試時還有其他程式在跑，所以 port 數有些雜訊。

這台 Mac 4 天就用掉 73,000 個 port；某一小時的 592 次登記裡，有 437 次是 `chrome-headless-shell`。

上限來自一則[核心訊息](https://github.com/bessarabov/mac2mqtt/issues/23)（「Num of ports allocated 305834」）。其他回報涵蓋 macOS 26.7.3 到 27.2.1：[hex](https://github.com/anomalyco/hex/issues/1565)、[claude-continuity](https://github.com/pqant/claude-continuity/issues/115)、[logic-pro-mcp](https://github.com/MongLong0214/logic-pro-mcp/issues/1683)、[fleetwatch](https://github.com/daniel-pittman/fleetwatch/issues/153)。

## 安裝

只有一個 Python 檔，需要 Python 3.9 以上；沒有相依套件，不需要管理員權限，沒有遙測，也不在背景執行。

```sh
uv tool install git+https://gitlab.com/aa22396584/macos-port-guard.git     # 或：pipx install git+https://gitlab.com/aa22396584/macos-port-guard.git
```

不安裝也能用：clone 之後執行 `python3 macos_port_guard.py status`。

## 使用

```sh
macos-port-guard status                 # 用了多少 port、照平均速度還剩幾天、哪些瀏覽器已處理
macos-port-guard who --minutes 60       # 哪些程式登記過，各該怎麼辦
macos-port-guard guard                  # 處理 Playwright 的無頭瀏覽器
macos-port-guard undo                   # 還原
macos-port-guard run -- osascript -e 'output volume of (get volume settings)'
```

上面那台 Mac 在 `guard` 之前的 `status`：

```
WindowServer: 73,671 of about 305,834 ports (24.1 %), up 95.0 h
on average 18,610 a day; at that rate 12.5 days are left
chromium_headless_shell-1260: open
next: run `macos-port-guard guard`
```

Playwright 每個版本都會帶來新的瀏覽器，所以 `npx playwright install` 之後要再執行一次 `guard`。移除這個工具之前，先執行 `undo`。

`guard` 會在 `~/Library/Caches/ms-playwright`（或 `PLAYWRIGHT_BROWSERS_PATH`、`--dir` 指定的資料夾）裡的 `chrome-headless-shell` 前面放一個小 shell script。瀏覽器本身不變，改名為 `chrome-headless-shell.real` 留在旁邊。這個 script 用 macOS 的 `sandbox-exec` 只擋一件事：查找 `com.apple.windowserver*`。它不會終止任何執行中的程式。

## 給 agent

除了 `run`，每個指令都可以加 `--json`，印出一個含有 `ok`、`error`、`hint` 的物件。`hint` 說明下一步該做什麼。

| 結束碼 | 意思 |
| --- | --- |
| 0 | 沒問題 |
| 1 | 有事要做：有瀏覽器還沒處理，或 port 已達上限的 50 %（`status --warn` 可調） |
| 2 | 用法錯誤 |
| 3 | 有東西量不到或改不了 |

`run` 的結束碼就是它所執行指令的結束碼。

另附一個 skill，教 agent 避免洩漏的習慣。Claude Code 和 Codex 的裝法：

```sh
mkdir -p ~/.claude/skills ~/.agents/skills
cp -R skills/macos-port-guard ~/.claude/skills/    # Claude Code
cp -R skills/macos-port-guard ~/.agents/skills/    # Codex
```

## 它不能解決的

- **洩漏本身。** 那是 macOS 的問題。已經流失的 port 要等 WindowServer 重新啟動才會回來，也就是登出再登入。
- **保留 Chrome 自身沙箱的瀏覽器**，例如 Playwright MCP server 開的。兩層沙箱不能疊加，而這個工具絕不關掉 Chrome 的沙箱。這些瀏覽器照原樣啟動，仍會登記。
- **在 agent 自己的沙箱裡執行的指令。** 原因相同，瀏覽器在那裡會照原樣啟動。
- **完整的瀏覽器**，加了 `--headless` 也一樣。Google Chrome 159 連不到 WindowServer 就會當掉，所以 `run` 會照常啟動它並說明。請改用 headless shell，或重複使用同一個已開啟的瀏覽器。
- **其他來源的瀏覽器**，例如 Puppeteer 的。`guard` 只認得 Playwright 的資料夾。
- **所有 AppleScript。** 查詢音量直接執行 5 次登記 5 次，用 `run` 執行 10 次登記 0 次，答案相同；詢問 System Events 則會被 `run` 擋下（錯誤 −10004）。請先試你自己的。
- **Mac 變慢。** 流失大量 port 會不會讓 Mac 變慢，沒有測過。

Apple 已把 `sandbox-exec` 標為棄用。如果哪天它消失了，瀏覽器會照原樣啟動。

## 測試

```sh
python3 -m unittest discover -s tests
```

測試只用替身和暫存資料夾，不會碰你的瀏覽器。

MIT 授權，見 [LICENSE](LICENSE)。
