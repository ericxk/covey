# 配置

本文写给部署机器人的人：机器人从哪几处读配置、每个可选功能怎么打开、全部环境变量和参数。旧配置还能不能用见[已下线的功能与旧配置](legacy.md)，服务怎么注册、部署和维护见[运维指南](operations.md)，排障见[排障](troubleshooting.md)，各 Harness 的参数见 [Harness 说明](harnesses.md)。

## 开关速查

可选功能都靠服务清单里的环境变量开关。下面几张表回答“我这个机器人开了什么、还能开什么”；每个开关的全部取值和细节在后文各节和[一览](#环境变量与选项一览)里。

### 默认已开

下表这些功能，代码里不设变量就是开的：新装的服务、装这个版本之前注册的服务都一样，清单里没写它们也开着；写了 `0`（早晚汇总写 `off`）才关，写 `1` 也照样是开。`./install` 只往服务清单里写飞书 SDK 的两个开关（`core/switches.py` 的 `INSTALL`，见表末和[飞书 SDK 与直连](#飞书-sdk-与直连)）；没有 Claude Code、只有 Codex 或 Antigravity 调通时也一样，见[安装 · 没有 Claude Code 时](install.md#没有-claude-code-时)。服务清单里已经设了的照旧生效，所以升级前后行为不变的只有设过的那些；没设过的老服务升级后会多出这些功能，见[升级 · 这个版本起默认开的功能](deploy.md#这个版本起默认开的功能)。

| 功能 | 开关 | 怎么确认开着 | 怎么关 |
| --- | --- | --- | --- |
| [管家](#管家) | `COVEY_BUTLER`（不设即开） | 私聊发一句话由管家回答或开话题；设置卡「模型」页有管家一段。管家没选 Harness 时用 Claude Code，没启用 Claude Code 时用启用了的 Codex 或 Antigravity（再没有时 DeepSeek Harness）；设置卡「模型」页的“管家”一段可换；选的 Harness 没启用时私聊照旧开话题 | `COVEY_BUTLER=0` |
| [专项](projects.md) | `COVEY_PROJECTS` | 管家把长期要跟进的事开成专项时，私聊出现专项卡 | `COVEY_PROJECTS=0`（下面专项的几个开关跟着没用） |
| [整理专项](#整理专项)（只提议） | `COVEY_PROJECT_TIDY`（不设是 `suggest`；要专项开着） | 话题多了以后私聊出现“建个专项？”的提议卡；看板卡上有「整理专项」 | `COVEY_PROJECT_TIDY=off` |
| [到点回来看](usage.md#到点回来看) | `COVEY_REVISIT`（看和取消在菜单「看板」） | 话题要等训练、CI 这类外部的事时，这一轮说好几点回来看就结束，到点自己再起一轮；菜单「看板」里有“到点回来看”一组 | `COVEY_REVISIT=0` |
| [周期任务](usage.md#周期任务) | `COVEY_SCHEDULES`（在网页「周期任务」或对管家说建、改、停） | 每个工作日 9 点这类固定时间，Bridge 自己起管家一轮去做一件事，管家判断交给谁；网页侧栏多一行「周期任务」（管家开着才有） | `COVEY_SCHEDULES=0` |
| [记忆](#记忆) | `COVEY_MEMORY` | 你在话题里说的长期要求一轮结束后记下，答案卡底部露一行和“不对”“改”（有网页时）按钮；设置卡多「记忆」标签 | `COVEY_MEMORY=0` |
| [记忆自己长](#记忆) | `COVEY_MEMORY_LEARN`（要 `COVEY_MEMORY` 开着） | 你自己的一轮里说了“以后、别再、记住”这类话，一轮结束后 Bridge 用辅助模型读一遍你的话，长期要求记下（答案卡上一行“记下了”带“不对”；处处适用的先在当地生效、同时进待审核问管不管全局，涉及部署、删除这类事的采纳前不生效）；每轮的记忆块末尾多一行查记忆的命令 | `COVEY_MEMORY_LEARN=0`（`COVEY_MEMORY=0` 时也跟着关） |
| [知识条目](#知识条目与历史搜索) | `COVEY_KNOWLEDGE` | 管家“记一下”的规则和查以前做过的事的顺序；`COVEY_MEMORY=0` 时话题自己读写知识条目；汇总多“新记的知识”一节 | `COVEY_KNOWLEDGE=0` |
| [专项的进阶](projects.md#使用者概览) | `COVEY_PROJECT_AUTOWAKE`、`COVEY_PROJECT_ASK`、`COVEY_PROJECT_MEMORY`、`COVEY_TOPIC_FIRST`（都要专项开着） | 依次是：话题一轮结束就叫醒负责人（负责人多跑几轮，多花些 token）；专项停住时发卡问你继续、收尾还是停；专项有自己的记忆和资料库；[话题优先](projects.md#话题优先)（话题自己闭环、几条线互相咬合才开专项、专项话题也能到点回来看、默认不扣留分流） | 各设成 `0` |
| [等你的事补卡](architecture.md#等用户的账) | `COVEY_LEDGER_RECONCILE`（默认每 300 秒） | 要你回答的问题卡没发出去时，几分钟内自动补发到它的话题（最多 3 次）；补发了几次、发出几次见设置卡「诊断」和 `bin/covey_ledger.py` | `COVEY_LEDGER_RECONCILE=0`（只记账不补发也不起线程） |
| [早晚汇总](#早晚汇总) | `COVEY_DIGEST_TIMES`（不设是 `09:30,21:30`，按 Asia/Shanghai） | 到点在私聊发汇总卡；菜单「看板」随时点开看现在等你、停住、在做的事；整理专项的定时、晚间的记忆整理也按这两个时间 | `COVEY_DIGEST_TIMES=off`（也认 `0`、`no`、`none`、`false`；菜单「看板」照旧在） |
| [手上的事与话题看板](#手上的事与话题看板) | `COVEY_PINNED_OVERVIEW`、`COVEY_PINNED_TOPICS`（话题自动 Pin 要「手上的事」也开着） | 私聊置顶一张「手上的事」；话题自动把等你、在做、有结果的话题 Pin 上。要应用有置顶权限和“消息已读”事件，缺了「飞书应用待补」卡会提示 | 各设成 `0` |
| [同时做几件事](butler.md#同时做几件事) | `COVEY_BUTLER_TRACKS` | 管家在做一件事时，你的下一句可以并进去或另起一件，不用等 | `COVEY_BUTLER_TRACKS=0` |
| [派发卡](#派发卡) | `COVEY_DISPATCH_CARD` | 管家把事转给已有话题后，你的提问下面挂一张实时刷新的卡 | `COVEY_DISPATCH_CARD=0` |
| 派出的事转成专项 | `COVEY_PROJECT_UPGRADE`（不设是 `butler`；要专项和派发卡开着） | 管家派出去的话题要长期跟进时，能静默转成专项。说明见[专项 · 使用者概览](projects.md#使用者概览) | `COVEY_PROJECT_UPGRADE=off` |
| [转成专项提醒](projects.md#转成专项提醒) | `COVEY_PROJECT_NUDGE`（要专项开着） | 普通话题在串里越做越大（做了至少 2 轮且上下文到 55 万 token、连续 2 轮每轮超过 30 分钟、或从写文档变成几轮都在改代码建 MR 跑实验；只在用户在场的轮后看，叫醒轮和刚部署的轮不提）时，话题串里出一张“转成专项？”卡，点「转成专项」才转；一个话题只提醒一次 | `COVEY_PROJECT_NUDGE=0` |
| [管家规则](#管家规则) | `COVEY_BUTLER_RULES` | 管家只快答和分派：几秒能答完的直接答，要查、要跑、要改的派给话题，只告诉你放到哪个 T 号 | `COVEY_BUTLER_RULES=0` |
| [新话题带上最近话题的要点](#新话题带上最近话题的要点) | `COVEY_WORKSPACE_GISTS`（不设是 3；话题要点要整理专项开着才有） | 新话题第一轮的规则多一块同工作区最近 3 个话题的要点；设置卡「能做什么」有这一行 | `COVEY_WORKSPACE_GISTS=0` |
| [飞书 SDK 收消息、写卡片](#飞书-sdk-与直连) | `COVEY_EVENT_TRANSPORT=sdk`、`COVEY_CARD_TRANSPORT=sdk`（`./install` 写；服务的 Python 里没有飞书 SDK 时安装器先用 pip 装 `lark-oapi`，装不上就不写，照旧走 lark-cli，最后几行会说） | `bridge.log` 有 `event-websocket`；收下的消息和点击处理完之前记在状态目录的 `event-spool/`，重启、部署时还没处理的下次启动补处理 | 两个都设成 `cli` |
| 撤回与编辑 | `COVEY_SOURCE_WATCH`（默认开） | 撤回一条已变成任务的消息，任务跟着停；编辑后任务收到改后的内容 | `COVEY_SOURCE_WATCH=0` |
| [任务在跑时发的话补充给它](usage.md#追问排队与并行) | `COVEY_TOPIC_STEER`（默认开） | 话题里任务在跑时发一句，你那句话上加一个 ✅ 表情（DONE），并在任务卡状态行写明“已补充”或“没送到”，不再每条发补充回执卡，也不再排成下一轮 | `COVEY_TOPIC_STEER=0`（照旧排成下一轮） |
| [追问只发答案卡](usage.md#追问排队与并行) | `COVEY_QUICK_ANSWER_SECONDS`（默认 10） | 话题里追问一句、它不用工具几秒内就答完时，串里只有答案卡，没有任务卡 | `COVEY_QUICK_ANSWER_SECONDS=0`（每轮先出任务卡） |
| [直答话题](usage.md#直答话题) | `COVEY_AGENT_COMMAND=1`（默认关） | 在机器人所在的会话里发 `/agent 要做的事` 单开一个话题：不经管家、不出启动卡和任务卡，你那句话上只有表情（OnIt，做完 DONE，没做完 CrossMark），答案直接回在它下面的话题串里。扩展以你本人身份在任意会话收 `/agent` 时不要再开它，否则同一句话会被接两次 | 不设或 `0` |
| [夜里不打扰](usage.md#早晚汇总) | `COVEY_QUIET_HOURS`（没设时按早晚汇总的时间，默认就是 21:30 到 09:30；汇总只有一个时间或关了时没有） | 夜里不严重的机器告警、账号与额度的提醒、定时自动升级升完的那句话攒到早上再发（整理专项的提议卡当场发，只有旧版本夜里扣下的早上补发） | `COVEY_QUIET_HOURS=off` |
| [连着做完的回带合成一条](butler.md#结论回到顶层) | `COVEY_RELAY_MERGE_SECONDS`（默认 20，要管家开着） | 别的话题还在做时，“完成”的回带等 20 秒，这期间做完的合成一张「N 个话题做完了」 | `COVEY_RELAY_MERGE_SECONDS=0`（每条马上发） |
| [自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | `COVEY_APP_CHECK`（默认开） | 应用缺权限、事件或菜单时私聊出现「飞书应用待补」卡 | `COVEY_APP_CHECK=0` |
| [子 Agent 守则](harnesses.md#claude-code) | `COVEY_CLAUDE_HOOKS`（默认开） | Claude Code 的子 Agent（Explore 除外）开工时带上四句守则；子 Agent 调 Bridge 的工具（开话题、转交）被拒；管家这一轮自己调满 6 次别的工具时被提醒一次交给话题 | `COVEY_CLAUDE_HOOKS=0`（不注册这些 hook，和原来一样） |
| [规则放在系统级](architecture.md#续接轮的规则) | `COVEY_SYSTEM_RULES`（默认开） | 四个核心 Harness 的桥接规则放在系统级（Claude Code 的 `--append-system-prompt`、Codex 新线程的 `developerInstructions`、dsh 的 patch、agy 私有主目录的 `GEMINI.md`），续接轮消息里不再整份重发、压缩也压不掉；会话里是旧版时在消息里补发一次新版；任务记录多 `rules_sent`、`compactions`，负责人轮多 `session_rebuild_reason` | `COVEY_SYSTEM_RULES=0`（规则回到用户消息，和原来一样；每轮现读，不用重新部署） |
| [欢迎卡](usage.md#第一次使用) | `COVEY_WELCOME`（默认开） | 新部署第一次启动后私聊里有一张「欢迎使用 Covey」卡；升级前已在用的部署不发 | `COVEY_WELCOME=0` |
| [限流和临时故障后自动继续](reference.md#自动重试) | `COVEY_AUTO_RETRY_LONG`（默认开） | 限流后的自动重试最久等约 3 小时（Claude 说了恢复时间就等到那时），529/5xx/断连也自动重试几次，每次另加 0–30 秒随机；任务卡上写着几点自动继续 | `COVEY_AUTO_RETRY_LONG=0`（照旧限流只重试两次、临时故障不重试、没有随机） |
| [几个话题同因停下的合并提示](reference.md#自动重试) | `COVEY_LIMIT_NOTICE`（默认开） | 几个话题差不多同时因限流或临时故障停下、各自排好自动重试时，私聊里多一条提示，列出每个话题几点继续 | `COVEY_LIMIT_NOTICE=0`（没有这条提示，各话题的任务卡照旧） |
| [账号与额度](quota.md) | `COVEY_QUOTA`（默认开） | 扩展给了额度来源、数据根有 `quota-sources.json` 或配了两个以上 agy 号时，Bridge 每分钟看一次额度来源，快照存在状态目录 `quota/`；号池用完时失败卡写清几点恢复，6 小时内到点自动接着做 | `COVEY_QUOTA=0`（不读额度来源、不问网关，失败卡照旧） |
| [别人私聊时回一句](usage.md#基本概念) | `COVEY_STRANGER_REPLY`（默认开） | 让同事私聊你的机器人：他收到“这是你的个人助手，只处理你的消息”，同一个人每天最多一次；设了 `COVEY_INVITE_URL` 时后面带上安装说明的链接 | `COVEY_STRANGER_REPLY=0`（照旧不回） |
| [群里被 @ 时带上前面的聊天](reference.md#群聊) | `COVEY_GROUP_CONTEXT`（默认开） | 群里 @ 机器人开新话题时，这条消息之前的几条群聊（话题串里的、或群里最近的）一并交给模型；群里最近的要应用有 `im:message.group_msg`，没有时只记一行日志、不带 | `COVEY_GROUP_CONTEXT=0`（和以前一样只有这一条和被回复的那条） |
| [机器人停了告诉你](operations.md#机器人停了会告诉用户) | `COVEY_DOWN_NOTICE`（默认开） | Manager 连续 3 次拉不起机器人、启动出错持续 2 分钟，或机器人 10 分钟收不到飞书消息时，私聊里收到一条“⚠️ 机器人没起来…”，好了再收到一条“✅ 机器人恢复了” | `COVEY_DOWN_NOTICE=0` |
| 菜单「看板」 | 没有开关 | 机器人菜单里一直有「看板」，应用里还没有这一项时「飞书应用待补」卡会补上（见[看板](usage.md#看板)） | 不能关 |
| 飞书 `/` 面板旧菜单斜杠命令 | `COVEY_MENU_SLASH_COMMANDS`（默认开） | 飞书 `/` 面板保留 `/usage`、`/board`、`/proxy`、`/settings` 4 个旧菜单斜杠命令（`/proxy` 仅在启用代答发送器时出现）；关闭后停用并在同步时清掉线上这组旧斜杠命令，保留 `/p` 与活跃专项直达命令 | `COVEY_MENU_SLASH_COMMANDS=0` |
| 飞书 `/` 面板活跃专项直达命令 | `COVEY_PROJECT_SLASH_TOP`（默认 10，范围 0 到 10；要专项开着） | 飞书 `/` 面板按最近有活动时间（含负责人与成员话题最新进展）自动同步前 N 个非取消专项（含近 14 天刚收尾）的 `/p_<...>` 直达命令；`0` 表示不同步，私聊仍可用 `/p` | `COVEY_PROJECT_SLASH_TOP=0` |
| [代发](proxy.md#代发) | `COVEY_OWNER_SEND`（默认开） | 只在有代答发送器时才有：话题能起草“以用户身份发出”的消息，用户在卡上确认后发 | `COVEY_OWNER_SEND=0` |
| [代答发前检查](proxy.md#发前闸门)（只记） | `COVEY_PROXY_REPLY_CHECK`（默认 `count`） | 只在有代答发送器时才有：回复里有本机路径、内部编号、像密钥的字符串、没填的占位符时，`bridge.log` 有 `proxy reply check`，`<state>/proxy/reply-checks.json` 计数；回复照常发。设 `hold` 才拦 | `COVEY_PROXY_REPLY_CHECK=off` |

### 推荐打开

不需要别的东西，设上变量、重新注册就有。

| 功能 | 开关 | 打开后多什么、怎么确认 |
| --- | --- | --- |

### 按需打开

要额外准备东西，或只有部分人用得上。

| 功能 | 要准备什么 | 开关 |
| --- | --- | --- |
| [代答](#代答) | 带发送器的扩展（核心没有发送器）、用户本人登录的 lark-cli profile | `COVEY_PROXY_PROFILE`，见[代答 · 前置条件与怎么开](proxy.md#前置条件与怎么开) |
| [网页工作台](web.md) | 自托管：Node 22 以上和 npm，装的时候加 `./install --web`（[安装 · 网页工作台](install.md#网页工作台可选)）；或一个配套的网页应用和它的开放接口密钥 | `COVEY_WEB=1`、`COVEY_WEB_CONFIG`；自托管再加 `COVEY_WEB_SELFHOST=1`、`COVEY_WEB_SELFHOST_DIR`、`COVEY_WEB_SELFHOST_PORT`，公网直连再加 `COVEY_WEB_SELFHOST_PUBLIC`、`COVEY_WEB_SELFHOST_PUBLIC_PORT`、`COVEY_WEB_SELFHOST_BIND` |
| [多设备](#多设备开发中默认关)（开发中） | 能 ssh 过去的其他机器、`devices.json` | `COVEY_DEVICES=1` |
| [节点与机器状况](#节点与机器状况默认关) | 一个设备能连进来的监听地址 | `COVEY_NODE_LISTEN` |
| [历史搜索](#知识条目与历史搜索) | 一个能按一句话搜历史的命令 | `COVEY_HISTORY_CMD=/absolute/path/to/搜索命令` |
| [ACP（接任何说 ACP 的 agent）](harnesses.md#acp) | 装好要接的 agent（Cursor CLI、Gemini CLI、Qwen Code 等） | `harnesses.json` 顶层的 `acp_agents`；没写就没有这个 Harness、不起进程 |
| [内存看门狗](operations.md#内存看门狗) | 不是环境变量 | `python3 -B bin/covey_memguard.py enable` |
| [本机运行锁](runtime-locks.md) | 同一台机器上有几个服务要共用锁 | `COVEY_LOCK_ROOT` |
| [本机实时通道](runtime-locks.md#本机实时通道) | 已设本机运行锁；网页、看板、手上的事要不经网络盘看到任务的进度 | `COVEY_LIVE_CHANNEL=1` |
| [定时自动升级](deploy.md#定时自动升级) | 有 `upgrade.json`（机器人的状态目录里，或数据根里；扩展的 `./install`、核心在 git 检出里的 `./install` 装好或升级好后写） | `COVEY_AUTO_UPGRADE=05:00`（每天几点，按 Asia/Shanghai） |
| [升级时顺带更新 lark-cli](deploy.md#lark-cli-跟着升级) | 服务用的 `lark-cli` 是 npm 全局装的（`PATH` 找到的第一个在 `npm root -g` 下）；没开时 lark-cli 由你自己升级（网页发布要的新版本除外：网页那步自动更新） | `COVEY_LARK_CLI_UPDATE=1` |
| [专项的问题分流](projects.md#专项的问题分流) | 想让话题的选择题先交由负责人分流 1 分钟（默认随 `COVEY_TOPIC_FIRST` 关闭，直接发给用户）；涉及高风险、授权/登录或卡住阻塞的问题始终立即直达用户 | `COVEY_PROJECT_TRIAGE=1` |
| [条件回看](usage.md#条件回看)和[周期任务的条件满足时](usage.md#周期任务)（开发中） | 话题等的事、或要“一发生就做”的事能用一条命令判断（训练跑完或挂了、权限生效、文件出现、CI 变色）；检查命令由模型或你写、Bridge 没人看着地按间隔跑，话题的只在用户私聊里的本机话题生效 | `COVEY_REVISIT_CHECKS=1` |
| [仓库出口检查](#仓库出口检查默认关)（校准中） | 话题会往别的业务仓库写文档和提交；先开着看一段时间的命中日志有没有误报 | `COVEY_REPO_CHECK=1` |
| [仓库出口检查 · 提交前拦](#仓库出口检查默认关)（校准中） | 提示版跑过一段时间、命中日志里没有误报 | `COVEY_REPO_GUARD=1` |
| [图解](#图解默认关) | 机器上有 Playwright 的 Python 和中文字体；想让话题讲机制、讲参数影响时在回答里画图、多档的能在卡片上切换 | `COVEY_FIGURES=1` |
| [智能 UI](#智能-ui默认关) | 想让话题在回答里放交互界面（组件树），对比数据、调参数时飞书卡片和网页当场重算 | `COVEY_UI=1` |
| [负责人话题串](projects.md#负责人话题串) | 想在飞书里直接看负责人给各话题派了什么、在串里和它说话（要专项开着） | `COVEY_LEAD_THREAD=1` |

### 演示套餐

演示、截图或想一次看全时用：在[默认已开](#默认已开)的基础上再加一项（`core/switches.py` 的 `SHOWCASE`，也就是安装器写的两个飞书 SDK 开关加这一项）。它只是一组开关，不装别的东西。

| 功能 | 开关 |
| --- | --- |
| [多参与者协作](architecture.md#多参与者协作开发中默认关)（开发中）和[负责人对照目标跟进](projects.md#负责人对照目标跟进) | `COVEY_COLLAB=1` |

- **新装**：`./install --showcase`。和安装器写的别的开关一样，终端里已经设了的（新名旧名都算）不动；没有 Claude Code 时也是整套。已经装好的服务再跑一次 `./install --showcase` 也行：服务清单里已有的设置照旧，只打开套餐里清单没有或关着的开关，效果和下一条一样。
- **已经装好的**：`python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" --preset showcase`，先加 `--dry-run` 看会改什么（见[改开关三步](#改开关三步)）。它打开套餐里服务清单还没设、或设成关闭值（空、`0`、`off`、`false`、`no`）的开关；设了别的值的不动；同一条命令里另写的 `KEY=VALUE` 盖过套餐。管家和专项负责人在 Codex、Antigravity 上也能跑，所以只有它们能用的机器也照用（安装器最后几行给的就是这条命令）。
- 套餐没有一键关：不要这一项，照[改开关三步](#改开关三步)把它设成关闭值。

### 改开关三步

环境变量写在服务清单里，Bridge 只认清单，不认你登录终端里后来设的变量。改开关用 `covey_service.py set`，在服务正在运行的代码目录里（`STATE_DIR` 见[运维 · 找到数据根和 APP_ID](operations.md#找到数据根和-app_id)）：

1. **先看会改什么**：`python3 -B bin/covey_service.py set --state-dir "$STATE_DIR" --dry-run COVEY_DIGEST_TIMES=08:00,22:00`，打印一行 JSON，`changed` 里是每个变量的 `from` 和 `to`，什么都不改。
2. **改**：去掉 `--dry-run` 再跑一次。关一个开关时把它设成关闭值（多数是 `0`，各自的取值见上表和[一览](#环境变量与选项一览)），如 `set … COVEY_BUTLER_TRACKS=0`；去掉一个设置用 `unset`：`python3 -B bin/covey_service.py unset --state-dir "$STATE_DIR" COVEY_HISTORY_CMD`。一次可以写几个。
3. **确认**：输出的 `generation` 加了一，`bridge.log` 有新的 `bridge started`；再在飞书里按上表“怎么确认”那一列看一眼。

服务清单里设了 `COVEY_LOCK_ROOT`（[本机运行锁](runtime-locks.md)）时，`set`、`unset`、`start`、`stop`、`restart` 和 `covey_plugins.py enable|disable` 自己用清单里的锁目录，终端里不用再设；标准错误输出一行“用服务清单里的锁目录 …”。终端里设了另一个值、或几份清单不一致时它拒绝，什么都不改。`set`、`unset` 这个变量本身只在服务停着、任务进程都结束后才改（见[本机运行锁 · 切换锁目录](runtime-locks.md#切换锁目录)）。

`set` 和 `unset` 做的就是[改设置后重新注册](deploy.md#改设置后重新注册)那几步，只是不经过终端：读出清单里现在的变量，只改给出的这几个（存成清单用的旧名 `LARK_BRIDGE_<X>`，见[环境变量的旧名](compat.md#环境变量的旧名)），按清单原样的启动命令、工作目录、profile、日志和健康超时重新注册，代次加一，Manager 换一个 Bridge 进程。所以终端里有什么变量都不影响它，清单里的代理等变量也不会丢；它不换代码（换代码是升级，见[升级与回滚](deploy.md#升级与回滚)）。值没变时什么都不做。

它拒绝、什么都不改的情况：

- 名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段）、不归清单管的（只收 `COVEY_*`、`LARK_*_BRIDGE_*`、`PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME` 和代理变量）、Manager 和开机守护自己设的（`COVEY_MANAGED` 等）；值带换行，或代理带用户名密码。
- 部署预检（[部署新版本](deploy.md#部署新版本)）会挡的：已经不生效的权限变量设成了收紧的值、重启会打断的任务、正在建 worktree 的启动卡、正在发的代答批次、另一个部署正在进行（`deploy.lock`）。
- `unset` 的变量 Manager 自己的环境里也有（第一次 `launch` 时那个终端带进去的）：只删清单里的，Bridge 照样拿到它，所以拒绝并提示改用关闭值，见[服务清单里的环境变量](#服务清单里的环境变量)。
- 服务 `stop` 着：先 `covey_service.py start`。

`set` 管不到的，比如改 Codex 等写在服务命令行上的参数，照手工的做法：按[载入服务清单的环境](deploy.md#载入服务清单的环境)把清单里的变量载入一个新终端，改好后按[改设置后重新注册](deploy.md#改设置后重新注册)重新注册（检出运行的重跑 `./install`，release 运行的在那个 release 目录里跑 bootstrap）。

`covey_service.py restart` 只换进程、不换清单，所以改开关不能只 `restart`；`harnesses.json` 和 `devices.json` 才是改完文件 `restart` 就行。

## 配置放在哪

| 放在哪 | 管什么 | 怎么改 |
| --- | --- | --- |
| 服务命令行 | Bridge 自己的参数（`--workdir`、`--profile`、`--app-id`、`--state-dir`、`--owner`、`--harness-config`）和默认 Harness（Codex）的参数 | 重新注册（`scripts/bootstrap_harness_bridge.sh` 或 `scripts/deploy_bridge.sh`） |
| `harnesses.json`（`--harness-config`） | 其余 Harness 的参数和模型顺序 | 改文件后重启（`restart` 或重新注册） |
| `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件） | 多设备（开发中，默认关）：每台设备怎么 ssh、能跑哪些 Harness、给任务的环境和谁能用；`COVEY_DEVICES=1` 才读 | 改文件后重启 |
| 服务清单里的环境变量 | 可选功能的开关、Harness 的环境（`PATH`、`CODEX_HOME`、代理等） | `covey_service.py set`（[改开关三步](#改开关三步)），或在终端里设好后重新注册，见下文 |
| 状态目录里的设置文件 | 用户在飞书里改的设置：工作区列表、管家和新话题的配置、代答等 | 在飞书的设置卡上改，实时生效 |

服务清单不保存 App Secret、访问令牌和 Harness 凭据。它们留在 lark-cli 和各 CLI 自己的配置里。

## harnesses.json

`--harness-config` 指向一个 JSON 文件。服务只记路径，每次启动时读，所以文件要放在持久位置（建议 `$COVEY_DATA_HOME/harnesses.json`）。文件里不放凭据。

```json
{"harnesses": {
  "<扩展 Harness id>": {"args": ["--<扩展参数>", "/absolute/runtime/venv/bin/python"]},
  "dsh": {"args": ["--dsh-cmd", "/absolute/bin/dsh"], "models_first": ["<模型 ID>"]}
}}
```

- `args`：这个 Harness 的命令行参数，可用的参数见 [配置 Harness 参数](harnesses.md#配置-harness-参数)。
- `models_first`：启动卡上这个 Harness 的模型里，写着的排在段首；不写时按模型目录的顺序（`app/launch_models.py` 的 `first_models`）。
- `acp_agents`（顶层，和 `harnesses` 并列）：ACP Harness 接的 agent，每个一项，没写就没有 ACP（[ACP](harnesses.md#acp)）。
- 不在当前名单里的键（包括已下架的 Harness）忽略，日志记 `harness config ignores Harnesses not in the roster: …`。
- 扩展可以另有自己的参数、环境变量和档位文件，列在扩展自己的 README 里（公司部署的扩展也是）。

文件格式的完整说明见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。

## 空间（`spaces`）

私聊和每个绑定的群都是一个“空间”（`core/spaces.py`）：**个人空间**只有用户（和用户的其他账号），私聊是默认的个人空间；**团队空间**是已激活的群，同事 @ 机器人开话题；**代答空间**是代答用的群。`harnesses.json` 的 `spaces` 段设置这些，没有这一段时行为和没有空间概念之前完全一样。

```json
{"spaces": {
  "owner_accounts": ["ou_<用户的另一个账号>"],
  "notify_space": "oc_<通知发到的群或私聊>",
  "allow_team_spaces": false,
  "personal_groups": ["oc_<用户自己的项目群>"]
}}
```

| 字段 | 默认 | 作用 |
| --- | --- | --- |
| `owner_accounts` | `[]` | 用户在这个应用里的其他 open_id；每个都按用户处理（消息、点击、菜单、已读）。记录里仍只有一个 `owner_open_id`；只有用户本人的私聊算“用户私聊”，另一个账号的私聊按普通私聊处理 |
| `notify_space` | `""`（用户私聊） | Bridge 自己发的通知去哪个 chat：早晚汇总、手上的事和话题看板、已读事件对应的聊天、没有任务可回的内存看门狗告警、应用待补卡、代答登录提示（扩展）。设了以后，它们对应的话题也按这个 chat 算 |
| `allow_team_spaces` | `true` | `false`：没有群对群成员开放，群里只服务用户。`true` 时用户在群里 @ 过、或群成员 @ 时群成员里有用户，群就对群成员开放（见[在群里用](usage.md#在群里用)） |
| `personal_groups` | `[]` | chat_id 列表：这些群是用户的个人空间，只服务用户（含 `owner_accounts`），不会被激活。个人群和私聊一样有自己的管家、置顶菜单卡（用量、看板、设置）、手上的事、话题看板和早晚汇总；用户在群里不用 @ 机器人（要应用有 `im:message.group_msg` 权限，没有时仍要 @） |

- `owner_accounts` 里的账号私聊机器人时也走管家，点机器人菜单回在它自己的私聊里。
- `notify_space` 是个人群时，它的看板就是默认那一份。
- 类型不对（比如 `allow_team_spaces` 不是布尔，`notify_space` 不是 chat_id）时启动报错。
- 旧键 `owner_only`（取反即 `allow_team_spaces`）、`owner_aliases`、`home_chat`、`agent_groups` 仍可读，各映射到上表的字段，`spaces` 里写了同名字段时以它为准，启动日志每个旧键记一行 `… is deprecated: write spaces.…`。`group_menu`、`group_boards`、`owner_headed` 不再是开关（个人群自带），只读入并记一行说明。
- 判断和记录怎么存见[架构 · 谁被服务](architecture.md#谁被服务)。

## 服务清单里的环境变量

`launch` 每次都从执行它的终端取下面这些变量，整组替换清单里的旧值：

| 类别 | 变量 |
| --- | --- |
| 保存：固定白名单 | `PATH`、`LANG`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME`，以及 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 和它们的小写形式 |
| 保存：本项目的设置 | 所有 `COVEY_*` 和 `LARK_<名称>_BRIDGE_*`，例如 `COVEY_DATA_HOME`、`COVEY_CARD_TRANSPORT` |
| 不保存 | `COVEY_MANAGED`（Manager 启动 Bridge 时设置）、`COVEY_REQUIRED_MOUNT`（开机守护设置）、`COVEY_SERVICE_ROOT`（也不传给 Bridge）；名字像凭据的（含 `SECRET`、`TOKEN`、`PASSWORD`、`CREDENTIAL`，或以 `KEY` 为一段）；其他所有变量 |

- **终端里没有的变量，清单里也就没了。** 在没有代理变量的终端里重新注册，清单里的代理就会丢；终端里多出的 `LARK_*BRIDGE_*` 也会被保存。所以先[载入服务清单的环境](deploy.md#载入服务清单的环境)再改，重新注册前对比一遍（[部署新版本](deploy.md#部署新版本)第 3 步）。只改开关时用 `covey_service.py set`（[改开关三步](#改开关三步)），它从清单读、不看终端。
- **关开关要设成关闭值，不能只 `unset`。** Bridge 的环境是 Manager 自己的环境加上清单里的变量（再加 `PYTHONDONTWRITEBYTECODE=1`、`COVEY_MANAGED=1`、`TMPDIR=<state>/tmp`）。Manager 是第一次 `launch` 时从那个终端拉起的，带着当时的变量一直跑；之后的 `launch` 只换清单，所以终端里去掉的变量还留在 Manager 的环境里。设成关闭值（如 `COVEY_BUTLER_TRACKS=0`）后清单里的值会盖过它。实在要清掉 Manager 环境里的旧变量：取 `"$SERVICE_ROOT/manager.json"` 里 `process.pid`，`kill -TERM -- -<pid>` 结束它的进程组（Bridge 和任务进程各在自己的会话里，不受影响），`pgrep -g <pid>` 确认没有残留，再在干净的终端里 `launch`。systemd 等托管方式拉起的 Manager 不带终端变量，重启单元即可。
- **`restart` 不补变量。** 开机后 Manager 由开机守护拉起，不读交互 shell 的初始化文件，所以 `PATH`、代理和本项目的设置只能靠清单；清单里缺的变量要重新 `launch`。
- 变量值不能含换行。代理 URL 只能是 `http`、`https`、`socks4`、`socks4a`、`socks5`、`socks5h`，要有主机名，不能带用户名、密码、路径、查询参数或片段（`NO_PROXY` 不校验）。不符合时 `launch` 拒绝写入，报 `only explicit non-secret runtime paths/settings can be persisted` 或 `only non-secret proxy URLs without credentials can be persisted`。带凭据的代理不能托管。
- 常用的变量：`COVEY_PROFILE`（Bridge 的 lark-cli profile，所有 Harness 共用）、`COVEY_OUTGOING_MEDIA_DIRS`（回复里本地 Markdown 图片额外查找的目录，用 `:` 分隔）。

**不再读取的变量**：以前给后端参数设默认值的 `LARK_BRIDGE_CODEX_*`、`LARK_CLAUDE_BRIDGE_*` 等变量现在不读，设了启动日志记一行 `env <名字> is no longer read; put <参数> in …`；其中两个权限变量设了非默认值会让诊断和部署预检失败。换成哪个参数、怎么清掉，见[已下线的功能与旧配置 · 不再读取的变量](legacy.md#不再读取的变量)。

## 可选开关

下表列每个功能多出的后台线程和入口，给要核对的人看（用户看到什么见[开关速查](#开关速查)）。只有部分部署要用的功能默认关闭：没配置时不起后台线程、不加菜单项、不改已有行为；其余的默认开，表里写着怎么关。打开、关掉都按[改开关三步](#改开关三步)做。

| 功能 | 怎么打开 | 打开后多什么 |
| --- | --- | --- |
| [代答](#代答) | `COVEY_PROXY_PROFILE` 和发送器 | `proxy`、`proxy-in` 后台线程；设置卡「代答」能用 |
| [手上的事与话题看板](#手上的事与话题看板)（默认开） | `COVEY_PINNED_OVERVIEW=0`、`COVEY_PINNED_TOPICS=0` 关 | `overview` 后台线程；Pin 话题时多一个已读事件消费者 |
| [早晚汇总](#早晚汇总)（默认开） | `COVEY_DIGEST_TIMES`；`off` 关 | `digest` 后台线程；菜单「看板」不管它开不开都有 |
| [知识条目与历史搜索](#知识条目与历史搜索) | `COVEY_KNOWLEDGE`（默认开，`0` 关）；`COVEY_HISTORY_CMD=/absolute/path/to/搜索命令` | 设了 `COVEY_HISTORY_CMD` 时管家多 `history_search` 工具、规则多一行查历史的命令；旧会话调旧名 `knowledge_*` 工具照常执行 |
| [记忆](#记忆)（默认开） | `COVEY_MEMORY=0` 关 | 每轮规则里多一块“记忆”；一轮结束后记下用户的长期要求，答案卡底部露一行和“不对”按钮；设置卡多「记忆」标签；`memory-tidy` 后台线程每天整理一次资料和决定 |
| [记忆自己长](#记忆)（默认开） | `COVEY_MEMORY_LEARN=0` 关（要 `COVEY_MEMORY` 开着，`COVEY_MEMORY=0` 时也关） | 用户的一轮结束、原话里有触发词时起一个短线程（`memory-learn`，一次一轮）用小模型读他的话；没有触发词的那一轮把像纠偏的至多 2 行记进 `memory/heard.json`；整理记忆的线程每周顺带问两次辅助模型（每周一次）；每轮的记忆块多一行查记忆的命令 |
| [新话题带上最近话题的要点](#新话题带上最近话题的要点)（默认开） | `COVEY_WORKSPACE_GISTS=0` 关 | 不多线程；新会话的规则多一块同工作区最近话题的要点 |
| [管家](#管家) | 默认允许；`COVEY_BUTLER=0` 不允许 | `main-tools`、`main-search` 后台线程；设置卡「模型」页多管家一段 |
| [管家规则](#管家规则)（默认开） | `COVEY_BUTLER_RULES=0` 关 | 不多线程，只换管家规则的两条 |
| [专项](projects.md)（默认开） | `COVEY_PROJECTS=0` 关 | `projects/` 记录、负责人话题和它的 `project_*` 工具、看板并格；进阶开关见[开关速查](#默认已开) |
| [整理专项](#整理专项)（默认开） | `COVEY_PROJECT_TIDY`：`suggest`（不设）、`auto`；`off` 关（要专项开着） | `project_tidy` 后台线程；管家多 `projects_tidy`，看板卡多「整理专项」，提议卡、整理专项卡 |
| [专项停住后问用户](projects.md#专项停住后问用户)（默认开） | `COVEY_PROJECT_ASK=0` 关（要专项开着） | 专项被护栏停住时多发一张卡：继续 / 收尾 / 停 |
| [负责人话题串](projects.md#负责人话题串)（默认关） | `COVEY_LEAD_THREAD=1` 开（要专项开着） | 不多线程；专项卡下面的话题串里多负责人的派活记录，你在场那几轮的任务卡也发在这里 |
| [同时做几件事](butler.md#同时做几件事)（默认开） | `COVEY_BUTLER_TRACKS=0` 关 | 管家消息的分流（规则定不了时问一次辅助模型，不留待命进程） |
| [网页工作台](web.md) | `COVEY_WEB=1` 加 `COVEY_WEB_CONFIG=/absolute/path/to/web.json` | `web-push`、`web-pass`、`web-inbox`、`web-touch`、`web-reread` 后台线程：把专项、话题、一轮、问题推给网页应用，取回网页上的操作 |
| [派发卡](#派发卡)（默认开） | `COVEY_DISPATCH_CARD=0` 关 | `dispatch_cards` 后台线程；管家转给已有话题后提问下面挂一张活卡片 |
| [多设备](#多设备开发中默认关)（开发中） | `COVEY_DEVICES=1` 加 `devices.json` | `devices` 后台线程（有设备时才起）；话题用 `covey device` 去设备上看和干活；旧版开在设备上的话题还能续接 |
| [节点与机器状况](#节点与机器状况默认关) | `COVEY_NODE_LISTEN=<监听地址>` | `nodes-gateway`、`nodes-alerts`、`nodes-local` 后台线程；机器状况告警卡，设置卡「设备」标签 |
| [飞书 SDK 与直连](#飞书-sdk-与直连) | `COVEY_CARD_TRANSPORT=sdk`；直连默认开 | 卡片和消息走常驻 SDK 客户端 |
| [事件长连接走 SDK](#飞书-sdk-与直连) | `COVEY_EVENT_TRANSPORT=sdk` | `event-websocket` 线程代替 lark-cli 事件消费者；`event-spool` 线程把收下没处理完的消息和点击记在 `event-spool/`，重启后补处理 |
| [自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 默认开；`COVEY_APP_CHECK=0` 关 | `app-setup` 后台线程 |
| [欢迎卡](usage.md#第一次使用) | 默认开；`COVEY_WELCOME=0` 关 | 启动时欢迎卡还没发出才有 `welcome` 后台线程，发出后它不再做事 |
| [限流和临时故障后自动继续](reference.md#自动重试) | 默认开；`COVEY_AUTO_RETRY_LONG=0` 关 | 不多线程；任务记录多 `auto_retry_reset_at`、`auto_retry_progress`、`auto_retry_idle`、`auto_fault`、`auto_idle` |
| [几个话题同因停下的合并提示](reference.md#自动重试) | 默认开；`COVEY_LIMIT_NOTICE=0` 关 | 不多线程；Bridge 的 outbox 循环里每 20 秒看一眼；`limit-notices/` 记录 |
| [直答话题](usage.md#直答话题) | `COVEY_AGENT_COMMAND=1` 开（默认关） | 不多线程；顶层的 `/agent …` 开一个直答话题（`topic.json` 的 `answer_only`），它的话题串里认 `/stop` |
| [别人私聊时回一句](usage.md#基本概念) | 默认开；`COVEY_STRANGER_REPLY=0` 关 | 不多线程；别人私聊机器人时每人每天回一句纯文本，记在 `stranger-replies/` |
| [群里被 @ 时带上前面的聊天](reference.md#群聊) | 默认开；`COVEY_GROUP_CONTEXT=0` 关 | 不多线程；新话题的第一条群消息交给模型前读一次飞书（限时 10 秒，失败只记日志），读到的拼进交给模型的话，不进历史和记忆 |
| [内存看门狗](operations.md#内存看门狗) | `bin/covey_memguard.py enable` | 独立进程；`memguard` 后台线程转发告警 |
| [本机运行锁](runtime-locks.md) | `COVEY_LOCK_ROOT` | 同机多个服务共用的锁 |
| [本机实时通道](runtime-locks.md#本机实时通道) | `COVEY_LIVE_CHANNEL=1`（要先设 `COVEY_LOCK_ROOT`） | Bridge 多 `live-channel`、`file-cache` 线程和每个记录目录一个 `store-follow-*` 线程，锁根里多一个 socket 文件；网页同步和手上的事读的小文件从内存给；任务进程每轮多一个 `live-checkpoint` 线程 |
| [到点回来看](usage.md#到点回来看)（默认开） | `COVEY_REVISIT=0` 关 | `revisits` 后台线程；普通话题每轮多一行规则；`revisits/` 记录；看板多“到点回来看”一组 |
| [条件回看](usage.md#条件回看)和周期任务的条件满足时（开发中） | `COVEY_REVISIT_CHECKS=1` | 不多后台线程：检查由 `revisits`、`schedules` 线程排，各最多 2 个 `revisit-check`、`schedule-check` 线程同时跑；用户私聊里本机话题的回看规则多一段；`revisits/` 记录多 `check`、`hit`、`note`、`owner_at`，`schedules/` 记录多 `check`；网页周期任务表单多“条件满足时” |
| [周期任务](usage.md#周期任务)（默认开） | `COVEY_SCHEDULES=0` 关 | `schedules` 后台线程（没有周期任务时每 30 秒读一次空目录）；管家多 `schedules_list`、`schedule_set` 两个工具；`schedules/` 记录；网页多「周期任务」一页 |
| [多参与者协作](architecture.md#多参与者协作开发中默认关)（开发中） | `COVEY_COLLAB=1` | `collab` 后台线程（派发、到期、重启对账）；用户在普通话题里的那一轮多一行规则（`collab_ask`）；`collab/` 记录，咨询通道话题目录 `topics/collab-*`；咨询轮只在声明了 `collab` 的 Harness（Claude Code、Codex）上跑 |
| [话题优先](projects.md#话题优先)（默认开） | `COVEY_TOPIC_FIRST=0` 关 | 不多线程；话题每轮的规则多一段（一轮里用子 Agent、提问按错了的代价分三档）；专项的话题也能到点回来看；管家开专项、负责人的规则和派活改成“几条线互相咬合才开专项”；负责人少被叫醒；没设 `COVEY_PROJECT_TRIAGE` 时分流关 |
| [仓库出口检查](#仓库出口检查默认关)（校准中） | `COVEY_REPO_CHECK=1` | 不多线程；每轮结果发出前多读这一轮写过的非 Covey 仓库的新增行和新提交说明（每个仓库一次 `git log`）；查到时答案卡底部多一行「仓库检查」、`repo-checks.jsonl` 多几行、话题记录多 `repo_checks`、下一轮提示词末尾多一行 |
| [仓库出口检查 · 提交前拦](#仓库出口检查默认关)（校准中） | `COVEY_REPO_GUARD=1` | 不多线程；`<数据根>/bin/git` 垫片（每次部署都写，开关关着时只转给真的 git）在非 Covey 仓库里 `git commit` 前多起一次 Python 查这次要提交的内容，查到就不提交 |
| [图解](#图解默认关) | `COVEY_FIGURES=1` | 不多线程；普通话题第一条消息的规则多一句（讲机制、讲参数影响时可以画图解，先跑 `covey figure guide`）；`covey figure` 命令和回答里的 `figure` 块开关关着时也能用 |
| [智能 UI](#智能-ui默认关) | `COVEY_UI=1` | 不多线程；普通话题第一条消息的规则多一句（对比几组数、调参数看结果时可以放交互界面，先跑 `covey ui guide`，`covey ui check` 过了再放）；`covey ui` 命令和回答里的 `ui` 块开关关着时也能用 |

### 代答

[代答](usage.md#代答)要两样东西（实现见[代答](proxy.md)）：

- `COVEY_PROXY_PROFILE`：带用户本人登录的 lark-cli profile，要有 `im:message.p2p_msg:get_as_user`、`im:message.group_msg:get_as_user`、`search:message`、`contact:user:search` 和 `offline_access`。user token 的刷新期是 7 天；轮询每分钟都在用它，正常会一直续上，代答关掉超过 7 天会过期。过期后 `lark-cli --profile <它> auth login` 重新授权。第一次授权：`lark-cli --profile <它> auth login --scope "im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user search:message contact:user:search offline_access"`，用用户自己的飞书账号确认；可以就用 `./install` 建的那个 profile（它已有用户的登录，补上这些权限即可）。权限要先在应用的权限管理里开通，「飞书应用待补」卡不管这些。
- 发送器（扩展钩子 `proxy_sender`，见[发送器](proxy.md#发送器)）：没有发送器就没有代答入口。发送器的安装与配置见提供它的扩展的 README；开代答的完整步骤见[代答 · 前置条件与怎么开](proxy.md#前置条件与怎么开)。

代发（[话题以用户身份发消息](proxy.md#代发)）跟着发送器：有发送器就开，`COVEY_OWNER_SEND=0` 关掉。它用同一个 `COVEY_PROXY_PROFILE` 找收件人，另要 `contact:user:search`。

验收页面（`bin/covey_feishu_web.py serve|accept`，见[浏览器服务](testing.md#浏览器服务)）另用一个装了 Playwright 的 Python，例如 `$COVEY_DATA_HOME/proxy-web/venv/bin/python`，代答发送不用它。用户的网页端登录只留 `<state>/proxy/web/profile`（0700）一份，不进备份：

- 别的工具要用就复制一份到自己的运行目录，不要直接打开它（同一个 profile 只能有一个 Chromium）。
- 复制前确认 `<state>/proxy/batches/` 里没有 `status` 为 `sending` 的批次，并排除 `Cache`、`Code Cache`、`Service Worker`、`GPUCache`、`Dawn*Cache`、`IndexedDB`、`Singleton*`。
- 它的缓存超过 200 MiB 时由维护删掉（日志 `proxy web login caches removed: N MiB`），cookie 和登录不受影响；条件见[架构 · 代答](architecture.md#代答)。

发前检查（[代答 · 发前闸门](proxy.md#发前闸门)）：`COVEY_PROXY_REPLY_CHECK` 不设或 `count` 时只记命中（日志 `proxy reply check …`、`<state>/proxy/reply-checks.json`），回复照常发；`hold` 时命中的回复不发，留给你在重新发送卡上看；`off` 不查。先用默认的只记跑一周，看 `reply-checks.json` 的 `recent` 里有多少是误报，再决定开不开 `hold`。

代答的日志行见[排障 · 代答](troubleshooting.md#代答没有回复或没有发出)。

### 手上的事与话题看板

- `COVEY_PINNED_OVERVIEW`：默认开，在用户私聊里置顶一张「手上的事」汇总卡（见[手上的事](usage.md#手上的事)）。设 `0`、`off`、`false`、`no` 才关，`1` 也照样是开。用户的私聊取 `<state>/owner-chat.json`（用户最近一次私聊机器人时记下），还没有就不发。卡片记录在 `<state>/pinned-overview.json`。置顶用 `im pins create`，机器人发消息的权限就够。日志：`pinned overview sent|pinned|retired …`，失败是 `pinned overview not sent|pin failed|update failed`。
- `COVEY_PINNED_TOPICS`：默认开，在「手上的事」上面自动 Pin 话题（见[话题看板](reference.md#看板自动-pin-话题)）。关的取值同上，而且要 `COVEY_PINNED_OVERVIEW` 也开着：由「手上的事」的后台线程管，它那张卡置顶之后才开始 Pin。最多 10 个话题（`app/panels/pins.py` 的 `MAX_PINS`），顺序变了才动，最多每 60 秒一轮。私聊的 `im pins list` 读不到东西，Bridge 只信自己的记录 `<state>/pinned-topics.json`。`<state>/board-priority.json`（话题 → 时间）让话题在本组排最前，由管家的工具写。看板从不撤回消息。日志：`pinned board pin|unpin|move|dismissed message=… topic=… group=…`，失败是 `pinned board failed op=… failures=N`。
- 已读事件：`COVEY_PINNED_TOPICS` 开着时 Bridge 多起一个消费者 `lark-cli event consume im.message.message_read_v1`（后台线程 `topic-seen`，`app/panels/topic_seen.py`）。只认用户读的消息；每条在用户私聊的话题别名里查，查到的话题记下最近一次读到的时间，写进 `<state>/topic-seen.json`（90 天没读的和超出 2000 个的较早话题删掉）。开发者后台要订阅「消息已读」事件，应用要有 `im:message` 和 `im:message:readonly`（「飞书应用待补」卡会提示补齐）；缺了消费者打印 `missing_scope` 后退出，每 300 秒重试，其余功能照常，健康检查不看它。

关掉：按[改开关三步](#改开关三步)设成 `0`。已置顶的卡和已 Pin 的话题留在原处，在私聊的 Pin 页里手动取消；记录文件留着不再更新，只有「不管了」照旧写进它的 `dismissed`。

「不管了」（把话题从看板撤下）不跟这两个开关走：关了以后，网页上的「不管了」、跟管家说“T12 不用管了”照样能撤，撤下的话题在网页、菜单「看板」、「手上的事」、早晚汇总和管家的快照里都不算，有了新问题或新结果会自己回来；网页的看板分组也照旧推（按看板卡那时的读法）。飞书卡片上的「不管了」按钮仍只在两个都开着时画。

### 早晚汇总

`COVEY_DIGEST_TIMES`：逗号分隔的 HH:MM，按 Asia/Shanghai，重复的只算一次，写错的跳过并记日志；不设或空是 `09:30,21:30`，写了时间就用写的。每到一个时间点，Bridge 在用户私聊的顶层发一张汇总卡（`app/panels/digest.py`、`cards/digest.py`；用户看到什么见[早晚汇总](usage.md#早晚汇总)）。设成 `off`（也认 `0`、`no`、`none`、`false`）就不发汇总、不起后台线程；菜单「看板」不管汇总开不开都有。

- 记录在 `<state>/digest.json`：最后发出的时间点 `last_slot`、发送中的 `pending`、最近 6 张发出的卡 `sent`。一个时间点只发一次：Bridge 在时间点停着、60 分钟内起来就补发一次，超过就跳过。卡先存再发；没确认的 60 秒后用同一个幂等键再发，最多 3 次。
- 数据从记录读（`questions/`、`jobs/` 的索引），不持记录锁、不调模型，管家话题不列。
- 一天里最后一个时间点是晚间汇总（`last_of_day`），私聊那张多“本周找你 N 次”（`app/panels/weekly_usage.py` 的 `reached`）和有代答发送器时的“今天代答发出 N 条”（`proxy_view`）；开着记忆、当天整理记忆收起了东西时再多“整理记忆”，另有一行“记忆：待审核 N 条”，见下文。群里的汇总没有这几样。
- 菜单「看板」（事件 key `digest_board`）每个部署都有：发同一张卡、按现在取数，不改 `last_slot`；汇总关了时“做完”列最近一天的。卡的记录在 `<state>/digest-boards/`。开发者后台的机器人菜单和斜杠命令里要有这一项（「飞书应用待补」卡会补）；若部署希望整组下线 `/usage`、`/board`、`/proxy`、`/settings` 四个菜单斜杠命令改去网页查看，可设 `COVEY_MENU_SLASH_COMMANDS=0`，另可用 `COVEY_PROJECT_SLASH_TOP` 调整自动同步到飞书 `/` 面板的最近有活动专项数（默认 10，设 `0` 关闭，见[机器人菜单](usage.md#机器人菜单)）。
- 两个时间也是[夜里不打扰](usage.md#早晚汇总)的时段（没设 `COVEY_QUIET_HOURS` 时），整理专项的定时也按它们。
- 日志：`digest sent slot=HH:MM`、`digest not sent: nothing to list`、`digest not sent try=N`、`digest not sent after N tries; given up`、`digest card redrawn message=… cleared=N`、`digest board sent`。

### 整理专项

`COVEY_PROJECT_TIDY`（要专项开着；用户看到什么见[整理专项](usage.md#整理专项)，机制见[专项 · 整理专项](projects.md#整理专项)）：

- `suggest`（只提议）：每轮结束时话题自己的模型更新话题要点；到早晚汇总的时间点（`COVEY_DIGEST_TIMES`）或用户手动叫时整理一次（没写要点的话题在这时先补上）。没有实时归并：新话题、新专项该收进来的话题，都等下一次整理。能归进已有专项、把握很高的直接归，收起没事的专项也直接做；新建、合并、拆开、改名都发卡问，用户点了才做。
- `auto`：再加新建专项也直接做（专项卡上留「不要专项」撤回）。用户在提议卡上点了「以后直接建」，效果和 `auto` 一样。
- 不设或空：同 `suggest`。
- `off`、`0` 或别的值，以及专项关着：关。没有后台线程、管家没有 `projects_tidy`、设置卡没有这一行、每轮的消息里没有话题要点那段，行为和原来一样。

不设就是 `suggest`，新装的和老服务都一样（`core/switches.py` 的 `DEFAULTS` 记着各转正开关不设时的值，全部见[默认已开](#默认已开)）。要关，按[改开关三步](#改开关三步)设 `COVEY_PROJECT_TIDY=off`。

可调的数（都是正数，写错按默认）：`COVEY_PROJECT_TIDY_DAYS`（7，整理看最近几天的话题）、`COVEY_PROJECT_TIDY_MIN_TOPICS`（5，聊天里的话题少于这个数时不整理）、`COVEY_PROJECT_TIDY_JUDGE_SECONDS`（1200，一次判断调用的上限）、`COVEY_PROJECT_TIDY_READ_SECONDS`（300，补一个话题要点的上限）。上限只防进程挂住，不当成慢模型的截止时间：重的一问用跟的那份设置的预算，Antigravity 的 gemini-4-neon 判断 40 个话题，默认预算（high）要 3 分钟上下，xhigh 要 12 分钟上下，补一个要点 xhigh 要半分钟到两分钟；超时不换别的 Harness 重问（不烧两份额度）。补话题要点和判断都是一问一答，去[辅助模型](#辅助模型)选的地方，用那里的模型和思考预算（自动跟随时就是管家的）。判断不了时整理卡写原因、用的是谁和下一步（「换辅助模型」「看诊断」）；补话题要点时遇到登录失效、额度用完这类模型那边的问题，不把话题标成“读不了”，整理在这里停下并说明。

### 记忆

- `COVEY_MEMORY`：默认开，设 `0`、`off`、`false`、`no` 才关（[管家 · 记忆](butler.md#记忆)）。不依赖别的开关：规矩、资料、决定三类都在这里（旧版的原则和知识条目迁进来后只读，见[运维 · 记忆的存储与迁移](operations.md#记忆的存储与迁移)），专项和 `COVEY_PROJECT_MEMORY` 都开着时专项记忆也进来；话题自己的记忆放在 `<state>/topics/<话题>/memory.json`，有记忆才会有。
- 关着（`COVEY_MEMORY=0`）：规则、续接提醒、答案卡和任务记录都和没有这个功能时一样，不读不写话题的 `memory.json`，设置卡没有「记忆」标签。专项记忆仍按旧的三段带给负责人：规矩、决定、负责人记的。
- 开着时设置卡有一个「记忆」标签（`app/memory/memory_panel.py`）：只看数、处理待审核、去网页。副标题是一行“规矩：全局 N · 专项 N · 话题 N · 待审核 N”；待审核每条写明是哪一种、点「采纳」「不要」各会怎样（走网页「记忆」同一套 `review_decide`）；有网页（`COVEY_WEB=1` 且配了 `page_url`）时给“打开网页”链接，没有时列出全局、专项和话题规矩的标题，每条能“收起”。更多的管理都去网页的「记忆」。
- 升为全局：飞书上已下线。答案卡上“记下了”那一行只有“不对”（有网页时多一个“改”，打开网页设置里「记忆」的那一条，`/settings/memory?code=<短码>`）；要把一条提到更大的范围，到网页设置里的「记忆」做。旧卡片上点“升为全局”只回一句已下线，不改东西、不开任务。
- 晚间候选（晚间汇总时找“你反复说的”放进待审核）已下线：不再找、不再进待审核，`<state>/memory-candidates.json` 里旧版留下的行不再读；待审核里旧版放进去的候选按过期算、不再列出。
- 待审核：开着的项 14 天没处理，每天的维护（`core/maintenance_rules.py` 的 `MemoryFiles`，`memstore.upkeep`）关成过期，留着不删；同一条提议还开着、被拒过或采纳过时不再进来，过期的可以再提。负责人用 `project_remember` 记的规矩当场在专项里生效、标“负责人记的”，不进待审核。
- 用到才留：检查点 `memory_used` 里写了、`covey memory show` 看过、问前查重拿它答过，这三种才算用过，记进 `<state>/memory/usage.json` 的 `last`（整条带上、只列标题不算；旧的 `<state>/memory-usage.json` 只在整理记忆算闲置时一起读）。
- 整理记忆（`app/memory/memory_tidy.py`，自己的线程 `memory-tidy`，每天跑一次，只按规则、不调模型）：每个在做的专项（每天最多 4 个）里 30 天没用过的、问的事已经办完的、说的是别的专项的资料和决定（含 `decisions.jsonl`）收起，规矩一条不收。只收起不删除；开了早晚汇总时晚间汇总多一行“收起 N 条”带「撤销」。记录在 `<state>/memory-tidy.json`；日志 `memory tidy project=… put_away=N`、`memory tidy undo run=…`，不写原话。
- 关掉：按[改开关三步](#改开关三步)设成 `0`；已经写下的记忆留着，整理记忆也不再跑。
- 日志：`memory lines written=N of M job=#…`、`memory lines ignored reason=… job=#…`、`memory lines failed job=#…`、`memory line refused by the gate reason=… job=#…`。
- `COVEY_MEMORY_LEARN`：记忆自己长，默认开，设 `0`、`off`、`false`、`no` 才关；要 `COVEY_MEMORY` 开着，`COVEY_MEMORY=0` 时它也跟着关（[管家 · 记忆自己长](butler.md#记忆自己长)）。新装的和升级上来、清单里没设过它的服务都开着；关着时以下都没有，记忆和上面写的一字不差。
  - 每轮之后（`app/memory/memory_learn.py`）：用户自己的一轮正常结束，他原话里有纠正的字眼，就由 Bridge 用[辅助模型](#辅助模型)（最多 180 秒，回复发出后在后台读，不耽误你；一次只问一轮）读一遍，引用核对过的长期要求这样记：只对这件事的当场记到专项或话题，答案卡上一行“记下了”带“不对”；通用的、某个工作区的先放进待审核（`memory/review.json`，类型 `learn`，带他的原话），采纳后才成条目，答案卡上写“待审核”（同一条已在待审核里或处理过就不再写）。不读：代答话题、负责人的话题、管家转交的轮次、协作轮。这时规则里不再有“以后/别再”那句检查点约定；辅助模型选了“不用模型”时这一遍读不了，那句检查点约定照旧带上。
  - 整理记忆不要这个开关（见上）；以前的“被新回答替代”和“新约定”（含「确认长期」「不对」）已下线。
  - 每周一次（`app/memory/memory_weekly.py`）：没有触发词的你自己的一轮，像纠偏的至多 2 行记进 `<state>/memory/heard.json`（14 天）；整理记忆的线程每 7 天用[辅助模型](#辅助模型)看一次（各最多 240 秒），把你在 2 个以上话题、2 天以上、至少 3 次说的同一个要求，和已记下的里重复、过时、相反、AGENTS.md 里已有的，各至多 2 条放进待审核，采纳前什么都不改。细节见[管家 · 记忆自己长](butler.md#记忆自己长)。
  - 别处学到的（Harness 记忆导入）已下线：晚间不再读各 Harness 的记忆文件，网页上没有导入入口；`<state>/memory/imports.json` 原样留着，不再读写。
  - 查记忆：每轮的记忆块末尾多一行 `bin/covey_memory.py search` 的命令（设备上的话题没有），放不下的、收起的、答过的题都能查。
  - 日志：`memory learned written=N of M job=#…`、`memory learn skipped reason=… job=#…`、`memory learn failed reason=… job=#…`、`memory learn superseded …`、`memory learn dropped …`，都不写原话。

### 辅助模型

同时做几件事的分流、整理专项（判断，和整理时先补的话题要点）、记忆自己长是后台的一问一答：给一段 JSON，要一行 JSON，不用工具、不留会话，到点连进程组一起杀掉。它们只从一个出口出去（`app/assist.py`），由设置卡「模型」和网页设置页的**辅助模型**一节决定问谁、用哪个模型和思考预算，所有后台活共用这一套，不再分轻重两套模型（存在 `main-thread.json` 的 `assist`：`harness`、`model`、`effort`、`off`；只有 `harness` 的旧文件照读，模型和预算按 Harness 自己的；旧版本读不到这个字段，回滚后这一项回到“自动”）：

- **自动（跟随管家）**，默认：候选按这个顺序排，只取设置里出现过的 Harness：管家或专项开着（`COVEY_BUTLER` 不是 `0`，或 `COVEY_PROJECTS=1`：负责人和管家用同一套）时管家的 Harness，再是新话题默认里点名的 Harness；这些都没点名时用 Bridge 默认的 Harness。跟着谁就连它的模型、思考预算和供应商一起跟（管家是 Antigravity 的 `gemini-4-neon`、`xhigh`，后台活就都用它、`xhigh`，不悄悄换低一档；管家在 Codex 的某个网关模型上，后台活也走那个网关；`ultra`、`ultracode` 这类编排档按它的思考预算 `xhigh` 问，一问一答用不上编排；跟的设置没写模型时模型和预算都用 Harness 自己的）。过滤掉不能一问一答的（DeepSeek Harness 和扩展里没声明 `ask_once` 的 Harness）、现在用不了的（可用性检查的最近一次结果和最近一轮的失败，只读内存不读盘）、Antigravity 没登录或多账号都被挡住的、正在熔断的，用剩下的第一个。
- **点名一个 Harness**：只用它，和上面几节一样再选供应商、模型、思考预算（选 Harness 时先填上它的第一个模型和那个模型的推荐档，能改）。它没启用、用不了、在熔断，这次就不调模型，各功能走自己的退路，原因写清（“设置里选的 Codex 现在用不了（登录失效）”），**绝不换到别的 Harness**。点名的 Harness 下线了也照旧显示点名，不悄悄改回自动。
- **不用模型（只按规则）**：后台活一律不调模型：分流按新开一件；整理专项没有只按规则的整理，定时整理不跑（不再每天发一张注定失败的卡），你手动点的整理卡写为什么；记忆自己长开着时，用户说“以后/别再”由话题自己在检查点里记（和不开记忆自己长时一样）。

任务卡上的「看看」、晚间汇总的候选和整理记忆本来就只按规则，不调模型；实时归并、巡逻（“我本来想找你的事”）和分流的待命进程已下线（见 [legacy.md](legacy.md)）。

模型的先后：设置里的（点名时选的，或自动跟的那份设置的）> 环境变量 `COVEY_PROJECT_TIDY_MODEL`（Claude Code）、`COVEY_JUDGE_CODEX_MODEL`、`COVEY_JUDGE_AGY_MODEL`（设置里没有模型时才用，这时不带预算）> Harness 自己的（Claude Code 不带 `--model`，Codex 用 `config.toml` 的模型和它自己的预算，Antigravity 用 agy 自己的）。思考预算跟着设置里的模型走，那个模型没有这一档时用 Harness 自己的。三家一样，没有给分流、记忆自己长另挑轻量模型（以前 Claude Code 用 Haiku、Codex 用 `gpt-6-luna`、Antigravity 用 `gemini-3.8-flash`），也不再给整理专项硬写 `medium`。设置卡和网页这一节下面一行写着现在实际用的（“现在：跟随管家，Antigravity · gemini-4-neon · xhigh。”；网页上点名了 Harness 时按钮已经写着，不再写这一行）。

慢模型的代价：分流在你发消息的路上，上限是 `COVEY_TRACK_JUDGE_MS`（Claude Code 12 秒，Codex、Antigravity 40 秒，设了按设的，最多 60 秒），这段时间这句话等着分流；记忆自己长在回复发出后的后台读，上限 180 秒。实测 Antigravity `gemini-4-neon` 分流一问 `low` 10 到 17 秒、`medium`/`high` 11 到 12 秒，记忆自己长 `low` 9 到 39 秒；到点没答的分流按新开一件，记忆这一轮不记，整理专项的上限见[整理专项](#整理专项)。实测 Antigravity `gemini-4-neon`：`xhigh` 补一个话题要点 35 到 116 秒，判断 40 个话题约 12 分钟；想快就在这一节点名一个 Harness，选轻一些的模型或低一些的预算。

**失败了怎么办**（原因码和 `core/result.py` 的 `ERROR_CODES` 同一套，三家各自的报错都先按它们正式轮次的分类认一遍，原话脱敏截断后只进日志和卡上，记录里只留原因码）：

- 熔断、冷却和当天被拦次数都按**通道**记：Harness、这次跑的模型和走的模型网关三样一起算（`core/assist.py` 的 `Lane`），一个通道出事不连累别的（Claude Code 的两个模型、Codex 自己的登录和经网关的模型各是一条；所有后台活用同一个模型，一条通道出事，分流、整理、记忆一起停）。
- 登录失效、额度用完、程序没起来、连不上模型服务、模型在账号里用不了：这条通道 **熔断 15 分钟**，这段时间自动触发的后台活不找它（不影响正式话题）；你自己点的（✨ 整理、管家的 `projects_tidy`）可以越过熔断、冷却和当天的拒绝闸试一次，同一条通道 **1 分钟内只试一次**（1 分钟内再点，照旧说熔断、冷却或拒绝闸的原因，不起进程），成功就解除熔断。自动模式下这次会换下一个候选（一次最多两个）；**分流不换**，它在你消息的路上，只试一次，失败就按新开一件。
- 超时、限流、模型服务临时故障：不熔断，不换家，过一会儿再试。
- 被官方内容安全拦了：不换下一家（同样的内容不再发给你的另一个账号）。整理判断这类整批的，这条通道对这一项 **6 小时内不再送**，卡上说明并给「换辅助模型」；补一个话题的要点、记忆自己长这类单条的，只记这一条。同一条通道一天被拦到 3 次，当天后台不再找它。
- 你改了辅助模型，熔断和冷却立即清空。

熔断、冷却、当天被拦次数（按通道记在 `lanes` 里；旧版本按 Harness 记的 `breakers`、`cooling`、`refusals` 照旧读，到期为止对这个 Harness 的每条通道都算数，不再新写）和每项后台活的最近一次（功能、用了谁、模型、网关、结果、原因码、耗时、时间，不存原话）加锁写在 `<state>/assist-state.json`，重启不丢；网页设置页的“后台活最近一次”读它，它一变就推（`app/web/web_settings.py` 的 `stamps`）。这张表只有三行：分流、整理专项（补话题要点记在这一行）、记忆自己长（`app/assist.py` 的 `SHOWN`）；旧版本记下的其他行不再列出。首次导入卡上的「全部导入」（[安装 · 首次导入](install.md#首次导入)）也走辅助模型，是用户点的，不受熔断和当天次数拦，记在 `assist-state.json` 但不在这张表里。

**说了不用就不用**：所有后台活只能经 `app/assist.py`（`tests/test_structure.py` 的 `AssistExitTest` 封住直接调 `track_judge` 的 `ask`/`judge` 和后端的 `ask_once`）；起进程前出口再按当时的设置核一遍，不在允许的范围里就拒绝并记一行 `assist refused harness=… feature=…`；`tests/test_assist.py` 一格一格核对 Harness × 设置 × 功能，点名 Codex 和不用模型时 Claude Code 起进程的次数是 0。

**每问现起一个进程**：问之间不留任何进程（以前分流的待命进程每条管家消息都先用一次真实调用热身，已删）。扩展的 `claude_turn` 钩子（如 covey-internal 的协议归一中继 `COVEY_CLAUDE_CLI_NORMALIZE=1`）也包住后台的一次性 Claude Code 调用：它的地址合进 `--settings`，hook 照旧关着。

**慢**：Claude Code 冷启动一问约 3.4 秒，分流最多等 12 秒；Codex、Antigravity 每问都要起一次命令行，实测一次 6 到 17 秒、偶尔超过 20 秒，分流在这里最多等 40 秒（`COVEY_TRACK_JUDGE_MS` 设了就按它，最多 60 秒）。超时按新开一件，这段时间这句话等着分流。

`COVEY_TRACK_JUDGE=off` 或 `cmd:/absolute/path` 比这一项优先，只管分流，和以前一样。日志只记原因、毫秒和问的是谁（`via=claude|codex|agy`），不记你的原话。

不归辅助模型管、也不是偷跑的后台进程：每 5 分钟刷新一次启动卡的模型目录（`app/launch_models.py`：Claude Code 起一次 `claude -p` 跑完 `initialize` 列网关的模型、不发对话；Antigravity 跑 `agy models`）；管家空闲时的压缩（`app/butler/idle_compaction.py`）跟着管家自己的 Harness；换配置后第一轮的交接摘要用离开的那个 Harness 和旧会话（`app/launch/switch_handoff.py`：旧会话末轮因登录、额度、模型不可用、安全拒绝、网关断开等停下，或它在后台熔断、额度被挡时直接把最近几轮原文交给新模型，不再等它；握手 30 秒没回应也一样）；每分钟的可用性检查（`claude auth status`）和 Antigravity 的额度查询（`agy -p /usage`）。

### 新话题带上最近话题的要点

`COVEY_WORKSPACE_GISTS`（不设或空是 3，`1` 到 `10` 照写的数，`0` 或其他值是关）：一个话题的新会话开始时，规则里多一块“工作区 X 最近几个话题的要点”，是同一个聊天、同一个工作区里最近有过任务的这么多个别的话题的[话题要点](projects.md#整理专项)（本质和现在的目标，每个话题一行），让新话题知道这个工作区最近在忙什么（`app/launch/workspace_gists.py`，块的开头一句在 `app/prompts.py` 的 `WORKSPACE_GISTS_HEAD`）。

- 只给新会话的规则，续接的轮次不带，所以一个会话的规则不会跟着别的话题变。
- 只在用户自己的一轮、普通话题里带；管家的话题、代答话题不带。只看同一个聊天的话题：群里的话题不会读到私聊的要点，反过来也一样。
- 话题要点是整理专项（`COVEY_PROJECT_TIDY`）开着时每轮写的；没有要点的话题跳过，所以整理专项关着时这一块总是空的。只看最近 14 天有过任务的话题。
- 设成 `0`：规则和没有这个功能时逐字相同。设置卡「诊断」页下半的“能做什么”里有这一行。

### 知识条目与历史搜索

两个变量互相独立：知识条目默认开，历史搜索要指一个命令（`./install` 新装的服务默认指向自带的本机历史检索，见[安装 · 首次导入](install.md#首次导入)）。关着（`COVEY_KNOWLEDGE=0` 或没设 `COVEY_HISTORY_CMD`）时不建目录、不改规则和提示词、管家的工具清单里没有对应的工具、汇总里没有这一节。设计和实现见[管家 · 知识库](butler.md#知识库)，用户怎么用见[使用指南 · 知识条目](usage.md#知识条目)。

- `COVEY_KNOWLEDGE`：默认开，设 `0`、`off`、`false`、`no` 才关。记录在 `<state>/knowledge/`；管家的知识条目工具已换成一直列着的记忆工具（`memory_save`、`memory_revise`、`memory_search`，[butler.md 工具清单](butler.md#工具清单)），这个开关不再增减工具。它现在还管：管家“记一下”的规则和查以前做过的事的顺序；旧会话调旧名 `knowledge_*` 工具时照常执行（转给记忆工具）；晚间汇总的“新记的知识”一节；记忆（`COVEY_MEMORY`）关着时，话题读写知识条目——新会话带上条目、续接的会话只补上一轮之后新增或改动的，用户明确说“记一下 / 记住 / 记下来”时 Bridge 在那一轮结束后把检查点的 `remember` 记下来（记忆开着时归记忆的那一条检查点规则，记成资料）；网页设置页 v37「记忆」条目里的知识条目。
- `COVEY_HISTORY_CMD=/absolute/path/to/kb-history`：历史搜索命令的**绝对路径**（相对路径等于没设）。设了以后，用户自己的话题规则里多一行“要查以前做过的事用 `<命令> search <一句话>`”，管家多 `history_search`（跑 `<命令> search [--workspace W] [--since Nd] -- <一句话>`，自己的进程组里最多等 70 秒，超时整组杀，输出最多 20 KB）。自带的一个是 `covey history`（`core/history_index.py`：本机 Claude Code、Codex 会话的全文检索，首次导入时建，新装的服务默认用它的包装脚本 `<状态目录>/history/covey-history`）；也可以换成自己的命令。
- 关掉：按[改开关三步](#改开关三步)设成 `0`；已经写下的 `knowledge/` 留着。
- 日志：`knowledge remember written=N job=#…`、`knowledge remember ignored reason=… job=#…`、`knowledge remember failed job=#…`；管家工具的 `main tool name=knowledge_save …`。

### 管家

`COVEY_BUTLER` 决定有没有管家（见[管家 · 开不开管家](butler.md#开不开管家)和[使用指南 · 管家](usage.md#管家)）：

- `0`：没有管家。不起后台线程、不改消息路由，设置卡「模型」页没有管家一段，私聊顶层每条消息开一个话题。
- 不设或其他值：有管家，私聊顶层的消息交给它。以前设置卡上能把“私聊顶层的消息”改成“每条直接开一个话题”，已下线：`main-thread.json` 里的 `mode` 不再读，以前选了纯话题的部署升级后有管家，要纯话题就设 `COVEY_BUTLER=0`（[已下线的功能](legacy.md)）。
- 管家的设置在 `<state>/main-thread.json`，工具请求在 `<state>/main-thread/requests/`。管家的会话没选 Harness 时用 Claude Code，没启用 Claude Code 时用启用了的 Codex 或 Antigravity，再没有时 DeepSeek Harness（`app/butler_harness.py`）；设置卡「模型」页的管家一段可以换（`harness`，见[管家 · 换 Harness](butler.md#换-harness)）。Claude Code 没调通的新装，`./install` 在服务第一次启动前写好调通的那个，如 `"harness": "codex"`（`core/butler_settings.py` 的 `preset_harness`，文件里已经有 Harness 的不动）。
- `main-thread.json` 里旧的 `"desk_topics": true` 读到也按 `false` 处理，启动时记一行 warning，见[已下线的功能与旧配置](legacy.md)。
- 专项开着时，话题能把只有管家能办的事转给管家（检查点 `ask_butler`，记录在 `<state>/butler-asks/`），没有单独的开关，见[在话题里说开专项](projects.md#在话题里说开专项)。

### 管家工具预算

`COVEY_BUTLER_TOOL_BUDGET`：默认不设，管家照旧只在自己调满 6 次工具时提醒一次。设成正整数 N 时，管家自己的一轮（主会话和[同时做几件事](butler.md#同时做几件事)的各路，不含负责人）最多调 N 次干活的工具：跑命令、读写文件、搜索、联网、派子 Agent；Bridge 的工具和别的 MCP 服务的工具不算。第 N+1 次起被拦下，拦的话要它把剩下的交给话题、对用户说一句放到了哪；已经查到、够答的直接答。这样管家的一轮短，你的下一句大多直接进管家自己的会话，不用另起一路。

- **谁来拦**：Claude Code 用它的 PreToolUse hook（`backends/claude/hooks.py`）；Antigravity 用这一轮私有 HOME 里的 `~/.gemini/config/hooks.json`：你自己的钩子原样保留，再加一个 PreToolUse 命令（`backends/agy/budget_hook.py`，agy 1.5.20 实测）。你的 `hooks.json` 不是纯 JSON 对象时，这一轮不加预算，你的钩子照旧。Codex 没有按次数拦一次调用的钩子，改成在第 N 次提醒；DeepSeek Harness 两样都没有。
- **不限的时候**：用户这句话说了“你直接做”“别开话题”“就在这儿做”。
- **打开和关掉**：按[改开关三步](#改开关三步)设或去掉 `COVEY_BUTLER_TOOL_BUDGET`。参考：ClaudePartner 定的是 3 次。

### 管家规则

`COVEY_BUTLER_RULES`：默认开，设 `0`、`off`、`false`、`no` 才关。管家的规则里，“只读的、一两分钟能做完的自己做完直接答”和“可能超过一两分钟的交给话题”这两条换成管家规则：几秒能答完的直接答，要查、要跑、要改、预计超过半分钟的用 `topic_start`、`topic_send` 派给话题，对用户只说一句放到哪个 T 号、大概多久。用户明确说“你直接做”时例外。`topic_start` 的工具说明也换成同样的说法（Bridge 把变量交给管家会话里的 MCP 服务，由它列工具）。其余规则一条不动；设成 `0` 时每轮提示词和工具说明都回到只读的自己做完、超过一两分钟交给话题的老说法（`tests/golden/butler_prompt.txt`）。规则全文和旧会话什么时候用上新规则，见[管家 · 管家规则](butler.md#管家规则)。

- 关掉按[改开关三步](#改开关三步)做：设 `COVEY_BUTLER_RULES=0`。
- 不影响话题的规则、工具清单（只换 `topic_start` 的说明）和卡片；跑过 `CARD_AFTER`（90 秒）才出卡的兜底照旧，没有另设变量。

### 派发卡

`COVEY_DISPATCH_CARD`：默认开，设 `0`、`off`、`false`、`no` 才关。管家用 `topic_send` 把一件事转给已有话题后，在用户那条提问下面发一张**活卡片**（回复到提问、进它的串，聊天区顶层只留管家的回答；`topic_start`、`topic_fork` 开新话题时不发：话题串挂在提问下面，或它的话题卡就在顶层；带 `project` 的转交照旧发在顶层，顶上“你问”块链到提问）：卡头是话题的 T 号和标题加状态（在做、等你、做完、失败、已停），一行灰字写开始时间和用时，折叠面板“进度”写工作区和当前步骤，下面是输入/输出灰框，按钮是补充、停止、打开话题。`dispatch_cards` 后台线程每秒读一次话题的任务记录，内容变了且离上次写超过 2.5 秒才整卡刷新一次。话题的结论回带发出后，卡缩成一行“✅ 做完 · 看结论 ›”（链到聊天区的结论），之后不再刷新。说明见[管家 · 派发卡](butler.md#派发卡)。

- 关掉按[改开关三步](#改开关三步)做：设 `COVEY_DISPATCH_CARD=0`；关着时不起后台线程、不发这张卡，话题的任务卡、回带和小卡（`hook_card`）和原来一样。
- 记录在 `<state>/main-thread/dispatch/`，7 天没动的由维护删。

### 主目录与常用路径

主目录就是服务的 `--workdir`（参数名不变）。话题记录里写着 `home_start` 的话题从主目录启动；管家和负责人开的、启动卡和网页开的、专项负责人和分叉出来的话题都由 `core/topics.py` 的 `mark_home` 写它，同时只写一次 `started_at` 和 `slug`（话题产物目录按它们命名，之后不再变），以及开工时的主目录 `home` 和产物模板 `runs_template`（`home.json` 当时的值；没有 `home.json` 不写；分叉沿用源话题的，负责人不沿用管家的）。话题按开工时的主目录继续跑（`core/home.py` 的 `of`）：服务的 `--workdir` 换了以后，老话题的主目录段、`COVEY_HOME`、Claude Code 的主目录搜索 hook 和产物目录都还是开工时的（没记 `home` 的旧话题取它的 `workdir`，那就是当时的主目录；记了 `runs_template` 的按它算产物目录，没记的按现在的 `home.json`），每轮主目录段逐字节不变；新话题从新的主目录开工（`resolved`），整理记忆也按新的算。没换过主目录的部署三者相同，行为不变。设备上开的话题不算。从主目录启动不经工作区列表：话题记录的 `workspace_name` 写主目录的目录名、`workdir` 写主目录（给旧版任务进程读），`workspace-config.json` 不读也不写（不记 `recent`）。之前开的话题照它的 `workdir` 跑，规则里照旧是工作区那一段。第一次启动时 `core/migrate.py` 的 `home_v1`、`repos_v1` 两步写 `home.json` 和常用路径（只在文件不在时写；`--apply` 的维护没有主目录，留给 Bridge 启动时做）。

- **主目录**（`core/home.py`）：接管的已有目录（`./install --workdir` 给的、你装之前就有的）一个文件都不写，Bridge 启动和重跑 `./install` 也只看一眼有没有标记文件。Covey 新建的主目录（新装默认 `<数据根>/home`，普通目录，不 `git init`；`seed_home`）有标记文件 `.covey-home`、不超过 45 行的打理规范 `AGENTS.md`（同样内容的 `CLAUDE.md`）、`.ignore`、`.skills/`（`.claude/skills`、`.agents/skills` 指向它）和 `tasks/{sessions,runs,shared}/` 加一份 `tasks/README.md`。规范写目录分工（`tasks/sessions` 放临时脚本和交接说明，运行数据、日志、缓存和临时文件放本话题产物目录（每轮规则里写着，按 `home.json` 的模板算，标准段不写死目录；仓库或「自己的约定」另定了数据目录的照它的），`tasks/shared` 放复用工具，不写系统 `/tmp` 和主目录根）、仓库与设备（进仓先读它的规范，改仓用 `covey repo use <名字> --write`，正式代码回各自仓库；去别的机器用 `covey device`，守只读）、安全与搜索（不碰密钥，搜索限范围、设超时，超时或被截断就缩小范围、没搜完不说没有，停命令按进程组，写文件用带引号的 heredoc），以及经验写回哪（个人偏好、协作规矩和放行授权进记忆，本机环境：工具装在哪、数据和缓存放哪、目录约定写进主目录的 AGENTS.md，仓库的坑回仓库的 `AGENTS.md`，重复的流程做成 `.skills/` 里的 Skill；记忆这头的同一条分流见 [web.md 数据约定 v53](web.md#数据约定-v53记忆分流与-agentsmd-建议)）。换主目录前的路径校验是 `core/home.py` 的 `check_home`：要绝对路径；不是根、家目录、`/root`；不在临时和系统目录、数据根（`<数据根>/home` 除外；主目录包含数据根可以）、状态目录、release 和检出里；是目录，或父目录在；写得进（写一个探针再删）；和现在的不同；只能是本机路径。另报第一层的情况（空不空、几项、有没有 `AGENTS.md`、`CLAUDE.md`、`.covey-home`、`.git`）和剩余空间，不递归。它只给网页换主目录用（下一条），启动时不查：主目录就是家目录的老部署照样起得来。
- **换主目录**（网页设置的「工作空间」，数据约定 v54；`app/launch/home_switch.py`）：只在 Bridge 由 Manager 托管、服务清单的命令里有 `--workdir` 时能换（`home.can.switch`），手工起的 Bridge 网页上只读，照旧 `./install --workdir <目录>`。先 `home_check` 查路径（上一条的 `check_home`），再 `home_set` 选「Covey 新建」（目录不存在、空的或已有 `.covey-home`）或「接管」（原文件不动；可勾「在 AGENTS.md 开头加上 Covey 标准段」，加之前旧内容先存进 `<状态目录>/home-files/` 的快照，加完和新装的一样是标准段加“自己的约定”一节、原来的内容在这一节下面，之后随 Covey 升级），可顺手改 `home.json` 的四项。保存后 Covey 只等重启会打断的事（`service/manager.py` 的 `restart_refusals`：没有自己任务进程的任务、启动卡在建 worktree、代答批次在发送），每 30 秒看一次、最多 10 分钟，在自己任务进程里跑的话题不等；然后改清单、重启一次。服务清单的 `workdir` 和命令里的 `--workdir`、数据根 `install.json` 的 `workdir` 只经 `service/manager.py` 的 `move_home` 一起改（`covey_service.py set` 不收主目录），重跑 `./install` 不会改回旧的。在跑的话题由新 Bridge 接回、在原目录跑完；之后新开的从新目录开工；管家、它的并行线和各专项负责人这类不从主目录开工的长会话，换的那一刻还在旧主目录的，记下 `pinned_home`，之后 `COVEY_HOME` 和搜索 hook 跟着它们自己的目录和会话走（`core/home.py` 的 `pinned`）。新目录起不来会自动换回，细节和手工换回见[运维 · 换主目录](operations.md#换主目录)。
- **规范的标准段**：`AGENTS.md`、`CLAUDE.md` 里 `<!-- covey-home-rules:begin v<版本>… -->` 到 `<!-- covey-home-rules:end -->` 之间是 Covey 的，段外（默认的“自己的约定”一节）是你的。开始标记写着标准段的版本（`core/home.py` 的 `RULES_VERSION`，正文一改就加一；以前没写版本的旧标记算 0），找标记只认前缀，新旧版本互相都能换。Bridge 每次启动和重跑 `./install` 时对 Covey 新建的主目录做一次 `refresh`：标准段换成这一版的，段外一字不动；还和旧版 5 条模板逐字一样的整份换成新版；没有这两行标记、已经手改过的不动；缺的文件（如旧主目录没有的 `tasks/README.md`）补上，已有的不覆盖。接管的主目录只看 `AGENTS.md`、`CLAUDE.md`：是普通文件、标记恰好一对的（你自己加了标准段）同样换成这一版的标准段、权限位不变，别的一个字不写。内容没变就不写。标准段和每轮系统规则里“主目录的规矩”的原文都在 `core/home.py` 的 `RULE_LINES`（按条存，每条分标准段、本机话题、外部话题三处的说法），两边都从它拼；每轮那段是 Prompt 缓存的前缀，`tests/test_home_repos.py` 冻结了它的摘要。标准段里点名的两个目录（脚本和交接说明的 `tasks/sessions`、复用工具的 `tasks/shared`）按这个部署 `home.json` 的脚本目录模板写（`core/home.py` 的 `standard_part`：模板里第一个变量之前的目录，和它旁边的 `shared`；如模板 `{home}/misc-tasks/sessions/…` 写成 `misc-tasks/sessions`、`misc-tasks/shared`），用默认模板或没有 `home.json` 时文字和摘要都不变。
- **`<状态目录>/home.json`**：话题产物目录和会话目录的模板（`runs_template`、`sessions_template`，变量 `{home} {date} {no} {slug} {topic8} {run}`）、`run_scope`（`topic_day` 同一话题同一天共用一个运行目录，`turn` 每轮一个）、`cache_env`（`true` 时 Harness 进程的 `TMPDIR`、`XDG_CACHE_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`npm_config_cache` 指到运行目录的 `tmp/`、`cache/`，写不进就不设，不悄悄退回 `/tmp`）。有这个文件时话题规则里才写“本话题产物目录”；Covey 新建的主目录第一次启动时写默认值，接管的目录不写（产物放哪由它自己的 `AGENTS.md` 说）。网页上也能改这四项（设置操作 `home_config`，模板先校验，接管的目录点了才新建这个文件，见 [web.md 数据约定 v52](web.md#数据约定-v52主目录块与主目录的文件)）；主目录的 AGENTS.md 和 `.ignore` 也能在网页上直接改，每次保存前比内容哈希、接管的目录先存快照到 `<状态目录>/home-files/`。
- **常用路径** `<状态目录>/repos.json`（`core/repomap.py`，唯一来源）：每一条的名字、路径、类型（`kind`：`git` 是仓库，没写的旧条目也是；`dir` 是没有 `.git` 的普通目录，比如放脚本的目录，只能原地改）、在哪台机器（本机的写绝对路径；[设备](#多设备开发中默认关)上的写 `别名:/绝对路径`，`device` 是别名，只能原地改，本机从不碰它）、用途、状态（`active`；`readonly`、`frozen` 不能改）、写入方式（`worktree` 按话题建 worktree，`inplace` 原地改；Covey 新建的主目录默认 `inplace`，接管的默认 `worktree`）、默认分支、规范文件（目录可以是 `README.md`：网页加目录时，它没有 `AGENTS.md`、`CLAUDE.md` 但有 `README.md` 就记它）。设备上的条目，不认它的旧版本（回滚一档）读不到也不误用：它的路径不以 `/` 开头，旧版本当它是“读不懂的条目”原样写回。第一次启动从旧的工作区列表（`workspace-config.json`，用途取 `main-thread.json` 的 `workspace_notes`，写着“冻结”的记成 `frozen`）和主目录下一层的 git 仓库（`.git` 是目录的；`.git` 是文件的是 worktree，不列）生成，旧文件保留。之后常用路径只在用户说了才变：话题里用户明说要记住、改用途或状态、去掉一个路径（`covey repo add|set|remove`，下面一条）、对管家说（`repos_edit`）、点答案卡上的「记下」或待审核里的「采纳」、网页设置里的「工作空间」里改。话题读过、写过而常用路径里没有的仓库，一轮结束时只记进观测账本 `<状态目录>/path-observations.json`（`core/path_ledger.py`：每个路径见过的话题（至多 8 个）、最近一次、读写和被你提到几次、类型、最后一次的任务；至多 200 条，60 天没再见到的下次写时去掉），不进常用路径（以前写过就补进来，话题的草稿和夹具也进去了）。话题用到常用路径里还没写用途的仓库时（开着记忆、能用本机文件的话题），这一轮的仓库段点出这些仓库，请它读过之后在检查点按固定格式交一句：`repo_purposes`，`[{"path": "<仓库绝对路径>", "note": "一句话，至多 60 字，只写它是做什么的"}]`（`app/turns/repos_turn.py` 的 `REPO_NOTE_RULE`）；一轮结束时 Bridge 只收这个话题用到的、常用路径里没写用途的本机仓库（写 worktree 的路径也记到仓库上），正文压成一行、至多 200 字，像密钥的不收，记进观测账本的 `purposes`（`app/launch/path_notes.py` 的 `purposes`）；整理记忆提「补用途」时先用这一句，没有才从 README 取，你采纳了才写进常用路径；一个仓库有了这一句，后面的轮次就不再请话题写。账本不收主目录本身和它的上级、数据根、主目录的运行和会话目录根（按 `home.json` 的两个模板算，Covey 新建的主目录是 `tasks/runs`、`tasks/sessions`，`core/topic_repos.py` 的 `skip_roots`）、worktree、`/tmp` 这类临时目录、`exclude` 里的、已登记的（和它下面的）和你说过「不用」的（`core/path_memory.py` 的 `eligible`）。常用路径还是空的时，一轮结束后你提到或话题用到一个这样的项目，答案卡底部多一行“发现新仓库 foo，要记进记忆里的常用路径吗？”和「记下」「不用」（不发问题卡；一个部署一共至多 2 次，同一路径只提一次；「不用」记进账本的忽略名单，以后不提也不推）。每天的[整理记忆](butler.md#记忆)顺带看一眼：账本里 2 个以上话题用过或写过的、登记了却没写用途而它的说明文件写了一句的、目录已经不在或 60 天没话题用（也不是 60 天内刚加）的，各至多 5 条进待审核，你「采纳」才改，设备上的条目不看、不加设备、不改可写。没写用途时补的那一句取自目录顶层的 `README.md`（`# 名字：一句话` 标题的后半句，或第一段的第一句），再是 `AGENTS.md`、`CLAUDE.md` 里说“这个仓库是……”的一句（每个至多读 4 KB，不读别的文件，像密钥的一行不取，没有就空着，`core/path_memory.py` 的 `describe`）。`repos.md` 由它渲染、不要手改：Covey 新建的主目录放主目录里，文件头写这个主目录；接管的放 `<状态目录>/repos.md`，文件头不写主目录（换过主目录后新旧两个主目录的话题共用这一份，写了会被轮流改来改去；主目录在每轮规则里已有）；表里每条写设备（本机或别名）和类型（仓库或目录），多设备开着时末尾再列「常用设备」（别名、名字、用途、可写还是只读；没有 ssh 的写“只能看状况，不能执行”）。它是 Harness 按需读的文件，不在一轮开头的系统规则里，名单变了不影响 Prompt 缓存。常用路径只经 `core/repomap.py` 的 `update` 写（文件锁 `repos.json.lock`；新版本写的键和读不懂的条目原样保留，读不出来的文件不覆盖），设置页每次改完立刻重新渲染 `repos.md`。
- **环境变量**：每个 Harness 进程（本机的，设备上的不给）都有 `COVEY_HOME`（本话题的主目录：从主目录启动的话题是开工时的那个）、`COVEY_TOPIC`（话题 id）、`COVEY_STATE`（状态目录），`PATH` 最前面是 `<数据根>/bin`；任务目录沿用 `COVEY_TASK_DIR`。`<数据根>/bin/covey` 是转发壳（`covey repo …` 到 `bin/covey_repo.py`，`covey memory …` 到 `bin/covey_memory.py`，`covey device …` 到 `bin/covey_device.py`，见[设备通道](#设备通道随多设备开)），安装和每次部署（`scripts/deploy_bridge.sh`）时写成指向新 release。同一个目录里还有 `rg`、`find`、`fd`、`du`、`tree`、`grep`、`ls` 的搜索垫片（不限深度地递归搜整个主目录时拒绝，其余原样执行真程序），和 `covey` 一起写，规则见 [Harness · 执行权限](harnesses.md#执行权限)。
- **`covey repo`**：`list`（常用路径，标出本话题用到的）、`use <名字|路径> [--write]`、`status`（本话题用到的仓库、目录、分支、没提交的改动）、`add <路径> [用途]`、`set <名字> <用途|可用|只读|冻结>`、`remove <名字>`、`prune-plan [--legacy <目录>]`，都可加 `--json`。`add`、`set`、`remove` 是用户明说要改常用路径时用的：当场核对（目录在不在、是不是别的仓库的 worktree、名字在不在常用路径里），写进本任务 `runs/<任务键>/repos.json` 的 `edits`（和 `use` 的 `requests` 分开，旧版本不当它是 `use`）；一轮结束、确认是用户自己这一轮的话（结束得好、他的话、他的私聊、不是代答话题）后，Bridge 才改常用路径（`app/launch/path_notes.py`、`core/path_memory.py`），答案卡底部一行回执“已记下常用路径：foo（推荐服务）”，带「不对」（这条没被改过就撤销）和开了网页时的「去工作空间」（`/settings/workspace?path=foo`）。仓库里的子目录记成这个仓库（至多往上 3 层找 `.git`）；设备上的路径写 `别名:/绝对路径`，那台设备要已在设备名单里，设备本身的可写、只读不在这里改。一轮至多 3 条。`use` 打印目录和它的规范文件开头（`AGENTS.md`/`CLAUDE.md`，或这一条记的规范文件，至多 4 KB），只写本任务的 `runs/<任务键>/repos.json`（`core/run_dir.py` 的 `REPOS`），一轮结束时 Bridge 把它并进话题记录。规范被截到 4 KB 时不算读过（`rules_cut`），话题里仍记“未读”。目录（`dir`）不建 worktree，`--write` 就是原地改（和 `inplace` 的仓库一样进 Codex 的可写根）。设备上的路径：打印它在哪台设备上、本机读不到；规范开头经设备端小程序的 `get` 取（至多 4 KB、8 秒，多设备没开或连不上时写明没取到）；`--write` 只登记（话题记录里那一条带 `device`，本机的改动对比、可写根都不算它），设备是只读（`access: read`）时拒绝。
- **worktree**：`use --write` 在 `<数据根>/worktrees/T<号>-<话题 id 前 8 位>/<仓库>/` 建或复用本话题的 worktree，分支 `topic/T<号>-<id8>`，从远端主干开（`git fetch` 至多 20 秒，取不到用本地主干），同一话题同一仓库加锁，不会建两次；`git worktree add` 中途失败时删掉它刚建的分支。基线提交（`base_oid`）记进 `repos.json`，这一轮的改动对比从它算。`inplace` 的仓库不建 worktree，直接在仓库里改；`readonly`、`frozen` 的仓库 `--write` 被拒。
- **只读用仓库**：不带 `--write` 的 `use` 不读原仓库目录（它可能落后主干几十个提交），而是先 `git fetch`，在 `<数据根>/worktrees/_read/<仓库>/<提交前 12 位>/` 建或复用 `origin/<主干>` 的 detached 只读 worktree，打印它的路径、提交号和提交时间，规范开头也从它取；同一提交各话题共用。fetch 没成功时用本机上次取到的 `origin/<主干>`，写明“可能落后，未能确认是最新主干”；建不了（如 Codex 只读沙箱里还没有这个提交的只读 worktree）时读仓库目录本身，同样写明。没有 `origin` 的仓库和 `inplace` 的仓库照旧读仓库目录。话题记录里只读条目带这个 worktree，每轮的仓库清单写出它的提交号和时间；本话题已在改的仓库，只读不会换掉它自己的 worktree。
- **每轮提示**：从主目录启动的话题，系统规则里是主目录、常用路径文件 `repos.md` 的位置和主目录的规矩（话题内不变，能命中缓存）；每轮在消息末尾列本话题用到的仓库和规范读没读（`app/turns/repos_turn.py`）：派活时点名的、`covey repo use` 过的、写过的；只读过的照旧记在话题记录里，但不列（工作区要点按同样的口径找相关话题，`core/topic_repos.py` 的 `works_with`）。外部话题（`local: false`）的系统规则只有产物目录和外部版的规矩（[管家 · 外部话题](butler.md#外部话题)）。管家或负责人点名的仓库，第一轮就把规范开头（至多 4 KB）放进消息；某一轮改了一个仓库却没读它的规范，下一轮也放。放进去的是全文才算读过；只放了开头的仍记“未读”，不会每轮重放，之后写了它却还没读，下一轮再放；改到了原仓库目录（不是本话题的 worktree），下一轮提醒改用 worktree。之前开的话题不列仓库清单，但后两条照样有（它自己 `workdir` 所在的仓库除外：那是它原来的工作方式）。一轮的结果发出之前，Bridge 把它用到的仓库并进话题记录，下一轮读得到。
- **改动对比**：一轮开始前对话题要写的每个仓库（它的 worktree，或原地改的仓库；worktree 还没建的不拍原仓库目录）各拍一次快照；这一轮中途新建的 worktree 从它的 `base_oid` 算（复用的不算，之前留下的改动不归这一轮）；写过却没有基线的仓库只列文件名，不出 git diff（`core/diff.py`）。别的话题的 worktree 不会记成本话题的。
- **Codex 的沙箱**：`workspace-write` 时可写根除检查点目录外，还有本任务的运行目录、`<数据根>/worktrees/T<号>-<id8>`（开轮前先建好）和本话题要写的每个仓库的 `.git`（原地改的仓库和目录连它本身）。可写根在一轮开头定下：这一轮才用 `covey repo use --write` 声明的仓库，下一轮才进可写根，命令会这样提示。`danger-full-access` 不受影响。数据根在主目录里面时，worktree 本来就在 Codex 能写的范围里。
- **清理**：只读 worktree 每个用到它的话题每轮结束时续期（旁边的 `<提交前 12 位>.used`）；`use` 建新的只读 worktree 时，同一仓库一天没被用过、干净的只读 worktree 用 `git worktree remove`（不加 `--force`）删掉，有改动或未跟踪文件的留着。被删了的，话题的仓库清单会提示重跑 `covey repo use`。按话题分目录的写 worktree 不自动删：话题结束超过一天的，晚间汇总里有一节“话题 worktree”带「清掉」，网页设置的「工作空间」里也能点名删，都不加 `--force`、不删分支（[使用参考 · 早晚汇总](reference.md#早晚汇总)）。`covey repo prune-plan [--legacy <目录>]` 只读，列出每个 worktree 干不干净、合没合进主干、多久没动，以及清理用的命令（干净、已合入、一天没动的才给），不执行。
- 记忆的同义词表 `<状态目录>/memory/synonyms.json` 可选，和核心自带的通用表合并。

### 全文文档（设置里选，默认整段显示）

长回答整段上卡时一屏看不完、宽表挤在一起。不是环境变量：每个部署的使用者自己在设置里选「长回答」——飞书设置卡「模型」页最下面的「更多」，或网页设置「模型」页「新话题」下面那一行。默认「整段显示在卡片上」，卡片和原来一样（[UI 规范 · 拍板记录](ui.md#13-拍板记录) U10）；选「超过 3000 字转成云文档」以后，长回答卡上只留结论和要你定的段落，全文放进一篇飞书云文档（`app/turns/reply_docs.py`，存在 `main-thread.json` 的 `reply_doc`，下一条回答起生效）。

- **哪些算长**：去掉空白超过 3000 字，或 800 字以上且有两张表、或有一张 5 列以上的表。代码块里的表不算。
- **卡上留什么**：开头那一段（只是标题、冒号结尾或不到 16 字时再带下一段，超过 600 字在句末截断），加标题里写着“待你确认”“要你定”这类的段落，最后一行「📄 全文在云文档 · 约 N 字 · 几节 · 几张表 · 谁能看　打开全文」。这一轮中途的汇报照旧折在下面；产物、改动、输入/输出不变。话题里的答案卡和私聊顶层的回带都这样，两处链同一篇文档。
- **文档在哪、谁能看**：机器人身份 `lark-cli drive +import --type docx` 导入机器人云空间的「Covey 全文文档 / 日期」文件夹，根文件夹给用户完全访问；群里的回答另把这个群加成文档的只读协作者。同样的正文只建一篇（`<状态目录>/reply-docs/<摘要>.json`），重新投递照旧链它。不多线程，每篇导入约几秒。
- **建不成时**：用户还没私聊过机器人（不知道是谁）、应用没有导入云文档的权限、导入或加权限失败，都只记一行日志，这条回答照旧整段上卡。
- **网页工作台**不受影响，照旧显示全文。
- **已知限制**：管家自己的回答、负责人的汇报卡还是整段显示；文档建好后不随话题改动更新。

### 图解（默认关）

话题讲一个机制怎么运作、一个参数怎么影响结果时，在回答里放一张图解；多档的（比如 batch size 1、32、128、512）在飞书卡片上点按钮换图，网页工作台上也能切换。写法和样式见 `covey figure guide`（`covey/assets/figure/guide.md`），解析在 `core/rich_md.py`，卡片在 `cards/rich_body.py`，换图在 `app/clicks/figure_flip.py`。

- **打开**：`COVEY_FIGURES=1`（[改开关三步](#改开关三步)）。只管提示词：开着时普通话题第一条消息的规则多一句；关着时提示词和原来逐字相同。`covey figure` 命令、回答里的 ```` ```figure ```` 块、卡片上的换图按钮不看开关。
- **要什么**：有 Playwright 的 Python（`COVEY_PLAYWRIGHT_PYTHON`，不设用 `<数据根>/proxy-web/venv/bin/python`，就是代答、扫码补齐用的那个）和中文字体：系统字体里有就行，没有就把一个中文字体文件（ttf、otf、ttc，如 Noto Sans SC）放进 `<数据根>/fonts/`，出图时用自带的 fontconfig 文件（`<数据根>/fonts/.fontconfig/`）把它加进来。两样缺一样时命令退出 2 并说缺什么，模型改用文字。
- **出图**：`covey figure render <片段.html> --caption … [--vary 名字=值1,值2,… --default 值] [--theme light|dark]`。每档一张 PNG（宽 320px、3 倍像素）放在片段旁边，打印要放进回答的 figure 块。页面挂在一个不联网的地址下，除页面本身外的请求（别的网站、本机文件）都拒掉，域名一律解析不了、连 IP 也只能走一个不存在的代理（WebSocket 不走请求拦截）；一页 15 秒、整次（30 + 20×档数）秒出不来就停掉整个进程组。
- **只传它出的图**：出图成功后每张 PNG 旁边写一个隐藏的校验文件（`.<文件名>.figure`，内容是 PNG 的 sha256，`core/figure.py` 的 `made`）；图解里只有校验对得上的本地图会被上传到飞书和网页，别的文件、改过的图都不传，那一档不画。这样图解不会成为把机器上任意文件发出去的口子（正文里普通的图片链接照旧）。
- **发出去**：发卡前把每档的本地图上传换成图片 key（`feishu/outgoing_images.py` 的 `figure_images`，任务卡、单独的回答卡、私聊顶层的回带卡三条路都过它；保存的原文不改，重投重新上传）；一档传不上就少画那一档，全没传上只留说明。多档的卡带换图按钮、可更新，发出后记进 `<state>/fold-cards/`（`app/kept_cards.py`，维护按临时目录清理），点按钮整卡改写成那一档的图；记录不在了（旧卡、过了清理天数）按钮点了不变。

### 智能 UI（默认关）

话题要对比几组数、调一个参数看结果、几组数据放一张图里看时，在回答里放一个交互界面（围栏 ```` ```ui ````，内容是一棵 JSON 组件树）；点选项、调滑块时，依赖它的指标、文字、进度、图表当场重算，不再问模型。写法和组件清单见 `covey ui guide`（`covey/assets/ui/guide.md`），规格和表达式校验在 `core/ui_spec.py`（网页端 `web/client/src/cv/uiSpec.ts` 共用同一份样例），飞书卡片渲染在 `cards/ui_card.py`，回调重算在 `app/clicks/ui_input.py`。

- **打开**：`COVEY_UI=1`（[改开关三步](#改开关三步)）。只管提示词：开着时普通话题第一条消息的规则多一句；关着时提示词和原来逐字相同。`covey ui` 命令、回答里的 ```` ```ui ```` 块、卡片回调不看开关。
- **校验与安全**：模型写完 JSON 先跑 `covey ui check <界面.json>` 检查，通过后打印单行 JSON 围栏块和按默认值算出的指标。两端都不执行 `eval` 和模型 HTML，只允许受限表达式（数字/字符串/布尔、输入 ID 和常量、算术比较逻辑、受限数学函数；`pow` 指数不超过 1000、`round`/`fixed` 小数位数不超过 12）；整块上限 24 KB、120 个组件、8 层嵌套、20 个输入，校验不通过整块退成普通代码块。
- **飞书卡片与网页**：飞书上按输入选项数画成按钮行（最多 6 项）或可点折叠行（滑块按步长离散最多 20 档，避开 iOS 下拉框限制），图表画成 VChart；发出后连同规格记进 `<state>/fold-cards/`（`app/kept_cards.py`，带输入的回答卡同时登记进回答卡记录，和产物、记忆行共享同一份卡面），点选后重算并整卡替换该块。网页工作台在数据约定 v67 起用原生组件在浏览器就地实时重算（[web.md 数据约定 v67](web.md#数据约定-v67智能-ui)）。

### 仓库出口检查（默认关）

话题写进别的仓库的东西是给那个仓库里的其他人看的。这项检查看话题写进非 Covey 仓库的内容里有没有混进 Covey 自己的说法，分两层：每一轮结束、结果发出之前查这一轮写了什么，只提示（`COVEY_REPO_CHECK`，`core/repo_check.py`）；`git commit` 之前查这次要提交什么，查到就不提交（`COVEY_REPO_GUARD`，`core/git_guard.py`）。两层用同一套规则（`core/repo_words.py`），都不改写内容。先开提示，看日志没有误报了再开拦截。

- **认哪些**：只收很少有别的意思的几类。任何文件和提交说明里：对使用者的旧称呼后面紧跟日期，或“答、定、批准、批复、同意、点头、授权、要求、拍板”；部署授权的凭证号（`凭证 A12`）；`[Bridge 说明`、`[Bridge 唤醒`。文档（`.md`、`.markdown`、`.mdx`、`.rst`、`.txt`、`.adoc` 和 `README` 这类）和提交说明里：记忆里有的短码。文档和提交说明的标题里：话题号（`T123`，小于话题计数才算；提交末尾的 `Covey-Topic:` 行就是写它的地方，不算）。文档里：这台机器上的绝对路径（`/mnt/<x>/…`、`/home/<x>/…`，`/mnt/<x>`、`/home/<x>` 在本机存在才算）。
- **不看哪些**：Covey 自己的仓库（名字是 `covey`、`covey-internal`，worktree 按它原仓库目录的名字算，或根目录里有 `covey/core/diff.py` 的）。引用别人原话的地方：代码块（围栏）、`>` 开头的行、文档里一行中间 ` > ` 之后的部分（`- 日期「问题」 > 原话` 这种逐条摘录），以及 “”「」『』 里的字（套着的也算；没合上的算到行尾）。记录类文件（`.jsonl`、`.ndjson`、`.csv`、`.tsv`、`.log`，原始语料、导出数据），以及仓库在 `.gitattributes` 里标了 `linguist-generated` 或 `linguist-vendored` 的文件（生成的、别处搬来的）：要让检查跳过某个目录，在那个仓库里加一行如 `raw/** linguist-generated`。
- **一轮结束时的提示**：看这一轮改动对比里的仓库（见上一节的「改动对比」），只算这一轮自己写的：还没提交的新增行，和这一轮在这个检出里提交的（`HEAD` 的 reflog 里快照之后的 `commit`、`rebase (pick)`、`cherry-pick` 这类，`core/diff.py` 的 `own_commits`；新增行用 `git blame` 认出处，`line_commits`）。`pull`、`merge`、`rebase` 到主干时带进来的别人的提交不算，哪怕是刚推上去的。提交说明也一样，只看这一轮自己的提交（最新 50 个，不含合并提交）。同一个仓库、同一个文件（或提交说明）、同一行字，14 天内日志里已经有了的不再报（rebase 会把这一轮之前的提交重放一遍）。reflog 读不出来时退回旧做法：改动对比里的新增行都算，提交只看快照之后提交的。
- **查到以后**：这一轮的答案卡底部多一行「仓库检查」，写哪个仓库、几处、前 3 处的位置和类型（结果写在任务卡上时接在改动摘要后面；记进这一轮的 `diff.json`，重新投递也带着）；每处一行记进 `<状态目录>/repo-checks.jsonl`（时间、话题、任务、仓库、位置、文件、类型和那一行的前 160 字，超过 4 MiB 换到 `repo-checks.jsonl.1`），`bridge.log` 记一行 `repo check`；同一行放进这个话题下一轮提示词的末尾（话题记录的 `repo_checks`，每轮结束时换成这一轮的结果，没查到就清掉），请它确实写进去了的就改掉，误报不用管。
- **提交前拦**：`<数据根>/bin/git` 是 Covey 的 git 垫片（`core/home.py` 的 `GIT_SHIM_TEXT`，和搜索垫片一样每次部署写一遍、在每个本机 Harness 进程的 `PATH` 最前面；`bin` 里已有不是 Covey 写的 `git` 不覆盖）。开关关着、不是 Harness 进程（没有 `COVEY_HOME`）、不是 `git commit` 时，它在 sh 里直接转给真的 git。开着时先查这次要提交的新增行（`git diff --cached`；带 `-a` 或路径时是 `git diff HEAD` 的那些）和 `-m`、`-F <文件>` 给的提交说明；合并提交和 `-p` 交互提交只查说明。查到就在标准错误输出列出位置、类型和那一行，写明该怎么改，退出码 1，不提交；查的过程出错一律放行。确实是误报（逐字引用的原话、示例）时，那一条命令前加 `COVEY_REPO_GUARD_SKIP=1` 跳过。
- **打开**：`COVEY_REPO_CHECK=1`、`COVEY_REPO_GUARD=1`（[改开关三步](#改开关三步)），两个各管各的。都关着时不读这些仓库、不写日志和话题记录，提示词、卡片和原来一样，`git` 照常。
- **已知限制**：文件里的新增行仍按改动对比找，提交出处靠 `git blame`，被改写过的行（冲突解决、整行替换）算到改写它的那次提交；飞书回复本身不在这里查，也不替换。

### 多设备（开发中，默认关）

让话题能去另一台机器（Linux，经 ssh）上看和干活：话题仍从主目录启动，用 `covey device` 在设备上跑命令、取放文件（旧版开在设备上的话题还能续接）。设备上能跑 Claude Code、Codex 和 Antigravity；默认关，真机验收在进行。结构、连接、离线恢复和文件进出见[架构 · 设备](architecture.md#设备多设备默认关)，Harness 在设备上的差别见[Harness 说明](harnesses.md#在设备上运行)。

**打开**：`COVEY_DEVICES=1`，再写 `devices.json`（`$COVEY_DATA_HOME/devices.json`，或 `COVEY_DEVICES_FILE` 指的文件），改完文件重启。设备要能从 Bridge 所在的机器免密 ssh 过去，而且 `known_hosts` 里已经有它的主机密钥（先手动 `ssh` 一次）：Covey 从不问密码。

```json
{"schema": 1,
 "defaults": {"patience_minutes": 15, "waiting_patience_hours": 6, "connect_seconds": 5},
 "devices": {
   "gpu1": {"title": "GPU 1", "ssh": {"host": "gpu1", "options": ["-p", "2222"]},
            "harnesses": ["claude", "codex"], "env": {"HTTPS_PROXY": "http://proxy.example:3128"}}
 }}
```

| 字段 | 含义 |
| --- | --- |
| `schema` | 必填，现在是 `1`。写错的字段名、多出来的字段都会报错，不会悄悄忽略 |
| `defaults` | `patience_minutes`（断线多久后这一轮按中断处理，默认 15，1 到 1440）、`waiting_patience_hours`（Agent 在等你回答时放宽到多久，默认 6，1 到 168）、`connect_seconds`（ssh 连接超时，默认 5，1 到 60） |
| 设备的 `patience_minutes`、`waiting_patience_hours` | 可选，只改这台的耐心值（范围同 `defaults`） |
| `control_dir` | ssh 主连接套接字放的本地目录：绝对路径，不放网络盘，最长 41 字节（Unix 套接字路径有长度上限，太长时配置报错）。不写用 `/tmp/covey-ssh-<uid>` |
| 设备别名 | `devices` 的键，`[a-z][a-z0-9-]{0,23}`。工作区写成 `别名:路径`，例如 `gpu1:/home/me/proj`、`gpu1:~/work`（`~` 是设备上的家目录） |
| `title` | 卡片上显示的名字，默认就是别名 |
| `home` | 可选，设备上的主目录：`/` 开头的绝对路径，或 `~`、`~/…`（`~` 是设备上的家目录，不在 Bridge 这边展开）。不写时照旧 |
| `access`、`note` | 可选，`access` 是 `write`（可写）或 `read`（只读），`note` 是一行用途（至多 60 字，进 `repos.md` 的「常用设备」表）。网页设置里的「工作空间」写它们，新加的设备是 `read`。常用路径在只读设备上的条目 `covey repo use --write` 被拒；`covey device` 在只读设备上只能看，见[设备通道](#设备通道随多设备开) |
| `ssh` | 可选。不写的机器只能看状况、不能执行（只装了监控节点、Bridge ssh 不过去的机器）：它出现在名单和网页里，开话题、目录浏览、自检都不认它 |
| `ssh.host` | `~/.ssh/config` 里的别名或 `user@host`。不能有空格，不能以 `-` 开头 |
| `ssh.options` | 追加的 ssh 参数（`-J` 跳板、`-p`、`-i` 等）。Covey 自己的选项排在前面，这里改不掉它们 |
| `ssh.python` | 设备上的解释器，默认 `python3`（3.9 起） |
| `harnesses` | 这台设备上要用的 Harness：`claude`、`codex`、`agy` 的子集（`core/roster.py` 里 `devices` 为真的，扩展的 Harness 也看这一列），不写时是 `claude`、`codex`。`dsh` 不能写，配置报错时点名（原因见 [Harness 说明](harnesses.md#在设备上运行)） |
| `env` | 只写要覆盖设备环境档案的变量（比如这台机器出网要的代理）。值里不能带 `user:密码@` |
| `login_shell` | `true` 时自检再用登录 shell 取一次环境变量（`.bashrc` 里设的代理）。默认 `false` |
| `spaces` | 谁可以用这台设备：`owner_private`（默认，用户私聊）、`personal_groups`、`team`（显式写才开）。代答群和没绑定的群永远不能用；`covey device` 也按它拦 |

**网页管理**（网页工作台设置里「工作空间」的「常用设备」，开着多设备或有监控节点就有；一台远端机器都没有时收成一行「＋ 添加远端设备」）：一台机器一行，`devices.json` 和监控节点（下一节）按别名并在一起：名字、用途、可写或只读、ssh 和 Bridge 上次经 ssh 连没连上（`<状态目录>/devices/<别名>/health.json`）、节点在不在线和最近一次样本（CPU、内存、磁盘画成三张监控图，近 1 小时或近 24 小时，读 `<状态目录>/nodes/<别名>/minutes/`）、最近一次体检。能添加（填了 ssh 先体检，过了才写进 `devices.json`，默认只读；不填 ssh 就是只看状况的机器）、改名字和用途和 ssh、切可写或只读、移除（只从 `devices.json` 去掉，`<状态目录>/devices/<别名>/` 的记录留着，同名的监控节点一起撤销）、体检、经 ssh 装监控节点。网页不收密码和私钥。`devices.json` 只经 `core/devices.py` 的 `update` 写：文件锁 `devices.json.lock`、整份校验后一次写回，没动到的键和条目原样保留，校验不过或读不出来时不写。**体检**是自检的前三步（ssh BatchMode 5 秒、推设备端小程序、`hello`），不查 Harness，结果记进 `profile.json` 的 `check`（`steps: 3`），设备原来的环境档案不动。在同一段的「常用路径」可以选一台设备、填它上面的绝对路径（或直接填 `别名:/绝对路径`）加常用路径：由那台设备查（至多 5 秒），有 `.git` 记成仓库，没有记成目录。飞书设置卡的「设备」页只多一行名单摘要和“去网页管理”，不在卡上改。

**用**：新话题已经不能开到设备上：启动卡和网页开新话题没有「执行设备」一项（已下线），旧卡上选了设备或设备工作区、管家和负责人开话题带 `别名:路径`，都当场拒绝，提示从主目录开、在话题里用 `covey device`（下面的[设备通道](#设备通道随多设备开)）；换配置也只让已经在设备上的旧话题换到设备工作区。已经开在设备上的旧话题照旧续接，下面的字段、自检和限制对它们仍成立。以前的做法（目录浏览器里输入 `gpu1:/home/me/proj` 登记成设备工作区，开话题时选它）留作旧话题的记录，登记还能做，开话题时会被拒绝。

**自检**：`python3 -B bin/covey_devices.py --state-dir "$STATE_DIR" check gpu1`（`list` 只打印每台设备最近一次的结果），新加设备、改了 ssh 或代理设置后跑一次，见[运维 · 设备自检](operations.md#设备自检)。失败时写明是哪一步：连不上、没装、没登录、超时，或连不上模型服务（去哪里设 `HTTPS_PROXY`）。

**已知限制**：
- 只有 Linux 设备真机验证过；能上设备的是 Claude Code、Codex 和 Antigravity，dsh 不能。Antigravity 在设备上用设备自己的 Google 登录（没登录时这一轮当场拒绝），不能执行中补充（下一轮再说）。
- 设备上的话题没有回退、压缩和分叉（按钮不出现）。
- 管家自己的工作区不能是设备；以前开在设备工作区的专项，负责人留在 Bridge 本机，新话题从主目录开。不能用「独立 worktree」（管家设置是独立 worktree 时，设备话题出预选原目录的启动卡），换配置不生成旧模型的摘要。
- 任务卡和答案卡不显示改动摘要；产物只能是设备工作区里的文件（目录请打包）；回复里指向设备文件的 Markdown 图片不上传。
- 设置卡上设备的状态行读的是最近一次自检的结果，不会自己去自检。

### 设备通道（随多设备开）

主目录里的话题不搬到设备上，也能去设备上干活：Harness 留在 Bridge 这台机器上，从自己的 shell 调 `covey device`（`bin/covey_device.py`，经 `<数据根>/bin/covey` 转发，实现在 `core/device_cli.py` 和 `core/device_access.py`），命令在设备上跑、文件取回本机改。回退、压缩、Bridge 工具照常（Harness 没离开 Hub），设备上只要 Python 3.9 起和免密 ssh，不用装 Harness、不用登录。结构和护栏见[架构 · 设备通道](architecture.md#设备通道)，三家 Harness 的差别见 [Harness · 设备通道](harnesses.md#设备通道)。

**打开**：和多设备同一个开关，`COVEY_DEVICES=1` 加 `devices.json`（上一节），不另加开关。关着时（开着但 `devices.json` 里一台设备都没有也一样）一轮开始不写设备通道的文件、主目录段不加那句设备用法，结束时只看一眼本任务有没有 `devices.jsonl`（没有就什么都不做），提示词和原来一字不差；关着时 `covey device` 只回一句“设备通道没开”（退出 3）。

```bash
covey device list                                              # 设备名单：能不能用、可写还是只读
covey device run gpu1 -- nvidia-smi                            # 一条命令（-- 后面原样是 argv，不经 shell）
covey device run gpu1 --dir ~/proj --timeout 600 -- make test  # 工作目录、最多等几秒（默认 120，最多 3600）
covey device run gpu1 -- sh -c 'cd ~/proj && git pull && make' # 要 shell 就自己写 sh -c，只有可写设备能跑
covey device ls gpu1 ~/proj                                    # 列目录
covey device stat gpu1 ~/proj/a.py ~/proj/b.py                 # 在不在、多大
covey device get gpu1 ~/proj/train.py                          # 取到本话题产物目录的 devices/gpu1/ 下
covey device put gpu1 ./train.py ~/proj/train.py               # 放回去（取回过的会核对没被改过）
covey device job start gpu1 --dir ~/proj -- python train.py    # 长任务，打印任务号 job-…
covey device job log gpu1 job-0123456789 [偏移]                # 按偏移补读输出，末尾给下一次的偏移
covey device job status gpu1 job-0123456789
covey device job stop gpu1 job-0123456789                      # 停整个进程组
```

- **谁能用哪台**（名单）：只认 `devices.json` 里带 `ssh` 的别名；没有 `ssh` 的只能看状况，`list` 里写明“不能执行”。设备的 `spaces` 决定哪些聊天能用：一轮开始时 Bridge 把这一轮聊天的空间（谁被服务照旧只经 `app/access.py`）写进 `runs/<任务键>/device-turn.json`，`covey device` 拿它和设备的 `spaces` 比；代答群和没开启的群什么都不能做。没有这个文件的任务（旧 release 起的任务进程）一律拒绝。不在任务里（终端里手动跑，没有 `COVEY_TASK_DIR`）按用户私聊算。
- **只读设备**（`access` 不是 `write`，网页新加的设备默认就是）：只能 `list`、`ls`、`stat`、`get` 和一条只读命令；`put`、`job` 和 `sh -c` 一律拒绝。只读命令是固定的一张表（`covey device --help` 列全）：`ls`、`cat`、`head`、`tail`（不带 `-f`）、`wc`、`stat`、`file`、`find`（要带 `-maxdepth`，不超过 4，不能 `-exec`、`-delete`）、`git status/log/diff/show/branch/rev-parse/ls-files/describe/blame/shortlog`（不能 `--output`，`branch` 只能列）、`ps`、`df`、`free`、`uptime`、`uname`、`nvidia-smi`（只能查）、`du`、`grep`、`rg`、`diff` 等，按 argv 跑、不经 shell。
- **只读的轮次**：专项负责人的轮（以及咨询轮、代答话题的轮）对所有设备都按只读设备处理，`get` 也只能取到本话题产物目录下。
- **钥匙和登录不出也不进**：`get`、`put` 不碰 `.ssh`、`.gnupg`、`.aws`、`.kube`、`.docker`、`.codex`、`.claude`、`.gemini`、`.git`、`.env*`、`auth.json`、`credentials.json`、`.netrc`、私钥和证书文件这类路径，只读命令的参数也不能指向它们。设备上的命令的环境从设备的环境档案加 `devices.json` 的 `env` 开始，Bridge 的 `LARK_*`、`FEISHU_*`、`COVEY_*` 和名字像令牌、密码、密钥的变量一律不给；ssh 客户端的环境也去掉这些。
- **`run`**：退出码就是设备上命令的；超时（设备端按进程组杀掉）退出 124；输出 stdout 和 stderr 合计至多 1 MiB，多了截断并在末尾写明。退出码非 0、超时、截断时 stderr 末尾多一行 `[covey device] …` 说明。危险命令见下一条。
- **危险命令要用户先答应**（G4，`run` 和 `job start` 都管）：删目录（`rm -r`、`find -delete`）、杀进程（`kill`、`pkill`、`killall`）、停或重启服务（`systemctl`、`launchctl`、`service` 的 stop、restart、disable 等）、关机重启、格式化或擦盘、删停容器（`docker rm/stop/kill/prune`、`compose down`）、`kubectl delete`、`git push --force`（含 `-f`、`--force-with-lease`、`+分支`、删远端分支）、`git reset --hard`、`git clean -f`、`git branch -D`、`crontab -r`、卸载或重装包，包在 `sudo`、`env`、`timeout`、`xargs`、`nohup` 里、写在 `sh -c '…'`、`bash -lc`、`eval`、`ssh 主机 '…'` 里的也算。命中就退出 3，提示先用问题卡问用户（检查点写 `requires_user` 和 `questions`，这道题给一个 `id`），用户同意后带 `--approved <那道题的 id>` 重跑（也可以写问题记录号或 `记录号-第几题`）。Bridge 核对这是本话题里用户本人答过的题：别的话题的、管家或负责人代答的、群成员答的、还没答的、只写了补充说明或点了不处理的、选了“不回答此题”的都不放行。放行时审计那行记下依据（`approved`），任务卡执行过程写“用户已同意（答案号）”。终端里（不在任务中）没有话题可核对，危险命令一律拒绝，要做就直接 ssh 过去。只读设备和只读轮先被只读规则拦下，带答案号也不行。`make clean`、自己写的脚本这类看不出里面做什么的命令不拦，照规则文字该问的仍要先问。
- **改设备上的文件**：`get` 到本机（默认 `<本话题产物目录>/devices/<别名>/<文件名>`，也可以给本机路径），用 Harness 自己的编辑工具改，再 `put` 回去。`put` 只给可写设备；设备上已经有这个文件时，只有本话题取回（或放过）它、而且它的 sha256 和那时一样才覆盖，变了就拒绝、让你重新 `get`；这个话题从没取回过的已有文件要加 `--write` 才整个覆盖。单个文件至多 64 MiB，权限沿用设备上原来的。
- **Codex 原生快路**：Codex 话题用过一台可写、装了和 Hub 同版 codex 的设备后，从下一轮起把它挂成 Codex 自己的执行环境，命令和改文件直接落在设备上（[Harness · Codex 原生快路](harnesses.md#codex-原生快路)）。不另加开关：和设备通道一起开着；设备上装同版的 codex CLI（不用登录），在网页设置「设备」页点一次体检（或 `bin/covey_devices.py check`）记下 `exec-server` 握手。挂过哪些设备记在话题的 `topic.json` 的 `device_envs`；话题不想再挂，删掉这个字段，或把设备切成只读。
- **长任务**（`job`）：交给设备端小程序守着（它自己的进程组，stdin 是 `/dev/null`，stdout 和 stderr 进任务的 journal），断线、`covey device` 退出、这一轮结束都不停；`job log` 从字节偏移补读，每次至多 1 MiB，末尾写下一次的偏移和是否已结束。用户点停止结束的一轮，会停掉这一轮起的 `job`；其他结束方式（做完、失败、中断）不停。
- **一轮结束时的清理**：`run` 带着这一轮的标记，设备记下它的进程组；`covey device` 被打断（比如 Harness 自己的命令超时杀了它）而设备上的命令还在跑的，一轮结束、答案发出后 Bridge 让设备按标记收割；设备当场连不上就登记进 `pending-reap.json`，后台每分钟重试（见[运维 · 设备通道的审计与收割](operations.md#设备通道的审计与收割)）。
- **审计**：每次调用（含被拒的）追加一行到 `runs/<任务键>/devices.jsonl`：时间、设备、操作、命令（遮掉像密钥的值，至多 400 字）、目录、退出码、字节数、耗时。一轮结束时 Bridge 把它并进话题记录 `topic.json` 的 `devices`（每台设备一条：首末次时间、次数、各操作次数、起过的任务号、取回或放过的文件的 sha256），任务卡的执行过程里多一条「设备」，列最近 12 次调用（「gpu1：run `make test`，退出 0（3.2 秒）」）。
- **每轮提示**：本机话题的主目录段多一句固定的话（“要用别的设备：设备和设备上的目录在常用路径末尾，用 covey device……只读设备只能看，不能改。”），设备名单本身在 `repos.md` 末尾的「常用设备」表里按需读，名单变了系统规则不变，缓存不破。外部话题（`local: false`）不加这一句、不提设备；用户点名要用时命令照样能用，护栏一样。
- **退出码**：`run` 是设备上命令的（超时 124）；3 被护栏拦下（原因在 stderr 的 `[covey device]` 行，给模型看的中文）；4 设备没有答复或出错；2 命令行写错。加 `--json` 打一个 JSON 对象。
- **只读轮的设备工具**：shell 够不着 `covey device` 的只读轮（Codex 的只读沙箱；Antigravity、Claude Code 的负责人轮没有 shell）改用 `bridge_workspace` 服务里的 `device_list`、`device_ls`、`device_stat`、`device_get`，护栏和审计同上，由 Bridge 自己挂（不用另配）；外部话题、没有这一轮聊天能用的设备时不挂，见 [Harness · 设备通道](harnesses.md#设备通道)。
- **已知限制**：设备上不建 worktree、不做改动对比；文件目录不能整个 `get`（先在设备上打包）；只读轮的工具只能看（列目录、查属性、读文本或取回），跑只读命令（`nvidia-smi`、`ps`、`git log`）还得用有 shell 的轮次。

### 节点与机器状况（默认关）

设了 `COVEY_NODE_LISTEN` 才有：每台机器（本机和加进来的设备）上一个常驻的节点，每 10 秒报一次 CPU、内存、盘、GPU 和占用最多的进程，出事时发告警卡。结构、连接协议和记录见[架构 · 节点](architecture.md#节点默认关)。

- **监听**：`COVEY_NODE_LISTEN='[::]:$RESERVED_PORT'`（`[::]:端口`、`IPv4:端口` 或只写端口；`$名字`、`${名字}` 每次启动时从环境里取值，平台按机器分配端口时用单引号原样存进清单）。节点主动连这个端口（TLS，Hub 自签证书，节点按证书指纹认 Hub），设备上不开端口。设备连不到 Hub 推算的地址时用 `COVEY_NODE_ADDRESS=主机:端口` 指定。
- **本机**：开了就有一个本机节点（显示为“本机”），由 Bridge 每分钟确认在跑、没在跑就拉起；它独立于 Bridge 运行，样本先写本地盘（`~/.covey/node/data/`，最多 256 MiB、7 天）。
- **加设备**：设置卡的「设备」页给出一行命令（`curl … | python3 -`，口令 30 分钟有效、只能用一次），在设备上执行，节点就装好、写自启并连上来；Hub 能 ssh 进去的设备也可以在那里直接装。
- **告警**：内存工作集到上限的 90% 持续 1 分钟、发生 OOM、盘用到 90%、试写数据根失败、设备 10 分钟没消息。能对上任务的内存告警发到那个话题，其余发到私聊；恢复后原卡改成“已恢复”；每小时最多 6 张。开着时[内存看门狗](operations.md#内存看门狗)的“容器匿名内存”告警不再发（同一件事不收两张卡），它杀失控搜索进程的告警照发。
- **移除**：在设置卡「设备」页移除，节点下次连上来（或在线时立刻）删掉自启和 `~/.covey/node/` 后退出。

### 飞书 SDK 与直连

`./install` 新装的服务默认写下面两个开关（`core/switches.py` 的 `INSTALL`，它们是安装器唯一写进清单的开关，代码里的默认仍是 lark-cli，因为老服务的 Python 里可能没装 SDK）：服务的 Python 里没有 `lark-oapi` 时先 `pip install`（装进用户目录，或这个 Python 所在的虚拟环境），装不上就不写、照旧走 lark-cli，安装器最后几行说怎么补。装这个版本之前注册的服务不变，要的照下面装好依赖再用[改开关三步](#改开关三步)打开。

- `COVEY_CARD_TRANSPORT=sdk`：CardKit 卡片接口、消息的发送和回复、读消息详情都用常驻的 `lark-oapi` 客户端；上传文件和图片、转发话题等只有 lark-cli 做得了的仍走 lark-cli（见[投递、重投与 outbox](architecture.md#投递重投与-outbox)）。先在运行 Bridge 的那个 Python 里 `python3 -m pip install '.[feishu-sdk]'`。SDK 只支持显式命名的 profile，应用密钥只在内存里读取。请求发出前取不到凭据时退回 CLI（日志 `CardKit SDK unavailable locally; using CLI`）；请求已发出后不换传输重发。
- `COVEY_EVENT_TRANSPORT=sdk`：Bridge 不起 lark-cli 的事件消费者，用一个 `lark_oapi` WebSocket 长连接收四类事件（消息、卡片点击、机器人菜单、已读回执），卡片点击在应答里立刻回 toast“收到”。Bridge 重启时它在核对完身份后就连上，启动恢复期间的点击和消息先收下（点击回“收到，机器人刚重启，稍后处理”），恢复做完再处理。收下的消息和点击处理完之前一直记在状态目录的 `event-spool/`，停止、重启或崩溃时还没处理的，下次启动先补处理（消息 24 小时内、点击 10 分钟内、菜单 2 分钟内的），不会重复建任务。同一个应用只能有一个事件长连接，所以**打开后四类事件全走 SDK**，同时也不能在别处再跑这个应用的 `lark-cli event consume`。依赖同上（`.[feishu-sdk]`），要显式命名的 profile。切回：去掉这个变量（或设 `cli`）并重启 Bridge。细节见[事件长连接走 SDK](architecture.md#事件长连接走-sdk默认关)。
- `COVEY_FEISHU_DIRECT`：默认直连飞书开放平台，`0`（也认 `false`、`no`、`off`）时都走环境里的代理。直连时 Bridge 启动先试一次连 `open.feishu.cn:443`（lark 品牌是 `open.larksuite.com`），连得上就把它加进本进程的 `no_proxy`、`NO_PROXY`，之后的子进程都继承，日志 `Feishu direct: lark-cli reaches open.feishu.cn without the proxy`；连不上记 `Feishu direct unavailable (<异常类型>); lark-cli keeps the proxy`，环境不动。事件长连接的主机不在其中，仍走代理。

### 其他

- `COVEY_APP_CHECK=0`：不检查飞书应用、不发「飞书应用待补」卡。检查和补齐见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用)。
- `--health-timeout`：`launch` 的参数，默认 120 秒，0 关闭。Bridge 本地健康接口连续这么久没有响应就替换进程。bootstrap 不传它，所以经 bootstrap 注册的都是 120。
- `COVEY_PRIVACY_DENYLIST`（只给 `scripts/privacy_check.py` 读，Bridge 本身不读）：指向仓库外的文本文件，每行一个公司域名或内部名词，隐私检查按它查；不设就只查通用规则，扩展里放有一份，见[隐私检查](testing.md#隐私检查)。

## 环境变量与选项一览

**命名**：设置的名字是 `COVEY_<X>`，旧名 `LARK_BRIDGE_<X>` 照常生效，不用改任何配置（`covey/core/env.py` 的 `get` 先读新名；只设了旧名时 stderr 记一行弃用）。下表只写新名，每一行的旧名就是把 `COVEY_` 换成 `LARK_BRIDGE_`；管家改名时连名字一起改了的七个开关在行里注明旧名，读取顺序是 `COVEY_<新>`、`COVEY_MAIN_<旧>`、`LARK_BRIDGE_MAIN_<旧>`（`core/env.py` 的 `RENAMED`）。改名之后才有的开关（`core/env.py` 的 `BORN_NEW`）没有旧名。`LARK_<HARNESS>_BRIDGE_*` 这类 Harness 自己的前缀不变。服务清单为什么还存旧名、子进程拿到哪些写法，见[已下线的功能与旧配置 · 环境变量的旧名](compat.md#环境变量的旧名)。

代码在 `covey/` 和 `bin/` 里读的每个环境变量和命令行参数都列在这里，`tests/test_structure.py` 的 `InventoryTest` 核对：代码读了就要有一行，行里写出读它的文件；表里写了的代码也要读。不列 `HOME`、`PATH`、`PYTHONPATH`、`XDG_CONFIG_HOME`、`NO_PROXY`/`no_proxy` 这类系统变量。不再读取的环境变量不在表里，只有两个权限变量还为拦截而读（见[不再读取的变量](legacy.md#不再读取的变量)）。

| 环境变量 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `COVEY_DATA_HOME` | `core/paths.py`、`service/doctor.py`（体检里自托管网页的数据根）、`service/web_selfhost.py`（`wanted`：自托管网页的数据放它下面的 `web/`）、`core/devices.py`（找 `devices.json`）、`core/extensions.py`（找本部署启用、停用的扩展 `extensions/enabled`）、`service/manager.py`（`install_record`：换主目录时一起改的 `install.json` 在哪个数据根，读服务清单里的值） | 按 [数据目录](operations.md#数据目录) 推算 | 否 |
| `COVEY_SERVICE_ROOT` | `core/paths.py` | `<数据根>/bridge-services` | 否 |
| `COVEY_STATE_DIR`；`LARK_CLAUDE_BRIDGE_STATE_DIR`、`LARK_DSH_BRIDGE_STATE_DIR`、`COVEY_AGY_STATE_DIR`、`COVEY_ACP_STATE_DIR` | `app/harnesses.py`（只有默认 Harness 读，其余总用 Bridge 的 `--state-dir`） | `<数据根>/<Harness 的目录名>` | 否 |
| `COVEY_PROFILE` | `backends/codex/bridge.py`、`backends/dsh/bridge.py`、`backends/agy/bridge.py`、`backends/acp/bridge.py`（Bridge 的 `--profile`） | 空：lark-cli 的默认 profile | 否 |
| `COVEY_MESSAGE_FORMAT`、`LARK_CLAUDE_BRIDGE_MESSAGE_FORMAT`、`LARK_DSH_BRIDGE_MESSAGE_FORMAT`、`COVEY_AGY_MESSAGE_FORMAT`、`COVEY_ACP_MESSAGE_FORMAT` | `feishu/messenger.py`（各 Harness 发消息时读） | `markdown` | 否 |
| `COVEY_MESSAGE_CHUNK_LIMIT`、`LARK_CLAUDE_BRIDGE_MESSAGE_CHUNK_LIMIT`、`LARK_DSH_BRIDGE_MESSAGE_CHUNK_LIMIT`、`COVEY_AGY_MESSAGE_CHUNK_LIMIT`、`COVEY_ACP_MESSAGE_CHUNK_LIMIT` | `feishu/messenger.py` | 12000 | 否 |
| `COVEY_CARD_TRANSPORT` | `feishu/sdk.py`（`enabled()`） | 空：lark-cli；`sdk` 走 SDK（`./install` 新装写 `sdk`） | 否 |
| `COVEY_EVENT_TRANSPORT` | `feishu/ws_intake.py`（`enabled()`）、`service/doctor.py`（诊断「要你补的」：还是 lark-cli 消费进程时提示） | 空：lark-cli 的事件消费者；`sdk` 走 SDK 长连接（`./install` 新装写 `sdk`） | 否 |
| `COVEY_ARCHIVE_DAYS` | `core/job_archive.py`（`days`：每日维护的 `ArchiveJobs` 规则，`covey_maintenance.py --dry-run`） | 不设：不归档，和原来一样。设成天数（如 `30`）：每日维护把已结束超过这么多天的任务记录连同执行过程挪进 `jobs/archive/<年-月>/`、`traces/archive/<年-月>/`，每次最多 500 条；近 30 天有任务的话题最新 100 轮、还有问题在等的、结果还没投递完的、重试链没全满期的都不挪。按键、按编号读记录时找得到，写之前自动挪回。先在终端里 `COVEY_ARCHIVE_DAYS=30 python3 -B bin/covey_maintenance.py --state-dir … --dry-run` 看会挪多少；去掉这一项就不再挪新的，`--unarchive` 全部挪回，见[备份、归档与维护](operations.md#备份归档与维护) | 否 |
| `COVEY_AUTO_UPGRADE` | `app/panels/auto_upgrade.py`（`at()`）；诊断只读看它开没开、几点 `service/doctor_baseline.py`（`auto_at`） | 空：不自动升级；`HH:MM`：每天这个时间（Asia/Shanghai）照 `upgrade.json` 安全升级一次，见 [deploy.md 定时自动升级](deploy.md#定时自动升级) | 否 |
| `COVEY_LARK_CLI_UPDATE` | `service/lark_cli_upgrade.py`（`on()`：`scripts/upgrade.sh` 和扩展的安装器升级时从服务清单读） | 空：升级不动 `lark-cli`（网页发布要的新版本除外，那时网页那步自己更新）；`1`：部署前运行 `lark-cli update` 更新 npm 全局的那份，见 [deploy.md lark-cli 跟着升级](deploy.md#lark-cli-跟着升级) | 否 |
| `COVEY_FEISHU_DIRECT` | `feishu/sdk.py` | 开：直连飞书，`0` 走代理 | 否 |
| `LARKSUITE_CLI_DATA_DIR` | `feishu/sdk.py`（找 lark-cli 的凭据） | `~/.local/share` | 否 |
| `COVEY_OUTGOING_MEDIA_DIRS` | `feishu/outgoing_images.py` | 空 | 否 |
| `COVEY_ACCEPT_CHATS` | `feishu/web_service.py`（验收页面，`accept_chats`） | 空：验收页面不打开、不操作任何会话。做真机验收时写验收用的会话标题，逗号分隔，设在起验收服务的那个进程的环境里 | 否 |
| `COVEY_FEISHU_WEB_HOST` | `feishu/web_client.py` | 扩展的 `web_tenant_domain`，没有时 `open.feishu.cn` | 否 |
| `PLAYWRIGHT_BROWSERS_PATH` | `feishu/web_client.py`（验收页面的浏览器）、`feishu/app_console.py`（开发者后台的浏览器）、`feishu/install_browser.py`（`./install` 的浏览器会话）、`core/browser_env.py`（定位与 `launch.json`） | `<数据根>/browsers`（存在时），否则 `~/.cache/ms-playwright`（`./install` 设成 `<数据根>/browsers`） | 否 |
| `COVEY_BROWSER_EXECUTABLE` | `feishu/web_client.py`（`launch`）、`core/browser_env.py`、`service/browser_setup.py`、`core/figure.py`（`shoot`：图解出图用它） | 空：用 Playwright 下载的 Chromium；`./install` 发现机器上已有 Chrome/Chromium 时写进 `<数据根>/browsers/launch.json` | 否 |
| `LD_LIBRARY_PATH` | `core/browser_env.py`、`service/browser_setup.py`（无 root 缺 Chromium 系统库时，把 `<数据根>/browsers/syslibs/` 下解出的库目录加在前面，只给浏览器进程） | 不动 | 否 |
| `TMPDIR` | `service/browser_setup.py`（监视浏览器下载有没有进展的临时目录；`./install` 设成 `<数据根>/tmp`） | `<数据根>/tmp` | 否 |
| `ANTHROPIC_BASE_URL` | `backends/claude/upstream.py`（`--gateway-status` 和本机中继的上游地址）、`core/same_account.py`（Claude Code 自己的登录去哪：和某个模型网关是同一账号时菜单只列一次） | 空 | 否 |
| `ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY` | `core/same_account.py`（只取摘要比对 Claude Code 自己的登录和模型网关是不是同一把密钥，不存、不显示） | 空 | 否 |
| `COVEY_PINNED_OVERVIEW` | `app/panels/overview.py`（`app/panels/pins.py` 的 `laid` 也读：两个开关都开时看板记录的规则才算数；`app/prompts.py` 的 `area_rule` 也读：开着才在管家规则里说“进度用户看 Pin”） | 开；`0`、`off`、`false`、`no` 关 | 否 |
| `COVEY_DIGEST_TIMES` | `app/panels/digest.py`、`core/app_manifest.py`（菜单「看板」不看它，每个部署都要）、`app/project/tidy_run.py`（`scheduled`：整理专项的定时也按这些时间）、`core/quiet_hours.py`（`COVEY_QUIET_HOURS` 没设时，夜里是最后一个时间到第一个时间） | 空：`09:30,21:30`；写了时间就用写的；`off`（也认 `0`、`no`、`none`、`false`）：不发早晚汇总，整理专项也没有定时的一次 | 否 |
| `COVEY_REVISIT` | `core/revisits.py`（`enabled`：`app/panels/revisits.py` 的 `revisits` 后台线程、`app/turns/runs.py` 普通话题每轮的规则行、`app/panels/digest.py` 看板的“到点回来看”一组都看它；任务进程里 `app/turns/turn_delivery.py` 据此决定没有变化的那一轮不发） | 开；`0`、`off`、`false`、`no` 关：检查点里的 `revisit` 不读，不写 `revisits/`，和没有这个功能时一样。见[到点回来看](usage.md#到点回来看) | 否 |
| `COVEY_REVISIT_CHECKS` | `core/revisit_checks.py`（`enabled`：`core/revisits.py` 的 `wanted` 读不读检查点里的 `check`，`app/panels/revisits.py` 的 `checks_allowed`、`watch`、`revisit_rule`，`app/turns/runs.py` 的 `_revisit_note`；`core/schedules.py` 的 `rule_of` 认不认“条件满足时”，`app/panels/schedules.py` 的 `watch`、`view` 的 `limits.check`） | 空：关，检查点里的 `check` 不读，周期任务没有“条件满足时”，和没有这个功能时一样；`1`：开，用户私聊里本机话题的回看可以带一条检查命令，周期任务可以按条件触发。见[条件回看](usage.md#条件回看)、[周期任务](usage.md#周期任务) | 否 |
| `COVEY_REPO_CHECK` | `core/repo_check.py`（`enabled`：`app/turns/turn_delivery.py` 的 `repo_check` 一轮结束时查不查，`app/turns/answer_cards.py` 的 `notes` 答案卡带不带那一行，`app/turns/repos_turn.py` 的 `tail` 下一轮提示词带不带） | 空：关，和没有这个功能时一样；`1`：开，见[仓库出口检查](#仓库出口检查默认关) | 否 |
| `COVEY_REPO_GUARD` | `core/home.py`（`GIT_SHIM_TEXT`：`<数据根>/bin/git` 垫片据此决定 `git commit` 前查不查）、`core/git_guard.py`（`main`，`bin/covey_git_guard.py`） | 空：关，垫片直接转给真的 git；`1`：开，非 Covey 仓库里 `git commit` 前查一次，查到 Covey 的内部说法就不提交。见[仓库出口检查](#仓库出口检查默认关) | 否 |
| `COVEY_REPO_GUARD_SKIP` | `core/home.py`（`GIT_SHIM_TEXT`）、`core/git_guard.py`（`main`） | 空：照常查；设成 `1` 的那一条 `git commit` 不查（拦截开着时给误报用的出口，写在命令前面：`COVEY_REPO_GUARD_SKIP=1 git commit …`），不要设进服务清单 | 否 |
| `COVEY_SCHEDULES` | `core/schedules.py`（`enabled`：`app/panels/schedules.py` 的 `schedules` 后台线程、`core/butler_tool_specs.py` 的 `listed` 列不列两个工具（`core/butler.py` 的 `mcp_config` 转给工具服务）、`app/web/web_settings.py` 的 `page_ops` 和 `app/web/web_sync.py` 的 `push_schedules`、`app/web/web_ops.py` 的两个操作都看它） | 开；`0`、`off`、`false`、`no` 关：不起线程、不列工具、网页不画入口，`schedules/` 不读不写，和没有这个功能时一样。见[周期任务](usage.md#周期任务) | 否 |
| `COVEY_TOPIC_FIRST` | `core/topic_first.py`（`enabled`、`handed_value`；各处在自己的功能里读它，见[话题优先](projects.md#话题优先)）、`core/butler.py`（`mcp_config` 传给管家和负责人的 MCP 服务：`topic_start`、`topic_send` 的 `project` 说明、负责人的 `project_downgrade`，以及分流没设时的默认值） | 空或 `1`：开（默认：话题每轮的规则、专项的话题到点回来看、管家开专项的门槛、负责人的规则和派活、叫醒负责人、分流默认关）；`0`、`off`、`false`、`no`：关，回退旧路径 | 否 |
| `COVEY_COLLAB` | `core/turn_source.py`（`enabled`：`refusal` 据此决定协作轮跑不跑；问它的有 `app/turns/job_dispatch.py` 的 `refuse_source`，`app/turns/worker.py` 开跑前）、`app/collab/collab_flow.py`（线程、规则行、检查点的 `collab_ask`）、`app/collab/collab_checks.py`（预检）；负责人这一侧也问 `turn_source.enabled`：`app/project/project_lead.py`（协作职责规则、状态包的简报和目标检查表和缺口、记忆条目 id、收件箱分组）、`app/project/project_tools.py`（`project_checklist`、`project_goal` 的背景、`project_topic_start` 和 `project_topic_send` 的 `action`、`item`、`project_finish` 的 `checklist_gate`；`project_answer` 的依据不看它，总是核对）、`app/project/project_loop.py`（回执合批、收尾回执的检查表一句）；`core/butler.py`（`mcp_config` 只在负责人的任务里把它交给 MCP 服务）、`core/butler_tool_specs.py`（`lead_tools`：据此列 `project_checklist`、另几个工具多简报的可选参数；`project_answer` 总要 `evidence`） | 关：不派发协作轮、不起线程、不加规则行，负责人的规则、状态包、工具和收尾都和原来一样；`1`：Bridge、任务进程、后端三方都支持时派发（见[多参与者协作](architecture.md#多参与者协作开发中默认关)），负责人对照目标检查表跟进、写项目简报（见[负责人对照目标跟进](projects.md#负责人对照目标跟进)；替用户答题要写依据，开不开都一样） | 否 |
| `COVEY_COLLAB_QUEUE_SECONDS` | `core/collab_records.py`（`queue_seconds`：一次咨询等接收方空出来的时限） | 600 | 否 |
| `COVEY_COLLAB_WINDOW_SECONDS` | `core/collab_records.py`（`window_seconds`：一次协作的整个时限，到了没答复的咨询到期） | 1800 | 否 |
| `COVEY_PROJECT_BATCH_SECONDS` | `app/project/project_loop.py`（`batch_seconds`：`ProjectLoop.look` 的 `settling`） | 20：开了 `COVEY_COLLAB` 时，话题结束这类普通回执攒这么多秒再叫醒负责人（最新一条到了这么久没有新的才叫，最早一条最多等 4 倍），几个话题前后脚结束只叫醒一次；开工、用户在停住卡上的选择、扣住的问题、协作缺口马上叫醒。`0` 不攒；`COVEY_COLLAB` 关着时不读，和原来一样到下一次查看就叫醒 | 否 |
| `COVEY_KNOWLEDGE` | `core/knowledge.py`（`enabled`）、`core/butler.py`（不再传给管家的 MCP 服务） | 空：开；`0`、`off`、`false`、`no` 关：上面“知识条目与历史搜索”一节说的几处都不开，旧名 `knowledge_*` 工具回一句没开 | 否 |
| `COVEY_HISTORY_CMD` | `core/knowledge.py`（`history_cmd`）、`core/butler.py`（`mcp_config` 同上）、`core/butler_tool_specs.py`（`listed`：据此列 `history_search`）、`service/installer.py`（`history_command`：新服务没设时指向本机历史检索的包装脚本 `<状态目录>/history/covey-history`，[首次导入](install.md#首次导入)；`--no-import` 不设） | 空：没有历史搜索；要绝对路径 | 否 |
| `COVEY_EXTENSIONS` | `core/extensions.py` | 空：读仓库根和数据根的 `extensions/enabled`；设成空串表示一个都不要。逗号分隔的 Python 包名，见[扩展](architecture.md#扩展) | 否 |
| `COVEY_EXTENSION_PATH` | `core/extensions.py` | 空：仓库根的 `extensions/`。`os.pathsep` 分隔的目录，扩展包在这些目录里找 | 否 |
| `COVEY_DEVICES` | `core/devices.py`（`enabled`） | 空：关；`1` 才读 `devices.json`，见[多设备](#多设备开发中默认关) | 否 |
| `COVEY_DEVICES_FILE` | `core/devices.py`（`config_path`） | 空：`<数据根>/devices.json` | 否 |
| `COVEY_NODE_LISTEN` | `core/nodes.py`（`enabled`、`listen_spec`）、`app/nodes/node_gateway.py`、`app/nodes/nodes.py` | 空：关；设了就在这里等节点连上来（`[::]:端口`、`IPv4:端口` 或端口，`$变量` 取环境，`core/listen.py` 的 `parse_bind`），起 `nodes-gateway`、`nodes-alerts`、`nodes-local` 三个后台线程，见[节点与机器状况](#节点与机器状况默认关) | 否 |
| `COVEY_NODE_ADDRESS` | `app/nodes/node_gateway.py`（`hub_address`） | 空：本机默认路由的 IPv6 地址加监听端口（`core/listen.py` 的 `link_host`；没有 IPv6 时用能解析的完整主机名）；设备连不到这个地址时写成 `主机:端口` | 否 |
| `COVEY_NODE_AUTOSTART` | `core/node_agent.py`（`install_autostart`，设备上读） | 空：登录钩子、systemd 用户服务、launchd 有哪个装哪个；`hook`：只装登录钩子（测试用临时 HOME 时） | 否 |
| `XPC_SERVICE_NAME`、`INVOCATION_ID` | `core/node_agent.py`（`managed`，设备上读：launchd、systemd 拉起的 `run` 才设，这时遇到已经在跑的节点就等锁当后备，不退出） | 系统设的，不用配 | 否 |
| `SHELL` | `core/node_agent.py`（`install_autostart`，设备上读：用 zsh 的 Linux 也把登录钩子写进 `~/.zshrc`） | 系统设的，不用配 | 否 |
| `COVEY_BUTLER_RULES`（旧名 COVEY_MAIN_BUTLER、LARK_BRIDGE_MAIN_BUTLER） | `app/prompts.py`（`butler_on`）、`core/butler.py`（`mcp_config` 交给管家的 MCP 服务）、`core/butler_tool_specs.py`（`listed`：MCP 服务据此换 `topic_start` 的工具说明） | 空：开，管家规则的前两条是管家规则（只快答和分派），`topic_start` 的工具说明同步；`0`、`off`、`false`、`no` 关：回到只读的自己做完、超过一两分钟交给话题的老说法 | 否 |
| `COVEY_DISPATCH_CARD`（旧名 COVEY_MAIN_DISPATCH_CARD、LARK_BRIDGE_MAIN_DISPATCH_CARD） | `app/project/dispatch_cards.py`（`enabled`；`app/butler/butler_topics.py` 的 `dispatch_card` 和 `app/butler/relay_send.py` 的 `dispatch_note` 据此调用，`threads()` 据此起 `dispatch_cards` 后台线程） | 空：开，管家转给已有话题后在提问的串里发一张活卡片，刷新到结论回带后缩成一行（开新话题不发）；`0`、`off`、`false`、`no` 关 | 否 |
| `COVEY_STEER_URGENT_SECONDS` | `app/steer/steer_interrupt.py`（`urgent_seconds`，任务进程和 Bridge 都读） | `20`：急的补充（带“马上”“立刻”“停”“过期”这类词）送达这么多秒还没被读到，就停掉模型正在等的那条命令（推送、部署这类不停）；模型在等的只是测试、合入队列或 sleep 时，任何补充都这样停，见[架构 · 补充投递](architecture.md#补充投递)；`0` 关自动打断，回执卡上的“马上读”照常 | 否 |
| `COVEY_LEDGER_RECONCILE` | `app/panels/owner_ledger.py`（`every`：`threads()` 据此起 `owner-ledger` 后台线程，两次对账之间的秒数） | 300：每 5 分钟对一次账，把没到聊天里的问题卡补发（最多 3 次，见[架构 · 等用户的账](architecture.md#等用户的账)）；`0` 关：不起线程、不写 `owner-ledger.json`，各处计数和原来一样 | 否 |
| `COVEY_SOURCE_WATCH` | `app/steer/source_watch.py`（`enabled`：`note` 据此登记用户的消息，`threads()` 据此起 `source-watch` 后台线程） | 开：用户撤回或编辑了变成任务或补充的消息，任务随之停下或收到改后的内容（见[架构 · 撤回与编辑](architecture.md#撤回与编辑)）；`0` 关：不读回消息，和原来一样按收到时的原文做 | 否 |
| `COVEY_QUIET_HOURS` | `core/quiet_hours.py`（`window`、`quiet`：`app/nodes/node_alerts.py` 的 `deliver_all` 夜里不发不严重的告警，`app/panels/quota_notice.py`、`app/panels/quota_return.py` 夜里不发额度的提醒，`app/panels/auto_upgrade.py` 的 `tell` 夜里不说升级结果，`app/project/tidy_proposals.py` 的 `release` 早上补发旧版本夜里扣下的提议卡；新的提议卡不看它） | 空：按 `COVEY_DIGEST_TIMES` 从最后一个时间到第一个时间（默认的 `09:30,21:30` 是 21:30 到 09:30；只有一个时间或汇总关了时没有夜里）；`HH:MM-HH:MM` 设定时段（Asia/Shanghai，含开始、不含结束）；`off` 或 `0`（或写错）：没有，每张卡马上发（以前的做法） | 否 |
| `COVEY_RELAY_MERGE_SECONDS` | `app/butler/relay_send.py`（`merge_seconds`、`send_merged`；`app/butler/butler_relay.py` 的 `relay` 只对“完成”的回带用它） | 20：“完成”的回带发出时聊天里还有别的话题的任务在跑、在排队，或已有回带在等，就等这么多秒，期间等着的合成一条「N 个话题做完了」；没有别的在做时照旧马上发。`0`：关，每条马上发（以前的做法）；0 到 45 以外和非整数按 20 | 否 |
| `COVEY_QUICK_ASK` | `app/steer/quick_ask.py`（`enabled`：`QuickAsk.take`，`app/app.py` 的 `handle_event` 在写话题记录、排队之前调；要 `COVEY_COLLAB=1`） | 开（不设）：话题在跑一轮（已跑满 60 秒）时，用户在它的话题串里发的一句只问进度、现状、结论的话（`core/quick_ask.py` 的 `status_query`：40 字以内、只有一个分句、带“进度”“还要多久”“结论是什么”这类词、不带改、加、删、停、继续、部署这类要它改做什么的词，拿不准一律不算），由一次只读咨询先答在话题串里（“只读快查”卡），不打断在跑的任务、也不把这句话交给它；卡上「交给它补充」再照原样交给它；没答上或卡没发出去时自动照原样交给它。`0`、`off`、`false`、`no`，或协作没开：和原来一样作为补充交给在跑的任务。见[架构 · 忙时快问](architecture.md#忙时快问) | 否 |
| `COVEY_AGENT_COMMAND` | `core/agent_command.py`（`enabled`：`app/clicks/agent_command.py` 的 `AgentCommand.take` 只在开着时把顶层的 `/agent …` 开成直答话题） | 关：`/agent …` 和别的消息一样交给管家或开普通话题；`1`（`0`、`off`、`false`、`no` 以外的值）开：机器人所在会话里的 `/agent 要做的事` 开一个直答话题（[使用指南 · 直答话题](usage.md#直答话题)）。关掉前开的直答话题照旧安静（它的 `topic.json` 记着），话题串里的 `/stop` 照常 | 否 |
| `COVEY_QUICK_ANSWER_SECONDS` | `app/submission.py`（`quick_seconds`、`quick_hold`：话题里的追问先不发任务卡，存进任务的 `card_after`；`app/clicks/cards.py` 的 `Cards.reveal` 到点或第一步时发卡，`app/turns/worker.py` 答完时只发答案卡） | 10：话题里的追问（飞书话题串里或网页上说的）最多这么多秒不发任务卡，期间有了第一步（工具调用、进展说明、子任务）或问问题就发；这几秒内只答了话的只发答案卡，见[卡片 · 追问只发答案卡](cards.md#追问只发答案卡)。`0`：关，每轮先出任务卡（以前的做法）；0 到 120 以外和非整数按 10 | 否 |
| `COVEY_TOPIC_STEER` | `core/deliveries.py`（`topic_steer`：`app/submission.py` 的 `steers_on_arrival` 据此决定话题里的消息进不进在跑的任务，`app/turns/detached.py` 据此在任务进程结束后、Bridge 启动时把没读到的补成新一轮） | 开：话题里任务在跑时发来的消息自动补充给那个任务（和点排队卡上的「现在补给 #N」一样，只送一次），没发出就照旧排成下一轮，确定模型没读到的自动排成新一轮，见[架构 · 补充投递](architecture.md#补充投递)；`0` 关：和原来一样排成下一轮，要补充时点排队卡上的按钮 | 否 |
| `COVEY_BUTLER_TRACKS`（旧名 COVEY_MAIN_TRACKS、LARK_BRIDGE_MAIN_TRACKS） | `core/butler_tracks.py`（`enabled`；`core/butler.py` 的 `is_butler_topic` 据此把槽 1 到 4 的话题也算管家；`app/butler/butler_tracks.py` 的 `Tracks.enabled` 再加上管家允许、模式是管家 才分流） | 空：开[同时做几件事](butler.md#同时做几件事)：家族里有任务在做时，用户的下一句先按规则（`core/track_route.py`）和小模型分流，并进某件在做的事、停止或新开一件（槽 1 到 4）；`0`、`off`、`false`、`no` 关：消息的走法和没有这个功能时一样 | 否 |
| `COVEY_PROJECTS` | `core/projects.py`、`core/butler.py`、`core/placement.py`、`core/board_read.py`、`core/butler_tool_specs.py` | 空：开专项和负责人的运行（入口是管家直接开，和 `COVEY_PROJECT_UPGRADE` 的转成专项）；`0`、`off`、`false`、`no` 关：谓词全为假，放置表和看板和没有专项时一样，不建记录。见[架构 · 专项](architecture.md#专项) | 否 |
| `COVEY_BUTLER_HUNG_MINUTES` | `app/butler/unstick.py`（`hung_seconds`，任务进程和 Bridge 都读） | `10`：管家或负责人的一轮这么多分钟没有任何动静（不在等命令、等回答、请求重试或排队等空位），而用户后来的话还在等它（没读到的补充、同一路排着的消息）时，停下这一轮（记失败、可检查并继续），后来的话接着跑；没动静满 3 分钟时先在每条等着的消息下说一句它在等哪一轮。`0` 关掉停下，只说那一句。0 到 1440 | 否 |
| `COVEY_BUTLER_TOOL_BUDGET` | `app/prompts.py`（`tool_budget`；`app/butler/butler.py` 的 `butler_turn` 放进这一轮的 `tool_budget`，`backends/claude/hooks.py` 的 PreToolUse、`backends/agy/budget_hook.py` 的 hooks.json 命令照它拦） | 空：不拦，管家自己调满 6 次工具时提醒一次，和以前一样；正整数 N：[管家工具预算](#管家工具预算)，管家自己的一轮最多调 N 次干活的工具，第 N+1 次起被拦下、要它交给话题（Claude Code、Antigravity）；拦不住的 Harness（Codex）改在第 N 次提醒；用户说“你直接做”的那一轮不限 | 否 |
| `COVEY_BUTLER_TRACKS_MAX`（旧名 COVEY_MAIN_TRACKS_MAX、LARK_BRIDGE_MAIN_TRACKS_MAX） | `core/butler_tracks.py`（`limit`） | 3：同时在跑的件数上限，取值限制在 2 到 4，读不出来按 3 | 否 |
| `COVEY_BUTLER`（旧名 COVEY_MAIN_THREAD、LARK_BRIDGE_MAIN_THREAD） | `core/butler.py` | 有管家；`0` 没有 | 否 |
| `COVEY_TRACK_JUDGE` | `app/butler/track_judge.py`（同时做几件事里，规则没能定的新消息交给小模型判断是并进哪件在做的事还是新开一件；`app/butler/butler_tracks.py` 的 `Tracks.decide` 调用，`COVEY_BUTLER_TRACKS` 开着才会问） | `claude`（默认，名字沿用旧的）：问[辅助模型](#辅助模型)选的那个；`off` 不问，直接新开；`cmd:/absolute/path` 用自己的命令（标准输入一段 JSON，标准输出一行 JSON）。超时、出错、拿不准都按新开一件 | 否 |
| `COVEY_TRACK_JUDGE_MS` | `app/butler/track_judge.py`（`limit_ms`） | 12000：小模型硬上限（毫秒，200 到 60000），超过按新开一件（Claude Code 冷启动一问约 3.4 秒）；问的是 Codex 或 Antigravity 自己的命令行时不设默认 40000（它们一次要 6 到 17 秒，偶尔超过 20 秒），设了就按设的 | 否 |
| `COVEY_JUDGE_CODEX_MODEL` | `backends/codex/judge.py`（`choose`：辅助模型是 Codex 时用的模型） | 空：辅助模型的设置里没有模型时用 Codex 自己的默认模型和预算。写一个账号目录里有的模型 id：设置里没有模型时用它（目录里没有的不用），不带预算 | 否 |
| `COVEY_JUDGE_AGY_MODEL` | `backends/agy/judge.py`（`choose`：辅助模型是 Antigravity 时用的模型） | 空：辅助模型的设置里没有模型时用 agy 自己的默认模型和预算。写一个 `agy models` 列出的 id（带档位，如 `gemini-3.8-flash-low`）：设置里没有模型时用它 | 否 |
| `COVEY_AGY_EAGER_BYTES` | `backends/agy/home.py`（`eager_room`：管家和专项负责人跑在 Antigravity 上时，Bridge 的工具里预先加载的最多占多少字节，按描述加参数 schema 算；其余只在 agy 的提示里列名字，用到时模型先读说明再调）；一轮结束后 `Homes.check` 的日志（`backends/agy/trajectory.py` 的 `left_out` 查出来的）提到它 | 15000：交给话题的工具和其余常用的都预先加载，原则、知识条目、历史搜索这些排最后；`0`：全部只列名字。agy 的日志警告说丢了 Bridge 工具时调小 | 否 |
| `COVEY_AGY_ACCOUNTS` | `backends/agy/accounts.py`（`config_path`：每轮 agy、诊断 `service/doctor.py` 的 `agy_row`、升级检查 `service/plugins.py` 的 `agy_switching` 读多账号配置在哪） | 数据根的 `agy-accounts.json`；写了两个及以上的号才开 Antigravity 多账号，见 [quota.md Antigravity 多账号](quota.md#antigravity-多账号) | 否 |
| `COVEY_AGY_STALL_MINUTES` | `backends/agy/control.py`（`stall_seconds`，任务进程读；`StallWatch`） | `10`：Antigravity 的一轮这么多分钟一行都没输出、又没有工具或子 Agent 步骤在跑（后台命令在跑时它那一步一直算在跑）、也不在等定时器时，算模型请求卡住了：停下这次请求，在同一个会话里接着做，让模型把上一条回复完整地再写一遍；一轮最多接着做 2 次，第 3 次卡住按 `server_fault` 结束这一轮（会自动重试）。agy 思考时不输出、自己也不给请求设空闲超时，模型服务把流开着不回时会一直等。`0` 关掉。0 到 1440；设备上的轮次不看 | 否 |
| `AGY_ACCOUNTS_DIR` | `backends/agy/account_homes.py`（`accounts_dir`：终端命令 `agy-as` 把账号目录建在哪） | `~/.agy-accounts` | 否 |
| `AGY_CMD` | `backends/agy/account_homes.py`（`main`：`agy-as` 运行哪个 agy） | `agy`（PATH 上的） | 否 |
| `COVEY_TRACK_JUDGE_SLIM` | `app/butler/track_judge.py`（`slim_enabled`，给小模型的 Claude Code 命令行多两个选项） | 空：开，小模型的 Claude Code 带 `--setting-sources user --disable-slash-commands`，不读项目设置和技能清单；`0`、`off`、`false`、`no` 关 | 否 |
| `COVEY_BUTLER_STATE`（旧名 COVEY_MAIN_STATE、LARK_BRIDGE_MAIN_STATE） | `core/butler_mcp.py`、（管家任务的 MCP 配置写进去，告诉工具服务 Bridge 的状态目录） | 无；缺了每次调用都回错误 | 否 |
| `COVEY_BUTLER_JOB`（旧名 COVEY_MAIN_JOB、LARK_BRIDGE_MAIN_JOB） | `core/butler_mcp.py`（管家任务的任务键，Bridge 据此核对调用） | 无；缺了每次调用都回错误 | 否 |
| `COVEY_PROJECT_LEAD` | `core/butler.py`（`mcp_config`：只在专项负责人的任务里把专项 id 写进 MCP 配置，要专项开着）、`core/butler_tool_specs.py`（`listed`：MCP 服务据此只列负责人的工具） | 无；设了就列 `topic_read`、`topics_search`、`repos_list` 加 `project_*`，其余管家工具都不列 | 否 |
| `COVEY_PROJECT_AUTOWAKE` | `core/projects.py`（`autowake_enabled`，要专项开着）、`app/project/project_loop.py`（`ProjectLoop` 据此决定哪些回执唤醒负责人、要不要查停滞，关着时不叫醒谁的专项照常空闲收起）、`core/butler.py`（`mcp_config` 把它交给负责人的 MCP 服务）、`core/butler_tool_specs.py`（`lead_tools`：没开时 `project_topic_start` 的说明写话题结束不会叫醒负责人） | 空：开，话题一轮结束、用户在专项的话题里说话、停滞提醒也唤醒负责人，并开停滞检查；`0`、`off`、`false`、`no` 关：只有开工（`start`）、用户在停住卡上的选择和扣住的问题这几种回执唤醒负责人（`project_loop.ALWAYS_WAKE`）。见[架构 · 专项](architecture.md#专项) | 否 |
| `COVEY_PROJECT_MEMORY` | `core/projects.py`（`memory_enabled`，要专项开着）、`app/project/project_context.py`（专项的话题开工带上记忆和资料库索引、用户答专项的问题卡记一条决定、用户发给负责人的文件和各话题的产物、交付进资料库）、`app/project/project_lead.py`（`library_index`：状态包的资料库）、`app/turns/runs.py`（`bridge_rules`、`_with_rules` 取专项块） | 空：开，专项的话题开工带上专项记忆和资料库索引，用户的回答记成决定，用户发的文件和话题的产物进资料库；`0`、`off`、`false`、`no` 关：专项的话题开工不多带东西、不自动记、不收资料库。见[专项记忆与资料库](projects.md#专项记忆与资料库) | 否 |
| `COVEY_MEMORY` | `core/memory.py`（`enabled`）；用它的：`app/memory/memory_turn.py`（每轮那一块“记忆”）、`app/memory/memory_collect.py`（话题一轮结束后核对 `memory`、`memory_void`）、`app/turns/runs.py`、`app/memory/knowledge_turn.py`、`app/project/project_context.py`、`app/memory/memory_tidy.py` 和 `app/panels/digest.py`（整理记忆，每天一次） | 空：开，全局、专项、话题的规矩、资料和决定拼成一块“记忆”，用户说的长期要求一轮结束后记下，每天按规则整理一次资料和决定；`0`、`off`、`false`、`no` 关：规则、续接提醒和答案卡与没有这个功能时逐字相同。见[记忆](#记忆) | 否 |
| `COVEY_MEMORY_LEARN` | `core/memory.py`（`learning`，要 `COVEY_MEMORY` 开着）；用它的：`app/memory/memory_turn.py`（带上候选、查记忆的命令；辅助模型不是“不用模型”时不带“以后/别再”那句）、`app/memory/memory_learn.py`（每轮之后读用户的话、记用到的编号）、`app/memory/memory_panel.py` | 不设（或空、`1`）：开，记忆自己长，见[记忆](#记忆)；`0`、`off`、`false`、`no`：关，记忆和没有它时一样 | 否 |
| `COVEY_WORKSPACE_GISTS` | `app/launch/workspace_gists.py`（`count`；`app/turns/runs.py` 的 `Runs.bridge_rules` 只在新会话的规则里放这一块）、`app/panels/about_panel.py`（设置卡「诊断」页下半“能做什么”的那一行） | 空：3；`1` 到 `10`：同一聊天、同一工作区新开的话题，第一轮的规则带上这个工作区最近这么多个别的话题的[话题要点](projects.md#整理专项)（要点要整理专项开着才会写）；只在用户自己的一轮、普通话题里带；`0` 或别的值：关，规则和没有这个功能时逐字相同。见[新话题带上最近话题的要点](#新话题带上最近话题的要点) | 否 |
| `COVEY_PROJECT_TRIAGE` | `core/triage.py`（`enabled`，要专项开着）、`core/butler.py`（`mcp_config` 把它交给负责人的 MCP 服务，没设而 `COVEY_TOPIC_FIRST` 开着时交 `0`：`triage.handed_value`）、`core/butler_tool_specs.py`（`lead_tools`）、`app/project/triage.py`、`app/project/project_loop.py`（`ProjectLoop.tick` 扫扣住的问题） | 空：`COVEY_TOPIC_FIRST` 开着时默认关（直接发给用户）；`COVEY_TOPIC_FIRST=0` 时开；`1` 显式开：选择题先交给负责人，1 分钟内它能替用户答的就答（高风险、授权/登录、卡住阻塞问题始终立即直达用户，扣留期间管家也可查可代答），其余才发问题卡；`0`、`off`、`false`、`no` 关。见[专项的问题分流](projects.md#专项的问题分流) | 否 |
| `COVEY_PROJECT_BUDGET` | `core/projects.py`（`token_limit`）、`app/project/project_loop.py`（`hold`） | 空：没有上限，专项不会因为 token 停住；正整数：一个专项的 token 合计（负责人和各话题，缓存算在输入里）到了就停住（`state_reason` 是 `tokens`） | 否 |
| `COVEY_PROJECT_TOKENS` | `core/projects.py`（`token_limit`） | `COVEY_PROJECT_BUDGET` 的旧名，它没设时才读。名字里有 TOKEN，服务清单把它当成密钥不保存，重新 `launch` 带不进去：要设上限用 `COVEY_PROJECT_BUDGET` | 否 |
| `COVEY_PROJECT_ASK` | `core/projects.py`（`ask_enabled`，要专项开着）、`app/project/project_loop.py`（`ProjectLoop.pause`）、`app/project/project_cards.py`（`ProjectCards.ask`、`ask_choice`） | 空：开，护栏停住的专项再发一张卡问 继续 / 收尾 / 停；`0`、`off`、`false`、`no` 关：只在专项卡上写“停住 · 原因” | 否 |
| `COVEY_LEAD_THREAD` | `core/projects.py`（`thread_enabled`，要专项开着）、`app/project/lead_thread.py`（`handed`：`app/project/project_tools.py` 的 `project_topic_start`、`project_topic_send`、`project_topic_stop` 成功后调）、`core/placement.py`（`thread_card`：`app/clicks/cards.py` 的 `Cards.reveal`） | 不设：关，负责人不在专项卡的话题串里说话、哪一轮都没有任务卡，和原来一样；`1`：负责人每次开话题、给话题加话、停话题，在专项卡的话题串里记一条（任务说明原文，超过 1500 字的截断并注明全文在哪个话题），用户在场的轮跑过 90 秒后任务卡也发在这个串里，叫醒轮不发，见[专项 · 负责人话题串](projects.md#负责人话题串) | 否 |
| `COVEY_PROJECT_STALL_SECONDS` | `core/projects.py`（`stall_seconds`）、`app/project/project_loop.py`（`ProjectLoop.stall`） | 1800：专项有负责人能推动的事却这么多秒没进展，提醒负责人一次，再过同样久就停住 | 否 |
| `COVEY_PROJECT_IDLE_DAYS` | `core/projects.py`（`idle_days`）、`app/project/project_loop.py`（`ProjectLoop.rest`）、`app/project/project_cards.py`（`ProjectCards.fold`） | 7：专项没有要做的事、用户也这么多天没提它，就收起（专项卡缩成一行）；用户对它说话或管家交给它新的事时自动展开。可以写小数 | 否 |
| `COVEY_PROJECT_SLASH_TOP` | `core/project_slash.py`（`top_limit`）、`app/project/project_slash.py`（`ProjectSlash.threads`、`sync_dynamic`） | 10：后台按最近有活动时间（含负责人与成员话题最新作业时间）增量同步到飞书官方 `/` 面板的非取消专项条数（0 到 10，含在做、停住、收起和近 14 天刚收尾的专项，非在做项在描述里标清状态；设 `0`/`off`/`false`/`no` 仅关闭动态同步，保留固定 `/p` 命令）；`COVEY_PROJECTS` 关闭时始终为 0 | 否 |
| `COVEY_PROGRESS_STUCK_MINUTES` | `core/progress.py`（`stuck_seconds`）、`core/longtask.py`（`TaskMonitor`） | 30：在跑的一轮这么多分钟没有任何动静就算“可能卡住了”：任务卡状态行、看板、汇总里这么写，状态行下出「看看」按钮。1 到 1440 | 否 |
| `COVEY_WEB` | `core/web_sync.py`（`enabled`）、`core/web_backup.py`（`snapshot`）、`app/web/web_sync.py`（`WebSync.threads`）、`app/launch/home_switch.py`（`HomeSwitch.threads`：开着才有换主目录的线程，记录在时也有） | 空：关。`1`：开网页工作台同步，`web-push`、`web-pass`、`web-inbox`、`web-touch`、`web-reread` 五条线程（网页操作另在各自车道的短线程里做）；要同时设 `COVEY_WEB_CONFIG` | 否 |
| `COVEY_WEB_CONFIG` | `core/web_sync.py`（`load_config`）、`core/web_backup.py`（`snapshot`）、`app/web/web_push_client.py`（`config_stamp`：文件变了才重读） | 空。指向一个 JSON：`base_url`（`https://`，或本机回环的 `http://127.0.0.1:端口`、`http://localhost`、`http://[::1]` 供自托管用，其他 `http://` 拒绝）、`key_file`（只从这个文件读密钥）、`push_seconds`（默认 1）、`poll_seconds`（默认 0.5）、`direct`（可选，`true` 时连网页不走环境变量里的 https 代理）；文件缺了或写错只记一行失败、退避重试 | 否 |
| `COVEY_WEB_SELFHOST` | `service/web_selfhost.py`（`enabled`、`spec`、`wanted`）、`service/doctor.py`（体检）、`core/web_backup.py`（`snapshot`）、`service/manager.py`（`Manager.ensure_selfhost`） | 空：关，Manager 不起线程、不起进程。`1`：Manager 拉起自托管网页进程 `node <COVEY_WEB_SELFHOST_DIR>/server/selfhost/main.js`（`node` 按服务清单的 `PATH` 找），只监听 `127.0.0.1`，挂了按服务的退避重启，Manager 退出时整组回收（Manager 被强杀时网页进程发现父进程不在了自己退出）；要同时设 `COVEY_WEB_SELFHOST_DIR`，Bridge 一侧另要 `COVEY_WEB=1` 和 `COVEY_WEB_CONFIG`（`python3 -B -m covey.service.web_selfhost` 一次备好） | 否 |
| `COVEY_WEB_SELFHOST_DIR` | `service/web_selfhost.py`（`spec`） | 空。自托管网页的构建产物目录（`web/deploy/selfhost/build.sh` 打印的 `dist-selfhost`，`node_modules` 在它旁边），绝对路径，里面要有 `server/selfhost/main.js`；没设或不是绝对路径，开关开着也不起进程 | 否 |
| `COVEY_WEB_SELFHOST_PORT` | `service/web_selfhost.py`（`port_of`） | 18650：自托管网页进程监听的本机端口（1 到 65535，其他值按默认）；`web.json` 的 `base_url` 要和它一致 | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC` | `service/web_selfhost.py`（`public_problem`、`public_names`、`spec`、`check`） | 空：不开公网。一个或几个地址（IPv4、IPv6 不带方括号、域名，逗号分隔；第一个写进 `page_url`）：网页进程在回环 HTTP 之外另开 HTTPS 监听（`COVEY_WEB_SELFHOST_PUBLIC_PORT`、`COVEY_WEB_SELFHOST_BIND`），证书是自签的或自己给的（`COVEY_WEB_SELFHOST_TLS_CERT`、`COVEY_WEB_SELFHOST_TLS_KEY`）；公网监听上 `/openapi` 一律拒绝，会话只在这个监听上带 `Secure`。有一个地址不合法就整项当没开，体检说原因（见[网页工作台 · 公网直连](web.md#公网直连自带-https)） | 否 |
| `COVEY_WEB_SELFHOST_PUBLIC_PORT` | `service/web_selfhost.py`（`public_port_of`） | 18443：公网 HTTPS 端口（1 到 65535，其他值按默认），要在防火墙和安全组放行 | 否 |
| `COVEY_WEB_SELFHOST_BIND` | `service/web_selfhost.py`（`bind_of`） | `0.0.0.0`：公网 HTTPS 监听的地址（IP；只在 IPv6 上听写 `::`；写不成 IP 按默认） | 否 |
| `COVEY_WEB_SELFHOST_TLS_CERT`、`COVEY_WEB_SELFHOST_TLS_KEY` | `service/web_selfhost.py`（`own_tls`、`spec`） | 空：用网页进程生成的自签证书（`<数据根>/web/tls/`）。两个都写绝对路径（PEM 证书链和私钥）才用自己的证书，只给一个按没给；私钥权限要 600，体检只看权限、不读内容 | 否 |
| `COVEY_PROJECT_NUDGE` | `app/project/topic_promote.py`（`enabled`：`TopicPromote.after_turn`，`app/turns/detached.py` 的 `after_job` 在一轮结束后调；要 `COVEY_PROJECTS` 开着） | 开（不设）：普通话题一轮用户在场的轮（不是叫醒轮、周期任务、协作，检查点没写已部署）结束后满足任一条（话题做了至少 2 轮且这一轮上下文到 55 万 token；最近 2 轮每轮超过 30 分钟；话题起点是调研、写文档而不是修问题，用户自己有 2 轮在串里要改代码、建 MR 或跑实验）且没提醒过，在话题串里发一张“转成专项？”卡（一个话题只提醒一次，点不点都不再提）；点「转成专项」把话题收进新专项（同整理专项的建专项），点「不管了」只收卡。`0`、`off`、`false`、`no`：不检查、不发卡。见[专项 · 转成专项提醒](projects.md#转成专项提醒) | 否 |
| `COVEY_PROJECT_TIDY` | `core/project_proposals.py`、`app/project/project_tidy.py`、`app/turns/runs.py`、`core/butler.py`、`core/butler_tool_specs.py`、`app/web/web_sync.py`、`app/butler/butler_panel.py` | 空或 `suggest`：只提议（能归进已有专项的直接归，新建要用户点）；`auto`：新建也直接做；`off`、`0` 或别的值，以及专项关着：关。见[整理专项](#整理专项) | 否 |
| `COVEY_PROJECT_TIDY_MODEL` | `core/project_proposals.py`（`model`）、`app/project/project_sorter.py`（`ask`） | 空：辅助模型是 Claude Code、设置里又没有模型时，后台活（分流、整理专项、补话题要点、记忆自己长）用 Claude Code 自己的默认模型；写了就用这个模型别名或 id（不带预算）；写错按空 | 否 |
| `COVEY_PROJECT_TIDY_DAYS` | `core/project_proposals.py`（`number`） | 7：整理看最近几天有过一轮的话题（专项里的话题不论多久都看） | 否 |
| `COVEY_PROJECT_TIDY_MIN_TOPICS` | `core/project_proposals.py`（`number`）、`app/project/tidy_run.py`（`start`） | 5：聊天里的话题少于这个数时不整理（定时、手动都不） | 否 |
| `COVEY_PROJECT_TIDY_JUDGE_SECONDS` | `core/project_proposals.py`（`number`）、`app/project/project_sorter.py`（`judge`） | 1200：一次判断调用的硬上限，秒；超了这次判断作废，什么都不改 | 否 |
| `COVEY_PROJECT_TIDY_READ_SECONDS` | `core/project_proposals.py`（`number`）、`app/project/project_sorter.py`（`backfill`） | 300：补一个老话题的要点那次调用的上限，秒；超了只跳过这个话题 | 否 |
| `COVEY_PROJECT_UPGRADE` | `app/project/projects.py`（`mode`：升级、`Projects.consider`；要 `COVEY_PROJECTS=1` 和 `COVEY_DISPATCH_CARD=1`） | 空或 `butler`：管家转话时带了 `project`，派发卡就静默转成专项（`word` 是旧值，同 `butler`）；`auto`：再加该话题来回到第 3 轮（管家开这个话题算第 1 轮；只在管家 `topic_send` 发出派发卡时数，`butler_topics.dispatch_card` 调 `Projects.consider`，用户在话题串里直接来回不触发）；`off` 或别的值：不转成专项。同时最多 50 个活专项，满了先收起最久没动静的一个（[专项可长可短](projects.md#专项可长可短)） | 否 |
| `COVEY_PINNED_TOPICS` | `core/topic_seen.py`（看板 `app/panels/pins.py` 和已读消费者 `app/panels/topic_seen.py` 都经它） | 开；`0`、`off`、`false`、`no` 关（还要 `COVEY_PINNED_OVERVIEW` 开着） | 否 |
| `COVEY_PROXY_PROFILE` | `app/proxy/proxy.py` | 空：代答不可用 | 否 |
| `COVEY_PROXY_GROUP_NAME` | `app/proxy/proxy.py` | `代答`：第一次开启代答时新建的群叫这个名字；已建的群按群 ID 找，名字照旧 | 否 |
| `COVEY_PROXY_REPLY_CHECK` | `core/proxy.py`（`reply_check_mode`；`app/proxy/proxy.py` 的 `check_reply` 经它） | `count`：代答回复的发前检查只记命中、照常发；`hold`：命中的不发，留给你看；`off` 或 `0`：不查 | 否 |
| `COVEY_OWNER_SEND` | `app/proxy/owner_send.py`（`enabled`） | 开（有代答发送器时）：话题以用户身份发消息走代发草稿卡；`0` 关，见[代发](proxy.md#代发) | 否 |
| `COVEY_APP_CHECK` | `app/panels/app_setup.py` | 开：检查飞书应用、缺了发卡；`0` 关 | 否 |
| `COVEY_MENU_SLASH_COMMANDS` | `core/app_manifest.py`（`menu_slash_enabled`、`slash_commands`、`retired_slash_commands`）、`feishu/slash_commands.py`（`sync`）、`app/panels/bot_menu.py`（`handle_slash`） | 开：保留并同步 4 个旧菜单斜杠命令（`/usage`、`/board`、`/proxy`、`/settings`）；`0`、`off`、`false`、`no` 关：停用并在同步时清理线上这 4 个旧命令，同时保留 `/p` 与活跃专项动态斜杠命令 | 否 |
| `COVEY_AVATARS` | `feishu/avatars.py`（`image_key`） | 开：私聊卡片的头像行放管家和负责人的头像（第一次用时上传到飞书，`image_key` 记在状态目录的 `avatars.json`）；`0` 关：不上传、卡上只有名字（测试套件默认关）。话题的头像是它的 T 号（卡片里画的，不是图片），不受这个开关影响 | 否 |
| `COVEY_WELCOME` | `app/panels/welcome.py`（`enabled`：`settle` 据此写 `welcome.json`，`threads()` 据此起 `welcome` 后台线程） | 开：新部署第一次启动后在用户私聊发一张欢迎卡，每个部署只发一次（之前已有任务、话题或私聊记录的部署不发）；`0` 关：不写记录、不起线程、不发，和原来一样 | 否 |
| `COVEY_AUTO_RETRY_LONG` | `app/turns/auto_retry.py`（`long_ladder`：`plan` 排自动重试时据此选等待时间表、是否有临时故障一类、是否读恢复时间、是否加随机、做了实事是否清零；`applies`、`status_line` 也看它） | 开（默认，只有 `0` 关）：限流 60 秒到 1 小时共六次、临时故障 30 秒到 5 分钟共三次、读得到恢复时间就等到那时、每次另加 0–30 秒随机；`0`：和原来一样，限流 60、180 秒两次，临时故障不重试，没有随机 | 否 |
| `COVEY_MAX_WORKERS` | `core/scheduler.py`（`worker_limit`：Bridge 起调度器时读一次；`app/submission.py` 排队时据它说“并发已满（最多 N 个任务）”） | 32：最多同时跑这么多个任务（每个话题一次一个），其中 2 个只留给管家和专项负责人那一轮，普通话题最多占其余的；写大于 0 的整数改它（最多 512），机器小就调低；改了要重新注册服务才生效 | 否 |
| `COVEY_LIMIT_NOTICE` | `app/turns/limit_notice.py`（`enabled`：`tick` 在 Bridge 的 outbox 循环里据此决定看不看记录、发不发提示） | 开（默认，只有 `0` 关）：私聊里几个话题同一原因停下、各自排好自动重试时发一条合并提示；`0`：不读记录、不发，和原来一样 | 否 |
| `COVEY_QUOTA` | `core/quota_sources.py`（`enabled`：Bridge 的额度线程 `app/panels/quota_watch.py`、失败说明 `app/turns/quota_failure.py` 据此决定读不读额度来源） | 开（默认，`0`、`off` 才关）：读扩展给的额度来源和数据根 `quota-sources.json` 里的命令和网址，写 Antigravity 多账号的快照，失败卡按快照说清几点恢复；`0`：都不读、不问，和原来一样。见 [quota.md](quota.md) | 否 |
| `COVEY_STRANGER_REPLY` | `app/panels/strangers.py`（`enabled`） | 开：别人私聊机器人时回一句纯文本“这是某某的个人助手，只处理某某的消息”，每人每天最多一次；`0` 关：和原来一样不回，只记一行 `ignored message … reason=not_owner` | 否 |
| `COVEY_INVITE_URL` | `app/panels/strangers.py`（`invite_url`） | 扩展的 `invite_url`，都没有时空：那句话不带链接。设了 http(s) 地址时末尾加“想要一个自己的：<地址>”，一般指向安装说明 | 否 |
| `COVEY_GROUP_CONTEXT` | `app/panels/group_context.py`（`enabled`；`app/app.py` 的 `handle_event` 据此决定读不读） | 开（默认，只有 `0`、`off`、`false`、`no` 关）：群里 @ 机器人开新话题时，把这条之前的群聊（最多 10 条、每条 300 字、共 2500 字）放在话题串里或群里最近的消息里一并交给模型；`0` 关：和原来一样只有“发送者”一行、这条消息和被回复的那条 | 否（读群里最近的消息要应用开通 `im:message.group_msg`，没有时自动不带；话题串里的不要新权限） |
| `COVEY_DOWN_NOTICE` | `service/down_notice.py`（`enabled`：Manager 每轮从各服务清单的环境里读，`service/manager.py` 的 `tell`） | 开：Bridge 连续 3 次没能启动、同一个启动错误持续 2 分钟，或运行中 10 分钟收不到飞书消息时，Manager 用这个服务的 lark-cli profile 以机器人身份给用户发一条文字消息，恢复（正常运行 5 分钟）后再发一条；同一个服务的“停了”消息至少隔 1 小时；`0` 关：Manager 不读、不写、不发，和原来一样。见[运维 · 机器人停了会告诉用户](operations.md#机器人停了会告诉用户) | 否 |
| `COVEY_PLAYWRIGHT_PYTHON` | `core/browser_env.py`（`playwright_python`：自动补齐和图解出图用的解释器） | `<数据根>/proxy-web/venv/bin/python` | 否 |
| `COVEY_FIGURES` | `core/figure.py`（`enabled`：`app/prompts.py` 的 `constraints` 普通话题第一条消息加不加图解那一句） | 不设：关（见[图解](#图解默认关)） | 否 |
| `COVEY_UI` | `core/ui_command.py`（`enabled`：`app/prompts.py` 的 `constraints` 普通话题第一条消息加不加智能 UI 那一句） | 不设：关（见[智能 UI](#智能-ui默认关)） | 否 |
| `COVEY_CONSOLE_URL` | `app/panels/app_setup.py`（交给 `feishu/app_console.py` 的 `--console`） | `https://open.feishu.cn`（登录后跟着跳到租户的域名） | 否 |
| `COVEY_LIST_SECONDS` | `core/store.py`（`LIST_SECONDS`、`INDEX_SECONDS`、`MARK_MISSES`） | 不设：60 秒，和原来一样。设了（秒）：`jobs/`、`questions/`、`held-notes/` 的记录索引在变更日志 `.journal` 正常时，多久还整目录列一次兜底；Bridge 保存 `.index` 的间隔取它的一半（不少于 30 秒）；某个进程写变更日志失败时，它下一次成功写入前先补一行 `!`，读到这一行的进程马上整目录列一次。手工改了这几个目录里的记录：往那个目录的 `.journal` 追加一行 `!`，或者等这么久 | 否 |
| `COVEY_LOCK_ROOT` | `core/file_lock.py`、`core/live_channel.py`、`core/lock_root.py`、`service/manager.py`、`service/plugins.py`、`service/doctor.py`、`backends/codex/appserver.py` | 不设：不用本机运行锁（见[本机运行锁](runtime-locks.md)）；管理命令、Manager 和终端里跑的 `covey repo`、`covey history`、`covey memory` 等在自己没设时用服务清单里的；设了时 Codex 的 `workspace-write` 沙箱可写它；`covey_doctor.py` 每个服务的 `locks` 写出清单里的值、状态目录和锁目录所在的文件系统 | 否 |
| `COVEY_LIVE_CHANNEL` | `core/live_channel.py` | 不设：关。`1` 且设了 `COVEY_LOCK_ROOT` 时开[本机实时通道](runtime-locks.md#本机实时通道)：任务进程写下的任务、问题、暂存记录，以及执行过程和检查点，经锁根里的 socket 直接交给 Bridge 的内存；只设它、没设锁根时不开，Bridge 记一行 | 否 |
| `COVEY_MANAGED` | `app/unified.py`、`app/launch/home_switch.py`（`manifest_of`：只有 Manager 托管的 Bridge 能在网页上换主目录）、`core/lock_root.py`（有它就是服务起的进程，命令不再读清单里的锁目录） | Manager 启动 Bridge 时设成 `1`，不要手设 | 否 |
| `COVEY_REQUIRED_MOUNT` | `service/manager.py` | 开机守护设置，不要手设 | 否 |
| `COVEY_RUNNER_PYTHONPATH` | `app/turns/runner.py` | Bridge 交给任务进程，不要手设 | 否 |
| `COVEY_TASK_DIR` | `app/turns/leftovers.py`、`core/device_link.py`、`core/topic_repos.py`（`covey repo use` 写本任务的 `repos.json`，Codex 的可写根）、`core/device_access.py`（`covey device` 读这一轮的 `device-turn.json`、写 `devices.jsonl`） | 任务进程给本轮命令设置，不要手设 | 否 |
| `COVEY_STATE` | `core/repomap.py`（`bin/covey_repo.py` 找常用路径和话题记录）、`core/device_access.py`（`covey device` 找设备记录；空时拒绝）、`core/git_guard.py`（git 垫片的提交前检查读记忆短码表和话题计数；空时不查短码和话题号） | Bridge 给每个本机的 Harness 进程设成状态目录（`core/home.py` 的 `env`），不要手设；空时 `covey repo list` 说常用路径是空的，见[主目录与常用路径](#主目录与常用路径) | 否 |
| `COVEY_HOME` | `core/repomap.py`（`bin/covey_repo.py`：相对路径从这里算）、`core/home_search.py`（搜索垫片：主目录取 `$COVEY_HOME`） | Bridge 给每个本机的 Harness 进程设成主目录（服务的 `--workdir`），不要手设，见[主目录与常用路径](#主目录与常用路径) | 否 |
| `COVEY_TOPIC` | `core/repomap.py`（`bin/covey_repo.py`）、`core/device_access.py`（`covey device` 的任务标记） | Bridge 给每个本机的 Harness 进程设成这一轮的话题 id，`covey repo` 据此找本话题的 worktree 目录和用到的仓库，不要手设 | 否 |
| `CODEX_HOME` | `core/paths.py`（`codex_home`，Codex 的会话目录从它取）、`core/agent_history.py`（首次导入读用户自己的 Codex 会话）、`core/model_settings.py`、`backends/codex/consult.py`（协作咨询轮的私有 home 从它链接）、`core/same_account.py`（读它的 config.toml / settings.json，看自己的登录和哪个模型网关是同一账号） | `~/.codex` | 否 |
| `COVEY_SYSTEM_RULES` | `app/memory/rules_sent.py`（`enabled`：`app/turns/runs.py` 据此把桥接规则放到 Harness 的系统级，`app/butler/butler.py`、`app/project/project_lead.py` 的管家、负责人规则跟着走） | 开：声明了 `system_instructions` 的 Harness（现在四个核心 Harness 都是）规则放系统级，见[续接轮的规则](architecture.md#续接轮的规则)；`0` 关：规则放用户消息，和原来一样 | 否 |
| `COVEY_CLAUDE_HOOKS` | `backends/claude/hooks.py`（`enabled`：`TurnHooks.registration` 据此在每轮 Claude Code 的 initialize 里注册 SDK hook） | 开：子 Agent（Explore 除外）开工时收到守则（`SubagentStart`），子 Agent 调 `mcp__bridge__*` 被拒（`PreToolUse`），管家这一轮自己调满 6 次非 Bridge 工具时提醒一次交给话题（`PostToolUse`，用户说了“你直接做”的那一轮没有）；`0` 关：不注册，每轮和原来一样 | 否 |
| `CLAUDE_CONFIG_DIR` | `backends/claude/sessions.py`、`backends/claude/upstream.py`、`backends/claude/argv.py`（外部话题排除主目录说明文件时，不排除这个目录下用户自己的 CLAUDE.md）、`core/maintenance_rules.py`、`core/claude_retention.py`（只读它的 `settings.json`，诊断页和 `./install` 提示会话保留几天）、`core/agent_history.py`（首次导入读用户自己的 Claude Code 会话）、`core/same_account.py`（读它的 config.toml / settings.json，看自己的登录和哪个模型网关是同一账号） | `~/.claude` | 否 |
| `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY`、`CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING` | `backends/claude/bridge.py`（Bridge 的环境里设了就用它的值，否则给 claude 子进程设成 `1`） | `1` | 否 |
| `DSH_HOME` | `backends/dsh/bridge.py` | `~/.dsh` | 否 |
| `LARK_BRIDGE_CODEX_SANDBOX`、`LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS` | `core/ignored_env.py`（不再设默认值，只为拦截而读：Bridge 启动日志、`service/doctor.py`、`scripts/deploy_bridge.sh`、`scripts/bootstrap_harness_bridge.sh`） | 不设 | 是：已不生效；服务命令行写 `--sandbox`，`harnesses.json` 写 `--no-skip-permissions` |

Bridge 的参数：默认 Harness（Codex）和 Bridge 自己的写在服务命令行，其余 Harness 的写进 `harnesses.json`（见 [Harness](harnesses.md)）。默认值以 `--help` 为准。

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--harness` | `bin/covey_bridge.py` | `unified`（唯一的选项） | 否 |
| `--state-dir`、`--days`、`--home`、`--data-root`、`--covey`、`--again`、`--json` | `core/first_import.py`（`bin/covey_import.py run｜plan｜undo｜status`，[首次导入](install.md#首次导入)） | 无；`--days` 90，`--data-root` 取 `COVEY_DATA_HOME` | 否 |
| `--state-dir`、`--workspace`、`--since`、`--groups`、`--days`、`--json` | `core/history_index.py`（`covey history search｜build｜stats`，`bin/covey_history.py`；本机历史检索） | 无；`--groups` 5，`--days` 90 | 否 |
| `--no-import` | `service/installer.py`（`./install`：新服务不设本机历史命令、不在后台做首次导入） | 关 | 否 |
| `--state-dir`、`--workdir`、`--profile` | `app/harnesses.py`（每个 Harness；非默认的由 Bridge 填） | 状态目录、当前目录、`COVEY_PROFILE` | 否 |
| `--harness-config`、`--owner`、`--app-id`、`--pairing-file` | `app/unified.py`（`--harness-config` 另有 `service/plugins.py` 的 `deploy-check` 读，部署前扩展检查用） | 空 | 否 |
| `--run-dir`、`--await-handoff`、`--compact-only` | `app/turns/runner.py`（任务进程，Bridge 填；`--compact-only` 是管家空闲时的压缩进程，`app/butler/idle_compaction.py`） | 无 | 否 |
| `--model`、`--reasoning-effort`、`--sandbox`、`--codex-cmd`、`--codex-timeout` | `backends/codex/bridge.py` | `gpt-6-astra`、`max`、`danger-full-access`、`codex`、0（不限） | 否 |
| `--model`、`--effort`、`--claude-cmd`、`--claude-timeout`、`--no-skip-permissions`、`--claude-login-shell`、`--claude-auto-compact-window`、`--claude-compact-between-turns` | `backends/claude/bridge.py` | `claude-fable-5`、`xhigh`、`claude`、0、关、关、空、空 | 否 |
| `--claude-profiles` | `backends/claude/bridge.py` | 已下线，值被忽略，设了启动记一行；见[已下线的功能与旧配置](legacy.md) | 否 |
| `--claude-transport`、`--traex-ppe-env`、`--traex-site` | `backends/claude/bridge.py` | 值被忽略 | 只为旧 `harnesses.json` 能解析（`compat_report: removed-options`） |
| `--model`、`--reasoning-effort`、`--dsh-cmd`、`--dsh-timeout` | `backends/dsh/bridge.py` | 见 `--help` | 否 |
| `--model`、`--reasoning-effort`、`--agy-cmd`、`--agy-timeout`、`--no-skip-permissions` | `backends/agy/bridge.py` | 空（agy 自己的默认模型）、空、`agy`、0、关 | 否 |
| `--model`、`--reasoning-effort`、`--acp-timeout`、`--no-skip-permissions` | `backends/acp/bridge.py`（ACP Harness，要 `harnesses.json` 的 `acp_agents`，默认关；程序和参数写在每个 agent 里，不在命令行） | 空（取目录第一个模型）、空、0、关（全自动批准权限请求） | 否 |

`scripts/deploy_bridge.sh` 自己的参数不在这张表里（表只列 Bridge 读的）：`--ext-repo`、`--ext-commit`、`--allow-core-mismatch` 让它把核心检出和扩展检出拼成一个 release，不给时只部署 `--repo` 一个检出，`--ext-commit` 默认 `HEAD`；`--allow-rollback` 让它部署不包含现网提交的版本（有意回滚），`--allow-extension-checks` 放行没过的扩展自检（`pre.extension_checks`），另一个部署正在跑时它退出码 3、不部署；用法见[部署新版本](deploy.md#部署新版本)。

`harnesses.json` 里除了 `args` 还读每个 Harness 的 `models_first`（`app/harnesses.py` 的 `models_first`，`app/unified.py` 读入，`app/launch_models.py` 的 `first_models` 排序；不写时顺序不变），见 [`--harness-config` 文件](harnesses.md#--harness-config-文件)。扩展的 Harness 另有的参数和档位文件见扩展自己的 README。

其他程序的参数，用法见各自的 `--help` 和对应文档：

| 参数 | 谁读 | 默认 | 弃用 |
| --- | --- | --- | --- |
| `--root`、`--state-dir`、`--workdir`、`--profile`、`--interval`、`--health-timeout`、`--log`、`--dry-run`、`--preset` | `service/manager.py`（`bin/covey_service.py`；`--dry-run` 是 `set`、`unset` 的：只打印会改什么，见[改开关三步](#改开关三步)；`--preset showcase` 是 `set` 的：打开[演示套餐](#演示套餐)里清单没设或设成关的开关） | 见 `--help` | 否 |
| `--root`、`--mode`、`--activate`、`--label`、`--status`、`--uninstall`、`--no-autostart` | `service/install.py` | 见 `--help`（`--mode` 有 `auto`、`systemd`、`launchd`、`cron`、`manager`，扩展可加；`auto` 在没有 systemd/launchd 时给 crontab 加一行 `@reboot`，`--no-autostart` 跳过；`--label` 是 launchd 标签，默认 `com.covey.manager`；公司托管模式的 `--persistent-virtio-pfs` 见扩展 README） | 否 |
| `--root`、`--runtime-only`、`--skip-events`、`--probe-harnesses`、`--json`、`--summary` | `service/doctor.py`（`bin/covey_doctor.py`；`--json` 打完整的 JSON 报告，`--summary` 打中文摘要和每项的下一步，见[排障 · 健康诊断](troubleshooting.md#健康诊断)） | 都不给时：输出是终端就打中文摘要，管道和脚本照旧拿到 JSON | 否 |
| `--data-root`、`--dir`、`--port`、`--page-url`、`--public`、`--public-port`、`--bind`、`--tls-cert`、`--tls-key`、`--restore-db` | `service/web_selfhost.py`（`python3 -B -m covey.service.web_selfhost`，不另设 `bin/` 入口） | 准备自托管网页：写开放接口密钥文件（600，已有的不覆盖）和 `web.json`，打印要在服务清单里设的开关。`--data-root` 默认数据根，`--dir` 自托管构建产物目录（`dist-selfhost` 的绝对路径），`--port` 默认 18650，`--page-url` 写进 `web.json` 的 `page_url`（飞书卡片「打开网页」的地址，默认 `http://127.0.0.1:<端口>/`，已有的不给参数时保留）；`--public ADDR[,ADDR]` 开公网 HTTPS 直连（`auto` 在终端里用本机的公网地址问一次确认），`--public-port`（默认 18443）、`--bind`（默认 `0.0.0.0`）、`--tls-cert` 和 `--tls-key`（自己的证书，绝对路径、一起给），并打印要放行的端口、网页地址、证书指纹、第一次信任的步骤和飞书确认登录三步；`--restore-db PATH` 只做恢复：从每日备份包或 `pglite.tar.gz` 恢复网页数据库 | 否 |
| `--state-dir`、`--app-id` | `service/pairing.py` | 见 `--help` | 否 |
| `--config`、`--data-dir`、`--dry-run`、`--duration`、`--kill`、`--parent-pid`、`--target`、`--as-mib`、`--alert-levels-mib`、`--rg-guard`、`--search-kill-mib`、`--group-kill-mib`、`--group-protect` | `service/memguard.py` | 见[内存看门狗](operations.md#内存看门狗) | 否 |
| `--state-dir`、`--apply`、`--dry-run`、`--destination`、`--restore`、`--verify`、`--unarchive` | `core/maintenance.py` | 见 [备份、归档与维护](operations.md#备份归档与维护)；`--unarchive` 把按月归档的任务记录全部挪回 `jobs/`，换回不认归档的版本之前先跑 | 否 |
| `--state-dir` | `core/workspaces.py` | 见 `--help` | 否 |
| `--json` | `service/plugins.py`（`bin/covey_plugins.py`） | `list` 的 JSON 输出；子命令 `list`、`enable`、`disable`、`doctor` 见[扩展](architecture.md#扩展)的「装和卸」 | 否 |
| `--state`、`--topic`、`--workspace`、`--owner`、`--limit`、`--json` | `core/memory_search.py`（`bin/covey_memory.py search`，记忆自己长的查记忆） | 状态目录（必填）、这一轮的话题、按哪个工作区查（默认话题自己的）、带上全局的、最多几条（8）、JSON 输出 | 否 |
| `--caption`、`--vary`、`--default`、`--theme` | `core/figure.py`（`bin/covey_figure.py render`，图解出图；子命令 `guide`、`render`） | `--caption` 必填；`--vary` 不写是一张图；`--default` 不写是第一档；`--theme` 默认 `light` | 否 |
| `--json`、`--write`、`--legacy` | `core/repomap.py`（`bin/covey_repo.py`：子命令 `list`、`use <仓库>`、`status`、`prune-plan`） | `--json` JSON 输出（放在子命令前后都行）；`--write` 是 `use` 的：要改这个仓库（建或复用本话题的 worktree）；`--legacy` 是 `prune-plan` 的：另看一个目录下一层的旧 worktree，见[主目录与常用路径](#主目录与常用路径) | 否 |
| `--state-dir`、`--json` | `app/panels/owner_ledger.py`（`bin/covey_ledger.py`：等用户的账，只读） | 状态目录（必填）；`--json` JSON 输出。见[架构 · 等用户的账](architecture.md#等用户的账) | 否 |
| `--state`、`--limit`、`--json` | `core/inbound_ledger.py`（`bin/covey_inbound.py`，查用户消息的去向） | 状态目录（必填）、`recent` 最多列几条（10）、JSON 输出；子命令 `where <消息 id>`、`recent` | 否 |
| `--state-dir`、`--no-probe`、`--json` | `service/device_check.py`（`bin/covey_devices.py`） | 见 `--help`；见[多设备](#多设备开发中默认关)的「自检」 | 否 |
| `--json`、`--write`、`--dir`、`--timeout`、`--approved` | `core/device_cli.py`（`bin/covey_device.py`：子命令 `list`、`run`、`ls`、`stat`、`get`、`put`、`job`（`start`、`log`、`status`、`stop`）） | `--json` 打一个 JSON 对象；`--write` 是 `put` 的：设备上已有、这个话题又没取回过的文件确定整个覆盖；`--dir` 是 `run` 和 `job start` 的：设备上的工作目录（默认设备的家目录）；`--timeout` 是 `run` 的：最多等几秒（默认 120，1 到 3600），超时按进程组杀掉、退出 124；`--approved` 是 `run` 和 `job start` 的：用户回答的问题号，危险命令先被拦下，用户在问题卡上同意后带它重跑，只认本话题里用户本人的回答，也记进审计（见[设备通道](#设备通道随多设备开)的“危险命令要用户先答应”）。见[设备通道](#设备通道随多设备开) | 否 |
| `--root`、`--extra-root` | `backends/codex/workspace_reader.py` | 见 `--help`（不给 `--root` 时只有设备工具，要带 `--state`、`--run-dir`） | 否 |
| `--state`、`--run-dir` | `backends/codex/workspace_reader.py`：只读轮的设备工具（`core/device_tools.py`），给了这两个才多 `device_list`、`device_ls`、`device_stat`、`device_get`，Bridge 自己传，见 [Harness · 设备通道](harnesses.md#设备通道) | 空：没有设备工具 | 否 |
| `--mode`、`--notes`、`--home` | `backends/claude/tool_guard.py`（`bin/covey_tool_guard.py`：Claude Code 的 PreToolUse 钩子，Bridge 自己写进那一轮的 `--settings`。`--mode proxy` 是代答话题的，`--notes` 是联系人的笔记目录；`--mode home-search` 是从主目录启动的一轮的，`--home` 是主目录，只拦目标是主目录根（或它的上级）又没限深度的递归搜索，`cd <仓库> && rg`、具体子目录、`find -maxdepth` 照常跑，自己出错时放行；`--mode shim <命令名> <参数…>` 是 `<数据根>/bin` 里的搜索垫片问的（主目录取 `$COVEY_HOME`，规则同上，拒绝退出码 3，由垫片转成 2，出错一律放行）） | `proxy`；`--notes` 空：编辑工具哪里都不能写 | 否 |
| `--home`、`--start`、`--idle`、`--max`、`--dy` | `feishu/web_client.py`（`bin/covey_feishu_web.py`） | 见 [浏览器服务](testing.md#浏览器服务) | 否 |
| `--app-id`、`--home`、`--plan`、`--login-from`、`--console`、`--login-seconds` | `feishu/app_console.py`（`bin/covey_app_console.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--profile`、`--app-id`、`--review`、`--json`、`--python`、`--login-from`、`--work` | `service/app_check.py`（`bin/covey_app_setup.py`） | 见[自动补齐飞书应用](feishu-app.md#自动补齐飞书应用) | 否 |
| `--reconfigure`、`--skills`、`--non-interactive`、`--data-home`、`--workdir`、`--keep-login`、`--browser`、`--no-browser`、`--no-autostart`、`--profile`、`--app-name`、`--no-start`、`--showcase`、`--web`、`--web-public`、`--browser-login-dir`（验收用，隐藏，见[运维](operations.md#服务托管)） | `service/installer.py`（`./install`、`bin/covey_install.py`） | 见[安装](install.md#选项)；`--showcase` 写[演示套餐](#演示套餐) | 否 |
| `--home`、`--console`、`--shots` | `feishu/install_browser.py`（`bin/covey_install_browser.py`，`./install` 起的浏览器会话） | 见[安装](install.md#它做了什么) | 否 |

## 已下架项与旧配置

已下架的 Harness 和供应商、不再读取的变量和参数、旧菜单键、旧卡片和旧安装方式现在会怎样，见[已下线的功能与旧配置](legacy.md)。只升级老部署时才用得到。

这个版本起不再读的开关，清单里留着也不报错：`COVEY_REVIEW`（独立复核整块删了，见[已下线的功能](legacy.md#已下线的功能)）、`COVEY_TURN_EXPORT`（任务卡「下载请求与结果」整块删了）、`COVEY_HARNESS_PROBE`（可用性检查不再做真实模型调用）、`COVEY_JUDGE_GATEWAY`（后台的一问一答不再走模型网关，改问[辅助模型](#辅助模型)选的 Harness 自己的命令行）、`COVEY_BOARD`（菜单「看板」每个部署都有）、`COVEY_PROJECT_STYLE_KEEP`（负责人改过的汇报风格总会记下）。各自现在的行为见[已下线的功能](legacy.md#已下线的功能)。
