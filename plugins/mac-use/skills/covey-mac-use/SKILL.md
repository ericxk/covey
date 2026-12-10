---
name: covey-mac-use
description: 借用户在 Covey 登记的 Mac（devices.json 里的可写设备）静默打开网页：在 Mac 开着的 Chrome / Edge / Brave 里后台开临时标签页读正文、截图、在页面里跑 JS，用完按标签 id 关掉，不抢前台、不拷贝证书或 Cookie。只认本机或企业设备证书、开发机无头浏览器打不开的网页用它；别的插件遇到证书拦截时也会自动转交到这里。一期只有静默档，不操作桌面软件。
---

# Mac Use（静默档网页通道）

经 `covey device run` 在 Mac 上跑系统自带的 `osascript`：在用户开着的浏览器窗口里后台开一个临时标签页，读完按标签 id 关掉，不把浏览器提到前台，不动用户别的标签。在线和锁屏只用只读的 `ioreg` 看。

所有命令都用本目录的脚本（下文写作 `mac_use`）：

```bash
python3 <本 SKILL.md 所在目录>/scripts/mac_use.py <命令>
```

## 先看有哪些 Mac、自检

- `mac_use devices`：列出找到的 Mac（自检记下是 Darwin 的，或名字带 mac 的）和默认用哪台。
- `mac_use browser doctor [--device <别名>]`：逐项查设备登记、ssh 连接（含锁屏状态）、浏览器允许从 ssh 控制、可用窗口、页面 JS 开关和截图权限；缺哪一步直接打印 Mac 上要做的事。
- 还没接入 Mac 时，请用户去网页工作台 设置 › 插件 › Mac Use 的「Mac 设备」页添加（约 3 分钟）；要在话题里做，先问过用户再跑 `mac_use setup --mac-user <Mac 用户名> --register`。Mac 那一侧的步骤原样转给用户，检查点写 `requires_user=true`，不要自己猜着改用户 Mac 上的设置。

## 读网页、截图、跑 JS

```bash
mac_use browser read <URL> [--device <别名>] [--wait-text 文字] [--screenshot <产物目录>/x.png]
mac_use browser shot <URL> --out <产物目录>/x.png
mac_use browser eval <URL> --js '<页面里跑的 JS>' [--keep-tab]
mac_use browser windows
```

- 默认后台读；有的页面在后台不渲染时会临时切到那个标签读一下再切回。`--visible` 切到前面读，`--window-id` 指定窗口（`windows` 看 id）。
- `eval` 要返回对象请 `JSON.stringify(...)`。
- 退出码：0 正常；1 命令用法错；2 页面被条件访问或设备证书拦截；3 要登录；4 Mac 链路或环境没就绪（先跑 `doctor`）；5 浏览器运行失败。
- 加 `--json` 打印一个 JSON 对象，字段固定：`ok`、`engine`（恒为 `mac`）、`device`、`mode`、`status`（`ok`/`blocked`/`login`/`error`）、`title`、`url`、`final_url`、`text`、`screenshot`、`notes`、`error_code`、`hint`；别的插件转交时带 `--from-plugin <插件 id>`。

## 规矩与安全边界

- 不跨机拷贝证书、钥匙串或浏览器 Cookie；Mac 上的登录态只在 Mac 的浏览器里用。
- 在页面里点按钮、填表、以用户身份发消息、删除、花钱或改别人看得到的东西，照 Covey 平常的规矩先问用户。
- Mac 合盖、离线或隧道断了时按 `doctor` 的提示请用户处理，不反复重试。
- 能走接口拿数据的先走接口；开发机无头浏览器能打开的网页不用借 Mac。
