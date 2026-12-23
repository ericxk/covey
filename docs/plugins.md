# Covey 插件开发总手册

Covey v1 插件是一套进程隔离、清单驱动、可离线打包分发的扩展机制。绝大多数新能力（模型网关、消息渠道、工具技能、连接器、ACP Agent、后台监控、工作台页面）都应优先做成标准 v1 插件，而不是直接改动核心代码或新增传统 `extensions/` 扩展。

协议字段、错误码与 RPC 方法速查见 [Covey v1 插件协议速查](plugin-protocol.md)（核心表格由 `scripts/plugin_schema_doc.py` 从代码自动生成）。

## 架构原则

1. **不反向导入核心**：插件目录完全自包含，不导入 `covey.*`、`extensions.*` 或其他插件的代码，确保任意插件都能独立测试、独立打包，未来也能随时拆到独立仓库维护。
2. **能不常驻就不常驻**：能用 `runtime: null`（纯声明式技能、stdio MCP、模型网关、额度探针、按轮拉起的 ACP Agent）解决的能力，就不起常驻子进程，把内存和进程监管成本留给真正需要长连接或持续巡检的场景。
3. **默认零配置与声明式权限**：宿主不启动插件代码即可读取 `covey-plugin.json`，先向使用者展示外联域名、本机目录、连接权限和风险提示；插件默认不声明 `configuration` 表单，能自动探测或有唯一合理默认值的参数全部内聚在代码里，独立 `settings_pages` 的结构化状态存入 `COVEY_PLUGIN_DATA_DIR`，不与底部平铺配置重复（由 `V14` 静态校验强制拦截）；密钥始终由宿主加密管理，不落明文配置。
4. **持久数据与本机缓存分层**：业务配置、数据库和用户数据留在 `COVEY_PLUGIN_DATA_DIR`；可重建缓存、本机配置（`XDG_CONFIG_HOME`）、媒体缩略图、探活结果、短路径临时文件（`TMPDIR`，留足 `AF_UNIX` 套接字余量）与运行日志统一写入宿主预建的 `COVEY_PLUGIN_CACHE_DIR`、`XDG_CONFIG_HOME`、`TMPDIR` 与 `COVEY_PLUGIN_LOG_DIR`，避免把高频可重建写入打到共享网络盘。
5. **共性坑进模板和机检**：反复踩过的工程坑优先沉淀进脚手架模板和 `covey plugins validate` / `--conformance`，不靠口头约定防回归。

## 能力槽选型决策树

接入一个新需求前，按下面三步在 30 秒内确定插件形态、脚手架模板以及是否需要改动核心：

```mermaid
flowchart TD
    Q1["1. 是否必须在服务启动前介入（开机托管、部署租户参数或退役包接管）？"]
    Q1 -->|是（极少数部署基础能力）| EXT["放进隐藏扩展壳，不出现在插件中心"]
    Q1 -->|否（业务与生态能力）| Q2["2. 需要常驻长连接、后台持续巡检或工作台实时 RPC 吗？"]

    Q2 -->|不需要（runtime: null，首选）| N1{"属于哪类无常驻能力？"}
    N1 -->|教 AI 调本地命令或脚本| T_TOOL["contributes.declarative（模板：tool）"]
    N1 -->|暴露结构化只读/写工具集| T_MCP["contributes.mcp_servers（模板：tool + MCP）"]
    N1 -->|接新大模型网关或协议中继| T_GW["contributes.model_gateways + quota_source（模板：model-gateway）"]
    N1 -->|接独立 Coding Agent 运行时| T_ACP["contributes.acp_agent（模板：acp-agent）"]
    N1 -->|话题右侧栏不连外网的领域面板| T_PANEL["contributes.panels（模板：panel）"]
    N1 -->|工作台放一个外部网页入口| T_LINK["contributes.workbench external_link（纯清单声明）"]

    Q2 -->|需要独立子进程| R1{"核心交互形态是什么？"}
    R1 -->|双向聊天入口| T_CH["contributes.channel + connector（模板：channel）"]
    R1 -->|工作台原生聊天/收件箱/列表/看板| T_WB["在渠道或连接器上叠加 contributes.workbench"]
    R1 -->|外部数据源或按需读写工具| T_CONN["contributes.connector（模板：connector，闲置回收）"]
    R1 -->|后台巡检并主动推送系统告警| T_MON["contributes.background_monitor（模板：background-monitor）"]

    R1 -->|现有能力槽都装不下| Q3["3. 对照加能力槽的四道门槛判断"]
    Q3 -->|全部满足| SLOT["先在开源核心加能力槽、补模板与自动文档，再写业务插件"]
    Q3 -->|仅单点需求| WORKAROUND["先用 declarative 技能或 connector 落地，不提前扩核心"]
```

### 全部 12 项 `contributes` 能力槽对照表

下表覆盖 `covey/core/plugin_manifest.py` 中 `KNOWN_CONTRIBUTES_KEYS` 的全部能力槽，并由 `PluginSpecSyncTest` 与 `tests/golden/plugin_spec_map.json` 双向核对：

| 能力槽 | 载体与激活 | 推荐脚手架模板 | 实战指南 | 适用场景 |
| --- | --- | --- | --- | --- |
| `contributes.channel` | 子进程 `on_startup` | `channel` | [渠道与聊天指南](plugin-guides/channel-im.md#三层拆解与消息收发) | 双向消息渠道入口（收消息入管家或话题、按三态回执发回复） |
| `contributes.connector` | 子进程 `on_call` / `on_startup` | `connector` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#连接器与外部数据源) | 账号登录态、只读收件箱摘要、受控读写连接器 |
| `contributes.declarative` | `runtime: null` | `tool` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#技能与提示词工具) | 技能目录（`SKILL.md`）与提示词片段，不常驻内存 |
| `contributes.mcp_servers` | `runtime: null`（按轮拉起） | `tool` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#stdio-mcp-工具集) | 通过 stdio 向 Harness 暴露结构化只读或写门控工具集 |
| `contributes.acp_agent` | `runtime: null`（按轮拉起） | `acp-agent` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#acp-agent-运行时) | 接入独立 ACP Coding Agent 与模型列表命令 |
| `contributes.quota_source` | `runtime: null`（短命令） | `model-gateway` | [模型网关指南](plugin-guides/model-gateway.md#额度探针与静默退避) | 定时拉取额度快照，支持未配置 `absent` 静默退避与 Claude 额度池联动 |
| `contributes.model_gateways` | `runtime: null`（静态或短命令） | `model-gateway` | [模型网关指南](plugin-guides/model-gateway.md#三种网关接入形态) | 静态多租户网关、短命令动态路由网关或 Claude 回合协议中继 |
| `contributes.background_monitor` | 子进程 `on_startup` | `background-monitor` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#后台监控与主动告警) | 后台定时巡检外部服务状态，并通过 `host.alert.*` 主动告警与原地恢复 |
| `contributes.workbench` | 叠加在子进程或纯链接声明上 | 无单独模板（叠加声明） | [渠道与聊天指南](plugin-guides/channel-im.md#工作台原生聊天与页面模板) | 工作台原生页面（`im_chat`、`inbox_source`、`external_link`、`list_detail`、`dashboard`） |
| `contributes.settings_pages` | 叠加在子进程插件上 | 无单独模板（叠加声明） | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#设置子页与详情配置行) | 在网页设置中声明最多 4 个受控子页（禁止自定义 HTML/iframe） |
| `contributes.detail_rows` | 任意含 `configuration` 的插件 | 无单独模板（布局声明） | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#设置子页与详情配置行) | 从配置 Schema 挑出 1 到 4 组关键字段，在插件详情页支持就地编辑 |
| `contributes.panels` | `runtime: null` 或叠加子进程/MCP | `panel` | [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#沙箱面板槽) | 话题右侧栏不连外网的沙箱面板（包内静态装配 ≤ 512 KiB，可搭配确认补充或按需后端） |

## 安全边界与权限模型

1. **外联与目录白名单**：外联域名须以纯域名写在 `permissions.network_hosts`；需要复用本机家目录下已有工具目录时通过 `permissions.host_dirs` 声明（宿主拒绝 `.ssh`、`.gnupg` 及越出家目录的符号链接）；仅需只读访问家目录的插件可声明 `permissions.home_read`。
2. **凭据与提权审阅**：密钥和登录连接凭据加密保存在宿主目录，安装和升级前由 `permissions_digest()` 计算权限变化；若新版扩大了权限（如新增外联域名、新增 `system_alerts`、新增沙箱面板或面板四项原子权限 `panel_open`/`panel_topic_read`/`panel_confirm_steer`/`topic_backend_steer`、放宽写确认级别，或工作台聊天入口新增会改动原平台的能力：`send_text`、`send_image`、`send_file`、`forward_message`、`recall_own_message`、`edit_own_message`、`set_chat_pin`、`set_chat_mute`），宿主会给出明确的提权警告并等待确认。工作台聊天入口的读写能力位和对应的插件方法见[聊天互动](plugin-guides/channel-im.md#聊天互动合并转发表情图已读状态转发撤回与编辑)和[会话标记、音视频、资料卡与置顶免打扰](plugin-guides/channel-im.md#会话标记音视频资料卡与置顶免打扰)。
3. **非官方协议显式提醒**：依赖非官方协议的插件必须设置 `official_protocol: false` 并填写人话 `risk_notice`，安装预览会高亮展示风险说明。
4. **隐私红线**：`covey plugins validate` 内置 `V08` 通用隐私扫描，自动拦截真实平台 ID、私网 IP、常见令牌形状、真实邮箱和个人路径；确实属于规则示例或假数据时可用行内 `# privacy: allow <原因>` 显式豁免。

## 五步标准开发流

```bash
# 1. 按决策树选择模板生成自包含骨架（可选 --with-market-meta 生成市场元数据）
python3 -B bin/covey_plugins.py new my-plugin --template model-gateway --name "示例网关"

# 2. 跑 V01-V09 / V11-V14 静态校验（清单、python -I 隔离、技能预算、面板静态包、配置极简检查、隐私与打包回环）
python3 -B bin/covey_plugins.py validate plugins/my-plugin

# 3. 跑插件自带隔离单测（python -B -I 环境，屏蔽宿主 PYTHONPATH 与 COVEY_*）
python3 -B bin/covey_plugins.py test plugins/my-plugin

# 4. 跑 V10 黑盒协议一致性校验（常驻进程握手/错码/回执/并发 ping/退出，以及声明的短命令、网关适配器与额度快照探活）
python3 -B bin/covey_plugins.py test plugins/my-plugin --conformance

# 5. 安装到本机数据根试跑（先验证，不修改源码仓；可加 --dry-run 仅预览）
python3 -B bin/covey_plugins.py dev-install plugins/my-plugin
```

## 静态市场打包与校验

需要发布到开源官方市场或团队私有静态市场时，用 `scripts/pack_plugin.py` 生成可复现的 `.tar.gz` 归档与 `covey-plugins.json` 索引。打包会自动排除插件根目录下的 `tests/` 和 `market-meta.json`，并在落地后立刻做一次安全解压和 11 字段清单回环核验：

```bash
python3 -B scripts/pack_plugin.py plugins/my-plugin \
  --out-dir plugins/market/packages \
  --index-out plugins/market/covey-plugins.json \
  --base-url packages \
  --tags gateway,llm

# 离线核验已提交索引与压缩包 SHA-256、体积及 11 字段完全一致
python3 -B scripts/pack_plugin.py \
  --verify-index plugins/market/covey-plugins.json \
  --packages-dir plugins/market/packages
```

## 实战场景指南与规范演进

- [模型网关与额度源接入指南](plugin-guides/model-gateway.md)：多租户网关、短命令适配器、`turn_relay`、额度探针与防穿透验收。
- [消息渠道与工作台聊天接入指南](plugin-guides/channel-im.md)：三层拆解、并发 RPC、多步登录、三态回执、热缓存看图与纯文本降级。
- [生态能力映射与加能力槽的门槛](plugin-guides/ecosystem-and-slots.md)：工具技能、MCP、连接器、ACP Agent、后台监控、设置扩展及何时在核心加新的能力槽。

如果遇到现有能力槽或协议字段无法覆盖的通用需求，先对照 [生态与能力槽指南](plugin-guides/ecosystem-and-slots.md#何时扩展新能力槽) 核对四条准入标准；满足条件时先在核心加能力槽并同步刷新自动文档、指南、映射清单和校验规则，不往业务侧塞临时补丁。
