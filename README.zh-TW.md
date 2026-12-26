# macos-port-guard

[English](README.md) | 繁體中文

正本、問題回報與發行版本：[gitlab.com/aa22396584/macos-port-guard](https://gitlab.com/aa22396584/macos-port-guard)。GitHub 上的是鏡像。

Mac 突然把你登出，所有 app 都不見了？如果這台 Mac 上跑著 AI agent，原因可能就是這個。這個工具讓問題不再一直累積。

短命的程式向 macOS 的 WindowServer 登記後，就算程式已經結束，WindowServer 仍可能留著一個 Mach port 不還。累積到約 305,834 個，核心就會終止 WindowServer，你的登入階段也跟著結束。AI agent 整天都在啟動這種程式：無頭瀏覽器、`osascript`。

`macos-port-guard` 會告訴你這台 Mac 用掉多少、是誰在登記，並讓 Playwright 的無頭瀏覽器啟動時完全無法登記。

## 實測

macOS 27.3、Playwright 1.66.1（headless shell 161），一台同時跑好幾個 coding agent 的 Mac：

| | 向 WindowServer 登記 | WindowServer 的 port 數 |
| --- | --- | --- |
| 原樣啟動無頭瀏覽器 60 次 | 60 | 73,524 → 73,602（+78） |
| 原樣啟動 5 次，開著 Chrome 自身的沙箱 | 5 | |
| `guard` 之後啟動 60 次，開著 Chrome 自身的沙箱 | **0** | 74,070 → 74,070 |
| Playwright MCP server 用處理過的瀏覽器跑 2 次 | **0** | |

不論有沒有 `guard`，截圖每個位元組都相同，PDF 除了日期也相同，WebGL 畫面（軟體繪圖和 GPU）也相同；上傳、下載都正常。測試時還有其他程式在跑，所以 port 數有些雜訊。

**Chrome 自身的沙箱一直開著。** 我們直接問 macOS（`sandbox_check`）瀏覽器的每個程序能做什麼：關於檔案、程式、網路和系統服務的 18 個問題，對象是主程序、GPU、網路、音訊和網頁程序。有沒有 `guard`，答案都相同；加上 `--no-sandbox` 答案就不同，可見這些問題確實分得出差別。

這台 Mac 4 天就用掉 73,000 個 port；某一小時的 592 次登記裡，有 437 次是 `chrome-headless-shell`。

上限來自一則[核心訊息](https://github.com/bessarabov/mac2mqtt/issues/23)（「Num of ports allocated 305834」）。其他回報涵蓋 macOS 26.7.3 到 27.2.1：[hex](https://github.com/anomalyco/hex/issues/1565)、[claude-continuity](https://github.com/pqant/claude-continuity/issues/115)、[logic-pro-mcp](https://github.com/MongLong0214/logic-pro-mcp/issues/1683)、[fleetwatch](https://github.com/daniel-pittman/fleetwatch/issues/153)。

其他處理同一個問題的專案：[vitruvian](https://github.com/VitruvianSoftware/vitruvian-core/pull/6257) 和 [nix-clan-homelab](https://github.com/deepwatrcreatur/nix-clan-homelab/pull/270) 監看數量並提醒；[agentproto](https://github.com/agentproto/ts/pull/3660) 發現在碰不到 WindowServer 的沙箱裡，完整的 Chrome 會中止，headless shell 可以運作。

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
macos-port-guard path                   # 最新一個已處理的瀏覽器在哪裡
macos-port-guard run -- osascript -e 'output volume of (get volume settings)'
```

上面那台 Mac 在 `guard` 之前的 `status`：

```
WindowServer: 73,671 of about 305,834 ports (24.1 %), up 95.0 h
on average 18,610 a day; at that rate 12.5 days are left
chromium_headless_shell-1260: open
next: run `macos-port-guard guard`
```

Playwright 每個版本都會帶來新的瀏覽器，所以 `npx playwright install` 之後要再執行一次 `guard`。從 0.1.0 升級後，也要再執行一次 `guard`。移除這個工具之前，先執行 `undo`；瀏覽器還在執行時，`undo` 不會動它。

如果 `status` 顯示 `interrupted`，瀏覽器原檔還在原位。執行 `guard` 可以完成安裝，執行 `undo` 則會清除中斷時留下的檔案。如果顯示 `broken`，請查看該瀏覽器的錯誤訊息。原檔遺失或損毀時，先用 `npx playwright install --force` 重新安裝，再執行 `guard`。`path` 會略過損壞的版本，回傳最新一個已處理的瀏覽器的絕對路徑。

### Playwright 的 MCP server

只加 `--headless` 時，它開的是完整的 Google Chrome，無法處理。請給它一個處理過的瀏覽器：

```sh
claude mcp add playwright -- npx @playwright/mcp@latest --headless --isolated --executable-path "$(macos-port-guard path)"
```

路徑裡有瀏覽器的版本，所以 Playwright 換新版瀏覽器後要重新設定。

### `guard` 做了什麼

它在 `~/Library/Caches/ms-playwright`（或 `PLAYWRIGHT_BROWSERS_PATH`、`--dir` 指定的資料夾）裡動作。`chrome-headless-shell` 本身不變，改名為 `chrome-headless-shell.real`，旁邊多兩個檔案：

- 一個小型函式庫，用 `macos_port_guard.py` 裡的 C 原始碼在你的 Mac 上編譯。它在瀏覽器裡只擋一件事：查找 `com.apple.windowserver*`；
- 一個 shell script，用瀏覽器原本的檔名，帶著這個函式庫啟動瀏覽器。它會先確認函式庫載得進去，約需 10 毫秒。

編譯需要 Apple 的 command line tools（`xcode-select --install`）。沒有的話，瀏覽器只算 `partly`（部分處理）：script 改用 macOS 的 `sandbox-exec`，但兩層沙箱不能疊加，所以只對加了 `--no-sandbox` 的啟動有效。它不會終止任何執行中的程式。

## 給 agent

除了 `run`，每個指令都可以加 `--json`，印出一個含有 `ok`、`error`、`hint` 的物件。`hint` 說明下一步該做什麼。

| 結束碼 | 意思 |
| --- | --- |
| 0 | 沒問題 |
| 1 | 有事要做：有瀏覽器還沒處理或只處理了部分，或 port 已達上限的 50 %（`status --warn` 可調） |
| 2 | 用法錯誤 |
| 3 | 有東西量不到或改不了 |

`status --warn` 會用四捨五入前的百分比判斷。加上 `--json` 時，用法錯誤也會以 JSON 回報。

`run` 的結束碼就是它所執行指令的結束碼。如果啟動前的沙箱檢查超過 10 秒，`run` 會以結束碼 3 結束，指令不會啟動。

另附一個 skill，教 agent 避免洩漏的習慣。Claude Code 和 Codex 的裝法：

```sh
mkdir -p ~/.claude/skills ~/.agents/skills
cp -R skills/macos-port-guard ~/.claude/skills/    # Claude Code
cp -R skills/macos-port-guard ~/.agents/skills/    # Codex
```

## 它不能解決的

- **洩漏本身。** 那是 macOS 的問題。已經流失的 port 要等 WindowServer 重新啟動才會回來，也就是登出再登入。
- **在 agent 自己的沙箱裡執行的瀏覽器。** 在 Codex 0.179.0 和 Claude Code（`sandbox-runtime`）的沙箱裡，不論有沒有處理過，headless shell 都無法啟動：它們禁止了 Chrome 需要的一項服務。
- **完整的瀏覽器**，加了 `--headless` 也一樣。Google Chrome 159 連不到 WindowServer 就會當掉，也不接受外來的函式庫，所以 `run` 會照常啟動它並說明。請改用 headless shell，或重複使用同一個已開啟的瀏覽器。
- **其他來源的瀏覽器**，例如 Puppeteer 的。`guard` 只認得 Playwright 的資料夾。
- **所有 AppleScript。** 查詢音量直接執行 5 次登記 5 次，用 `run` 執行 10 次登記 0 次，答案相同；詢問 System Events 則會被 `run` 擋下（錯誤 −10004）。請先試你自己的。
- **Intel Mac** 沒有測過。函式庫編譯得出來，但沒有實際執行。
- **Mac 變慢。** 流失大量 port 會不會讓 Mac 變慢，沒有測過。

如果日後的 macOS 或瀏覽器不再接受這個函式庫，瀏覽器會照 `partly` 的方式啟動。`run` 和 `partly` 用的 `sandbox-exec` 已被 Apple 標為棄用。

## 測試

```sh
python3 -m unittest discover -s tests
```

測試只用替身和暫存資料夾，不會碰你的瀏覽器。其中一個測試會編譯真正的函式庫，沒有編譯器時會略過。

MIT 授權，見 [LICENSE](LICENSE)。
