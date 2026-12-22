"""用户亲口说的话单独存一份：a turn's and a supplement's ``spoken``, what people said themselves, apart from every text the
Bridge makes of it.

A message is worded again many times on its way to a model: who sent it, a merged forward's lines, the message it quotes,
its attachments' paths, an edit's or an answer's heading, a hand-on's lines. Whoever later asks "did he say this" cannot
tell his words out of such a text. So the place a message comes in at, which has his words alone, writes them down once, and
everything after it carries the list on as it is: a job (core/jobs.py ``spoken``, so its task runner, a restart and its
retry), a supplement's delivery record (app/steer/steering.py ``deliver_steer``, so the turn it becomes when its task never
took it), a held note, an answered question and the turn that goes on from it, a topic's hand-on to the butler.

- One row a message: ``{"text": his words, "by": the open_id of who said them, "mid": the message's id}``. A row carried over
  from the turn before (an answer's continuation) also has ``"earlier": True``: he said it, but not to this turn.
- ``[]``: nobody said anything in it (a wake-up, a hand-on, what the Bridge worded). A place that queues a turn or sends a
  supplement without a list means that, so a forgotten one can only fail to prove a quote.
- No field (``of`` is None): written by a release before the field. What little is read of such a record is
  app/memory/memory_proof.py's.

Who ``by`` is (the owner or somebody else) is app/access.py's to say, asked where a quote is proved. Standard library only."""
from __future__ import annotations

from collections.abc import Mapping

FIELD = "spoken"
# Of the earlier turns' words a continuation carries: a topic answered card after card would otherwise carry every one of them
# in each record. The oldest go first; a quote of one that went is simply not proved.
EARLIER_CHARS = 20_000


def said(text, by="", mid="") -> list:
    """The list of one message: ``text``, the words of who sent it (``by``) as he wrote them; [] for none."""
    words = str(text or "").strip()
    return [{"text": words, "by": str(by or ""), "mid": str(mid or "")}] if words else []


def unsaid(mid) -> list:
    """The list of the recall of the message ``mid``: a row that says nothing, in the place of what it said (``latest``)."""
    return [{"text": "", "by": "", "mid": str(mid)}]


def of(item) -> list | None:
    """The rows of ``item`` (a job, its record, a delivery's, a note's or a question's record); None when it has no field."""
    rows = item.get(FIELD) if isinstance(item, Mapping) else getattr(item, FIELD, None)
    if not isinstance(rows, list):
        return None
    return [dict(row) for row in rows if isinstance(row, Mapping) and str(row.get("text") or "").strip()]


def latest(rows) -> list:
    """``rows`` with a message said again (the owner edited it) once, as he said it last, in its first place; one he recalled
    (``unsaid``) not at all."""
    kept, at = [], {}
    for row in rows:
        mid = str(row.get("mid") or "")
        if mid and mid in at:
            kept[at[mid]] = row
            continue
        if mid:
            at[mid] = len(kept)
        kept.append(row)
    return [row for row in kept if row.get("text")]


def earlier(rows) -> list:
    """``rows`` as the turn that goes on from theirs carries them: marked, the newest EARLIER_CHARS characters of them."""
    kept, used = [], 0
    for row in reversed(rows):
        used += len(str(row.get("text") or ""))
        if used > EARLIER_CHARS:
            break
        kept.append({**row, "earlier": True})
    return kept[::-1]


def joined(rows) -> str:
    return "\n".join(str(row["text"]) for row in rows)
