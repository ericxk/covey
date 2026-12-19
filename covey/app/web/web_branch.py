"""Web co-creation branch operations: distill conclusion, merge back to origin topic, and one-click discard.

Keeps distillation 100% uniform across Claude Code, Codex, and Antigravity by reusing ``switch_handoff`` conversation
rendering + latest checkpoint + optional backend ``session_digest`` (zero native session fork) and calling
``assist.ask(assist.BRANCH_DISTILL, ...)`` with a deterministic rule-based fallback so an editable 300-600 char draft
is always returned even when the assist model is disabled or unavailable.
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app import assist
from covey.app.butler import track_judge
from covey.app.butler.track_judge import Failed
from covey.app.launch import switch_handoff
from covey.app.panels import pins
from covey.app.web import web_files
from covey.core import assist as assist_records
from covey.core import branch_context, projects, topic_pins, web_sync
from covey.core.butler import is_butler_root_or_track
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import topic_job_records
from covey.core.text import cut
from covey.core.topics import load_topic, topic_number, topic_title

LOG = logging.getLogger(__name__)
DISTILL_SECONDS = 60.0
CORPUS_MAX_CHARS = 16000
DISTILL_HARD_MAX_CHARS = 1200
FALLBACK_TARGET_CHARS = 560
_ABS_PATH_RE = re.compile(r"(?<!\w)/(?:mnt|home|Users|var|tmp|opt|srv|private|data|workspace|root)(?:/[^\s,，。；;：:)\]）】\"'<>`]+)+")

DISTILL_SYSTEM = (
    "你是研发同事的支线结论提炼助手。请把用户在支线话题里探索的多轮对话与检查点整理成一段可直接并回原话题的可编辑中文结论草稿。\n"
    "要求：\n"
    "1. 长度控制在 300 到 600 个汉字左右，直接输出纯文本/轻量要点，不要外层代码块，不要寒暄或免责声明。\n"
    "2. 结构清晰，按顺序写清：① 核心结论；② 关键依据、验证结果或涉及的文件短名；③ 建议原话题采纳的下一步或未决风险。\n"
    "3. 只写对话与检查点里真实出现的事实和数字，不编造，不贴本机绝对路径（文件路径只写短名或仓库内相对路径）。\n"
    "4. 用平实自然的同事大白话，减少套话。"
)


def _scrub_paths(text: str) -> str:
    """Replace absolute local filesystem paths with short basenames so drafts never leak machine paths."""
    def _shorten(match: re.Match) -> str:
        raw = match.group(0).rstrip("/")
        parts = [p for p in raw.split("/") if p]
        return "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else raw)

    return _ABS_PATH_RE.sub(_shorten, str(text or "")).strip()


def _load_branch(state_dir: Path, chat: str, topic_id: str) -> tuple[dict, dict]:
    if not topic_id or "/" in str(topic_id):
        raise ValueError("支线话题编号不合法")
    if is_butler_root_or_track(topic_id, chat):
        raise ValueError("管家对话不是支线话题")
    try:
        data = load_topic(state_dir, topic_id)
    except (OSError, ValueError):
        raise ValueError("支线话题不存在或无法读取") from None
    if not isinstance(data, dict) or data.get("chat_id") != chat:
        raise ValueError("支线话题不认识，或不在你的私聊里")
    if bool(data.get("main_thread")) or bool(data.get("proxy")):
        raise ValueError("这个话题不支持支线操作")
    if str(data.get("retired") or "").strip():
        raise ValueError("已停用的话题不能执行支线操作")
    branched = data.get("branched_from")
    if not isinstance(branched, dict) or not str(branched.get("key") or "").strip():
        raise ValueError("这不是从原话题另开的支线话题")
    return data, branched


def _validate_origin(state_dir: Path, chat: str, origin_key: str) -> dict:
    if not origin_key or "/" in origin_key or is_butler_root_or_track(origin_key, chat):
        raise ValueError("原话题不合法，不能直接并回")
    try:
        origin = load_topic(state_dir, origin_key)
    except (OSError, ValueError):
        raise ValueError("原话题不存在或无法读取") from None
    if not isinstance(origin, dict) or origin.get("chat_id") != chat:
        raise ValueError("原话题不认识，或不在你的私聊里")
    if bool(origin.get("main_thread")) or bool(origin.get("proxy")):
        raise ValueError("原话题不支持接收支线并回")
    if str(origin.get("retired") or "").strip():
        raise ValueError("原话题已停用，不能并回")
    proj = origin.get("project") if isinstance(origin.get("project"), dict) else {}
    if proj.get("role") == projects.LEAD or projects.lead_record(state_dir, origin_key, chat):
        raise ValueError("原话题是专项负责人对话，不支持直接并回")
    return origin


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


def _session_digest_note(env, state_dir: Path, topic_id: str, topic_data: dict) -> str:
    harness_id = str(topic_data.get("harness_id") or "").strip()
    apps = getattr(getattr(env, "topics", None), "apps", None) or {}
    app = apps.get(harness_id)
    backend = getattr(getattr(app, "harness", None), "backend", None)
    fn = getattr(backend, "session_digest", None)
    if not callable(fn):
        return ""
    topic_dir = state_dir / "topics" / topic_id
    ctx = SimpleNamespace(
        state_dir=state_dir,
        topic_id=topic_id,
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / "session.json",
        workdir=Path(str(topic_data.get("workdir") or state_dir)),
    )
    try:
        raw = fn(ctx)
        return cut(_scrub_paths(str(raw or "")), 2000)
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

    # Extract assistant replies for deterministic fallback & check if digest supplement is needed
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
        cp_lines.append(f"当前阶段：{cp['phase']}")
    if cp.get("summary"):
        cp_lines.append(f"阶段总结：{cp['summary']}")
    if cp.get("next_step"):
        cp_lines.append(f"建议下一步：{cp['next_step']}")
    if isinstance(cp.get("artifacts"), list) and cp["artifacts"]:
        names = [Path(str(a)).name for a in cp["artifacts"][:8] if str(a).strip()]
        if names:
            cp_lines.append(f"涉及产物：{'、'.join(names)}")

    if not convo_lines and not cp_lines and not digest_note:
        return "", 0, ""

    origin_num = branched.get("number")
    origin_head = f"T{origin_num}" if type(origin_num) is int and origin_num > 0 else str(branched.get("key") or "")[:12]
    origin_title = str(branched.get("title") or "").strip()
    branch_num = topic_number(state_dir, topic_id)
    branch_head = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else topic_id[:12]
    branch_title = topic_title(state_dir, topic_id)

    header = [
        f"原话题：{origin_head}{f'「{origin_title}」' if origin_title else ''}",
        f"支线话题：{branch_head}{f'「{branch_title}」' if branch_title else ''}",
    ]
    if cp_lines:
        header += ["", "最新检查点：", *cp_lines]
    if digest_note:
        header += ["", "执行轨迹摘录：", digest_note]

    convo_text = _scrub_paths("\n".join(convo_lines))
    if len(convo_text) > CORPUS_MAX_CHARS:
        tail_budget = CORPUS_MAX_CHARS - 200
        convo_text = "（更早轮次已省略，以下保留最近对话）\n\n" + convo_text[-tail_budget:]
    corpus = "\n".join(header) + ("\n\n支线对话记录：\n" + convo_text if convo_text else "")

    # Deterministic fallback draft (300-600 chars target) when assist model is off/unavailable
    fb_parts: list[str] = []
    if assistant_blocks:
        latest_reply = _scrub_paths(assistant_blocks[-1])
        fb_parts.append(latest_reply)
    elif digest_note:
        fb_parts.append(digest_note)
    if cp.get("summary") and str(cp["summary"]).strip() not in "\n".join(fb_parts):
        fb_parts.append(f"阶段总结：{_scrub_paths(str(cp['summary']))}")
    if cp.get("next_step"):
        fb_parts.append(f"建议下一步：{_scrub_paths(str(cp['next_step']))}")
    if not fb_parts:
        fb_parts.append(_scrub_paths("\n".join(convo_lines[-8:])))
    fallback_text = cut("\n\n".join(part for part in fb_parts if part).strip(), FALLBACK_TARGET_CHARS)
    return corpus, max(rounds, 1 if (cp_lines or digest_note) else 0), fallback_text


def distill(env, state_dir: Path, chat: str, topic_id: str, payload: dict) -> dict:
    """Distill a branch topic's exploration into an editable 300-600 char conclusion draft."""
    if not isinstance(payload, dict):
        raise ValueError("branch_distill 的 payload 要是对象")
    extra = sorted(set(payload) - {"job_id", "seq"})
    if extra:
        raise ValueError(f"branch_distill 不认识 {extra[0]}")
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
        raw = assist.ask(
            assist.BRANCH_DISTILL,
            DISTILL_SYSTEM,
            corpus,
            topics=topics,
            limit=DISTILL_SECONDS,
            cwd=Path(state_dir) / "tmp" / "branch-distill",
            manual=True,
            state=state_dir,
            log=log,
        )
        text = _scrub_paths(track_judge.answer_text(raw))
    except Failed as exc:
        ms = round((time.monotonic() - started) * 1000)
        who = assist.NAMES.get(str(getattr(exc, "via", "") or ""), "")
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
        text = cut(text, DISTILL_HARD_MAX_CHARS)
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
    text = str(payload.get("text") or "").strip()
    if not text or "\x00" in text:
        raise ValueError("并回结论不能为空")
    if len(text) > branch_context.MERGE_TEXT_MAX:
        raise ValueError(f"并回结论太长（最多 {branch_context.MERGE_TEXT_MAX} 字）")
    reuse_ids = web_files.listed_reuse_images(payload.get("reuse_images"))

    _, branched = _load_branch(state_dir, chat, topic_id)
    origin_key = str(branched["key"]).strip()
    _validate_origin(state_dir, chat, origin_key)

    now = time.time()
    branch_num = topic_number(state_dir, topic_id)
    branch_title = topic_title(state_dir, topic_id)
    branch_label = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else "支线"
    origin_num = branched.get("number") or topic_number(state_dir, origin_key)
    origin_label = f"T{origin_num}" if type(origin_num) is int and origin_num > 0 else "原话题"

    if mode == "next_turn":
        branch_context.add_pending(
            state_dir,
            origin_key,
            kind="merge",
            source_key=topic_id,
            source_number=branch_num if type(branch_num) is int and branch_num > 0 else None,
            source_title=branch_title,
            text=text,
            at=now,
        )
        branch_context.update_branch_state(
            state_dir, topic_id, state="merged", now=now, mode="next_turn", origin_key=origin_key,
        )
        return f"已将结论附入 {origin_label} 下一轮背景（不立刻重跑）", [topic_id, origin_key]

    prefix = f"[来自支线 {branch_label}{f'「{branch_title}」' if branch_title else ''} 的并回结论]"
    send_text = text if text.startswith("[来自支线 ") else f"{prefix}\n\n{text}"
    say_payload: dict = {"text": send_text, "delivery": "queue"}
    if reuse_ids:
        say_payload["reuse_images"] = reuse_ids
    say_receipt = ops.say(state_dir, chat, {**row, "topic_key": origin_key}, say_payload)
    branch_context.update_branch_state(
        state_dir, topic_id, state="merged", now=now, mode="immediate", origin_key=origin_key,
    )
    return f"已发给 {origin_label} 继续（{say_receipt}）", [topic_id, origin_key]


def discard(ops, state_dir: Path, chat: str, row: dict, payload: dict) -> tuple[str, list[str]]:
    """Mark a branch topic as discarded, collapse it out of active sidebar, and optionally note reason for origin."""
    topic_id = str(row.get("topic_key") or "").strip()
    if not isinstance(payload, dict):
        raise ValueError("branch_discard 的 payload 要是对象")
    raw_reason = payload.get("reason")
    reason = ""
    if raw_reason not in (None, ""):
        if not isinstance(raw_reason, str) or "\x00" in raw_reason:
            raise ValueError("不采纳原因要是纯文字")
        reason = raw_reason.strip()
        if len(reason) > branch_context.DISCARD_REASON_MAX:
            raise ValueError(f"不采纳原因太长（最多 {branch_context.DISCARD_REASON_MAX} 字）")

    _, branched = _load_branch(state_dir, chat, topic_id)
    origin_key = str(branched["key"]).strip()
    now = time.time()

    # Stop active/queued jobs on the branch cleanly so a discarded branch never keeps burning work.
    jobs_mgr = getattr(getattr(ops, "runtime", None), "jobs", None)
    if jobs_mgr is not None and jobs_mgr.topic_jobs(topic_id, chat):
        try:
            ops.stop(state_dir, chat, {**row, "topic_key": topic_id}, {})
        except ValueError as exc:
            ops.runtime.log(f"branch discard stop skipped topic={topic_id[:12]}: {exc}")

    branch_context.update_branch_state(
        state_dir, topic_id, state="discarded", now=now, discard_reason=reason, origin_key=origin_key,
    )
    topic_pins.set_pin(state_dir, chat, topic_id, False)
    pins.dismiss(state_dir, chat, [topic_id], now, group="done")
    web_sync.unfetch(state_dir, topic_id)

    touched: list[str] = []
    origin_note = ""
    if reason:
        try:
            _validate_origin(state_dir, chat, origin_key)
            branch_num = topic_number(state_dir, topic_id)
            branch_title = topic_title(state_dir, topic_id)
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
            origin_num = branched.get("number") or topic_number(state_dir, origin_key)
            origin_label = f"T{origin_num}" if type(origin_num) is int and origin_num > 0 else "原话题"
            origin_note = f"，并已将不采纳原因记入 {origin_label} 下一轮参考"
        except ValueError as exc:
            ops.runtime.log(f"branch discard reason not attached origin={origin_key[:12]}: {exc}")

    branch_num = topic_number(state_dir, topic_id)
    branch_label = f"T{branch_num}" if type(branch_num) is int and branch_num > 0 else "该支线"
    return f"已舍弃并归档收起 {branch_label}{origin_note}", touched
