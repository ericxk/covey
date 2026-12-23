"""The owner's stop of a task in its task runner: the click it goes as, and its way to the runner without the Bridge.

A runner owns its job and takes a stop only as the click on 停止 of the job's card (app/clicks/task_controls.py stop_action), so
every stop that is no click there goes as one (``stop_click``). The Bridge hands it on with app/runner_ipc.py forward_card_action;
covey-hub, which took the page's stop, hands it to the runner itself as well (``stop_runner``): while the Bridge is being
replaced, or is gone, the task stops all the same. Both write the inbox through core/run_dir.py ``send_click``. A runner told
twice stops once (task_controls.py cancel_reply_job_from_card); a stop that reached none is the Bridge's to do, as is all that
goes with a stop of the topic (app/project/topic_stop.py ``clear``).
"""
from __future__ import annotations

from pathlib import Path

from covey.core import run_dir
from covey.core.butler import page_family
from covey.core.jobs import JOB_STOP_ACTION_KIND
from covey.core.topics import remember_topic_message

STOP_ALIAS = "project-stop-"  # The message a stop's click names, no card's: an alias of its topic. Old aliases have the name.


def _stop_event(topic: str, chat: str, job_id, message_id: str, *, event_id: str, operator: str, by: str = "",
                why: str = "") -> dict:
    action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job_id), "message_id": message_id, **({"by": by} if by else {}),
              **({"why": why} if why else {})}
    return {"chat_id": chat, "message_id": STOP_ALIAS + topic, "event_id": event_id, "operator_id": operator,
            "action_value": action}


def stop_click(state_dir: Path, topic: str, chat: str, job_id, message_id: str, *, event_id: str, operator: str, by: str = "",
               why: str = "") -> dict:
    """The click on 停止 of job ``job_id`` (its message ``message_id``) of ``topic`` in ``chat``. ``by`` says whose stop it is when
    it is no click (core/jobs.py STOP_SOURCES), ``why`` what the stopper said of it, kept in the job's record
    (``cancel_why``). It names an alias of the topic's own, written once (``remember_topic_message``) so older runners still
    route it to that topic without rewriting the alias file on every stop click."""
    remember_topic_message(Path(state_dir), topic, chat, STOP_ALIAS + topic)
    return _stop_event(topic, chat, job_id, message_id, event_id=event_id, operator=operator, by=by, why=why)


def stop_runner(state_dir: Path, key: str, job_id: int, topic: str, *, event_id: str) -> str:
    """The page's stop of job ``job_id`` (its key ``key``) on ``topic``, sent to the job's task runner by a process that is not
    the Bridge. "" once sent, else why not, and nothing was. The run directory alone is asked, not the records: the handoff
    says whose job it is, and it must be that job, on that topic or, for the butler's page, on one of its tracks. When the
    inbox disk write fails, falls back to ``run_dir.signal_stop`` if the runner advertised ``stop_signal`` in wake.json."""
    directory = run_dir.run_dir(state_dir, key)
    try:
        handoff = run_dir.read_steady(directory / run_dir.HANDOFF)
        fields, owner = handoff["job"]["fields"], str(handoff["owner"] or "")
        job_topic, chat, message_id = str(fields["topic_id"]), str(fields["chat_id"]), str(fields["message_id"])
        same_job = int(fields["job_id"]) == job_id
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"no handoff to go by ({type(exc).__name__})"
    if not same_job or job_topic not in page_family(topic, chat):
        return "the run directory is another job's"
    if not run_dir.runner_here(directory):
        return "no live task runner"
    try:
        click = stop_click(state_dir, job_topic, chat, job_id, message_id, event_id=event_id, operator=owner, by="web")
    except OSError:
        # Alias dir on the network disk failed; runners with memory direct-stop do not need the alias file.
        click = _stop_event(job_topic, chat, job_id, message_id, event_id=event_id, operator=owner, by="web")
    try:
        run_dir.send_click(directory, click)
        return ""
    except OSError as exc:
        if run_dir.signal_stop(directory):
            return ""
        return f"inbox write failed ({type(exc).__name__})"
