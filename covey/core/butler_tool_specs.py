"""The Bridge tools the butler's session gets (docs/butler.md): name, the description the model reads
(Chinese, like the owner's other tool notes) and the arguments' JSON schema. The MCP server lists these
(tools/list); the Bridge's handlers take the same arguments (app/butler/butler_tools.py, app/butler/butler_search.py,
app/butler/butler_topics.py). Standard library only.

Every handler answers {"ok": bool, "text": what the model reads, "data": {...}}; a topic is named by its number
("T12", "412") or its topic id.
"""
from __future__ import annotations

from covey.core import ask_kinds, limits, topic_first
from covey.core import env as cenv
from covey.core.checkpoint import ASK_SHORT
from covey.core.process_env import env_flag
from covey.core.text import ZI_RULE

TOPIC = {"type": "string", "description": "话题：T 号（如 T412）或 topic_id"}
# What a handoff need not say (core/checkpoint.py ASK_RULE): every topic is told when to ask the owner. Short: it is on
# topic_start and topic_fork, which agy loads up front within backends/agy/home.py EAGER_BYTES.
ASK_NOTE = "话题自知提问规则，不用写“严禁发问题卡”"
TASK = ("任务说明（做什么、范围、约束，用用户说法，不含路由用语和本机路径；原话与附件由 Bridge 附）。" + ASK_NOTE)
ATTACHMENTS = {"description": "可选：all 全给、none 不给、或序号列表（如 [\"图片 1\"]、[1,3]，补充附件顺延编号）；留空按 message 或全给",
               "anyOf": [{"type": "string", "enum": ["all", "none"]},
                         {"type": "array", "items": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "string"}]}}]}
# 一轮几条消息: the owner's messages of the butler's turn, counted from 1; a call that names one hands on that message's
# words (and, with no ``attachments``, its files) alone, and the topic it opens hangs under it.
MESSAGE = {"type": "integer", "minimum": 1,
           "description": "可选，本轮第几条消息（从 1 起，补充顺延）：只带该条原话并挂其下；一轮多事时填"}
MESSAGE_SHORT = {"type": "integer", "minimum": 1, "description": "可选，同 topic_start 的 message"}
# A lead's project_topic_start and project_topic_send: the owner's files go on by default (skipping files already
# delivered to the target topic) unless it passes [] / ["none"]; passing a subset forwards only those named.
LEAD_ATTACHMENTS = {"type": "array", "items": {"type": "string"},
                    "description": "可选：留空转未发过的，[]/[\"none\"]不转，[\"图片 1\"]只转指定"}
# project_send's: which of the owner's files go to the lead.
SEND_ATTACHMENTS = {"type": "array", "items": {"type": "string"},
                    "description": "可选：留空全给（填 message 给那条），[]/[\"none\"]不给，[\"图片 1\"]只给指定"}
HARNESS_ARG = "用户点名 Harness（如 Claude Code 填 claude、codex）时必须填，没点名就不填"
MODEL_ARG = "用户点名模型名时必须填，没点名就不填"
EFFORT_ARG = "用户点名思考预算（如 high、max）时必须填，没点名就不填"
# A preference holds for the kind of work it was said for: a call naming Harness, model or budget says on what.
BASIS_ARG = {"type": "string",
             "description": "填 harness/model/effort 时必填：用户原话片段或原则/记忆短码（会核对范围）"}
DONE = "结论由 Bridge 发给用户，你不用等、也不用转述。"
# 派活门槛, what goes to a topic, said in one wording per mode: DISPATCH_OWN in topic_start's description (START_OWN) and in
# app/prompts.py SHARED_RULES; with the butler's rules on DISPATCH_BUTLER in START_BUTLER and in app/prompts.py BUTLER_RULES.
DISPATCH_OWN = "可能超过一两分钟的、要改代码或文件的、用户说开话题的"
DISPATCH_BUTLER = "要查一圈的、要跑命令的、要改代码或文件的、要联网或多步操作的、预计超过半分钟的、用户说开话题的"
START_OWN = f"（{DISPATCH_OWN}）；只读、一两分钟能完的查询你自己做。"
START_BUTLER = f"（{DISPATCH_BUTLER}），别先自己试；仅几秒快答自答（见管家规则），拿不准就派，用户明说“你直接做”除外。"
# 完成标准 (core/criteria.py): each turn of the topic marks them, its answer card shows those not met.
CRITERIA = {"type": "array", "maxItems": limits.CRITERIA_MAX, "items": {"type": "string"},
            "description": f"可选，1~{limits.CRITERIA_MAX} 条完成标准（如“测试通过”），每轮核对；问答、调研不写"}
CRITERIA_CHANGE = {"type": "array", "maxItems": limits.CRITERIA_MAX, "items": {"type": "string"},
                   "description": f"可选，改完成标准时给 1~{limits.CRITERIA_MAX} 条（[] 清空）；不改不填"}

# 主目录启动 (docs/configuration.md 主目录与常用路径): a topic starts in the home and names the repositories it uses.
REPOS_ARG = {"type": "array", "maxItems": limits.REPOS_MAX, "description": "可选，涉及仓库（repos_list 名字），write 为修改",
             "items": {"type": "object", "required": ["name", "mode"], "properties": {
                 "name": {"type": "string"}, "mode": {"type": "string", "enum": ["read", "write"]}}}}
WORKSPACE_ARG = {"type": "string", "description": "旧参数，同 repos 只读项"}
# Whether a topic uses this machine's repositories and files: set when it opens, never changed after; left out, true.
LOCAL_ARG = {"type": "boolean", "description": "纯解读/调研论文、网页、文档或写报告，不用本机仓库文件时填 false"}
WHY_ARG = {"type": "string", "description": "一行中文：配置原因"}
# 轻量档: a quick read-only check opens on the lowest budget the model offers from low up.
LIGHT_ARG = {"type": "boolean", "description": "纯只读快查填 true"}
# 派活时挑带: the owner's 资料 the topic is to act on, by short code.
MEMORY_ARG = {"type": "array", "maxItems": limits.MEMORY_PICKS_MAX, "items": {"type": "string"}, "description": "可选，“相关时才带”里要照做的短码"}

# 记忆 (docs/butler.md 记忆): one set of tools for the owner's 规矩 and 资料 (app/butler/butler_knowledge.py memory_save,
# memory_revise, memory_search), always listed; a save quotes the owner's words of the turn (T908 M3a). The principle_*
# and knowledge_* tools of older sessions are run as these (RENAMED_TOOLS).
MEMORY_KINDS = ("rule", "note")
MEMORY_SCOPES = ("global", "project", "topic")
MEMORY_TOOLS = (
    {"name": "memory_save",
     "description": "记一条记忆（用户说“以后/记住/记一下”）：kind=rule 规矩（跨场景每轮照做，须原话明说“所有/以后都/处处”才 global，否则待审核）、"
                    "note 资料（某类事或对象相关时才带）；用户答过的题 Bridge 已自动记决定。quote 须一字不改抄本轮用户原话，核对不到不记。"
                    "scope 选 global/project/topic。text 一句话写用户说法，不写机密或“今天/现在”，不记一次性的要求或重复项。记完回“已记下：……”。",
     "input_schema": {"type": "object", "required": ["text", "kind", "scope", "quote"], "properties": {
         "text": {"type": "string", "description": f"一句话，{limits.MEMORY_TEXT_CHARS} 字内（{ZI_RULE}）"},
         "quote": {"type": "string", "description": "用户本轮原话片段，一字不改"},
         "kind": {"type": "string", "enum": list(MEMORY_KINDS)},
         "scope": {"type": "string", "enum": list(MEMORY_SCOPES)},
         "project": {"type": "string", "description": "scope=project 时填：专项 id 或名字"},
         "topic": {"type": "string", "description": "scope=topic 时填：话题 T 号或 id"},
         "title": {"type": "string", "description": f"可选，标题，{limits.MEMORY_TITLE_CHARS} 字内"},
         "why": {"type": "string", "description": f"可选，原因，{limits.MEMORY_WHY_CHARS} 字内"}}}},
    {"name": "memory_revise",
     "description": "改一条记忆（key 是短码或旧 id，如 R7K2M、p1a2b3c）：update 改正文或标题；supersede 用新的替代，旧的收进历史；"
                    "retire 不再成立或已办完，收进历史。先用 memory_search 找到 key，对不上是哪条时问用户。"
                    "用户定的规矩要带 quote（用户这一轮说要改它的原话，一字不改），核对不到就不改。改完回复改了哪条。",
     "input_schema": {"type": "object", "required": ["key", "action"], "properties": {
         "key": {"type": "string", "description": "记忆的短码或旧 id"},
         "action": {"type": "string", "enum": ["update", "supersede", "retire"]},
         "text": {"type": "string", "description": "update、supersede 的新正文"},
         "title": {"type": "string", "description": f"可选，新标题，{limits.MEMORY_TITLE_CHARS} 字内"},
         "quote": {"type": "string", "description": "改用户定的规矩时必填：用户这一轮原话里说这件事的一段，一字不改"}}}},
    {"name": "memory_search",
     "description": "查记忆（规矩、决定、资料）：query 写几个词或一句话，留空列最近的；每行是短码 · 类型 · 范围 · 正文。"
                    "查以前定过什么、某条记过没有时先用它，没找到再 topics_search。",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "搜索词"},
         "limit": {"type": "integer", "minimum": 1, "maximum": limits.MEMORY_SEARCH_MAX,
                   "description": f"最多几条，默认 {limits.MEMORY_SEARCH_DEFAULT}"}}}},
)

# 周期任务 (core/schedules.py, app/panels/schedules.py): in TOOLS, taken out of the list when COVEY_SCHEDULES is off (the Bridge hands
# it on, core/butler.py mcp_config). The butler's alone: a lead's list never has them (LEAD_SHARED does not name them).
SCHEDULES_ENV = "COVEY_SCHEDULES"
SCHEDULE_TOOLS = (
    {"name": "schedules_list",
     "description": "列出用户的周期任务：id、标题、规则（如“工作日 09:00”）、下一次时间、上一次怎样、要做的事。"
                    "用户问有哪些定时、周期任务，或要改、停、删某一个前先用它。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "schedule_set",
     "description": "定期做事时建周期任务：到点起管家一轮再决定自己答或派活，不用现在定交给谁（点名话题/专项写进 prompt）；仅等一次结果让话题写到点回来看。"
                    "到点那一轮看不到现在的对话，prompt 须写全背景与交付（不含本机路径）。上次未完跳过，停机错过只补最近一次。"
                    "给 id 修改字段；enabled 启停；remove=true 删除（用户说删才删）。"
                    "条件触发用 every=check：每 minutes 分钟跑 run（参数列表不经 shell），退出码 0 或 when=changed 结果变即触发（每小时最多 6 次）。"
                    "回复告知中文规则、下次时间，及网页「周期任务」可看改停。",
     "input_schema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "改/停/删时填 schedules_list 的 id；新建不填"},
         "title": {"type": "string", "description": f"中文标题，{limits.SCHEDULE_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": f"到点要做的事和完整背景（≤{limits.SCHEDULE_PROMPT_CHARS} 字）"},
         "every": {"type": "string", "enum": ["day", "workday", "week", "hours", "check"],
                   "description": "day 每天，workday 工作日，week 每周（填 days），hours 隔小时（填 at、hours），check 条件触发（填 run、minutes，不填 at）"},
         "at": {"type": "string", "description": "北京时间 HH:MM，如 09:00"},
         "days": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 7},
                  "description": "every=week 填星期几（1 周一~7 周日）"},
         "hours": {"type": "integer", "minimum": 1, "maximum": limits.SCHEDULE_HOURS_MAX, "description": "every=hours 间隔小时"},
         "minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "every=check 间隔分钟，默认 5"},
         "run": {"type": "array", "items": {"type": "string"},
                 "description": "every=check 的命令参数列表（不经 shell，禁 bash -c/管道/分号）；0 满足，1 未满足"},
         "when": {"type": "string", "enum": ["ok", "changed"], "description": "every=check：ok 退出码 0（默认），changed 结果变化"},
         "cwd": {"type": "string", "description": "every=check 可选运行目录（绝对路径），默认主目录"},
         "enabled": {"type": "boolean", "description": "false 停用，true 启用"},
         "remove": {"type": "boolean", "description": "true 删掉（需给 id）"}}}},
)

TOOLS = (
    {"name": "topics_list",
     "description": "列出用户私聊里的话题：等你 / 有结果没看 / 在做 / 最近的，每行是 T 号、标题、所在组、工作区、Harness、"
                    "在问什么或最后一句、更新时间。问进度、找相关话题、决定要不要转交时先用它；每条消息开头的快照已经有概况。",
     "input_schema": {"type": "object", "properties": {
         "group": {"type": "string", "enum": ["waiting", "result", "running", "recent", "all"],
                   "description": "waiting 等你，result 有结果没看（和看板算法一样：停住的、停止的也算，没看过的不论多久都在），"
                                  "running 在做，recent 最近 3 天动过的（默认），all 全部"},
         "query": {"type": "string", "description": "按 T 号、标题（首条消息的第一行）、工作区过滤；"
                                                    "按链接、路径、内容找是哪个话题做的，用 topics_search"},
         "limit": {"type": "integer", "minimum": 1, "maximum": limits.TOPICS_LIST_MAX, "description": f"最多几行，默认 {limits.TOPICS_LIST_DEFAULT}"}}}},
    {"name": "topics_search",
     "description": "按线索搜私聊与已开放群聊（只读）每轮（用户话、结果、检查点产物）：1~5 条，链接/路径比关键词准；wiki 未命中时改搜 docx token 或标题词。"
                    "命中标首次出现/结果也有/仅提到；多个都像问用户。",
     "input_schema": {"type": "object", "required": ["clues"], "properties": {
         "clues": {"type": "array", "minItems": 1, "maxItems": limits.TOPICS_SEARCH_CLUES_MAX, "items": {"type": "string"},
                   "description": "飞书链接/token、路径或关键词"},
         "limit": {"type": "integer", "minimum": 1, "maximum": limits.TOPICS_SEARCH_MAX, "description": f"最多几轮，默认 {limits.TOPICS_SEARCH_DEFAULT}"}}}},
    {"name": "topic_read",
     "description": "读私聊、已开放群聊（只读）或外部渠道话题最近几轮（问题、结论、检查点、步骤与待答问题）；给 job 读指定轮。查进度或替答前用它，别读原始记录文件。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC,
         "job": {"type": "string", "description": "可选，轮次号（如 2906）"},
         "turns": {"type": "integer", "minimum": 1, "maximum": limits.TOPIC_READ_MAX,
                   "description": f"轮数，默认 {limits.TOPIC_READ_DEFAULT}（给 job 时默认 1）"}}}},
    {"name": "repos_list",
     "description": "列出常用路径：名字、状态（可写/只读/冻结）、用途、路径、最近用它的话题。开话题要写 repos 前用它。",
     "input_schema": {"type": "object", "properties": {}}},
    # T994: the owner's word to the butler about a path of the map, done at once (app/butler/butler_tools.py repos_edit, through
    # app/launch/path_notes.py apply_edit and core/path_memory.py).
    {"name": "repos_edit",
     "description": "用户明说要记住、改用途、改状态或去掉一个常用路径时用（“记住我项目在 /a/b/foo，做推荐服务的”“把 foo 改成只读”），"
                    "当场改，回执写进回复。没写用途时按它的 README、AGENTS.md 开头补一句；设备上的路径要那台设备已在设备名单里，"
                    "设备本身的可写只读不在这里改。",
     "input_schema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["add", "set", "remove"], "description": "add 记下，set 改用途或状态，remove 去掉（目录不动）"},
         "path": {"type": "string", "description": "add 时是目录的绝对路径（设备上的写 别名:/绝对路径）"},
         "name": {"type": "string", "description": "set、remove 时是常用路径里的名字（repos_list 看）"},
         "note": {"type": "string", "description": "可选，一句话用途"},
         "status": {"type": "string", "enum": ["active", "readonly", "frozen"], "description": "set 时可选：可用、只读、冻结"}}}},
    {"name": "topic_start",
     "description": "为新事开话题去做" + START_OWN +
                    "挂在提问下；同一件事用 topic_send。prompt 用用户说法写任务、范围与约束（可补≤200字对话事实），"
                    "不写计划或对你说的话；Bridge 会附原话与附件。从主目录开工并立即返回。" + DONE,
     "input_schema": {"type": "object", "required": ["title", "prompt", "user_requested", "why"],
                      "properties": {
         "title": {"type": "string", "description": f"标题：中文与中文标点（不用半角 : ,），{limits.TOPIC_DISPATCH_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE,
         "repos": REPOS_ARG,
         "workspace": WORKSPACE_ARG,
         "local": LOCAL_ARG,
         "memory": MEMORY_ARG,
         "user_requested": {"type": "boolean", "description": "用户最新消息亲口要求做为 true；自行推断为 false"},
         "why": WHY_ARG,
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "basis": BASIS_ARG,
         "light": LIGHT_ARG}}},
    {"name": "topic_send",
     "description": "给已有话题（同一件事）追话：在跑作补充，停了开下一轮。text 用用户说法写交办内容；Bridge 会附原话与附件。"
                    "拿不准哪个话题先问用户。回复写明交给哪个话题。" + DONE,
     "input_schema": {"type": "object", "required": ["topic", "text"], "properties": {
         "topic": TOPIC,
         "text": {"type": "string", "description": "交办或补充内容，不含路由用语和本机路径"},
         "note": {"type": "string", "description": f"可选，一句背景（≤{limits.SEND_NOTE_CHARS} 字），不写路径或给用户看的话"},
         "title": {"type": "string", "description": f"可选，下一轮标题，中文 {limits.TOPIC_DISPATCH_TITLE_CHARS} 字内"},
         "criteria": CRITERIA_CHANGE,
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "memory": MEMORY_ARG}}},
    {"name": "topic_fork",
     "description": "从一个已有话题分叉出新话题：新话题带着原话题的背景，原话题不受影响。相关但不是同一件事、又需要原话题的上下文时用。",
     "input_schema": {"type": "object", "required": ["topic", "title", "prompt"], "properties": {
         "topic": TOPIC, "title": {"type": "string", "description": f"新话题的标题，说是哪件事：中文、中文标点，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字以内"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "memory": MEMORY_ARG}}},
    {"name": "question_answer",
     "description": "替用户答话题或专项的非部署选择题（如“T412 选 A”）；部署和设备高危授权卡须本人点选。只认选择题，每题必答且用选项原文，多选给数组；"
                    "自由文字改用 topic_send/project_send。答完告知答了什么。",
     "input_schema": {"type": "object", "required": ["topic", "answers"], "properties": {
         "topic": {"type": "string", "description": "话题 T 号/topic_id，或专项 id/名称"},
         "answers": {"type": "object", "description": "题目 id（或题目原文）→ 选项原文；多选的给数组",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "topic_priority",
     "description": "用户说某个话题急时，把它在看板里本组内提到最前（不打乱“等你 → 在做 → 有结果”的先后）。"
                    "用户只要把某个话题从看板撤下时，给 remove: true，把它从看板和快照里撤下；话题本身不动、任务照跑，"
                    "它有新问题或新结果时会自己回来。用户要它不再做的，用 topic_stop。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC, "remove": {"type": "boolean", "description": "true：从看板撤下，而不是提前"}}}},
    # T1173: the owner names a topic ("T12 改名 …"), as the page's 改名 does (core/topics.py set_topic_title).
    {"name": "topic_rename",
     "description": "用户要给某个话题改名时（“T12 改名 发布流水线”“把 T12 叫做 …”）用：之后卡片、看板、网页和你都用这个名字。"
                    "title 给空字符串是恢复成自动的标题。管家和负责人的对话不能改名，专项在专项卡上改名。",
     "input_schema": {"type": "object", "required": ["topic", "title"], "properties": {
         "topic": TOPIC, "title": {"type": "string", "description": f"新名字，{limits.TOPIC_TITLE_CHARS} 字内；空字符串＝恢复成自动的标题"}}}},
    # W0-7 (T892): the butler stops an ordinary topic as a lead stops a member (app/butler/butler_tools.py topic_stop).
    {"name": "topic_stop",
     "description": "用户要某个普通话题不再做时（“T412 停掉”“别做了”“不要了”），真停掉它：排队和在跑的任务停下，"
                    "等用户回答的问题和没开工的启动卡收掉；话题还在，用户在里面说一句就接着做。只从看板撤下、任务照跑的用 topic_priority。"
                    "专项的话题不能用它停：用 project_send 交给负责人，写明停哪个。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC, "why": {"type": "string", "description": f"可选，一句为什么停（用用户的说法，{limits.STOP_WHY_CHARS} 字内），写进收掉的问题和任务"}}}},
    *MEMORY_TOOLS,
    # 批量换配置 (app/butler/batch_switch.py, T786): a card the owner confirms; nothing is switched by the call itself. A lead has it too
    # (LEAD_SHARED), for its project's topics only.
    {"name": "topics_switch",
     "description": "用户要把几个已有话题一起换 Harness、模型或思考预算时用：Bridge 在私聊发一张批量换配置卡，逐个列出从什么换到什么，"
                    "用户点「确认更换」后才换，你不能直接换。不填的项沿用话题原来的（换了 Harness 用设置里的默认）。"
                    "发出后告诉用户卡在私聊里、点了才换。负责人只能换本专项的话题。",
     "input_schema": {"type": "object", "required": ["topics", "basis"], "properties": {
         "topics": {"type": "array", "minItems": 1, "maxItems": limits.BATCH_SWITCH_MAX, "items": {"type": "string"}, "description": "话题的 T 号"},
         "harness": {"type": "string", "description": "换到哪个 Harness：claude、codex 等"},
         "model": {"type": "string", "description": "换到哪个模型"},
         "effort": {"type": "string", "description": "思考预算"},
         "basis": {"type": "string", "description": "用户要换配置的原话里连续的一段，Bridge 会核对"}}}},
    *SCHEDULE_TOOLS,
)

NAMES = tuple(tool["name"] for tool in TOOLS)

# Tools only some deployments have. The MCP server lists them when its environment says so (``listed``;
# core/butler.py mcp_config hands the variable on from the Bridge's own): without it a tool is not in the list, and a
# call to it is refused. HISTORY_ENV is core/knowledge.py's HISTORY_ENV. COVEY_KNOWLEDGE lists nothing here (the memory tools in
# TOOLS took the knowledge tools' place; an older session's knowledge_* calls are the Bridge's, app/butler/butler_memory.py), so the
# MCP server is not handed it.
HISTORY_ENV = "COVEY_HISTORY_CMD"
HISTORY_TOOLS = (
    {"name": "history_search",
     "description": "搜 Claude、Codex 和 Bridge 的全部历史轮次（用户的一句请求加之后做的事）：问以前做过的事、之前的做法，"
                    "memory_search 和 topics_search 都没找到时用。query 写一句话描述；返回命中的轮次：时间、工作区、T 号、请求、"
                    "做了哪些步骤、结论开头和原文位置。最多等 70 秒；超时或没有这个命令会直接说。",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "一句话描述要找的事"},
         "workspace": {"type": "string", "description": "可选：只查这个工作区"},
         "since": {"type": "string", "description": "可选：只查最近多久，如 30d（天数）"}}}},
)
ALL_NAMES = NAMES + tuple(tool["name"] for tool in HISTORY_TOOLS)


# 管家 (COVEY_BUTLER_RULES=1, app/prompts.py BUTLER_RULES): topic_start's description says what the rules say, not that
# the butler does a minute or two's work itself. The name is app/prompts.py's BUTLER_RULES_ENV.
BUTLER_RULES_ENV = "COVEY_BUTLER_RULES"
assert any(tool["name"] == "topic_start" and START_OWN in tool["description"] for tool in TOOLS)


def butler_tools(tools) -> tuple:
    """``tools`` with topic_start's description as the butler's rules say it (START_BUTLER in place of START_OWN)."""
    return tuple({**tool, "description": tool["description"].replace(START_OWN, START_BUTLER)}
                 if tool["name"] == "topic_start" else tool for tool in tools)


# 专项 (COVEY_PROJECTS=1, docs/architecture.md 专项): the tools of a project's lead (app/project/project_tools.py, app/project/project_lead.py).
# The server lists them, and only them besides LEAD_READ, when COVEY_PROJECT_LEAD is set in its environment (the Bridge sets
# it for a lead's job alone, core/butler.py mcp_config); the butler's list never has them. ``thread`` names a
# thread of this project: T number or topic id.
LEAD_ENV = "COVEY_PROJECT_LEAD"
THREAD = {"type": "string", "description": "专项的话题：T 号（如 T412）或 topic_id，要是这个专项的话题"}
# The approval a lead hands a topic with (app/project/project_approvals.py): the Bridge checks it and heads the handoff with it.
APPROVAL_ARG = {"type": "string", "description": f"可选，高危操作（{ASK_SHORT}）已获同意时填授权凭证（如 A3）"}
# The lead's questions to the owner: written into its turn's checkpoint, a question card at the turn's end.
ASK_MAX = limits.ASK_MAX
PROJECT_ASK = {
    "name": "project_ask",
    "description": f"向用户提问（{ASK_SHORT}、范围取舍或用户要自定的事）：本轮结束发问题卡进“等你”，答后唤醒；一次最多 {limits.ASK_MAX} 题（未答会合并）。"
                   "批量部署设 kind=deploy 并填 deploy，同意后获授权凭证，派活时带 approval。",
    "input_schema": {"type": "object", "required": ["questions"], "properties": {
        "summary": {"type": "string", "description": "一句话：要用户定什么"},
        "questions": {"type": "array", "minItems": 1, "maxItems": ASK_MAX, "items": {
            "type": "object", "required": ["id", "question", "kind"], "properties": {
                "id": {"type": "string"},
                "header": {"type": "string"},
                "question": {"type": "string"},
                "context": {"type": "string"},
                "kind": {"type": "string", "enum": list(ask_kinds.QUESTION_KINDS)},
                "multiple": {"type": "boolean"},
                "options": {"type": "array", "items": {"type": "object", "required": ["label"], "properties": {
                    "label": {"type": "string"},
                    "description": {"type": "string"},
                    "grants_approval": {"type": "boolean", "description": f"高危（{ASK_SHORT}）时选此项即授一次性凭证"}}}},
                "deploy": {"type": "object", "properties": {
                    "commits": {"type": "array", "items": {"type": "string"}},
                    "topics": {"type": "array", "items": {"type": "string"}},
                    "target": {"type": "string"}}},
                "approval": {"type": "object", "properties": {
                    "topics": {"type": "array", "items": {"type": "string"}},
                    "target": {"type": "string"}}}}}}}},
}
# T1043: a card of the lead's own the owner settled elsewhere, or the work made moot, closed by the lead (app/project/project_tools.py).
PROJECT_ASK_CLOSE = {
    "name": "project_ask_close",
    "description": "收起你用 project_ask 问过、用户还没在卡上答、但已经不用他再答的问题卡：用户已在私聊（管家转来的话）、网页或文档里定了，"
                   "或进展让它过时了。卡标为已收起、移出用户的“等你”；这不算用户的回答，也不算同意或授权，还要他定的用 project_ask 再问。"
                   "上面状态列着你还在等答的卡和它们的 token。",
    "input_schema": {"type": "object", "required": ["reason"], "properties": {
        "token": {"type": "string", "description": "要收的那张卡的 token（上面状态里有）；只有一张在等时可不填"},
        "reason": {"type": "string", "description": f"一句话：为什么不用用户再答（最多 {limits.STOP_WHY_CHARS} 字，写在收起的卡上给用户看）"}}},
}

PROJECT_TOOLS = (
    {"name": "project_topic_start",
     "description": "为本专项开话题，立即返回不等待：话题结束后会有下一轮叫醒你。prompt 写法见负责人规则；从主目录开工。",
     "input_schema": {"type": "object", "required": ["title", "prompt", "why"], "properties": {
         "title": {"type": "string", "description": f"标题：中文与中文标点，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": "任务说明。" + ASK_NOTE},
         "repos": REPOS_ARG,
         "workspace": WORKSPACE_ARG,
         "local": LOCAL_ARG,
         "memory": MEMORY_ARG,
         "attachments": LEAD_ATTACHMENTS,
         "user_requested": {"type": "boolean", "description": "用户亲口要求做为 true；自行推断为 false"},
         "why": WHY_ARG,
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "basis": BASIS_ARG,
         "approval": APPROVAL_ARG}}},
    {"name": "project_topic_send",
     "description": "给已有话题发消息（在跑默认排下一轮，停了开下一轮）：仅用于纠偏、返工或续改未合入改动；新事用 project_topic_start，需旧背景做新事用 project_topic_fork。普通话题会先收进本专项。",
     "input_schema": {"type": "object", "required": ["thread", "text"], "properties": {
         "thread": {"type": "string", "description": "话题 T 号或 topic_id（本专项或普通话题）"},
         "text": {"type": "string", "description": "返工、纠偏或续改内容"},
         "note": {"type": "string", "description": f"可选，一句背景（≤{limits.SEND_NOTE_CHARS} 字）"},
         "delivery": {"type": "string", "enum": ["queue", "steer"],
                      "description": "在跑默认 queue 排下一轮；中途纠偏写 steer"},
         "reuse": {"type": "string", "enum": ["rework", "fix", "same_change"],
                   "description": "被拦时填：rework 返工 / fix 纠偏 / same_change 续改"},
         "attachments": LEAD_ATTACHMENTS,
         "memory": MEMORY_ARG,
         "approval": APPROVAL_ARG}}},
    {"name": "project_topic_fork",
     "description": "从本专项一个已有结束轮次的话题分叉出新话题并收进本专项（原话题不受影响）：需要旧话题背景但做另一件独立事时用。"
                    "分叉只带只读仓库上下文，不接着改原话题的未合入改动；原话题正在跑时不能分叉（改用 project_topic_start）。",
     "input_schema": {"type": "object", "required": ["thread", "title", "prompt"], "properties": {
         "thread": THREAD,
         "title": {"type": "string", "description": f"新话题标题：中文、中文标点，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字以内"},
         "prompt": {"type": "string", "description": "交给新话题的任务说明。" + ASK_NOTE},
         "attachments": LEAD_ATTACHMENTS,
         "memory": MEMORY_ARG}}},
    {"name": "project_topic_stop",
     "description": "用户要停这个专项里的某个话题时用：停掉它排队和在跑的任务，也收掉它还在等用户回答的问题（话题不再等回答），"
                    "话题仍记在专项里、算结束。只能停这个专项自己的话题；停掉的话题要接着做，再用 project_topic_send 给它加话。"
                    "why 写用户为什么要停（可选，一句话）。",
     "input_schema": {"type": "object", "required": ["thread"], "properties": {
         "thread": THREAD, "why": {"type": "string", "description": "可选，一句话：用户为什么要停"}}}},
    {"name": "project_note",
     "description": f"记一条专项进展（≤{limits.PROJECT_NOTE_ZI} 字，别每步都记）。report=true 按汇报风格发给用户（不写标题、表格、内部编号/叫法，否则退回）。"
                    f"kind：milestone/thread/note；要用户定用 project_ask；decision=true 同时记决定日志（每轮带最近 {limits.PROJECT_DECISIONS_IN_PACK} 条）。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": f"{limits.LIMIT_PROJECT_NOTE.within_words(include_rule=True)}：结论一行加两三条短列表"},
         "report": {"type": "boolean", "description": "发给用户为 true；默认 false 仅记卡上"},
         "kind": {"type": "string", "enum": ["milestone", "thread", "note"], "description": "默认 note"},
         "decision": {"type": "boolean", "description": "定下来的决定为 true"}}}},
    PROJECT_ASK,
    PROJECT_ASK_CLOSE,
    {"name": "project_ask_butler",
     "description": "把本专项管不了的衍生需求转交给管家（只用于用户亲自发言或答问题卡的这一轮）："
                    "另开新专项、转给别的专项、开专项外独立话题，或建、改、停周期任务。"
                    "本专项内的任务拆分和派活照旧自己做，不要转管家；首期不做自动交回，不用等管家结果。"
                    "提交后回复里说一句已转给管家即可，本轮结束时 Bridge 连同用户本轮原话、引用、合并转发和附件一并交给管家，管家办完把回执发回这里。",
     "input_schema": {"type": "object", "required": ["ask", "why"], "properties": {
         "ask": {"type": "string",
                 "description": "要管家办什么（用用户的说法写清楚：新专项名与目标、要转给的专项、独立话题要做什么，或周期任务的规则与每次要做的事）"},
         "why": {"type": "string",
                 "description": "一句说明：为什么本专项办不了、要转给管家"},
         "context": {"type": "string",
                     "description": "可选：管家办这件事要知道、用户原话里没说全的背景（如周期任务每次要看哪里、怎么算正常、异常怎么办）"}}}},
    {"name": "project_goal",
     "description": f"写下这个专项的目标和完成标准：给用户看的一两句（要做成什么、做到什么算完，最多 {limits.PROJECT_GOAL_ZI} 字），网页工作台的专项标题下就显示它。"
                    "第一轮写一次；用户改了要求、目标变了再更新。只写目标，不写进度、状态和派活的安排。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": f"目标和完成标准，一两句，{limits.LIMIT_PROJECT_GOAL.within_words(include_rule=True)}"}}}},
    {"name": "project_remember",
     "description": "记进专项记忆：本专项长期适用的规矩（rule）或资料（note：事实、联系人、做法）。"
                    f"负责人记的规矩最多 {limits.LEAD_RULE_MAX_COUNT} 条、共 {limits.LEAD_RULE_MAX_ZI} 字（不含用户自己定的规矩），超了会被拒绝，需先用 project_memory_revise 合并或降为资料。"
                    f"正文最多 {limits.MEMORY_TEXT_CHARS} 字，超了直接拒绝不截断；只记用户说过的或定下的，不写机密；同文不重复记；用户删掉的不再记回去。",
     "input_schema": {"type": "object", "required": ["kind", "text"], "properties": {
         "kind": {"type": "string", "enum": ["rule", "note"]},
         "title": {"type": "string", "description": f"可选，标题，{limits.MEMORY_TITLE_CHARS} 字内"},
         "text": {"type": "string", "description": f"一句话，{limits.LIMIT_MEMORY_TEXT.within_words(include_rule=True)}，超了直接拒绝不截断"}}}},
    {"name": "project_memory_revise",
     "description": "修改专项记忆已有条（id 为每行〔〕内）：update 改正文或种类；supersede 用新条（text）或已有条（by）替代旧条并收进历史；"
                    "retire 已失效或办完收进历史。不得改/删用户规矩与限制；用户决定不能改正文，办完可 retire，有新答复可 supersede。",
     "input_schema": {"type": "object", "required": ["op", "id"], "properties": {
         "op": {"type": "string", "enum": ["update", "supersede", "retire"],
                    "description": "update 修改 / supersede 替代合并 / retire 收进历史"},
         "id": {"type": "string", "description": "条目 id"},
         "text": {"type": "string", "description": f"新正文，{limits.LIMIT_MEMORY_TEXT.within_words(include_rule=True)}，超限拒绝"},
         "kind": {"type": "string", "enum": ["decision", "constraint", "contact", "fact"], "description": "可选新种类"},
         "by": {"type": "string", "description": "supersede 合并用：已有条目 id（与 text 二选一）"},
         "why": {"type": "string", "description": "可选修改原因"}}}},
    {"name": "project_style",
     "description": "用户说“少打扰我”“多报一点”这类时，改这个专项的汇报风格；只给要改的项。"
                    "report：ask_only 只在要用户定时说 / milestones 里程碑和完成 / each_thread 每个话题结束 / verbose 详细；"
                    "detail：一行 / 简 / 全。",
     "input_schema": {"type": "object", "properties": {
         "report": {"type": "string", "enum": ["ask_only", "milestones", "each_thread", "verbose"]},
         "detail": {"type": "string", "enum": ["一行", "简", "全"]}}}},
    {"name": "project_finish",
     "description": "目标和完成标准都达到、话题都结束了，收尾：专项记为做完。还有话题在跑或等用户时会拒绝；整理专项建出来、用户还没在里面说过话、你也没派过活的专项也会拒绝。"
                    "summary 写做成了什么，会作为做完的汇报发给用户：第一行一句话写结论，细节另起行。",
     "input_schema": {"type": "object", "required": ["summary"], "properties": {
         "summary": {"type": "string", "description": f"{limits.LIMIT_PROJECT_NOTE.within_words(include_rule=True)}：第一行写结论，细节可以另起行"}}}},
)
# The lead's two tools of the question triage (COVEY_PROJECT_TRIAGE=1 in the server's environment: ``lead_tools``; app/project/triage.py):
# a member topic's choice question is held for the lead, which answers it or hands it back to the owner.
TRIAGE_ENV = "COVEY_PROJECT_TRIAGE"
TRIAGE_TOOLS = (
    {"name": "project_answer",
     "description": "替用户答专项话题转来的选择题：仅依据用户已定的专项记忆作答，每题必答且用选项原文（多选用数组），拿不准用 project_escalate。",
     "input_schema": {"type": "object", "required": ["thread", "answers"], "properties": {
         "thread": THREAD,
         "answers": {"type": "object", "description": "题 id（或题面）→ 选项原文（多选用数组）",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "project_escalate",
     "description": f"转回用户回答（拿不准、涉及{ASK_SHORT}或不可逆操作都转，1 分钟未处理自动转）；尽量填 context、recommend 与 if_not。",
     "input_schema": {"type": "object", "required": ["thread", "why"], "properties": {
         "thread": THREAD, "why": {"type": "string", "description": "为何转给用户"},
         "context": {"type": "string", "description": f"可选背景（≤{limits.STOP_WHY_CHARS} 字）"},
         "recommend": {"type": "string", "description": "可选推荐选项原文"},
         "if_not": {"type": "string", "description": "可选不选推荐项的代价"}}}},
)
# 协作 (COVEY_COLLAB=1 in the server's environment): the lead keeps the project's 目标检查表.
COLLAB_ENV = "COVEY_COLLAB"
CHECKLIST_ITEM = {"type": "object", "properties": {
    "id": {"type": "string", "description": "条目 id（如 c2）；新建不填"},
    "criterion": {"type": "string", "description": "完成标准一句；新建必填"},
    "title": {"type": "string", "description": f"短标题（不超过 {limits.CHECKLIST_SHORT_TITLE_CHARS} 字）：新加的必填，已有条目缺的要补"},
    "topic": {"type": "string", "description": "主交付话题 T 号；空串清空"},
    "topics": {"type": "array", "items": {"type": "string"}, "description": f"参与话题，整组替换（≤{limits.CHECKLIST_TOPICS_MAX}）"},
    "needs": {"type": "array", "items": {"type": "string"}, "description": f"依赖条目 id（≤{limits.CHECKLIST_NEEDS_MAX}）"},
    "evidence": {"type": "string", "description": "证据（提交/产物/自检）；done 必填"},
    "gap": {"type": "string", "description": "缺口/阻塞原因/放弃原因"},
    # Not "": Gemini refuses a declaration with an empty enum value.
    "waiting_on": {"type": "string", "enum": ["owner", "none"], "description": "等用户写 owner，否则 none"},
    "state": {"type": "string", "enum": ["open", "done", "blocked", "dropped"],
              "description": "open/done/blocked/dropped"}}}
ACTION_ITEM = {"type": "object", "properties": {
    "id": {"type": "string", "description": "动作 id（如 a3）；新建不填"},
    "title": {"type": "string", "description": "动作名；新建必填"},
    "note": {"type": "string", "description": f"现状一句（≤{limits.ACTION_NOTE_CHARS} 字）"},
    "items": {"type": "array", "items": {"type": "string"}, "description": "关联条目 id，整组替换"},
    "topics": {"type": "array", "items": {"type": "string"}, "description": "关联话题 T 号，整组替换"},
    "state": {"type": "string", "enum": ["open", "dropped"]}}}
CHECKLIST_TOOLS = (
    {"name": "project_checklist",
     "description": "维护目标检查表条目与动作；处理缺口用 close_gaps；不传参为查看。",
     "input_schema": {"type": "object", "properties": {
         "items": {"type": "array", "items": CHECKLIST_ITEM,
                   "description": f"增改条目（未满足最多 {limits.CHECKLIST_OPEN_MAX} 条、共最多 {limits.CHECKLIST_TOTAL_MAX} 条）；改只写变动项"},
         "actions": {"type": "array", "items": ACTION_ITEM, "description": "增改动作，同 items"},
         "close_gaps": {"type": "array", "items": {"type": "object", "required": ["gap", "how"], "properties": {
             "gap": {"type": "string", "description": "缺口 id"},
             "how": {"type": "string", "description": "处理方式与证据"}}}}}}},
)
# 简报 (with COVEY_COLLAB=1): the goal's background, and a topic opened or fed on an action or an item.
ACTION_ARG = {"type": "string", "description": "动作 id"}
ITEM_ARG = {"type": "string", "description": "条目 id"}
BACKGROUND_ARG = {"type": "string", "description": f"背景，{limits.PROJECT_BACKGROUND_CHARS} 字内"}
EVIDENCE = {"type": "array", "minItems": 1, "maxItems": limits.GROUNDS_MAX, "items": {"type": "string"},
            "description": "依据：用户专项记忆条目 id（〔〕内）或原话 msg:<消息 id>；仅用户仍有效依据，负责人记的或失效的会被拒，被拒用 project_escalate"}
EVIDENCE_NOTE = "须写 evidence（用户仍有效依据），无则拒答。"
# 话题优先 (COVEY_TOPIC_FIRST=1 in the server's environment, core/butler.py mcp_config hands it on; ``lead_tools``): a lead that
# finds one line only hands the project back as an ordinary topic, as the owner's 不要专项 on its card does
# (app/project/project_tools.py project_downgrade, app/project/project_clicks.py downgrade). Listed only then.
DOWNGRADE_TOOL = {
    "name": "project_downgrade",
    "description": "拆下来只有一条线、一个话题就能做完时，把这个专项降为普通话题（和用户在专项卡上点「不要专项」一样）："
                   "专项取消，它的话题变回普通话题、自己做完，你这一轮结束后就退出。专项里有两个以上话题时会拒绝。"
                   "why 写一句为什么只有一条线。",
    "input_schema": {"type": "object", "required": ["why"], "properties": {
        "why": {"type": "string", "description": f"一句话：为什么只有一条线（最多 {limits.TOPIC_WHY_CHARS} 字）"}}}}
TOPIC_FIRST_TOOLS = (DOWNGRADE_TOOL,)
PROJECT_NAMES = tuple(tool["name"] for tool in PROJECT_TOOLS + TRIAGE_TOOLS + CHECKLIST_TOOLS + TOPIC_FIRST_TOOLS)
# How a project's lead asks the owner (WAVE12 C4, W1-A), as a backend's own words for a lead's turn say it
# (backends/codex/appserver.py ASK_LEAD, an extension's notes; W2-A).
LEAD_ASK_TOOL = "project_ask"
assert LEAD_ASK_TOOL in PROJECT_NAMES


def with_evidence(tool) -> dict:
    """project_answer as the lead sees it: ``evidence`` required, its description saying so; others as they are."""
    if tool["name"] != "project_answer":
        return tool
    schema = tool["input_schema"]
    return {**tool, "description": tool["description"] + EVIDENCE_NOTE,
            "input_schema": {**schema, "required": [*schema["required"], "evidence"],
                             "properties": {**schema["properties"], "evidence": EVIDENCE}}}
def with_brief(tool) -> dict:
    """The lead's project_topic_start, project_topic_send and project_topic_fork with ``action`` and ``item``, and project_goal with ``background``
    (neither text nor background required then), as the lead sees them with 协作 on; others as they are."""
    name, schema = tool["name"], tool["input_schema"]
    if name in ("project_topic_start", "project_topic_send", "project_topic_fork"):
        return {**tool, "input_schema": {**schema, "properties": {**schema["properties"], "action": ACTION_ARG, "item": ITEM_ARG}}}
    if name == "project_goal":
        return {**tool, "input_schema": {**{key: value for key, value in schema.items() if key != "required"},
                                         "properties": {**schema["properties"], "background": BACKGROUND_ARG}}}
    return tool


# The lead's two tools were project_thread_start and project_thread_send in older releases, and the butler had workspaces_list,
# principle_* and knowledge_*. The list names only the new ones; a call under an old name (a session that began earlier, a
# server of an older release) is run as the new one, its arguments as they were (app/butler/butler_tools.py).
RENAMED_TOOLS = {"project_thread_start": "project_topic_start", "project_thread_send": "project_topic_send",
                 # 主目录启动 and the one memory (docs/butler.md): no longer listed; app/butler/butler_tools.py takes their arguments.
                 "workspaces_list": "repos_list", "principle_save": "memory_save", "knowledge_save": "memory_save",
                 "principle_delete": "memory_revise", "knowledge_update": "memory_revise", "knowledge_drop": "memory_revise",
                 "principles_list": "memory_search", "knowledge_search": "memory_search"}


def current_name(name):
    """``name``, or the new name of a tool the list no longer has under it (RENAMED_TOOLS)."""
    return RENAMED_TOOLS.get(name, name) if isinstance(name, str) else name
LEAD_READ = ("topics_list", "topic_read", "topics_search", "repos_list")  # What of TOOLS the lead has: it reads, the topics act.
# What else of TOOLS the lead has: topics_switch only proposes, on a card the owner confirms (app/butler/batch_switch.py);
# memory_search reads its own project's memory only (WAVE12 W2-C: app/butler/butler_memory.py memory_search keeps a lead's call to
# it). Both SECONDARY: agy names them, their schemas take nothing of the lead's up-front room.
LEAD_SHARED = LEAD_READ + ("topics_switch", "memory_search")


# 专项 for the butler (COVEY_PROJECTS=1 in the server's environment, which the Bridge hands on: core/butler.py mcp_config):
# topic_start and topic_send take ``project``, and projects_list and project_send are listed after the others (app/butler/butler_projects.py).
# With the switch off the list is exactly what it was.
PROJECTS_ENV = "COVEY_PROJECTS"
START_WHEN = "需拆成几个话题跨天推进，或用户明说“开个专项”“转成专项”时填 true（开专项由负责人派活）。"
START_HOW = "此时 title 为专项名、prompt 写目标与完成标准、repos 为常用仓库；harness/model/effort 指负责人（话题模型写进 prompt）；拿不准不填"
START_PROJECT = {"type": "boolean", "description": START_WHEN + START_HOW}
# 话题优先: a project only for an end with several interlocking lines and one of the five reasons in butler rules.
OPEN_WHEN = "有终点、拆成互相依赖的多线且占管家规则五种情形之一，或用户说“开个专项”“转成专项”时填 true；只有一条线或讲措辞微调的开普通话题。"
START_PROJECT_FIRST = {"type": "boolean", "description": OPEN_WHEN + START_HOW}
START_TOPICS = {"type": "array", "items": {"type": "string"},
                "description": "仅 project=true 时用：要收进专项的已有话题 T 号或 id，直接挂进专项（不打断运行中任务，挂不上的转告用户）；只写 prompt 不会挂上"}
SEND_PROJECT = {"type": "boolean", "description": "需拆成几个话题跨天推进，或用户说“转成专项”“开个专项”时填 true（转为专项）；一般补充或拿不准不填"}
SEND_PROJECT_FIRST = {"type": "boolean", "description": "满足开专项门槛，或用户说“转成专项”“开个专项”时填 true（转为专项）；单线、一般补充或拿不准不填"}
BUTLER_PROJECT_TOOLS = (
    {"name": "projects_list",
     "description": f"列出用户的专项（id、名字、状态、话题 T 号、负责人最近记的一句）：在做全列，停住和收起列最近 {limits.PROJECT_LIST_PAUSED} 个，做完列最近 {limits.PROJECT_LIST_ENDED} 个。"
                    "查专项进度、加话或归属前用（快照已有在做和收起的）。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "project_send",
     "description": "把用户的话交给专项负责人（在跑作补充，停了开下一轮，收起的会重新展开）。同专项事归进去，拿不准用 topic_start 开普通话题；"
                    "专项话题只能经此转话。text 用用户说法，不含路由用语和本机路径；Bridge 会附原话。" + DONE,
     "input_schema": {"type": "object", "required": ["pid", "text"], "properties": {
         "pid": {"type": "string", "description": "专项 id（projects_list）或名字关键词"},
         "text": {"type": "string", "description": "交给负责人的内容"},
         "attachments": SEND_ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "topics": {"type": "array", "items": {"type": "string"},
                    "description": "可选：要收进专项的已有话题 T 号或 id，直接挂进专项（不打断运行中任务，挂不上的转告用户）"}}}},
)
# 话题优先 (``project_butler_tools`` ``first``): projects_list says each project's line of how it stands (app/butler/butler_projects.py),
# not the lead's last note.
LIST_NOTE, LIST_NOTE_FIRST = "负责人最近记的一句", "在做和停住的还带一行现状（现在、下一步、Covey 几点自动回看）"
assert LIST_NOTE in BUTLER_PROJECT_TOOLS[0]["description"]
# 整理专项 (COVEY_PROJECT_TIDY suggest or auto, with COVEY_PROJECTS=1; app/project/project_tidy.py): listed after the project tools.
TIDY_ENV = "COVEY_PROJECT_TIDY"
TIDY_TOOL = {
    "name": "projects_tidy",
    "description": "整理专项：把现有专项和最近 7 天动过的话题重新看一遍，在后台跑，结果是私聊里的一张“整理专项”卡（能归进已有专项的直接归，"
                   "新建、合并、拆开、改名等要用户在卡上点了才做）。用户说“整理一下专项”“看看哪些该建专项”时用它；只整理某一部分时把那个词或专项 id 放进 scope。"
                   "正在整理时它只回现在读到第几个，不会再开一次。用了以后告诉用户已经开始、结果会发到私聊，不要自己列建议。",
    "input_schema": {"type": "object", "properties": {
        "scope": {"type": "string", "description": "只整理和这个有关的：一个词（如“Covey”）或专项 id；空就是全部"}}}}
BUTLER_PROJECT_NAMES = tuple(tool["name"] for tool in BUTLER_PROJECT_TOOLS) + (TIDY_TOOL["name"],)


def tidy_listed(environ) -> bool:
    """Whether 整理专项 is on in ``environ``: COVEY_PROJECT_TIDY unset, empty, ``suggest`` or ``auto``."""
    return (str(cenv.get(TIDY_ENV, "", environ) or "").strip().lower() or "suggest") in ("suggest", "auto")


def project_butler_tools(tools, tidy=False, first=False) -> tuple:
    """``tools`` with ``project`` on topic_start (and ``topics``, the existing topics a project takes in) and topic_send, and
    the projects_list and project_send tools last (and projects_tidy, ``tidy``). ``first``: 话题优先 on, the ``project`` of
    the two as its threshold says it (START_PROJECT_FIRST, SEND_PROJECT_FIRST), projects_list naming each project's line of how
    it stands (LIST_NOTE_FIRST)."""
    changed = []
    start, send = (START_PROJECT_FIRST, SEND_PROJECT_FIRST) if first else (START_PROJECT, SEND_PROJECT)
    for tool in tools:
        extra = {"topic_start": {"project": start, "topics": START_TOPICS},
                 "topic_send": {"project": send}}.get(tool["name"])
        if extra is not None:
            schema = tool["input_schema"]
            tool = {**tool, "input_schema": {**schema, "properties": {**schema["properties"], **extra}}}
        changed.append(tool)
    own = BUTLER_PROJECT_TOOLS if not first else tuple(
        {**tool, "description": tool["description"].replace(LIST_NOTE, LIST_NOTE_FIRST)} if tool["name"] == "projects_list" else tool
        for tool in BUTLER_PROJECT_TOOLS)
    return tuple(changed) + own + ((TIDY_TOOL,) if tidy else ())


# Only with COVEY_PROJECT_AUTOWAKE=1 (core/projects.py AUTOWAKE_ENV) does a topic's end wake the lead (app/project/project_loop.py
# autowake_due); without it project_topic_start says so (T647 P0-6: it promised the next turn all the same).
AUTOWAKE_ENV = "COVEY_PROJECT_AUTOWAKE"
WOKEN = "话题结束后会有下一轮叫醒你。"
NOT_WOKEN = "话题结束不会叫醒你（没开叫醒负责人）：它的回执留在收件箱，用户下次找你时再读。"
assert any(tool["name"] == "project_topic_start" and WOKEN in tool["description"] for tool in PROJECT_TOOLS)


def lead_tools(environ=None) -> tuple:
    """The lead's tools; the two of the question triage with COVEY_PROJECT_TRIAGE=1 in ``environ``, project_answer asking for its
    ``evidence`` (``with_evidence``, with 协作 on or off: W0-2); with COVEY_COLLAB=1 there also project_checklist and the 简报's
    arguments (``with_brief``). An ``environ`` without
    COVEY_PROJECT_AUTOWAKE=1 (the Bridge hands it on, core/butler.py mcp_config) has project_topic_start say no turn comes
    when its topic ends (NOT_WOKEN). With COVEY_TOPIC_FIRST on in ``environ``, project_downgrade last (TOPIC_FIRST_TOOLS)."""
    first = environ is not None and topic_first.enabled(environ)
    triage = environ is not None and env_flag(TRIAGE_ENV, False, environ)
    collab = environ is not None and env_flag(COLLAB_ENV, True, environ)
    asked = tuple(map(with_evidence, TRIAGE_TOOLS))
    tools = PROJECT_TOOLS
    if environ is not None and not env_flag(AUTOWAKE_ENV, True, environ):
        tools = tuple({**tool, "description": tool["description"].replace(WOKEN, NOT_WOKEN)}
                      if tool["name"] == "project_topic_start" else tool for tool in tools)
    return (tuple(tool for tool in TOOLS if tool["name"] in LEAD_SHARED) + (tuple(map(with_brief, tools)) if collab else tools)
            + (CHECKLIST_TOOLS if collab else ()) + (asked if triage else ()) + (TOPIC_FIRST_TOOLS if first else ()))


# The butler's tools a turn seldom needs. A Harness that fits a turn's tools in a budget (Antigravity, backends/agy/home.py)
# loads the others up front first and lists these by name once the room is taken: they work the same, the model reads
# one's schema when it calls it. Its budget is the skills' too, and over it agy drops the largest tool whole, which was
# topic_start (T750: the butler forked a finished topic in its place).
SECONDARY = frozenset({"topic_priority", "topic_rename", "topic_stop", "topics_switch", "repos_list", "repos_edit",
                       *(tool["name"] for tool in SCHEDULE_TOOLS),  # 周期任务 are set now and then.
                       "project_memory_revise",  # T852: a lead revises a line now and then; agy reads its schema when it calls it.
                       *(tool["name"] for tool in MEMORY_TOOLS + HISTORY_TOOLS), TIDY_TOOL["name"]})
# The tools that hand work to topics, what a turn of the butler or of a lead is for: such a Harness loads them first.
HANDING = frozenset({"topic_start", "topic_send", "topic_fork", "project_send", "project_topic_start", "project_topic_send",
                     "project_ask"})  # W1-A: a lead's question to the owner is what a wake-up turn is often for.
# A lead sets its report style now and then: agy reads project_style's schema when it calls it, which leaves the room
# project_topic_start's and project_topic_send's ``attachments`` take (T856).
SECONDARY |= {"project_style"}
# A lead writes its goal once, remembers a rule and stops a topic now and then: agy reads their schemas when it calls them,
# which leaves the room project_ask and ``approval`` take (W1-A, WAVE12 C4: the up-front room had 42 bytes left).
SECONDARY |= {"project_goal", "project_remember",
              "project_topic_stop"}  # Stopping a member topic is as seldom as the butler's topic_stop, which is one too.
SECONDARY |= {"project_ask_close"}  # Seldom (a card the owner settled elsewhere): agy reads its schema when it calls it.
SECONDARY |= {DOWNGRADE_TOOL["name"]}  # 话题优先: at most once a project, in its first turns; agy reads its schema when it calls it.
SECONDARY |= {"project_escalate"}  # Only when COVEY_PROJECT_TRIAGE=1 and a held question goes back to the owner.
SECONDARY |= {"project_topic_fork"}  # A lead forks a finished member topic occasionally; agy reads its schema when called.
SECONDARY |= {"project_ask_butler"}  # A lead hands out-of-project derived requests to the butler occasionally; agy reads its schema when called.
assert SECONDARY | HANDING <= set(ALL_NAMES + BUTLER_PROJECT_NAMES + PROJECT_NAMES) and not SECONDARY & HANDING


def listed(environ) -> tuple:
    """The tools the MCP server lists in ``environ``: TOOLS (the memory tools among them), with history_search when
    COVEY_HISTORY_CMD is an absolute path, without the 周期任务 ones when COVEY_SCHEDULES is off; unless COVEY_BUTLER_RULES is off topic_start's
    description is the butler's (``butler_tools``). The Bridge hands the variable on (core/butler.py mcp_config).
    A project's lead (COVEY_PROJECT_LEAD set) has ``lead_tools`` and nothing else."""
    if str(cenv.get(LEAD_ENV, "", environ)).strip():
        return lead_tools(environ)
    extra = ()
    if str(cenv.get(HISTORY_ENV, "", environ)).strip().startswith("/"):
        extra += HISTORY_TOOLS
    tools = TOOLS + extra if extra else TOOLS
    if not env_flag(SCHEDULES_ENV, True, environ):
        tools = tuple(tool for tool in tools if tool not in SCHEDULE_TOOLS)
    tools = butler_tools(tools) if env_flag(BUTLER_RULES_ENV, True, environ) else tools
    if not env_flag(PROJECTS_ENV, True, environ):
        return tools
    return project_butler_tools(tools, tidy_listed(environ), topic_first.enabled(environ))
