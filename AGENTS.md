# 仓库合并约定

名词以 [docs/glossary.md](docs/glossary.md) 为准：界面、提示词只用表里的中文名。

默认主干是 `main`，GitHub `ericxk/covey` 是准源。改动在分支上做；开发完成并跑完适用检查（见下文「怎么挑测试」）后，先同步最新 `main`，再快进合并进 `main` 并推到 GitHub，不 force 推送，也不覆盖别人的提交。在仓库管理员的机器上并行改这个仓库的话题，不自己 rebase、推 `main`：用 `python3 -B scripts/land.py submit --why "<原因>"` 交卷，它整批跑一次全量、绿了快进推 `main`；被打回就按结果里写的冲突文件或失败测试修好再交（[批量合入](docs/testing.md#批量合入)）。交卷和等结果都在前台跑，没等到就再前台跑 `land.py wait`，不 `sleep` 轮询。克隆配了合入后的钩子（`git config --get covey.land-hook` 非空，见同一节）时，合入后的钉版本和上线由钩子做，话题不再自己钉 `core.lock`、部署：合入了就收尾，回复里说改动随自动上线生效。`main` 有规则集保护：谁都不能强推或删除；只有仓库管理员能直接推，其他协作者（包括替他们干活的 Coding Agent）推自己的分支、向 `main` 开 PR，CI 全过且仓库管理员批准（`.github/CODEOWNERS`）后再合并。检查存在已确认的基线失败时，记录验证结果和限制，不把它说成全部通过。GitHub Actions（`.github/workflows`）在 `main` 上跑测试，红了先修。

贡献者和 Coding Agent 都照下面几条做：

1. **凭据不进仓库**：账号登录、令牌、SSH 配置、Codex 的 `auth.json` 等不写进代码、文档、测试和提交说明；测试用一看就是假的值。
2. **个人环境靠配置传入，代码里不写**：主机名、路径、账号、open_id、群 ID、节点清单放自己数据根（`COVEY_DATA_HOME`，见 [数据目录](docs/operations.md#数据目录)）里的配置文件或服务的环境变量（`COVEY_*`）。
3. **部署记录不进仓库**：`docs/` 只写对每个部署都成立的用法、规则和已知限制，例子里的路径用 `/absolute/...` 这类占位。
4. **不要把功能做成环境变量开关，默认配置全员打平**：成熟功能直接默认生效，所有部署共享同一套默认体验，不再引入“功能开关”“演示套餐”或按人头的开关补丁；个人偏好收进网页设置（`<状态目录>/main-thread.json`），依赖外部配置或依赖包的能力按配置存在与自动探测生效，整块按团队定制的能力做成[扩展](docs/architecture.md#扩展)。只有机器差异、路径、端口、网络代理、凭据路径、限额等部署与运行参数才用环境变量，新增前必须先人工归入 `tests/golden/concepts.json` 的 `env_categories` 白名单，否则 `scripts/concepts.py --check` 和 `--write` 都会拦截。
5. **公共核心的改动对所有使用者一致生效**：改锁、记录与状态、调度、投递、服务管理（见下文「最容易改坏的规则」）时，直接以默认配置为准验证全员一致体验，并跑全量；过渡期仅留给旧单测的 `legacy_test_only` 环境变量只减不增。
6. 部署照 [部署新版本](docs/deploy.md#部署新版本) 的步骤。
7. **设计方案先抽象共性**：围绕开源核心与可选[扩展](docs/architecture.md#扩展)的分工抽象出一类共性问题，不为个别使用者打个性补丁；功能重心放在网页工作台；各角色（管家、负责人、话题）不绑死单一 Harness，底层能力对支持的 Harness（Claude Code、Codex、Antigravity 等）拉齐。

## 概念清单

新概念可以加，但要登记进清单，改动里看得见。原定 2026-11-25 到 2026-12-09 的收敛期（期间不加新概念）已在 11-27 取消：仓库管理员说这些都是 bug，有 bug 就修，不卡收敛期。入口（管家、负责人、话题、网页开的话题）× Harness × 界面（飞书卡片、网页工作台）里的格照旧由 `tests/test_matrix.py` 一格一格核对。

- **什么算新概念**：新的环境变量或命令行参数、卡片按钮 kind、管家或负责人的 Bridge 工具、Harness、模型来源、名词表（[docs/glossary.md](docs/glossary.md)）里的词。清单在 `tests/golden/concepts.json`，`test_structure` 的 `ConceptFreezeTest` 核对，多一个、少一个都失败。
- **环境变量白名单（永久门禁）**：`tests/golden/concepts.json` 的 `env_categories` 给每个非系统环境变量归类（`deploy`、`credentials_ref`、`internal_runtime`、`compat_migrate`、`dev_only`，以及只减不增的 `legacy_test_only`）。即使不在收敛期，`scripts/concepts.py --write` 也拒绝自动收录未归类的新环境变量；新增非系统环境变量前必须先人工归类进 `env_categories`（不得新增进 `legacy_test_only`）。
- **加或去掉一个**：`python3 -B scripts/concepts.py --write` 把清单对齐代码，和改动一起提交。
- **以后要再定收敛期**：在清单里写回 `freeze`（`since`、`until`、`by`、`why`），期间 `--write` 不收 `approved` 里没登记的新概念（见 `scripts/concepts.py`）。

## 插件协议与规范同步（遇缺先升槽补规）

1. **新能力先查决策树**：写新插件前先读 [docs/plugins.md](docs/plugins.md) 的选型决策树与 [docs/plugin-protocol.md](docs/plugin-protocol.md)；现有能力槽能覆盖的，直接用 `python3 -B bin/covey_plugins.py new <id> --template <模板>` 起步。
2. **遇规范缺口先升槽补规，不塞变通补丁**：若现有能力槽、协议字段或模板装不下新需求，满足 [docs/plugin-guides/ecosystem-and-slots.md](docs/plugin-guides/ecosystem-and-slots.md) 的扩槽四门槛时，先改开源核心扩槽；否则用 `declarative` 技能、`mcp_servers` 或 `connector` 落地，不往核心塞单点特判。
3. **改协议必须四件套同批提交**：凡改动 `core/plugin_manifest.py`、`core/plugin_schema.py`、`core/plugin_rpc.py`、`service/plugin_dev.py` 或宿主 RPC 方法，必须在同一批完成：① 代码与测试；② 运行 `python3 -B scripts/plugin_schema_doc.py --write` 刷新 `docs/plugin-protocol.md`；③ 更新 `docs/plugins.md` 选型表、对应 `docs/plugin-guides/` 实战节与 `tests/golden/plugin_spec_map.json`；④ 补齐脚手架模板或 `validate` / `--conformance` 校验规则。缺任意一项 `test_structure` 的 `PluginSpecSyncTest` 会直接拦截。
4. **共性坑必须升级进机检**：审查或排查发现跨插件共性问题时，优先改脚手架模板或往 `covey/service/plugin_dev.py` 加一条 `validate` / `--conformance` 规则，不要只在文档里补一句口头提醒。

# 代码地图

先在这里找文件，再 `grep -n` 定位、按行号范围读。路径相对 `covey/`，`bin/` 只是入口壳。结构、数据流和不变量见 [架构与开发说明](docs/architecture.md)（先读[分层与包职责](docs/architecture.md#分层与包职责)、[一条消息的数据流](docs/architecture.md#一条消息的数据流)、[卡片点击的数据流](docs/architecture.md#卡片点击的数据流)），跨模块的分工见它的[代码位置](docs/architecture.md#代码位置)。

## 功能 → 从哪看起

| 功能 | 入口模块 | 文档 |
| --- | --- | --- |
| 收消息、路由、建任务 | `app/clicks/card_routing.py`、`app/topics.py`、`app/submission.py` | [一条消息的数据流](docs/architecture.md#一条消息的数据流) |
| 卡片按钮与点击 | `app/card_actions.py`、`app/clicks/card_routing.py`、`app/card_lanes.py` | [卡片点击的数据流](docs/architecture.md#卡片点击的数据流)、[cards.md](docs/cards.md) |
| 谁被服务、群聊（私聊与群聊均默认直接开工 `app/launch/launch_submit.py` 的 `start_at_once`，群自己开放）、别人私聊时回一句、群里 @ 时带上前面的聊天 | `app/access.py`、`core/groups.py`、`app/panels/strangers.py`、`app/panels/group_context.py` | [谁被服务](docs/architecture.md#谁被服务) |
| 管家 | `app/butler/butler.py`、`core/butler.py`、`core/placement.py`、`app/butler/butler_tools.py`；跑在哪个 Harness `app/butler_harness.py` | [butler.md](docs/butler.md) |
| 辅助模型：后台的一问一答（分流、整理专项和整理时补的话题要点、记忆自己长；看看、整理记忆只按规则）的唯一出口，设置里一项（自动跟随管家 / 点名 / 不用模型），熔断、拒绝冷却和最近一次记在 `assist-state.json` | `app/assist.py`（`route`、`ask`、`judge`、`on_settings_changed`）、`core/assist.py`（记录、原因码）、`app/butler/track_judge.py`（只管怎么问，每问现起一个进程）、`backends/codex/judge.py`、`backends/agy/judge.py`、`core/one_shot.py` | [配置 · 辅助模型](docs/configuration.md#辅助模型) |
| 话题与回带 | `app/butler/butler_topics.py`（新话题的 Harness、模型、预算在 `app/butler/butler_model_choice.py`；请求幂等账本 `core/butler_opened.py`）、`app/butler/butler_relay.py`、`app/butler/relay_targets.py`、`app/butler/relay_send.py`；停住卡的原因、按钮和点击 `app/butler/relay_stops.py` | [butler.md](docs/butler.md) |
| 引用卡片接着说（顶层引用结论卡、问题卡副本等直达话题的那句话上的表情） | `app/butler_reactions.py` 的 `top_message`、`top_queued` 等，接入点在 `app/submission.py`、`app/steer/steering.py`、`app/questions/questions.py`、`app/questions/held_notes.py`、`app/clicks/task_controls.py` | [引用卡片接着说的表情](docs/architecture.md#引用卡片接着说的表情) |
| 看板、Pin、手上的事 | `app/panels/pins.py`、`app/panels/status_cards.py`、`app/panels/overview.py`、`core/board_read.py` | [手上的事](docs/usage.md#手上的事)、[配置](docs/configuration.md#手上的事与话题看板) |
| 等用户的账（各处“等你”的同一个数）与对账补卡 | `app/panels/owner_ledger.py`（`of`：看板、手上的事、早晚汇总、网页都从它数；`Reconcile`：缺的问题卡补发）、`core/owner_ledger.py`（条目、`owner-ledger.json`、补发次数）、诊断 `service/doctor.py` 的 `ledger_row`、`bin/covey_ledger.py` | [等用户的账](docs/architecture.md#等用户的账) |
| 整理专项与话题要点 | `app/project/project_tidy.py`（`ProjectTidy` 协调器：`__init__` 里组装下面各部件，自己管线程和话题要点收集；部件不继承、只调更下面的）、`app/project/tidy_facts.py`（记录读写的纯函数，最底层）、`app/project/tidy_state.py`（共享状态 `busy`/`progress`/`counted`/`handed`）、`app/project/tidy_words.py`（话题在卡上的字样与链接）、`app/project/tidy_apply.py`（照办：建、归进、移出、合并、拆、收起）、`app/project/tidy_proposals.py`（提议新专项、提议卡与跟着归并更新）、`app/project/tidy_run.py`（定时/手动整理与整理卡）、`app/project/tidy_clicks.py`（卡片点击，`claim` 是入口）、`app/project/tidy_web.py`（网页面板）、`app/project/project_sorter.py`（小模型读什么、补要点）、`core/topic_gist.py`（话题要点）、`core/project_proposals.py`（提议与用户的决定）、`cards/project_proposal.py`、`app/project/projects.py` 的 `gather`、`app/project/project_members.py` 的 `join_topic`/`leave_topic` | [projects.md](docs/projects.md#整理专项)、[配置](docs/configuration.md#整理专项) |
| 专项：负责人、专项卡、停住后问用户、满额腾位置、话题转给管家、负责人用哪个 Harness、负责人话题串 | `core/projects.py`、`app/project/project_lead.py`、`app/project/lead_harness.py`（负责人的 Harness、模型和预算：新建时选、专项卡与网页换配置）、`app/project/project_tools.py`、`app/project/project_loop.py`（`make_room`）、`app/butler/butler_asks.py`、`app/project/project_cards.py`、`cards/project_card.py`、`app/project/triage.py`、`core/project_memory.py`、`core/project_library.py`；负责人话题串 `app/project/lead_thread.py`、`core/placement.py` 的 `thread_card` | [projects.md](docs/projects.md)、[架构 · 专项](docs/architecture.md#专项) |
| 多参与者协作：轮次来源、交付归属、协作的状态表；执行闭环（发起、咨询通道、派发、落账、续接、到期、停止、对账）和咨询轮的硬只读 | `core/turn_source.py`（来源、行为表 `behavior`、`refusal`、来源等级 `provenance`）、`core/collab.py`（`route`、状态表、限额、幂等键、通道和消息 id）；来源闸在 `app/turns/job_dispatch.py` 的 `refuse_source` 和 `app/turns/worker.py` 开跑前；`core/collab_records.py`（记录）、`app/collab/collab_flow.py`（`Collaboration`：线程、检查点的 `collab_ask`、`start`/`clarify`/`stop`）、`app/collab/collab_checks.py`（预检）、`app/collab/collab_channel.py`（通道、分叉、咨询轮的文字）；硬只读 `CONSULT`：`app/turns/tool_limits.py`、`backends/claude/argv.py`、`backends/codex/consult.py` | [多参与者协作](docs/architecture.md#多参与者协作开发中默认关)、[执行闭环](docs/architecture.md#执行闭环) |
| 负责人对照目标跟进：目标检查表和收尾门禁、项目简报（背景、动作）、回执合批、不重复转述、咨询轮计进专项预算、替用户答题的依据校验 | `core/project_checklist.py`（条目、协作缺口、`unmet`、`apply`）、`core/project_actions.py`（动作、`state`、`attach`）、`app/project/project_tools.py`（`project_checklist`、`checklist_gate`、`project_answer`、`project_goal` 的背景、开话题带 `action`/`item`）、`app/project/triage.py`（`grounds`）、`app/project/project_lead.py`（`COLLAB_RULES`、`brief_block`、`checklist_block`、`inbox_block`）、`app/project/project_loop.py`（`settling`、`told_already`、`consult_tokens`） | [负责人对照目标跟进](docs/projects.md#负责人对照目标跟进)、[分流的依据](docs/projects.md#分流的依据) |
| 网页工作台（配了 `COVEY_WEB_CONFIG` 自动启用） | `core/web_sync.py`、`app/web/web_sync.py`、`app/web/web_collect.py`、`app/web/web_ops.py`、`app/web/web_settings.py`（设置页：每行怎么列 `cards/settings_rows.py`、选了存什么 `app/web/web_rules.py`，设备和代答两页 `app/web/web_panels.py`）；换配置 `app/web/web_switch.py`，附件 `app/web/web_files.py`，管家和负责人的会话体检 `app/web/web_session.py`；网页登录确认卡 `app/web/web_login.py`、`cards/web_login.py`；自托管网页进程 `service/web_selfhost.py`（Manager 的 `ensure_selfhost`，配了 `COVEY_WEB_SELFHOST_DIR` 自动托管） | [web.md](docs/web.md) |
| 到点回来看与条件回看：话题约好几点再看一次，到点 Bridge 排一轮；带检查命令时 Bridge 隔几分钟自己跑、满足就提前叫醒 | `app/panels/revisits.py`（线程、`after_runner`、`silent`、看板的行；条件回看的 `checks_allowed`、`watch`、`found`、`wake_text`、`close`）、`core/revisits.py`（记录）、`core/revisit_checks.py`（检查的写法、判断、跑命令）、`cards/board.py` 的 `revisit_blocks` | [到点回来看](docs/usage.md#到点回来看)、[条件回看](docs/usage.md#条件回看) |
| 周期任务：按规则（工作日 09:00 或“条件满足时”）到点或条件满足时起管家一轮，由管家判断交给谁；上一次（含管家交出去的那一轮）没跑完跳过、停机错过只补最近一次 | `app/panels/schedules.py`（线程、`save`/`remove`、网页的 `view`、管家工具 `schedules_list`/`schedule_set`；条件触发的 `watch`、`found`、`check_for`）、`core/schedules.py`（规则、中文写法、下一次、记录、`check_of`）、`core/revisit_checks.py` 的 `edge`、来源 `core/turn_source.py` 的 `SCHEDULE`、网页 `app/web/web_sync.py` 的 `push_schedules`、`app/web/web_ops.py` 的 `schedule_save`/`schedule_remove`、`web/client/src/cv/schedules.ts` | [周期任务](docs/usage.md#周期任务)、[web.md](docs/web.md) |
| 早晚汇总（时间在网页设置「模型」页调整） | `app/panels/digest.py`、`cards/digest.py`；“记忆：待审核 N 条” `app/panels/digest.py` 的 `review_view`，“本周找你” `app/panels/weekly_usage.py` 的 `reached`；「专项」一组 `app/panels/digest.py` 的 `progress_view`（进度一行 `app/project/project_facts.py` 的 `progress_line`，专项卡、管家快照、网页专项条目同一句） | [早晚汇总](docs/usage.md#早晚汇总)、[配置](docs/configuration.md#早晚汇总) |
| 启动卡与主目录（话题都从主目录启动，不再开工前选工作区）；常用路径 | `app/launch/launch.py`、`app/launch/launch_submit.py`（`home_binding`）、`app/launch/model_picker.py`、`app/launch/directory_picker.py`；主目录 `core/home.py`、每轮的主目录段 `app/turns/home_turn.py`；常用路径 `core/repomap.py`（`repos.json`、渲染成 `repos.md`，`bin/covey_repo.py`）、一个话题用到的仓库 `core/topic_repos.py`、`app/turns/repos_turn.py`；旧话题绑着的工作区照旧能续 `core/workspaces.py` | [开始一个任务](docs/usage.md#开始一个任务)、[主目录与常用路径](docs/usage.md#主目录与常用路径) |
| 直答话题（`/agent`）：不经管家单开话题、不出启动卡和任务卡，表情加 Markdown 答案，话题串里 `/stop` | `app/clicks/agent_command.py`（`AgentCommand.take`，接入点 `app/clicks/card_routing.py`）、`core/agent_command.py`、`core/placement.py` 的 `ANSWER_ROLE`、`aside`、`Row.plain`，`app/turns/saved_send.py` 的 `plan`（`plain`）、`app/butler/quiet_delivery.py`、`app/submission.py`（直接开工、不收补充） | [直答话题](docs/usage.md#直答话题)、[放置表](docs/butler-internals.md#放置表) |
| 任务卡与执行过程；回复里提到的文件、提交号和测试结果不调模型核对一遍（实查观测，只记不拦） | `app/clicks/cards.py`、`app/clicks/task_card.py`、`core/trace.py`、`cards/streaming.py`；实查 `core/fact_check.py`（`app/turns/worker.py` 结算后调） | [cards.md](docs/cards.md)、[执行指标口径](docs/architecture.md#执行指标口径) |
| 问题卡与回答；什么时候问（按代价分三档：一档五类高危与用户明说照常问，二档高代价开工前合成一卡问清，三档低代价按推荐直接做；方案先交完整的） | `app/questions/questions.py`、`app/questions/native_questions.py`、`app/questions/checkpoint_questions.py`、`app/answers.py`（提交回答 `with_note`）、`cards/question_cards.py`；问不问 `core/checkpoint.py` 的 `ASK_RULE`、`ASK_TIERS`、`PLAN_RULE`，派活那头 `core/butler_tool_specs.py` 的 `ASK_NOTE`、`app/butler/butler_handoff.py` 的 `lead_note`，交回用户决策 `core/project_gates.py` 的 `left_to_owner`；问得多不多 `scripts/question_stats.py`；低风险卡缺不选的代价、首轮没给方案先退回补一次 `core/question_gate.py`（检查点的卡 `app/turns/question_bounce.py`，原生提问 `NativeQuestions.sent_back`，负责人 `project_ask`） | [问题与回答](docs/architecture.md#问题与回答)、[问题卡退回](docs/architecture.md#问题卡退回)、[问题卡问得多不多](docs/operations.md#问题卡问得多不多) |
| 夜间自动推进（默认关，网页设置里开；夜间免打扰时段里，题目写明允许的问题卡过了等待时间按推荐项继续） | 判定与盖时间 `core/night_auto_advance.py`（`refusal` 允许名单、`stamp`、`on_show`、`verdict`），后台线程 `app/panels/night_auto_advance.py`，盖时间在 `app/questions/native_questions.py` 的 `register`，提交 `app/answers.py` 的 `submitted_answer`（`FIELD`），提示词 `core/checkpoint.py` 的 `NIGHT_AUTO_RULE`，设置行 `cards/settings_rows.py` 的 `NIGHT_AUTO_ADVANCE` | [夜间自动推进](docs/usage.md#夜间自动推进) |
| 改外观先选样张、UI 拍板记录（改卡片和网页的样子之前先出 2~3 版让用户点选；定下的规则逐条机检） | `core/ui_samples.py`（选项的 `sample`：登记时读一次、清成点不动的）、`cards/question_cards.py` 的 `sample_blocks`、`fitted`、`scripts/ui_samples.py`（`golden` 取现在的样子、`check` 照 Bridge 的读法查）、`tests/test_ui_rules.py`（`MATRIX`：每条规则 × 管家、负责人、话题、专项的话题、网页开的话题） | [UI 规范 · 改外观先选样张](docs/ui.md#12-改外观先选样张)、[拍板记录](docs/ui.md#13-拍板记录) |
| 补充 | `app/steer/steering.py`、`core/deliveries.py`、`core/steer.py` | [补充投递](docs/architecture.md#补充投递) |
| 用户撤回或编辑消息 | `app/steer/source_watch.py`（读回、停止、补充）、`core/source_book.py`（登记的消息）、`cards/source_note.py` | [撤回与编辑](docs/architecture.md#撤回与编辑) |
| 换配置；管家和负责人的批量换配置（`topics_switch`，发卡让用户确认）；点名配置要有依据（`basis`） | `app/launch/harness_switch.py`、`app/binding.py`、`app/launch/switch_handoff.py`；批量 `app/butler/batch_switch.py`、`cards/batch_switch.py`；依据 `app/butler/config_basis.py`（`app/butler/butler_tools.py` 的 `refusal` 里核对） | [话题中途换配置](docs/architecture.md#话题中途换配置)、[点名配置的依据](docs/butler.md#点名配置的依据) |
| 回退一步（Claude） | `app/launch/rewind.py`、`backends/claude/rewind.py` | [回退一步](docs/architecture.md#回退一步) |
| 结果、投递与重投 | `app/turns/turn_settle.py`、`app/turns/worker.py`、`app/turns/turn_delivery.py`、`app/turns/redelivery.py`、`app/turns/outbox.py` | [结果授权与投递](docs/architecture.md#结果授权与投递) |
| 失败、恢复与自动重试 | `core/recovery.py`、`core/failure.py`（原因和下一步）、`app/turns/recovery_cards.py`、`app/turns/auto_retry.py`；「复制诊断」`app/turns/diag_summary.py`；管家一轮的请求挂住时停下它、让后来的话先跑 `app/butler/unstick.py`；网页上的同名按钮 `app/web/web_ops.py` 的 `recover`、`app/web/web_turns.py` 的 `failure_of` | [中断与恢复卡](docs/architecture.md#中断与恢复卡) |
| 账号与额度：额度快照、来源（扩展的 `quota_sources` 钩子、`quota-sources.json` 的命令和网址）、Antigravity 多账号（配了两个号才开）、按快照写的失败说明和到点接着做 | `core/quota.py`（格式、`Store`）、`core/quota_sources.py`、`app/panels/quota_watch.py`（线程）、`app/turns/quota_failure.py`、网页「账号与额度」和「刷新」`app/web/web_quota.py`、飞书提醒 `app/panels/quota_notice.py`、额度很久才恢复的话题到点说一句 `app/panels/quota_return.py`、`backends/agy/accounts.py`、`backends/agy/account_homes.py`（`bin/agy_as.py`）、`app/turns/auto_retry.py` 的 `QUOTA` | [quota.md](docs/quota.md) |
| 机器人菜单与斜杠命令（含 `/p` 与活跃 Top 5 专项直达；飞书设置卡已下线，旧菜单键 `app/panels/bot_menu.py` 的 `RETIRED_KEYS` 只回一句去网页改） | `app/panels/bot_menu.py`、`app/menu_panel.py`、`core/app_manifest.py`、`feishu/slash_commands.py`、`core/project_slash.py`、`app/project/project_slash.py`、`feishu/events.py` | [机器人菜单](docs/usage.md#机器人菜单) |
| 欢迎卡（新部署只发一次）和 `./install` 等第一句回答 | `app/panels/welcome.py`、`cards/welcome.py`、`core/welcome.py`（记录、`first_answer`）、`service/installer.py` 的 `wait_answer` | [第一次使用](docs/usage.md#第一次使用)、[第一个回答](docs/install.md#第一个回答) |
| 代答 | `app/proxy/proxy.py`（批次）、`app/proxy/proxy_intake.py`（收消息）、`app/proxy/proxy_topics.py`（联系人话题）、`app/proxy/proxy_commands.py`（查找、群成员）、`app/proxy/proxy_send.py`（读回和发送器接口；发送器 `extensions/covey_internal/proxy_sender.py`、`extensions/covey_internal/proxy_login.py`）、`core/proxy.py` | [proxy.md](docs/proxy.md)、[代答](docs/architecture.md#代答) |
| 用户的原则 | `core/principles.py`（`entries`、`delete`）、`app/prompts.py` 的 `principles_block`、`Runs.principles`/`Runs.owner_turn`（`app/turns/runs.py`）、`app/butler/butler_tools.py` | [butler.md](docs/butler.md) |
| 知识条目与历史搜索：管家“记一下”的规则和查以前做过的事的顺序、旧会话调旧名 `knowledge_*` 工具照常执行、晚间汇总的“新记的知识”、网页设置页「记忆」条目里的知识条目 | `core/knowledge.py`、`app/prompts.py` 的 `knowledge_rules`（规则）和 `knowledge_block`、`app/butler/butler_memory.py` → `app/butler/butler_knowledge.py`（旧名工具）、`app/panels/digest.py` 的 `knowledge_view`、`app/memory/knowledge_turn.py`、`app/memory/knowledge_collect.py` | [butler.md](docs/butler.md#知识库)、[配置](docs/configuration.md#知识条目与历史搜索) |
| 记忆：规矩、资料、决定三类，范围是全局、专项、话题 | `core/memstore.py`（存储）、`core/memory.py`（读口：条目、编号、范围上限）、`core/topic_memory.py`（话题的记忆）、`core/memory_gate.py`（用户的话写进来的唯一口 `write`）、`app/memory/memory_proof.py`（原话出处核对）、`app/memory/memory_turn.py`（每轮的规矩块 `block`、尾部的决定和资料 `tail`、全局资料 `pool_of`、决定 `decisions_of`、写进记录的 `memory_ids` `record`、纠正规则 `fix_rule`）、`app/memory/memory_picks.py`（管家和负责人派活时挑给话题的资料）、`app/memory/memory_collect.py`（一轮结束后记下 `memory`、作废 `memory_void`，“不对”点击 `undo`）、`app/prompts.py` 的 `memory_block`、`cards/answer_card.py` 的 `memory_element`、`app/turns/answer_cards.py` 的 `put_memory`、`core/memory_words.py`（回复里的短码换成标题）、答案卡上的「采纳」`app/memory/memory_collect.py` 的 `AcceptLine`、网页「记忆」`app/web/web_memory.py`（一页式，v45 各键与 16 个动作，`batch` 是记忆画布一次存的一批改动：先全量校验再落盘、同一个撤销码整批撤销，`batch_plan`；推送 `app/web/web_sync.py` 的 `push_memory_center`）；待审核 `core/memory_review.py`（只收推断全局和放行类，外加回滚冲突、旧版迁移、常用路径建议和 AGENTS.md 建议：本机环境不进全局记忆，`core/memory_gate.py` 的 `local_env`；14 天过期由 `core/memstore.py` 的 `upkeep` 每天关）；整理记忆 `app/memory/memory_tidy.py`（每天按规则只收资料和决定，规矩一条不收；晚间汇总上能撤销，`cards/digest.py` 的 `memory_elements`），“用过”只认 `memory_used`、`show`、问前查重命中（`core/memory_usage.py`） | [butler.md](docs/butler.md#记忆)、[配置](docs/configuration.md#记忆) |
| 记忆自己长：每轮之后读用户的话、查记忆；每周一次看反复说的和能收起的 | `app/memory/memory_learn.py`（`after_turn`：用到的编号、读原话记下，经 `core/memory_gate.py` 的 `write` 写入）、`app/memory/memory_weekly.py`（`hear` 听到的、`run` 每周一次：`repeats` 反复说的进待审核 `learn`+`repeat`，`check` 体检出收起建议 `archive`；整理记忆的线程 `MemoryTidy.round` 调它；一次性的机械修补两处都不记 `core/memory_gate.py` 的 `one_off_fix`）、`core/memory_search.py`（`bin/covey_memory.py search`）；Harness 自己的记忆在代答里关掉：`backends/claude/argv.py` 的 `turn_env`、`backends/codex/appserver.py` 的 `keep_out_of_memories` | [butler.md](docs/butler.md#记忆自己长)、[配置](docs/configuration.md#记忆) |
| 已下线功能的旧卡片（点了只回一句已下线，如敏感词脱敏、独立复核、记忆的“升为全局”和专项卡上删记忆、汇总里的“记下”、整张飞书设置卡上的按钮） | `app/card_actions.py` 的 `MOVED_CARDS`（`MEMORY_RETIRED`、`WORKSPACE_KINDS`、`SETTINGS_KINDS` 等几组）、`app/clicks/card_routing.py` 的 `moved_card` | [已下线的功能](docs/legacy.md) |
| 官方拒绝与停止 | `app/turns/policy_guard.py`、`core/model_policy.py`、`backends/claude/policy.py`；cyber/bio 拒绝换旧模型重试一次 `app/turns/policy_retry.py` | [policy-stop.md](docs/policy-stop.md) |
| 任务进程与 `runs/` 协议 | `app/turns/detached.py`、`app/turns/runner_spawn.py`、`app/runner_ipc.py`、`app/turns/runner.py`、`core/run_dir.py` | [排队与任务进程](docs/architecture.md#排队与任务进程)、[跨版本检查](docs/testing.md#任务进程协议与跨版本检查) |
| 记录、状态与锁 | `core/jobs.py`、`core/statuses.py`、`core/store.py`、`core/locks.py`；本机实时通道（设了 `COVEY_LOCK_ROOT` 自动启）`core/live_channel.py`、`core/live_book.py`、`app/turns/live.py`，网页和看板读的小文件 `core/file_cache.py` | [状态与并发](docs/architecture.md#状态与并发)、[本机实时通道](docs/runtime-locks.md#本机实时通道) |
| Harness 与后端；同一账号的供应商只列一次 | `core/harness.py`、`core/roster.py`、`core/providers.py`、`backends/<名字>/bridge.py`；`core/same_account.py`、`app/launch_models.py` 的 `fold_same_account` | [Harness 接口](docs/architecture.md#harness-接口)、[harnesses.md](docs/harnesses.md) |
| Skills（`./scripts/install_skills.sh` 把 `skills/*` 同步给 Codex 和 Claude Code；每个一个目录：`SKILL.md` 加 `agents/openai.yaml`） | `skills/harness-bridge-onboarding/`（带新人装机器人）、`skills/change-walkthrough/`（大改动的一页走读） | [deploy.md](docs/deploy.md) |
| 扩展（`COVEY_EXTENSIONS` 或 `extensions/enabled` 启用的包，核心不按名字引用；扩展自带 README） | `core/extensions.py`（manifest 并进 `core/roster.py`、`core/providers.py` 的表，`features(app)` 并进 `app/unified.py` 的 `self.features`） | [扩展](docs/architecture.md#扩展) |
| v1 插件体系：静态清单与权限摘要、受限配置表单、双向 NDJSON RPC 与 8 态监管、模型网关与后台告警槽、6 套脚手架与 V01–V10 校验、协议自动文档 | `core/plugin_manifest.py`、`core/plugin_schema.py`、`core/plugin_rpc.py`、`core/plugin_store.py`、`core/plugin_market.py`、`core/plugin_inject.py`、`core/plugin_gateways.py`、`app/plugins/supervisor.py`、`app/plugins/auth_flow.py`、`app/plugins/manager.py`、`app/plugins/plugin_alerts.py`、`app/channels/subprocess_adapter.py`、`app/web/web_plugins.py`、`service/plugin_dev.py`、`service/plugins.py`、`scripts/plugin_schema_doc.py`、`scripts/pack_plugin.py` | [plugins.md](docs/plugins.md)、[plugin-protocol.md](docs/plugin-protocol.md) |
| 设备通道：话题从主目录经 `covey device` 用别的设备，护栏、审计、收割都在底座里 | `core/device_access.py`（底座与护栏 G1–G7，G4 危险命令硬拦与 `--approved` 核对）、`core/device_cli.py`（`covey device`，`bin/covey_device.py`）、只读轮的设备工具 `core/device_tools.py`（`bridge_workspace` 服务 `backends/codex/workspace_reader.py` 里，Antigravity、Claude Code 不带 `--root`）、`app/turns/repos_turn.py` 的 `start_devices`/`settle_devices`、设备端 `core/device_shim.py` 的 `exec` 标记与 `reap`；Codex 原生快路（可写设备挂成 Codex 的执行环境）`core/device_native.py`、`backends/codex/device_home.py`、`backends/codex/bridge.py` 的 `native`/`keep_devices`；开到设备上的旧入口已下线，旧话题续接要的底层 `core/device_link.py`、`core/device_shim.py` 的 `spawn`/`attach`/`reap` 留着 | [设备通道](docs/architecture.md#设备通道)、[Codex 原生快路](docs/architecture.md#codex-原生快路) |
| 节点与机器状况（`COVEY_NODE_LISTEN`） | `core/node_agent.py`（设备和本机上常驻的节点）、`core/nodes.py`（名单、口令、记录）、`core/node_rules.py`（告警规则）、`app/nodes/node_gateway.py`（TLS 服务）、`app/nodes/node_alerts.py`、`app/nodes/nodes.py`、`cards/node_cards.py` | [节点](docs/architecture.md#节点默认关)、[配置](docs/configuration.md#节点与机器状况) |
| 常驻浏览器：开发机上一直开着的无头 Chromium，每个话题一个页面、共用登录资料；三态驾驶权、请人接手和改数据前确认；话题每轮带 `bridge_browser` 浏览器工具（三家 Harness 一样）；扩展的一次性浏览在它运行时交给它；网页签的两档（直连实时通道：只听 127.0.0.1 的 WebSocket、一次性令牌和来源校验、两帧确认流控；看进度：同步链路传变了的画面、发件操作 `browser_op`）和请人接手提醒 | `service/browser_host.py`（服务，`bin/covey_browser.py`）、`service/manager.py` 的 `ensure_browser`、`core/browser_drive.py`（驾驶权、`write_reason`）、`core/browser_mcp.py`（工具，`bin/covey_browser_mcp.py`）、`core/browser_client.py`（目录、客户端、`mcp_server`、`origin_of`）、注入 `app/turns/runs.py` 的 `_inject_browser`；MCP 的 JSON-RPC 帧 `core/mcp_stdio.py`；直连实时通道 `service/browser_live.py`（`Tickets`、`admit`、`Screencast`、`LiveServer`）；网页签的 Bridge 一侧 `app/web/web_browser.py`（`browser` 条目、令牌、看进度的帧、`op`），发件 `app/web/web_ops.py` 的 `browser_op`，网页服务端 `web/server/modules/workbench/workbench.browser.ts`；请人接手提醒 `app/turns/browser_waits.py`（接在 `app/turns/worker.py` 的任务监视上）；双通道实测和验证页 `scripts/browser_live_check.py`、`scripts/browser_live_page.html` | [browser.md](docs/browser.md)、[web.md 数据约定 v94](docs/web.md#数据约定-v94网页签) |
| 维护与备份 | `core/maintenance.py`（规则表在 `core/maintenance_rules.py`，备份在 `core/backup.py`）、`app/stale.py`、`core/migrate.py` | [备份、归档与维护](docs/operations.md#备份归档与维护) |
| 服务、看门狗、诊断 | `service/manager.py`（停了告诉用户 `service/down_notice.py`）、`service/boot.py`、`service/memguard.py`、状态目录写不进与慢锁慢读 `core/storage_watch.py`、`app/panels/storage_alerts.py`、`service/doctor.py`（终端里的中文摘要 `service/doctor_words.py`；多部署的运维基线：agy 的中途汇报配置、同一数据根几个机器人互相干扰、版本落后与定时自动升级 `service/doctor_baseline.py`） | [服务组成](docs/operations.md#服务组成)、[troubleshooting.md](docs/troubleshooting.md) |
| 安装与日常升级（`./install`、`scripts/upgrade.sh`）；网页上升级和定时自动升级（网页设置「版本与更新」里配置）；升级不丢配置（`--allow-dropped-config`） | `core/dropped_config.py`（部署预检 `pre.dropped_config`、诊断的 `dropped_config`）、`service/installer.py`（默认工作区、服务环境里再探测一次、收尾几行、停下时的下一步、尽力装飞书 SDK `ensure_feishu_sdk` 供自动启用、写 `upgrade.json`）、`service/install_probe.py`；`scripts/upgrade.sh` 套 `scripts/deploy_bridge.sh`（`--status`，网页跟着升级 `service/web_upgrade.py`，机器上的 lark-cli 跟着升级 `service/lark_cli_upgrade.py`，扩展的安装器也用它）；`app/panels/self_upgrade.py`（`upgrade.json`、查和升级）、`app/panels/auto_upgrade.py`（每天到点、遇忙推迟、不强切不回滚）；交付进度（合入到本机和网页生效各走到哪、Bridge 和网页是不是同一版，只读本机文件和本地 git）`core/delivery_pipeline.py`，进度文件见 [deploy.md 交付进度文件](docs/deploy.md#交付进度文件) | [install.md](docs/install.md)、[日常升级](docs/deploy.md#日常升级)、[lark-cli 跟着升级](docs/deploy.md#lark-cli-跟着升级)、[定时自动升级](docs/deploy.md#定时自动升级) |

## 模块表

由 `python3 -B scripts/code_map.py --write` 从各模块 docstring 的首句生成，不要手改：改 docstring 再重新生成。`test_structure` 的 `CodeMapTest` 核对表格和生成结果一致。

<!-- code-map:begin (scripts/code_map.py --write) -->
### app

| 文件 | 管什么 |
| --- | --- |
| `app/access.py` | Who the Bridge serves: the one place that decides it |
| `app/account_pools.py` | Several accounts of one Harness and their quotas |
| `app/answers.py` | Answers to questions, without saving or sending anything |
| `app/app.py` | BridgeApp: one Harness's components and its entry points |
| `app/artifact_policy.py` | What of a task's artifacts may be published |
| `app/artifacts.py` | Publish only explicitly recorded, bounded artifacts of a task |
| `app/assist.py` | 辅助模型: the one way the Bridge's background model calls go out |
| `app/availability.py` | Separate local backend readiness from recently observed model access |
| `app/binding.py` | A topic's binding (Harness, model, budget, work mode and place) and what may change it |
| `app/butler_harness.py` | Which Harness the butler runs on, and with it a project's lead: the one the settings name when they name one |
| `app/butler_reactions.py` | Reactions on the message a turn answers when its card is not under it |
| `app/card_actions.py` | Task-card button kinds the unified bot accepts, in one table |
| `app/card_lanes.py` | Card clicks run in order within a topic and in parallel across topics |
| `app/card_publish.py` | Sending a card as a message of its own and keeping it in a record |
| `app/card_queue.py` | A bounded queue of card clicks and the worker threads that run them |
| `app/form_cards.py` | Form cards: a card with a record of its own that every click on it reads |
| `app/harnesses.py` | The Harnesses of one Bridge, one object each |
| `app/health.py` | Read-only, bounded local health snapshots |
| `app/kept_cards.py` | The cards a click writes again, kept by their message |
| `app/launch_models.py` | Local launch choices |
| `app/menu_panel.py` | A card the bot menu sends to the owner's private chat: no topic, no job, one card a menu click |
| `app/old_paths.py` | Old import paths of the modules moved into app/'s subpackages, kept for one release |
| `app/prompts.py` | Shared prompt builders: the bridge rules and each turn's message |
| `app/runner_ipc.py` | Messages between the Bridge and a job's task runner through its run directory |
| `app/runtime.py` | Process-wide Bridge state, one object passed by reference to every part that needs it |
| `app/stale.py` | Close the records daily maintenance found waiting too long (core.stale.stale_records) |
| `app/submission.py` | Submitting a topic's message as a job |
| `app/topic_links.py` | Links that open a topic from a card |
| `app/topics.py` | Topics: which Harness app a topic's messages, clicks and jobs go to |
| `app/unified.py` | The Bridge: channel-agnostic core, optional Feishu ingress, immutable topic routes, one app per Harness |
| `app/worktrees.py` | Topic worktrees under core/workspaces.py `worktree_root()`: which there are, which may go, and removing one |

### app/butler

| 文件 | 管什么 |
| --- | --- |
| `app/butler/batch_switch.py` | 批量换配置 (T786): the butler or a project's lead proposes switching several topics to another Harness, model or … |
| `app/butler/butler.py` | The butler's session, unless COVEY_BUTLER=0 |
| `app/butler/butler_asks.py` | 话题转交管家: what the owner asks of a topic that only the butler can do (open a project, put this topic into one … |
| `app/butler/butler_env.py` | What a butler tool handler gets besides its request |
| `app/butler/butler_handoff.py` | What a topic gets when the butler hands it work |
| `app/butler/butler_knowledge.py` | The butler's knowledge-entry tools and history_search, the one that asks the history command … |
| `app/butler/butler_memory.py` | The memory tools as the Bridge runs them |
| `app/butler/butler_model_choice.py` | What Harness, model and thinking budget a topic the butler opens runs with |
| `app/butler/butler_projects.py` | 管家的专项工具: `projects_list`, `project_send` and `projects_tidy`, handlers as app/butler/butler_env.py describes … |
| `app/butler/butler_relay.py` | A topic turn's outcome back at the private chat's top level, only with the butler on |
| `app/butler/butler_reply.py` | How a butler turn ends on its task card, for the turns whose Traits say `answers_in_place` (the butler's) |
| `app/butler/butler_search.py` | topics_search, the butler's tool that finds which topic, and which turn of it, a clue came from |
| `app/butler/butler_tools.py` | The butler's tools as the Bridge runs them, unless COVEY_BUTLER=0 |
| `app/butler/butler_topics.py` | The butler's tools that change topics |
| `app/butler/butler_tracks.py` | 多路并行 at run time (docs/butler.md 同时做几件事 |
| `app/butler/compact_runner.py` | The butler's idle compaction runner: `bin/covey_runner.py --compact-only` |
| `app/butler/compaction.py` | The butler's compaction requests: its next turn compacts its native session first |
| `app/butler/config_basis.py` | Why a topic the butler or a project's lead opens, or a batch of topics it switches, names a Harness, model or … |
| `app/butler/forks.py` | Forks: a new topic that continues from another topic, opened by the butler's topic_fork |
| `app/butler/idle_compaction.py` | The butler's compaction while it is idle: the owner no longer waits for it |
| `app/butler/quiet_delivery.py` | The quiet butler turn's side of delivering a result |
| `app/butler/relay_send.py` | Sending what goes back to the butler's top level |
| `app/butler/relay_stops.py` | 停住了 at the private chat's top level (app/butler/butler_relay.py relays a topic turn the butler started or … |
| `app/butler/relay_targets.py` | Where a topic turn's outcome goes back to at the butler's top level |
| `app/butler/track_digest.py` | Memory merge for 多路并行 |
| `app/butler/track_judge.py` | The small model that decides a new butler message the rules could not |
| `app/butler/unstick.py` | A butler's or a lead's turn whose model request hangs no longer holds up what the owner said after it (T784) |

### app/channels

| 文件 | 管什么 |
| --- | --- |
| `app/channels/feishu_official.py` | First-class Feishu official bot channel adapter wrapping `feishu/messenger.py` with explicit SendResult |
| `app/channels/plain_presenter.py` | Plain-text degradation presenter: fence-safe chunking, ref#i idempotent sends, and structured text blocks |
| `app/channels/registry.py` | Channel registry: adapter lifecycle, capability lookup, yield rules, inbound dedup, and 3-minute push dedup |
| `app/channels/subprocess_adapter.py` | Subprocess plugin channel adapter bridging PluginSupervisor NDJSON RPC into ChannelAdapter |
| `app/channels/text_router.py` | Plain-text inbound router |

### app/clicks

| 文件 | 管什么 |
| --- | --- |
| `app/clicks/agent_command.py` | 直答话题 at the Bridge: `/agent <要做的事>` at a chat's top level opens a topic of its own under that message, past … |
| `app/clicks/card_routing.py` | Routing what Feishu sends the Bridge |
| `app/clicks/cards.py` | Cards: the one place that writes a Harness's task and process cards |
| `app/clicks/figure_flip.py` | A figure's state button: the card shows that state's picture |
| `app/clicks/fold_close.py` | A fold closed by a click on its text: 这一轮中途的汇报 under a relay |
| `app/clicks/interaction.py` | Backend event dispatch and task-card callbacks |
| `app/clicks/task_card.py` | The streaming task card on CardKit |
| `app/clicks/task_controls.py` | Task-card stop and retry controls, and showing a task's recovery card |
| `app/clicks/task_details.py` | 任务详情 and the process panel (执行过程) on a job's live task card, and the dashboard card's tiles or the 输入/输出 … |
| `app/clicks/ui_input.py` | A choice on a ui block's input: the card shows the block worked out at it |

### app/collab

| 文件 | 管什么 |
| --- | --- |
| `app/collab/collab_cards.py` | 协作卡 at the Bridge (docs/architecture.md 多参与者协作 · 两端, COVEY_COLLAB=1 |
| `app/collab/collab_channel.py` | 咨询通道: where a collaboration's ask runs |
| `app/collab/collab_checks.py` | 协作的预检: whether a collaboration may start, who its participants are, and each helper as it is now |
| `app/collab/collab_flow.py` | 协作的执行闭环 (docs/architecture.md 多参与者协作, COVEY_COLLAB=1 |

### app/launch

| 文件 | 管什么 |
| --- | --- |
| `app/launch/directory_picker.py` | Bounded directory browsing: one listing or name search at a time, never on the event threads |
| `app/launch/harness_switch.py` | Change a topic's Harness, provider, model, workspace or run mode mid-conversation (🔁 换配置) |
| `app/launch/home_switch.py` | 更改主目录 at the Bridge (docs/operations.md 换主目录 |
| `app/launch/launch.py` | The launch card of unified topics: its form, defaults and rebuilds, and closing or retiring a launch form |
| `app/launch/launch_receipt.py` | Replace a submitted launch form with its immutable topic configuration |
| `app/launch/launch_submit.py` | A launch form's submission: `submit_launch_form` checks the 开始任务 click (model, effort |
| `app/launch/model_picker.py` | The launch card's choices |
| `app/launch/model_usage.py` | What each chat chose on the model selects: the order they list models in, and each model's usual budget |
| `app/launch/path_notes.py` | 常用路径 on a turn's answer card (T994) |
| `app/launch/preselection.py` | What the launch card and the 换配置 card preselect when they are drawn: pure functions of what the callers read |
| `app/launch/repo_peers.py` | A topic hears that another topic works in the same git repository |
| `app/launch/rewind.py` | ↩️ 回退: drop a topic's latest turn, on a Harness that can (Claude Code) |
| `app/launch/switch_handoff.py` | A topic's first run after 🔁 换配置 rebinds it |
| `app/launch/workspace_gists.py` | What a new topic reads of the workspace's recent topics (COVEY_WORKSPACE_GISTS=N, 3 unset, 0 off) |
| `app/launch/workspace_manager.py` | The repositories the web page's 常用路径 reads before repos.json exists, and the retired 工作区 manager card |

### app/memory

| 文件 | 管什么 |
| --- | --- |
| `app/memory/knowledge_collect.py` | A topic's turn writes what the owner asked it to remember |
| `app/memory/knowledge_turn.py` | What a turn reads of the knowledge entries and the history command (COVEY_HISTORY_CMD), for app/turns/runs.py |
| `app/memory/memory_collect.py` | What the owner said in a topic's turn that holds from now on, or asked to be noted, becomes memory, and a … |
| `app/memory/memory_learn.py` | 记忆自己长, one turn at a time |
| `app/memory/memory_observe.py` | What the Bridge sees of a turn's use of the memory: the strong signals the ranking counts, nothing else |
| `app/memory/memory_picks.py` | What the butler or a project's lead hands a topic of the owner's memory |
| `app/memory/memory_proof.py` | Checks that a memory write's proof is the owner's words (WAVE12 C8) |
| `app/memory/memory_tidy.py` | 整理记忆, once a day while COVEY_MEMORY is on |
| `app/memory/memory_turn.py` | What a turn reads of the owner's memory, for app/turns/runs.py |
| `app/memory/memory_weekly.py` | 记忆自己长's weekly look: once a week the small model reads what the owner said without a word of "from now on" … |
| `app/memory/rule_layers.py` | The rules a turn carries, layer by layer, for the web's 工作空间 page (data contract v57, the `home_files` item's … |
| `app/memory/rules_sent.py` | Rules sent (WAVE12 C9, W1-E) |

### app/nodes

| 文件 | 管什么 |
| --- | --- |
| `app/nodes/device_files.py` | Files between the hub and a device's topic, always through the device program |
| `app/nodes/devices.py` | Devices at the app's edge |
| `app/nodes/node_alerts.py` | The nodes' alerts, sent by the Bridge |
| `app/nodes/node_gateway.py` | The hub's side of the nodes' connections: a TLS server in the Bridge, when COVEY_NODE_LISTEN says where |
| `app/nodes/nodes.py` | 节点 at the Bridge: the gateway the nodes dial, the hub's own node, the alerts |

### app/panels

| 文件 | 管什么 |
| --- | --- |
| `app/panels/about_panel.py` | 关于本机 on the web page's 设置: read-only live status of this machine |
| `app/panels/app_setup.py` | The Feishu app's configuration kept up with the Bridge: 使用者只扫码，其余由 Bridge 用浏览器完成 |
| `app/panels/auto_upgrade.py` | 定时自动升级: with `auto_upgrade` set in `main-thread.json` and an upgrader set up, the Bridge upgrades itself and … |
| `app/panels/bg_commands.py` | 长命令 (covey bg) at the Bridge: turn-end claiming, 2 s /proc monitoring, 3 s batched wake-ups and stop controls |
| `app/panels/bot_menu.py` | The bot's custom menu (机器人自定义菜单): the owner's commands, since typed ones misfired |
| `app/panels/digest.py` | 早晚汇总: at the times of day configured in `main-thread.json`, one card at the top level of the owner's private … |
| `app/panels/first_import.py` | 首次导入卡 at the Bridge: once the import ./install starts in the background is done, one card at the top of the … |
| `app/panels/group_boards.py` | 手上的事, the pinned board and 早晚汇总 in each personal group |
| `app/panels/group_context.py` | 群里前面的消息 (COVEY_GROUP_CONTEXT, default on) |
| `app/panels/group_menu.py` | The menu card of a personal group |
| `app/panels/memguard_alerts.py` | The memory watchdog's alerts, sent by the Bridge |
| `app/panels/night_auto_advance.py` | 夜间自动推进 at the Bridge |
| `app/panels/overview.py` | 手上的事: one card in the owner's private chat with the bot, pinned (Pin 消息), that lists what waits for the owner … |
| `app/panels/owner_ledger.py` | 等用户的账 at the Bridge (docs/architecture.md 等用户的账 |
| `app/panels/pins.py` | The pinned board: the owner's private chat's topics pinned (Pin 消息) in the order the Bridge keeps, under … |
| `app/panels/quota_notice.py` | 账号与额度's two notices to the owner |
| `app/panels/quota_return.py` | 额度恢复了的一句话 (T831): a turn that failed on a spent quota whose reset is known but further off than … |
| `app/panels/quota_watch.py` | 账号与额度 at the Bridge: one thread that keeps the quota snapshots current, unless COVEY_QUOTA=0 |
| `app/panels/revisits.py` | 到点回来看 at the Bridge: a topic that waits on something outside (a training, CI, a deploy) ends its turn with … |
| `app/panels/schedules.py` | 周期任务 at the Bridge (COVEY_SCHEDULES, on unless 0 |
| `app/panels/self_upgrade.py` | 网页上点一下就升级: whether this deployment has a newer version, and its upgrade started from the page and carried on … |
| `app/panels/status_cards.py` | Topic status cards: what the pinned board pins for a topic with a thread in the owner's private chat, in … |
| `app/panels/storage_alerts.py` | The state directory's disk at the Bridge |
| `app/panels/strangers.py` | The one line a person who is not the owner gets for writing to the bot in private |
| `app/panels/topic_seen.py` | Which topics the owner has seen, from Feishu's read receipts |
| `app/panels/weekly_usage.py` | 本周用量: the bot menu's item answered with a card of the last WINDOW_DAYS days' tasks |
| `app/panels/welcome.py` | The welcome card: sent once per new deployment to the owner's private chat, its examples taken as his messages |

### app/plugins

| 文件 | 管什么 |
| --- | --- |
| `app/plugins/auth_flow.py` | Host-driven unified multi-step login state machine for plugins |
| `app/plugins/manager.py` | High-level PluginManager coordinating store, secrets, markets, supervisor, auth flow and startup … |
| `app/plugins/plugin_alerts.py` | Alerts a plugin sends the owner through the host |
| `app/plugins/supervisor.py` | Subprocess supervisor for isolated Covey plugins: lifecycle, idle reclaim, heartbeat and crash circuit breaker |

### app/project

| 文件 | 管什么 |
| --- | --- |
| `app/project/dispatch_cards.py` | 派发卡, when COVEY_DISPATCH_CARD=1 |
| `app/project/lead_harness.py` | What Harness, model and budget a project's lead runs with, COVEY_PROJECTS=1 |
| `app/project/lead_thread.py` | 负责人话题串: what a project's lead hands its topics, said in the thread under its 专项卡, one message for each call … |
| `app/project/member_asks.py` | 专项子话题直交本专项负责人：活跃专项的子话题在用户亲发或亲答轮次里需要本专项内协作（换模型独立审视、开同专项并行子话题、请同专项话题配合并交回结果）时，直接写入本专项负责人收件箱并唤醒负责人，不绕路找顶层管家，同时保留原 … |
| `app/project/project_approvals.py` | Deploy approvals of a project (WAVE12 C4) |
| `app/project/project_cards.py` | 专项卡, when COVEY_PROJECTS=1 |
| `app/project/project_clicks.py` | What the buttons of a 专项卡 run |
| `app/project/project_context.py` | What a project's memory and library do in the Bridge, when COVEY_PROJECTS=1 and COVEY_PROJECT_MEMORY=1 |
| `app/project/project_end.py` | How a project ends, in one place |
| `app/project/project_facts.py` | What a project's card says, read from the records |
| `app/project/project_lead.py` | The lead's runs: what a project's lead topic (the 负责人) reads and how its session lives |
| `app/project/project_loop.py` | Continuing runs and guards of a project |
| `app/project/project_members.py` | 话题加入和移出专项: an ordinary topic becomes a member of a project that is there (`join_topic`) and a member an … |
| `app/project/project_slash.py` | Feishu slash shortcuts to reach project leads directly |
| `app/project/project_sorter.py` | 整理专项's judging: what the small model reads and what it may say |
| `app/project/project_talk.py` | Direct conversation entry for a project's lead |
| `app/project/project_tidy.py` | 整理专项: projects grow out of the topics by a mechanism, not by the one look the butler takes when it opens a … |
| `app/project/project_tools.py` | The tools of a project's lead, handlers as app/butler/butler_env.py describes them |
| `app/project/projects.py` | 专项的升级、直接开专项和降级 |
| `app/project/tidy_apply.py` | Doing what 整理专项 decided |
| `app/project/tidy_clicks.py` | The clicks on 整理专项's cards: the proposal card, a row of the 整理专项 card, the reason form, 移出 and the 看板's 整理专项 |
| `app/project/tidy_facts.py` | What 整理专项 reads of the records and says about them, as plain functions of the state directory |
| `app/project/tidy_proposals.py` | The proposal card of 整理专项 and keeping it true |
| `app/project/tidy_run.py` | A whole 整理 (scheduled or asked for) and the 整理专项 card it draws |
| `app/project/tidy_state.py` | What the parts of 整理专项 share and change while it runs |
| `app/project/tidy_web.py` | 整理专项 on the web page |
| `app/project/tidy_words.py` | The words and rows 整理专项 draws a topic with |
| `app/project/topic_promote.py` | 转成专项提醒: an ordinary topic that grew big or into several lines in its own thread is offered, once, a card … |
| `app/project/triage.py` | 专项的问题分流 (docs/projects.md 专项的问题分流, COVEY_PROJECTS=1 and COVEY_PROJECT_TRIAGE=1 |
| `app/project/triage_view.py` | The questions held for a project's lead, as the lead reads them (app/project/triage.py is the rest of the … |

### app/proxy

| 文件 | 管什么 |
| --- | --- |
| `app/proxy/owner_send.py` | 代发: a message a topic drafted, sent as the owner by the 代答 sender once the owner confirmed it on its card |
| `app/proxy/proxy.py` | Proxy replies (代答), the Bridge's side |
| `app/proxy/proxy_commands.py` | Proxy replies (代答): what the 代答设置 card asks for, its settings, and finding the contacts to whitelist |
| `app/proxy/proxy_intake.py` | Proxy replies (代答): taking messages in, as the owner (the IM events are the bot's and never show the owner's … |
| `app/proxy/proxy_panel.py` | The 代答设置 card: the owner's private-chat panel for 代答 |
| `app/proxy/proxy_resend.py` | The 重新发送 card: a 代答 reply that never went out, offered to the owner to send again |
| `app/proxy/proxy_send.py` | Proxy replies (代答): Feishu as the owner sees it |
| `app/proxy/proxy_topics.py` | Proxy replies (代答): each contact's topic in the proxy group |

### app/questions

| 文件 | 管什么 |
| --- | --- |
| `app/questions/checkpoint_questions.py` | A question that comes with a checkpoint result |
| `app/questions/held_notes.py` | A message sent while several questions wait for answers is kept, not refused |
| `app/questions/native_questions.py` | A backend's question as it arrives |
| `app/questions/provenance.py` | Whether a turn's words are the owner's own |
| `app/questions/question_dedup.py` | Before a question reaches the owner, the same question answered before |
| `app/questions/question_display.py` | Where a question is shown |
| `app/questions/questions.py` | Durable questions: the Questions component, answers and delivery recovery |

### app/steer

| 文件 | 管什么 |
| --- | --- |
| `app/steer/quick_ask.py` | 忙时快问: the owner asks how a topic stands in its thread while it runs a long turn, and a read-only look answers … |
| `app/steer/source_watch.py` | The owner recalled or edited a message the Bridge acts on |
| `app/steer/steer_forms.py` | The 补充 forms of a task: a 补充 click, the form (steer_form_card), a submitted form (submit_steer_form |
| `app/steer/steer_interrupt.py` | A supplement the model has not read yet: how long it has waited, and stopping the command that holds it back |
| `app/steer/steer_receipts_flow.py` | What became of a supplement, on its receipt card |
| `app/steer/steering.py` | Supplements (补充) to a task of this topic: which task takes one, and how it gets there |

### app/turns

| 文件 | 管什么 |
| --- | --- |
| `app/turns/answer_cards.py` | The cards a finished turn's answer went out on: what they say under the answer and keeping their 产物 up to date |
| `app/turns/answer_delivery.py` | TurnDelivery's answer card sent on its own |
| `app/turns/auto_retry.py` | Automatic 检查并继续 after a turn that ended without a reply as one of KINDS |
| `app/turns/browser_waits.py` | 请人接手提醒: while a topic's turn runs, its page of the 常驻浏览器 may wait for the owner |
| `app/turns/context_summary.py` | Capture a finished turn's estimated context breakdown into its job record (worker side) |
| `app/turns/detached.py` | Run each task in its own process so a bridge restart or deploy does not stop it |
| `app/turns/diag_summary.py` | 复制诊断 next to 看原因 under a turn that did not succeed |
| `app/turns/home_turn.py` | The home's part of a turn: the static home block of the rules and what the Harness's environment adds |
| `app/turns/job_dispatch.py` | Running a dequeued job (process_reply_job |
| `app/turns/leftovers.py` | After a turn's backend has closed, the processes its commands left running |
| `app/turns/limit_notice.py` | One notice in the owner's private chat when several topics stopped on the same cause with an automatic retry … |
| `app/turns/live.py` | The 本机实时通道 at the Bridge and in a task runner |
| `app/turns/outbox.py` | Resume delivery of authorized saved replies only |
| `app/turns/policy_guard.py` | Independent policy stop consumer: covers adopted runners from older releases |
| `app/turns/policy_retry.py` | One retry on an older model after an official safety refusal |
| `app/turns/question_bounce.py` | A topic turn's checkpoint card sent back to the turn once before the owner sees it |
| `app/turns/quota_failure.py` | A turn that failed on its model's limit, put right by the gateway's quota snapshot, on a Harness that … |
| `app/turns/record_cards.py` | Writes to a job's card from its record once its own writer has ended (finished, or the job is in another … |
| `app/turns/recovery_cards.py` | The card of a task that did not end as it should (interrupted, failed, or its result not delivered) and the … |
| `app/turns/redelivery.py` | Sending a recorded task's saved result or question again, without running the model (检查并继续 on a task whose … |
| `app/turns/reply_docs.py` | 全文文档: a long reply's whole text in a Feishu cloud document, its card keeping only the conclusion, what it … |
| `app/turns/reply_polish.py` | Conditional plain-language polishing gate for long, dense outbound replies |
| `app/turns/repos_turn.py` | The repositories' part of a turn |
| `app/turns/runner.py` | The task runner process: one job of the Bridge, to completion |
| `app/turns/runner_spawn.py` | Starting a job's task runner, the Bridge side of app/turns/detached.py |
| `app/turns/runs.py` | Runs: one job's turn on its Harness's backend |
| `app/turns/saved_send.py` | A turn's saved reply, paused question or canonical text sent the same way on its first send and on each … |
| `app/turns/scheduler_failover.py` | Bridge-side scheduler failover orchestration for butler and project-lead roles |
| `app/turns/sessions.py` | Sessions: one Harness's native-session pointer of a topic |
| `app/turns/stuck_check.py` | 看看: a read-only look at a turn that may be stuck, from the button under its task card's status line, answered … |
| `app/turns/subagent_recovery.py` | What a failed or interrupted Claude turn's subagents delivered, for the next turn |
| `app/turns/tool_limits.py` | What a turn may do beyond the Bridge's words, held where its Harness can |
| `app/turns/turn_delivery.py` | Delivering one finished turn |
| `app/turns/turn_images.py` | Images a running task shows its owner at once: a login QR code, a screenshot he has to act on |
| `app/turns/turn_settle.py` | How a finished turn ended, settled before anything is delivered (rule 5's core) |
| `app/turns/worker.py` | Ordinary topic-job execution and local records |

### app/web

| 文件 | 管什么 |
| --- | --- |
| `app/web/web_artifacts.py` | 网页按需打开一轮的产物: the page names one file of a turn's 产物 by its `key` and gets, with the operation's ack, what to … |
| `app/web/web_browser.py` | 网页签 at the Bridge: what the web page needs of the 常驻浏览器 to show a topic's page and let the owner drive it, in … |
| `app/web/web_collect.py` | 网页工作台同步的收集: `Collector` reads the records of the owner's chat and makes the items (topics, turns, questions … |
| `app/web/web_files.py` | 网页上传的附件 (docs/web.md |
| `app/web/web_im_assist.py` | 网页聊天区的只读 AI 辅助: a summary of a stretch of a group chat or a thread, or a draft of the owner's reply, from the … |
| `app/web/web_images.py` | The images of a turn on the web page |
| `app/web/web_launch.py` | 网页开新话题 (docs/web.md |
| `app/web/web_login.py` | 网页登录确认: the page's `login` operation becomes a card in the owner's private chat, and the owner's click on it … |
| `app/web/web_memory.py` | The web page's memory |
| `app/web/web_ops.py` | 网页上发来的操作怎么执行: `Ops.run` does one operation of the page's outbox as the owner's own and says (state, message) … |
| `app/web/web_pairing.py` | 网页工作台同步里不碰 Collector 缓存的那部分 |
| `app/web/web_panels.py` | 网页设置页的设备和代答两页 (docs/web.md |
| `app/web/web_plugin_images.py` | Chat plugins' pictures on the web page by what they are |
| `app/web/web_plugins.py` | Web workbench Plugin Center controller |
| `app/web/web_push_client.py` | 网页工作台同步的客户端: the page's /openapi over HTTP (`Client`, `WebError`) |
| `app/web/web_quota.py` | 账号与额度 on the web page |
| `app/web/web_room.py` | What the web page's room needs beside the butler's and the leads' turns |
| `app/web/web_rules.py` | The rules of 配置 on the web page's 设置 |
| `app/web/web_said.py` | Who said a topic's owner line and the words the web page shows for it |
| `app/web/web_session.py` | 会话状态 on the web page |
| `app/web/web_settings.py` | 网页工作台的设置页 (docs/web.md |
| `app/web/web_switch.py` | 网页换配置 (docs/web.md |
| `app/web/web_sync.py` | 网页工作台同步: pushes the state of the owner's projects, topics, turns and questions to the web page (网页应用) and … |
| `app/web/web_turns.py` | What a turn tells the web page beside its words (docs/web.md |

### cards

| 文件 | 管什么 |
| --- | --- |
| `cards/answer_card.py` | What follows a finished turn's answer on its answer card in the topic and on its relay at the private chat's … |
| `cards/app_setup.py` | The 飞书应用待补 card: what the app lacks, then the run's steps, then what it added |
| `cards/artifact_panels.py` | The 产物 panels of a task card: Drive links and uploading state, and the older per-file send buttons |
| `cards/batch_switch.py` | The 批量换配置 card: the topics the butler or a project's lead would switch to another Harness, model or budget … |
| `cards/board.py` | The bot menu's 看板: what is going on in the owner's private chat now, in the 夜航 look |
| `cards/card_cost.py` | What a card costs CardKit, which refuses one over its size (code 200860) |
| `cards/cardkit_actions.py` | What a CardKit write says, as plain JSON |
| `cards/collab_card.py` | The 协作卡: one card in the integrator's thread that says how a collaboration stands, drawn whole from … |
| `cards/digest.py` | The digest card: sent at the times the deployer set, at the top level of the owner's private chat |
| `cards/directory.py` | The directory browser card |
| `cards/dispatch_card.py` | The 派发卡 (app/project/dispatch_cards.py |
| `cards/elements.py` | Schema 2.0 card skeletons and the buttons several cards share |
| `cards/facts.py` | A turn's figures from its process snapshot, worked out in one place for the task card's tiles and the answer … |
| `cards/first_import.py` | The 首次导入 card: what the import already took on its own (本机历史检索、常用路径) and what one click adds (没做完的事, 专项 … |
| `cards/held_note.py` | A held note's card: a message sent while the topic's questions wait, saved to go with the answer |
| `cards/launch_config.py` | The launch card: its form and the model-scoped reasoning choices on it, and the settings list it shares with … |
| `cards/launch_receipt.py` | The card a submitted launch form becomes: its immutable topic configuration |
| `cards/node_cards.py` | The cards of nodes: an alert (testbox 内存紧张, what was seen, since when, who used the most memory |
| `cards/overview.py` | The 手上的事 card, pinned in the owner's private chat with the bot and redrawn whole as its tasks change, in the … |
| `cards/owner_send.py` | The 代发草稿 card: a message a topic drafted for the owner to send as themselves |
| `cards/pages.py` | A card's text too large for one card message, over as many cards as it takes, each in the look of the card it … |
| `cards/project_card.py` | The 专项卡 (app/project/project_cards.py |
| `cards/project_proposal.py` | 整理专项's cards: the proposal card (建个专项？), its rename form, the 整理专项 card of a scheduled or asked-for 整理, and … |
| `cards/project_slash.py` | Feishu cards for slash-command direct access to project leads |
| `cards/proxy_panel.py` | The 代答 card, the bot menu's 代答 panel: on or off and the group in its title bar |
| `cards/proxy_resend.py` | The 重新发送 card: in a contact's 代答 topic, a reply that never went out (Enter never pressed, every try), with … |
| `cards/question_cards.py` | The question form, its standalone card, the feedback card and the answer notices |
| `cards/quick_ask.py` | 忙时快问's card: the read-only look's answer in the topic's thread, under the owner's question, saying it is a … |
| `cards/recovery.py` | The buttons that rerun a stopped task, and the card of one whose task card cannot take them any more … |
| `cards/relay_card.py` | The card a topic turn's outcome takes back to the butler's top level |
| `cards/review.py` | Shared history and chat-card rendering helpers |
| `cards/rewind.py` | The ↩️ 回退 button and card |
| `cards/rich_body.py` | A reply's 富文本块 as card elements |
| `cards/settings_rows.py` | The rows of 配置 on the web page's 设置 |
| `cards/source_note.py` | The line a topic's thread gets when the owner recalled the message it was opened or handed work from |
| `cards/status_card.py` | The topic's status card |
| `cards/steer_form.py` | The 补充 form, what stands in for it once it can send nothing, and the task card's 最新补充 line |
| `cards/steer_receipts.py` | The receipt card of a supplement sent into a running task |
| `cards/streaming.py` | The streaming task card: the whole card built from a job (build_stream_card), its title row, buttons and body |
| `cards/switch_form.py` | The 🔁 换配置 card |
| `cards/system_alert.py` | The alert a plugin's background monitor sends the owner |
| `cards/task_figures.py` | The task card's figures: the tiles (开始 or 用时, token, 速度, 上下文 |
| `cards/task_status.py` | The task card's status line |
| `cards/topic_actions.py` | Buttons that act on a whole topic: 换配置 and 回退 |
| `cards/topic_card.py` | The topic card (话题卡): the root message of a topic the butler opens |
| `cards/topic_promote.py` | 转成专项提醒's card: an ordinary topic that grew big or into several lines is offered, once, in its own thread, to … |
| `cards/trace.py` | Text helpers the process panel is drawn with |
| `cards/trace_updates.py` | Keep the process panel mounted while its content changes |
| `cards/trace_view.py` | Feishu rendering from an isolated execution snapshot |
| `cards/ui.py` | The shared parts of the 夜航 look as schema 2.0 card elements |
| `cards/ui_card.py` | A ui block as card elements at its inputs' values |
| `cards/web_links.py` | The web page's addresses the cards link to, and the button that opens one |
| `cards/web_login.py` | The 网页登录确认 card: a browser asks to sign in to the 网页工作台 and the owner says 允许 or 不是我 in the private chat |
| `cards/weekly_usage.py` | The 本周用量 card, the bot menu's 用量 panel, in the 夜航 look: the window in its title bar |
| `cards/welcome.py` | The welcome card in the 夜航 look: what this machine has, how a message is answered, three examples |
| `cards/workspace_manager.py` | What is left of the retired 工作区 card, which no entry sends any more |

### core

| 文件 | 管什么 |
| --- | --- |
| `core/acp_agents.py` | ACP agents of harnesses.json (`acp_agents`): the programs the ACP Harness drives, each a provider of it |
| `core/agent_command.py` | 直答话题: `/agent <要做的事>` opens a topic that answers with its final words alone, the switch, the command's words … |
| `core/agent_history.py` | The owner's own Claude Code and Codex sessions on this machine, read for 首次导入 and the history index |
| `core/agy_home.py` | A HOME of its own for one Antigravity (`agy`) run that must leave nothing behind |
| `core/agy_tools.py` | Active alert store for Antigravity turns whose core Bridge MCP tools were dropped by budget trimming |
| `core/app_manifest.py` | What the Feishu app behind a Bridge must have, and what its online version lacks |
| `core/ask_kinds.py` | 照常要问用户的五类事 (部署、删除、花钱、对外发送、占机器) in one place |
| `core/assist.py` | 辅助模型: what the background model calls (分流, 整理专项, 看看, 记忆) share across processes, in … |
| `core/attachments.py` | Image attachments a Harness hands its model itself (Claude Code's stream-json input), and the files a … |
| `core/avatars.py` | The avatars of the private chat's cards: which picture a speaker has, and the image keys Feishu gave them |
| `core/background.py` | The work a task runner finishes before it exits |
| `core/backup.py` | The daily backup of a state directory |
| `core/bg.py` | 长命令 (covey bg): data contract, safe file readers, process-group verification and per-topic records |
| `core/bg_cli.py` | `covey bg`: start, list, stop and watch local 长命令 from inside a topic turn |
| `core/board_read.py` | What the owner's private chat's topics are doing, as the records say it |
| `core/browser_client.py` | Where the 常驻浏览器 lives and the client of its socket |
| `core/browser_drive.py` | Who may drive one page of the 常驻浏览器: nobody, the topic's Harness or the owner, one at a time |
| `core/browser_env.py` | Where the headless browser lives and how it starts, and which interpreter has Playwright (`playwright_python`) |
| `core/browser_mcp.py` | A topic's browser tools |
| `core/budgets.py` | 思考预算登记处：一个模型有哪些思考预算档位、没人选过时用哪档、存下的档位它没有时实际跑哪档，只在这里定。 |
| `core/butler.py` | The butler (管家): the owner's private chat with the bot, at its top level, talks to one long-lived Claude Code … |
| `core/butler_mcp.py` | The MCP server in the butler's session, run as bin/covey_butler_mcp.py by the Claude Code of a butler job |
| `core/butler_opened.py` | The butler's requests that opened, forked or handed on to a topic |
| `core/butler_requests.py` | The butler's tool channel |
| `core/butler_settings.py` | The butler's settings: <state>/main-thread.json |
| `core/butler_tool_specs.py` | The Bridge tools the butler's session gets |
| `core/butler_tracks.py` | 多路并行: the butler's family of topics, one per track (路) |
| `core/by_line.py` | Who did it and when, the grey line a group's card writes under its result |
| `core/card_limits.py` | What one Feishu card may hold, measured the same way wherever it is drawn or sent |
| `core/card_sequence.py` | One rule for the sequence of every CardKit write to an existing card |
| `core/channel_ids.py` | Cross-channel entity IDs: legacy prefix-free Feishu IDs and colon-free external namespaces |
| `core/channels.py` | Channel-agnostic contracts, optional traits, fence-safe text splitting, Markdown cleaning, and option matching |
| `core/checkpoint.py` | Durable task checkpoints written by the agent and read by the bridge, and the artifacts a task lists in one |
| `core/claude_retention.py` | How long Claude Code keeps its session transcripts, read from its settings (never changed here) |
| `core/collab.py` | 多参与者协作的契约: who owns the delivery of what the owner said (`route`), the states of a collaboration and of each … |
| `core/collab_records.py` | 协作记录: one file a collaboration, <state>/collab/<id>.json, written by the Bridge alone, under its lock and … |
| `core/completion.py` | One post-root deadline, independent of model-request retry policy |
| `core/context_breakdown.py` | Estimate how a session's active context window breaks down across tool output, chat, system/tools, rules and … |
| `core/criteria.py` | A topic's completion criteria (完成标准) |
| `core/defaults.py` | Product defaults, separate from provider-native default metadata |
| `core/deliveries.py` | Supplements sent into a running task: one delivery record each |
| `core/delivery_pipeline.py` | 交付进度: where the changes are between landing on main and being live on this machine's Bridge and web page, and … |
| `core/device_access.py` | The device channel (设备通道): what a topic's Harness does from the home on a device of devices.json, in one place |
| `core/device_cli.py` | `covey device`: the command every Harness runs from its shell to use a device |
| `core/device_link.py` | DeviceProcess: a Harness process that runs on a device, dressed as the `subprocess.Popen` the backends use |
| `core/device_native.py` | Codex 原生快路 (F2b): a Codex topic's commands, patches and images run on a writable device of devices.json by … |
| `core/device_probe.py` | A device's self-check |
| `core/device_reap.py` | What a device may still hold of a task the hub has given up on |
| `core/device_shim.py` | The device-side program the hub pushes over ssh: it supervises Harness tasks and serves files, stdlib only |
| `core/device_tools.py` | The device channel's reading tools for a turn whose shell cannot run `covey device` (外壳 B) |
| `core/device_transport.py` | The hub's side of the device shim's wire protocol |
| `core/devices.py` | Devices: other machines (Linux over ssh) a topic can work on instead of this one |
| `core/diff.py` | Per-job workspace diff capture for shared Harness bridge jobs |
| `core/dispatch_records.py` | The records of the 派发卡 |
| `core/dropped_config.py` | What a deployment configured that this release no longer uses (T786 |
| `core/env.py` | Environment variable names: `COVEY_<X>` is the name, `LARK_BRIDGE_<X>` the old one that still works |
| `core/extensions.py` | Optional extension packages: which are enabled, where they are found, the data and features they add |
| `core/fact_check.py` | A turn's reply looked at against what is there, without a model (实查观测) |
| `core/failure.py` | Why a turn did not succeed and what can be done next, in plain words |
| `core/failure_rules.py` | What a failure's words, or the structured code it came with, mean in Covey's failure codes or in a reason of … |
| `core/figure.py` | `covey figure`: `guide` prints how a figure is drawn and put in a reply |
| `core/figure_native.py` | Structured native figure specs (flow, chart, table) for `covey figure` |
| `core/figure_shot.py` | The screenshots of `covey figure render`, run alone by the interpreter that has Playwright with `-I` |
| `core/file_cache.py` | The Bridge's copy of the small files its web page and boards look at on every pass (the page's config … |
| `core/file_lock.py` | Explicit host-local lock files |
| `core/first_import.py` | 首次导入, its first part (no model, nothing sent to Feishu) |
| `core/gates.py` | What a topic may do on its Harness |
| `core/gateways.py` | 模型网关的配置：一个网关是按协议面描述的 HTTP 模型上游（OpenAI Responses / Anthropic Messages / Gemini GenAI），可以有多个。 |
| `core/git_guard.py` | 仓库出口检查's commit guard |
| `core/glossary_words.py` | The retired words of docs/glossary.md (名词 · 不再用) as one pattern, read from the glossary itself |
| `core/groups.py` | The group records: one per group, `<state>/groups/<sha256(chat_id)>.json`, with `chat_id`, `active` … |
| `core/harness.py` | Harness adapter contracts for the Feishu bridge |
| `core/harness_probe.py` | Harness 能不能真的调通：跑一次最便宜的真实调用（claude -p、codex exec、agy -p），把失败分成几类。 |
| `core/history_index.py` | 本机历史检索: an index of the owner's own Claude Code and Codex sessions, made by 首次导入 and kept up by `build` … |
| `core/history_storage.py` | A topic's history: appending a turn's rows (append_history), reading the latest ones and rounds … |
| `core/home.py` | The deployment's home (主目录): where every topic starts, and where its outputs go |
| `core/home_files.py` | The home's files as the web page reads and writes them (data contract v52) |
| `core/home_search.py` | The home-search rule |
| `core/home_switch.py` | The record of a change of home (DESIGN 6.4): <state>/home-switch.json, one file, the latest change only |
| `core/http_upstream.py` | Requests a local relay or gateway sends on to its upstream, and the answer it passes back |
| `core/ignored_env.py` | Backend parameters the environment no longer sets, and the two whose old values a service must not keep |
| `core/import_candidates.py` | 首次导入's second part, its rules only (no model) |
| `core/inbound_ledger.py` | 用户消息的去向: where each message the owner sent went, as one read |
| `core/job_archive.py` | 按月归档 (COVEY_ARCHIVE_DAYS, off unset) |
| `core/jobs.py` | Shared durable job-state helpers for the Feishu bridge scripts |
| `core/knowledge.py` | 知识条目: short entries the owner asked to be remembered ("记一下"), kept in one place so every Harness reads them … |
| `core/limit_reset.py` | When a model limit resets, and what a passing server fault looks like, read off Claude Code's own output … |
| `core/limits.py` | Shared business and tool limits: single source of truth for lengths, counts, and sizing rules |
| `core/listen.py` | Where a local server listens (`parse_bind`: `[::]:10601`, `0.0.0.0:10601` or a bare port, meaning `[::]` |
| `core/live_book.py` | The Bridge's copy of running tasks' traces and checkpoints, as the 本机实时通道 brings them |
| `core/live_channel.py` | The 本机实时通道: what a task runner writes reaches the Bridge's memory as it is written, over a Unix datagram … |
| `core/lock_root.py` | The lock directory a process takes from the service manifests, so that it locks where the services do |
| `core/locks.py` | Resource-scoped locks |
| `core/logs.py` | Logs of a state directory |
| `core/longtask.py` | Long-task status: the thread that watches a running turn (TaskMonitor) |
| `core/look.py` | How a state looks on all three surfaces: the chat's cards, the bot menu's panels and the web page |
| `core/loop_guard.py` | Single-turn runaway loop guard across Harnesses |
| `core/loops.py` | The Bridge's background threads |
| `core/maintenance.py` | Daily maintenance of a state directory: a verifiable backup, archival and bounded storage |
| `core/maintenance_report.py` | How maintenance's --dry-run words what it would do |
| `core/maintenance_rules.py` | The rules of daily maintenance |
| `core/mcp_stdio.py` | A stdio MCP server's JSON-RPC 2.0 frame, shared by the Bridge's MCP servers |
| `core/memory.py` | The one read port of the owner's memory |
| `core/memory_gate.py` | The write gate of a memory entry: what is refused or rewritten, what is only flagged |
| `core/memory_rank.py` | How relevant and how useful a memory entry is: absolute similarity, the scope weights and one ranking |
| `core/memory_rev.py` | The memory's one change sentinel, `<state>/memory/.rev` |
| `core/memory_review.py` | The one review queue of the memory: what someone other than the owner proposes waits here |
| `core/memory_search.py` | 查记忆: every entry of the memory store looked up by its words, ranked the one way the turn's block, the tools … |
| `core/memory_usage.py` | Which memory lines the turns used and carried, so what is never of use goes first and in time out of the way |
| `core/memory_words.py` | What the owner reads where a reply names a memory short code: the entry's title, never the code |
| `core/memstore.py` | The one memory store: every entry, whatever file holds it, as one `Entry` with a short code |
| `core/menu_choice.py` | A model menu's entries and the choices on them |
| `core/message_ref.py` | Authoritative Feishu message ID checks and synthetic ID unwrapping |
| `core/metrics.py` | Content-free job timings |
| `core/migrate.py` | One-time migrations of old records, so the code that reads records needs no compat branch for them |
| `core/model_names.py` | How model ids read: a readable name from an id, the budget a preset id ends with and where a budget ranks |
| `core/model_policy.py` | Bounded model safety metadata and user-facing stop reasons |
| `core/model_settings.py` | Persisted model defaults with per-job configuration snapshots |
| `core/night_auto_advance.py` | 夜间自动推进: a topic's question card nobody answers goes on with its recommended options once the owner's wait is … |
| `core/node_agent.py` | The Node: the program that stays on a device (and on the hub itself) and keeps one connection to its hub |
| `core/node_rules.py` | The rules that turn a node's samples into alerts, as pure functions |
| `core/nodes.py` | Nodes (节点): the machines that keep a connection to this hub, the hub itself included, and what they report |
| `core/notes.py` | Local Markdown note storage for topics and projects (zero network calls) |
| `core/one_shot.py` | One question to a Harness CLI and nothing else |
| `core/owner_identity.py` | Logical owner identity and primary space, backwards-compatible with legacy Feishu files |
| `core/owner_ledger.py` | 等用户的账: what waits for the owner in a chat, one entry a thing with the card it is opened on, and the record of … |
| `core/owner_send.py` | 代发 records: a message a topic drafted for the owner to send as themselves, sent only once the owner confirmed … |
| `core/path_ledger.py` | The paths the topics came across that the repo map does not list |
| `core/path_memory.py` | 常用路径进记忆: what the owner asks to remember of a path, a path's one-line 用途 from its own guide, and 整理记忆's part |
| `core/path_probe.py` | What a path is, looked at with a bound on each look |
| `core/paths.py` | Resolve service storage independently of the execution workspace |
| `core/placement.py` | Where a turn's words go in the private chat: one table, the layout by the role |
| `core/plugin_cache.py` | What the hot paths build from the plugin files, kept in memory and built again only when those files change |
| `core/plugin_catalog.py` | Unified read-only plugin catalog projecting new plugins and legacy `core_hook` extensions |
| `core/plugin_gateways.py` | Model gateways that enabled plugins contribute (`contributes.model_gateways`), read from the plugin files |
| `core/plugin_inject.py` | Pure-stdlib per-turn static plugin skill and stdio MCP injector with multi-Harness budget guards |
| `core/plugin_logs.py` | Per-plugin 2000-line memory ring logs with dual-layer redaction and rotating `0o600` disk storage |
| `core/plugin_manifest.py` | Parse and validate `covey-plugin.json` v1 manifests, capability slots, SemVer ranges and permissions digests |
| `core/plugin_market.py` | Dual static plugin markets (`covey-plugins.json`), SHA-256 verification, two-step install, rollback and … |
| `core/plugin_media.py` | Reading a picture or file a plugin saved in its own data directory (the im_chat `im.media` answer), without … |
| `core/plugin_ops.py` | Persisted async operation ledger with startup reconciliation |
| `core/plugin_presets.py` | Static one-click plugin preset manifests (`covey-preset.json` v1), validation and idempotent planning |
| `core/plugin_rpc.py` | Bidirectional NDJSON JSON-RPC 2.0 transport for isolated plugin subprocesses |
| `core/plugin_schema.py` | Restricted JSON Schema subset for plugin configuration forms, value validation and upgrade checks |
| `core/plugin_secrets.py` | Sealed credential storage for plugins and shared account connections |
| `core/plugin_store.py` | Plugin storage layout and locked state records under `<COVEY_DATA_HOME>/plugins/` and `<state_dir>/plugins/` |
| `core/policy_feed.py` | Validate metadata-only policy observations and bind them to a single task interval |
| `core/policy_process.py` | Stop one identity-checked task tree, including children with their own sessions |
| `core/principles.py` | The owner's principles |
| `core/privacy_rules.py` | Generic privacy scanning rules shared by `scripts/privacy_check.py` and `covey plugins validate` |
| `core/private_home.py` | A HOME of its own for a CLI's run (a whole HOME, or a Harness's directory like CODEX_HOME) |
| `core/process.py` | Which processes belong to whom |
| `core/process_env.py` | Environment for backend child processes, and on/off switches read from the environment |
| `core/procfs.py` | A process's /proc/<pid>/stat, whether it waits in a read of a terminal, and this boot's id, read one way for … |
| `core/progress.py` | A running turn's progress worked out in one place (`progress`), for every reader that says how a turn is going |
| `core/project_actions.py` | 动作: the few things a project's goal is split into, each with its items of the 目标检查表 and the topics that work … |
| `core/project_checklist.py` | 目标检查表: a project's done-when as a few items its lead keeps, and the 协作 gaps it has not dealt with yet, as … |
| `core/project_gates.py` | 专项问题分流的硬闸（docs/projects.md 专项的问题分流）: the words that keep a project's topic's question from the lead |
| `core/project_library.py` | The library of a project |
| `core/project_memory.py` | The memory of a project |
| `core/project_proposals.py` | 整理专项's records and switches: what was proposed, what the owner decided and what 整理专项 must not do again |
| `core/project_slash.py` | Feishu slash shortcuts to reach project leads directly |
| `core/projects.py` | 专项: a long job the butler hands to one lead topic (the 负责人) that dispatches and follows several member topics |
| `core/protocol.py` | Versioned public Harness events |
| `core/providers.py` | Where a Harness's models come from, in one table |
| `core/proxy.py` | Proxy replies (代答): the owner's whitelist of chats and each batch of their messages taken in |
| `core/qr.py` | 二维码：把一段文字（链接）编成 QR，给 ./install 在终端里画、存 PNG（service/installer.py）。 编码用的是 Project Nayuki 的 QR Code generator … |
| `core/qrcodegen.py` |  |
| `core/question_gate.py` | Whether a question card goes back to the model once before the owner sees it (问题卡退回) |
| `core/quick_ask.py` | 忙时快问: whether the owner's message in a topic's thread, sent while the topic runs a long turn, only asks how … |
| `core/quiet_hours.py` | The quiet hours at night, when a message that can wait is held until they are over |
| `core/quota.py` | 额度快照: every quota source (agy's accounts, the gateway Claude Code signs in to, a command or an address the … |
| `core/quota_hold.py` | A model gateway's spent daily quota, held until it resets so that new requests on it fail here at once |
| `core/quota_sources.py` | 额度来源: who gives the snapshots core/quota.py keeps, and reading one |
| `core/recovery.py` | What a failed, interrupted or stopped task's record allows next, decided in one place |
| `core/reply_check.py` | Deterministic readability triage, jargon/calque guards, report density checks, and fact preservation … |
| `core/reply_state.py` | The verified reply and the outcome of one turn of Codex or dsh |
| `core/repo_check.py` | 仓库出口检查: what a turn wrote into repositories that are not Covey's own, read for Covey's inside words |
| `core/repo_words.py` | Covey's inside words in what is written into a repository: the patterns 仓库出口检查 and its commit guard share |
| `core/repomap.py` | The repo map: the git repositories and plain directories this deployment works in, on this machine or on a … |
| `core/result.py` | Validated root reply identity, separate from execution and continuation rights |
| `core/result_row.py` | A Claude Code result row read alone: what failed and what it said (`result_failure`, `claude_words`) |
| `core/revisit_checks.py` | 条件回看: a revisit that also names a check, one command the Bridge runs every few minutes on its own, no model … |
| `core/revisits.py` | 到点回来看: a topic ends its turn with `revisit` in its checkpoint (when, and what to look at) and the Bridge … |
| `core/rich_md.py` | 富文本块: the few kinds of block a reply's Markdown may hold beyond CommonMark and GFM, told apart line by line … |
| `core/role_rules.py` | What the owner adds to a role's rules (我的追加) |
| `core/roster.py` | The Harness backends the unified bot routes, in one table |
| `core/run_dir.py` | The run directory of a job handed to a task runner, `<state>/runs/<job>/` |
| `core/same_account.py` | Which providers of a Harness are one account (T786 |
| `core/saved_results.py` | Private saved replies |
| `core/scheduler.py` | Bounded concurrency across topics |
| `core/scheduler_failover.py` | Runtime failover state and multi-subpool matching for scheduler roles (butler and project leads) |
| `core/schedules.py` | 周期任务 (COVEY_SCHEDULES, on unless 0 |
| `core/serving.py` | The thread a local HTTP server serves on |
| `core/session_guard.py` | Block only the affected native identity |
| `core/session_state.py` | A topic's native session id in its state file, read (read_session_id) and replaced only from the revision it … |
| `core/source_book.py` | The owner's messages the Bridge still acts on, kept so a recall or an edit of one is noticed |
| `core/spaces.py` | Spaces: the chats the Bridge works in, and what each is for |
| `core/stale.py` | Which waiting jobs and pending questions waited too long (`stale_records`), and the notes they are closed with |
| `core/state.py` | Shared local state and workspace helpers for Feishu bridge scripts |
| `core/status_line.py` | The task card's status line as pure functions of what one TaskMonitor tick saw |
| `core/statuses.py` | The status machines of the records |
| `core/stdio_process.py` | A Harness's process on pipes (StdioProcess) and JSON-RPC over its stdin and stdout (JsonRpcProcess), for the … |
| `core/steer.py` | What became of a supplement sent into a running task, and which are urgent |
| `core/steps.py` | The steps an adapter publishes as `tool` events (a tool call, a command, a compaction) and the words a model … |
| `core/storage_watch.py` | What this process saw of its disk going wrong, kept in memory for the health snapshot, the diagnostics and … |
| `core/store.py` | Indexed JSON records with legacy-compatible reads and isolated invalid files |
| `core/switches.py` | Deployment settings shown in diagnostics and retired/redundant manifest keys for `covey_service.py prune-env` |
| `core/task_processes.py` | What a task's commands leave running once its Harness has closed, found by the marker its runner puts in its … |
| `core/text.py` | Text shown on a card from what a task or a tool said: secrets hidden, bounded, escaped |
| `core/timing.py` | Millisecond timing of the live flows |
| `core/tokens.py` | The web workbench's design tokens: every colour, scale and motion value of its stylesheets, in one table |
| `core/toml_compat.py` | A TOML reader for Python 3.10, which has no tomllib |
| `core/tool_limits_map.py` | A turn's tool limit and what each one holds it to, in one table for every backend |
| `core/topic_first.py` | 话题优先 (COVEY_TOPIC_FIRST, on unset |
| `core/topic_gist.py` | 话题要点: a few lines each topic keeps of what it is about at heart, written by the topic's own model at the end … |
| `core/topic_memory.py` | The memory of one topic |
| `core/topic_pins.py` | The topics the owner pinned (置顶) on the web workbench, top of its sidebar |
| `core/topic_repos.py` | The repositories a topic uses (`topic.json` `repos`), the repository of a path, and a task's requests to use … |
| `core/topic_seen.py` | When the owner last saw each topic |
| `core/topic_wake.py` | Shared topic eligibility gate for 条件回看 and 长命令 (covey bg) |
| `core/topics.py` | Durable, chat-scoped Feishu topic -> Harness session bindings, and the readers and writers of a topic's … |
| `core/trace.py` | A turn's execution trace as data (ToolTrace) |
| `core/trace_store.py` | Process records on disk: one append-only file per task, outside the job record |
| `core/track_ledger.py` | The family ledger of 多路并行: what the butler's other tracks answered, for the butler's next turn to read |
| `core/track_route.py` | Where a new butler message goes when the family already has live tasks: the rule layer of the message router |
| `core/triage.py` | 问题分流的记录和开关: what a question record says about being held for a project's lead, and the switch |
| `core/ttft.py` | Numeric first-output timing |
| `core/turn_outcome.py` | How a turn that a Harness ran in a process of its own ends, the same for every backend (agy, dsh, ACP, Codex) |
| `core/turn_source.py` | 轮次来源: what started a turn, as a field only the Bridge writes, so no reader guesses it from a message id or a … |
| `core/turn_words.py` | The words the cards, the pinned board and the butler say about a turn and a topic, in one place |
| `core/ui_command.py` | `covey ui`: `guide` prints how a ui block is written |
| `core/ui_samples.py` | 样张: a checkpoint question's option may carry `sample`, the absolute path of a JSON file with a card (schema … |
| `core/ui_spec.py` | 智能 UI 的 ui 块: a reply's ui fenced block is a JSON tree of components, checked here once (`parse` |
| `core/updates.py` | Per-task coalesced UI updates, isolated from backend event handling |
| `core/upgrader.py` | Where a bot's upgrader is |
| `core/usage.py` | Numeric-only output throughput |
| `core/versions.py` | Semantic release versions, git tag resolution and release notes parsing |
| `core/waiting.py` | Unified pure read model for topic waiting and blocking state (`waiting_on`) |
| `core/web_backup.py` | 自托管网页的数据库备份与恢复: the page's own PGlite database in the daily backup and back out of it |
| `core/web_profile.py` | 代答's Feishu web login (its browser profile) |
| `core/web_sync.py` | 网页工作台同步的数据: the config, the four kinds of items pushed to the web page, the ledger of the operations fetched … |
| `core/welcome.py` | The welcome card's record and a new deployment's first answer, as the Bridge and ./install read them |
| `core/workspaces.py` | Local allowlist and immutable topic workspace bindings |

### feishu

| 文件 | 管什么 |
| --- | --- |
| `feishu/app_config.py` | The app's online configuration, read as the bot through Feishu's official API (no login) |
| `feishu/app_console.py` | The Feishu developer console, driven by a headless Chromium logged in as the owner |
| `feishu/avatars.py` | The image key of an avatar |
| `feishu/cardkit.py` | Shared CardKit API helpers for Feishu bridge scripts |
| `feishu/connections.py` | Linux event-bus transport watchdog, independent of user message activity |
| `feishu/delivery.py` | Shared Feishu message delivery helpers for bridge scripts |
| `feishu/docs.py` | User-mode Feishu cloud document wrapper via `lark-cli --as user` |
| `feishu/drive.py` | The bot's cloud space (Drive) through lark-cli: one call, one upload, and a file uploaded for a chat message |
| `feishu/event_spool.py` | Events the SDK connection took in, kept in the state directory until they are handled, so a stop, a restart … |
| `feishu/events.py` | Shared Lark event consumer helpers for Feishu bridge scripts |
| `feishu/forward.py` | The model text of a quoted message (render_replied_message_context) and of a merged forward, nested forwards … |
| `feishu/install_browser.py` | ./install 用的浏览器会话：一个无头 Chromium 扫一次码，从头到尾替用户点完建应用、授权和开发者后台补配置。 在装了 Playwright 的 Python … |
| `feishu/media.py` | A received Feishu message as the text its model is sent (enrich_incoming_event) |
| `feishu/mentions.py` | Mentions in a Feishu message |
| `feishu/message_parts.py` | The content of a Feishu message as lark-cli and the message API give it |
| `feishu/message_read.py` | Reading from Feishu through lark-cli |
| `feishu/message_request.py` | The argv of the bot's `im +messages-send` / `+messages-reply` (message_argv), and the request lark-cli makes … |
| `feishu/messenger.py` | The Bridge's outbound Feishu boundary: text messages, card messages, published cards and CardKit writes |
| `feishu/outgoing_images.py` | The local images an answer's Markdown links to, uploaded to Feishu and linked by their image key instead … |
| `feishu/sdk.py` | Opt-in long-lived bot SDK for CardKit writes and message sends and reads |
| `feishu/slash_commands.py` | The bot's Feishu slash commands, synced as the bot through the official API (no browser) |
| `feishu/transport.py` | Structured delivery failures and durable, bounded idempotent CLI writes |
| `feishu/web_client.py` | Feishu web, driven by a headless Chromium logged in as the owner, for the acceptance page of the browser … |
| `feishu/web_service.py` | Feishu web's browser service, for the acceptance page alone |
| `feishu/ws_intake.py` | The bot's four events over one lark_oapi WebSocket instead of four lark-cli consumers |

### service

| 文件 | 管什么 |
| --- | --- |
| `service/app_check.py` | The Feishu app check and the console run from a terminal, for the install and deploy scripts and by hand |
| `service/boot.py` | Small standalone boot watchdog |
| `service/browser_host.py` | The 常驻浏览器: one long-lived process the Manager keeps running, run as bin/covey_browser.py serve --home <data … |
| `service/browser_live.py` | 直连实时通道 of the 常驻浏览器: a WebSocket server on 127.0.0.1 alone, inside the service's process, that a 网页签 reaches … |
| `service/browser_setup.py` | ./install 准备无头浏览器的全部细节（service/installer.py 调用）：用机器上已有的 Chrome/Chromium，没有就下载 Playwright 的 … |
| `service/device_check.py` | Check the devices of devices.json from the command line |
| `service/doctor.py` | Read-only layered diagnostics |
| `service/doctor_baseline.py` | What the doctor checks of how a machine's deployments are set up, beside each service's own health |
| `service/doctor_words.py` | The doctor's report said in plain Chinese for a person at a terminal, with the next step |
| `service/down_notice.py` | The Manager tells the owner when his bot is down |
| `service/install.py` | Install an explicit boot registration without changing platform init files |
| `service/install_probe.py` | ./install 对 Harness 做的一次真实探测：薄适配层，判断本身在 core/harness_probe.py（安装器、doctor、可用性检查共用一份）。 |
| `service/installer.py` | ./install 的安装器本体：一遍跑完，手机扫码，官方斜杠命令自动注册，最后发一句话就有回答（docs/install.md）。 |
| `service/lark_cli_upgrade.py` | The machine's lark-cli brought along when the Bridge is upgraded |
| `service/launchd.py` | macOS 的 launchd 托管：`~/Library/LaunchAgents/<label>.plist` 让 Manager 登录后自动跑、挂了自动拉起。 |
| `service/manager.py` | Persistent single-host service management for all bridge entrypoints |
| `service/memguard.py` | Memory watchdog: stop runaway search tools before they exhaust the machine |
| `service/pairing.py` | Issue a one-time owner pairing code for an explicitly configured bot app |
| `service/personal_extensions.py` | Personal extensions: git checkouts under the data home's `extensions/` that every deploy packs into the … |
| `service/plugin_dev.py` | Developer workflow for Covey v1 plugins |
| `service/plugin_migrate.py` | Detect and archive legacy manual plugin copies and duplicate user-level skills into a reversible backup |
| `service/plugins.py` | Extensions and v1 plugins from the command line |
| `service/web_cli.py` | Terminal CLI for self-hosted web workbench login approval and one-time `/pair` links (`covey web`) |
| `service/web_selfhost.py` | 自托管网页工作台的准备和托管参数: what configuring `COVEY_WEB_SELFHOST_DIR` asks of the Manager (`wanted`, `spec` |
| `service/web_upgrade.py` | The self-hosted web page brought along when scripts/upgrade.sh upgrades the Bridge |

### backends/acp

| 文件 | 管什么 |
| --- | --- |
| `backends/acp/bridge.py` | The ACP Harness: any coding agent that speaks Agent Client Protocol v1 (Cursor CLI, Gemini CLI, Qwen Code … |
| `backends/acp/client.py` | An ACP agent's process and its JSON-RPC over stdio (Connection) |
| `backends/acp/control.py` | The controls of a running ACP turn (AcpControl) |
| `backends/acp/errors.py` | What an ACP agent's failure means in Covey's failure codes |
| `backends/acp/events.py` | ACP `session/update` notifications as public Harness events (AcpEventAdapter) |
| `backends/acp/offer.py` | What an ACP agent offered in `initialize` (Offer), what Covey declares to it (`client_capabilities`), and … |

### backends/agy

| 文件 | 管什么 |
| --- | --- |
| `backends/agy/account_homes.py` | A HOME for one more Google account of Antigravity (`agy`) on this machine, and the terminal command `agy-as` … |
| `backends/agy/accounts.py` | Several Google accounts for Antigravity on this machine |
| `backends/agy/bridge.py` | Antigravity (Google's `agy` CLI): Gemini and the other models of the owner's Google account, headless |
| `backends/agy/budget_hook.py` | agy's PreToolUse command for the butler's tool budget |
| `backends/agy/compaction.py` | Compacting an agy conversation between turns: `/compact` in an agy process of its own |
| `backends/agy/consult_hook.py` | agy's PreToolUse command for a 协作 ask's turn: only agy's built-in tools that read and search (`READ`) run |
| `backends/agy/control.py` | The controls of a running agy turn |
| `backends/agy/custom_agents.py` | Antigravity's custom agents, which agy bills at four times the quota of its default agent since 1.5.17 … |
| `backends/agy/errors.py` | What agy's failures mean in Covey's failure codes (`error_code`, `outcome`), and what a failed turn says of … |
| `backends/agy/events.py` | agy's stream-json rows as public Harness events (AntigravityEventAdapter), and what one agy process printed … |
| `backends/agy/home.py` | agy's private home for one turn that takes the Bridge's tools (`options["mcp_config"]`, the butler's), or the … |
| `backends/agy/input_watch.py` | A command of agy's that waits for keyboard input nobody will type (InputWatch) |
| `backends/agy/judge.py` | One question to Antigravity and nothing else: the background model's questions when they go to Antigravity |
| `backends/agy/models.py` | The launch catalog of `agy models` and enabled extensions' `agy_models` hooks |
| `backends/agy/runtime.py` | One job's turn of agy processes over stream-json (`run_stream`) |
| `backends/agy/sessions.py` | Where Antigravity (agy) keeps its conversations on this machine, as the Bridge's session store … |
| `backends/agy/trajectory.py` | What an Antigravity (agy) conversation did, read from its local database for a 协作 ask |
| `backends/agy/transcript.py` | What the model says while agy holds its stream-json rows back behind a background command, read from the … |
| `backends/agy/words.py` | The words and argv a turn's next agy process goes on with |

### backends/claude

| 文件 | 管什么 |
| --- | --- |
| `backends/claude/argv.py` | How a turn's Claude CLI is started |
| `backends/claude/bridge.py` | The Claude Code Harness: its spec and backend |
| `backends/claude/command_stop.py` | Stopping the shell command a Claude Code turn waits on, so a supplement it was sent is read now |
| `backends/claude/compaction.py` | Compacting a resumed Claude Code session before a turn |
| `backends/claude/completion.py` | Claude result boundaries |
| `backends/claude/control.py` | The control side of a running Claude CLI (ClaudeControl) |
| `backends/claude/events.py` | Claude Code stream-json rows as public Harness events |
| `backends/claude/handoff.py` | A handoff summary from a Claude Code session the topic is leaving |
| `backends/claude/hooks.py` | The SDK hook callbacks a turn's Claude Code is started with (`TurnHooks`) |
| `backends/claude/models.py` | Public model metadata from the Claude initialization response, never account data |
| `backends/claude/policy.py` | Explicit upstream safety signals only |
| `backends/claude/process.py` | The Claude CLI's process and its JSONL transport |
| `backends/claude/rewind.py` | ↩️ 回退 on Claude Code: drop the last turn of a session and put back the files it changed |
| `backends/claude/runtime.py` | One turn of the Claude CLI over its JSONL transport, following the official Agent SDK protocol (run_stream) |
| `backends/claude/sessions.py` | Claude Code session store for the Lark bridge |
| `backends/claude/subagent_report.py` | What each subagent of a Claude turn delivered, from `<session>/subagents/agent-*.jsonl` and its `.meta.json` |
| `backends/claude/subagents.py` | Claude Code's subagents on lighter models than the turn's (main-thread.json `subagents`, under 更多 on the web … |
| `backends/claude/tool_guard.py` | Claude Code's PreToolUse hooks that Covey writes into a turn's --settings (`hooks`), run as … |
| `backends/claude/transcript.py` | One row of a Claude Code session transcript (a JSONL file), read the way every reader of it does |
| `backends/claude/turn_relay.py` | A plugin's turn relay around a Claude Code turn on this machine |
| `backends/claude/upstream.py` | Where a Claude Code turn's requests go, and the parts a loopback relay in front of it is made of |
| `backends/claude/usage.py` | Current-invocation root and subagent usage and arrival-time latency, without model text |

### backends/codex

| 文件 | 管什么 |
| --- | --- |
| `backends/codex/appserver.py` | One Codex turn per task over its App Server (run_appserver) |
| `backends/codex/bridge.py` | The Codex Harness: its spec and backend |
| `backends/codex/consult.py` | A 协作 ask's Codex turn |
| `backends/codex/device_home.py` | The CODEX_HOME of a Codex turn that has a device among its environments |
| `backends/codex/events.py` | Codex App Server items as public Harness events |
| `backends/codex/gateway.py` | A model gateway's OpenAI Responses models inside the regular Codex Harness |
| `backends/codex/handoff.py` | A handoff summary from a Codex thread the topic is leaving, as backends/claude/handoff.py writes Claude Code's |
| `backends/codex/judge.py` | One question to Codex and nothing else: the background model's questions when they go to Codex |
| `backends/codex/rpc.py` | The Codex App Server process and its JSON-RPC over stdio (AppServer) |
| `backends/codex/sessions.py` | Codex rollout session store for the Lark bridge |
| `backends/codex/turn.py` | One Codex turn read to its end (read_turn) |
| `backends/codex/usage.py` | A Codex turn's token counts from the App Server's cumulative counters |
| `backends/codex/workspace_reader.py` | Small read-only MCP server scoped to one task workspace (and the topic's received attachments) |

### backends/dsh

| 文件 | 管什么 |
| --- | --- |
| `backends/dsh/bridge.py` | DeepSeek Harness (dsh): a model gateway's Anthropic Messages models over dsh's headless profile |

### backends/gateway

| 文件 | 管什么 |
| --- | --- |
| `backends/gateway/bridges.py` | Streaming protocol bridges between Gemini v1beta / Anthropic Messages and OpenAI Responses, plus a … |
| `backends/gateway/catalog.py` | A gateway's models on the launch card, and unified per-turn local relays / protocol bridges for all four … |
| `backends/gateway/connection.py` | 模型网关的连接：个人密钥、模型目录、请求头与可选适配器挂接（网关由 core/gateways.py 的配置描述，可以有多个）。 |
| `backends/gateway/relay.py` | A local relay and reusable upstream retry transport in front of a model gateway, so its 429s are ridden out … |

### bin

入口壳，只解析参数后调 `covey` 里的函数：`agy_as.py`、`covey_app_console.py`、`covey_app_setup.py`、`covey_bg.py`、`covey_bridge.py`、`covey_browser.py`、`covey_browser_mcp.py`、`covey_butler_mcp.py`、`covey_device.py`、`covey_devices.py`、`covey_doctor.py`、`covey_feishu_web.py`、`covey_figure.py`、`covey_git_guard.py`、`covey_history.py`、`covey_import.py`、`covey_inbound.py`、`covey_install.py`、`covey_install_browser.py`、`covey_ledger.py`、`covey_maintenance.py`、`covey_memguard.py`、`covey_memory.py`、`covey_pairing.py`、`covey_paths.py`、`covey_plugins.py`、`covey_repo.py`、`covey_runner.py`、`covey_service.py`、`covey_service_install.py`、`covey_tool_guard.py`、`covey_ui.py`、`covey_web.py`、`covey_workspace_reader.py`、`covey_workspaces.py`。
<!-- code-map:end -->

## 最容易改坏的规则

括号里是 `docs/architecture.md` 讲它的那一节，标 `cards.md` 的在 `docs/cards.md`。

1. 持记录锁不发网络请求：锁内存意图（`submitting`），锁外发，不确定转 `uncertain`，从不自动重发（主要记录与锁）。
2. `LOCK` 不跨飞书调用持有，持 `LOCK` 时不能申请 `topic_lock`（两者都在 `core/locks.py`；主要记录与锁）；读 `topic.json`、别名和工作区列表不持 `LOCK`、`_LOCK`，只有写才持（NFS 上一次打开能挂住几分钟）。
3. 已发卡片的 CardKit 写从 `reserve` 取 sequence，不回退不复用；发送都经 `Messenger`，任务卡只由 `Cards` 写（卡片 sequence）。
4. 状态只按 `JOB_TRANSITIONS`、`QUESTION_TRANSITIONS`、`NEXT`（限流自动重试 `auto_retry.py` 的 `AUTO_RETRY_TRANSITIONS`，安全拒绝换模型重试 `policy_retry.py` 的 `POLICY_RETRY_TRANSITIONS`）前进，终态不回退（状态）。
5. 只发经 `verified_reply` 保存并授权的回复；重投只发保存的正文，不跑模型（结果授权与投递）。
6. `RunHandle` 的写不自动重放：`SteerRefused`/`SteerNotReady` 是没发出，其他异常是可能已送达（一次运行）。
7. 后端不导入 `app/`、`feishu/`、`cards/`，也不导入别的后端（`backends/gateway` 除外），`TYPE_CHECKING` 下也不；扩展里隔离解释器导入的 `core/` 模块只用标准库（清单在扩展自己的结构测试里）；`__init__.py` 为空（硬约束）。
8. 新按钮 kind 先进 `ACTIONS`（带认领它的 `handler`），会建任务的设 `bot_only`；任务进程只改本任务的卡和记录（`cards.md` 添加一个卡片按钮）。
9. 表单变化时整卡替换；卡片 JSON 变了（`tests/golden/cards.json` 有 diff）要真实客户端验收（`cards.md` 卡片的客户端限制）。
10. **分层兼容**：
    - **对外与持久契约（必须兼容）**：现网 `harnesses.json` 仍能解析（删功能时保留它写着的选项，如 `--claude-transport stream-json`）；`runs/<任务键>/` 与旧 release 的任务进程双向兼容；旧状态记录可读；已发卡片的按钮 kind 不崩溃、不悄悄开工；旧环境变量 `LARK_BRIDGE_*` 保留。
    - **仓内模块接口（不堆历史包袱）**：内部函数和模块结构按当前设计直接重构，不为了“万一有人调”长期留冗余兼容垫片；确需跨一版过渡的兼容分支必须写明 `# compat: <consumer> until vX.Y` 并在到期后清理。
11. 谁被服务只经 `app/access.py`（`Runtime.access`）：消息 `admit`、点击 `allows`、使用者专属 `is_owner`（菜单点击也用它），别处不比较 open_id（代答用 `owner_user_id` 认用户自己发的消息，不算）；群里的查询不在记录锁内（谁被服务）。

## 写代码的品味

改代码和合入前同时守住下面 8 条（增量脚本 `scripts/code_taste_check.py` 会在交卷时检查）：

1. **外边界一次校验，内部信任契约**：在入口（配置、IPC、事件、JSON 解析）把字段与类型整理成明确结构，内部函数不再叠满屏 `.get()` 瀑布或无依据的多别名 `or` 回退（环境变量入口的双名兼容除外）。
2. **不拆单调用短助手**：1–3 行且全文件只调用一次的逻辑直接内联，不为“看起来整洁”拆成满屏私有 `_helper`。
3. **不静默吞错**：内部链路不写无日志的 `except Exception: return None`；外边界做故障隔离时，必须记日志或返回明确错误。
4. **类型与不可变结构清楚**：优先用 `dataclass(frozen=True)` 和明确类型表达数据契约；不可变数据类不带可变 `list`/`dict` 默认字段。
5. **生产代码不藏测试钩子**：不为单测往业务类构造函数硬塞 `sleep`/`clock` 等可选 `Callable` 参数，也不在主路径里用 `isinstance` 识别测试替身；测试通过 `mock.patch` 注入。
6. **截断与丢弃必须显式标出**：列表、日志、文本切片截断时补省略号或剩余条数，不静默截尾。
7. **保持函数浅层扁平**：用提前返回减少嵌套，参数不超过 10 个，少于 4 个参数时不机械加裸 `*,`。
8. **注释写给仓库协作者看**：说明“为什么这样设计”而非复述代码；生产代码注释和 docstring 不写进内部话题号、批次代号或临时任务编号（如 `T1234`、`WAVE12`、`W1-A`、`P0-1`）。

## 怎么挑测试

详见 [测试与验收](docs/testing.md)。

- 开发中只跑 `python3 -B scripts/test_map.py run --why "<原因>" [路径…]`：按改动的函数选模块，记进台账（`BRIDGE_TEST_LEDGER`）。
- `run`、`build` 每个测试模块一个子进程，`--jobs` 个并行（默认按容器 CPU 配额算、最多 12，`--jobs 1` 逐个），上次超过 90 秒的模块按用例分片；子进程的编译文件缓存在 `/dev/shm`，全机测试槽排队（`scripts/test_host.py`，[机器资源](docs/testing.md#机器资源并发编译缓存和测试槽)）；测试的输出不显示，失败和错误照 unittest 格式列出。
- `run`、`build` 失败的模块不超过 4 个时，自己把它们重跑一次（和 CI 一样），第二次过了就算过，第一次失败的用例记进台账的 `flaky`（`test_map.py flaky` 照样数它们）：不用再手动逐个重跑确认是不是不稳定。
- `run`、`build` 把测试临时文件放 `/dev/shm`（所有者同意，仅限测试临时文件，跑完即删）；它是 noexec，要直接执行写出的文件用 `support.exec_tempdir()`。
- 全量由批量合入整批跑一次（`scripts/land.py`，见上文仓库合并约定），交卷前只跑本改动相关的模块（`run`），也不用提交 `tests/test_map.json`（成批时刷新）。不经批量合入、自己推 `main` 时，每个阶段结束一次全量：地图过期（`select` 会提示）时 `build` 并提交 `tests/test_map.json`（地图过期时 `run --full` 拒绝），否则 `run --full`。不在没改的树上重跑全量，不拿全量当修复循环；rebase 到最新 `main` 之后只跑本改动相关的模块，不为追主干重跑全量。
- 动了扩展里用隔离解释器的后端或它导入的 `core/` 模块：再按扩展自己的 README 用那个解释器跑它的测试和 `--check-runtime`。核心测试另在 `COVEY_EXTENSIONS=''` 下跑一次全量，确认没有扩展也过。
- 不改行为的改动：改前在基线上录两次 `scripts/golden_trace.py record`，改后录一次再 `compare --noise`；搬模块前跑 `scripts/test_map.py patches <模块>`，看哪些测试按旧路径打补丁（`docs/testing.md` 副作用轨迹与补丁清单）。
- 新测试在旧代码上该失败：`scripts/test_map.py prove --base <提交>`；部署用 `scripts/deploy_bridge.sh`（先 `--check-only`）。
- 改到 `formal/` 建了模型的规则（`core/inbound_ledger.py` 的认领判定、`app/butler/butler.py` 的 `supplement` 里送补充和记去向的先后、`core/scheduler.py` 的派发、`core/statuses.py` 的转换表和 `merge_job_record`）：只是重构就跑 `tests/test_formal_*.py`，失败说明代码改坏了规则；有意改规则先改模型，再 `python3 -B scripts/formal_check.py --write` 重导 `tests/golden/formal/`（要装 Lean），见 [formal/README.md 日常同步](formal/README.md#日常同步)。CI 的 Formal models 工作流只在这些文件变动时跑。
- 改卡片或网页的样子：先照 [docs/ui.md 第 12 节](docs/ui.md#12-改外观先选样张) 出样张让用户点选；`tests/test_ui_rules.py`（[拍板记录](docs/ui.md#13-拍板记录)）不过就是把定好的样子改回去了，不靠 `GOLDEN_CARDS=update` 绕过。
- 改公共核心或 `runs/` 协议（规则 10）：先跑 `scripts/cross_release.py run --old <现网 release> --out <目录>` 再 `compare`；`tests/golden/run_dir.json` 有 diff 就是改了协议（`docs/testing.md` 任务进程协议与跨版本检查）。
- 新读环境变量或加命令行参数：在 `docs/configuration.md` 的「环境变量与选项一览」加一行（`test_structure` 的 `InventoryTest` 核对）。
- 加、删、搬模块或改了模块 docstring 首句：`python3 -B scripts/code_map.py --write`（`--check` 只检查）。整个模块搬进 `app/` 的子包用 `scripts/move_modules.py`（它连带改写全仓引用、记下旧导入路径，见 [搬模块进子包](docs/testing.md#搬模块进子包)）；新模块放进它所属的子包，`app/` 根只放到处用到的底座；子包的上下层序和只减不增的往上导入清单（`tests/golden/app_layers.json`）由 `test_structure` 的 `AppLayersTest` 核对。
- 加、删环境变量、命令行参数、按钮 kind、Bridge 工具、Harness、模型来源或名词：`python3 -B scripts/concepts.py --check`，见上文[概念清单](#概念清单)。
- `pyflakes covey bin tests extensions`（只许 2 条有意的未使用导入）；`bash -n scripts/*.sh`。

## 省 token

- 互不依赖的查询（读几段文件、grep、git log）放在同一条消息里并行发，或合成一条命令一次读完；不要一条命令看一小段。
- 不整篇读文档和大文件。可能很长的 Bash 输出写进文件，只看结尾和 `grep -E '^(FAIL|ERROR)'`；派子代理时给确切的文件和行号范围。
- 只读要用的文档：结构、数据流和子系统规则读 `docs/architecture.md` 的那一节（`grep -n '^#'` 取行号），事件、执行过程、卡片点击和按钮读 `docs/cards.md`，管家 `docs/butler.md`（实现细节 `docs/butler-internals.md`），专项和整理专项 `docs/projects.md`，网页工作台 `docs/web.md`，代答 `docs/proxy.md`；测试 `docs/testing.md`；服务、数据目录和日常运维 `docs/operations.md`，升级与部署 `docs/deploy.md`，飞书应用的权限、事件和菜单 `docs/feishu-app.md`，手工安装 `docs/manual-install.md`，改名与新旧版本兼容 `docs/compat.md`；配置和环境变量 `docs/configuration.md`，已下线的功能和旧配置 `docs/legacy.md`；排障 `docs/troubleshooting.md`；Harness 参数 `docs/harnesses.md`；用户可见行为 `docs/usage.md`（细节在 `docs/reference.md`）；卡片和网页的词、颜色、组件 `docs/ui.md`。`docs/history/` 一般不用读。
