"""跨角色检查点权限单一判定核心与正文跨角色宣称观察器（标准库与 core 层）。

- 权限硬检（``check_checkpoint_fields`` / ``check_checkpoint_bounce``）：由 ``covey checkpoint set`` 写入前入口
  （core/checkpoint_cli.py）与轮后结构化硬检（app/turns/handoff_bounce.py）共同调用，彻底消灭多处拷贝与口径漂移。
- 统计观察（``detect_unbacked_claim`` / ``observe_claim``）：仅记录“正文强宣称已发起跨角色咨询/转交但磁盘记录无对应动作”，
  不触发拦截退回。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from covey.core import butler, collab, projects, spaces, triage, turn_source
from covey.core.jobs import job_field
from covey.core.state import read_object
from covey.core.topics import load_topic

FIELD_COLLAB = "collab_ask"
FIELD_LEAD = "ask_lead"
FIELD_BUTLER = "ask_butler"
FIELDS = (FIELD_COLLAB, FIELD_LEAD, FIELD_BUTLER)

BOUNCE_FIELD = "handoff_bounce"
OBSERVE_FIELD = "handoff_claim_observe"

NOT_DIRECT = "not_direct"
RETRY_TURN = "retry_turn"
PROJECT_INACTIVE = "project_inactive"
TOPIC_NOT_ALLOWED = "topic_not_allowed"
FEATURE_OFF = "feature_off"

ANSWER_PREFIX = "answer-"
NOT_OWNER_ANSWER = ("main-", "lead-")
RETRY_COUNT_FIELDS = (
    "auto_retry",
    "auto_continue",
    "auto_resume",
    "auto_fault",
    "auto_idle",
    "auto_quota",
    "auto_total",
    "auto_since",
)

SOURCE_LABELS = {
    turn_source.LEAD: "负责人派活",
    turn_source.RELAY: "管家转交",
    turn_source.BRIDGE_WAKE: "Bridge 叫醒",
    turn_source.REPLY: "协作答复续接",
    turn_source.ASK: "协作只读咨询",
    turn_source.ANSWER_FOR: "代理作答续接",
    turn_source.WAKE: "负责人唤醒轮",
    turn_source.SCHEDULE: "周期任务",
    turn_source.PLUGIN_STEER: "插件后台补充",
    turn_source.HANDOVER: "转交管家轮",
}

FIELD_WORDS = {
    FIELD_COLLAB: "跨话题只读咨询（collab_ask）",
    FIELD_LEAD: "交给本专项负责人（ask_lead）",
    FIELD_BUTLER: "转交管家（ask_butler）",
}


@dataclass(frozen=True)
class FieldRefusal:
    """One disallowed cross-role checkpoint field and why Bridge will not send it."""

    field: str
    code: str
    reason: str
    hint: str

    def line(self) -> str:
        return f"{self.field}：{self.reason}；{self.hint}"


@dataclass(frozen=True)
class HandoffBounce:
    """Layer-1 structured checkpoint bounce payload matching question_bounce.rerun's contract."""

    reasons: tuple[str, ...]
    fields: tuple[str, ...]
    refusals: tuple[FieldRefusal, ...]

    def prompt(self) -> str:
        details = "\n".join(f"- {item.line()}" for item in self.refusals)
        clear_patch = "{" + ",".join(f'"{name}":null' for name in self.fields) + "}"
        return (
            "[Bridge 退回回复] 这条回复还没发给用户。本轮检查点里写了当前轮次不能发出的跨角色字段，Bridge 轮后无法代发：\n"
            f"{details}\n"
            f"请先运行 `covey checkpoint set '{clear_patch}'` 清除上述字段，"
            "再把这一轮的最终回复完整写一遍：去掉“已发起咨询 / 已转交 / 已通知”这类表述，"
            "把建议、待定项和交接内容客观写进结论与 next_step。"
        )

    @property
    def note(self) -> str:
        names = "、".join(self.fields)
        return f"回复先退回一次（检查点含本轮不可用的跨角色字段：{names}），修正后再发给你"


def is_retried(item) -> bool:
    """Whether ``item`` (job or record) is an automatic retry (limit/fault/policy)."""
    if item is None:
        return False
    if job_field(item, "policy_retry"):
        return True
    for name in RETRY_COUNT_FIELDS:
        raw = job_field(item, name)
        if not raw or isinstance(raw, bool):
            continue
        try:
            if float(raw) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def owner_answer(state_dir, message_id) -> bool:
    """Whether an unstamped ``answer-<token>`` turn came from the owner himself rather than butler/lead triage."""
    mid = str(message_id or "")
    token = mid.removeprefix(ANSWER_PREFIX) if mid.startswith(ANSWER_PREFIX) else ""
    if not state_dir or not token or "/" in token or token.startswith("."):
        return False
    try:
        question = read_object(Path(state_dir) / "questions" / (token + ".json"))
    except (OSError, ValueError):
        return False
    return (
        bool(question)
        and triage.state(question) != triage.ANSWERED
        and not str(question.get("answer_event") or "").startswith(NOT_OWNER_ANSWER)
    )


def source_label(item) -> str:
    """Human-readable Chinese label of why ``item`` is not an owner direct turn."""
    if is_retried(item):
        return "自动重试"
    kind = turn_source.kind(item)
    if kind in SOURCE_LABELS:
        return SOURCE_LABELS[kind]
    mid = str(job_field(item, "message_id") or "")
    if mid.startswith("main-"):
        return "管家或负责人派发"
    if mid.startswith("lead-"):
        return "负责人唤醒轮"
    if mid.startswith(ANSWER_PREFIX):
        return "非用户本人作答"
    return "非用户直发轮"


def has_field_value(cp: Mapping, name: str) -> bool:
    """Whether checkpoint ``cp`` holds a non-empty cross-role field ``name``."""
    raw = cp.get(name) if isinstance(cp, Mapping) else None
    if raw is None or raw is False:
        return False
    if isinstance(raw, str):
        return bool(raw.strip())
    if isinstance(raw, (list, dict)):
        return bool(raw)
    return True


def present_fields(cp: Mapping) -> tuple[str, ...]:
    """Cross-role fields present with a non-empty value in checkpoint ``cp``, in canonical order."""
    if not isinstance(cp, Mapping):
        return ()
    return tuple(name for name in FIELDS if has_field_value(cp, name))


def _is_direct_core(job_record, state_dir="", allow_legacy_answer: bool = False) -> bool:
    if job_record is None or is_retried(job_record):
        return False
    if turn_source.level(job_record) == turn_source.LEVEL_OWNER and turn_source.behavior(job_record).owner_words:
        return True
    if allow_legacy_answer and turn_source.of(job_record) is None:
        return owner_answer(state_dir, job_field(job_record, "message_id"))
    return False


def core_agent_chat(
    state_dir,
    chat_id: str,
    *,
    group=None,
    harness_config=None,
    owner_id: str = "",
) -> bool:
    """Core-layer counterpart of ``app/access.py Access.agent_chat`` sharing ``core/spaces.py`` rules.

    Supports primary space, Feishu & external channel chats (``owner-identity.json`` / ``owner-chat.json``),
    owner alt accounts (``owner-chats.json``), and personal groups (``harnesses.json`` ``spaces.personal_groups``,
    or recorded ``spaces/<hash>.json`` kind when no config file was passed). Rejects team/proxy groups and unknown
    chats whenever any owner space is recorded on disk; preserves minimal synthetic test fallback when state has none.
    """
    chat = str(chat_id or "").strip()
    if not chat:
        return False
    if not state_dir:
        return True
    settings, has_config = spaces.load_settings(harness_config)
    space_rec = spaces.read_space(Path(state_dir), chat)
    if has_config:
        effective = settings
    elif space_rec.get("kind") == spaces.PERSONAL:
        effective = spaces.Settings(personal_groups=frozenset({chat}))
    else:
        effective = spaces.DEFAULT
    private_chats = spaces.owner_private_chats(state_dir, settings if has_config else None, owner_id)
    if spaces.is_agent_chat(effective, chat, private_chats, group):
        return True
    if chat in effective.personal_groups:
        return False
    if space_rec.get("kind") in (spaces.TEAM, spaces.PROXY):
        return False
    if private_chats or effective.personal_groups:
        return False
    return group is not True


def topic_allowed_core(
    state_dir,
    topic_id: str,
    chat_id: str,
    *,
    group=None,
    harness_config=None,
    owner_id: str = "",
) -> bool:
    """Core-layer topic eligibility check aligned with ``butler_asks.topic_ok`` / ``access.agent_chat``."""
    if not topic_id or collab.is_channel(topic_id):
        return False
    if butler.is_butler_topic(topic_id, chat_id):
        return False
    if state_dir and projects.is_lead_topic(Path(state_dir), topic_id, str(chat_id or "") or None):
        return False
    if state_dir:
        if not core_agent_chat(state_dir, chat_id, group=group, harness_config=harness_config, owner_id=owner_id):
            return False
        try:
            if load_topic(Path(state_dir), topic_id).get("proxy"):
                return False
        except (OSError, ValueError):
            return False
    return True


def _hint_for(field: str, code: str) -> str:
    if code == PROJECT_INACTIVE:
        return "如需跨话题协助或转交，请按本轮可用规则改用其他方式，或在正文写清建议"
    if field == FIELD_LEAD:
        return "请直接把结论、取舍建议和下一步写进正文与 next_step 交回负责人，或等用户在话题里发话后再发起"
    if field == FIELD_BUTLER:
        return "请把需要转交的建议写进正文与 next_step，等用户在话题里发话后再转交"
    return "请把需要咨询的问题写进正文与 next_step，交回负责人处理或等用户在话题里发话后再发起"


def check_checkpoint_fields(
    fields: Iterable[str],
    *,
    state_dir,
    topic_id: str,
    chat_id: str,
    job_record,
    direct_collab: bool | None = None,
    direct_ask: bool | None = None,
    agent_chat_private: bool | None = None,
    topic_allowed: bool | None = None,
    harness_config=None,
) -> tuple[FieldRefusal, ...]:
    """Single permission check for cross-role checkpoint fields (``collab_ask``, ``ask_lead``, ``ask_butler``).

    Used both by ``covey checkpoint set`` (``core/checkpoint_cli.py``) and post-turn structured hard check
    (``app/turns/handoff_bounce.py``). When called from the app layer, callers pass the authoritative access-checked
    booleans so every consumer shares the exact same verdict.
    """
    selected = tuple(name for name in FIELDS if name in set(fields))
    if not selected:
        return ()
    retried_now = is_retried(job_record)
    kind = turn_source.kind(job_record) if job_record is not None else turn_source.LEGACY
    label = source_label(job_record)
    collab_ok = (
        direct_collab
        if direct_collab is not None
        else _is_direct_core(job_record, state_dir=state_dir, allow_legacy_answer=False)
    )
    ask_ok = (
        direct_ask
        if direct_ask is not None
        else _is_direct_core(job_record, state_dir=state_dir, allow_legacy_answer=True)
    )
    base_topic_ok = (
        topic_allowed
        if topic_allowed is not None
        else topic_allowed_core(state_dir, topic_id, chat_id, group=None, harness_config=harness_config)
    )
    if agent_chat_private is not None:
        private_ok = base_topic_ok and bool(agent_chat_private)
    elif topic_allowed is not None:
        private_ok = base_topic_ok
    else:
        private_ok = base_topic_ok and core_agent_chat(
            state_dir, chat_id, group=False, harness_config=harness_config,
        )

    refusals: list[FieldRefusal] = []
    for name in selected:
        if name == FIELD_COLLAB:
            if not turn_source.enabled():
                refusals.append(FieldRefusal(name, FEATURE_OFF, "当前未开启多参与者协作，Bridge 不会发起 collab_ask", _hint_for(name, FEATURE_OFF)))
                continue
            if kind == turn_source.REPLY:
                if not private_ok:
                    refusals.append(FieldRefusal(name, TOPIC_NOT_ALLOWED, "当前话题不支持发起协作澄清", _hint_for(name, TOPIC_NOT_ALLOWED)))
                continue
            if retried_now:
                refusals.append(FieldRefusal(name, RETRY_TURN, "本轮是自动重试轮，Bridge 不会发起 collab_ask（只有用户亲自发来或作答的那一轮才会发起）", _hint_for(name, RETRY_TURN)))
                continue
            if not collab_ok:
                refusals.append(FieldRefusal(name, NOT_DIRECT, f"本轮不是用户亲自发来或作答的轮次（来源：{label}），Bridge 不会发起 collab_ask", _hint_for(name, NOT_DIRECT)))
                continue
            if not private_ok:
                refusals.append(FieldRefusal(name, TOPIC_NOT_ALLOWED, "仅支持在用户私聊的普通话题或专项子话题中发起 collab_ask", _hint_for(name, TOPIC_NOT_ALLOWED)))
        elif name == FIELD_LEAD:
            if not projects.enabled():
                refusals.append(FieldRefusal(name, FEATURE_OFF, "当前未开启专项功能，Bridge 不会转发 ask_lead", _hint_for(name, FEATURE_OFF)))
                continue
            if retried_now:
                refusals.append(FieldRefusal(name, RETRY_TURN, "本轮是自动重试轮，Bridge 不会转发 ask_lead（只有用户亲自发来或作答的那一轮才转）", _hint_for(name, RETRY_TURN)))
                continue
            if not ask_ok:
                refusals.append(FieldRefusal(name, NOT_DIRECT, f"本轮不是用户亲自发来或作答的轮次（来源：{label}），Bridge 不会转发 ask_lead", _hint_for(name, NOT_DIRECT)))
                continue
            if not base_topic_ok:
                refusals.append(FieldRefusal(name, TOPIC_NOT_ALLOWED, "当前话题类型不支持转发 ask_lead", _hint_for(name, TOPIC_NOT_ALLOWED)))
                continue
            if not state_dir or not projects.active_member(Path(state_dir), topic_id, chat_id):
                refusals.append(FieldRefusal(name, PROJECT_INACTIVE, "当前话题不在活跃专项里，Bridge 不会转发 ask_lead", _hint_for(name, PROJECT_INACTIVE)))
        elif name == FIELD_BUTLER:
            if not (projects.enabled() and butler.enabled()):
                refusals.append(FieldRefusal(name, FEATURE_OFF, "当前未开启管家或专项转交，Bridge 不会转发 ask_butler", _hint_for(name, FEATURE_OFF)))
                continue
            if retried_now:
                refusals.append(FieldRefusal(name, RETRY_TURN, "本轮是自动重试轮，Bridge 不会转发 ask_butler（只有用户亲自发来或作答的那一轮才转）", _hint_for(name, RETRY_TURN)))
                continue
            if not ask_ok:
                refusals.append(FieldRefusal(name, NOT_DIRECT, f"本轮不是用户亲自发来或作答的轮次（来源：{label}），Bridge 不会转发 ask_butler", _hint_for(name, NOT_DIRECT)))
                continue
            if not base_topic_ok:
                refusals.append(FieldRefusal(name, TOPIC_NOT_ALLOWED, "当前话题类型不支持转发 ask_butler", _hint_for(name, TOPIC_NOT_ALLOWED)))
    return tuple(refusals)


def check_checkpoint_bounce(
    cp: Mapping,
    *,
    state_dir,
    topic_id: str,
    chat_id: str,
    job_record,
    direct_collab: bool | None = None,
    direct_ask: bool | None = None,
    agent_chat_private: bool | None = None,
    topic_allowed: bool | None = None,
) -> HandoffBounce | None:
    """Return a Layer-1 ``HandoffBounce`` when checkpoint ``cp`` carries any disallowed cross-role field, else None."""
    fields = present_fields(cp)
    if not fields:
        return None
    refusals = check_checkpoint_fields(
        fields,
        state_dir=state_dir,
        topic_id=topic_id,
        chat_id=chat_id,
        job_record=job_record,
        direct_collab=direct_collab,
        direct_ask=direct_ask,
        agent_chat_private=agent_chat_private,
        topic_allowed=topic_allowed,
    )
    if not refusals:
        return None
    reasons = tuple(dict.fromkeys(item.code for item in refusals))
    bad_fields = tuple(item.field for item in refusals)
    return HandoffBounce(reasons=reasons, fields=bad_fields, refusals=refusals)


# Layer-2 observe-only detector: records strong plain-text claims of having initiated a cross-role consult/handover
# when structured disk ledgers show no backing action. Never bounces replies in observation mode.
_DETAILS_RE = re.compile(r"<details\b[^>]*>.*?</details>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_QUOTE_LINE_RE = re.compile(r"(?m)^[ \t]*>.*$")
_INLINE_QUOTE_RE = re.compile(r"“[^”\n]{1,120}”|「[^」\n]{1,120}」|\"[^\"\n]{1,120}\"")
_SENT_SPLIT_RE = re.compile(r"[。！？!\n]+")

_NEG_OR_HYPO_RE = re.compile(
    r"(?:未|没|没有|尚未|暂未|未能|不会|不再|不用|无需|不需|不建议|暂不|不要|别)(?:向|给|找|请|发起|发出|转交|转给|交给|发送|发给|同步|通知|派)"
    r"|如果|若是|假如|一旦|会导致|方案(?:是|为)|改为|改成|设计为|逻辑是|机制是|规则(?:是|要求)|演示|示例|用例|单测|回归测试|报错|误报|误标|漏判|缺陷|修复了|修好了|问题在于"
)
_PAST_RE = re.compile(
    r"上一轮|上轮|此前|之前|前面已|昨日|昨天|上周|已于\s*\d|上次|原已|原本已|本来就|本就|已经处理过|按你选的已经|已经发过|已报过|早前"
)
_THIRD_PARTY_RE = re.compile(
    r"(?:用户|对方|对端|管家|负责人|Bridge|系统|插件|网页|卡片|前端|后端|脚本|T\d{2,5})\s*(?:刚|刚才|刚刚|已|已经|说|表示|回复|回|在|将|把|会|可|自动)?"
    r"(?:已|已经)(?:向|给|找|请|发起|发出|转交|转给|交给|发给|同步|通知|派|交回)"
)
_NORMAL_HAND_BACK_RE = re.compile(
    r"(?:结论|报告|结果|方案|排查|审查|复审|核验|收尾|资产|产物|待定项|取舍|建议|工作|任务|清单|评审事实|本轮|全部|以上|上述|改动|补丁|文档|状态|现况)"
    r"[^，。；;\n]{0,20}已(?:经)?(?:全部)?(?:留档|整理|汇总)?(?:交回|转回|交给)(?:本?专项)?负责人"
    r"|已(?:经)?(?:将|把)[^，。；;\n]{1,28}(?:结论|报告|结果|方案|事实|待定项|取舍|交付|产物|试卡|审查|复审)[^，。；;\n]{0,16}(?:留档)?(?:交回|转回|交给)(?:本?专项)?负责人"
    r"|(?:已交回|交回)(?:本?专项)?负责人(?:汇总|收口|推进|安排|统筹|定夺|续推|处理)?$"
)
_LOCAL_OPS_RE = re.compile(
    r"已(?:经)?(?:提交|推送|变基|合入|合并)(?:到|至|进)?[^，。；;\n]{0,14}(?:分支|主干|main|master|MR|PR|队列)"
    r"|已(?:经)?(?:登记|写进|写入|记录|补录)(?:进|到|至)?[^，。；;\n]{0,10}(?:检查点|本地报告|记忆|专项记忆|专项资料|检查表|简报)"
    r"|已(?:经)?同步(?:更新|写入|记进|补齐|补上|修订|记录|变基|附在|挂载|核验|对齐|补跑|接入)"
)
_ATTRIBUTIVE_RE = re.compile(r"刚派出的\s*T\d{2,5}|已派出的\s*T\d{2,5}")

_TARGET = r"(?:专项(?:「[^」\n]{1,24}」)?|负责人|管家|T\d{3,5}|对端|对方负责人|另一(?:个)?专项|别的专项)"
_STRONG_CLAIM_RE = re.compile(
    r"(?:^|[，,;；\s*])(?:我|本轮|这边|这里)?(?:已|已经|刚|刚刚|正|正在)(?:同步|直接|正式|重新|立即|立刻|先|按[^，,]{1,10})?"
    r"(?:向|找|请|联系|咨询|征询|通知|同步给|转交给?|转给|发给|发送给|提交给|委托给?|交给)"
    r"[^，。；;\n]{0,18}" + _TARGET
    + r"(?:[^，。；;\n]{0,16}(?:发起|咨询|协助|复核|复审|审查|核查|排查|处理|跟进|对齐|同步|通知|确认|另开|派|发|切回|接手))?"
    r"|"
    r"(?:^|[，,;；\s*])(?:我|本轮|这边|这里)?(?:已|已经|刚|刚刚)(?:正式|直接|重新|同步|按[^，,]{1,10})?"
    r"(?:发起|发出|另派|派出|派发)(?:了)?[^，。；;\n]{0,16}(?:跨专项|只读咨询|咨询|协作|转交|征询|并行子话题|独立话题|只读话题|审阅话题|审查话题|T\d{3,5})"
    r"|"
    r"(?:^|[，,;；\s*])(?:我|本轮|这边|这里)?(?:已|已经|刚|刚刚)(?:把|将)[^，。；;\n]{1,30}"
    r"(?:转交给?|转给|发给|发送给|同步给|通知给|交给)[^，。；;\n]{0,18}" + _TARGET
)
_EXEMPT_SEG_RE = re.compile(r"已(?:向|给)用户|下一个.{0,8}话题")


def detect_unbacked_claim(reply: str, *, role: str, turn_source_kind: str, job_key: str = "") -> tuple[bool, str]:
    """Detect strong plain-text claims of initiating a cross-role consult/handover in ``reply``."""
    if role == "lead" and (turn_source_kind == turn_source.WAKE or str(job_key or "").startswith("peer-")):
        return False, ""
    if role == "collab_channel":
        return False, ""
    raw = str(reply or "").strip()
    if not raw:
        return False, ""
    text = _DETAILS_RE.sub("\n", raw)
    text = _FENCE_RE.sub("\n", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(" ", text)
    text = _QUOTE_LINE_RE.sub("", text)
    unquoted = _INLINE_QUOTE_RE.sub(" ", text)
    for sent in _SENT_SPLIT_RE.split(unquoted):
        cleaned = sent.strip()
        if not cleaned:
            continue
        if _NEG_OR_HYPO_RE.search(cleaned) or _PAST_RE.search(cleaned) or _THIRD_PARTY_RE.search(cleaned):
            continue
        if role == "topic" and _NORMAL_HAND_BACK_RE.search(cleaned):
            continue
        if _LOCAL_OPS_RE.search(cleaned) or _ATTRIBUTIVE_RE.search(cleaned):
            continue
        match = _STRONG_CLAIM_RE.search(cleaned)
        if match:
            seg = match.group(0).strip()
            if _EXEMPT_SEG_RE.search(seg):
                continue
            return True, seg
    return False, ""


def observe_claim(
    reply: str,
    *,
    role: str,
    turn_source_kind: str,
    job_key: str = "",
    backed: bool = False,
) -> dict | None:
    """Return an observe-only record when ``reply`` makes an unbacked cross-role send claim; None otherwise."""
    if backed:
        return None
    hit, seg = detect_unbacked_claim(reply, role=role, turn_source_kind=turn_source_kind, job_key=job_key)
    if not hit:
        return None
    clipped = seg if len(seg) <= 120 else seg[:119].rstrip() + "…"
    return {
        "claimed": True,
        "backed": False,
        "role": str(role or ""),
        "kind": str(turn_source_kind or ""),
        "match": clipped,
    }
