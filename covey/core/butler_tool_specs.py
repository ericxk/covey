"""The Bridge tools the butler's session gets (docs/butler.md): name, the description the model reads
(Chinese, like the owner's other tool notes) and the arguments' JSON schema. The MCP server lists these
(tools/list); the Bridge's handlers take the same arguments (app/butler/butler_tools.py, app/butler/butler_search.py,
app/butler/butler_topics.py). Standard library only.

Every handler answers {"ok": bool, "text": what the model reads, "data": {...}}; a topic is named by its number
("T12", "412") or its topic id.
"""
from __future__ import annotations

from covey.core import ask_kinds, limits, rework, topic_first
from covey.core import env as cenv
from covey.core.process_env import env_flag

TOPIC = {"type": "string", "description": "T 号（如 T412）或 topic_id"}
# What a handoff need not say (core/checkpoint.py ASK_RULE): every topic is told when to ask the owner. Short: it is on
# topic_start and topic_fork, which agy loads up front within backends/agy/home.py EAGER_BYTES.
ASK_NOTE = "不用写“别问用户”"
TASK = "任务说明，用用户说法，不含路由用语和本机路径，" + ASK_NOTE
ATTACHMENTS = {"description": "可选：all、none 或序号列表；留空按 message 或全给",
               "anyOf": [{"type": "string", "enum": ["all", "none"]},
                         {"type": "array", "items": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "string"}]}}]}
# 一轮几条消息: the owner's messages of the butler's turn, counted from 1; a call that names one hands on that message's
# words (and, with no ``attachments``, its files) alone, and the topic it opens hangs under it.
MESSAGE = {"type": "integer", "minimum": 1, "description": "一轮多件事时填本轮第几条消息（从 1 起）"}
MESSAGE_SHORT = {"type": "integer", "minimum": 1, "description": "同 topic_start"}
# A lead's project_topic_start and project_topic_send: the owner's files go on by default (skipping files already
# delivered to the target topic) unless it passes [] / ["none"]; passing a subset forwards only those named.
LEAD_ATTACHMENTS = {"type": "array", "items": {"type": "string"}, "description": "留空转没发过的，[] 不转，或只列要转的"}
# project_send's: which of the owner's files go to the lead.
SEND_ATTACHMENTS = {"type": "array", "items": {"type": "string"}, "description": "可选：留空全给，[] 不给，或只列要给的"}
HARNESS_ARG = "用户点名时必须填（Claude Code 填 claude、codex），没点名就不填"
MODEL_ARG = "用户点名时必须填，没点名就不填"
EFFORT_ARG = "用户点名时必须填（如 high、max），没点名就不填"
# A preference holds for the kind of work it was said for: a call naming Harness, model or budget says on what.
BASIS_ARG = {"type": "string",
             "description": "填了 harness/model/effort 就必填：用户原话片段或记忆短码"}
DONE = "结论由 Bridge 发给用户，不用等也不用转述。"
# 派活门槛, what goes to a topic, said in one wording per mode: DISPATCH_OWN in topic_start's description (START_OWN) and in
# app/prompts.py SHARED_RULES; with the butler's rules on DISPATCH_BUTLER in START_BUTLER and in app/prompts.py BUTLER_RULES.
DISPATCH_OWN = "可能超过一两分钟的、要改代码或文件的、用户说开话题的"
DISPATCH_BUTLER = "要查一圈的、要跑命令的、要改代码或文件的、要联网或多步操作的、预计超过半分钟的、用户说开话题的"
START_OWN = "（什么事交给话题见规则）。"
START_BUTLER = "（什么事交给话题见管家规则），别先自己试。"
# 完成标准 (core/criteria.py): each turn of the topic marks them, its answer card shows those not met.
CRITERIA = {"type": "array", "maxItems": limits.CRITERIA_MAX, "items": {"type": "string"},
            "description": "完成标准，每轮核对；问答、调研不写"}
CRITERIA_CHANGE = {"type": "array", "maxItems": limits.CRITERIA_MAX, "items": {"type": "string"},
                   "description": "可选，改完成标准时给，[] 清空"}

# 主目录启动 (docs/configuration.md 主目录与常用路径): a topic starts in the home and names the repositories it uses.
REPOS_ARG = {"type": "array", "maxItems": limits.REPOS_MAX, "description": "用到的仓库（repos_list 的名字）",
             "items": {"type": "object", "required": ["name", "mode"], "properties": {
                 "name": {"type": "string"}, "mode": {"type": "string", "enum": ["read", "write"]}}}}
# ``workspace``, the older name of a read-only repository, is no longer listed; a call of an older session that passes it is
# still taken (app/butler/butler_topics.py).
# Whether a topic uses this machine's repositories and files: set when it opens, never changed after; left out, true.
LOCAL_ARG = {"type": "boolean", "description": "不用本机仓库和文件时填 false"}
WHY_ARG = {"type": "string", "description": "一行配置原因"}
# 轻量档: a quick read-only check opens on the lowest budget the model offers from low up.
LIGHT_ARG = {"type": "boolean", "description": "一次性只读快查/状态核对填 true（默认不进在手工作台，无指定模型时同时降轻思考档位）"}
# 派活时挑带: the owner's 资料 the topic is to act on, by short code.
MEMORY_ARG = {"type": "array", "maxItems": limits.MEMORY_PICKS_MAX, "items": {"type": "string"}, "description": "要话题照做的资料短码"}

# 记忆 (docs/butler.md 记忆): one set of tools for the owner's 规矩 and 资料 (app/butler/butler_knowledge.py memory_save,
# memory_revise, memory_search), always listed; a save quotes the owner's words of the turn (T908 M3a). The principle_*
# and knowledge_* tools of older sessions are run as these (RENAMED_TOOLS).
MEMORY_KINDS = ("rule", "note")
MEMORY_SCOPES = ("global", "project", "topic")
MEMORY_TOOLS = (
    {"name": "memory_save",
     "description": "记一条用户的记忆：rule 规矩每轮照做，note 资料相关时才带。quote 一字不改抄本轮用户原话，核对不到不记；"
                    "text 用用户说法写一句，不写机密和“今天、现在”。",
     "input_schema": {"type": "object", "required": ["text", "kind", "scope", "quote"], "properties": {
         "text": {"type": "string", "description": f"一句话，{limits.MEMORY_TEXT_CHARS} 字内"},
         "quote": {"type": "string", "description": "用户本轮原话片段，一字不改"},
         "kind": {"type": "string", "enum": list(MEMORY_KINDS)},
         "scope": {"type": "string", "enum": list(MEMORY_SCOPES)},
         "project": {"type": "string", "description": "scope=project 时填专项 id 或名字"},
         "topic": {"type": "string", "description": "scope=topic 时填 T 号"},
         "title": {"type": "string", "description": f"可选，{limits.MEMORY_TITLE_CHARS} 字内"},
         "why": {"type": "string", "description": "可选"}}}},
    {"name": "memory_revise",
     "description": "按短码改一条记忆：update 改正文或标题，supersede 用新的替代，retire 收进历史。"
                    "改用户定的规矩要带 quote（用户这一轮说要改它的原话），核对不到就不改。",
     "input_schema": {"type": "object", "required": ["key", "action"], "properties": {
         "key": {"type": "string", "description": "记忆的短码或旧 id"},
         "action": {"type": "string", "enum": ["update", "supersede", "retire"]},
         "text": {"type": "string", "description": "新正文"},
         "title": {"type": "string", "description": "可选，新标题"},
         "quote": {"type": "string", "description": "改用户定的规矩时必填，一字不改"}}}},
    {"name": "memory_search",
     "description": "查记忆（规矩、决定、资料）：query 写几个词或一句话，留空列最近的；每行是短码 · 类型 · 范围 · 正文。",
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
     "description": "列出周期任务：id、标题、规则、下一次和上一次、要做的事；改、停、删前先用它找 id。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "schedule_set",
     "description": "建、改、停周期任务：到点起管家一轮再决定自己答或派活；只等一次结果的让话题约回看。"
                    "到点那一轮看不到现在的对话，prompt 写全背景和交付。给 id 是改，remove=true 删；回复里说规则和下次时间。",
     "input_schema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "改、停、删时填"},
         "title": {"type": "string", "description": f"中文标题，{limits.SCHEDULE_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": f"到点要做的事和背景，{limits.SCHEDULE_PROMPT_CHARS} 字内"},
         "every": {"type": "string", "enum": ["day", "workday", "week", "hours", "check"],
                   "description": "check 是每 minutes 分钟跑 run，满足就触发"},
         "at": {"type": "string", "description": "HH:MM，北京时间"},
         "days": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 7},
                  "description": "1 周一~7 周日"},
         "hours": {"type": "integer", "minimum": 1, "maximum": limits.SCHEDULE_HOURS_MAX},
         "minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "默认 5"},
         "run": {"type": "array", "items": {"type": "string"},
                 "description": "参数列表，不经 shell；退出码 0 满足，1 未满足"},
         "when": {"type": "string", "enum": ["ok", "changed"], "description": "changed 是结果变了就触发"},
         "cwd": {"type": "string", "description": "绝对路径，默认主目录"},
         "enabled": {"type": "boolean"},
         "quiet": {"type": "boolean", "description": "静默触发，仅异常或显式提醒时通知"},
         "remove": {"type": "boolean"}}}},
)

TOOLS = (
    {"name": "topics_list",
     "description": "列出私聊普通话题（T 号、标题、状态、最后一句）。",
     "input_schema": {"type": "object", "properties": {
         "group": {"type": "string", "enum": ["waiting", "result", "running", "recent", "all"],
                   "description": "result 是有结果没看的，默认 recent（最近 3 天）"},
         "query": {"type": "string", "description": "按 T 号、标题或工作区过滤"},
         "limit": {"type": "integer", "minimum": 1, "maximum": limits.TOPICS_LIST_MAX, "description": f"最多几行，默认 {limits.TOPICS_LIST_DEFAULT}"}}}},
    {"name": "topics_search",
     "description": "按线索搜私聊和开放群聊；链接路径比词准，wiki 搜 docx token。",
     "input_schema": {"type": "object", "required": ["clues"], "properties": {
         "clues": {"type": "array", "minItems": 1, "maxItems": limits.TOPICS_SEARCH_CLUES_MAX, "items": {"type": "string"},
                   "description": "链接、token、路径或关键词"},
         "limit": {"type": "integer", "minimum": 1, "maximum": limits.TOPICS_SEARCH_MAX, "description": f"最多几轮，默认 {limits.TOPICS_SEARCH_DEFAULT}"}}}},
    {"name": "topic_read",
     "description": "读话题近几轮与待答问题（job 读指定轮），勿读原文件。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC,
         "job": {"type": "string", "description": "可选，轮次号"},
         "turns": {"type": "integer", "minimum": 1, "maximum": limits.TOPIC_READ_MAX,
                   "description": f"默认 {limits.TOPIC_READ_DEFAULT}"}}}},
    {"name": "repos_list",
     "description": "列出常用路径：名字、状态、用途、路径、最近用它的话题；开话题写 repos 前用它。",
     "input_schema": {"type": "object", "properties": {}}},
    # T994: the owner's word to the butler about a path of the map, done at once (app/butler/butler_tools.py repos_edit, through
    # app/launch/path_notes.py apply_edit and core/path_memory.py).
    {"name": "repos_edit",
     "description": "用户明说要记住、改用途或状态、去掉一个常用路径时当场改，回执写进回复；没写用途时按它的 README 或 AGENTS.md 开头补一句。",
     "input_schema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["add", "set", "remove"], "description": "remove 不动目录"},
         "path": {"type": "string", "description": "add 时填绝对路径，设备上的写 别名:/路径"},
         "name": {"type": "string", "description": "set、remove 时填常用路径里的名字"},
         "note": {"type": "string", "description": "可选，一句话用途"},
         "status": {"type": "string", "enum": ["active", "readonly", "frozen"]}}}},
    {"name": "topic_start",
     "description": "为新的事开话题" + START_OWN + "同一件事用 topic_send。prompt 写任务本身，不写计划或对你说的话。立即返回；" + DONE,
     "input_schema": {"type": "object", "required": ["title", "prompt", "user_requested", "why"],
                      "properties": {
         "title": {"type": "string", "description": f"中文标题，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字内，不用半角 : ,"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE,
         "repos": REPOS_ARG,
         "local": LOCAL_ARG,
         "memory": MEMORY_ARG,
         "user_requested": {"type": "boolean", "description": "用户亲口要求做为 true，你推断的为 false"},
         "why": WHY_ARG,
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "basis": BASIS_ARG,
         "light": LIGHT_ARG}}},
    {"name": "topic_send",
     "description": "给已有话题（同一件事）追话：在跑的作补充，停了的开下一轮。",
     "input_schema": {"type": "object", "required": ["topic", "text"], "properties": {
         "topic": TOPIC,
         "text": {"type": "string", "description": "要追加的话，用用户说法，不含路由用语和本机路径"},
         "note": {"type": "string", "description": f"可选，一句背景，{limits.SEND_NOTE_CHARS} 字内"},
         "title": {"type": "string", "description": "可选，下一轮标题"},
         "criteria": CRITERIA_CHANGE,
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "memory": MEMORY_ARG}}},
    {"name": "topic_fork",
     "description": "从已有话题分叉出新话题，带着原话题的背景做另一件事，原话题不受影响。",
     "input_schema": {"type": "object", "required": ["topic", "title", "prompt"], "properties": {
         "topic": {"type": "string", "description": "同 topic_send；带着你和用户的对话另开就填“管家”"},
         "title": {"type": "string", "description": f"新话题的中文标题，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "memory": MEMORY_ARG}}},
    {"name": "question_answer",
     "description": "转交用户本人明确说的选项（如他说“T412 选 A”），答话题或专项的非部署选择题，每题必答，多选给数组；"
                    "部署和设备高危授权卡要用户本人点。自由文字改用 topic_send 或 project_send。",
     "input_schema": {"type": "object", "required": ["topic", "answers"], "properties": {
         "topic": {"type": "string", "description": "话题 T 号，或专项 id、名字"},
         "answers": {"type": "object", "description": "题目 id → 选项原文",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "topic_priority",
     "description": "把话题在看板本组内提到最前；remove=true 是从看板和快照撤下（任务照跑，有新问题或结果会回来）。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC, "remove": {"type": "boolean"}}}},
    # T1173: the owner names a topic ("T12 改名 …"), as the page's 改名 does (core/topics.py set_topic_title).
    {"name": "topic_rename",
     "description": "给话题改名，卡片、看板和网页都跟着改；title 为空恢复自动标题。管家、负责人的对话和专项不能用它改。",
     "input_schema": {"type": "object", "required": ["topic", "title"], "properties": {
         "topic": TOPIC, "title": {"type": "string", "description": f"新名字，{limits.TOPIC_TITLE_CHARS} 字内"}}}},
    # W0-7 (T892): the butler stops an ordinary topic as a lead stops a member (app/butler/butler_tools.py topic_stop).
    {"name": "topic_stop",
     "description": "停掉普通话题：排队和在跑的任务停下，等答的问题和没开工的启动卡收掉；话题还在，用户说一句就接着做。专项的话题交给负责人停。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC, "why": {"type": "string", "description": f"可选，用户为什么停，{limits.STOP_WHY_CHARS} 字内"}}}},
    *MEMORY_TOOLS,
    # 批量换配置 (app/butler/batch_switch.py, T786): a card the owner confirms; nothing is switched by the call itself. A lead has it too
    # (LEAD_SHARED), for its project's topics only.
    {"name": "topics_switch",
     "description": "几个话题一起换 Harness、模型或思考预算：发一张批量换配置卡，用户确认才换；负责人只能换本专项的话题。",
     "input_schema": {"type": "object", "required": ["topics", "basis"], "properties": {
         "topics": {"type": "array", "minItems": 1, "maxItems": limits.BATCH_SWITCH_MAX, "items": {"type": "string"}},
         "harness": {"type": "string", "description": "claude、codex 等"},
         "model": {"type": "string"},
         "effort": {"type": "string"},
         "basis": {"type": "string", "description": "用户要换配置的原话片段，Bridge 会核对"}}}},
    # 用量战报 (app/panels/usage_report.py): the same picture /report sends.
    {"name": "usage_report_send",
     "description": "出一张用量战报图（日报、近 7/30/90 天或全部）发到当前会话；图直接发出，回复里不用再贴数。",
     "input_schema": {"type": "object", "properties": {
         "period": {"type": "string", "enum": ["daily", "weekly_7d", "rolling_30d", "rolling_90d", "all"], "description": "默认 daily"},
         "live": {"type": "boolean", "description": "日报看今天实时"},
         "reroll": {"type": "boolean", "description": "换一张样式"},
         "hide_name": {"type": "boolean", "description": "不署名"}}}},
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
     "description": "搜 Claude、Codex 和 Bridge 的全部历史轮次（请求和之后做的事），memory_search、topics_search 都没找到时用；最多等 70 秒。",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "一句话描述要找的事"},
         "workspace": {"type": "string", "description": "可选：只查这个工作区"},
         "since": {"type": "string", "description": "可选，如 30d"}}}},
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
THREAD = {"type": "string", "description": "T 号"}
# The approval a lead hands a topic with (app/project/project_approvals.py): the Bridge checks it and heads the handoff with it.
APPROVAL_ARG = {"type": "string", "description": "用户同意后的授权凭证（如 A3）"}
# The lead's questions to the owner: written into its turn's checkpoint, a question card at the turn's end.
ASK_MAX = limits.ASK_MAX
PROJECT_ASK = {
    "name": "project_ask",
    "description": "向用户发问题卡，答了叫醒你。批量部署设 kind=deploy 并填 deploy，同意后得授权凭证，派活填 approval。",
    "input_schema": {"type": "object", "required": ["questions"], "properties": {
        "summary": {"type": "string", "description": "总背景与要定什么"},
        "source_topics": {"type": "array", "items": {"type": "string"}, "description": "来源话题 T 号"},
        "questions": {"type": "array", "minItems": 1, "maxItems": ASK_MAX, "items": {
            "type": "object", "required": ["id", "question", "kind"], "properties": {
                "id": {"type": "string"},
                "header": {"type": "string"},
                "question": {"type": "string"},
                "context": {"type": "string"},
                "background": {"type": "string", "description": "前因与现状"},
                "evidence": {"type": "string", "description": "实测依据"},
                "cost": {"type": "string", "description": "不选推荐代价"},
                "plan_title": {"type": "string"},
                "plan_url": {"type": "string"},
                "kind": {"type": "string", "enum": list(ask_kinds.QUESTION_KINDS)},
                "multiple": {"type": "boolean"},
                "options": {"type": "array", "items": {"type": "object", "required": ["label"], "properties": {
                    "label": {"type": "string"},
                    "description": {"type": "string"},
                    "grants_approval": {"type": "boolean", "description": "选此项给一次性凭证"}}}},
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
    "description": "收起过时或用户已在别处定的问题卡（移出“等你”，不算同意）。",
    "input_schema": {"type": "object", "required": ["reason"], "properties": {
        "token": {"type": "string", "description": "卡 token；仅一张可不填"},
        "reason": {"type": "string", "description": f"原因，{limits.STOP_WHY_CHARS} 字内"}}},
}

PROJECT_TOOLS = (
    {"name": "project_topic_start",
     "description": "为本专项开话题，立即返回：话题结束后会有下一轮叫醒你。",
     "input_schema": {"type": "object", "required": ["title", "prompt", "why"], "properties": {
         "title": {"type": "string", "description": f"中文标题，{limits.TOPIC_DISPATCH_TITLE_CHARS} 字内"},
         "prompt": {"type": "string", "description": "任务说明，" + ASK_NOTE},
         "repos": REPOS_ARG,
         "local": LOCAL_ARG,
         "memory": MEMORY_ARG,
         "attachments": LEAD_ATTACHMENTS,
         "user_requested": {"type": "boolean", "description": "用户亲口要求做为 true"},
         "why": WHY_ARG,
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "basis": BASIS_ARG,
         "approval": APPROVAL_ARG}}},
    {"name": "project_topic_send",
     "description": "给话题追话（仅同一件事返工、纠偏或续改），普通话题会先收进专项。",
     "input_schema": {"type": "object", "required": ["thread", "text"], "properties": {
         "thread": {"type": "string", "description": "T 号或 topic_id"},
         "text": {"type": "string"},
         "note": {"type": "string", "description": f"一句背景，{limits.SEND_NOTE_CHARS} 字内"},
         "delivery": {"type": "string", "enum": ["queue", "steer"], "description": "默认 queue 排下轮，steer 插话"},
         "reuse": {"type": "string", "enum": list(rework.REUSE), "description": "返工/纠偏/续改/再审/常驻；前两种填 reason、entry"},
         "reason": {"type": "string", "enum": list(rework.REASONS)},
         "entry": {"type": "string", "description": "出错的入口"},
         "approach": {"type": "string", "description": "第三次退回起写换什么做法"},
         "attachments": LEAD_ATTACHMENTS,
         "memory": MEMORY_ARG,
         "approval": APPROVAL_ARG}}},
    {"name": "project_topic_fork",
     "description": "从已停话题分叉做另一件事（在跑的不行）；其余同 project_topic_start。",
     "input_schema": {"type": "object", "required": ["thread", "title", "prompt"], "properties": {
         "thread": {"type": "string", "description": "T 号；你自己的对话填“负责人”"},
         "title": {"type": "string"},
         "prompt": {"type": "string"},
         "attachments": LEAD_ATTACHMENTS,
         "memory": MEMORY_ARG}}},
    {"name": "project_topic_stop",
     "description": "停本专项话题（排队、在跑与待答问题一并收掉），续做用 project_topic_send。",
     "input_schema": {"type": "object", "required": ["thread"], "properties": {
         "thread": THREAD, "why": {"type": "string", "description": "停的原因"}}}},
    {"name": "project_note",
     "description": f"记专项进展（{limits.PROJECT_NOTE_ZI} 字内）。report=true 按风格发给用户，不会发的 kind 拒收；decision=true 记进决定日志。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": "结论一行加两三条短列表"},
         "report": {"type": "boolean"},
         "kind": {"type": "string", "enum": ["milestone", "thread", "note"], "description": "默认 note"},
         "decision": {"type": "boolean"}}}},
    PROJECT_ASK,
    PROJECT_ASK_CLOSE,
    {"name": "project_ask_butler",
     "description": "转管家（仅用户亲发/亲答轮）：归属不明、建专项、独立话题、周期任务。back=true 结果回收件箱。",
     "input_schema": {"type": "object", "required": ["ask", "why"], "properties": {
         "ask": {"type": "string", "description": "办什么（用户说法）"},
         "why": {"type": "string"},
         "context": {"type": "string"},
         "back": {"type": "boolean"}}}},
    {"name": "project_goal",
     "description": "写专项目标和完成标准（显示在网页标题下，不写进度）。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": f"一两句，{limits.LIMIT_PROJECT_GOAL.within_words(include_rule=True)}"}}}},
    {"name": "project_remember",
     "description": "记专项记忆：rule 规矩（最多 "
                    f"{limits.LEAD_RULE_MAX_COUNT} 条、共 {limits.LEAD_RULE_MAX_ZI} 字，超了合并）或 note 资料；不写机密。",
     "input_schema": {"type": "object", "required": ["kind", "text"], "properties": {
         "kind": {"type": "string", "enum": ["rule", "note"]},
         "title": {"type": "string", "description": f"标题，{limits.MEMORY_TITLE_CHARS} 字内"},
         "text": {"type": "string", "description": f"一句话，{limits.LIMIT_MEMORY_TEXT.within_words(include_rule=True)}"},
         "audience": {"type": "string", "enum": ["all", "lead", "topic"]}}}},
    {"name": "project_memory_revise",
     "description": "改专项记忆（id 为每行末尾 [] 里的短码）：update 改，supersede 替，retire 收历史；用户规矩不可改。",
     "input_schema": {"type": "object", "required": ["op", "id"], "properties": {
         "op": {"type": "string", "enum": ["update", "supersede", "retire"]},
         "id": {"type": "string"},
         "text": {"type": "string", "description": f"新正文，{limits.LIMIT_MEMORY_TEXT.within_words()}"},
         "kind": {"type": "string", "enum": ["rule", "note"]},
         "audience": {"type": "string", "enum": ["all", "lead", "topic"]},
         "by": {"type": "string", "description": "替代它的已有条短码"},
         "why": {"type": "string"}}}},
    {"name": "project_style",
     "description": "改汇报风格（只传改动项）：ask_only/milestones/each_thread/verbose。",
     "input_schema": {"type": "object", "properties": {
         "report": {"type": "string", "enum": ["ask_only", "milestones", "each_thread", "verbose"]},
         "detail": {"type": "string", "enum": ["一行", "简", "全"]}}}},
    {"name": "project_finish",
     "description": "目标达成、话题全结束后收尾；summary 作完成汇报发给用户。",
     "input_schema": {"type": "object", "required": ["summary"], "properties": {
         "summary": {"type": "string", "description": f"{limits.LIMIT_PROJECT_NOTE.within_words()}，第一行写结论，细节另起行"}}}},
)
# The lead's two tools of the question triage (always on with projects: ``lead_tools``; app/project/triage.py):
# a delegated member topic's low-risk single-choice question is held for the lead, which answers it or hands it back.
TRIAGE_TOOLS = (
    {"name": "project_answer",
     "description": "按已有决定答话题转来的同一问题，每题必答，多选用数组；拿不准用 project_escalate。",
     "input_schema": {"type": "object", "required": ["thread", "answers"], "properties": {
         "thread": THREAD,
         "answers": {"type": "object", "description": "题 id → 选项原文",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "project_escalate",
     "description": "把话题转来的选择题转回给用户答；尽量填 context、recommend 和 if_not。",
     "input_schema": {"type": "object", "required": ["thread", "why"], "properties": {
         "thread": THREAD, "why": {"type": "string"},
         "context": {"type": "string", "description": f"{limits.STOP_WHY_CHARS} 字内"},
         "recommend": {"type": "string", "description": "推荐的选项原文"},
         "if_not": {"type": "string", "description": "不选推荐的代价"}}}},
)
# 协作 (COVEY_COLLAB=1 in the server's environment): the lead keeps the project's 目标检查表.
COLLAB_ENV = "COVEY_COLLAB"
CHECKLIST_ITEM = {"type": "object", "properties": {
    "id": {"type": "string", "description": "新建不填"},
    "criterion": {"type": "string", "description": "新建必填"},
    "title": {"type": "string", "description": f"{limits.CHECKLIST_SHORT_TITLE_CHARS} 字内，新建必填"},
    "topic": {"type": "string", "description": "主交付话题 T 号"},
    "topics": {"type": "array", "maxItems": limits.CHECKLIST_TOPICS_MAX, "items": {"type": "string"}},
    "needs": {"type": "array", "maxItems": limits.CHECKLIST_NEEDS_MAX, "items": {"type": "string"}, "description": "依赖的条目 id"},
    "evidence": {"type": "string", "description": "done 必填"},
    "gap": {"type": "string"},
    # Not "": Gemini refuses a declaration with an empty enum value.
    "waiting_on": {"type": "string", "enum": ["owner", "none"]},
    "stage": {"type": "string", "enum": ["deployed", "none"]},
    "state": {"type": "string", "enum": ["open", "done", "blocked", "dropped"]}}}
ACTION_ITEM = {"type": "object", "properties": {
    "id": {"type": "string"},
    "title": {"type": "string", "description": "新建必填"},
    "note": {"type": "string", "description": f"{limits.ACTION_NOTE_CHARS} 字内"},
    "items": {"type": "array", "items": {"type": "string"}},
    "topics": {"type": "array", "items": {"type": "string"}},
    "state": {"type": "string", "enum": ["open", "dropped"]},
    # 核心主线 (core/project_actions.py MAINLINE): what the pack lists every turn and the loop wakes the lead for when stalled.
    "track": {"type": "string", "enum": ["mainline", "normal"]},
    "next_step": {"type": "string", "description": f"主线下一步，{limits.ACTION_NEXT_STEP_CHARS} 字内"},
    "paused_reason": {"type": "string", "description": f"有意暂停的原因，{limits.ACTION_PAUSED_CHARS} 字内，空串恢复"}}}
CHECKLIST_TOOLS = (
    {"name": "project_checklist",
     "description": "维护目标检查表的条目和动作，处理缺口用 close_gaps；不传参是查看。",
     "input_schema": {"type": "object", "properties": {
         "items": {"type": "array", "items": CHECKLIST_ITEM,
                   "description": f"增改条目（未满足最多 {limits.CHECKLIST_OPEN_MAX} 条，共最多 {limits.CHECKLIST_TOTAL_MAX} 条），改只写变动项"},
         "actions": {"type": "array", "items": ACTION_ITEM},
         "close_gaps": {"type": "array", "items": {"type": "object", "required": ["gap", "how"], "properties": {
             "gap": {"type": "string"},
             "how": {"type": "string", "description": "怎么处理的、依据"}}}}}}},
)
# 简报 (with COVEY_COLLAB=1): the goal's background, and a topic opened or fed on an action or an item.
ACTION_ARG = {"type": "string"}
ITEM_ARG = {"type": "string"}
BACKGROUND_ARG = {"type": "string", "description": f"{limits.PROJECT_BACKGROUND_CHARS} 字内"}
EVIDENCE = {"type": "array", "minItems": 1, "maxItems": limits.GROUNDS_MAX, "items": {"type": "string"},
            "description": "专项记忆短码或原话 msg:<消息 id>；负责人记的或失效的会被拒"}
EVIDENCE_NOTE = "必须写 evidence。"
# 话题优先 (COVEY_TOPIC_FIRST=1 in the server's environment, core/butler.py mcp_config hands it on; ``lead_tools``): a lead that
# finds one line only hands the project back as an ordinary topic, as the owner's 不要专项 on its card does
# (app/project/project_tools.py project_downgrade, app/project/project_clicks.py downgrade). Listed only then.
DOWNGRADE_TOOL = {
    "name": "project_downgrade",
    "description": "只有一条线时把专项降为普通话题：专项取消，话题自己做完；有两个以上话题时会拒绝。",
    "input_schema": {"type": "object", "required": ["why"], "properties": {
        "why": {"type": "string", "description": f"为什么只有一条线，{limits.TOPIC_WHY_CHARS} 字内"}}}}
TOPIC_FIRST_TOOLS = (DOWNGRADE_TOOL,)
# 负责人直连 (docs/projects.md): a lead finds another project in its own short directory and asks that project's lead
# directly, the butler out of the way (app/project/project_peers.py). The lead's projects_list is not the butler's: id, name,
# state and a line of goal, nothing of the other project's memory, notes or topics (app/butler/butler_projects.py
# ``lead_directory``). Who it may not reach, and when, is the tool's refusal to say: the room up front is all but taken.
LEAD_PROJECTS_LIST = {"name": "projects_list", "description": "别的专项：id、名字、状态、目标。",
                      "input_schema": {"type": "object", "properties": {}}}
PEER_SEND = {"name": "project_peer_send",
             "description": "直接找别的专项负责人：back=true 征询，答完交回；false 移交，仅用户在场轮。",
             "input_schema": {"type": "object", "required": ["pid", "ask"], "properties": {
                 "pid": {"type": "string", "description": "id 或名字"},
                 "ask": {"type": "string", "description": "背景写清"},
                 "back": {"type": "boolean", "default": False}}}}
PEER_TOOLS = (LEAD_PROJECTS_LIST, PEER_SEND)
PROJECT_NAMES = tuple(tool["name"] for tool in PROJECT_TOOLS + TRIAGE_TOOLS + CHECKLIST_TOOLS + TOPIC_FIRST_TOOLS) + (PEER_SEND["name"],)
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
START_WHEN = "需拆成几个话题跨天推进，或用户明说“开个专项”“转成专项”时填 true"
START_HOW = "：title 写专项名，prompt 写目标和完成标准，harness/model/effort 指负责人；拿不准不填"
START_PROJECT = {"type": "boolean", "description": START_WHEN + START_HOW}
# 话题优先: a project only for an end with several interlocking lines and one of the five reasons in butler rules.
OPEN_WHEN = "开专项填 true"
START_PROJECT_FIRST = {"type": "boolean", "description": OPEN_WHEN + START_HOW}
START_TOPICS = {"type": "array", "items": {"type": "string"},
                "description": "project=true 时要收进专项的话题 T 号"}
SEND_PROJECT = {"type": "boolean", "description": "需拆成几个话题跨天推进，或用户说“转成专项”“开个专项”时填 true（转为专项）；一般补充或拿不准不填"}
SEND_PROJECT_FIRST = {"type": "boolean", "description": "转成专项时填 true"}
BUTLER_PROJECT_TOOLS = (
    {"name": "projects_list",
     "description": "列出专项（id、名字、状态、话题 T 号、负责人最近记的一句）；快照里已有在做和收起的。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "project_send",
     "description": "把用户的话交给专项负责人（在跑的作补充，停了的开下一轮，收起的会重开）；专项里的话题只能经它转话。",
     "input_schema": {"type": "object", "required": ["pid", "text"], "properties": {
         "pid": {"type": "string", "description": "专项 id 或名字关键词"},
         "text": {"type": "string", "description": "交给负责人的话，用用户说法"},
         "attachments": SEND_ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "topics": {"type": "array", "items": {"type": "string"}, "description": "可选，要收进专项的已有话题 T 号"}}}},
)
# 话题优先 (``project_butler_tools`` ``first``): projects_list says each project's line of how it stands (app/butler/butler_projects.py),
# not the lead's last note.
LIST_NOTE, LIST_NOTE_FIRST = "负责人最近记的一句", "在做和停住的带一行现状"
assert LIST_NOTE in BUTLER_PROJECT_TOOLS[0]["description"]
# 整理专项 (COVEY_PROJECT_TIDY suggest or auto, with COVEY_PROJECTS=1; app/project/project_tidy.py): listed after the project tools.
TIDY_ENV = "COVEY_PROJECT_TIDY"
TIDY_TOOL = {
    "name": "projects_tidy",
    "description": "整理专项：后台重看现有专项和最近 7 天的话题，结果是私聊里一张“整理专项”卡（新建、合并、拆开、改名要用户在卡上点）；"
                   "告诉用户已经开始、结果发到私聊，不要自己列建议。",
    "input_schema": {"type": "object", "properties": {
        "scope": {"type": "string", "description": "只整理和这个词或专项 id 有关的，空是全部"}}}}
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
NOT_WOKEN = "话题结束不叫醒你：回执留在收件箱，下次再读。"
assert any(tool["name"] == "project_topic_start" and WOKEN in tool["description"] for tool in PROJECT_TOOLS)


def lead_tools(environ=None) -> tuple:
    """The lead's tools: always includes the two question triage tools (project_answer with ``evidence``, project_escalate);
    with COVEY_COLLAB=1 there also project_checklist and the 简报's arguments (``with_brief``). An ``environ`` without
    COVEY_PROJECT_AUTOWAKE=1 (the Bridge hands it on, core/butler.py mcp_config) has project_topic_start say no turn comes
    when its topic ends (NOT_WOKEN). With COVEY_TOPIC_FIRST on in ``environ``, project_downgrade last (TOPIC_FIRST_TOOLS)."""
    first = environ is not None and topic_first.enabled(environ)
    collab = environ is not None and env_flag(COLLAB_ENV, True, environ)
    asked = tuple(map(with_evidence, TRIAGE_TOOLS))
    tools = PROJECT_TOOLS
    if environ is not None and not env_flag(AUTOWAKE_ENV, True, environ):
        tools = tuple({**tool, "description": tool["description"].replace(WOKEN, NOT_WOKEN)}
                      if tool["name"] == "project_topic_start" else tool for tool in tools)
    return (tuple(tool for tool in TOOLS if tool["name"] in LEAD_SHARED) + (tuple(map(with_brief, tools)) if collab else tools)
            + PEER_TOOLS + (CHECKLIST_TOOLS if collab else ()) + asked + (TOPIC_FIRST_TOOLS if first else ()))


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
SECONDARY |= {"usage_report_send"}  # A picture asked for now and then: agy reads its schema when it calls it.
# A lead writes its goal once, remembers a rule and stops a topic now and then: agy reads their schemas when it calls them,
# which leaves the room project_ask and ``approval`` take (W1-A, WAVE12 C4: the up-front room had 42 bytes left).
SECONDARY |= {"project_goal", "project_remember",
              "project_topic_stop"}  # Stopping a member topic is as seldom as the butler's topic_stop, which is one too.
SECONDARY |= {"project_ask_close"}  # Seldom (a card the owner settled elsewhere): agy reads its schema when it calls it.
SECONDARY |= {DOWNGRADE_TOOL["name"]}  # 话题优先: at most once a project, in its first turns; agy reads its schema when it calls it.
SECONDARY |= {"project_escalate"}  # When a held question goes back to the owner.
SECONDARY |= {"project_topic_fork"}  # A lead forks a finished member topic occasionally; agy reads its schema when called.
SECONDARY |= {"project_ask_butler"}  # A lead hands out-of-project derived requests to the butler occasionally; agy reads its schema when called.
SECONDARY |= {PEER_SEND["name"]}  # A lead asks another project's lead now and then; agy reads its schema when called.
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
