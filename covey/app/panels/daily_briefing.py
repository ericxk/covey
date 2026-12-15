"""群日报 at the Bridge (docs/usage.md 群日报): once a day the health scan's 日报 goes to the group <state>/daily-briefings/
config.json names, as a card (cards/daily_briefing.py); the owner ticks the feature candidates to start and confirms, the
picks go to the config's project's lead, and every candidate he did not pick stays off the candidates for ``cooldown_days``.
No config.json: no thread work, nothing read but that file, nothing sent. The files are core/daily_briefing.py's.

- Sent (the ``daily_briefing`` thread, every TICK seconds): today's 日报 (``<date>.json``), once the config's ``send_at`` has
  come that day, or the day a ``send-now.json`` asks for (``bin/covey_briefing.py send``). The card's record says
  ``publishing`` before it goes out; a card surely not sent is tried again after RETRY, SEND_TRIES tries at most; one that may
  have gone (``uncertain``) is never sent again (rule 1). Candidates still in their cooldown are not listed.
- Confirmed (``claim``, app/unified.py PANELS): the owner's click alone (``owner``: app/access.py is_owner); anyone else's
  changes nothing and gets one line under the card, once each. Under the card record's lock, a card still open: every
  candidate written into the cooldown ledger (picked or skipped; none ticked is all skipped), then the record confirmed. A
  second click, a replayed event or a card already decided changes nothing more. After the acknowledgement the picks are
  handed to the lead as the owner's words (app/project/project_talk.py ``hand_to_lead``, idempotent by the card's day) and
  the whole card is drawn again (rule 9) saying who confirmed, when and what came of it.
- Expired (the thread): a card still open at its ``deadline`` (the next day's ``send_at``) is all skipped, as a click with
  nothing ticked would be, and drawn again. A confirmed card whose picks were never handed (the Bridge stopped in between)
  is handed after WAKE_AFTER seconds.
- ``main``: ``preview`` prints the whole CardKit card of a 日报 and sends nothing; ``send`` asks the running Bridge to send a
  day's card now and waits for what came of it.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from covey.app.card_actions import form_fields, tell_stale
from covey.app.card_lanes import after_ack
from covey.app.form_cards import replace_form_card, save_record
from covey.cards import daily_briefing as cards
from covey.core import daily_briefing as briefings
from covey.core import projects
from covey.core.locks import shared_file_lock
from covey.core.loops import every
from covey.core.state import Unreadable, claim_once, read_for_write, read_object
from covey.feishu.messenger import CardWriteOp, deliver_card
from covey.feishu.transport import NOT_SENT

TICK = 30
START_WAIT = 30  # After the Bridge starts: its own recovery goes first.
SEND_TRIES, RETRY = 3, 120
WAKE_AFTER = 120  # A confirmed card still handing its picks after this long (the Bridge stopped in between): handed again.
LOOK_BACK = 7  # Days of card records the thread looks at for one open past its deadline or picks not handed.
INBOUND = "inbound-messages"  # The click's event id, claimed once (as app/butler/batch_switch.py claims its own).
REQUEST = "send-now.json"
OTHERS = "只有机器人的使用者本人能确认这张日报，你这次点击没有改动。"
UNWRITABLE = "日报没有确认：冷却记录写不进去（{why}）。卡片还开着，过一会儿再点一次。"
# What the lead reads when the owner's picks reach it, and what its history and the web page show of it.
HANDED = ("[Bridge 群日报] 用户在 {day} 的群日报卡上勾了要开工的 feature，确认是用户本人点的，不是自动唤醒。{tripped}\n"
          "要开工的（{n} 项）：\n{picked}\n{skipped}"
          "照专项的规矩安排：每项开一个话题，或交给在做同一件事的话题；回复里一项一行写交给了谁。")
HANDED_SHOWN = "群日报勾选开工：{titles}"
TRIPPED = "今天巡检熔断了，自动修已暂停：{reason}。"
SKIPPED_NOTE = "没勾的 {n} 项 {days} 天内不再推荐：{titles}。\n"


def offered(record) -> tuple:
    """The candidates a card record's card lists, in its order: what its check box ``pick_<i>`` stands for."""
    slugs = record["features"]
    found = {feature.slug: feature for feature in briefings.parse(record["briefing"]).features}
    return tuple(found[slug] for slug in slugs)


def view_of(record) -> cards.View:
    briefing = briefings.parse(record["briefing"])
    return cards.View(
        briefing=briefing, offer=briefings.Offer(offered(record), int(record["cooling"]), int(record["beyond"])),
        status=record["status"] if record["status"] in (briefings.CONFIRMED, briefings.EXPIRED, briefings.NOTHING)
        else briefings.OPEN,
        owner=record["owner"], max_bugs=int(record["max_bugs"]), cooldown_days=int(record["cooldown_days"]),
        deadline=float(record["deadline"]), picked=tuple(record.get("picked") or ()),
        decided_at=float(record.get("decided_at") or 0), wake=str(record.get("wake") or cards.HANDING),
        why=str(record.get("why") or ""), project=str(record.get("project") or ""))


def new_record(config, briefing, offer, owner, now) -> dict:
    """The record of a card about to go out for ``briefing``: what it shows, kept to draw it again."""
    return {"version": briefings.VERSION, "date": briefing.date, "chat_id": config.chat_id, "project_id": config.project_id,
            "briefing": briefings.dump(briefing), "features": [feature.slug for feature in offer.features],
            "cooling": offer.cooling, "beyond": offer.beyond, "max_bugs": config.max_bugs_per_day,
            "cooldown_days": config.cooldown_days, "owner": owner, "deadline": briefings.deadline(config, briefing.date),
            "status": briefings.PUBLISHING, "created_at": now}


def handed_words(record, picked) -> tuple:
    """(what the lead's model reads, what its history shows) for the owner's ``picked`` of card ``record``."""
    briefing = briefings.parse(record["briefing"])
    skipped = [feature for feature in offered(record) if feature not in picked]
    lines = "\n".join(f"{i}. {feature.title}（slug {feature.slug}）" + (f"：{feature.why}" if feature.why else "")
                      for i, feature in enumerate(picked, 1))
    tripped = TRIPPED.format(reason=briefing.reason or "原因没写") if briefing.tripped else ""
    rest = SKIPPED_NOTE.format(n=len(skipped), days=record["cooldown_days"],
                               titles="、".join(feature.title for feature in skipped)) if skipped else ""
    prompt = HANDED.format(day=cards.day_words(briefing.date), tripped=tripped, n=len(picked), picked=lines, skipped=rest)
    return prompt, HANDED_SHOWN.format(titles="、".join(feature.title for feature in picked))


class DailyBriefing:
    """The feature object (app/unified.py PARTS ``daily_briefing``): its thread and the card's clicks (PANELS)."""
    name = "daily-briefing"

    def __init__(self, runtime, topics, messenger, voice) -> None:
        self.runtime, self.topics, self.messenger, self.voice = runtime, topics, messenger, voice
        self.handing = threading.Lock()  # One hand-off to the lead at a time: a click's follow-up and the thread's retry.
        self.said = {}  # What was last logged of each kind (a config problem, a day not ready): logged once until it changes.

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def note(self, what, line) -> None:
        if self.said.get(what) != line:
            self.said[what] = line
            self.runtime.log(line)

    def config(self, state_dir):
        try:
            found = briefings.config(state_dir)
        except briefings.Unusable as exc:
            self.note("config", f"daily briefing off: {exc}")
            return None
        self.said.pop("config", None)
        return found

    # -- the thread --------------------------------------------------------------------------------------------------------

    def tick(self, ctx, now=None) -> None:
        now = time.time() if now is None else now
        config = self.config(ctx.state_dir)
        if config is None:
            return
        state = Path(ctx.state_dir)
        for back in range(LOOK_BACK + 1):
            path = briefings.card_path(state, briefings.today(now - back * 86400))
            record = read_object(path)
            if record.get("status") == briefings.OPEN and now >= float(record["deadline"]):
                try:
                    expired = self.expire(ctx, path, now)
                except briefings.Unusable as exc:  # The ledger: the card stays open until it can be written.
                    self.note(f"expire {path.stem}", f"daily briefing {path.stem} not expired: {exc}")
                    continue
                if expired:
                    self.redraw(ctx, path)
            elif (record.get("status") == briefings.CONFIRMED and record.get("picked")
                  and record.get("wake", cards.HANDING) == cards.HANDING and now - float(record["decided_at"]) >= WAKE_AFTER):
                self.hand(ctx, path)
        request_path = briefings.folder(state) / REQUEST
        request = read_object(request_path)
        if request:
            request_path.unlink(missing_ok=True)
            date = str(request.get("date") or "")
            if briefings.DATE.fullmatch(date):
                self.runtime.log(f"daily briefing {date} asked: {self.send(ctx, config, date, now, asked=True)}")
            return
        date = briefings.today(now)
        if now >= briefings.at_minute(date, config.send_at):
            outcome = self.send(ctx, config, date, now)
            if outcome not in ("sent_before", "waiting"):
                self.note("send", f"daily briefing {date}: {outcome}")

    def send(self, ctx, config, date, now, *, asked=False) -> str:
        """One try at the card of ``date``'s 日报: what came of it, a word for the log."""
        state = Path(ctx.state_dir)
        path = briefings.card_path(state, date)
        saved = read_object(path)
        if saved and saved.get("status") != briefings.NOT_SENT:
            return "sent_before"
        tries = int(saved.get("tries") or 0)
        if saved and not asked and (tries >= SEND_TRIES or now - float(saved.get("tried_at") or 0) < RETRY):
            return "waiting"
        try:
            briefing = briefings.read_briefing(briefings.briefing_path(state, date))
            offer = briefings.offer(briefing, config, briefings.cooling(state, now))
        except FileNotFoundError:
            return "not_ready"
        except briefings.Unusable as exc:
            return f"unusable: {exc}"
        if briefing.date != date:
            return f"unusable: {date}.json 的 date 是 {briefing.date}"
        record = {**new_record(config, briefing, offer, self.runtime.owner_open_id or "", now),
                  "tries": tries + 1, "tried_at": now}
        path.parent.mkdir(parents=True, exist_ok=True)
        with shared_file_lock(path):
            current = read_for_write(path)
            if current.get("status") not in (None, briefings.NOT_SENT) or int(current.get("tries") or 0) != tries:
                return "sent_before"  # Another try came first.
            save_record(path, record)
        built = cards.briefing_card(view_of(record), date)
        result = deliver_card(self.messenger, CardWriteOp.CREATE_AND_SEND, ctx.profile, chat_id=config.chat_id, card=built,
                              key=self.voice.safe_key(self.voice.key("daily-briefing", date)), voice=self.voice)
        if result.ok:
            record = {**record, "status": briefings.OPEN if offer.features else briefings.NOTHING, "card_id": result.card_id,
                      "message_id": result.message_id, "sequence": 0, "sent_at": time.time()}
        else:
            record = {**record, "status": briefings.NOT_SENT if result.outcome == NOT_SENT else briefings.UNCERTAIN,
                      **({"card_id": result.card_id} if result.card_id else {})}
        with shared_file_lock(path):
            save_record(path, record)
        return record["status"]

    def expire(self, ctx, path, now) -> bool:
        """An open card past its deadline made all skipped: whether it was."""
        with shared_file_lock(path):
            record = read_for_write(path)
            if record.get("status") != briefings.OPEN or now < float(record["deadline"]):
                return False
            features = offered(record)
            briefings.cool_down(ctx.state_dir, [(feature, briefings.SKIPPED) for feature in features],
                                briefing_id=record["date"], now=now, days=int(record["cooldown_days"]))
            save_record(path, {**record, "status": briefings.EXPIRED, "picked": [], "decided_at": float(record["deadline"]),
                               "decided_by": "deadline"})
        self.runtime.log(f"daily briefing {record['date']} expired: {len(features)} skipped")
        return True

    # -- the card ----------------------------------------------------------------------------------------------------------

    def redraw(self, ctx, path) -> bool:
        """The whole card drawn again from its record (form_cards.py ``replace_form_card``), under the record's lock so the
        sequence it saves goes with what it drew: whether CardKit took it."""
        with shared_file_lock(path):
            record = read_for_write(path)
            if not record.get("card_id"):
                return False
            return replace_form_card(ctx, path, record, record, cards.briefing_card(view_of(record), record["date"]),
                                     self.messenger, "daily-briefing")

    @staticmethod
    def matches(raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") == cards.KIND

    def claim(self, ctx, event, raw, owner):
        """A click on a 群日报 card's 确认开工选中项 (app/unified.py PANELS), else None."""
        if not self.matches(raw):
            return None
        chat, message = str(event.get("chat_id") or ""), str(event.get("message_id") or "")
        if not owner:
            operator = str(event.get("operator_id") or "")
            if chat and message and claim_once(Path(ctx.state_dir) / INBOUND,
                                               self.voice.safe_key(f"daily-briefing-others-{message}-{operator}")):
                after_ack(lambda: self.messenger.send_message(
                    ctx.profile, chat, OTHERS, self.voice.key("daily-briefing-others", f"{message}-{operator}"),
                    reply_to_message_id=message, voice=self.voice))
            return "owner_only"
        event_id = str(event.get("event_id") or "")
        if not event_id or not claim_once(Path(ctx.state_dir) / INBOUND, "daily-briefing-" + event_id):
            return "duplicate"
        date = str(raw.get("briefing") or "")
        if briefings.DATE.fullmatch(date) is None:
            after_ack(lambda: tell_stale(self.messenger, ctx.profile, event, self.voice))
            return "daily_briefing_stale"
        fields = form_fields(event)
        if fields is None:
            return "bad_value"  # Not taken for nothing ticked: a form the Bridge cannot read skips nothing.
        path, now = briefings.card_path(ctx.state_dir, date), time.time()
        try:
            outcome = self.confirm(ctx, path, chat, message, fields, now)
        except (Unreadable, briefings.Unusable) as exc:
            said = UNWRITABLE.format(why=exc)
            self.runtime.log(f"daily briefing {date} not confirmed: {exc}")
            after_ack(lambda: self.messenger.send_message(
                ctx.profile, chat, said, self.voice.key("daily-briefing-unwritable", event_id),
                reply_to_message_id=message, voice=self.voice))
            return "daily_briefing_unwritable"
        if outcome == "daily_briefing_confirmed":
            after_ack(lambda: self.hand(ctx, path))
        elif outcome in ("daily_briefing_done", "daily_briefing_expired"):
            after_ack(lambda: self.redraw(ctx, path))
        elif outcome == "daily_briefing_stale":
            after_ack(lambda: tell_stale(self.messenger, ctx.profile, event, self.voice))
        return outcome

    def confirm(self, ctx, path, chat, message, fields, now) -> str:
        """The owner's click on the card of ``path``: the click's outcome. Under the record's lock, the cooldown ledger first
        and the record after it: a ledger that cannot be written leaves the card open (Unusable)."""
        with shared_file_lock(path):
            record = read_for_write(path)
            if not record or record.get("message_id") != message or record.get("chat_id") != chat:
                return "daily_briefing_stale"
            if record.get("status") != briefings.OPEN:
                return "daily_briefing_done"
            if now >= float(record["deadline"]):
                expired = True
            else:
                expired = False
                features = offered(record)
                picked = [feature for i, feature in enumerate(features) if fields.get(f"pick_{i}") in (True, "true")]
                briefings.cool_down(ctx.state_dir, [(feature, briefings.PICKED if feature in picked else briefings.SKIPPED)
                                                    for feature in features],
                                    briefing_id=record["date"], now=now, days=int(record["cooldown_days"]))
                save_record(path, {**record, "status": briefings.CONFIRMED, "picked": [feature.slug for feature in picked],
                                   "decided_at": now, "decided_by": "owner", "wake": cards.HANDING})
        if expired:
            self.expire(ctx, path, now)
            return "daily_briefing_expired"
        self.runtime.log(f"daily briefing {record['date']} confirmed: {len(picked)} picked of {len(features)}")
        return "daily_briefing_confirmed"

    def hand(self, ctx, path) -> None:
        """A confirmed card's picks handed to the config's project's lead, once (``hand_to_lead`` is idempotent by the
        card's day as well), what came of it saved on the record, and the card drawn again."""
        from covey.app.project import project_talk

        with self.handing:
            record = read_object(path)
            if record.get("status") == briefings.CONFIRMED and record.get("picked") and record.get("wake",
                                                                                                    cards.HANDING) == cards.HANDING:
                picked = tuple(feature for feature in offered(record) if feature.slug in record["picked"])
                project = projects.read_record(ctx.state_dir, record["project_id"])
                if not project:
                    how, why, name = cards.NO_PROJECT, "", ""
                else:
                    name = str(project.get("name") or "")
                    prompt, shown = handed_words(record, picked)
                    handed = project_talk.hand_to_lead(
                        self.topics, ctx.state_dir, project, shown, "briefing-" + self.voice.safe_key(record["date"]),
                        source_message=record["message_id"], kind="daily_briefing", prompt=prompt)
                    how, why = handed.how, handed.why
                with shared_file_lock(path):
                    current = read_for_write(path)
                    if current.get("status") == briefings.CONFIRMED:
                        save_record(path, {**current, "wake": how, "why": why, "project": name})
                self.runtime.log(f"daily briefing {record['date']} handed to the lead: {how}")
        self.redraw(ctx, path)


# -- the command line (bin/covey_briefing.py) -----------------------------------------------------------------------------

def preview(state_dir, date="", file="", now=None) -> dict:
    """The whole card a 日报 would go out as, the way the Bridge would draw it now (its config when there is one, the
    cooldown ledger, the owner's @): nothing is sent or written. Unusable or FileNotFoundError when the 日报 cannot be read."""
    now = time.time() if now is None else now
    state = Path(state_dir)
    config = briefings.config(state) or briefings.Config(chat_id="", project_id="")
    path = Path(file) if file else briefings.briefing_path(state, date or briefings.today(now))
    briefing = briefings.read_briefing(path)
    offer = briefings.offer(briefing, config, briefings.cooling(state, now))
    owner = str(read_object(state / "bot-identity.json").get("owner") or "")
    record = {**new_record(config, briefing, offer, owner, now),
              "status": briefings.OPEN if offer.features else briefings.NOTHING}
    return cards.briefing_card(view_of(record), briefing.date)


def ask_send(state_dir, date, *, wait=90.0, now=None) -> tuple:
    """(exit code, words) of asking the running Bridge to send ``date``'s card now (``send-now.json``) and waiting up to
    ``wait`` seconds for what came of it."""
    now = time.time() if now is None else now
    state = Path(state_dir)
    if briefings.config(state) is None:
        return 2, f"没有 {briefings.folder(state) / 'config.json'}：先写好群和专项再发。"
    briefings.read_briefing(briefings.briefing_path(state, date))  # Unusable or FileNotFoundError: told by main.
    path = briefings.card_path(state, date)
    saved = read_object(path)
    if saved and saved.get("status") != briefings.NOT_SENT:
        return 1, f"{date} 的日报卡已经发过了（{saved.get('status')}），不再发。"
    request = briefings.folder(state) / REQUEST
    save_record(request, {"date": date, "at": now})
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(2)
        record = read_object(path)
        if record.get("status") in (briefings.OPEN, briefings.NOTHING):
            return 0, f"已发出：{date} 的日报卡，消息 {record.get('message_id')}。"
        if record.get("status") in (briefings.NOT_SENT, briefings.UNCERTAIN) and float(record.get("tried_at") or 0) >= now:
            return 1, f"没发出：{record['status']}，看 Bridge 的日志里 daily briefing 那几行。"
    if request.exists():
        return 3, f"{wait:.0f} 秒里 Bridge 没来取发送请求：它在跑吗？请求留在 {request}，它起来后会发。"
    return 3, f"Bridge 取了发送请求，{wait:.0f} 秒里还没发完：稍后看 {path}。"


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="covey_briefing.py", description="群日报：预览卡片（不发）、请 Bridge 现在发某天的卡")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("preview", help="打印日报卡完整的 CardKit 2.0 JSON，不发群、不写文件")
    show.add_argument("--state-dir", required=True, help="这个部署的状态目录")
    show.add_argument("--date", default="", help="哪天的日报（YYYY-MM-DD，默认今天），读 daily-briefings/<日期>.json")
    show.add_argument("--file", default="", help="直接读这个日报 JSON（不放进状态目录也能预览）")
    send = sub.add_parser("send", help="请正在跑的 Bridge 现在发某天的日报卡，等它发完")
    send.add_argument("--state-dir", required=True, help="这个部署的状态目录")
    send.add_argument("--date", default="", help="哪天的日报（YYYY-MM-DD，默认今天）")
    send.add_argument("--wait", type=float, default=90.0, help="最多等几秒（默认 90）")
    args = parser.parse_args(argv)
    try:
        if args.command == "preview":
            print(json.dumps(preview(args.state_dir, args.date, args.file), ensure_ascii=False, indent=2))
            return 0
        code, words = ask_send(args.state_dir, args.date or briefings.today(time.time()), wait=args.wait)
    except FileNotFoundError as exc:
        print(f"没有这份日报：{exc.filename}", file=sys.stderr)
        return 2
    except briefings.Unusable as exc:
        print(f"日报或配置不对：{exc}", file=sys.stderr)
        return 2
    print(words, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
