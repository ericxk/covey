"""托管小结 (core/autonomy_recap.py, app/panels/autonomy_recap.py, cards/autonomy_recap.py): once a stretch of 托管 is over, or a
topic's cards were stopped in it (its cap, 信任's hours), the owner gets one compact card of what went on by itself meanwhile;
nothing when nothing did, never in the quiet hours (the 早晚汇总 says it then), never twice, a restart included."""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.channels.registry import ChannelRegistry
from covey.app.panels import autonomy_recap as recap_panel, digest as digest_panel
from covey.app.panels.autonomy_recap import AutonomyRecap, digest_says, fuses
from covey.cards import digest as digest_cards
from covey.cards.autonomy_recap import NOT_YOURS, SHOWN, recap_card, recap_text
from covey.core import autonomy_recap as recap, butler_settings, card_limits, night_auto_advance as night, quiet_hours
from covey.core.butler_settings import ALL_EXCEPT, Autonomy, TempWindow
from covey.core.channels import SEND_NOT_SENT, SEND_SENT
from covey.feishu.transport import NOT_SENT, UNCERTAIN
from covey.core.state import write_json
from covey.core.store import directory_store, transition_question
from support.world import QuestionFixture

ZONE = quiet_hours.ZONE


def at(day, hour, minute=0):
    """December 2026, Asia/Shanghai: the 14th is a Monday."""
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


DAY = at(14, 14)
WHY = "已连续自动推进 4 小时，停下来等你把关"


def held(since, until, fuses=(), quiet=False):
    return recap.Held(since, until, tuple(fuses), quiet)


class LedgerTest(unittest.TestCase):
    def test_a_stretch_runs_from_the_first_look_that_finds_a_window_open_to_the_first_that_finds_none(self):
        data = recap.step({}, False, {}, DAY - 30, False)
        self.assertEqual((data["since"], data["held"]), (None, None))
        data = recap.step(data, True, {}, DAY, False)
        self.assertEqual((data["since"], data["open"], data["held"]), (DAY, True, None))
        self.assertEqual(recap.step(data, True, {}, DAY + 30, False), data)
        over = recap.step(data, False, {}, DAY + 7200, False)
        self.assertEqual(recap.held_of(over["held"]), held(DAY, DAY + 7200))
        self.assertEqual((over["since"], over["open"]), (None, False))
        self.assertEqual(recap.step(over, False, {}, DAY + 7230, False), over)  # Nothing more until one opens again.

    def test_a_fuse_makes_a_recap_due_at_once_and_names_its_topic_once_a_stretch(self):
        earlier = {"u" * 16: (DAY - 60, "这段夜间已自动推进 2 次，停下来等你把关")}  # Stopped before this stretch.
        data = recap.step(recap.step({}, True, {}, DAY, False), True, earlier, DAY + 30, False)
        self.assertIsNone(data["held"])
        stopped = {**earlier, "t" * 16: (DAY + 600, WHY)}
        data = recap.step(data, True, stopped, DAY + 630, False)
        self.assertEqual(recap.held_of(data["held"]), held(DAY, DAY + 630, [("t" * 16, WHY)]))
        self.assertEqual(data["since"], DAY + 630)  # The next one covers from then.
        told = {**data, "held": None}
        again = {**earlier, "t" * 16: (DAY + 1200, WHY)}  # Its next card stopped too: it says so on itself.
        self.assertIsNone(recap.step(told, True, again, DAY + 1230, False)["held"])
        over = recap.step(told, False, again, DAY + 7200, False)
        self.assertEqual(recap.held_of(over["held"]), held(DAY + 630, DAY + 7200))
        self.assertEqual(over["fused"], {})  # A topic is named again in the next stretch.

    def test_a_fuse_stamped_before_the_last_recap_of_the_stretch_is_named_all_the_same(self):
        """The watcher writes a card's FUSED with the time its look began, seconds before the card is written: a recap that
        came between does not make it an earlier stretch's."""
        data = recap.step({}, True, {}, DAY, False)
        first = {"t" * 16: (DAY + 990, WHY)}
        data = {**recap.step(data, True, first, DAY + 1000, False), "held": None}  # Told.
        self.assertEqual(data["since"], DAY + 1000)
        late = {**first, "u" * 16: (DAY + 995, WHY)}  # Written after that look, stamped before it.
        found = recap.held_of(recap.step(data, True, late, DAY + 1030, False)["held"])
        self.assertEqual(found, held(DAY + 1000, DAY + 1030, [("u" * 16, WHY)]))
        over = recap.step(data, False, {}, DAY + 7200, False)
        self.assertEqual((over["since"], over["began"]), (None, None))  # The next stretch starts afresh.
        again = recap.step({**over, "held": None}, True, late, DAY + 7300, False)  # Stopped in the stretch before: not named.
        self.assertEqual((again["began"], again["held"]), (DAY + 7300, None))

    def test_recaps_due_before_one_is_told_merge_into_it(self):
        first = held(DAY, DAY + 100, [("t", "停了")])
        second = held(DAY + 200, DAY + 300, [("t", "又停了"), ("u", "也停了")], quiet=True)
        self.assertEqual(recap.merged(first, second), held(DAY, DAY + 300, [("t", "停了"), ("u", "也停了")], quiet=True))
        self.assertEqual(recap.merged(None, second), second)
        self.assertEqual(recap.held_of(recap.held_json(second)), second)
        for wrong in ({"since": "x", "until": DAY}, {"since": DAY}, [DAY, DAY + 1], None):
            with self.subTest(wrong=wrong):
                self.assertIsNone(recap.held_of(wrong))

    def test_a_recap_is_claimed_once_and_one_whose_card_failed_is_given_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertIsNone(recap.advance(state, True, {}, DAY, False))
            due = recap.advance(state, False, {}, DAY + 7200, False)
            self.assertEqual(due, held(DAY, DAY + 7200))
            self.assertTrue(recap.claim(state, due, DAY + 7200))
            self.assertFalse(recap.claim(state, due, DAY + 7230))
            self.assertIsNone(recap.advance(state, False, {}, DAY + 7260, False))
            recap.release(state, due, DAY + 7200)
            self.assertEqual(json.loads(recap.path(state).read_text(encoding="utf-8"))["told"], [])
            self.assertEqual(recap.advance(state, False, {}, DAY + 7290, False), due)
            # Another recap merged in after a look read it: that look's claim takes nothing.
            recap.advance(state, True, {}, DAY + 8000, False)
            both = recap.advance(state, False, {}, DAY + 9000, False)
            self.assertEqual(both, held(DAY, DAY + 9000))
            self.assertFalse(recap.claim(state, due, DAY + 9000))
            self.assertTrue(recap.claim(state, both, DAY + 9000, recap.EMPTY))
            told = json.loads(recap.path(state).read_text(encoding="utf-8"))["told"]
            self.assertEqual(told, [{"since": DAY, "until": DAY + 9000, "at": DAY + 9000, "how": recap.EMPTY}])


def settings(temp=TempWindow(DAY, DAY + 7200, "开会 2 小时", "standard"), quiet="22:00-09:00"):
    return butler_settings.Settings(quiet_hours=quiet, autonomy_v2=Autonomy(scope_mode=ALL_EXCEPT, temp_window=temp))


class TickTest(QuestionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx_topic.state_dir
        self.look = SimpleNamespace(state_dir=self.state, profile=None)
        self.recap = AutonomyRecap(self.app.runtime, self.app.messenger, self.app.voice)
        space = mock.patch.object(self.app.runtime.access, "owner_space", return_value="oc_chat")
        space.start()
        self.addCleanup(space.stop)
        # The test runner keeps its temp files on tmpfs, whose directory mtime moves by the kernel's tick (1 ms) and under
        # load not even that: a record written here a few ms after a look can leave questions/ with the mtime that look
        # read, and a catch-up within FRESH_SECONDS of it then skips the disk (core/store.py _check). The NAS the Bridge
        # keeps its state on stamps each write to the ns. Each look here reads the disk.
        fresh = mock.patch("covey.core.store.FRESH_SECONDS", 0.0)
        fresh.start()
        self.addCleanup(fresh.stop)
        self.on(settings())

    def on(self, found):
        write_json(self.state / butler_settings.FILE, butler_settings.to_json(found))

    def save(self, token, **extra):
        """``token``'s record written whole as another process writes it (a new file renamed over it, which this process's
        questions' index sees at its next catch-up)."""
        saved = {**self.record, "token": token, **extra}
        self.replace(token, json.dumps(saved, ensure_ascii=False))
        return saved

    def replace(self, token, text):
        spare = self.state / "questions" / f".{token}.tmp"
        spare.write_text(text, encoding="utf-8")
        os.replace(spare, self.state / "questions" / f"{token}.json")

    def went_on(self, token, when, label="开会 2 小时", level="standard", mode=night.BUSY, status="answered", **extra):
        return self.save(token, **extra, status=status, response_kind=night.KIND, answered_at=when,
                         answer_by={"party": "bridge", "channel": "auto"}, answers={"scope": {"answers": ["全部"]}},
                         **{night.RECORD: {"at": when, "wait": 600, "until": DAY + 7200, "mode": mode, "level": level,
                                           "label": label}})

    def digest_goes(self, now, card=False, ok=True):
        """The 早晚汇总 of the owner's private chat at ``now``, built and sent as the Bridge does (app/panels/digest.py): as a
        card (``card``: Feishu took it, its message kept) or its text; ``ok`` false: Feishu said it did not go."""
        runtime = SimpleNamespace(log=lambda _: None, shutdown=threading.Event(),
                                  access=SimpleNamespace(owner_chat=lambda: "oc_chat", notify_chat=lambda: "oc_chat"))
        messenger = mock.Mock()

        def send(*args, on_card=None, **kw):
            if ok and card:
                on_card("om_digest")
            return ok
        messenger.send_message.side_effect = send
        messenger.last_outcome.return_value = NOT_SENT
        feature = digest_panel.Digest(runtime, messenger, self.app.voice)
        feature.link = lambda ctx, chat, text, cards=None: text
        feature.url = lambda ctx, topic, card="": ""
        with mock.patch("time.time", return_value=now):
            feature.tick(self.look, digest_panel.configured(state_dir=self.state), now=now)
        self.assertEqual(messenger.send_message.call_count, 1)

    def confirmed(self, token):
        """The answer of ``token``, on its way, confirmed as the Bridge confirms it (core/store.py: the index sees it)."""
        self.assertTrue(transition_question(self.state / "questions" / f"{token}.json", {"submitting"}, status="answered",
                                            delivery_state="delivered"))

    def night_to_the_digest(self, read_end):
        """托管 of a night to end at 09:30 with the quiet hours, the morning digest's time; c went on at 02:00, and the last
        look before the end (09:29:40) read ``read_end`` for it. 09:30 returned."""
        end = at(15, 9, 30)
        self.on(settings(temp=TempWindow(at(14, 23), read_end, night.BUSY_LABEL, "standard"), quiet="22:00-09:30"))
        self.tick(at(14, 23))
        self.went_on("c" * 16, at(15, 2), label=night.BUSY_LABEL)
        self.assertEqual(self.tick(end - 20), ("", []))
        return end

    def tick(self, now, sent=SEND_SENT, recap_=None):
        with mock.patch.object(AutonomyRecap, "send", return_value=sent) as send:
            said = (recap_ or self.recap).tick(self.look, now=now)
        return said, [call.args[2] for call in send.call_args_list]

    def test_the_end_of_a_stretch_sends_one_recap_and_a_restart_does_not_send_it_again(self):
        self.assertEqual(self.tick(DAY), ("", []))
        self.went_on("c" * 16, DAY + 1800)
        self.save("e" * 16, shown_at=DAY + 2400, question_message_id="om_e")  # Asked meanwhile, waits for him.
        self.assertEqual(self.tick(DAY + 3600), ("", []))
        self.on(settings(temp=None))  # The window is over (or ended).
        said, views = self.tick(DAY + 7230)
        self.assertEqual((said, len(views)), (recap.SENT, 1))
        view = views[0]
        # Found over 30 seconds after its end: the stretch ends at its end, nothing went on after it.
        self.assertEqual((view["since"], view["until"], view["waiting"], view["fuses"]), (DAY, DAY + 7200, 1, []))
        self.assertEqual([(row["pick"], row["level"], row["span"]) for row in view["rows"]],
                         [("全部", "standard", "临时窗「开会 2 小时」")])
        self.assertTrue(view["web"].endswith("/settings/autonomy") or view["web"] == "")
        self.assertEqual(self.tick(DAY + 7260), ("", []))
        restarted = AutonomyRecap(self.app.runtime, self.app.messenger, self.app.voice)
        self.assertEqual(self.tick(DAY + 7290, recap_=restarted), ("", []))

    def test_a_stretch_in_which_nothing_went_on_sends_nothing(self):
        self.tick(DAY)
        self.on(settings(temp=None))
        self.assertEqual(self.tick(DAY + 7230), (recap.EMPTY, []))
        told = json.loads(recap.path(self.state).read_text(encoding="utf-8"))["told"]
        self.assertEqual([row["how"] for row in told], [recap.EMPTY])
        self.assertEqual(self.tick(DAY + 7260), ("", []))

    def test_a_topic_stopped_sends_a_recap_at_once_naming_it_once(self):
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 600)
        self.save("e" * 16, shown_at=DAY + 900, question_message_id="om_e", **{night.FUSED: night.fuse(WHY, DAY + 900)})
        said, views = self.tick(DAY + 930)
        self.assertEqual((said, len(views)), (recap.SENT, 1))
        self.assertEqual([fuse["why"] for fuse in views[0]["fuses"]], [WHY])
        self.assertEqual((len(views[0]["rows"]), views[0]["waiting"]), (1, 1))  # The card stopped waits for him too.
        self.save("f" * 16, shown_at=DAY + 1200, **{night.FUSED: night.fuse(WHY, DAY + 1200)})
        self.assertEqual(self.tick(DAY + 1230), ("", []))
        self.on(settings(temp=None))
        self.assertEqual(self.tick(DAY + 7230), (recap.EMPTY, []))  # Nothing more went on after it.

    def test_a_recap_due_in_the_quiet_hours_waits_for_them_and_the_morning_digest_says_it(self):
        night_window = TempWindow(at(14, 21), at(14, 23), night.BUSY_LABEL, "standard")
        self.on(settings(temp=night_window))
        self.tick(at(14, 21))
        self.went_on("c" * 16, at(14, 22, 30), label=night.BUSY_LABEL)
        self.on(settings(temp=None))
        self.assertEqual(self.tick(at(14, 23)), ("", []))  # Held over the quiet hours.
        self.assertEqual(self.tick(at(15, 6)), ("", []))
        self.assertEqual(self.tick(at(15, 9, 0)), ("", []))  # The 09:30 digest comes within half an hour: it waits.
        write_json(self.state / digest_panel.RECORD, {"last_slot": at(15, 9, 30), "sent_at": at(15, 9, 30) + 5,
                                                      "auto_listed": {"c" * 16: at(15, 9, 30)}})
        self.assertEqual(self.tick(at(15, 9, 31)), (recap.DIGEST, []))
        self.assertEqual(self.tick(at(15, 9, 32)), ("", []))

    def test_a_night_of_托管_that_ends_with_the_quiet_hours_is_said_by_the_morning_digest_too(self):
        self.on(settings(temp=TempWindow(at(14, 23), at(15, 9), night.BUSY_LABEL, "standard")))
        self.tick(at(14, 23))
        self.went_on("c" * 16, at(15, 2), label=night.BUSY_LABEL)
        self.on(settings(temp=None))
        self.assertEqual(self.tick(at(15, 9) + 10), ("", []))  # Not quiet any more, but the 09:30 digest lists it.
        write_json(self.state / digest_panel.RECORD, {"last_slot": at(15, 9, 30), "sent_at": at(15, 9, 30) + 5,
                                                      "auto_listed": {"c" * 16: at(15, 9, 30)}})
        self.assertEqual(self.tick(at(15, 9, 31)), (recap.DIGEST, []))

    def test_a_night_that_ends_at_the_digests_time_found_over_seconds_late_is_said_by_it(self):
        """托管 and the quiet hours end at 09:30, the morning digest's time; the look that finds it over comes ten seconds
        later, the digest has gone at 09:30:05 with the same cards: the stretch ends at 09:30, the recap is not sent."""
        end = at(15, 9, 30)
        self.on(settings(temp=TempWindow(at(14, 23), end, night.BUSY_LABEL, "standard"), quiet="22:00-09:30"))
        self.tick(at(14, 23))
        self.went_on("c" * 16, at(15, 2), label=night.BUSY_LABEL)
        self.assertEqual(self.tick(end - 20), ("", []))  # Still on, to end at 09:30.
        self.on(settings(temp=None, quiet="22:00-09:30"))
        write_json(self.state / digest_panel.RECORD, {"last_slot": end, "sent_at": end + 5, "auto_listed": {"c" * 16: end}})
        self.assertEqual(self.tick(end + 10), (recap.DIGEST, []))
        told = json.loads(recap.path(self.state).read_text(encoding="utf-8"))["told"]
        self.assertEqual([(row["until"], row["how"]) for row in told], [(end, recap.DIGEST)])

    def test_a_card_confirmed_after_the_digest_went_is_the_one_the_recap_lists(self):
        """d went out at 09:29:56 and was confirmed at 09:30:05; the digest went at 09:30:02 with c only: the recap lists d,
        not c again, and says how many the digest listed."""
        end = self.night_to_the_digest(at(15, 9, 30))
        self.went_on("d" * 16, end - 4, label=night.BUSY_LABEL, status="submitting")
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.digest_goes(end + 2)
        self.confirmed("d" * 16)
        said, views = self.tick(end + 10)
        self.assertEqual((said, [([row.get("token") for row in view["rows"]], view.get("said")) for view in views]),
                         (recap.SENT, [(["d" * 16], 1)]))
        self.assertIn("这段托管里自动推进 1 笔（另有 1 笔已在早晚汇总里列出）", recap_text(views[0]))
        self.assertEqual(self.tick(end + 40), ("", []))

    def test_a_stretch_made_longer_whose_cards_the_digest_listed_all_is_said_by_it(self):
        """Read to end at 09:29:50, made longer unseen, d went on at 09:29:56 and it was ended: the look at 09:30:10 ends the
        stretch then, past the digest's time; the digest at 09:30:02 listed c and d, so the recap is not sent again."""
        end = self.night_to_the_digest(at(15, 9, 30) - 10)
        self.went_on("d" * 16, end - 4, label=night.BUSY_LABEL)
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.digest_goes(end + 2)
        self.assertEqual(self.tick(end + 10), (recap.DIGEST, []))
        told = json.loads(recap.path(self.state).read_text(encoding="utf-8"))["told"]
        self.assertEqual([(row["until"], row["how"]) for row in told], [(end + 10, recap.DIGEST)])

    def test_a_card_that_went_on_after_the_digest_in_a_stretch_made_longer_is_the_one_the_recap_lists(self):
        end = self.night_to_the_digest(at(15, 9, 30) - 10)
        self.digest_goes(end + 2)  # c only: d goes on at 09:30:04, in the hour the window was made longer by.
        self.went_on("d" * 16, end + 4, label=night.BUSY_LABEL)
        self.on(settings(temp=None, quiet="22:00-09:30"))
        said, views = self.tick(end + 10)
        self.assertEqual((said, [([row.get("token") for row in view["rows"]], view.get("said")) for view in views]),
                         (recap.SENT, [(["d" * 16], 1)]))

    def test_an_answer_still_on_its_way_holds_the_recap_until_it_is_confirmed(self):
        """Its only card went out after the end the last look read, still submitting when the look finds the stretch over:
        the stretch ends at that look, and the recap waits for the answer, then lists it."""
        end = self.night_to_the_digest(at(15, 9, 30) - 10)
        self.went_on("d" * 16, end - 4, label=night.BUSY_LABEL, status="submitting")
        (self.state / "questions" / ("c" * 16 + ".json")).unlink()  # d only.
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.assertEqual(self.tick(end + 10), ("", []))
        self.assertEqual(self.tick(end + 40), ("", []))
        self.confirmed("d" * 16)
        said, views = self.tick(end + 70)
        self.assertEqual((said, [([row.get("token") for row in view["rows"]], view["until"]) for view in views]),
                         (recap.SENT, [(["d" * 16], end + 10)]))

    def test_an_answer_never_confirmed_holds_the_recap_settle_wait_at_most(self):
        end = self.night_to_the_digest(at(15, 9, 30) - 10)
        self.went_on("d" * 16, end - 4, label=night.BUSY_LABEL, status="submitting")
        (self.state / "questions" / ("c" * 16 + ".json")).unlink()
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.assertEqual(self.tick(end - 4 + recap_panel.SETTLE_WAIT - 5), ("", []))
        self.assertEqual(self.tick(end - 4 + recap_panel.SETTLE_WAIT + 5), (recap.EMPTY, []))

    def test_an_answer_the_index_has_not_followed_yet_is_waited_for_not_told_as_nothing(self):
        """The Bridge's questions' index follows the disk a second late (core/store.py follow): an answer another process wrote
        as it went out just before the look that finds the stretch over is not in it yet. The look has it catch up first, so
        the recap waits for the answer, then lists it; never told as 0 笔."""
        self.assertEqual(self.tick(DAY), ("", []))
        self.save("d" * 16)  # Asked in the window, pending as the index reads it.
        self.assertEqual(self.tick(DAY + 3600), ("", []))
        self.following()
        self.went_on("d" * 16, DAY + 7199, status="submitting")
        self.on(settings(temp=None))
        self.assertEqual(self.tick(DAY + 7200.25), ("", []))
        self.went_on("d" * 16, DAY + 7199)
        said, views = self.tick(DAY + 7230)
        self.assertEqual((said, [[row["token"] for row in view["rows"]] for view in views]), (recap.SENT, [["d" * 16]]))

    def following(self):
        """The questions' index following the disk as the Bridge's does (core/store.py follow), its first catch-up over and
        none of its own after it in a test."""
        questions = directory_store(self.state / "questions")
        questions.follow(every=3600)
        self.addCleanup(questions.unfollow)
        for _ in range(200):
            if questions.follow_state()["since"] is not None:
                return questions
            threading.Event().wait(0.05)
        self.fail("the index's first catch-up did not end")

    def test_a_card_stamped_in_the_span_the_disk_has_gone_on_holds_the_recap_the_index_not_knowing_it(self):
        """A catch-up finds another process's write by the note it appends to the journal after it: one written just before
        the look may not have its note there yet. The span's cards stamped to go on, pending in the index, are read by name."""
        self.assertEqual(self.tick(DAY), ("", []))
        self.went_on("d" * 16, DAY + 7199, status="pending")  # Stamped to go on at 7199, pending as the index reads it.
        self.assertEqual(self.tick(DAY + 3600), ("", []))
        questions = self.following()
        self.went_on("d" * 16, DAY + 7199, status="submitting")
        self.on(settings(temp=None))
        with mock.patch.object(questions, "catch_up"):  # Its note not in the journal yet: the catch-up finds nothing.
            self.assertEqual(self.tick(DAY + 7200.25), ("", []))
        self.went_on("d" * 16, DAY + 7199)
        said, views = self.tick(DAY + 7230)
        self.assertEqual((said, [[row["token"] for row in view["rows"]] for view in views]), (recap.SENT, [["d" * 16]]))

    def test_a_card_of_the_chat_the_index_cannot_read_holds_the_recap_settle_wait_at_most(self):
        """A card of the owner's space the look's catch-up cannot read may have gone on: the recap is the next look's, until
        SETTLE_WAIT after the stretch's end; then it goes as it stands."""
        self.assertEqual(self.tick(DAY), ("", []))
        self.save("d" * 16)
        self.assertEqual(self.tick(DAY + 3600), ("", []))
        self.replace("d" * 16, "{broken")
        self.on(settings(temp=None))
        self.assertEqual(self.tick(DAY + 7230), ("", []))
        self.assertEqual(self.tick(DAY + 7200 + recap_panel.SETTLE_WAIT - 5), ("", []))
        self.assertEqual(self.tick(DAY + 7200 + recap_panel.SETTLE_WAIT + 5), (recap.EMPTY, []))

    def test_cards_the_digest_folded_into_another_n_are_the_ones_the_recap_lists(self):
        """The digest's card lists so many cards by name, the rest one 另有 N 项 line: those are not taken for listed (digest.json
        ``auto_listed``), so the recap lists them."""
        end = self.night_to_the_digest(at(15, 9, 30))
        for number in range(digest_cards.SHOWN):  # Newer than c: c is the one past what the digest lists by name.
            self.went_on(f"{number:016x}", at(15, 3) + number, label=night.BUSY_LABEL)
        directory_store(self.state / "questions").catch_up()  # The index has read them all before the digest.
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.digest_goes(end + 2, card=True)
        self.assertEqual(len(digest_panel.auto_listed(self.state)), digest_cards.SHOWN)
        said, views = self.tick(end + 10)
        self.assertEqual((said, [([row["token"] for row in view["rows"]], view.get("said")) for view in views]),
                         (recap.SENT, [(["c" * 16], digest_cards.SHOWN)]))

    def older_digest(self, part):
        """digest.json as a release before rows had a token wrote it: no ``auto_listed``, no token in the rows of ``part``
        (``sent``: the cards kept; ``pending``: the one to try again), nor the rows the card shows."""
        record = json.loads((self.state / digest_panel.RECORD).read_text(encoding="utf-8"))
        record.pop("auto_listed", None)
        if part == "sent":
            views = [entry["view"] for entry in record["sent"].values()]
        else:
            record["pending"].pop("shown", None)
            views = [record["pending"]["view"]]
        for view in views:
            for row in view["auto_advanced"]:
                row.pop("token")
        write_json(self.state / digest_panel.RECORD, record)

    def test_a_digest_sent_before_rows_had_a_token_is_known_by_each_cards_message(self):
        """A card an older release sent (kept, its rows without a token): a row is the card whose message it names when
        exactly one card that went on has it, so the recap does not list it again; one it cannot tell (no message, or one
        two cards have) the recap lists."""
        end = self.night_to_the_digest(at(15, 9, 30))
        self.went_on("c" * 16, at(15, 2), label=night.BUSY_LABEL, question_message_id="om_card_c")
        self.went_on("d" * 16, at(15, 3), label=night.BUSY_LABEL)
        for token in ("e" * 16, "f" * 16):
            self.went_on(token, at(15, 4), label=night.BUSY_LABEL, question_message_id=f"om_{token}",
                         mirror_message_id="om_shared")  # Both cards' mirror: not one card.
        directory_store(self.state / "questions").catch_up()  # The index has read them all before the digest.
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.digest_goes(end + 2, card=True)
        self.older_digest("sent")
        said, views = self.tick(end + 10)
        self.assertEqual((said, [(sorted(row["token"] for row in view["rows"]), view.get("said")) for view in views]),
                         (recap.SENT, [(["d" * 16, "e" * 16, "f" * 16], 1)]))

    def test_a_digest_an_older_release_left_to_try_again_lists_its_rows_by_their_cards_message(self):
        """Feishu refused the digest an older release built; this one sends it again: its rows without a token are the cards
        whose message they name, so the recap is said by the digest."""
        end = self.night_to_the_digest(at(15, 9, 30))
        self.went_on("c" * 16, at(15, 2), label=night.BUSY_LABEL, question_message_id="om_card_c")
        directory_store(self.state / "questions").catch_up()  # The index has read it before the digest.
        self.on(settings(temp=None, quiet="22:00-09:30"))
        self.digest_goes(end + 2, ok=False)
        self.older_digest("pending")
        self.digest_goes(end + 2 + digest_panel.RETRY, card=True)
        self.assertEqual(digest_panel.auto_listed(self.state), {"c" * 16})
        self.assertEqual(self.tick(end + 70), (recap.DIGEST, []))

    def test_a_stretch_ended_early_or_made_longer_ends_when_it_did(self):
        self.tick(DAY)  # On, to end at DAY + 7200.
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))  # Ended an hour early: the look that finds it over is when.
        said, views = self.tick(DAY + 3630)
        self.assertEqual((said, views[0]["until"]), (recap.SENT, DAY + 3630))
        self.on(settings(temp=TempWindow(DAY + 4000, DAY + 5000, "开会", "standard")))
        self.tick(DAY + 4000)
        self.on(settings(temp=TempWindow(DAY + 4000, DAY + 8600, "开会", "standard")))  # Made longer meanwhile.
        self.tick(DAY + 4500)
        self.went_on("e" * 16, DAY + 6000, label="开会")  # After the end it first had: the recap lists it.
        self.on(settings(temp=None))
        said, views = self.tick(DAY + 8640)
        self.assertEqual((said, views[0]["until"], len(views[0]["rows"])), (recap.SENT, DAY + 8600, 1))

    def test_a_window_made_longer_unseen_ends_at_the_look_that_finds_it_over_with_what_went_on_after_its_first_end(self):
        """The last look read its end; it was made longer after that look, a card went on after the end first read, and it
        was closed again before the next look, or no look came until its longer end: the stretch ends at the look that finds
        it over, that card listed (a 早晚汇总 of the first end did not list it)."""
        for closed, looked in ((DAY + 7210, DAY + 7220), (DAY + 10800, DAY + 10830)):
            with self.subTest(looked=looked - DAY):
                recap.path(self.state).unlink(missing_ok=True)
                self.on(settings())
                self.tick(DAY)
                self.tick(DAY + 7190)  # On, to end at DAY + 7200 as this look reads it.
                self.on(settings(temp=TempWindow(DAY, DAY + 10800, "开会 2 小时", "standard")))  # Made longer: unseen.
                self.went_on("c" * 16, DAY + 7205)
                self.on(settings(temp=None if closed < DAY + 10800 else TempWindow(DAY, closed, "开会 2 小时", "standard")))
                said, views = self.tick(looked)
                self.assertEqual((said, views[0]["until"], len(views[0]["rows"])), (recap.SENT, looked, 1))

    def test_a_recap_that_names_a_topic_stopped_is_not_left_to_the_digest(self):
        self.on(settings(temp=TempWindow(at(14, 21), at(14, 23), night.BUSY_LABEL, "standard")))
        self.tick(at(14, 21))
        self.save("e" * 16, shown_at=at(14, 22), **{night.FUSED: night.fuse(WHY, at(14, 22, 30))})
        self.assertEqual(self.tick(at(14, 22, 31)), ("", []))  # Due in the quiet hours: held.
        self.on(settings(temp=None))
        self.tick(at(14, 23))
        write_json(self.state / digest_panel.RECORD, {"last_slot": at(15, 9, 30), "sent_at": at(15, 9, 30) + 5})
        said, views = self.tick(at(15, 9, 1))  # The 09:30 digest would not say which topic stopped, nor why.
        self.assertEqual((said, [fuse["why"] for fuse in views[0]["fuses"]]), (recap.SENT, [WHY]))

    def test_a_recap_the_digest_did_not_say_goes_after_its_grace(self):
        self.on(settings(temp=TempWindow(at(14, 21), at(14, 23), night.BUSY_LABEL, "standard")))
        self.tick(at(14, 21))
        self.went_on("c" * 16, at(14, 22, 30), label=night.BUSY_LABEL)
        self.on(settings(temp=None))
        self.tick(at(14, 23))
        # The digest's time went by with nothing to list (or given up): it moved its time only, the recap still goes.
        write_json(self.state / digest_panel.RECORD, {"last_slot": at(15, 9, 30), "sent_at": at(14, 21, 30)})
        self.assertEqual(self.tick(at(15, 9, 35)), ("", []))
        said, views = self.tick(at(15, 9, 41))
        self.assertEqual((said, len(views)), (recap.SENT, 1))
        self.assertEqual((views[0]["since"], views[0]["until"]), (at(14, 21), at(14, 23)))

    def test_without_a_digest_soon_the_recap_goes_once_the_quiet_hours_are_over(self):
        write_json(self.state / butler_settings.FILE, {**butler_settings.to_json(settings(
            temp=TempWindow(at(14, 21), at(14, 23), night.BUSY_LABEL, "standard"))), "digest_times": "off"})
        self.tick(at(14, 21))
        self.went_on("c" * 16, at(14, 22, 30), label=night.BUSY_LABEL)
        write_json(self.state / butler_settings.FILE, {**butler_settings.to_json(settings(temp=None)), "digest_times": "off"})
        self.assertEqual(self.tick(at(14, 23)), ("", []))
        self.assertEqual(self.tick(at(15, 9, 1))[0], recap.SENT)
        self.assertEqual(digest_says(self.state, held(at(14, 21), at(14, 23), quiet=True), at(15, 9, 1), lambda _: None), "")

    def test_a_card_that_failed_is_tried_again_and_one_that_may_have_gone_is_not(self):
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))
        self.assertEqual(self.tick(DAY + 7230, sent=SEND_NOT_SENT)[0], "failed")
        said, views = self.tick(DAY + 7290)
        self.assertEqual((said, views[0]["until"]), (recap.SENT, DAY + 7200))
        self.on(settings(temp=TempWindow(DAY + 8000, DAY + 9000, night.BUSY_LABEL, "standard")))
        self.tick(DAY + 8000)
        self.went_on("e" * 16, DAY + 8500)
        self.on(settings(temp=None))
        with mock.patch.object(AutonomyRecap, "send", side_effect=TimeoutError) as send:
            self.assertEqual(self.recap.tick(self.look, now=DAY + 9030), "uncertain")
        send.assert_called_once()
        self.assertEqual(self.tick(DAY + 9060), ("", []))  # Never sent twice.

    def test_a_card_that_failed_goes_again_through_the_real_channels_dedup(self):
        """The notices' 3-minute dedup (app/channels/registry.py claim_push) keys a try, not the recap: the try after a
        failure is not taken for one already pushed."""
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))
        self.app.runtime.channels = ChannelRegistry()
        tries = []

        def send_message(profile, chat, text, key, **kwargs):
            tries.append(key)
            return len(tries) > 1  # The first fails outright.
        self.app.messenger.send_message.side_effect = send_message
        self.app.messenger.last_outcome = mock.Mock(return_value=NOT_SENT)  # Feishu refused it: surely not sent.
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.runtime.access, "channel_enabled", return_value=True, create=True):
            said = [self.recap.tick(self.look, now=DAY + 7230 + 30 * n) for n in range(3)]
        self.assertEqual(said, ["failed", recap.SENT, ""])
        self.assertEqual(len(tries), 2)
        self.assertEqual(tries[0], tries[1])  # Feishu's idempotency key is the span's.
        told = json.loads(recap.path(self.state).read_text(encoding="utf-8"))["told"]
        self.assertEqual([row["how"] for row in told], [recap.SENT])

    def test_a_card_that_may_have_gone_stays_told_and_is_never_sent_again(self):
        """Feishu's send returned no message, and the transport cannot say it did not go (a timeout, an unconfirmed answer):
        as the 超时提醒's, kept as told, past the dedup's three minutes too."""
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))
        self.app.runtime.channels = ChannelRegistry()
        self.app.messenger.send_message.reset_mock()
        self.app.messenger.send_message.return_value = False
        self.app.messenger.last_outcome = mock.Mock(return_value=UNCERTAIN)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.runtime.access, "channel_enabled", return_value=True, create=True), \
                mock.patch.object(recap, "release", wraps=recap.release) as release:
            said = [self.recap.tick(self.look, now=DAY + 7230 + 30 * n) for n in (0, 1, 2, 10)]
        release.assert_not_called()
        self.assertEqual(self.app.messenger.send_message.call_count, 1)
        self.assertEqual(said, ["uncertain", "", "", ""])

    def test_with_no_channel_to_go_by_a_recap_is_told_unsent_and_the_ledger_left_alone(self):
        """A page-only Bridge: Feishu off, no other channel ready. Given back, the recap was claimed and given back again at
        every look, the ledger written twice each time, and never went."""
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))
        self.app.runtime.channels = ChannelRegistry()
        self.app.messenger.send_message.reset_mock()
        with mock.patch.object(self.app.runtime.access, "channel_enabled", return_value=False, create=True), \
                mock.patch.object(recap, "release", wraps=recap.release) as release:
            said = [self.recap.tick(self.look, now=DAY + 7230 + 30 * n) for n in range(3)]
        release.assert_not_called()
        ledger = json.loads(recap.path(self.state).read_text(encoding="utf-8"))
        self.assertIsNone(ledger["held"])
        self.assertEqual([(row["since"], row["until"]) for row in ledger["told"]], [(DAY, DAY + 7200)])
        self.app.messenger.send_message.assert_not_called()
        self.assertEqual(said, [recap_panel.NOWHERE, "", ""])

    def test_the_card_goes_to_the_owners_private_chat(self):
        self.tick(DAY)
        self.went_on("c" * 16, DAY + 1800)
        self.on(settings(temp=None))
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"), \
                mock.patch("covey.app.panels.autonomy_recap.route_system_notice", return_value=("feishu", "")):
            self.assertEqual(self.recap.tick(self.look, now=DAY + 7230), recap.SENT)
        call = self.app.messenger.send_message.call_args
        self.assertEqual(call.args[1], "oc_dm")
        self.assertTrue(call.args[2].startswith("**托管小结**"), call.args[2])
        self.assertIn("托管小结", json.dumps(call.kwargs["card"], ensure_ascii=False))

    def test_the_pending_cards_a_fuse_stopped_by_topic(self):
        rows = [{"topic_id": "t", **{night.FUSED: night.fuse("早", DAY)}},
                {"topic_id": "t", **{night.FUSED: night.fuse("晚", DAY + 60)}},
                {"topic_id": "u", "status": "answered", **{night.FUSED: night.fuse("答了", DAY)}},
                {"topic_id": "", **{night.FUSED: night.fuse("没话题", DAY)}}, {"topic_id": "v"}]
        self.assertEqual(fuses(rows), {"t": (DAY + 60, "晚")})


def view(**fields):
    row = {"topic": "t" * 16, "label": "T12", "title": "改登录页", "pick": "CSV（推荐）", "state": "在做", "tone": "running",
           "mode": "busy", "when": "忙碌托管期间", "level": "standard", "span": "临时窗「开会 2 小时」", "url": "https://x/t"}
    return {"since": DAY, "until": DAY + 7200, "rows": [row], "waiting": 2,
            "fuses": [{"label": "T13", "title": "导出报表", "why": WHY, "url": "https://x/t13"}], "web": "https://x/settings/autonomy",
            **fields}


class CardTest(unittest.TestCase):
    def test_the_card_says_the_span_the_counts_the_topics_stopped_and_the_rows(self):
        card = json.dumps(recap_card(view()), ensure_ascii=False)
        for words in ("托管小结", "1 自动推进", "2 等你", "**T13**", "**导出报表**", WHY, "https://x/t13", "**T12**", "**改登录页**",
                      "标准托管 · 临时窗「开会 2 小时」按推荐选了「CSV（推荐）」", NOT_YOURS, "看托管记录",
                      "https://x/settings/autonomy", "另有 2 张问题卡没自动推进，在等你处理"):
            with self.subTest(words):
                self.assertIn(words, card)
        text = recap_text(view())
        self.assertTrue(text.startswith("**托管小结**（"), text)
        self.assertIn("T13「导出报表」" + WHY, text)
        self.assertIn("。托管记录：https://x/settings/autonomy", text)

    def test_without_the_page_no_button_and_more_rows_than_shown_are_counted(self):
        many = view(web="", waiting=0, fuses=[], rows=view()["rows"] * (SHOWN + 2))
        card = json.dumps(recap_card(many), ensure_ascii=False)
        self.assertNotIn("看托管记录", card)
        self.assertNotIn("0 等你", card)
        self.assertIn("另有 2 笔", card)
        self.assertIn("没有拦下要你处理的问题卡", card)
        self.assertEqual(recap_text(many).count("按推荐选了"), SHOWN)

    def test_a_recap_of_a_stop_alone_says_nothing_went_on_and_counts_no_zero(self):
        alone = view(rows=[], waiting=0)
        self.assertIn("这段托管里没有新的自动推进", recap_text(alone))
        card = recap_card(alone)
        self.assertNotIn("text_tag_list", card["header"])
        self.assertEqual(card["config"]["summary"]["content"], "托管小结 · 1 个话题停下等你")

    def test_many_topics_stopped_are_listed_up_to_shown_and_the_card_stays_within_what_feishu_takes(self):
        fuse = view()["fuses"][0]
        many = view(rows=view()["rows"] * SHOWN, fuses=[{**fuse, "label": f"T9{n:02d}", "title": "一个比较长的话题标题用来量大小" * 2}
                                                       for n in range(30)])
        card = recap_card(many)
        self.assertIsNone(card_limits.check(card, message=True))
        drawn = json.dumps(card, ensure_ascii=False)
        self.assertIn("另有 25 个话题停下", drawn)
        self.assertEqual(sum(f"**T9{n:02d}**" in drawn for n in range(30)), SHOWN)
        text = recap_text(many)
        self.assertIn("另有 25 个话题停下", text)
        self.assertEqual(text.count(WHY), SHOWN)


if __name__ == "__main__":
    unittest.main()
