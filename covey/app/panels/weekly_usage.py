"""本周用量: the bot menu's item (app/panels/bot_menu.py) answered with a card of the last WINDOW_DAYS days' tasks.

The owner chose the items on a question card: the tasks and the topics they ran in, how the
tasks ended, each Harness's share of the tasks and of the tokens, and the tokens as input (cache hits
counted in it, as 任务详情 counts them), cache hits and output, a task's subtasks included. 本周 is the
last 7 × 24 hours, not the calendar week. A task is one job record created in the window that a backend
ran (core/jobs.py never_started leaves out launch cards and merged supplements), in any chat; a turn that
asked a question and the one that went on after the answer are two. The total and each Harness's token
share count the cache hits in (cards/weekly_usage.py total_tokens), as about nine tenths of the input. The counts
are read from the records at each click; nothing is stored. The card goes to the owner's private chat, with a record
of its own (<state>/FOLDER/<token>.json, app/menu_panel.py): a second menu click folds it in place, the next draws it
again with the figures of then.
Only the routed Harnesses are counted: a removed one's tasks are left out.

本周找你 (``reached``, the card's line and the evening digest's, app/panels/digest.py): how often the week's work reached the owner,
counted only, with no goal: 问题, the question cards that went out to him in the window (questions/ records with their card's
message, any chat; one a project's lead answered in his place while it was held never reached him, core/triage.py), and
停住, the window's tasks that ended 停住了 (core/look.py ``stopped``: failed, interrupted; not the ones he stopped himself).

The web page's 用量 (``history``, docs/web.md key ``usage``): the same tasks by local day, the HISTORY_DAYS that end today, and
the page's ranges (SPANS) summed, so a day's bar and a range's total are the card's count cut by the calendar. Its 用量明细
(``history`` with ``detail``, docs/web.md key ``usage_detail``): the same days, each with its tasks by topic and by model, so the page
sums whichever days it is asked for and ranks the topics, projects, models and Harnesses in them. Both read the records the monthly
archive took from jobs/ too (core/job_archive.py takes one a month after its last change, so only the days before the last 30
reach it), each read once (``archived_uses``); the card's 7 days never reach it.
"""
from __future__ import annotations

import bisect
import collections
import dataclasses
import re
import threading
import time
from pathlib import Path

from covey.app.menu_panel import MenuPanel
from covey.cards.weekly_usage import folded_card, total_tokens, usage_card, usage_text
from covey.core import butler, job_archive, look, projects, topics, triage
from covey.core.jobs import jobs_dir, never_started, select_job_records
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED, NOT_ENDED
from covey.core.store import directory_store

WINDOW_DAYS = 7
HISTORY_DAYS = 90  # The web page's 用量 looks back this many local days, today the last (``history``).
SPANS = (7, 30, HISTORY_DAYS)  # Its ranges, each summed here: a range's topics are not the sum of its days'.
TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens")
KIND = "weekly-usage"
FOLDER = "weekly-usage-cards"  # The cards' records (app/menu_panel.py).


def created_at(record):
    """When the job was created, in epoch seconds; None when its record does not say."""
    return epoch_seconds(record.get("created_at"))


def job_tokens(record):
    """The job's TOKEN_FIELDS with its subtasks' (subtask_usage per level, added as 任务详情 adds them), a lenient
    sum: a count that is not a non-negative int adds nothing. None when no part has an output count (stopped
    before the first response, a record from before counts)."""
    report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    levels = report.get("levels") if report.get("count") and isinstance(report.get("levels"), list) else []
    parts = [record, *(level for level in levels if isinstance(level, dict))]
    if not any(type(part.get("output_tokens")) is int for part in parts):
        return None
    return {key: sum(value for part in parts if type(value := part.get(key)) is int and value >= 0)
            for key in TOKEN_FIELDS}


def outcome(status):
    """A job status as the card counts it apart from ``ended``: done, continued, failed, cancelled, interrupted,
    active (any that a later one can follow) or other; the card reads ``continued`` (a turn after an answer)."""
    return status if status in ENDED else "active" if status in NOT_ENDED else "other"


def ended(record):
    """How the job ended as a state of docs/ui.md's word table (core/look.py STATES): 做完 (its result seen or not),
    停住了, 已停止 (the owner stopped it himself), 在做, 等你, 排队; ``idle`` for a status the table does not know."""
    return look.record_tone(record, seen=True)


def day_of(seconds):
    """The local date a job was created on, as the trend's label (``11-13``)."""
    return time.strftime("%m-%d", time.localtime(seconds))


def days(since, now):
    """The local dates from ``since`` to ``now``, oldest first: the trend's bars, the first and the last only part of
    a day."""
    found, at = [], since
    while at < now + 86400:
        label = day_of(min(at, now))
        if label not in found:
            found.append(label)
        at += 86400
    return found


def harness_of(record):
    """The Harness the card counts the job under."""
    return str(record.get("harness_id") or record.get("backend") or "")


def counted(record, since, now, titles=None):
    """Whether the card counts job ``record`` from ``since`` to ``now``: created then and a backend ran it; ``titles``: only
    a routed Harness's (None: any)."""
    return ((at := created_at(record)) is not None and since <= at <= now and not never_started(record)
            and (titles is None or harness_of(record) in titles))


def window(records, since, now, titles=None):
    """The tasks among ``records`` created from ``since`` to ``now`` that a backend ran; ``titles``: only the routed
    Harnesses' (None: every one's)."""
    return [r for r in records if counted(r, since, now, titles)]


def asked(state_dir, since, now) -> int:
    """本周找你's 问题: the questions asked from ``since`` to ``now`` whose card went out (``question_message_id``), in any
    chat, but one a project's lead answered while it was held from the owner (core/triage.py)."""
    return len(asked_times(state_dir, since, now))


def asked_at(record) -> float | None:
    """When question ``record`` was asked (epoch seconds; an ISO time in an older record); None when it does not say."""
    at = record.get("created_at")
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else epoch_seconds(at)


def asked_records(state_dir, since, now) -> list[dict]:
    """The question records ``asked`` counts from ``since`` to ``now``: the 用量战报 reads them once for its periods and its
    reply figures (app/panels/report_data.py)."""
    def fresh(fields):  # A record changed before the window was asked before it too (its time unread: read whole).
        at = epoch_seconds(fields.get("updated_at"))
        return at is None or at >= since

    found = directory_store(Path(state_dir) / "questions").query(
        lambda record: (at := asked_at(record)) is not None and since <= at <= now and bool(record.get("question_message_id"))
        and triage.state(record) != triage.ANSWERED, narrow=fresh, readonly=True)
    return [record for _, record in found]


def asked_times(state_dir, since, now) -> list[float]:
    """When each question ``asked`` counts from ``since`` to ``now`` was asked (epoch seconds)."""
    return [asked_at(record) for record in asked_records(state_dir, since, now)]


def reached(state_dir, now, titles=None, log=None) -> dict:
    """本周找你 now, for the evening digest: {questions, stopped} over the WINDOW_DAYS before ``now``, as the card counts them
    (``titles``: only the routed Harnesses' tasks; None: every one's)."""
    since = now - WINDOW_DAYS * 86400
    records = select_job_records(state_dir, lambda r: (created_at(r) or 0) >= since, log=log)
    return {"questions": asked(state_dir, since, now),
            "stopped": sum(1 for record in window(records, since, now, titles) if ended(record) == "stopped")}


def summarize(records, now, titles, questions=0):
    """The card's figures from the job records ``records``, for the WINDOW_DAYS before ``now``. ``titles``
    names the routed Harnesses by ID; a job of any other is left out. ``questions``: 本周找你's 问题 (``asked``)."""
    since = now - WINDOW_DAYS * 86400
    tasks = window(records, since, now, titles)
    tokens = dict.fromkeys(TOKEN_FIELDS, 0)
    harnesses = collections.defaultdict(lambda: {"tasks": 0, "tokens": 0, "input": 0, "cache": 0, "untracked": 0})
    untracked = 0
    daily = {label: {"day": label, "tasks": 0, "tokens": 0} for label in days(since, now)}
    for record in tasks:
        name = harness_of(record)
        harnesses[name]["tasks"] += 1
        day = daily.setdefault(day_of(created_at(record)), {"day": day_of(created_at(record)), "tasks": 0, "tokens": 0})
        day["tasks"] += 1
        counts = job_tokens(record)
        if counts is None:
            untracked += 1
            harnesses[name]["untracked"] += 1
            continue
        day["tokens"] += total_tokens(counts)
        for key in TOKEN_FIELDS:
            tokens[key] += counts[key]
        harnesses[name]["tokens"] += total_tokens(counts)
        harnesses[name]["input"] += counts["input_tokens"]
        harnesses[name]["cache"] += counts["cache_read_tokens"]
    rows = sorted(({"title": titles.get(name, name), **row} for name, row in harnesses.items()),
                  key=lambda row: (-row["tasks"], -row["tokens"], row["title"]))
    finished = collections.Counter(ended(r) for r in tasks)
    return {"days": WINDOW_DAYS, "since": since, "until": now, "tasks": len(tasks),
            "topics": len({r.get("topic_id") for r in tasks if r.get("topic_id")}),
            "outcomes": collections.Counter(outcome(r.get("status")) for r in tasks),
            "ended": finished, "daily": list(daily.values()),
            "harnesses": rows, "tokens": tokens, "untracked": untracked,
            "reached": {"questions": questions, "stopped": finished.get("stopped", 0)}}


class WeeklyUsage:
    """The 本周用量 menu item. ``runtime`` logs, ``messenger`` and ``voice`` answer, ``titles`` names each
    routed Harness on the card by ID."""

    def __init__(self, runtime, messenger, voice, titles):
        self.runtime, self.messenger, self.voice, self.titles = runtime, messenger, voice, titles
        self.menu = MenuPanel(self, KIND, FOLDER, "weekly-usage-card")

    def menu_items(self):
        """The bot menu's 用量 (app/unified.py menu)."""
        return {"weekly_usage": self.send}

    def menu_folds(self):
        """A second 用量 on its card, the newest in the chat (app/panels/bot_menu.py)."""
        return {"weekly_usage": self.fold}

    def send(self, ctx, chat_id, source, shown=None):
        """The card, as a new message in ``chat_id``; ``source`` (the menu click's event_id) keys it and its record,
        ``shown`` hears its message id. The Markdown goes instead when the card does not."""
        summary = self.summary(ctx, source)
        self.menu.open(ctx, chat_id, source, lambda token, record: usage_card(summary), usage_text(summary), shown=shown)

    def fold(self, ctx, chat_id, source, message_id):
        """The card the click ``source`` sent folded, or drawn again with the figures of now (app/menu_panel.py
        toggle)."""
        return self.menu.toggle(ctx, chat_id, source, message_id,
                                lambda token, record: usage_card(self.summary(ctx, source)),
                                lambda token, record: folded_card())

    def summary(self, ctx, source):
        """The card's figures now; one log line."""
        now = time.time()
        since = now - WINDOW_DAYS * 86400
        # Only the window's records are copied; an older one, or one without a time, is left in the cache.
        records = select_job_records(ctx.state_dir, lambda r: (created_at(r) or 0) >= since, log=self.runtime.log)
        summary = summarize(records, now, self.titles, asked(ctx.state_dir, since, now))
        self.runtime.log(f"weekly usage tasks={summary['tasks']} untracked={summary['untracked']} "
                         f"event={source[-10:]}")
        return summary


def local_days(now, count):
    """The ``count`` local days that end with the one of ``now``, oldest first: each one's date (``2026-11-21``) and the
    moment it starts."""
    t = time.localtime(now)

    def at(day, hour):  # mktime takes a day of the month out of its range as the days before or after it.
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday - count + 1 + day, hour, 0, 0, 0, 0, -1))
    return [(time.strftime("%Y-%m-%d", time.localtime(at(day, 12))), at(day, 0)) for day in range(count)]


def figures(**more):
    """A day's, a range's or a Harness's figures before the first task is added (``add``)."""
    return {"tasks": 0, "tokens": 0, "input": 0, "cache": 0, "output": 0, "untracked": 0, **more}


def add(row, counts, topic=None):
    """One task into ``row`` (``figures``): its token ``counts`` (``job_tokens``; None: untracked) and its topic, when the
    row counts topics."""
    row["tasks"] += 1
    if topic and "topics" in row:
        row["topics"].add(topic)
    if counts is None:
        row["untracked"] += 1
        return
    row["tokens"] += total_tokens(counts)
    row["input"] += counts["input_tokens"]
    row["cache"] += counts["cache_read_tokens"]
    row["output"] += counts["output_tokens"]


@dataclasses.dataclass(frozen=True, slots=True)
class Use:
    """What 用量 counts of one job record (``use_of``): an archived one is kept so (``_archived``), as it changes no more."""
    created: float | None
    ran: bool  # A backend ran it (core/jobs.py never_started).
    harness: str
    topic: str  # "" without one.
    chat: str
    model: str  # core/model_names.py model_name.
    counts: dict | None  # job_tokens.

    def counted(self, since, now, titles) -> bool:
        """As ``counted`` says of its record."""
        return (self.ran and self.created is not None and since <= self.created <= now
                and (titles is None or self.harness in titles))


def use_of(record) -> Use:
    topic = record.get("topic_id")
    return Use(created=created_at(record), ran=not never_started(record), harness=harness_of(record),
               topic=topic if isinstance(topic, str) else "", chat=str(record.get("chat_id") or ""),
               model=model_name(record.get("model")), counts=job_tokens(record))


# The archived records' ``Use``: (state, jobs/ file name) -> (month, Use), each read once. An archived record changes no more (a writer
# puts it back in jobs/ first, core/job_archive.py restore); the 用量战报 hands in each one it reads (app/panels/report_data.py
# archived_runs), so after a restart the page's first look reads none of those again; the next look forgets those before its days.
_archived = {}
_archived_lock = threading.Lock()


def remember(state, read, keep) -> None:
    """``read`` (name -> (month, Use)) kept for ``state``'s archive, and every name not in ``keep`` forgotten: the 用量战报 keeps
    what the manifests still list, ``archived_uses`` only what is still within the days."""
    key = str(state)
    with _archived_lock:
        _archived.update(((key, name), each) for name, each in read.items())
        for gone in [each for each in _archived if each[0] == key and each[1] not in keep]:
            del _archived[gone]


def archived_uses(state, start, hot) -> tuple[list, bool]:
    """(the ``Use`` of each archived record whose manifest line says it last changed at ``start`` or later, or does not say when,
    less those in ``hot`` (jobs/ file names: one being moved, or put back, counts there and once); whether one last changed before
    ``start``, so the records go further back). Each is read once and kept (``_archived``); none is read under the lock: a cold
    start's first look reads thousands and holds up no /report meanwhile. One that cannot be read now counts the next time; one
    the days have left behind (``start`` only moves on), or the manifests no longer list, is forgotten."""
    listed = job_archive.changed(state)
    days = {name: month for name, (month, at) in listed.items() if at is None or at >= start}
    wanted = {name: month for name, month in days.items() if name not in hot}
    key = str(state)
    with _archived_lock:
        kept = {name: _archived.get((key, name)) for name in wanted}
    read = {}
    for name, month in wanted.items():
        if kept[name] is None or kept[name][0] != month:
            record = job_archive.read_entry(state, name, month)
            if record is not None:
                read[name] = (month, use_of(record))
    remember(state, read, days)
    found = [each[1] for name, month in wanted.items() if (each := read.get(name, kept[name])) is not None and each[0] == month]
    return found, any(at is not None and at < start for _, at in listed.values())


@dataclasses.dataclass
class Tally:
    """One read of the job records for the web page's 用量 (``tally``): ``days``, ``spans`` and ``first`` as ``history`` gives them;
    each day's tasks by topic (``by_topic``) and by (Harness, model) (``by_model``), with each topic's chat (``chats``), for
    ``detail_of``; and ``week``, the jobs/ records created in the WINDOW_DAYS before now for ``summarize`` (the archive takes none
    that young)."""
    days: list
    spans: list
    first: str | None
    by_topic: list
    by_model: list
    chats: dict
    week: list


def tally(state_dir, now, titles=None, log=None) -> Tally:
    """``history``'s one read: the jobs/ records changed within the days, read where they are cached (``readonly``: none is
    copied, core/store.py query), and the archived ones of the days (``archived_uses``), each job once."""
    state = Path(state_dir)
    labels, starts = zip(*local_days(now, HISTORY_DAYS))
    start, week_since = starts[0], now - WINDOW_DAYS * 86400
    days = [figures(date=label, topics=set()) for label in labels]
    spans = [figures(days=n, since=labels[-n], topics=set(), harnesses={}) for n in SPANS]
    by_topic = [collections.defaultdict(lambda: [0, 0]) for _ in labels]
    by_model = [collections.defaultdict(lambda: [0, 0, 0, 0]) for _ in labels]
    oldest = {"at": None, "before": False}
    chats, week = {}, []

    def recent(fields):  # A record last changed before the first day was created before it too.
        if (at := epoch_seconds(fields.get("updated_at"))) is not None and at < start:
            oldest["before"] = True
            return False
        return True

    def count(use):
        if use.created is None:
            return
        oldest["at"] = use.created if oldest["at"] is None else min(oldest["at"], use.created)
        oldest["before"] = oldest["before"] or use.created < start
        if not use.counted(start, now, titles):
            return
        day = bisect.bisect_right(starts, use.created) - 1
        add(days[day], use.counts, use.topic)
        for span in spans:
            if day >= HISTORY_DAYS - span["days"]:
                add(span, use.counts, use.topic)
                add(span["harnesses"].setdefault(use.harness, figures()), use.counts)
        tokens = total_tokens(use.counts) if use.counts else 0
        row = by_topic[day][use.topic]
        row[0], row[1] = row[0] + 1, row[1] + tokens
        chats.setdefault(use.topic, use.chat)
        row = by_model[day][(use.harness, use.model)]
        row[0], row[1] = row[0] + 1, row[1] + tokens
        if use.counts:
            row[2], row[3] = row[2] + use.counts["input_tokens"], row[3] + use.counts["cache_read_tokens"]

    def take(record):  # Every one taken, by reference: their names say which archived ones jobs/ has too.
        count(use := use_of(record))
        if use.created is not None and use.created >= week_since:
            week.append(record)
        return True

    hot = directory_store(jobs_dir(state)).query(take, log=log, narrow=recent, readonly=True)
    archived, older = archived_uses(state, start, {path.name for path, _ in hot})
    for use in archived:
        count(use)
    for row in days + spans:
        row["topics"] = len(row["topics"])
    for span in spans:
        span["harnesses"] = sorted(({"title": (titles or {}).get(name, name), **row} for name, row in span["harnesses"].items()),
                                   key=lambda row: (-row["tasks"], -row["tokens"], row["title"]))
    first = (None if oldest["before"] or older or oldest["at"] is None
             else time.strftime("%Y-%m-%d", time.localtime(oldest["at"])))
    return Tally(days=days, spans=spans, first=first, by_topic=by_topic, by_model=by_model, chats=chats, week=week)


def history(state_dir, now, titles=None, log=None, detail=False):
    """The web page's 用量: the card's tasks (``counted``) by local day, the HISTORY_DAYS that end with ``now``'s (``days``,
    oldest first, a day without tasks too), and each of SPANS, its last days, summed with its topics and its Harnesses
    as the card orders them (``spans``), from jobs/ and the monthly archive (``tally``). ``first``: the date of the oldest job
    record when it is one of the days (none was there to count before it), else None. ``titles`` as for ``summarize``.
    ``detail`` (the page's 用量明细, data contract v51): each day also says its tasks by topic (``t``: [topic, tasks, tokens])
    and by Harness and model (``m``: [model, tasks, tokens, input, cache]), the indexes into ``topics``, ``models`` and
    ``projects`` (``detail_of``), so the page sums any of the days, one alone or a range it picks, its topics counted once."""
    found = tally(state_dir, now, titles, log)
    result = {"days": found.days, "spans": found.spans, "first": found.first}
    if detail:
        result.update(detail_of(Path(state_dir), found.days, found.by_topic, found.by_model, found.chats, titles or {}))
    return result


DETAIL_TITLE_CHARS = 40  # Of a topic's title in 用量明细: the page cuts it to its row, this keeps the push small.
_topic_rows = {}  # (state, topic) -> (topic.json's stamp, row): read again only once the file changed.


def topic_kind(topic_id, chat_id, data) -> tuple:
    """``topic_row``'s ``kind`` and ``project`` of topic ``topic_id`` (``data``: its topic.json): the 用量战报 reads them with
    the topic's repositories (app/panels/report_data.py place_of), from the one read; a second read of the file that failed
    would say it is in no project."""
    found = projects.project_in(data)
    if found and found.role == "lead":
        return "lead", found.id
    if butler.is_butler_topic(topic_id, chat_id):
        return "butler", ""
    return ("proxy" if data.get("proxy") else "topic"), found.id if found else ""


def topic_row(state_dir, topic_id, chat_id) -> dict:
    """A topic as 用量明细 names it: ``key`` (its id, the page's topic link), ``label`` (T1010; "" without a number), ``title`` (as
    every card names it, cut to DETAIL_TITLE_CHARS), ``kind`` (topic, butler, lead or proxy: any other topic, the butler's, a project's lead, a 代答 topic) and
    ``project`` (the id of the project it is in or leads, else ""). "" for a task without a topic: 未知话题."""
    if not topic_id:
        return {"key": "", "label": "", "title": "", "kind": "topic", "project": ""}
    path = topics.topic_file(state_dir, topic_id)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    kept = _topic_rows.get((str(state_dir), topic_id))
    if kept is not None and stamp is not None and kept[0] == stamp:
        return kept[1]
    data = read_object(path) if stamp is not None else {}
    kind, project = topic_kind(topic_id, chat_id, data)
    label, title = topics.label_title(state_dir, topic_id)
    if kind == "lead":
        label, title = "", "负责人"
    elif kind == "butler":
        label, title = "", "管家"
    title = re.sub(r"[*`]", "", title).strip()
    row = {"key": topic_id, "label": label if label.startswith("T") else "",
           "title": title if len(title) <= DETAIL_TITLE_CHARS else title[:DETAIL_TITLE_CHARS - 1] + "…", "kind": kind, "project": project}
    if stamp is not None and data:  # {}: a read that failed (core/state.py read_object), read again next time.
        _topic_rows[(str(state_dir), topic_id)] = (stamp, row)
    return row


def detail_of(state_dir, days, by_topic, by_model, chats, titles) -> dict:
    """``history``'s 用量明细 from each day's counts by topic and by (Harness, model name) (core/model_names.py ``model_name``: the
    route and the budget left out, "" for the Harness's own default): ``topics`` (``topic_row``), ``models`` ({harness, harness_title,
    name}) and ``projects`` ({id, title}: the projects the topics are in) each ordered by its tokens over the days, most first; each
    day's ``t`` and ``m`` rows by tokens, most first."""
    def order(per_day):
        tokens, tasks = collections.Counter(), collections.Counter()
        for rows in per_day:
            for key, row in rows.items():
                tasks[key] += row[0]
                tokens[key] += row[1]
        return sorted(tasks, key=lambda key: (-tokens[key], -tasks[key], str(key)))

    topic_ids, model_keys = order(by_topic), order(by_model)
    rows = [topic_row(state_dir, topic, chats.get(topic, "")) for topic in topic_ids]
    project_ids = list(dict.fromkeys(row["project"] for row in rows if row["project"]))
    at_topic = {topic: i for i, topic in enumerate(topic_ids)}
    at_model = {key: i for i, key in enumerate(model_keys)}
    for day, topics_of, models_of in zip(days, by_topic, by_model):
        day["t"] = sorted(([at_topic[topic], *row] for topic, row in topics_of.items()), key=lambda row: (-row[2], row[0]))
        day["m"] = sorted(([at_model[key], *row] for key, row in models_of.items()), key=lambda row: (-row[2], row[0]))
    return {"topics": rows,
            "models": [{"harness": harness, "harness_title": titles.get(harness, harness), "name": name} for harness, name in model_keys],
            "projects": [{"id": pid, "title": " ".join(str(projects.read_record(state_dir, pid).get("name") or "").split())}
                         for pid in project_ids]}
