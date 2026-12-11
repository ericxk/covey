# 消息渠道与工作台聊天接入指南

本指南总结接入新聊天软件与工作台原生聊天页的通用工程实践（可对照开源参考实现 `plugins/wechat-ilink/`）。起步命令：

```bash
python3 -B bin/covey_plugins.py new acme-chat --template channel --name "Acme 聊天"
```

## 三层拆解与消息收发

接入聊天平台时，按职责把能力拆到三个正交能力槽，不要把所有逻辑揉进一个入口：

1. **`contributes.channel`（双向对话入口）**：只负责把收到的消息转成 `channel.receive` 通知交给宿主，并响应 `channel.send` / `channel.typing` / `channel.edit` / `channel.react` / `channel.unreact`。回合排队、追问路由、问题卡文本匹配与超长分段全部由宿主 `covey/app/channels/` 统一完成，插件不要重造回合等待循环。
2. **`contributes.connector`（账号连接与读写动作）**：负责 `connector.status`、统一多步登录（`auth.*`）以及按需暴露的只读查询工具和受控写动作。
3. **`contributes.workbench`（`template: "im_chat"`）**：只在需要让使用者在 Covey 网页工作台里直接搜联系人、浏览私聊与群聊记录、回复消息时叠加声明；纯 1v1 机器人对话入口（例如 `plugins/wechat-ilink/`）只需 `channel` + `connector` 即可。

## 并发安全的 NDJSON 通信框架

宿主 `PluginRpcClient` 支持在途并发 RPC，但标准输出只有一条管道。子进程插件必须守住以下规则：

1. **主读循环禁止直接做慢 IO**：主读循环只负责逐行解帧与路由；在读循环里同步执行 HTTP 请求或文件下载会堵死后续 `ping` 心跳，导致宿主 3 击误杀重拉。
2. **串行状态、并发业务**：`initialize`、`shutdown`、`auth.*`、`config.update`、`connection.resumed` 与写操作保持串行；心跳 `ping`、拉会话、拉消息、搜联系人、下载媒体等读操作提交到有界 `ThreadPoolExecutor`（建议 4 到 8 路）并发执行。
3. **单一写锁与帧上限**：所有写入 `sys.stdout` 的帧统一经过一把 `threading.Lock`，防止多线程输出 JSON 帧交错；单帧严格小于 4 MiB。
4. **握手门禁与 `python -I` 兼容**：完成 `initialize` 前收到的业务请求一律返回 JSON-RPC 错误（如 `-32600`）；加载同目录辅助模块必须使用 `importlib.util.spec_from_file_location` 或包相对导入，不能依赖当前目录隐式进入 `sys.path`。

## 多步登录、单活锁与防脏写

1. **统一登录状态机**：通过 `auth.start` / `auth.poll` / `auth.submit` / `auth.cancel` / `auth.logout` 对接宿主状态机，步骤类型限定为 `qr`、`scanned`、`pin`、`fields`、`external_verify`、`device_code`（所有数字验证码统一归为 `pin`，绝不记入日志）。外跳链接或设备码域名必须写入 `permissions.network_hosts`。
2. **单活与让步**：同一账号的长连接或长轮询必须使用非阻塞文件锁（`fcntl.flock`）保证本机单活，避免双连互相顶号或重复消费消息；替代内置渠道时通过 `channel.yields` 声明让步关系，由宿主先停旧再启新。
3. **登出代际号与清缓存**：退出登录、被顶号或切换账号时，立即递增内存里的代际号（丢弃旧账号仍在途的回调写回），并清空内存热缓存与已下载图片缓存，杜绝跨账号串数据。
4. **登录失效信号**：遇到不可恢复的会话失效时，发送 `channel.status`（`state: "needs_auth"`）或以退出码 `3`（`EXIT_AUTH`）退出，宿主会暂停退避重拉并提示重新登录。
5. **退出要插件确认**：设置页点退出时，宿主先把启用中的插件拉起来（`on_call` 插件闲置被回收后也一样）再调 `auth.logout`，插件回成功后才清宿主这边的凭据、显示已退出。插件清不掉自己的登录资料时回 JSON-RPC 错误或 `{"ok": false, "error": "原因"}`，宿主把原因报给用户并保留登录；`auth.logout` 只等 5 秒，删大目录这类慢活放后台做。没实现 `auth.logout` 的插件，宿主只清自己这边。

## 三态回执、幂等与纯文本降级

1. **显式三态 `outcome`**：`channel.send` 与 `channel.edit` 必须显式返回 `outcome` 为 `SENT`、`NOT_SENT` 或 `UNCERTAIN`（不能只返回裸 `{"ok": true}`）。网络超时后不确定对端是否已收到时必须报 `UNCERTAIN`，由宿主停手防重发；明确未发出时返回 `NOT_SENT` 并标明 `retryable` 和 `error_code`。
2. **基于 `ref` 的幂等键**：宿主重试时会保持同一个 `ref` 不变，插件可用 `ref`（分段时追加分段号）派生上游平台幂等键，避免网络抖动造成重复消息。
3. **入站去重与防回声**：入站维护 200 到 300 条滑动窗口去重；过滤机器人或非人类系统发言；使用者自己从手机或桌面端发出的消息只触发工作台静默刷新，绝不增加未读红点或唤醒管家。
4. **媒体超限诚实告知**：遇到超大图、不支持的文件类型或未转写的语音时，在入站事件的 `unsupported_media` 或正文中明确说明，绝不静默丢弃。
5. **纯文本降级**：在 `contributes.channel.capabilities` 中如实声明全部支持项（键名须严格属于 `ChannelCapabilities` 允许集合，由校验规则 `V03` 强制核对）。将 `format: "plain"`、`max_text`、`asks: "text"`、`rich_cards: false` 交给核心 `covey/app/channels/plain_presenter.py` 统一处理围栏安全切分与文本审批，插件只在平台有特有渲染缺陷时做最小清洗。
6. **冒名账号渠道与外部会话隔离**：若插件以用户本人账号发信（而不是独立机器人 1v1 私聊），应在 `contributes.channel.capabilities` 声明 `"impersonates_owner": true`，并在 `channel.receive` 上报 `audience`（`"self"` 表示与自己对话的自聊会话，`"external"` 表示与他人私聊或群聊）和 `chat_title`（来源会话标题）。宿主据此在外部会话里自动隔离等待确认、高危提问、代发草稿、停止和报错等中间态（私密落官方机器人私聊或网页工作台），只在任务彻底完成后把最终答复发回原会话，且仅对 `kind="answer"` 的最后一段附一次尾标，插件不要重复追加尾标。

## 工作台原生聊天与页面模板

若渠道插件叠加了 `contributes.workbench`（支持 `im_chat`、`inbox_source`、`external_link`、`list_detail`、`dashboard` 5 种受控模板，禁用任意 HTML/iframe），实现 `im_chat` 时应遵循 4 条体验基线：

1. **消息严格从旧到新**：`im.messages` 必须按时间从旧到新返回，且 `latest_msg_id` 取末条消息；即使上游平台接口默认按最新倒序翻页，也须在插件层翻转后再返回。
2. **热缓存与限流让路**：会话列表、消息和联系人读取建议采用本地热缓存（新鲜期直返；短时间过期先返旧数据再后台刷新；收到实时事件标脏的会话不返回旧缓存；同键并发请求合并去重），预热会话数设硬上限并在上游限流时主动让路。
   - 用户在页面上点刷新时 `im.chats` 会带 `force_refresh: true`：这一次跳过新鲜期直接重拉上游（可以设几秒冷却防连点）；回包可带 `summary`（按全部会话算的未读、@我等计数，蛇形命名、非负整数），页面用它画页签数字。
3. **安全看图协议 `im.media`**：图片下载到插件专属数据目录的 `media-cache/` 子目录，限制单图大小上限（建议 20 MiB）、只放行 PNG/JPEG/GIF/WebP、使用分段锁避免同一张图并发重复下载、单次下载超时（如 25 秒）严格小于宿主 30 秒 RPC 超时，并定期按容量与天数做 LRU 清理。
4. **只读绝不改已读红点**：声明 `read_never_marks_read: true` 时，浏览会话、翻页、查群成员和看图均不得调用任何会清除平台已读红点的接口，只通过 `workbench.dirty` 通知工作台静默刷新。
5. **话题群卡片与统一话题抽屉（`topic_threads`）**：声明 `topic_threads: true` 时，通过 `im.threads` 返回话题列表（每条含 `thread_id`、`root_message`、最多 5 条 `preview_replies` 与可选 `system_notices`），通过 `im.thread_messages` 返回话题主贴与按位次正序排列的全量回复；发新话题复用 `im.send(topic_title)`，话题内回复复用 `im.reply(thread_id, sync_to_chat)`，并在插件侧按群模式校正上游线程标记。
6. **纯本地消红点（`local_mark_read`）**：声明 `local_mark_read: true` 时，`im.mark_read` 只更新插件本地已读游标并折算有效未读与全局非静音未读总数 `total_unmuted_unread`，严禁向原平台发送任何已读回执；更新后经 `workbench.dirty` 与回执刷新侧栏角标。

## 上线前一致性验证

渠道插件合入或打包前，务必跑通黑盒一致性检验：

```bash
python3 -B bin/covey_plugins.py validate plugins/acme-chat
python3 -B bin/covey_plugins.py test plugins/acme-chat
python3 -B bin/covey_plugins.py test plugins/acme-chat --conformance
```

`--conformance` 会以 `python -B -I` 启动真实子进程，依次验证握手前拒绝请求、`initialize` 返回 `ok: true`、畸形 JSON 返回 `-32700`、未知方法返回 `-32601`、`channel.send` 返回合法三态 `outcome`、2 路并发 `ping` 在 2 秒内回包，以及收到 `shutdown` + EOF 后 5 秒内以退出码 0 退出。
