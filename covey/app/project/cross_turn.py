"""The source and destination of a turn handed directly between project leads (docs/projects.md#负责人直连).

One structured reading of ``handoff.cross_project_ask`` serves Feishu delivery, the speaker row of its answer card and the
web page. The page never infers a project or an action from the wording of a reply. A two-way ask (``back``) the owner has
not interrupted is internal work: its ordinary reply is not a question to the owner. A one-way handover, or the owner's
supplement into such a turn, keeps the ordinary reply visible and names the source project.
"""
from __future__ import annotations

from covey.core.jobs import job_field

ASK = "ask"
HANDOVER = "handover"


def anchor(job) -> dict:
    """The validated direct-ask anchor on ``job`` (a live Job or its saved record); {} for an ordinary turn.

    Direct ``cross_project_ask`` is the durable handoff contract; ``meta`` is read for records written by the earlier
    dispatcher. A source name is optional for old records, never invented from reply text.
    """
    handoff = job_field(job, "handoff")
    if not isinstance(handoff, dict):
        return {}
    cross = handoff.get("cross_project_ask")
    if not isinstance(cross, dict):
        meta = handoff.get("meta")
        cross = meta.get("cross_project_ask") if isinstance(meta, dict) else {}
    if not isinstance(cross, dict) or not str(cross.get("ask_key") or "").strip():
        return {}
    return {
        "ask_key": str(cross.get("ask_key") or ""),
        "source_project_id": str(cross.get("source_project_id") or ""),
        "source_project_name": str(cross.get("source_project_name") or ""),
        "back": cross.get("back") is True,
        "owner_present": cross.get("owner_present") is True,
    }


def view(job, *, owner_present: bool = False, returned: bool | None = None, cross=None) -> dict:
    """The source/action label and delivery semantics of a direct-ask turn; {} for an ordinary turn.

    ``owner_present`` is the shared project-loop reading of the owner's presence, including a supplement taken while the
    turn ran. ``returned`` is settled after the ordinary reply is delivered; ``cross`` is the already validated source anchor
    when a continuation inherited it through the shared lead-turn chain.
    """
    cross = anchor(job) if cross is None else cross
    if not cross:
        return {}
    kind = ASK if cross["back"] else HANDOVER
    out = {"kind": kind, "source_project_name": cross["source_project_name"], "owner_present": bool(owner_present)}
    if cross["source_project_id"]:
        out["source_project_id"] = cross["source_project_id"]
    if kind == ASK:
        status = str(job_field(job, "status") or "")
        delivered = (status in ("done", "waiting_user", "failed", "cancelled", "interrupted")
                     if returned is None else bool(returned))
        out["internal"] = not owner_present
        out["returned"] = delivered
    return out
