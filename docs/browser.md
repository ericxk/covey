# 常驻浏览器

开发机上一直开着的一个无头 Chromium，话题的 Harness（Claude Code、Codex、Antigravity 一样）用同一套浏览器工具在里面多步操作网页：打开、读、点、填、截图，遇到扫码登录、验证码或拿不准的操作时请用户接手。用户在网页工作台里看画面、接管、还回去的那部分（网页签）在这套底座上另做，这里只写底座和工具。

## 组成

| 部分 | 代码 | 做什么 |
| --- | --- | --- |
| 服务 | `service/browser_host.py`（`bin/covey_browser.py serve`） | 一个长期运行的进程，用装了 Playwright 的那个 Python 跑，管 Chromium、每个话题的页面和驾驶权 |
| 托管 | `service/manager.py` 的 `ensure_browser` | 有服务要跑、数据根里有 Playwright 时把它起来，用的是服务命令所在的那个 release 的代码；挂了按服务的退避再起；部署换了 release、代码变了，等它闲下来再换成新的；没有服务要它时停掉 |
| 驾驶权 | `core/browser_drive.py` | 每个页面谁在操作：没人、Harness、用户，以及等用户回答的请求 |
| 工具 | `core/browser_mcp.py`（`bin/covey_browser_mcp.py`） | 话题每一轮的 MCP 服务 `bridge_browser`，把工具调用转给服务 |
| 客户端 | `core/browser_client.py` | 目录约定、socket 客户端、哪一轮带工具（`mcp_server`） |

## 目录和登录资料

都在 `<数据根>/web-browser/` 下：

- `profile/`：登录资料（飞书、内网的 cookie 都在这），0700。所有话题的页面共用这一份，登录一次大家都能用。
- `web-linux.lock`：登录资料的锁（整文件 `flock`）。谁在这份资料上跑 Chromium 谁拿着它：服务的 Chromium 开着时服务一直拿着，关掉时放开。扩展的一次性浏览命令（内网浏览插件的 `read`、`shot`、`eval`）和落盘新登录、退出也拿这把锁，所以同一时间只会有一个 Chromium 用这份资料。
- `service/`：服务自己的文件，0700：`browser.sock`（0600）、单实例锁、`service.log`、`state.json`（每个页面在哪、谁在操作、有没有等用户的请求，变了就重写）、`shots/`（截图，一天后删）。

服务在跑时它是登录资料唯一的使用者：

- 扩展的一次性读网页交给服务做（`oneshot`），服务开一个临时页读完就关，不另起浏览器。
- 要改登录资料（落盘新登录、退出、迁入旧登录）的先发 `release`：服务关掉 Chromium、放开锁，在给定时间内不再拿；改完发 `resume`。各话题的页面会因此关掉，下一次调用时告诉 Harness 原因，正在等用户回答的调用马上收到“没同意”和原因。
- Chromium 启动和关闭互相排开：`release` 赶上 Chromium 正在启动，就等它起来再关掉，锁只在 Chromium 真关掉后才放开，不会出现锁放了、浏览器还开着。
- 这把锁锁的就是 `web-linux.lock` 这个文件本身，不跟着本机运行锁目录（`COVEY_LOCK_ROOT`）挪走，扩展那头才锁得到同一个。
- 服务没起时，扩展照旧自己拿锁、自己起浏览器；等锁期间服务起来了，就改交给服务。

## 页面

- Chromium 在第一次要用时才起，最后一个页面关掉 10 分钟后关掉（关掉时可重建的缓存超过 200 MB 就清掉，cookie 和本地存储不动）。Chromium 意外退出时各话题的页面都没了，下一次调用告诉 Harness，再打开就重新起。
- 每个话题一个页面，同时最多 6 个话题。满了以后新话题要开，就关掉最久没用、又没人在用的那个（不在 Harness 手里、不在用户手里、没在等用户回答、没有调用正在跑）；都在用就拒绝。
- 页面 15 分钟没人用就关掉。
- 页面里点开新标签页（`target=_blank`、`window.open`）时，新页面成为这个话题的当前页，最多留 3 个，旧的先关。
- 画面固定 1280×800，中文、东八区。

## 驾驶权

每个页面同一时间只有一方能操作：

- **没人**：Harness 的调用拿到它，接着调就一直拿着；最后一次调用结束 20 秒后放开（调用还在跑时不放）。
- **Harness**：Harness 在操作。同一个话题的调用一个接一个做，后来的最多等前一个 40 秒，等不到返回“上一步还没做完”（`busy`）。
- **用户**：用户点「我来接管」立刻拿到，不管 Harness 在不在操作：正在做的那一步做完，之后的都等，包括已经排在后面的调用。Harness 的调用最多等 40 秒，用户还没交还就返回“用户正在操作”，不空转。用户点「还给它继续」时可以附一句话：有等着的请人接手就随它回去，没有就带在 Harness 下一次调用的回答前面。用户拿着不操作 3 分钟提醒一次，再过 1 分钟自动交还。

Harness 只能请求，不能抢：

- **请人接手**（`browser_ask_human`）：写清原因（扫码登录、输入验证码、拿不准该不该点）。用户接手、做完、交还（或直接把请求标成做完）后，工具返回用户的附言。
- **改数据前确认**：点击提交按钮、表单里的按钮、写着提交、发送、审批、同意、删除、保存、支付这类字的元素，在任何输入框里按回车发出内容（聊天框不在表单里也算），都先挂一个确认请求，用户同意才做、不同意就返回用户的附言。搜索框（`type=search`、搜索角色、`enterkeyhint=search`、名字里有搜索、筛选）里的回车不算。判断在 `core/browser_drive.py` 的 `write_reason`，只看元素本身，宁可多问。
- 用户同意的只是当时问的那一个元素：挂请求时给它打上标记（`data-covey-confirm`），同意后只点这个标记的元素；页面已经换了地址或标签页、元素没了，就不做，返回 `page_changed` 或 `stale_ref`。同意时页面还在用户手里，就等用户交还后再做。两次调用等同一个请求，只有一次去做，另一次返回“已经处理过”。

等用户回答时，一次调用最多等到它开始后 110 秒（剩下的时间留给同意后真去做那一步，整次调用在 MCP 客户端的 145 秒、Codex 和 Antigravity 的 150 秒以内）；没等到返回请求编号，Harness 带着编号再调一次 `browser_ask_human` 接着等，不重复操作。30 分钟没人回答的请求自动作废，算没同意，免得一个走掉的话题一直占着页面。

驾驶权是协作约定，不是安全边界：Harness 有本机的 shell，能直接连 socket。

## 浏览器工具

话题在本机的每一轮都带 MCP 服务 `bridge_browser`（Claude Code 里叫 `mcp__bridge_browser__<工具>`），三家 Harness 一样。管家、负责人、协作咨询、代答、只读轮和设备上的轮不带；常驻浏览器没在运行时也不带（每轮开始前经 socket 问一声，最多等 1 秒）。它排在 Bridge 自己的 `bridge`、`bridge_workspace` 后面、插件的 MCP 前面；Claude Code 里和懒加载的插件一样经工具搜索找到，不让整轮的工具都改成一开始全加载。

| 工具 | 做什么 |
| --- | --- |
| `browser_open` | 打开网址（只认 http 和 https），返回标题和页面结构 |
| `browser_snapshot` | 读当前页面：标题、正文、可点的元素带 `[编号]`；页面变了编号失效，要重新读 |
| `browser_click` | 按编号或按字点；改数据的先确认 |
| `browser_type` | 往输入框里输入，默认先清空；`submit` 时输完按回车（发出内容的先确认） |
| `browser_press` | 按键；输入框里按回车发出内容的先确认 |
| `browser_scroll` | 滚动，或滚到某个元素 |
| `browser_screenshot` | 截图存进 `<数据根>/web-browser/service/shots/`，返回路径 |
| `browser_wait` | 等某些字出现或消失，最多 60 秒 |
| `browser_close` | 关掉这个话题的页面 |
| `browser_ask_human` | 请人接手，或带着编号接着等 |

## 服务的命令

socket 上一行一条 JSON 请求，回答的最后一行带 `"done": true`：

| 命令 | 用途 |
| --- | --- |
| `ping` | 版本、进程号、Chromium 开没开（`on`、`off`、`held`）、几个页面、忙不忙 |
| `tool {topic, name, args}` | 一个话题的浏览器工具 |
| `oneshot {url, wait_text, timeout, max_chars, shot_path, eval_js, stop_url, stop_text}` | 扩展的一次性读网页，回答和内网浏览插件自己起浏览器时同一格式；地址或正文里出现 `stop_url`、`stop_text` 的字就不再等正文（登录页、拦截页） |
| `release {hold}` / `resume` | 让出登录资料，最多 `hold` 秒（上限 600） |
| `pages` | 每个页面：话题、地址、闲了多久、驾驶权和等用户的请求 |
| `human {topic, action, ...}` | 用户那一侧：`takeover`、`release {note}`、`answer {request, decision, note}`（确认请求 `approve`/`deny`，接手请求 `done`/`deny`）、`input {events}` |
| `frames {topic, quality, width, height}` | 页面画面，一行一帧 `{"frame", "data", "meta"}`（JPEG 的 base64）；客户端每收一帧回一行 `{"ack": 编号}`，没确认的最多 2 帧，页面不变不出帧。页面关了或话题换了当前页（点开新标签页）就结束，最后一行的 `ended` 是 `page_closed` 或 `page_changed`，客户端重新连 |
| `watch` | 页面列表现在一行、之后每变一次一行 |
| `stop` | 回答后退出 |

`input` 的事件：`move`、`down`、`up`、`click`（`x`、`y`、`button`、`count`）、`wheel`（`dx`、`dy`）、`key`、`keydown`、`keyup`（`key`）、`text`（整段文字，输入法打完的那段）、`copy`（回答里带 `copied`）、`go`（`url`）、`back`、`forward`、`reload`、`resize`（`width`、`height`）。用户没接手时 `input` 被拒，带 `takeover: true` 则先接手再送。网页签的实时画面和托管网页上的“看进度”都从 `frames`、`input`、`human` 和 `watch` 接。

## 已知限制

- 只有无头的 headless shell：需要公司设备证书的站点在开发机上打不开，照旧转给 Mac Use。
- 页面结构只列主文档，内嵌框里的内容不列（会提示有几个）。
- 改数据的判断只看元素的字和类型，可能多问；不会少问提交按钮和回车发送。
- 截图和画面可能有内网内容：截图只在本机 `<数据根>/web-browser/service/shots/` 留一天，画面只在内存里转发。

## 运维

```bash
python3 -B bin/covey_browser.py status   # 每个页面、谁在操作、等用户的请求
python3 -B bin/covey_browser.py stop     # 停掉；Manager 下一轮再起
```

日志在 `<数据根>/web-browser/service/service.log`，Manager 起停它记在 `manager.log`。

常驻浏览器由 Manager 起，而部署只换 Bridge、不换 Manager：从没有常驻浏览器的版本升上来的机器，要照[部署 · 需要时升级 Manager](deploy.md#部署新版本)升级一次 Manager，之后 `manager.log` 里才有 `browser started`。在那之前话题不带浏览器工具，扩展的一次性浏览照旧自己开浏览器。
