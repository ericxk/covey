"""A working turn's reply sent back to the turn once before the owner sees it (实查退回), for what it says that is not so:
tests it says passed that no command of the turn ran, or a relative path here that is nowhere and no step touched
(core/fact_check.py ``send_back``, ``hard``; no model and no git). Before, such a reply went out with only a line under it
(实查提醒), and the owner had to come back and ask for it to be set right.

- ``due``: the SendBack of a turn's reply, None when it goes as it is: only a turn ``question_bounce.resumable`` would send
  back (an ordinary topic's or a project member's, once a job and never after its card went back, after a first run that
  completed with a reply it may resume from), that changed a file (a question answered, a look around or a plan never
  goes back), and has no native question of its own still open.
- The second run is a 问题卡退回's (app/turns/question_bounce.py ``rerun`` with ``FACT``): on the same native session, told
  what to fix (``SendBack.prompt``), its reply taking the first one's place only once it has one. One that fails, stops or
  never replies leaves the first reply; either way the 实查 line under the reply that goes out (core/fact_check.py
  ``note``, app/turns/worker.py) still says what is not so. What came of it is on the job's record (``fact_bounce``).
"""
from __future__ import annotations

from covey.app.turns import question_bounce
from covey.core import fact_check

FACT = question_bounce.Kind(fact_check.BOUNCE_FIELD, "bridge-fact-bounce", "fact bounce")


def due(runs, ctx, job, result) -> fact_check.SendBack | None:
    """The SendBack of ``result``'s reply (core/fact_check.py send_back), None when it goes as it is or may not be sent back
    here. Whether the turn changed a file is asked first, from its steps alone (``working``): a turn that changed none
    reads nothing from disk and starts no thread for it. One with a native question of its own still open is never sent
    back, so its reply is not looked at either."""
    steps = fact_check.working(ctx, job, runs.runtime.log)
    if (steps is None or not question_bounce.resumable(runs, ctx, job, result)
            or runs.questions.has_open_native_questions(ctx, job.job_id)):
        return None
    return fact_check.send_back(ctx, job, result.text, steps, runs.runtime.log)
