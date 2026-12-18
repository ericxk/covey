"""Proxy replies (代答): taking messages in, as the owner (the IM events are the bot's and never show the
owner's chats). ``listen`` is a Bridge worker: every LIST_SECONDS (an active chat ACTIVE_LIST_SECONDS, within
LISTS a round) it lists the chats whose chat_id it knows, every SEARCH_SECONDS it searches the whitelisted
groups for messages that @ the owner and all private messages from people (one search, whatever the
whitelist's size: chats without a chat_id yet and replies inside threads, which no list shows), keeping the
whitelisted senders'. What is new waits in ``inbox``; Proxy.run, the only worker that writes batches, takes
it (``drain_inbox``) at once (Proxy.wake) and every POLL_SECONDS. Reads back off on failures (``guarded``); after a
Feishu 9499 rate limit the search waits longer and reads fewer pages, and a round that starts the search lists later
and fewer chats, so the two do not hit the owner's user app in the same instant.

Held by Proxy as ``intake``. Network calls only, under no lock but ``inbox_lock`` for the hand-over; it
writes no record.
"""
from __future__ import annotations

import concurrent.futures
import random
import re
import subprocess
import threading
import time

from covey.app.proxy.proxy_send import iso, message_epoch, user_cli
from covey.core import proxy as records

# The lists (+chat-messages-list, GET /open-apis/im/v1/messages) run as the owner's user app, which the owner also
# uses elsewhere. Its limit is 1000 calls a minute and 50 a second per app (频率限制 of
# https://open.feishu.cn/document/server-docs/im-v1/message/list); LISTS a ROUND_SECONDS keeps
# take-in at 240 a minute (24%) at most, whatever the whitelist's size: 8 chats 160 a minute, 16 at the cap.
ROUND_SECONDS = 1  # ``listen``'s round: the known chats due are listed (+chat-messages-list shows a message at once).
LIST_SECONDS = 3  # A known chat is listed again that many seconds after its last list...
ACTIVE_LIST_SECONDS = 2  # ...and sooner while it is active: a message taken in or a batch within ACTIVE_SECONDS.
ACTIVE_SECONDS = 300
LISTS = 4  # Chats one round lists at most, the longest waiting first; past that the whitelist takes turns.
SEARCH_SECONDS = 60  # The search, every that many seconds of ``listen``'s rounds.
BACKOFF_FIRST = 10  # Seconds a read waits after its first failure, doubled for each one in a row...
BACKOFF_LIMIT = 600  # ...up to this (an error, a rate limit); a chat that waits takes no list of a round.
SECRET_CHAT_CODE = "231203"  # Feishu secret-chat error: message list/search is unsupported; cool down 2m -> 15m.
SECRET_CHAT_BACKOFF = (120, 240, 480, 900)
_SECRET_CHAT_RE = re.compile(r"(?<!\d)231203(?!\d)")
LOOKBACK = 900  # Seconds each read reaches back: the message search shows a new message within about a minute.
# After failures a read reaches back to its source's last good one instead, at most this far: a host-wide stall
# (every call timing out at 30 s) can leave chats' lists reading nothing for longer than LOOKBACK.
CATCH_UP = 7200
SEARCH_PAGES = 4  # Pages of 50 a poll's search reads (15 minutes of private messages on a busy day: 6).
# Feishu 9499 "too many request": the owner's user app is over its limit. The search turns up to SEARCH_PAGES pages
# in one go, so 10 s after a 9499 it hit the limit again, read once, hit it again: it waits these steps instead,
# each RATE_LIMIT_JITTER either way, and reads THROTTLED_PAGES until THROTTLE_SECONDS after its last 9499 have passed
# and RECOVER_SEARCHES searches in a row have read. Nothing is lost while it waits: its next read reaches back to
# its last good one (``reach``, CATCH_UP). A list's 9499 backs off as any other failure of a list.
SEARCH_RATE_LIMIT_BACKOFF = (120, 240, 480, 600)
RATE_LIMIT_JITTER = 0.15
THROTTLED_PAGES = 2
THROTTLE_SECONDS = 600
RECOVER_SEARCHES = 3
# One 9499 that clears by itself is a note in the log; the second in a row, or a wait longer than this, a failure.
RATE_LIMIT_ALERT_WAIT = 300
# Feishu answers a bad parameter with 9499 too ("Bad Request", "invalid chat_id"): only the code with its rate-limit
# message is one, as every 9499 of the take-in in bridge.log was.
_RATE_LIMIT_RE = re.compile(r"(?=.*\bcode\W{0,4}9499(?!\d))(?=.*\btoo many request\b)", re.IGNORECASE | re.DOTALL)


def order(message):
    """The order a chat's messages are taken in: by position, then by time."""
    return int(message["position"] or 0), message["time"]


def list_source(contact):
    """The source a chat's list backs off as (``ProxyIntake.guarded``)."""
    return "list " + records.digest(contact["key"])[:8]


def is_secret_chat_error(exc) -> bool:
    """Whether ``exc`` carries Feishu secret-chat error code 231203."""
    return _SECRET_CHAT_RE.search(str(exc or "")) is not None


def is_rate_limit_error(exc) -> bool:
    """Whether ``exc`` carries Feishu's rate limit: code 9499 with "too many request". A 9499 of a bad parameter,
    HTTP 429 and 99991400 are not."""
    return _RATE_LIMIT_RE.match(str(exc or "")) is not None


class ProxyIntake:
    """``listen``'s state, in memory only: ``inbox`` {contact key: new messages} found and not yet taken in by
    Proxy.run (under ``inbox_lock``), ``failures`` and ``read_ok`` of each read's source, ``listed_at`` of each
    chat, ``active`` (Proxy.tick marks it too, for a batch under way), ``searching``, the search's thread, and
    the search's pages after a 9499 (``throttled_until``, ``searches_ok``: the search's thread only)."""

    def __init__(self, proxy) -> None:
        self.proxy = proxy
        self.inbox, self.inbox_lock = {}, threading.Lock()
        self.failures = {}  # A read's source: (failures in a row, monotonic time of its next try); listen's threads.
        self.alerted = set()  # Sources whose failures in a row are logged as a failure already (``note_failure``).
        self.secret_cooled = {}  # Contact key -> monotonic cooldown end for secret-chat 231203 errors.
        self.read_ok = {}  # A read's source: epoch seconds its last good read started (``reach``); listen's threads.
        self.listed_at = {}  # Contact key: monotonic time of its chat's last list.
        self.active = {}  # Contact key: epoch seconds of its last message taken in or batch under way.
        self.searching = None  # ``listen``'s search, a thread of its own while it runs.
        self.throttled_until = None  # Monotonic end of THROTTLE_SECONDS after the search's last 9499; None: all pages.
        self.searches_ok = 0  # Searches in a row that read.

    def drain_inbox(self):
        """{contact key: new messages} found since the last call, ``inbox`` emptied (Proxy.run, Proxy.tick)."""
        with self.inbox_lock:
            inbox, self.inbox = self.inbox, {}
        return inbox

    def listen(self, ctx):
        """The take-in worker: a round every ROUND_SECONDS lists the known chats due (``listed``), and every
        SEARCH_SECONDS also searches (``search``); what is new goes to ``inbox`` and wakes Proxy.run. Network
        calls only, under no lock but ``inbox_lock`` for the hand-over."""
        searched = None
        while not self.proxy.runtime.shutdown.is_set():
            started = time.monotonic()
            settings = self.proxy.settings(ctx)
            if settings.get("enabled") and settings.get("owner_user_id"):
                # While the search backs off its rounds wait, and the first round after its wait searches: moving
                # ``searched`` on for them would put each wait on the next whole SEARCH_SECONDS (120 s ±15% -> 180 s).
                search = (searched is None or started - searched >= SEARCH_SECONDS) \
                    and started >= self.failures.get("search", (0, 0.0))[1]
                if search:
                    searched = started
                self.listen_once(ctx, settings, search=search)
            # Rounds start ROUND_SECONDS apart at least, so LISTS a round bounds the lists a minute.
            if self.proxy.runtime.shutdown.wait(max(0.0, started + ROUND_SECONDS - time.monotonic())):
                return

    def listen_once(self, ctx, settings, *, search):
        """One round: the chats due listed; with ``search`` (``listen`` leaves it out while the search backs off)
        the search started in a thread of its own unless the last one still runs (repo review F7: its two calls,
        up to 60 s each, held up every chat's list). A round that starts it lists half a round later and half as
        many chats (the rest are due next round): the search's pages and the lists share the owner's user app's
        per-second limit (9499)."""
        contacts = [c for c in records.read_contacts(ctx.state_dir, readonly=True) if not c.get("paused")]
        if not contacts:
            return
        lists = LISTS
        if search and not (self.searching and self.searching.is_alive()):
            self.searching = threading.Thread(
                target=lambda: self.hand_over(settings, contacts, self.guarded("search", lambda: self.search(settings, contacts), [])),
                name="proxy-search", daemon=True)
            self.searching.start()
            if self.proxy.runtime.shutdown.wait(ROUND_SECONDS / 2):
                return
            lists = LISTS // 2
        self.hand_over(settings, contacts, self.listed(settings, contacts, lists))

    def hand_over(self, settings, contacts, found):
        """What is new in ``found`` into ``inbox``, and Proxy.run woken for it (Proxy.wake)."""
        with self.inbox_lock:
            new = self.new_messages(settings, contacts, found, self.inbox)
            for key, messages in new.items():
                self.inbox[key] = sorted([*self.inbox.get(key, []), *messages], key=order)
        for key in new:
            self.mark_active(key, time.time())
        if new:
            self.proxy.wake.set()

    def guarded(self, source, read, default, contact_key=None):
        """``read()``, or ``default`` while ``source`` backs off: each failure in a row doubles its wait (up to
        BACKOFF_LIMIT; 2m -> 15m for Feishu secret-chat 231203 with hot-slot eviction; 2m -> 10m with jitter and
        fewer pages for a 9499 on the search), logged as ``note_failure`` says and once it reads again, not every
        round. A failure leaves ``read_ok`` as it was, so the next good read reaches back over the gap (``reach``)."""
        count, until = self.failures.get(source, (0, 0.0))
        if time.monotonic() < until:
            return default
        began = time.time()
        try:
            value = read()
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            if self.proxy.runtime.shutdown.is_set():
                # The Bridge's stop ended it (lark-cli rc=-15, or after it printed): no failure of the source. Every
                # restart logged "proxy take-in failed … rc=-15" for the lists under way.
                return default
            secret_err = is_secret_chat_error(exc)
            rate_limited = not secret_err and is_rate_limit_error(exc)
            if source == "search":
                self.searches_ok = 0
            if secret_err:
                wait = SECRET_CHAT_BACKOFF[min(count, len(SECRET_CHAT_BACKOFF) - 1)]
            elif rate_limited and source == "search":
                step = SEARCH_RATE_LIMIT_BACKOFF[min(count, len(SEARCH_RATE_LIMIT_BACKOFF) - 1)]
                wait = round(step * random.uniform(1 - RATE_LIMIT_JITTER, 1 + RATE_LIMIT_JITTER))
                self.throttled_until = time.monotonic() + THROTTLE_SECONDS
            else:
                wait = min(BACKOFF_LIMIT, BACKOFF_FIRST * 2 ** count)
            next_try = time.monotonic() + wait
            self.failures[source] = (count + 1, next_try)
            if secret_err and contact_key:
                self.active.pop(contact_key, None)
                self.secret_cooled[contact_key] = next_try
            self.note_failure(source, exc, count + 1, wait, secret_err=secret_err, rate_limited=rate_limited)
            return default
        self.read_ok[source] = began
        if source == "search":
            self.searches_ok += 1
        if contact_key:
            self.secret_cooled.pop(contact_key, None)
        alerted = source in self.alerted
        self.alerted.discard(source)
        if self.failures.pop(source, None):
            # A row logged as a failure says it is over in the same words; a lone 9499, a note only, without
            # "failure", which the daily health scan counts as an error (core/health_scan.py ERROR).
            self.proxy.runtime.log(f"proxy take-in reads again source={source} "
                                   + (f"after {count} failure(s)" if alerted else "after a rate limit"))
        return value

    def note_failure(self, source, exc, row, wait, *, secret_err, rate_limited):
        """The log of ``source``'s ``row``-th failure in a row: "proxy take-in failed" once a row, at its first
        failure; a 9499 first as a note ("rate-limited"), a failure only from the second in a row or a wait past
        RATE_LIMIT_ALERT_WAIT. Any other error is logged as a failure at once, even after a 9499's note."""
        if source in self.alerted:
            return
        if rate_limited and row == 1 and wait <= RATE_LIMIT_ALERT_WAIT:
            self.proxy.runtime.log(f"proxy take-in rate-limited source={source} (Feishu 9499); read again in {wait}s")
            return
        self.alerted.add(source)
        if secret_err:
            extra = " (secret chat 231203 cooled & evicted from hot slot)"
        elif rate_limited:
            extra = f" (rate limit 9499, {row} in a row)"
        else:
            extra = ""
        err_text = str(exc)
        shown = err_text[:199] + "…" if len(err_text) > 200 else err_text
        self.proxy.runtime.log(f"proxy take-in failed source={source}{extra}: {type(exc).__name__}: {shown}; "
                               f"tried again in {wait}s, longer while it fails")

    def reach(self, source):
        """Epoch seconds a read of ``source`` starts from: LOOKBACK back, or back to its last good read (less a
        minute) when failures kept it from reading for longer, at most CATCH_UP."""
        now = time.time()
        return max(now - CATCH_UP, min(now - LOOKBACK, self.read_ok.get(source, now) - 60))

    def listed(self, settings, contacts, limit):
        """The newest messages of the known chats (a group's target is its chat; a person's chat once a search
        found it) that are due (``due``), at most ``limit`` (LISTS, fewer in a round that starts the search), the
        longest waiting first, all at once, each its own source to back off."""
        now = time.monotonic()
        known = [c for c in contacts if (c.get("chat_id") or c["kind"] == "group") and self.due(c, now)]
        known = sorted(known, key=lambda c: (self.listed_at.get(c["key"], float("-inf")), c["key"]))[:limit]
        if not known:
            return []
        for contact in known:
            self.listed_at[contact["key"]] = now
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(known), thread_name_prefix="proxy-list") as pool:
            reads = list(pool.map(
                lambda c: self.guarded(list_source(c), lambda: self.list_chat(settings, c), [], contact_key=c["key"]),
                known,
            ))
        return [message for messages in reads for message in messages]

    def due(self, contact, now):
        """Whether ``contact``'s chat is listed this round: LIST_SECONDS after its last list, ACTIVE_LIST_SECONDS
        while it is active, and not while its list backs off (``guarded``), which takes no list from the others."""
        every = ACTIVE_LIST_SECONDS if time.time() - self.active.get(contact["key"], 0.0) < ACTIVE_SECONDS else LIST_SECONDS
        return now - self.listed_at.get(contact["key"], float("-inf")) >= every \
            and now >= self.failures.get(list_source(contact), (0, 0.0))[1]

    def mark_active(self, key, when):
        if time.monotonic() < self.secret_cooled.get(key, 0.0):
            return
        self.active[key] = max(self.active.get(key, 0.0), when)

    def list_chat(self, settings, contact):
        chat = contact.get("chat_id") or contact["target"]
        start = max(self.reach(list_source(contact)), float(contact.get("since") or 0) - 60)
        # The list leaves out the chat_id and the chat_type: every message is the listed chat's.
        kind = "group" if contact["kind"] == "group" else "p2p"
        return [records.incoming({**item, "chat_id": item.get("chat_id") or chat, "chat_type": item.get("chat_type") or kind})
                for item in self.proxy.web.chat_messages(settings, contact, start, timeout=30)]

    def search(self, settings, contacts):
        """The messages of the owner's searches: the groups' @s, every person's private messages; THROTTLED_PAGES
        pages each after a 9499 until THROTTLE_SECONDS have passed and RECOVER_SEARCHES searches in a row read."""
        profile = settings["user_profile"]
        start = iso(max(self.reach("search"), min(float(c.get("since") or 0) for c in contacts)))
        found = []
        now_mono = time.monotonic()
        recovering = self.throttled_until is not None and now_mono >= self.throttled_until \
            and self.searches_ok >= RECOVER_SEARCHES
        pages = SEARCH_PAGES if self.throttled_until is None or recovering else THROTTLED_PAGES
        groups = [c["target"] for c in contacts
                  if c["kind"] == "group" and now_mono >= self.secret_cooled.get(c["key"], 0.0)]
        common = ("--start", start, "--page-size", "50", "--page-all", "--page-limit", str(pages), "--no-reactions")
        if groups:
            found += self.messages(profile, pages, "--is-at-me", "--chat-id", ",".join(groups), *common)
        if any(c["kind"] == "p2p" for c in contacts):
            # Every person's private messages to the owner, then only the whitelisted senders' (addressed):
            # one call whatever the whitelist's size. The owner's own messages come too; bots' do not.
            found += self.messages(profile, pages, "--chat-type", "p2p", "--sender-type", "user", *common)
        if recovering:  # Only once the search on all pages has read: a failure leaves it on THROTTLED_PAGES.
            self.throttled_until = None
            self.proxy.runtime.log(f"proxy search reads {SEARCH_PAGES} pages again after a rate limit")
        return found

    @staticmethod
    def new_messages(settings, contacts, found, pending=None):
        """{contact key: its new messages in ``found``, in order}: addressed to the owner, not seen, not before
        ``since``, and not among ``pending`` (messages found already, waiting to be taken in)."""
        owner, new = settings["owner_user_id"], {}
        for contact in contacts:
            known = {*contact.get("seen", []), *(m["id"] for m in (pending or {}).get(contact["key"], []))}
            messages = {m["id"]: m for m in found if records.addressed(contact, m, owner) and m["id"] not in known
                        and message_epoch(m["time"]) + 60 >= float(contact.get("since") or 0)}
            if messages:
                new[contact["key"]] = sorted(messages.values(), key=order)
        return new

    def messages(self, profile, pages, *args):
        """The messages of one ``+messages-search`` as the owner, ``pages`` pages at most. Results do not come
        newest first, so what lies past them may be missed: that is logged."""
        payload = user_cli(profile, "im", "+messages-search", *args)
        kind = "p2p" if "p2p" in args else "group"
        if (payload.get("data") or {}).get("has_more"):
            self.proxy.runtime.log(f"proxy search truncated pages={pages} chat_type={kind}")
        # Each result says its chat_type; the search's own (--chat-type p2p, or the groups' --chat-id) when not.
        return [records.incoming({**item, "chat_type": item.get("chat_type") or kind})
                for item in records.search_messages(payload)]
