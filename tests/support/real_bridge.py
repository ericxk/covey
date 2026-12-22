"""A whole Bridge for the entries that broke behind a replaced function (tests/test_real_entries.py): Covey's own code from
the message or the page's click to what goes out, with nothing of this repository replaced. ``test_structure.py``
``RealEntryTest`` holds the tests that use it to that.

What is replaced is outside the repository, and only that:

- ``lark-cli``: a program of that name on PATH that writes down each call and answers as Feishu would, or refuses it as a
  test says (tests/fixtures/harness/scripted_lark_cli.py). The machine's Feishu is never reached: HOME is a temporary one
  without its credentials, so the in-process transport (feishu/sdk.py) is off too.
- the model CLIs (``claude``, ``codex``, ``dsh``, ``agy``, an ACP agent): programs that speak each one's protocol and run the
  ``covey`` commands a test gives them (tests/fixtures/harness/scripted_cli.py). No model is asked.
- the web page's site: an HTTP server on the loopback address that hands out the operations a test puts there and keeps
  what is sent to it.

Everything Covey writes is in a temporary directory: its state, its data root, its home, HOME. The settings are the ones of a
deployment that set none (the tests' own ``UNSET_OFF`` is taken back). Task runners are the real ones, started from this
process's local copy of the checkout (support/checkout.py).
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from support import FIXTURES, UNSET_OFF, exec_tempdir
from support.checkout import local_checkout
from support.processes import child_pids

OWNER, BOT, APP, PROFILE = "ou_owner", "ou_bot", "cli_test", "test-profile"  # As scripted_lark_cli.py answers.
CHAT, GROUP = "oc_owner", "oc_group"
SITE_KEY = "fake-site-key"
GATEWAY_MODEL = {"id": "gateway-a", "protocol": "anthropic-messages", "supported_reasoning_levels": ["high"],
                 "default_reasoning_level": "high"}
# A turn starts a few dozen processes, and one open of a file on a network disk may stand still for a minute (support/checkout.py).
WAIT = 240.0  # Nothing here waits this long when it works.
# What a shell's own accounts, gateways and proxies would change in the CLIs' runs or in the calls to the loopback site.
FOREIGN = ("ANTHROPIC_", "CLAUDE", "CODEX_", "DSH_", "AGY_", "ACME_", "GEMINI_", "OPENAI_", "LARKSUITE_", "XDG_", "TMUX")


class Site:
    """The page's /openapi/sync as Covey calls it: ``click`` puts an operation in its inbox, ``acks`` are the outcomes it was
    told, ``upserts`` every push. The same server lists the one model of the gateway dsh runs on."""

    def __init__(self):
        self.outbox, self.acks, self.upserts, self.lock = [], {}, [], threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/v1/models":
                    return self.send({"data": [GATEWAY_MODEL]})
                self.answer(b"")

            def do_POST(self):
                self.answer(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

            def answer(self, body):
                allowed = self.headers.get("Authorization") == "Bearer " + SITE_KEY
                self.send(site.handle(self.path, body) if allowed else {"ok": False}, 200 if allowed else 401)

            def send(self, answer, status=200):
                payload = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def handle(self, path, body):
        with self.lock:
            if "/sync/inbox" in path:
                after = int(path.split("after=")[1].split("&")[0])
                return {"ok": True, "items": [row for row in self.outbox if row["seq"] > after and row["op_id"] not in self.acks]}
            if "/sync/ack" in path:
                self.acks.update({result["op_id"]: result for result in json.loads(body)["results"]})
            elif "/sync/upsert" in path:
                self.upserts.append(json.loads(body))
            return {"ok": True}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class RealBridge:
    """One Bridge of its own for ``case``: ``harnesses`` are the Harnesses it has on, the first its default. ``runners``: its
    turns run in task runners, as a deployment's do; without, in this process, as a Bridge tried by hand runs them."""

    def __init__(self, case, harnesses=("claude",), runners=True):
        from covey.app.unified import UnifiedBridgeApp

        self.case, self.logs, self.clicks, self.children = case, [], 0, child_pids()
        folder, programs = tempfile.TemporaryDirectory(), exec_tempdir()
        case.addCleanup(folder.cleanup)
        case.addCleanup(programs.cleanup)
        self.root, self.bin = Path(folder.name).resolve(), Path(programs.name).resolve()
        self.world, self.state, self.home = self.root / "world", self.root / "data" / "state", self.root / "home"
        for path in (self.world, self.state, self.home, self.root / "work", self.bin / "covey"):
            path.mkdir(parents=True, mode=0o700)
        (self.root / "data" / "bin").symlink_to(self.bin / "covey")  # The ``covey`` command is executed too.
        self.site = Site()
        case.addCleanup(self.site.close)
        self._programs()
        environment = mock.patch.dict(os.environ, self._environment(), clear=True)
        environment.start()
        case.addCleanup(environment.stop)
        self.rules({"text": "好的"})
        release = local_checkout()
        argv = self._settings(harnesses)
        self.app = UnifiedBridgeApp(script_path=release / "bin" / "covey_bridge.py")
        self.runtime = self.app.runtime
        self.runtime.log_sink = self.logs.append
        if runners:
            self.runtime.cli_argv = argv
        self.ctx = self.app.build_context(self.app.build_parser().parse_args(argv))
        case.addCleanup(self._stop)
        self._start(release)

    # -- what it is set up with

    def _programs(self):
        def program(name, script, *args):
            here = self.world / script  # Each call opens it again: not in the checkout, as local_checkout's are not.
            here.write_text((FIXTURES / "harness" / script).read_text(encoding="utf-8"), encoding="utf-8")
            path = self.bin / name
            words = " ".join(f"'{word}'" for word in (sys.executable, "-S", "-E", here, *args))
            path.write_text(f'#!/bin/sh\nexec {words} "$@"\n')
            path.chmod(0o755)

        program("lark-cli", "scripted_lark_cli.py", self.world)
        for kind in ("claude", "codex", "dsh", "agy", "acp"):
            program(kind if kind != "acp" else "fake-acp-agent", "scripted_cli.py", kind, self.world)

    def _environment(self):
        kept = {name: value for name, value in os.environ.items()
                if name not in UNSET_OFF and not name.startswith(FOREIGN) and not name.lower().endswith("_proxy")}
        (self.root / "site-key").write_text(SITE_KEY + "\n")
        (self.root / "site-key").chmod(0o600)
        (self.root / "web.json").write_text(json.dumps({"base_url": self.site.url, "key_file": str(self.root / "site-key"),
                                                        "direct": True}))
        return {**kept, "HOME": str(self.home), "COVEY_DATA_HOME": str(self.root / "data"),
                "PATH": os.pathsep.join([str(self.bin), *kept.get("PATH", os.defpath).split(os.pathsep)]),
                "AGY_ADC_AUTH": "1", "FAKE_GATEWAY_KEY": "fake-gateway-key",  # agy's and dsh's sign-ins.
                "COVEY_WEB_CONFIG": str(self.root / "web.json")}

    def _settings(self, harnesses):
        config = {"enabled_harnesses": list(harnesses)}
        if "acp" in harnesses:
            config["acp_agents"] = {"fake": {"command": [str(self.bin / "fake-acp-agent")]}}
        if "dsh" in harnesses:  # dsh runs on a gateway alone.
            config["gateways"] = {"acme": {"display": "Fake", "prefix": "acme/", "base_url": self.site.url, "harnesses": ["dsh"],
                                           "key_env": "FAKE_GATEWAY_KEY"}}
        (self.root / "harnesses.json").write_text(json.dumps(config))
        return ["--harness-config", str(self.root / "harnesses.json"), "--state-dir", str(self.state),
                "--workdir", str(self.root / "work"), "--profile", PROFILE]

    def _start(self, release):
        """What ``UnifiedBridgeApp.main`` does before its threads, without the ones of a deployment (the Manager's lock, the
        health server, upgrades): the records' keys, the home and its commands, who the bot and its owner are."""
        from covey.app.turns import live
        from covey.core import home
        from covey.core.migrate import migrate
        from covey.core.locks import configure_card_locks
        from covey.feishu.transport import configure_receipts

        self.case.addCleanup(configure_card_locks, configure_card_locks(self.ctx.state_dir))
        self.case.addCleanup(configure_receipts, configure_receipts(self.ctx.state_dir))
        home.ensure_shim(tool_bin=release / "bin")
        migrate(self.ctx.state_dir, log=self.runtime.log, workdir=self.ctx.default_workdir)
        hub = live.start_hub(self.ctx.state_dir, self.runtime.log)
        if hub is not None:
            self.case.addCleanup(live.stop_hub)
        self.app.init_target(self.ctx)
        self.app._register_feishu_channel(self.ctx)
        self.app.harnesses[self.app.topics.default].ensure_started(self.ctx)
        self.app.log_startup(self.ctx)  # And each Harness's models read from its CLI, in the background.
        self.scheduler = threading.Thread(target=self.app.reply_worker_loop, args=(self.ctx,), daemon=True)
        self.scheduler.start()

    def _stop(self):
        self.runtime.shutdown.set()
        self.app.stop_children()
        self.scheduler.join(15)
        for kind in (signal.SIGTERM, signal.SIGKILL):  # The task runners, each the leader of its session; it ends its CLI.
            for pid in child_pids() - self.children:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(pid, kind)
            end = time.monotonic() + 10
            while child_pids() - self.children and time.monotonic() < end:
                time.sleep(0.02)

    # -- what comes in

    def rules(self, *rules):
        """What the models do from now on (scripted_cli.py); the last rule has no ``match``."""
        path = self.world / "rules.json"
        path.with_suffix(".new").write_text(json.dumps(rules, ensure_ascii=False))
        path.with_suffix(".new").replace(path)  # Whole at every moment: a turn may be reading it.

    def refuse(self, *match, times=1, **error):
        """Feishu refuses the next ``times`` calls whose arguments hold every one of ``match``, with ``error``."""
        (self.world / "lark-rules.json").write_text(json.dumps([{"match": match, "times": times, "error": error}]))

    def say(self, text, message, chat=CHAT, sender=OWNER, **fields):
        """A message from Feishu, as its event consumer hands it on; in a group it @s the bot."""
        group = chat != CHAT
        event = {"message_id": message, "chat_id": chat, "chat_type": "group" if group else "p2p", "sender_id": sender,
                 "sender_type": "user", "message_type": "text", "content": ("@Bot " if group else "") + text,
                 "create_time": str(int(time.time() * 1000)),
                 **({"mentions": [{"key": "@_user_1", "name": "Bot", "id": BOT}]} if group else {}), **fields}
        self.app.handle_event(event, self.ctx)

    def menu(self, *keys):
        """Wait until the models ``keys`` are on the page's menu: each CLI is asked for its own as the Bridge starts."""
        from covey.app.launch_models import available_models
        self.wait(lambda: set(keys) <= set(available_models(self.app.topics, self.ctx)), f"the models {keys} on the menu")

    def click(self, kind, topic="", project="", /, **payload):
        """An operation of the web page, from its inbox to its outcome: the acknowledgement the page got."""
        self.clicks += 1
        op = f"op-{self.clicks:04d}"
        with self.site.lock:
            self.site.outbox.append({"seq": self.clicks, "op_id": op, "kind": kind, "topic_key": topic, "project_key": project,
                                     "payload": payload, "created_at": time.time()})
        self.app.web_sync.inbox_once()
        return self.wait(lambda: self.site.acks.get(op), f"the page's {kind} to be acknowledged")

    # -- what came of it

    def lines(self, name):
        path = self.world / name
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def turns(self, match=""):
        return [turn for turn in self.lines("turns.jsonl") if match in turn["prompt"]]

    def lark(self, *match, ok=None):
        """The calls of ``lark-cli`` whose arguments hold every one of ``match``; ``ok``: only the ones Feishu took, or refused."""
        return [call for call in self.lines("lark.jsonl") if all(word in " ".join(call["args"]) for word in match)
                and (ok is None or call["answer"].get("ok", True) is ok)]

    def topic(self, topic):
        from covey.core.topics import load_topic
        return load_topic(self.state, topic)

    def questions(self, **fields):
        """The question cards' records with every one of ``fields``."""
        from covey.core.store import directory_store
        return [row for _, row in directory_store(self.state / "questions").query(**fields)]

    def jobs(self, **fields):
        """The job records with every one of ``fields``."""
        from covey.core.jobs import list_job_records
        return [row for row in list_job_records(self.state, 200) if all(row.get(name) == value for name, value in fields.items())]

    def settled(self, topic):
        """Wait until ``topic`` has no turn left for the Bridge: its record says done a little before its runner has ended."""
        from covey.app.binding import active_task
        self.wait(lambda: not active_task(self.app.topics, self.state, topic), "the topic's last turn to be over")

    def wait(self, ready, what, timeout=WAIT):
        """``ready()`` once it is truthy; what happened so far when it never is."""
        end = time.monotonic() + timeout
        while not (value := ready()):
            if time.monotonic() > end:
                self.case.fail(f"waited {timeout:g} s for {what}\n{self.story()}")
            time.sleep(0.05)
        return value

    def story(self) -> str:
        """The Bridge's last lines, each task's record, runner log and turn, for a test that failed."""
        jobs = [f"job {row.get('message_id')}: {row.get('status')} {row.get('status_message')} {row.get('timings')}\n"
                + "\n".join(log.read_text(encoding="utf-8", errors="replace")[-2000:]
                            for log in (self.state / "runs" / str(row.get("message_id"))).glob("runner.log"))
                for row in self.jobs()]
        turns = [f"turn of {turn['cli']}: …{turn['prompt'][-200:]!r} ran {turn['ran']}" for turn in self.turns()]
        return "\n".join(map(str, [*self.logs[-40:], *jobs, *turns]))
