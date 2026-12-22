"""Which Covey turn a command run from inside it belongs to: ``covey bg`` (core/bg_cli.py) and ``covey checkpoint``
(core/checkpoint_cli.py) both find it the same way.

The turn is named only by what the task runner set up (app/turns/runner.py): ``COVEY_TASK_DIR`` is its run directory, the
``handoff.json`` there holds its job record (core/run_dir.py), and the state directory is ``COVEY_STATE`` or the run
directory's grandparent. The job key, the topic and the chat come from that record, never from an argument, so a command
can only act on the turn it runs in. Standard library and core only.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from covey.core import env as cenv, spaces
from covey.core.jobs import job_key, safe_slug
from covey.core.run_dir import HANDOFF
from covey.core.state import read_object
from covey.core.task_processes import TASK_DIR_ENV
from covey.core.topics import load_topic


@dataclass(frozen=True)
class TurnContext:
    """Verified turn context resolved from ``COVEY_TASK_DIR`` and ``handoff.json``."""

    state_dir: Path
    task_dir: Path
    topic_id: str
    chat_id: str
    job_key: str = ""  # The turn's job key (core/jobs.py job_key): its checkpoint is <state>/checkpoints/<job_key>.json.
    job_record: dict | None = None  # Merged fields + extras of the turn's handoff job record for per-turn checks.
    harness_config: Path | None = None  # Resolved --harness-config path from handoff.json argv, if present.
    owner_id: str = ""  # Logical owner id recorded in handoff.json, if present.


def resolve_turn(command: str, refusal, environ=None) -> tuple[TurnContext | None, str]:
    """The calling turn as a TurnContext, or None and why not in Chinese. ``command`` names the command in that reason
    ("covey bg"); ``refusal(state_dir, topic_id, chat_id, job_record=…)`` says why this turn may not use it ('' when it may),
    as core/topic_wake.py bg_refusal and checkpoint_refusal do. A ``COVEY_TOPIC`` that names another topic than the job
    record is refused: the environment was not the runner's."""
    task_raw = str(cenv.get(TASK_DIR_ENV, "", environ) or "").strip()
    if not task_raw:
        return None, f"不在 Covey 话题的一轮里（缺少 COVEY_TASK_DIR），无法使用 {command}。"
    task_dir = Path(task_raw).absolute()
    if not task_dir.is_dir():
        return None, f"当前轮次运行目录不存在（{task_dir}），无法使用 {command}。"

    handoff = read_object(task_dir / HANDOFF)
    raw_job = handoff.get("job") if isinstance(handoff, dict) else None
    fields = raw_job.get("fields") if isinstance(raw_job, dict) and isinstance(raw_job.get("fields"), dict) else {}
    extras = raw_job.get("extras") if isinstance(raw_job, dict) and isinstance(raw_job.get("extras"), dict) else {}
    job_record = {**fields, **extras} if (fields or extras) else None

    state_raw = str(cenv.get("COVEY_STATE", "", environ) or "").strip()
    if state_raw:
        state_dir = Path(state_raw)
    elif task_dir.parent.name == "runs":
        state_dir = task_dir.parents[1]
    else:
        return None, "找不到状态目录（缺少 COVEY_STATE），无法核验话题权限。"

    said_topic = str(cenv.get("COVEY_TOPIC", "", environ) or "").strip()
    topic_id = str(fields.get("topic_id") or "") or said_topic
    if said_topic and topic_id != said_topic:
        return None, f"COVEY_TOPIC 和本轮任务记录里的话题对不上，无法使用 {command}。"

    chat_id = str(fields.get("chat_id") or "")
    if not chat_id and topic_id:
        try:
            chat_id = str(load_topic(state_dir, topic_id).get("chat_id") or "")
        except (OSError, ValueError):
            chat_id = ""

    why = refusal(state_dir, topic_id, chat_id, job_record=job_record)
    if why:
        return None, why
    message_id = str(fields.get("message_id") or "")
    job_id = fields.get("job_id")
    named = message_id or ("" if job_id in (None, "", 0, "0") else str(job_id))
    # job_key falls back to "job" when nothing in it is usable: one file every such turn would share, so no key instead.
    key = job_key(message_id, job_id) if safe_slug(named, fallback="") else ""
    harness_config = spaces.config_path_from_argv(handoff.get("argv") if isinstance(handoff, dict) else None)
    owner_id = str(handoff.get("owner") or "").strip() if isinstance(handoff, dict) else ""
    return TurnContext(state_dir=state_dir, task_dir=task_dir, topic_id=topic_id, chat_id=chat_id, job_key=key,
                       job_record=job_record, harness_config=harness_config, owner_id=owner_id), ""
