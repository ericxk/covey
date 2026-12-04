"""认领路由 at the Bridge (docs/architecture.md 讨论组与认领 · 认领): the second and third layers of core/
discussion_claim.py for a message the rules left open. One call of the 辅助模型's CLAIM (app/assist.py: a light model, a
pool of its own), CLAIM_TIMEOUT seconds at most, on the discussion's lane (app/discussions/lanes.py), never on the thread
that takes messages in; its answer read, held to the threshold, else the 牵头人. Whatever came of it, the decision is
kept once for the message (a replay reads it, no model is asked again) and a line of it goes to the log."""
from __future__ import annotations

from pathlib import Path

from covey.app import assist
from covey.app.butler.track_judge import Failed, answer_text
from covey.core import assist as assist_records
from covey.core import discussion_claim as claim
from covey.core import discussions
from covey.core.text import cut


def route(topics, state, discussion, message, log, now=None) -> claim.Decision:
    """The decision on ``message``: the one kept already, else the router's (or the 牵头人's), kept now."""
    found = claim.read(state, discussion.id, message.message_id)
    if found is not None:
        return found
    profiles = {key: discussions.profile_of(state, key) for key in discussion.keys}
    recent = discussions.messages(state, discussion.id)[-claim.ROUTER_MESSAGES * 2:]
    data = claim.router_input(discussion, profiles, recent, message)
    answer, code, harness, model = None, "", "", ""
    try:
        raw = assist.ask(assist.CLAIM, claim.ROUTER_SYSTEM, data, topics=topics, limit=claim.TIMEOUT_SECONDS,
                         cwd=Path(state) / "discussions" / "router", state=state, log=log)
        answer = claim.parse_router(answer_text(raw), discussion.keys)
    except Failed as exc:
        code, harness, model = exc.reason, getattr(exc, "via", ""), getattr(exc, "model", "")
    except ValueError as exc:
        code = "bad_output"
        log(f"discussion router answer unusable discussion={discussion.id[:8]}: {cut(str(exc), 120)}")
    except Exception as exc:  # noqa: BLE001 - any failure of the call falls back to the 牵头人, said in the log
        code = "error"
        log(f"discussion router failed discussion={discussion.id[:8]}: {type(exc).__name__}: {cut(str(exc), 120)}")
    recent_row = (assist_records.read(state).get("recent") or {}).get(assist.CLAIM) or {}
    decision = claim.routed(discussion, message, answer=answer, code=code,
                            harness=harness or str(recent_row.get("harness") or ""),
                            model=model or str(recent_row.get("model") or ""), ms=int(recent_row.get("ms") or 0), now=now)
    kept = claim.keep(state, discussion.id, decision)
    log(f"discussion claimed discussion={discussion.id[:8]} layer={kept.layer} members={len(kept.members)}"
        + (f" code={kept.code}" if kept.code else ""))
    return kept
