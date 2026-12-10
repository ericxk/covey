# mac-use（Mac Use）

借你在 Covey 登记的 Mac 静默打开要本机或企业设备证书的网页。标准 Covey v1 插件：随包技能 `skills/covey-mac-use` 给话题里的 Agent 用；按需运行时 `run.py`（`on_call`，闲置 600 秒由宿主回收）提供设置页「Mac 设备」。只用标准库，不导入 `covey.*`。

1.0.0 只有**静默档**：经 `covey device run` 在 Mac 上跑系统自带的 `osascript`，在你开着的 Chrome / Edge / Brave 窗口里后台开临时标签页读正文、截图、跑 JS，用完按标签 id 关掉；不把浏览器提到前台，不动你别的标签，不跨机拷贝证书或 Cookie。操作桌面软件的桌面操控档要在 Mac 上装一个常驻助手，放在下一版。

## Mac 那一侧要什么

- 远程登录、开发机专用钥匙的公钥、（经反向隧道接的）一条带 `RemoteForward` 的 ssh；
- 浏览器里勾上「允许 Apple 事件中的 JavaScript」，第一次从 ssh 控制浏览器时在弹窗里点允许；
- 截图另要屏幕录制权限，只读正文用不到。不要辅助功能，也不要完全磁盘访问。

在线和锁屏只用只读的 `ioreg -n Root -d1` 看（限时 8 秒）：不在 ssh 会话里问 System Events，非图形会话里问它会一直卡到超时。

## 设置页 `mac_use`

- 自动列出 `devices.json` 里的 Mac：设备自检记下系统是 Darwin 的，或还没自检过、名字或标题带 mac 的。每台一行，显示能不能用、锁屏状态和浏览器偏好；行内能改浏览器、选窗口提示词、是不是办公主力机，能单独重新检查。
- 页头选默认用哪台 Mac 开网页（别的插件转交过来、或话题里没指定设备时用它）。
- 一台 Mac 都没有时静默待命：不连 ssh、不跑自检、不报红，只给添加表单和 Mac 那一侧的步骤。
- 添加 Mac：填设备名（默认 `office-mac`）、Mac 用户名、隧道端口（默认 2222），在开发机生成专用钥匙 `~/.ssh/covey_office_mac`（已有就沿用）、往 `~/.ssh/config` 加同名 Host、把这台 Mac 登记成可写设备，然后展示公钥和 Mac 侧步骤。
- 偏好存在 `<数据根>/plugins/config/mac-use.json`：

```json
{
  "default_browser_device": "office-mac",
  "devices": {
    "office-mac": {"mode": "silent", "app": "auto", "window_hint": "", "is_workstation": true, "mac_user": "me", "port": 2222}
  }
}
```

自检、接入以子进程跑 `mac_use.py`，`HOME` 用宿主给的真实家目录（`permissions.home_read`），数据根和状态目录用 `initialize` 下发的（`permissions.local_data`），所以和话题里 Agent 用的是同一份 ssh 配置和偏好。自检放后台、按设备缓存 60 秒，单次请求不撞宿主 15 / 20 秒的上限。

## 转交契约（给别的插件调用）

别的插件（例如开发机上的内网浏览插件）在网页被设备证书拦下时，可以不导入本插件任何代码，直接以子进程调用它：

1. 发现：`covey plugins status mac-use --json` 里 `ok` 且 `plugin.enabled` 为真；入口固定在 `<数据根>/plugins/active-skills/mac-use-covey-mac-use/scripts/mac_use.py`（核心启用或升级时会改指向当前版本）。
2. 调用：

```bash
python3 <入口> browser read|shot|eval <URL> \
  [--device ALIAS] [--wait-text ...] [--timeout ...] [--max-chars ...] \
  [--out PATH] [--screenshot PATH] [--js EXPR] \
  [--keep-tab] [--visible] [--window-id ID] \
  --from-plugin <调用方插件 id> --json
```

3. 结果：标准输出一个 JSON 对象，成功和出错是同一组字段：`ok`、`engine`（恒为 `mac`）、`device`、`mode`、`status`（`ok` / `blocked` / `login` / `error`）、`title`、`url`、`final_url`、`text`、`screenshot`、`notes`、`error_code`、`hint`；成功时另有 `eval`、`window`、`closed`、`kept_tab`、`screen`，带了 `--from-plugin` 时回写 `from_plugin`。
4. 退出码：`0` 正常；`1` 命令用法错；`2` 页面被条件访问或设备证书拦截；`3` 要登录；`4` Mac 链路或环境没就绪（`error_code` 如 `no_mac_device`、`device_not_registered`、`tunnel_down`、`device_offline`、`browser_not_running`、`not_authorized`）；`5` 浏览器运行失败（如 `mac_timeout`、`browser_failed`、`busy`）。

同一台 Mac 同时只让一个调用动浏览器：锁在插件数据目录下按设备分开（`device-<别名>.lock`），不同的 Mac 互不等。

## 测试

`tests/` 是本插件自带的隔离单测：`test_mac_use_cli.py` 用假的 `covey` 命令模拟 `covey device run|get` 测命令行，`test_mac_use_runtime.py` 测设置页运行时，用 `covey plugins test plugins/mac-use` 跑；`mac_browser.js` 只能在真 Mac 上跑，这里只查它的语法（有 node 时）和几条硬规矩。核心仓库的 `tests/test_mac_use_plugin.py` 另查清单、V01–V11、协议一致性、官方市场归档和转交契约。
