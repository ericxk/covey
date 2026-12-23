"""Web co-creation branch operations: distill conclusion, merge back to origin topic, and one-click discard.

Keeps distillation 100% uniform across Claude Code, Codex, and Antigravity by reusing ``switch_handoff`` conversation
rendering + latest checkpoint + optional backend ``session_digest`` (zero native session fork) and calling
``assist.ask(assist.BRANCH_DISTILL, ...)`` with a deterministic rule-based fallback so an editable 300-600 char draft
is always returned even when the assist model is disabled or unavailable.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app import assist
from covey.app.butler import branching, track_judge
from covey.app.butler.track_judge import Failed
from covey.app.launch import switch_handoff
from covey.app.panels import bg_commands, pins
from covey.app.turns import auto_retry
from covey.app.web import web_files
from covey.core import assist as assist_records
from covey.core import branch_context, memory_words, projects, revisits, topic_pins, web_sync
from covey.core.butler import is_butler_root_or_track
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import topic_job_records, upsert_job_record
from covey.core.statuses import NOT_ENDED
from covey.core.store import directory_store, transition_question
from covey.core.topics import load_topic, topic_number, topic_title

LOG = logging.getLogger(__name__)
DISTILL_SECONDS = 50.0
CORPUS_MAX_CHARS = 16000
DISTILL_HARD_MAX_CHARS = 1200
FALLBACK_TARGET_CHARS = 560
IMMEDIATE_DEDUP_SECONDS = 30.0

# Path & secret redaction patterns (preserve newlines & indentation; handle CJK-adjacent paths, ~/, file://, Windows C:\ and D:/)
_FILE_URL_RE = re.compile(r"file://+[^\s,，。；;：:)\]）】\"'<>`\u4e00-\u9fff]+", re.I)
_URL_CRED_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,15}://)([^/\s@\"'<>`]+)@")
_URL_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:token|access_token|api[_-]?key|secret|password|passwd|pwd|auth|key)=)([^&\s\"'<>`#]+)"
)
_UNIX_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])/(?:mnt|home|Users|etc|usr|var|tmp|opt|srv|private|data|workspace|root)"
    r"(?:/[^/\s,，。；;：:)\]）】\"'<>`\u4e00-\u9fff]+)+"
)
_TILDE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])~(?:/[^\s,，。；;：:)\]）】\"'<>`\u4e00-\u9fff]+)+")
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z]:[/\\](?:[^\s,，。；;：:)\]）】\"'<>`\u4e00-\u9fff]+)")
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|-----|$)",
    re.I,
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:proxy-)?authorization)(\s*[=:]\s*)"
    r"(?:(?:Bearer|Basic|Digest)\s+)?[A-Za-z0-9._~+/=-]{6,}"
)
_BEARER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(Bearer|Basic|Digest)(\s+)[A-Za-z0-9._~+/=-]{8,}"
)
_QUOTED_COOKIE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:[\"'])?(?:set-)?cookie(?:[\"'])?\s*[=:]\s*)"
    r"([\"'])([A-Za-z0-9_.-]+=[^\"'\n]+)\2"
)
_COOKIE_HEADER_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])((?:set-)?cookie)(\s*[=:]\s*)"
    r"(?:[A-Za-z0-9_.-]+=[^;\s,\"'}\]]+(?:\s*;\s*[A-Za-z0-9_.-]+(?:=[^;\s,\"'}\]]+)?)*)"
)
_SECRET_KEY_NAME = (
    r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|credentials?|auth[_-]?(?:key|token))"
)
_QUOTED_PAIR_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_.-])((?:[\"'])?[A-Za-z0-9_.-]*{_SECRET_KEY_NAME}(?:[\"'])?\s*[=:]\s*)"
    r"([\"'])([A-Za-z0-9._~+/=!@#$%^&*:-]{6,})\2"
)
_PLAIN_PAIR_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]*{_SECRET_KEY_NAME}\s*[=:]\s*)"
    r"(?![\"'])([A-Za-z0-9._~+/=!@#$%^&*:-]{6,})"
)
_EXTRA_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-(?:proj-|live-|test-|ant-)?[A-Za-z0-9_-]{12,}"
    r"|gh[pousr]_[A-Za-z0-9_]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}"
    r"|cli_[A-Za-z0-9]{12,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"
    r")(?![A-Za-z0-9_-])"
)
# Only Crockford base32 Covey short codes (no I/L/O/U); exclude common English bracket tags like [READY]/[DRAFT].
_CROCKFORD_CODE = r"[RDN][0-9A-HJKMNP-TV-Z]{4}"
_MEM_BRACKET_RE = re.compile(rf"[ \t]*\[({_CROCKFORD_CODE}(?:[\s,，、]+{_CROCKFORD_CODE})*)\]")
_MEM_PAREN_RE = re.compile(rf"[（(]\s*(?:按|见|据|依|参见|对应)\s*{_CROCKFORD_CODE}(?:[\s,，、]+{_CROCKFORD_CODE})*\s*[）)]")
_COMMON_BRACKET_WORDS = frozenset({
    "READY", "DRAFT", "RETRY", "RESET", "ROUTE", "RANGE", "DELTA", "DELAY", "DEPTH", "NODES",
    "NAMED", "NEWER", "DRIFT", "DRIVE", "DRAIN", "DREAM", "DRESS", "NANOS", "RATES", "RATIO",
    "RANKS", "RAISE", "RAPID", "REACH", "REACT", "READS", "REFER", "REGEX", "REPLY", "RERUN",
})

DISTILL_SYSTEM = (
    "你是研发同事的支线结论提炼助手。请把用户在支线话题里探索的多轮对话与检查点整理成一段可直接并回原话题的可编辑中文结论草稿。\n"
    "要求：\n"
    "1. 长度控制在 300 到 600 个汉字左右，直接输出纯文本/轻量要点，不要外层代码块，不要寒暄或免责声明。\n"
    "2. 结构清晰，按顺序写清：① 核心结论；② 关键依据、验证结果或涉及的文件短名；③ 建议原话题采纳的下一步或未决风险。\n"
    "3. 只写对话与检查点里真实出现的事实和数字，不编造，不贴本机绝对路径、密钥令牌或内部记忆短码（文件路径只写短名或仓库内相对路径）。\n"
    "4. 用平实自然的同事大白话，减少套话。"
)


def _shorten_path_str(raw: str) -> str:
    cleaned = raw.replace("\\", "/").rstrip("/")
    if cleaned.lower().startswith("file://"):
        cleaned = cleaned[7:]
    parts = [p for p in cleaned.split("/") if p and not p.endswith(":")]
    if not parts:
        return "文件"
    # Strip /home/<user> and /Users/<user> prefixes so local usernames never leak (two-segment home dir becomes "~").
    if parts[0].lower() in {"home", "users"}:
        if len(parts) <= 2:
            return "~"
        parts = parts[2:]
    elif len(parts) == 2 and parts[0].lower() in {"~", "etc", "root", "mnt", "var", "tmp", "private"}:
        return parts[-1]
    return "/".join(parts[-2:]) if len(parts) >= 2 else parts[-1]


def _clip_multiline(text: str, limit: int) -> str:
    clean = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if len(clean) <= limit:
        return clean
    if limit <= 1:
        return "…"
    return clean[: limit - 1].rstrip() + "…"


def _strip_memory_codes(text: str, state_dir: Path | None) -> str:
    work = memory_words.shown(text, state_dir) if state_dir is not None else text

    def _drop_bracket(m: re.Match) -> str:
        tokens = [tok for tok in re.split(r"[\s,，、]+", m.group(1).strip()) if tok]
        if tokens and all(tok not in _COMMON_BRACKET_WORDS for tok in tokens):
            return ""
        return m.group(0)

    work = _MEM_BRACKET_RE.sub(_drop_bracket, work)
    return _MEM_PAREN_RE.sub("", work)


def _desensitize(text: str, state_dir: Path | None = None) -> str:
    """Scrub secrets, private keys, URL credentials, tokens, memory shortcodes, and local paths while preserving indentation."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    work = _PEM_BLOCK_RE.sub("[已隐藏私钥]", raw)
    work = _URL_CRED_RE.sub(r"\1[已隐藏]@", work)
    work = _URL_SECRET_QUERY_RE.sub(r"\1[已隐藏]", work)
    work = _AUTH_HEADER_RE.sub(r"\1\2[已隐藏]", work)
    work = _BEARER_RE.sub(r"\1\2[已隐藏]", work)
    work = _QUOTED_COOKIE_RE.sub(r"\1\2[已隐藏]\2", work)
    work = _COOKIE_HEADER_RE.sub(r"\1\2[已隐藏]", work)
    work = _QUOTED_PAIR_RE.sub(r"\1\2[已隐藏]\2", work)
    work = _PLAIN_PAIR_RE.sub(r"\1[已隐藏]", work)
    work = _EXTRA_TOKEN_RE.sub("[已隐藏]", work)
    work = _strip_memory_codes(work, state_dir)
    work = _FILE_URL_RE.sub(lambda m: _shorten_path_str(m.group(0)), work)
    work = _WIN_PATH_RE.sub(lambda m: _shorten_path_str(m.group(0)), work)
    work = _TILDE_PATH_RE.sub(lambda m: _shorten_path_str(m.group(0)), work)
    work = _UNIX_ABS_RE.sub(lambda m: _shorten_path_str(m.group(0)), work)
    # Preserve leading indentation for code blocks & nested Markdown lists; trim trailing spaces and blank edge lines.
    lines = [ln.rstrip() for ln in work.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _is_registered_lead(state_dir: Path, chat: str, topic_id: str, data: dict) -> bool:
    proj = data.get("project") if isinstance(data.get("project"), dict) else {}
    if proj.get("role") == projects.LEAD:
        return True
    if projects.lead_record(state_dir, topic_id, chat):
        return True
    return any(
        topic_id in (str(rec.get("lead_topic_id") or ""), str(rec.get("former_lead_topic_id") or ""))
        for rec in projects.containers(state_dir, chat, readonly=True)
    )


def _load_branch(state_dir: Path, chat: str, topic_id: str, *, allow_discarded: bool = False) -> tuple[dict, dict]:
    try:
        branch_context.pending_path(state_dir, topic_id)
    except ValueError:
        raise ValueError("支线话题编号不合法") from None
    if is_butler_root_or_track(topic_id, chat):
        raise ValueError("管家对话不是支线话题")
    try:
        data = load_topic(state_dir, topic_id)
    except (OSError, ValueError):
        raise ValueError("支线话题不存在或无法读取") from None
    if not isinstance(data, dict) or data.get("chat_id") != chat:
        raise ValueError("支线话题不认识，或不在你的私聊里")
    if bool(data.get("main_thread")) or bool(data.get("proxy")) or bool(data.get("answer_only")):
        raise ValueError("这个话题不支持支线操作")
    if _is_registered_lead(state_dir, chat, topic_id, data):
        raise ValueError("专项负责人对话不支持作为支线操作")
    if str(data.get("retired") or "").strip():
        raise ValueError("已停用的话题不能执行支线操作")
    branch_meta = data.get("branch") if isinstance(data.get("branch"), dict) else {}
    if not allow_discarded and branch_meta.get("state") == "discarded":
        raise ValueError("这条支线已经舍弃归档，不能再提炼或并回")
    branched = data.get("branched_from")
    if not isinstance(branched, dict) or not str(branched.get("key") or "").strip():
        raise ValueError("这不是从原话题另开的支线话题")
    return data, branched


def _validate_origin(state_dir: Path, chat: str, origin_key: str, *, source_topic_id: str = "") -> str:
    """What the origin is called (app/butler/branching.py ``name_of``) when a branch's conclusion may go back to it: a topic of the
    chat, the butler's conversation, or the lead's of a project still on; ValueError says why not."""
    try:
        branch_context.pending_path(state_dir, origin_key)
    except ValueError:
        raise ValueError("原话题不合法，不能直接并回") from None
    if source_topic_id and origin_key == source_topic_id:
        raise ValueError("支线不能把自己并回给自己")
    try:
        origin = load_topic(state_dir, origin_key)
    except (OSError, ValueError):
        raise ValueError("原话题不存在或无法读取") from None
    if not isinstance(origin, dict) or origin.get("chat_id") != chat:
        raise ValueError("原话题不认识，或不在你的私聊里")
    kind = branching.kind_of(state_dir, chat, origin_key, origin)
    if bool(origin.get("proxy")) or bool(origin.get("answer_only")) or (origin.get("main_thread") and kind != branching.BUTLER):
        raise ValueError("原话题不支持接收支线并回")
    if str(origin.get("retired") or "").strip():
        raise ValueError("原话题已停用，不能并回")
    origin_branch = origin.get("branch") if isinstance(origin.get("branch"), dict) else {}
    if origin_branch.get("state") == "discarded":
        raise ValueError("原话题已被舍弃归档，不能并回")
    if not kind:
        raise ValueError("原来的负责人对话已经封存，不能并回")
    if kind == branching.LEAD:
        record = projects.lead_record(state_dir, origin_key, chat)
        if projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError("原来的专项已经结束，不能并回")
    return branching.name_of(kind, topic_number(state_dir, origin_key))


def _latest_checkpoint_summary(state_dir: Path, topic_id: str, chat: str) -> dict:
    records = topic_job_records(state_dir, topic_id, readonly=True, chat_id=chat)
    if not records:
        return {}
    records.sort(key=lambda r: int(r.get("job_id") or 0))
    for rec in reversed(records):
        cp_path = str(rec.get("checkpoint_path") or "").strip()
        if not cp_path:
            continue
        cp = read_checkpoint(Path(cp_path))
        if isinstance(cp, dict) and cp:
            return cp
    return {}


def _topic_session_id(state_dir: Path, topic_id: str, topic_data: dict, *, env=None) -> str:
    direct = str(topic_data.get("session_id") or "").strip()
    if direct:
        return direct
    topic_dir = state_dir / "topics" / topic_id
    harness_id = str(topic_data.get("harness_id") or "").strip()
    apps = getattr(getattr(env, "topics", None), "apps", None) or {}
    app = apps.get(harness_id)
    spec_file = str(getattr(getattr(app, "spec", None), "session_filename", "") or "").strip()
    candidates: list[str] = []
    if spec_file:
        candidates.append(spec_file)
    if harness_id:
        candidates.append(f"{harness_id}_session_id")
    candidates.extend(("agy_session_id", "claude_session_id", "codex_session_id", "dsh_session_id", "acp_session_id"))
    seen: set[str] = set()
    for name in candidates:
        if not name or name in seen:
            continue
        seen.add(name)
        p = topic_dir / name
        try:
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            continue
    records = topic_job_records(state_dir, topic_id, readonly=True)
    records.sort(key=lambda r: int(r.get("job_id") or 0))
    for rec in reversed(records):
        sid = str(rec.get("session_id") or "").strip()
        if sid:
            return sid
    return ""


def _session_digest_note(env, state_dir: Path, topic_id: str, topic_data: dict) -> str:
    harness_id = str(topic_data.get("harness_id") or "").strip()
    apps = getattr(getattr(env, "topics", None), "apps", None) or {}
    app = apps.get(harness_id)
    backend = getattr(getattr(app, "harness", None), "backend", None)
    fn = getattr(backend, "session_digest", None)
    if not callable(fn):
        return ""
    topic_dir = state_dir / "topics" / topic_id
    spec_file = str(getattr(getattr(app, "spec", None), "session_filename", "") or "").strip()
    session_file = spec_file or (f"{harness_id}_session_id" if harness_id else "session_id")
    ctx = SimpleNamespace(
        state_dir=state_dir,
        topic_id=topic_id,
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / session_file,
        workdir=Path(str(topic_data.get("workdir") or state_dir)),
        options={},
    )
    session_id = _topic_session_id(state_dir, topic_id, topic_data, env=env)
    try:
        params = [
            p for p in inspect.signature(fn).parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(params) >= 3:
            raw = fn(ctx, session_id, 2000)
        elif len(params) == 2:
            raw = fn(ctx, session_id)
        else:
            raw = fn(ctx)
        return _clip_multiline(_desensitize(str(raw or ""), state_dir), 2000)
    except Exception as exc:  # noqa: BLE001 - optional trajectory supplement
        LOG.warning("branch distill session_digest unavailable topic=%s: %s", topic_id[:12], type(exc).__name__)
        return ""


def _build_corpus(env, state_dir: Path, chat: str, topic_id: str, topic_data: dict, branched: dict) -> tuple[str, int, str]:
    topic_dir = state_dir / "topics" / topic_id
    ctx = SimpleNamespace(
        state_dir=state_dir,
        topic_id=topic_id,
        history_path=topic_dir / "history.jsonl",
        workdir=Path(str(topic_data.get("workdir") or state_dir)),
    )
    switches = topic_data.get("switches") if isinstance(topic_data.get("switches"), list) else []
    convo_lines, rounds = switch_handoff._render_conversation_lines(ctx, topic_data, switches, readonly_source=True)
    cp = _latest_checkpoint_summary(state_dir, topic_id, chat)

    assistant_blocks: list[str] = []
    cur_role = ""
    cur_buf: list[str] = []
    for line in convo_lines:
        if line.startswith("## 第 ") and " · " in line:
            if cur_role == "assistant" and cur_buf:
                assistant_blocks.append("\n".join(cur_buf).strip())
            cur_role = "assistant" if " · 回复" in line else "user"
            cur_buf = []
        elif cur_role:
            cur_buf.append(line)
    if cur_role == "assistant" and cur_buf:
        assistant_blocks.append("\n".join(cur_buf).strip())

    digest_note = ""
    if not assistant_blocks:
        digest_note = _session_digest_note(env, state_dir, topic_id, topic_data)

    cp_lines: list[str] = []
    if cp.get("phase"):
        cp_lines.append(f"当前阶段：{_desensitize(str(cp['phase']), state_dir)}")
    if cp.get("summary"):
        cp_lines.append(f"阶段总结：{_desensitize(str(cp['summary']), state_dir)}")
    if cp.get("next_step"):
        cp_lines.append(f"建议下一步：{_desensitize(str(cp['next_step']), state_dir)}")
    if isinstance(cp.get("artifacts"), list) and cp["artifacts"]:
        names = [Path(str(a)).name for a in cp["artifacts"][:8] if str(a).strip()]
        if names:
            cp_lines.append(f"涉及产物：{'、'.join(names)}")

    if not convo_lines and not cp_lines and not digest_note:
        return "", 0, ""

    origin_head = branching.name_of(branched.get("kind"), branched.get("number"), str(branched.get("key") or ""))
    origin_title = _desensitize(str(branched.get("title") or "").strip(), state_dir)
    branch_num = topic_number(state_dir, topic_id)
    branch_head = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else topic_id[:12]
    branch_title = _desensitize(topic_title(state_dir, topic_id), state_dir)

    header = [
        f"原话题：{origin_head}{f'「{origin_title}」' if origin_title else ''}",
        f"支线话题：{branch_head}{f'「{branch_title}」' if branch_title else ''}",
    ]
    if cp_lines:
        header += ["", "最新检查点：", *cp_lines]
    if digest_note:
        header += ["", "执行轨迹摘录：", digest_note]

    convo_text = _desensitize("\n".join(convo_lines), state_dir)
    if len(convo_text) > CORPUS_MAX_CHARS:
        tail_budget = CORPUS_MAX_CHARS - 200
        convo_text = "（更早轮次已省略，以下保留最近对话）\n\n" + convo_text[-tail_budget:]
    corpus = "\n".join(header) + ("\n\n支线对话记录：\n" + convo_text if convo_text else "")

    # Deterministic multiline fallback draft (300-600 chars target) when assist model is off/unavailable.
    fb_parts: list[str] = []
    if assistant_blocks:
        latest_reply = _desensitize(assistant_blocks[-1], state_dir)
        fb_parts.append(latest_reply)
    elif digest_note:
        fb_parts.append(digest_note)
    clean_summary = _desensitize(str(cp.get("summary") or ""), state_dir) if cp.get("summary") else ""
    if clean_summary and clean_summary not in "\n".join(fb_parts):
        fb_parts.append(f"阶段总结：{clean_summary}")
    clean_next = _desensitize(str(cp.get("next_step") or ""), state_dir) if cp.get("next_step") else ""
    if clean_next:
        fb_parts.append(f"建议下一步：{clean_next}")
    if not fb_parts:
        fb_parts.append(_desensitize("\n".join(convo_lines[-8:]), state_dir))
    fallback_text = _clip_multiline("\n\n".join(part for part in fb_parts if part).strip(), FALLBACK_TARGET_CHARS)
    return corpus, max(rounds, 1 if (cp_lines or digest_note) else 0), fallback_text


def _validate_distill_payload(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise ValueError("branch_distill 的 payload 要是对象")
    extra = sorted(set(payload) - {"job_id", "seq"})
    if extra:
        raise ValueError(f"branch_distill 不认识 {extra[0]}")
    if "job_id" in payload:
        jid = payload["job_id"]
        if isinstance(jid, bool):
            raise ValueError("branch_distill 的 job_id 要是正整数")
        if isinstance(jid, str):
            raw_jid = jid.strip()
            if not raw_jid.isdigit() or int(raw_jid) <= 0:
                raise ValueError("branch_distill 的 job_id 要是正整数")
        elif not isinstance(jid, int) or jid <= 0:
            raise ValueError("branch_distill 的 job_id 要是正整数")
    if "seq" in payload:
        seq = payload["seq"]
        if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
            raise ValueError("branch_distill 的 seq 要是正整数")


def distill(env, state_dir: Path, chat: str, topic_id: str, payload: dict) -> dict:
    """Distill a branch topic's exploration into an editable 300-600 char conclusion draft."""
    _validate_distill_payload(payload)
    topic_data, branched = _load_branch(state_dir, chat, topic_id)
    corpus, rounds, fallback_text = _build_corpus(env, state_dir, chat, topic_id, topic_data, branched)
    if not corpus or not fallback_text:
        raise ValueError("这条支线还没有可提炼的对话内容")

    started = time.monotonic()
    log = getattr(getattr(env, "runtime", None), "log", None) or (lambda msg: LOG.info("%s", msg))
    topics = getattr(env, "topics", None)
    try:
        if topics is None:
            raise Failed("off")
        from covey.core import paths as core_paths

        raw = assist.ask(
            assist.BRANCH_DISTILL,
            DISTILL_SYSTEM,
            corpus,
            topics=topics,
            limit=DISTILL_SECONDS,
            cwd=core_paths.tmpdir(Path(state_dir)) / "branch-distill",
            manual=True,
            state=state_dir,
            log=log,
        )
        text = _desensitize(track_judge.answer_text(raw), state_dir)
    except Failed as exc:
        ms = round((time.monotonic() - started) * 1000)
        who = assist.name_of(str(getattr(exc, "via", "") or ""), getattr(topics, "apps", None))
        said = (who + " " if who else "") + assist_records.words(exc.reason)
        log(f"branch distill fallback topic={topic_id[:12]} reason={exc.reason} ms={ms}")
        return {
            "ok": True,
            "text": fallback_text,
            "fallback": True,
            "fallback_reason": f"辅助模型尚未就绪（{said}），已按最近结论整理初稿，可直接编辑",
            "rounds": rounds,
            "chars": len(fallback_text),
            "ms": ms,
        }

    ms = round((time.monotonic() - started) * 1000)
    if not text:
        log(f"branch distill empty fallback topic={topic_id[:12]} ms={ms}")
        return {
            "ok": True,
            "text": fallback_text,
            "fallback": True,
            "fallback_reason": "辅助模型返回空白，已按最近结论整理初稿，可直接编辑",
            "rounds": rounds,
            "chars": len(fallback_text),
            "ms": ms,
        }
    if len(text) > DISTILL_HARD_MAX_CHARS:
        text = _clip_multiline(text, DISTILL_HARD_MAX_CHARS)
    log(f"branch distill ok topic={topic_id[:12]} rounds={rounds} chars={len(text)} ms={ms}")
    return {
        "ok": True,
        "text": text,
        "fallback": False,
        "rounds": rounds,
        "chars": len(text),
        "ms": ms,
    }


def merge(ops, state_dir: Path, chat: str, row: dict, payload: dict) -> tuple[str, list[str]]:
    """Merge an edited branch conclusion back to its origin topic (``next_turn`` or ``immediate``)."""
    topic_id = str(row.get("topic_key") or "").strip()
    if not isinstance(payload, dict):
        raise ValueError("branch_merge 的 payload 要是对象")
    mode = str(payload.get("mode") or "next_turn").strip()
    if mode not in branch_context.MERGE_MODES:
        raise ValueError("branch_merge 的 mode 只能是 next_turn 或 immediate")
    text = _desensitize(str(payload.get("text") or "").strip(), state_dir)
    if not text or "\x00" in text:
        raise ValueError("并回结论不能为空")
    if len(text) > branch_context.MERGE_TEXT_MAX:
        raise ValueError(f"并回结论太长（最多 {branch_context.MERGE_TEXT_MAX} 字）")
    reuse_ids = web_files.listed_reuse_images(payload.get("reuse_images"))

    topic_data, branched = _load_branch(state_dir, chat, topic_id)
    origin_key = str(branched["key"]).strip()
    origin_label = _validate_origin(state_dir, chat, origin_key, source_topic_id=topic_id)

    now = time.time()
    branch_num = topic_number(state_dir, topic_id)
    branch_title = _desensitize(topic_title(state_dir, topic_id), state_dir)
    branch_label = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else "支线"
    fp = hashlib.sha256(f"{origin_key}\0{mode}\0{text}\0{','.join(reuse_ids)}".encode("utf-8")).hexdigest()

    if mode == "next_turn":
        attachments_note = ""
        if reuse_ids:
            media_dir = Path(state_dir) / "topics" / origin_key / "incoming_media"
            try:
                copied = web_files.copy_reused(Path(state_dir), media_dir, reuse_ids)
                if copied:
                    attachments_note = web_files.with_files("", copied).strip()
            except ValueError as exc:
                # Preserve reuse IDs even when image lookup is unavailable in offline tests, never silently drop.
                LOG.warning("branch next_turn reuse_images copy fallback topic=%s: %s", topic_id[:12], exc)
        branch_context.add_pending(
            state_dir,
            origin_key,
            kind="merge",
            source_key=topic_id,
            source_number=branch_num if type(branch_num) is int and branch_num > 0 else None,
            source_title=branch_title,
            text=text,
            at=now,
            reuse_images=reuse_ids,
            attachments_note=attachments_note,
        )
        branch_context.update_branch_state(
            state_dir,
            topic_id,
            state="merged",
            now=now,
            mode="next_turn",
            origin_key=origin_key,
            last_merge_hash=fp,
            last_merge_at=now,
        )
        return f"已将结论附入 {origin_label} 下一轮背景（不立刻重跑）", [topic_id, origin_key]

    prev_branch = topic_data.get("branch") if isinstance(topic_data.get("branch"), dict) else {}
    prev_at = prev_branch.get("last_merge_at")
    if (prev_branch.get("state") == "merged"
            and prev_branch.get("mode") == "immediate"
            and prev_branch.get("last_merge_hash") == fp
            and isinstance(prev_at, (int, float))
            and 0 <= now - float(prev_at) <= IMMEDIATE_DEDUP_SECONDS):
        return f"相同结论刚刚已发给 {origin_label}，无需重复发送", [topic_id, origin_key]

    prefix = f"[来自支线 {branch_label}{f'「{branch_title}」' if branch_title else ''} 的并回结论]"
    send_text = text if text.startswith("[来自支线 ") else f"{prefix}\n\n{text}"
    say_payload: dict = {"text": send_text, "delivery": "queue"}
    if reuse_ids:
        say_payload["reuse_images"] = reuse_ids
    say_receipt = ops.say(state_dir, chat, {**row, "topic_key": origin_key}, say_payload)
    branch_context.update_branch_state(
        state_dir,
        topic_id,
        state="merged",
        now=now,
        mode="immediate",
        origin_key=origin_key,
        last_merge_hash=fp,
        last_merge_at=now,
    )
    return f"已发给 {origin_label} 继续（{say_receipt}）", [topic_id, origin_key]


def _cleanup_discarded_resources(ops, state_dir: Path, chat: str, row: dict, topic_id: str, now: float) -> None:
    """Stop every queued/running job, cancel pending questions, revisits, auto-retries, and managed bg commands."""
    log = getattr(getattr(ops, "runtime", None), "log", None) or (lambda msg: LOG.info("%s", msg))

    # 1. Withdraw queued jobs with {"job_id": jid} and stop running jobs with empty {} (real Ops.stop contract).
    jobs_mgr = getattr(getattr(ops, "runtime", None), "jobs", None)
    live_jobs = list(jobs_mgr.topic_jobs(topic_id, chat)) if jobs_mgr is not None else []
    queued_jobs = [j for j in live_jobs if not getattr(j, "execution_started", False)]
    running_jobs = [j for j in live_jobs if getattr(j, "execution_started", False)]
    for q_job in queued_jobs:
        jid = getattr(q_job, "job_id", None)
        stop_payload = {"job_id": int(jid)} if isinstance(jid, int) and jid > 0 else {}
        try:
            ops.stop(state_dir, chat, {**row, "topic_key": topic_id}, stop_payload)
        except (ValueError, AttributeError) as exc:
            log(f"branch discard queued stop fallback topic={topic_id[:12]} job={jid}: {exc}")
            cancel_ev = getattr(q_job, "cancel_event", None)
            if cancel_ev is not None:
                cancel_ev.set()
            setattr(q_job, "cancelled_before_start", True)
    for r_job in running_jobs:
        jid = getattr(r_job, "job_id", None)
        try:
            ops.stop(state_dir, chat, {**row, "topic_key": topic_id}, {})
        except (ValueError, AttributeError) as exc:
            log(f"branch discard running stop fallback topic={topic_id[:12]} job={jid}: {exc}")
        cancel_ev = getattr(r_job, "cancel_event", None)
        if cancel_ev is not None and not cancel_ev.is_set():
            cancel_ev.set()

    # 2. Cancel durable pending auto-retries and orphaned unended job records.
    for rec in topic_job_records(state_dir, topic_id, readonly=True, chat_id=chat):
        key = str(rec.get("key") or "").strip()
        if not key:
            continue
        updates: dict = {}
        if auto_retry.pending(rec):
            updates["auto_retry_state"] = "cancelled"
        if rec.get("status") in NOT_ENDED and not live_jobs:
            updates["status"] = "cancelled"
            updates["cancel_requested_by"] = "branch_discard"
        if updates:
            try:
                upsert_job_record(state_dir, key, **updates)
            except (OSError, ValueError) as exc:
                log(f"branch discard job cleanup skipped topic={topic_id[:12]} key={key[:12]}: {type(exc).__name__}")

    # 3. Close all pending question cards so the branch never stays in waiting_user / owner_ledger.
    q_store = directory_store(Path(state_dir) / "questions")
    for q_path, q_row in q_store.query(chat_id=chat, topic_id=topic_id, status="pending"):
        if not q_path:
            continue
        try:
            transition_question(
                q_path,
                expected={"pending"},
                status="cancelled",
                cancelled_reason="branch_discarded",
                cancelled_at=now,
            )
        except (OSError, ValueError) as exc:
            log(f"branch discard question cancel skipped topic={topic_id[:12]}: {type(exc).__name__}")

    # 4. Cancel pending revisits so timed/condition wakeups never revive the discarded branch.
    try:
        rev = revisits.read(state_dir, topic_id)
        if isinstance(rev, dict) and rev.get("state") == revisits.PENDING and rev.get("set_at") is not None:
            revisits.cancel(state_dir, topic_id, rev["set_at"])
    except (OSError, ValueError) as exc:
        log(f"branch discard revisit cancel skipped topic={topic_id[:12]}: {type(exc).__name__}")

    # 5. Stop managed covey bg commands and unwatch external watches attached to this branch (real BgCommandView).
    try:
        from covey.core import bg as core_bg

        for cmd in bg_commands.list_topic_commands(state_dir, topic_id, now=now):
            item = getattr(cmd, "item", None)
            bg_id = str(getattr(item, "id", "") or "").strip()
            if not bg_id:
                continue
            if getattr(item, "kind", "") == core_bg.KIND_WATCH:
                bg_commands.unwatch_command(state_dir, topic_id, bg_id, log=log)
            elif getattr(cmd, "can_stop", False):
                bg_commands.stop_command(state_dir, topic_id, bg_id, log=log)
    except (OSError, ValueError) as exc:
        log(f"branch discard bg cleanup skipped topic={topic_id[:12]}: {type(exc).__name__}")


def discard(ops, state_dir: Path, chat: str, row: dict, payload: dict) -> tuple[str, list[str]]:
    """Mark a branch topic as discarded, stop all pending work, collapse out of sidebar, and optionally note reason."""
    topic_id = str(row.get("topic_key") or "").strip()
    if not isinstance(payload, dict):
        raise ValueError("branch_discard 的 payload 要是对象")
    raw_reason = payload.get("reason")
    reason = ""
    if raw_reason not in (None, ""):
        if not isinstance(raw_reason, str) or "\x00" in raw_reason:
            raise ValueError("不采纳原因要是纯文字")
        reason = _desensitize(raw_reason.strip(), state_dir)
        if len(reason) > branch_context.DISCARD_REASON_MAX:
            raise ValueError(f"不采纳原因太长（最多 {branch_context.DISCARD_REASON_MAX} 字）")

    topic_data, branched = _load_branch(state_dir, chat, topic_id, allow_discarded=True)
    origin_key = str(branched["key"]).strip()
    now = time.time()
    prev_branch = topic_data.get("branch") if isinstance(topic_data.get("branch"), dict) else {}
    already_discarded = prev_branch.get("state") == "discarded"

    _cleanup_discarded_resources(ops, state_dir, chat, row, topic_id, now)

    touched: list[str] = []
    origin_note = ""
    # Write optional reason to origin BEFORE marking branch discarded so transient write errors remain retryable.
    if reason and not already_discarded:
        try:
            origin_label = _validate_origin(state_dir, chat, origin_key, source_topic_id=topic_id)
            branch_num = topic_number(state_dir, topic_id)
            branch_title = _desensitize(topic_title(state_dir, topic_id), state_dir)
            branch_context.add_pending(
                state_dir,
                origin_key,
                kind="discard_reason",
                source_key=topic_id,
                source_number=branch_num if type(branch_num) is int and branch_num > 0 else None,
                source_title=branch_title,
                text=reason,
                at=now,
            )
            touched.append(origin_key)
            origin_note = f"，并已将不采纳原因记入 {origin_label} 下一轮参考"
        except ValueError as exc:
            ops.runtime.log(f"branch discard reason not attached origin={origin_key[:12]}: {exc}")

    branch_context.update_branch_state(
        state_dir,
        topic_id,
        state="discarded",
        now=now,
        discard_reason="" if already_discarded else reason,
        origin_key=origin_key,
        preserve_reason=True,
    )
    topic_pins.set_pin(state_dir, chat, topic_id, False)
    pins.dismiss(state_dir, chat, [topic_id], now, group="done")
    web_sync.unfetch(state_dir, topic_id)

    branch_num = topic_number(state_dir, topic_id)
    branch_label = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else "该支线"
    if already_discarded:
        return f"{branch_label} 已经舍弃并归档收起", touched
    return f"已舍弃并归档收起 {branch_label}{origin_note}", touched
