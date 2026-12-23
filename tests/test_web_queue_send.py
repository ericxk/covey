"""网页端运行中排队式发送、单条撤回、待执行气泡与原地修改 (data contract v72 / v75)."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_backends import codex_context
from support.records import write_job, write_topic

from covey.app.clicks.task_controls import TaskControls
from covey.app.runtime import job_stage
from covey.app.turns import detached
from covey.core import projects, web_sync
from covey.core.attachments import ATTACHMENTS_HINT
from covey.core.history_storage import append_history, recent_history
from covey.core.jobs import BridgeReplyJob, job_path, read_job_record
from covey.core.state import read_json, write_json
from covey.core.topics import message_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, TOPIC, WebCase, at


def make_live_job(job_id: int, message_id: str, *, topic_id: str = TOPIC, started: bool = False,
                  cancelled_before_start: bool = False, steer_target: int = 0,
                  user_text: str = "排队任务", prompt_text: str = "", history_path: Path | None = None,
                  history_snapshot: list | None = None, progress: object | None = None):
    return SimpleNamespace(
        job_id=job_id,
        message_id=message_id,
        topic_id=topic_id,
        chat_id=CHAT,
        user_text=user_text,
        prompt_text=prompt_text or user_text,
        spoken=None,
        history_path=history_path,
        history_snapshot=history_snapshot,
        progress=progress,
        execution_lock=threading.Lock(),
        execution_started=started,
        cancelled_before_start=cancelled_before_start,
        cancel_event=threading.Event(),
        answer_finalized=False,
        backend_control=object() if started else None,
        steer_target_job_id=steer_target,
        detached_run_dir=None,
    )


class QueueOpsCase(WebCase):
    """A WebCase whose app records the stops it is asked for (``cancel_calls``) and queues behind the topic's newest job."""

    def setUp(self):
        super().setUp()
        self.app.steering = SimpleNamespace(steer_stage=job_stage, deliver_steer=self.app.deliver)
        self.cancel_result = True
        self.cancel_calls = []

        def fake_cancel(ctx, action, chat, message, others=0, operator="", queued_only=False):
            self.cancel_calls.append((action, queued_only))
            if self.cancel_result:
                self.app.stopped.append(action)
            return self.cancel_result

        self.app.controls = SimpleNamespace(cancel_reply_job_from_card=fake_cancel, runtime=self.runtime)
        orig_enqueue = self.app.enqueue

        def enqueue_with_target(ctx, content, chat, message, **fields):
            job = orig_enqueue(ctx, content, chat, message, **fields)
            existing = self.jobs.get(ctx.topic_id, [])
            job.steer_target_job_id = existing[-1].job_id if existing else 0
            return job

        self.app.submission = SimpleNamespace(precheck=lambda *a, **k: "", event_context=self.app.event_context,
                                              enqueue_chat_job=enqueue_with_target, rootless_context=self.app.rootless_context)


class WebQueueSendOpsTest(QueueOpsCase):
    def _upload(self, upload_id, name, mime, data, parts=2, done=True):
        cut = max(1, -(-len(data) // parts))
        self.web.uploads[upload_id] = ({"name": name, "mime": mime, "size": len(data), "done": done},
                                       [data[i:i + cut] for i in range(0, len(data), cut)])
        return {"id": upload_id, "name": name, "mime": mime, "size": len(data)}

    def _media(self, topic=TOPIC):
        folder = self.state / "topics" / topic / "incoming_media"
        return sorted(folder.iterdir()) if folder.is_dir() else []

    def test_say_delivery_queue_skips_steer_and_enqueues_behind_running_job(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-q1", TOPIC, text="下一轮再改文档", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q1", "下一轮再改文档")])
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已排到下一轮，将在 #4 结束后执行")

    def test_say_delivery_queue_on_idle_topic_starts_immediately(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-q2", TOPIC, text="马上执行", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q2", "马上执行")])
        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已开下一轮"))

    def test_say_default_delivery_still_steers_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("say", 1, "op-s1", TOPIC, text="这一轮顺便加日志")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.app.steered, [(4, "web-op-s1", "这一轮顺便加日志")])
        self.assertEqual(self.app.queued, [])

    def test_say_rejects_unknown_delivery(self):
        self.topic(status="done")
        self.web.op("say", 1, "op-bad", TOPIC, text="你好", delivery="instant")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("不支持", self.web.acks[0]["message"])

    def test_stop_with_job_id_withdraws_only_queued_job_without_stopping_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w1", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.web.acks[0]["message"], "已撤回排队的任务 #5")
        self.assertEqual(len(self.cancel_calls), 1)
        action, queued_only = self.cancel_calls[0]
        self.assertEqual((action["job_id"], action["message_id"], queued_only), ("5", "web-op-q", True))

    def test_stop_with_job_id_refuses_already_running_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        self.web.op("stop", 1, "op-w2", TOPIC, job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("已经开始执行", self.web.acks[0]["message"])
        self.assertEqual(self.cancel_calls, [])

    def test_stop_with_job_id_is_idempotent_when_already_cancelled_before_start(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-op-q", started=False, cancelled_before_start=True, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        self.web.op("stop", 1, "op-w3", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "排队任务 #5 已经撤回"))
        self.assertEqual(self.cancel_calls, [])

    def test_queue_edit_updates_unstarted_job_disk_history_and_refreshes_card(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "原排队问题", {"message_id": "web-q5", "display_content": "旧展示"})
        write_job(self.state, "web-q5", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-q5",
                  status="queued", user_text="原排队问题", prompt_text="原排队问题", steer_target_job_id=4, model="opus")
        refreshed = []
        self.app.cards = SimpleNamespace(refresh_queued_request=lambda ctx, job: refreshed.append((job.job_id, job.user_text)) or True)
        running = make_live_job(4, "om_run", started=True, user_text="先跑任务一")
        queued = BridgeReplyJob(
            job_id=5, user_text="原排队问题", prompt_text="原排队问题", chat_id=CHAT, message_id="web-q5",
            timeout=60, topic_id=TOPIC, steer_target_job_id=4,
            history_snapshot=[{"role": "user", "message_id": "web-q5", "content": "原排队问题", "display_content": "旧展示"}],
        )
        queued.progress = SimpleNamespace(card_id="card_q5")
        queued_file = detached.queued_path(self.state, "web-q5")
        write_json(queued_file, {"backend": "claude", "job": {"job_id": 5, "user_text": "原排队问题"}})
        later = make_live_job(6, "web-q6", started=False, steer_target=5, user_text="排在后面")
        self.jobs[TOPIC] = [running, queued, later]

        self.web.op("queue_edit", 1, "op-e1", TOPIC, job_id="5", text="修改后的 case009_a6c4733dad91")
        self.assertEqual(self.sync.inbox_once(), 1)

        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已修改排队的任务 #5"))
        self.assertEqual(queued.user_text, "修改后的 case009_a6c4733dad91")
        self.assertEqual(queued.prompt_text, "修改后的 case009_a6c4733dad91")
        self.assertEqual(queued.history_snapshot[0]["content"], "修改后的 case009_a6c4733dad91")
        self.assertEqual(queued.history_snapshot[0]["display_content"], "修改后的 case009_a6c4733dad91")
        self.assertEqual([j.job_id for j in self.jobs[TOPIC]], [4, 5, 6])

        record = read_job_record(job_path(self.state, "web-q5"))
        self.assertEqual(record["user_text"], "修改后的 case009_a6c4733dad91")
        self.assertEqual(record["prompt_text"], "修改后的 case009_a6c4733dad91")
        saved_queued = read_json(queued_file)
        self.assertEqual(saved_queued["job"]["fields"]["user_text"], "修改后的 case009_a6c4733dad91")
        rows = recent_history(hpath, 20)
        edited_row = next(r for r in rows if r.get("message_id") == "web-q5")
        self.assertEqual(edited_row["content"], "修改后的 case009_a6c4733dad91")
        self.assertEqual(edited_row["display_content"], "修改后的 case009_a6c4733dad91")
        self.assertEqual(refreshed, [(5, "修改后的 case009_a6c4733dad91")])

    def test_queue_edit_preserves_attachments_and_prestart_merged_supplement(self):
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        att_block = f"收到的附件（已下载到本地）：\n- 图片 1: `/fake/work/shot.png`\n{ATTACHMENTS_HINT}"
        orig_user = f"原说明\n\n{att_block}"
        orig_prompt = f"{orig_user}\n\n用户在任务开始前补充：\n请顺便看下日志"
        append_history(hpath, "user", orig_user, {"message_id": "web-qa"})
        write_job(self.state, "web-qa", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-qa",
                  status="queued", user_text=orig_user, prompt_text=orig_prompt, steer_target_job_id=4, model="opus")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-qa", started=False, steer_target=4, user_text=orig_user,
                               prompt_text=orig_prompt, history_path=hpath)
        merged = {"text": "请顺便看下日志", "by": "ou_owner", "mid": "web-qb"}
        queued.spoken = [{"text": "原说明", "by": "ou_owner", "mid": "web-qa"}, merged]
        self.jobs[TOPIC] = [running, queued]

        self.web.op("queue_edit", 1, "op-e2", TOPIC, job_id="5", text="改成新说明")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(queued.user_text, f"改成新说明\n\n{att_block}")
        self.assertEqual(queued.prompt_text, f"改成新说明\n\n{att_block}\n\n用户在任务开始前补充：\n请顺便看下日志")
        self.assertEqual(queued.spoken, [{"text": "改成新说明", "by": "ou_owner", "mid": "web-qa"}, merged])

        # Clearing user words while attachments remain is allowed and preserves the attachment block.
        self.web.op("queue_edit", 2, "op-e3", TOPIC, job_id="5", text="   ")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "done")
        self.assertEqual(queued.user_text, att_block)
        self.assertEqual(queued.prompt_text, f"{att_block}\n\n用户在任务开始前补充：\n请顺便看下日志")
        self.assertEqual(queued.spoken, [merged])  # What he took back is no longer what he said.
        self.assertEqual(read_job_record(self.state / "jobs" / "web-qa.json")["spoken"], [merged])

    def test_queue_edit_of_a_feishu_message_keeps_its_local_paths_quote_and_mentions(self):
        """A Feishu message keeps its words and an attachment summary in ``user_text``; the attachments' local paths, the quoted
        message, the mentions and document-link hints stay in ``prompt_text`` and ``history.jsonl`` ``content``. Queued bubbles
        split the Feishu summary into ``attachments`` (for optimistic convergence and empty-body edits), rewording deduplicates a
        repeated tail, and history keeps ``display_content`` updated so internal blocks never leak and quotes remain folded."""
        from covey.app.web import web_collect, web_said
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        added = (
            "收到的附件（已下载到本地）：\n- 图片 1: `/fake/work/shot.png`\n\n"
            "提及信息：\n- @小王 (ou_wang)\n\n"
            "回复上下文：\n- parent_id: `om_prev`\n> 昨天那个报错\n\n"
            "消息中有 1 个飞书文档链接。桥接只取得了链接和标题，没有读取文档正文"
        )
        model = f"看下这张图\n\n{added}"
        append_history(hpath, "user", model, {"message_id": "om_fs", "display_content": "看下这张图\n附件：图片 1 张"})
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "om_fs", started=False, steer_target=4, user_text="看下这张图\n附件：图片 1 张",
                               prompt_text=model, history_path=hpath)
        queued.history_snapshot = [{"role": "user", "message_id": "om_fs", "content": model,
                                    "display_content": "看下这张图\n附件：图片 1 张"}]
        self.jobs[TOPIC] = [running, queued]
        write_job(self.state, "om_fs", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="om_fs", status="queued",
                  user_text=queued.user_text, prompt_text=model, steer_target_job_id=4, model="opus")

        # Queued bubble splits Feishu attachment summary into attachments just like web uploads.
        before_items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"},
             read_job_record(job_path(self.state, "om_fs"))],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertEqual(before_items[0]["text"], "看下这张图")
        self.assertEqual(before_items[0].get("attachments"), ["附件：图片 1 张"])
        self.assertNotIn("body_empty", before_items[0])

        self.web.op("queue_edit", 1, "op-ef", TOPIC, job_id="5", text="看下这张图里的报错行")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done", self.web.acks[0])
        self.assertEqual(queued.user_text, "看下这张图里的报错行\n附件：图片 1 张")
        self.assertEqual(queued.prompt_text, f"看下这张图里的报错行\n\n{added}")
        self.assertEqual(queued.history_snapshot[0]["display_content"], "看下这张图里的报错行\n附件：图片 1 张")
        saved_rec = read_job_record(job_path(self.state, "om_fs"))
        self.assertEqual(saved_rec["prompt_text"], queued.prompt_text)
        after_items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"}, saved_rec],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertEqual(after_items[0]["text"], "看下这张图里的报错行")
        self.assertEqual(after_items[0].get("attachments"), ["附件：图片 1 张"])

        row = next(r for r in recent_history(hpath, 20) if r.get("message_id") == "om_fs")
        self.assertEqual(row["content"], f"看下这张图里的报错行\n\n{added}")
        self.assertEqual(row.get("display_content"), "看下这张图里的报错行\n附件：图片 1 张")
        rendered = web_said.said(row)
        self.assertIn("quote", rendered)
        self.assertIn("昨天那个报错", rendered["quote"]["text"])
        self.assertNotIn("ou_wang", json.dumps(rendered, ensure_ascii=False))
        self.assertNotIn("parent_id", json.dumps(rendered, ensure_ascii=False))
        self.assertNotIn("飞书文档链接", json.dumps(rendered, ensure_ascii=False))

        # Submitting text whose trailing line already equals the Feishu attachment tail stays idempotent.
        self.web.op("queue_edit", 2, "op-ef-dup", TOPIC, job_id="5", text="再核对一下\n附件：图片 1 张")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "done", self.web.acks[1])
        self.assertEqual(queued.user_text, "再核对一下\n附件：图片 1 张")
        self.assertEqual(queued.prompt_text, f"再核对一下\n\n{added}")

        # Clearing words on a Feishu attachment message keeps its attachment summary, sets body_empty, and keeps model paths.
        self.web.op("queue_edit", 3, "op-ef2", TOPIC, job_id="5", text="   ")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[2]["state"], "done", self.web.acks[2])
        self.assertEqual(queued.user_text, "附件：图片 1 张")
        self.assertEqual(queued.prompt_text, added)
        empty_items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"},
             read_job_record(job_path(self.state, "om_fs"))],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertTrue(empty_items[0].get("body_empty"))
        self.assertEqual(empty_items[0].get("attachments"), ["附件：图片 1 张"])
        self.assertEqual(empty_items[0]["text"], "附件：图片 1 张")

    def test_queue_edit_plain_text_ending_with_attachment_like_line_is_not_locked(self):
        """Plain text whose last line happens to start with ``附件：`` or look like ``[合并转发 …]`` without a real Feishu
        attachment or merged-forward block in ``prompt_text`` is never treated as an attachment tail."""
        from covey.app.web import web_collect
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        plain = "请核对这段文案\n附件：我自己写的备注"
        append_history(hpath, "user", plain, {"message_id": "om_plain"})
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "om_plain", started=False, steer_target=4, user_text=plain,
                               prompt_text=plain, history_path=hpath)
        self.jobs[TOPIC] = [running, queued]
        write_job(self.state, "om_plain", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="om_plain", status="queued",
                  user_text=plain, prompt_text=plain, steer_target_job_id=4, model="opus")

        items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"},
             read_job_record(job_path(self.state, "om_plain"))],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertEqual(items[0]["text"], plain)
        self.assertNotIn("attachments", items[0])
        self.assertNotIn("body_empty", items[0])

        self.web.op("queue_edit", 1, "op-pl-1", TOPIC, job_id="5", text="改成普通纯文字")
        self.web.op("queue_edit", 2, "op-pl-2", TOPIC, job_id="5", text="   ")
        self.assertEqual(self.sync.inbox_once(), 2)
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(queued.user_text, "改成普通纯文字")
        self.assertEqual(queued.prompt_text, "改成普通纯文字")
        self.assertEqual(self.web.acks[1]["state"], "failed")
        self.assertIn("不能为空", self.web.acks[1]["message"])

    def test_reword_and_queue_edit_preserve_set_aside_prefix_and_held_note_attachments(self):
        """A leading ``take_set_aside`` block (and any held-note attachments inside it) stays at the front of ``prompt_text``
        during in-place rewording, replacing only the user's own trailing words without swallowing them into the tail."""
        from covey.app.answers import SET_ASIDE_START
        from covey.core.attachments import reword

        prefix_plain = f"{SET_ASIDE_START}\n用户补充回答：\n用哪种格式？\n不回答此题"
        self.assertEqual(
            reword(f"{prefix_plain}\n\n旧用户消息正文", "新用户消息正文"),
            f"{prefix_plain}\n\n新用户消息正文",
        )
        prefix_with_att = (
            f"{prefix_plain}\n\n"
            "用户另外补充：\n暂存说明\n收到的附件（已下载到本地）：\n- 图片 1: `/tmp/a.png`"
        )
        self.assertEqual(
            reword(f"{prefix_with_att}\n\n旧用户消息正文", "新用户消息正文"),
            f"{prefix_with_att}\n\n新用户消息正文",
        )
        # Held-note attachment in set_aside prefix + user's own attachment after user words.
        own_att = "收到的附件（已下载到本地）：\n- 图片 1: `/tmp/b.png`"
        self.assertEqual(
            reword(f"{prefix_with_att}\n\n旧用户消息正文\n\n{own_att}", "新用户消息正文"),
            f"{prefix_with_att}\n\n新用户消息正文\n\n{own_att}",
        )

        # End-to-end queue_edit with multiple owner held notes in the set_aside prefix and a plain-text user message.
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        multi_prefix = f"{prefix_with_att}\n\n第二条暂存说明"
        full_prompt = f"{multi_prefix}\n\n旧用户消息正文"
        append_history(hpath, "user", "旧用户消息正文", {"message_id": "om_sa"})
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "om_sa", started=False, steer_target=4, user_text="旧用户消息正文",
                               prompt_text=full_prompt, history_path=hpath)
        self.jobs[TOPIC] = [running, queued]
        write_job(self.state, "om_sa", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="om_sa", status="queued",
                  user_text="旧用户消息正文", prompt_text=full_prompt, steer_target_job_id=4, model="opus")

        self.web.op("queue_edit", 1, "op-sa1", TOPIC, job_id="5", text="改后的新正文")
        self.web.op("queue_edit", 2, "op-sa2", TOPIC, job_id="5", text="第二次改正文")
        self.assertEqual(self.sync.inbox_once(), 2)
        self.assertEqual(self.web.acks[0]["state"], "done", self.web.acks[0])
        self.assertEqual(self.web.acks[1]["state"], "done", self.web.acks[1])
        self.assertEqual(queued.user_text, "第二次改正文")
        self.assertEqual(queued.prompt_text, f"{multi_prefix}\n\n第二次改正文")

    def test_queue_edit_keeps_merged_forward_group_context_and_background_supplement(self):
        """Merged-forward body, earlier group chat and background pre-start supplements in ``prompt_text`` survive an edit."""
        self.topic(status="running", lines=(("user", "先跑任务一"),))
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        forward_body = ("合并转发消息，共 2 条记录。\n- 小王：报错了\n\n"
                        "群里前面的消息（背景）：\n- 小李：刚发了版\n\n"
                        "任务开始前收到后台补充：\n后台日志已归档")
        append_history(hpath, "user", forward_body, {"message_id": "om_mf", "display_content": "[合并转发 2 条]"})
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "om_mf", started=False, steer_target=4, user_text="[合并转发 2 条]",
                               prompt_text=forward_body, history_path=hpath)
        self.jobs[TOPIC] = [running, queued]
        write_job(self.state, "om_mf", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="om_mf", status="queued",
                  user_text=queued.user_text, prompt_text=forward_body, steer_target_job_id=4, model="opus")

        from covey.app.web import web_collect, web_said
        before_items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"},
             read_job_record(job_path(self.state, "om_mf"))],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertTrue(before_items[0].get("body_empty"))
        self.assertEqual(before_items[0].get("attachments"), ["[合并转发 2 条]"])

        self.web.op("queue_edit", 1, "op-mf1", TOPIC, job_id="5", text="先总结报错原因")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done", self.web.acks[0])
        self.assertEqual(queued.user_text, "先总结报错原因\n[合并转发 2 条]")
        self.assertEqual(queued.prompt_text, f"先总结报错原因\n\n{forward_body}")
        after_items, _ = web_collect.queued_jobs_of(
            [{"job_id": 4, "message_id": "om_run", "status": "running"},
             read_job_record(job_path(self.state, "om_mf"))],
            {"job_id": 4, "message_id": "om_run", "status": "running"},
        )
        self.assertEqual(after_items[0]["text"], "先总结报错原因")
        self.assertEqual(after_items[0].get("attachments"), ["[合并转发 2 条]"])
        row = next(r for r in recent_history(hpath, 20) if r.get("message_id") == "om_mf")
        self.assertEqual(row.get("display_content"), "先总结报错原因\n[合并转发 2 条]")
        self.assertNotIn("群里前面的消息", json.dumps(web_said.said(row), ensure_ascii=False))
        # A second edit replaces only the owner's leading words without duplicating the preserved blocks.
        self.web.op("queue_edit", 2, "op-mf2", TOPIC, job_id="5", text="重点看小王那条")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "done", self.web.acks[1])
        self.assertEqual(queued.user_text, "重点看小王那条\n[合并转发 2 条]")
        self.assertEqual(queued.prompt_text, f"重点看小王那条\n\n{forward_body}")

    def test_a_turn_the_bridge_queued_is_no_bubble_and_is_not_edited(self):
        """The butler's 转交 (turn_source handover) keeps its whole envelope in its prompt and a short summary in its words, a lead's
        or the Bridge's wake-up its orders: they were bubbles of the page, and an edit put the owner's words over the envelope for
        good. They are lines as before, and the page's edit of one is refused."""
        from covey.core import turn_source
        self.topic(status="running")
        handed = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER)
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "handover-1", started=False, steer_target=4, user_text="开专项：迁移订单库",
                               prompt_text="[转交信封] 开专项：迁移订单库……")
        queued.turn_source = handed
        self.jobs[TOPIC] = [running, queued]
        self.web.op("queue_edit", 1, "op-eh", TOPIC, job_id="5", text="随便改")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("不是你发的消息", self.web.acks[0]["message"])
        self.assertEqual(queued.prompt_text, "[转交信封] 开专项：迁移订单库……")
        scheduled = turn_source.make(turn_source.SCHEDULE, asserted_by=turn_source.PARTY_BRIDGE)
        plugin_steered = turn_source.make(turn_source.PLUGIN_STEER, asserted_by=turn_source.PARTY_PLUGIN)
        relayed = turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_BUTLER)
        lead_assigned = turn_source.make(turn_source.LEAD, asserted_by=turn_source.PARTY_LEAD)
        owner_stamped = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER)
        records = [{"job_id": 4, "message_id": "om_run", "status": "running"},
                   {"job_id": 5, "message_id": "handover-1", "status": "queued", "user_text": "开专项", "turn_source": handed},
                   {"job_id": 6, "message_id": "bg-wake-1", "status": "queued", "user_text": "长命令结束了"},
                   {"job_id": 7, "message_id": "revisit-1", "status": "queued", "user_text": "到点回来看"},
                   {"job_id": 8, "message_id": "sched-1", "status": "queued", "user_text": "早报", "turn_source": scheduled},
                   {"job_id": 9, "message_id": "psteer-1", "status": "queued", "user_text": "后台补充", "turn_source": plugin_steered},
                   {"job_id": 10, "message_id": "om_q10", "status": "queued", "user_text": "我的话"},
                   {"job_id": 11, "message_id": "relay-1", "status": "queued", "user_text": "管家派话", "turn_source": relayed},
                   {"job_id": 12, "message_id": "lead-1", "status": "queued", "user_text": "负责人派活", "turn_source": lead_assigned},
                   {"job_id": 13, "message_id": "peer-1", "status": "queued", "user_text": "跨专项直连"},
                   {"job_id": 14, "message_id": "fut-1", "status": "queued", "user_text": "未知新源",
                    "turn_source": {"v": 99, "kind": "future_internal"}},
                   {"job_id": 15, "message_id": "bad-1", "status": "queued", "user_text": "损坏源", "turn_source": "broken"},
                   {"job_id": 16, "message_id": "fut-own", "status": "queued", "user_text": "高版本",
                    "turn_source": {"v": 99, "kind": turn_source.OWNER}},
                   {"job_id": 17, "message_id": "om_q17", "status": "queued", "user_text": "带标用户话",
                    "turn_source": owner_stamped}]
        from covey.app.web import web_collect
        self.assertEqual([item["job_id"] for item in web_collect.queued_jobs_of(records, records[0])[0]], ["10", "17"])
        self.assertEqual(web_collect.hidden_queued_mids(records, records[0]), {"om_q10", "om_q17"})

        # Non-owner queued turns cancelled before start must stay unhidden (symmetric with queued state) so track keys never shrink.
        cancelled_non_owner = [
            {"job_id": 21, "message_id": "handover-21", "status": "cancelled", "never_started": True,
             "steer_target_job_id": 4, "turn_source": handed},
            {"job_id": 22, "message_id": "relay-22", "status": "cancelled", "never_started": True,
             "steer_target_job_id": 4, "turn_source": relayed},
            {"job_id": 23, "message_id": "om_cancel23", "status": "cancelled", "never_started": True,
             "steer_target_job_id": 0},
        ]
        self.assertEqual(web_collect.hidden_queued_mids(cancelled_non_owner, None, paused=True), {"om_cancel23"})

    def test_queue_edit_refuses_empty_started_cancelled_and_left_group(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True, user_text="在跑")
        queued = make_live_job(5, "web-q5", started=False, steer_target=4, user_text="普通文字")
        cancelled = make_live_job(6, "web-q6", started=False, cancelled_before_start=True, steer_target=5, user_text="已撤回")
        self.jobs[TOPIC] = [running, queued, cancelled]

        self.web.op("queue_edit", 1, "op-bad-empty", TOPIC, job_id="5", text="   ")
        self.web.op("queue_edit", 2, "op-bad-run", TOPIC, job_id="4", text="改运行中")
        self.web.op("queue_edit", 3, "op-bad-cancel", TOPIC, job_id="6", text="改已撤回")
        self.web.op("queue_edit", 4, "op-bad-id", TOPIC, job_id="0", text="非法编号")
        self.assertEqual(self.sync.inbox_once(), 4)

        acks = {a["op_id"]: a for a in self.web.acks}
        self.assertEqual(acks["op-bad-empty"]["state"], "failed")
        self.assertIn("不能为空", acks["op-bad-empty"]["message"])
        self.assertEqual(acks["op-bad-run"]["state"], "failed")
        self.assertIn("已经开始执行", acks["op-bad-run"]["message"])
        self.assertEqual(acks["op-bad-cancel"]["state"], "failed")
        self.assertIn("已撤回", acks["op-bad-cancel"]["message"])
        self.assertEqual(acks["op-bad-id"]["state"], "failed")
        self.assertIn("不合法", acks["op-bad-id"]["message"])
        self.assertNotIn("queue_edit", web_sync.LEFT_GROUP_OPS)

    def test_stop_with_target_job_id_stops_matching_job_and_refuses_finished_job(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        queued = make_live_job(5, "web-q5", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, queued]

        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.web.op("stop", 1, "op-st-ok", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[0]["state"], "done")
            self.assertIn("#4", self.web.acks[0]["message"])
            self.assertEqual([a["job_id"] for a in self.app.stopped], ["4"])

            # Task #4 finished and task #5 started running; a delayed stop targeting #4 must not stop #5.
            self.app.stopped.clear()
            next_running = make_live_job(5, "web-q5", started=True)
            self.jobs[TOPIC] = [next_running]
            self.web.op("stop", 2, "op-st-late", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[1]["state"], "failed")
            self.assertIn("已经结束", self.web.acks[1]["message"])
            self.assertIn("#5", self.web.acks[1]["message"])
            self.assertEqual(self.app.stopped, [])

            # Topic already idle when delayed stop arrives.
            self.jobs[TOPIC] = []
            self.web.op("stop", 3, "op-st-idle", TOPIC, target_job_id="4")
            self.assertEqual(self.sync.inbox_once(), 1)
            self.assertEqual(self.web.acks[2]["state"], "failed")
            self.assertIn("已经结束", self.web.acks[2]["message"])

    def test_a_stop_the_bridge_before_took_and_did_not_finish_is_done_by_the_next(self):
        """Asked as the Bridge was replaced: taken, cut off, and answered 没办成 by the next one while the task went on."""
        self.topic(status="running")
        self.jobs[TOPIC] = [make_live_job(4, "web-q4", started=True)]
        before = web_sync.Ledger(self.state, self.web.server.base_url)
        for seq, (op_id, kind, payload) in enumerate((("op-cut", "stop", {"target_job_id": "4"}), ("op-cut-any", "stop", {}),
                                                      ("op-cut-say", "say", {"text": "半路"})), 1):
            before.take(op_id, seq)
            self.web.op(kind, seq, op_id, TOPIC, **payload)
        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.sync.inbox_once()
        acks = {ack["op_id"]: ack for ack in self.web.acks}
        self.assertEqual((acks["op-cut"]["state"], [each["job_id"] for each in self.app.stopped]), ("done", ["4"]))
        for op_id in ("op-cut-any", "op-cut-say"):  # Whatever runs by now, or a second turn: not done again.
            self.assertEqual(acks[op_id]["state"], "failed")
            self.assertIn("没有重发", acks[op_id]["message"])

        # Its first try had stopped the task, only the answer was cut off.
        self.jobs[TOPIC] = []
        write_job(self.state, "web-q4", job_id=4, topic_id=TOPIC, chat_id=CHAT, status="cancelled", cancel_requested_by="web")
        before = web_sync.Ledger(self.state, self.web.server.base_url)
        before.take("op-cut-late", 4)
        self.sync.ledger = before
        self.web.op("stop", 4, "op-cut-late", TOPIC, target_job_id="4")
        self.sync.inbox_once()
        self.assertEqual((self.web.acks[-1]["state"], self.web.acks[-1]["message"]), ("done", "#4 已经停下"))

    def test_a_bridge_that_goes_takes_a_stop_and_leaves_the_rest_to_the_next(self):
        self.topic(status="running")
        self.jobs[TOPIC] = [make_live_job(4, "web-q4", started=True)]
        self.runtime.shutdown.set()
        self.web.op("say", 1, "op-later", TOPIC, text="接着做", target_job_id="4")
        self.web.op("stop", 2, "op-now", TOPIC, target_job_id="4")
        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.sync.inbox_once()
        self.assertEqual([ack["op_id"] for ack in self.web.acks], ["op-now"])
        persisted = web_sync.Ledger(self.state, self.web.server.base_url)
        self.assertIsNone(persisted.get("op-later"))
        self.assertEqual(persisted.after(), 0)
        self.assertEqual(self.app.steered, [])

        # A restarted Bridge reads persisted inbox.json and genuinely runs the skipped seq=1 say operation.
        self.runtime.shutdown.clear()
        self.sync.leaving_skipped_seq = None
        self.sync.ledger = web_sync.Ledger(self.state, self.web.server.base_url)
        self.jobs[TOPIC] = [make_live_job(4, "web-q4", started=True)]
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.app.steered, [(4, "web-op-later", "接着做")])
        self.assertEqual(self.web.acks[-1]["op_id"], "op-later")
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(web_sync.Ledger(self.state, self.web.server.base_url).after(), 1)

    def test_leaving_bridge_remembers_skipped_seq_across_inbox_polls(self):
        self.topic(status="running")
        self.jobs[TOPIC] = [make_live_job(4, "web-q4", started=True)]
        self.runtime.shutdown.set()
        self.web.op("say", 3, "op-skip-first", TOPIC, text="别丢我", target_job_id="4")
        self.sync.inbox_once()
        self.assertEqual(self.sync.leaving_skipped_seq, 3)
        self.web.outbox.clear()
        self.web.op("stop", 5, "op-stop-later", TOPIC, target_job_id="4")
        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.sync.inbox_once()
        self.assertEqual(web_sync.Ledger(self.state, self.web.server.base_url).after(), 0)

    def test_a_stop_that_fails_as_the_bridge_goes_is_left_to_the_next(self):
        """``cannot schedule new futures after interpreter shutdown`` went to the page as 没办成 while the task went on."""
        self.topic(status="running")
        self.jobs[TOPIC] = [make_live_job(4, "web-q4", started=True)]
        self.runtime.shutdown.set()
        self.web.op("stop", 1, "op-closing", TOPIC, target_job_id="4")
        closing = RuntimeError("cannot schedule new futures after interpreter shutdown")
        with mock.patch.object(self.sync.ops, "topic", side_effect=closing):
            self.sync.inbox_once()
        self.assertEqual(self.web.acks, [])

        self.runtime.shutdown.clear()
        self.sync.ledger = web_sync.Ledger(self.state, self.web.server.base_url)
        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=False):
            self.sync.inbox_once()
        self.assertEqual([(ack["op_id"], ack["state"]) for ack in self.web.acks], [("op-closing", "done")])
        self.assertEqual([each["job_id"] for each in self.app.stopped], ["4"])

    def test_say_supplement_with_target_job_id_checks_running_target_and_keeps_compat(self):
        from covey.app.steer.steering import SteerRefused

        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [running]

        # Matching running target receives the supplement normally.
        self.web.op("say", 1, "op-sup-ok", TOPIC, text="补给当前轮", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertEqual(self.app.steered, [(4, "web-op-sup-ok", "补给当前轮")])

        # Target #4 already ended and #5 is now running: never refuse or merge into #5; queue safely for next turn.
        self.app.steered.clear()
        next_running = make_live_job(5, "om_run2", started=True)
        self.jobs[TOPIC] = [next_running]
        self.web.op("say", 2, "op-sup-next", TOPIC, text="迟到的补充", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "done")
        self.assertIn("已排到下一轮", self.web.acks[1]["message"])
        self.assertNotIn("#4", self.web.acks[1]["message"])
        self.assertNotIn("#5", self.web.acks[1]["message"])
        self.assertEqual(self.app.steered, [])
        self.assertEqual(self.app.queued[-1], (TOPIC, "web-op-sup-next", "迟到的补充"))

        # Invalid target_job_id rejected; old clients omitting target_job_id still work.
        self.web.op("say", 3, "op-sup-bad", TOPIC, text="非法号", target_job_id="0")
        self.web.op("say", 4, "op-sup-legacy", TOPIC, text="旧版无目标号")
        self.assertEqual(self.sync.inbox_once(), 2)
        acks = {a["op_id"]: a for a in self.web.acks}
        self.assertEqual(acks["op-sup-bad"]["state"], "failed")
        self.assertIn("不合法", acks["op-sup-bad"]["message"])
        self.assertEqual(acks["op-sup-legacy"]["state"], "done")
        self.assertEqual(self.app.steered[-1], (5, "web-op-sup-legacy", "旧版无目标号"))

        # Target #4 ended and topic is now idle: start a new turn immediately without refusing.
        self.jobs[TOPIC] = []
        self.app.queued.clear()
        self.web.op("say", 5, "op-sup-idle", TOPIC, text="上一轮完事后发的新话", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["message"], "上一轮已结束，已为你开启新一轮")
        self.assertNotIn("#", self.web.acks[-1]["message"])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-sup-idle", "上一轮完事后发的新话")])

        # Target #4 ended and an open question appeared: queue safely behind the question without blind-answering it.
        self.app.queued.clear()
        self.question()
        self.web.op("say", 6, "op-sup-ask", TOPIC, text="迟到补充别答题", target_job_id="4")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertIn("答完问题后按顺序执行", self.web.acks[-1]["message"])
        self.assertNotIn("#", self.web.acks[-1]["message"])
        self.assertEqual(self.app.answers, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-sup-ask", "迟到补充别答题")])

        # Target paused waiting for answer: queue safely behind it instead of dropping the message.
        self.app.queued.clear()
        paused = make_live_job(6, "om_pause", started=True)
        paused.backend_control = SimpleNamespace(pause_for_question="tok")
        self.jobs[TOPIC] = [paused]
        self.web.op("say", 7, "op-sup-pause", TOPIC, text="暂停时的补充", target_job_id="6")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertIn("回答问题后继续执行", self.web.acks[-1]["message"])
        self.assertNotIn("#", self.web.acks[-1]["message"])
        self.assertEqual(self.app.answers, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-sup-pause", "暂停时的补充")])

        # Target finishes right during deliver_steer (SteerRefused + ended): fall back to a new turn without refusing.
        self.app.queued.clear()
        for qfile in (self.state / "questions").glob("*.json"):
            write_json(qfile, {**read_json(qfile), "status": "answered"})
        dying = make_live_job(7, "om_die", started=True)
        self.jobs[TOPIC] = [dying]

        def refuse_and_end(where, live, prompt, message, **kw):
            live.answer_finalized = True
            raise SteerRefused("ended")

        orig_deliver = self.app.steering.deliver_steer
        self.app.steering.deliver_steer = refuse_and_end
        try:
            self.web.op("say", 8, "op-sup-race", TOPIC, text="竞态补充", target_job_id="7")
            self.assertEqual(self.sync.inbox_once(), 1)
        finally:
            self.app.steering.deliver_steer = orig_deliver
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["message"], "上一轮已结束，已为你开启新一轮")
        self.assertNotIn("#", self.web.acks[-1]["message"])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-sup-race", "竞态补充")])
        hrows = [r for r in recent_history(self.state / "topics" / TOPIC / "history.jsonl", 20)
                 if r.get("message_id") == "web-op-sup-race"]
        self.assertEqual(len(hrows), 1)

    def test_say_stale_target_job_id_preserves_uploaded_files_and_reused_images_across_topic_and_lead(self):
        import os
        from covey.app.steer.steering import SteerRefused
        from covey.core import project_library
        from test_web_sync import Ctx

        self.topic(status="running")
        next_running = make_live_job(23304, "om_run_23304", started=True)
        self.jobs[TOPIC] = [next_running]

        shot = self._upload("a" * 32, "慢卡截图.png", "image/png", b"\x89PNG\r\n\x1a\nshot-new")
        reused_id = "b" * 32
        reused_src = self.state / "topics" / TOPIC / "incoming_media" / "old-shot.png"
        reused_src.parent.mkdir(parents=True, exist_ok=True)
        reused_src.write_bytes(b"\x89PNG\r\n\x1a\nshot-old")
        write_json(self.state / "web" / "images.json", {
            "files": {str(reused_src): [reused_src.stat().st_size, int(reused_src.stat().st_mtime), reused_id]},
        })

        # 1) Normal topic: stale target #23282 ended while #23304 is running; text + uploaded screenshot + reused image all survive.
        self.web.op("say", 1, "op-stale-att", TOPIC, text="又有问题了，特别慢", target_job_id="23282",
                    files=[shot], reuse_images=[reused_id])
        self.assertEqual(self.sync.inbox_once(), 1)
        ack = self.web.acks[-1]
        self.assertEqual(ack["state"], "done")
        self.assertIn("已排到下一轮", ack["message"])
        self.assertNotIn("#23282", ack["message"])
        self.assertNotIn("#23304", ack["message"])
        self.assertEqual(self.app.steered, [])
        self.assertEqual(len(self.app.queued), 1)
        queued_text = self.app.queued[0][2]
        self.assertIn("又有问题了，特别慢", queued_text)
        self.assertIn("慢卡截图.png", queued_text)
        self.assertIn("web-reuse-", queued_text)
        self.assertTrue(any(p.name.endswith("慢卡截图.png") for p in self._media(TOPIC)))

        # 2) Normal topic idle with attachment-only message and stale target_job_id: starts new turn directly.
        self.jobs[TOPIC] = []
        self.app.queued.clear()
        only_img = self._upload("c" * 32, "仅截图.png", "image/png", b"\x89PNG\r\n\x1a\nimg-only")
        self.web.op("say", 2, "op-stale-imgonly", TOPIC, text="", target_job_id="23282", files=[only_img])
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["message"], "上一轮已结束，已为你开启新一轮")
        self.assertEqual(len(self.app.queued), 1)
        self.assertIn("仅截图.png", self.app.queued[0][2])

        # 3) Project lead: previous turn ended and wake turn #23304 is running; queues cleanly and files enter project library.
        memory_on = mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"})
        memory_on.start()
        self.addCleanup(memory_on.stop)
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "name": "体验专项", "chat_id": CHAT, "state": projects.ACTIVE,
            "lead_topic_id": LEAD, "members": [], "threads": [], "created_at": T0, "updated_at": T0,
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1",
                    project=projects.project_field(PID, projects.LEAD))
        self.env.topics.apps = {"claude": self.app}
        orig_target = self.env.topics.target
        self.env.topics.target = (lambda state, topic, chat: (self.app, Ctx(topic, state), {})
                                  if topic == LEAD else orig_target(state, topic, chat))
        lead_wake = make_live_job(23304, "lead-wake-1", topic_id=LEAD, started=True)
        self.jobs[LEAD] = [lead_wake]
        self.app.queued.clear()
        lead_shot = self._upload("d" * 32, "负责人现场.png", "image/png", b"\x89PNG\r\n\x1a\nlead-shot")
        self.web.op("say", 3, "op-lead-stale", LEAD, text="又有问题了，特别慢", target_job_id="23282", files=[lead_shot])
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1])
        self.assertIn("已排到下一轮", self.web.acks[-1]["message"])
        self.assertNotIn("#", self.web.acks[-1]["message"])
        self.assertEqual(self.app.steered, [])
        self.assertEqual(len(self.app.queued), 1)
        self.assertEqual(self.app.queued[0][0], LEAD)
        self.assertIn("负责人现场.png", self.app.queued[0][2])
        entries = project_library.entries(self.state, PID)
        self.assertTrue(any(e["name"].endswith("负责人现场.png") and e["topic_id"] == LEAD for e in entries), entries)

        # 4) Lead race: deliver_steer hits SteerRefused right as the previous turn finishes and marks project DONE -> reopens project & starts new turn with attachment intact.
        dying_lead = make_live_job(23305, "lead-finishing", topic_id=LEAD, started=True)
        self.jobs[LEAD] = [dying_lead]
        self.app.queued.clear()
        race_shot = self._upload("e" * 32, "竞态图.png", "image/png", b"\x89PNG\r\n\x1a\nrace-shot")

        def refuse_and_finish_project(where, live, prompt, message, **kw):
            live.answer_finalized = True
            projects.update(self.state, PID, lambda r: r.update(state=projects.DONE))
            raise SteerRefused("ended")

        orig_deliver = self.app.steering.deliver_steer
        self.app.steering.deliver_steer = refuse_and_finish_project
        try:
            self.web.op("say", 4, "op-lead-race", LEAD, text="还有一处要改", target_job_id="23305", files=[race_shot])
            self.assertEqual(self.sync.inbox_once(), 1)
        finally:
            self.app.steering.deliver_steer = orig_deliver
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["message"], "上一轮已结束，已为你开启新一轮")
        self.assertEqual(len(self.app.queued), 1)
        self.assertIn("竞态图.png", self.app.queued[0][2])
        self.assertEqual(projects.read_record(self.state, PID)["state"], projects.ACTIVE)

    def test_say_delivery_queue_while_stopping_enqueues_with_reuse_images_without_error(self):
        self.topic(status="running", lines=(("user", "原问题"),))
        stopping_job = make_live_job(4, "om_stop", started=True)
        stopping_job.cancel_event.set()
        self.jobs[TOPIC] = [stopping_job]

        img_id = "0123456789abcdef0123456789abcdef"
        src = self.state / "topics" / TOPIC / "incoming_media" / "shot.png"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"\x89PNG\r\n\x1a\nfake-png")
        write_json(self.state / "web" / "images.json", {
            "files": {str(src): [src.stat().st_size, int(src.stat().st_mtime), img_id]},
        })

        # Stopping job has cancel_event set; delivery="queue" skips steer & target_job_id guard and enqueues next turn cleanly.
        self.web.op("say", 1, "op-stop-q1", TOPIC, text="停完马上按新要求重跑", delivery="queue",
                    target_job_id="4", reuse_images=[img_id])
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.app.steered, [])
        self.assertEqual(len(self.app.queued), 1)
        self.assertIn("停完马上按新要求重跑", self.app.queued[0][2])
        self.assertIn("web-reuse-", self.app.queued[0][2])

    def test_runner_ipc_steer_refuses_when_job_cancel_event_is_set(self):
        from covey.app import runner_ipc

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(
                job_id=9, user_text="原任务", chat_id=CHAT, message_id="om_run9",
                timeout=60, topic_id=TOPIC,
            )
            job.execution_started = True
            job.cancel_event.set()
            steered = []
            held = []
            job.backend_control = SimpleNamespace(steer=lambda text, eid: steered.append((text, eid)))
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx),
                runtime=SimpleNamespace(jobs=SimpleNamespace(find=lambda jid: job if jid == 9 else None)),
                steering=SimpleNamespace(
                    steer_stage=job_stage,
                    hold_steer=lambda *a, **k: held.append(a),
                    note_latest_request=lambda *a, **k: None,
                ),
            )
            gateway = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None))
            inbox = run_dir / runner_ipc.INBOX
            inbox.mkdir(parents=True, exist_ok=True)
            write_json(inbox / "001-req.json", {
                "id": "req-stop-race",
                "kind": "steer",
                "text": "迟到的补充",
                "event_id": "evt-1",
            })
            runner_ipc.take_inbox(gateway, app, job, ctx, run_dir)
            ack_data = read_json(run_dir / runner_ipc.ACKS / "req-stop-race.json")
            self.assertEqual(ack_data.get("ok"), False)
            self.assertEqual(ack_data.get("refused"), True)
            self.assertEqual(steered, [])
            self.assertEqual(held, [])


class ButlerQueueOpsTest(QueueOpsCase):
    """The butler's page sends 停止, 撤回 and 修改 of a queued message with the butler's own topic, whichever parallel track
    (core/butler_tracks.py) has the task: the page refused them all (Topics.target gives no butler topic), and a task of slot 1
    was never found under slot 0. Each goes to the track that has it, the others untouched; every other op still refuses the
    butler's topic."""

    def setUp(self):
        super().setUp()
        from covey.core import butler, butler_tracks
        self.enterContext(mock.patch.dict("os.environ", {butler_tracks.ENV: "1"}))
        self.butler, self.track = butler.butler_topic_id(CHAT), butler_tracks.track_topic_id(CHAT, 1)
        for topic in (self.butler, self.track):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude", main_thread=True)
        self.env.topics.apps = {"claude": self.app}
        self.main = make_live_job(4, "om_main", topic_id=self.butler, started=True)
        self.running = make_live_job(6, "om_track", topic_id=self.track, started=True)
        self.queued = make_live_job(7, "om_queued", topic_id=self.track, started=False, steer_target=6, user_text="排在支线后面",
                                    history_path=self.state / "topics" / self.track / "history.jsonl")
        self.jobs[self.butler], self.jobs[self.track] = [self.main], [self.running, self.queued]

    def test_a_message_queued_on_a_parallel_track_is_withdrawn_from_the_butlers_page(self):
        self.web.op("stop", 1, "op-bw1", self.butler, job_id="7", room=True)
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已撤回排队的任务 #7"))
        (action, queued_only), = self.cancel_calls
        self.assertEqual((action["job_id"], action["message_id"], queued_only), ("7", "om_queued", True))
        self.assertEqual(message_topic(self.state, CHAT, "web-op-bw1"), self.track)  # Sent from the track: its card takes it.
        self.assertFalse(self.main.cancel_event.is_set() or self.running.cancel_event.is_set())

    def test_a_message_queued_on_a_parallel_track_is_edited_from_the_butlers_page(self):
        append_history(self.state / "topics" / self.track / "history.jsonl", "user", "排在支线后面", {"message_id": "om_queued"})
        self.web.op("queue_edit", 1, "op-be1", self.butler, job_id="7", text="改成先看日志")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual((self.web.acks[0]["state"], self.web.acks[0]["message"]), ("done", "已修改排队的任务 #7"))
        self.assertEqual(self.queued.user_text, "改成先看日志")
        rows = recent_history(self.state / "topics" / self.track / "history.jsonl", 5)
        self.assertEqual([row["content"] for row in rows if row.get("message_id") == "om_queued"], ["改成先看日志"])

    def test_a_parallel_tracks_turn_is_stopped_alone_and_the_butlers_own_question_stays_open(self):
        from covey.app import binding, runner_ipc
        write_json(self.state / "questions" / "tok-butler-q1.json", {
            "token": "tok-butler-q1", "chat_id": CHAT, "topic_id": self.butler, "status": "pending", "created_at": T0,
            "question_message_id": "om_q", "question_shown_at": T0, "questions": [{"id": "q1", "question": "先做哪个？"}]})
        with mock.patch.object(runner_ipc, "forward_card_action", return_value=False) as forward, \
                mock.patch.object(binding, "retire_open_questions") as retire:
            self.web.op("stop", 1, "op-bs1", self.butler, target_job_id="6", room=True)
            self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "done", self.web.acks[0])
        self.assertTrue(self.web.acks[0]["message"].startswith("已请 #6 停下"), self.web.acks[0])
        self.assertEqual(forward.call_args.args[3]["job_id"], "6")
        self.assertEqual([action["job_id"] for action, _ in self.cancel_calls], ["6"])
        self.assertEqual(message_topic(self.state, CHAT, forward.call_args.args[2]["message_id"]), self.track)
        retire.assert_not_called()  # Slot 0's question is no question of the track stopped.
        # A turn that already ended is not taken for the one at work.
        self.web.op("stop", 2, "op-bs2", self.butler, target_job_id="9", room=True)
        self.sync.inbox_once()
        self.assertEqual((self.web.acks[-1]["state"], self.web.acks[-1]["message"]), ("failed", "那一轮（#9）已经结束，未停止当前任务 #6"))

    def test_a_row_naming_a_parallel_track_itself_is_refused_and_nothing_goes_up_under_its_key(self):
        """The page names the butler for every track (app/web/web_collect.py): a row naming a track's key went through all the same,
        and the push after it built that track as a topic of its own (a ghost in the sidebar, in a lane of its own besides the
        butler's). Refused, as before: the track is found under the butler's key alone."""
        write_json(self.state / "questions" / "tok-track-q1.json", {
            "token": "tok-track-q1", "chat_id": CHAT, "topic_id": self.track, "status": "pending", "created_at": T0,
            "question_message_id": "om_q", "question_shown_at": T0, "questions": [{"id": "q1", "question": "先做哪个？"}]})
        self.web.op("stop", 1, "op-bk1", self.track, target_job_id="6", room=True)
        self.web.op("stop", 2, "op-bk2", self.track, job_id="7")
        self.web.op("queue_edit", 3, "op-bk3", self.track, job_id="7", text="改")
        self.web.op("answer", 4, "op-bk4", self.track, token="tok-track-q1", answers={"q1": "先做 A"})
        self.sync.inbox_once()
        refused = "这个话题不认识，或不在你的私聊里，或已经结束"
        self.assertEqual(sorted((row["op_id"], row["state"], row["message"]) for row in self.web.acks),
                         [("op-bk1", "failed", refused), ("op-bk2", "failed", refused), ("op-bk3", "failed", refused),
                          ("op-bk4", "failed", "这个问题不认识，或不属于你的私聊")])
        self.assertEqual((self.cancel_calls, self.queued.user_text), ([], "排在支线后面"))
        self.assertNotIn(self.track, [item["key"] for item in self.web.items("topic")])

    def test_web_sync_folds_parallel_track_key_in_lane_and_topic_patch(self):
        """Even if a parallel track key reaches ``lane_of``, ``patch_topic`` or ``_build_topic_patch``, sync folds it onto the
        butler's root topic so no ghost topic item or split lane can appear."""
        self.assertEqual(self.sync.lane_of({"kind": "stop", "topic_key": self.track}, CHAT), f"topic:{self.butler}")
        self.assertEqual(self.sync.lane_of({"kind": "steps_fetch", "topic_key": self.track}, CHAT), f"read:{self.butler}")
        self.sync.push_once(T0)
        made = self.sync._build_topic_patch(self.track, "stop")
        self.assertTrue(made is None or made["key"] == self.butler)
        self.sync.patch_topic(self.track, "stop")
        self.assertNotIn(self.track, [item["key"] for item in self.web.items("topic")])

    def test_the_other_ops_still_refuse_the_butlers_topic(self):
        """Only answer, stop, withdraw and edit take the butler's topic (app/web/web_ops.py ``topic`` ``allow_butler``)."""
        self.sync.ops.browser = mock.Mock(op=mock.Mock(return_value="送到了"))
        self.web.op("revisit_cancel", 1, "op-bx1", self.butler, set_at=T0)
        self.web.op("bg_stop", 2, "op-bx2", self.butler, bg_id="bg-" + "a" * 12)
        self.web.op("browser_op", 3, "op-bx3", self.butler, action="takeover")
        self.sync.inbox_once()
        refused = "这个话题不认识，或不在你的私聊里，或已经结束"
        self.assertEqual(sorted((row["op_id"], row["state"], row["message"]) for row in self.web.acks),
                         [("op-bx1", "failed", refused), ("op-bx2", "failed", refused), ("op-bx3", "failed", refused)])
        self.sync.ops.browser.op.assert_not_called()


class TaskControlsQueuedOnlyTest(unittest.TestCase):
    def _controls(self, job):
        recorded = []
        closed = []
        left = []
        runtime = SimpleNamespace(
            in_runner=False,
            jobs=SimpleNamespace(find=lambda jid, mid="": job if jid == job.job_id else None),
            log=lambda msg: None,
        )
        cards = SimpleNamespace(
            leave_streaming=lambda ctx, j: left.append(j.job_id),
            show_stopping=lambda ctx, j: False,
            render_stream_status=lambda *a, **k: "",
            update_job_streaming_reply=lambda *a, **k: False,
        )
        controls = TaskControls(
            SimpleNamespace(voice=SimpleNamespace(key=lambda *parts: ":".join(parts))),
            runtime=runtime,
            messenger=SimpleNamespace(reply=lambda *a, **k: None),
            cards=cards,
            questions=SimpleNamespace(),
            artifacts=SimpleNamespace(),
            models=SimpleNamespace(),
            steering=SimpleNamespace(close_task_controls=lambda *a, **k: None),
            record_job_state=lambda ctx, j, status, msg="": recorded.append((j.job_id, status, msg)),
            topics=mock.Mock(),
        )
        controls.close_unstarted_job = lambda ctx, j, *a, **k: closed.append(j.job_id)
        return controls, recorded, closed, left

    def test_queued_only_cancels_unstarted_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="下一轮", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            controls, recorded, closed, left = self._controls(job)

            with mock.patch("covey.app.binding_switch.consume_pending") as made:
                ok = controls.cancel_reply_job_from_card(
                    ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop1", queued_only=True
                )
            self.assertTrue(ok)
            self.assertTrue(job.cancelled_before_start)
            self.assertTrue(job.cancel_event.is_set())
            self.assertEqual(left, [12])
            self.assertEqual(closed, [12])
            self.assertEqual(recorded, [(12, "cancelled", "已取消排队，未执行")])
            # The owner's 换配置 that waited for the topic's queue is made once its last queued task is taken back.
            made.assert_called_once()
            self.assertEqual(made.call_args.args[1:], (ctx.state_dir, TOPIC, CHAT))

    def test_queued_only_refuses_started_job_without_setting_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            job = BridgeReplyJob(job_id=12, user_text="在跑", chat_id=CHAT, message_id="web-q12",
                                 timeout=60, topic_id=TOPIC)
            job.execution_started = True
            controls, recorded, closed, left = self._controls(job)

            ok = controls.cancel_reply_job_from_card(
                ctx, {"job_id": "12", "message_id": "web-q12", "by": "web"}, CHAT, "web-stop2", queued_only=True
            )
            self.assertFalse(ok)
            self.assertFalse(job.cancelled_before_start)
            self.assertFalse(job.cancel_event.is_set())
            self.assertEqual((recorded, closed, left), ([], [], []))


class WebQueueCollectAndPairingTest(WebCase):
    def setUp(self):
        super().setUp()
        self._pushed_turns = {}
        self._step = 0

    def _topic_and_turns(self):
        self._step += 10
        self.sync.push_once(T0 + self._step)
        topic = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == TOPIC)
        last_seq = int(topic.get("last_seq") or 0)
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == TOPIC:
                self._pushed_turns[item["data"]["seq"]] = item["data"]
        for seq in list(self._pushed_turns):
            if seq > last_seq:
                del self._pushed_turns[seq]
        ordered = [self._pushed_turns[seq] for seq in sorted(self._pushed_turns)]
        return topic, ordered

    def test_the_butlers_queued_messages_on_every_track_are_its_bubbles_and_no_line_yet(self):
        """The butler's page had no queued bubbles (queued_jobs_of took the butler out): a message queued behind slot 0's turn or
        behind a busy parallel track's is one now, oldest first, and no line of the conversation until its turn starts, as a topic's."""
        from covey.core import butler, butler_tracks
        self.enterContext(mock.patch.dict("os.environ", {butler_tracks.ENV: "1"}))
        root, track = butler.butler_topic_id(CHAT), butler_tracks.track_topic_id(CHAT, 1)
        write_topic(self.state, topic_id=root, chat_id=CHAT, harness_id="claude", main_thread=True, workspace_name="ws1",
                    workdir=str(self.state))
        write_topic(self.state, topic_id=track, chat_id=CHAT, harness_id="claude", main_thread=True)
        for topic, rows in ((root, ((1, "om_b1", "整理账单", "running", -60), (3, "om_b2", "再查日志", "queued", -10))),
                            (track, ((2, "om_t1", "看下额度", "running", -50), (4, "om_t2", "顺便清缓存", "queued", -30)))):
            for job_id, mid, words, status, seconds in rows:
                append_history(self.state / "topics" / topic / "history.jsonl", "user", words, {"message_id": mid})
                write_job(self.state, mid, topic_id=topic, chat_id=CHAT, job_id=job_id, message_id=mid, status=status,
                          user_text=words, model="opus", created_at=at(seconds))

        def looked(step):
            self.sync.push_once(T0 + step)
            item = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == root)
            said = {turn["data"]["body"] for turn in self.web.items("turn")
                    if turn["data"]["topic_key"] == root and turn["data"]["role"] == "owner"}
            return [(q["job_id"], q["text"]) for q in item.get("queued_jobs", [])], said

        queued, said = looked(1)
        self.assertEqual(queued, [("4", "顺便清缓存"), ("3", "再查日志")])
        self.assertLessEqual({"整理账单", "看下额度"}, said)
        self.assertFalse({"再查日志", "顺便清缓存"} & said)  # A bubble, not a line too.
        write_job(self.state, "om_t2", topic_id=track, chat_id=CHAT, job_id=4, message_id="om_t2", status="cancelled",
                  never_started=True, user_text="顺便清缓存", model="opus")
        self.assertEqual(looked(20)[0], [("3", "再查日志")])  # Withdrawn from the page: its bubble goes.

    def test_a_message_queued_while_the_butler_waits_for_an_answer_is_a_bubble_not_its_turn_at_work(self):
        """On the butler's page (a lead's too) a turn waiting for the owner's answer holds no queue back, so a message the owner sent
        meanwhile (held a moment for more words, or waiting for a free slot) was taken for the turn at work: no bubble to withdraw
        or reword, and a line drawn 在做 under the question. It is a bubble until its turn starts."""
        from covey.core import butler
        root = butler.butler_topic_id(CHAT)
        write_topic(self.state, topic_id=root, chat_id=CHAT, harness_id="claude", main_thread=True, workspace_name="ws1",
                    workdir=str(self.state))
        hpath = self.state / "topics" / root / "history.jsonl"
        append_history(hpath, "user", "整理账单", {"message_id": "om_b1"})
        append_history(hpath, "assistant", "先确认一下：按月还是按周？", {"job_id": 1})
        append_history(hpath, "user", "顺便查下额度", {"message_id": "om_b2"})
        write_job(self.state, "om_b1", topic_id=root, chat_id=CHAT, job_id=1, message_id="om_b1", status="waiting_user",
                  user_text="整理账单", model="opus", created_at=at(-60))
        write_job(self.state, "om_b2", topic_id=root, chat_id=CHAT, job_id=2, message_id="om_b2", status="queued",
                  user_text="顺便查下额度", model="opus", created_at=at(-5), steer_target_job_id=0)
        write_json(self.state / "questions" / "tok-butler-ask.json", {
            "token": "tok-butler-ask", "chat_id": CHAT, "topic_id": root, "status": "pending", "created_at": T0 - 50, "job_id": 1,
            "question_message_id": "om_q", "question_shown_at": T0 - 50, "questions": [{"id": "q1", "question": "按月还是按周？"}]})
        self.sync.push_once(T0 + 1)
        item = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == root)
        self.assertEqual([(q["job_id"], q["text"]) for q in item.get("queued_jobs", [])], [("2", "顺便查下额度")])
        turns = [turn["data"] for turn in self.web.items("turn") if turn["data"]["topic_key"] == root]
        self.assertNotIn("顺便查下额度", [turn["body"] for turn in turns if turn["role"] == "owner"])
        self.assertNotIn("running", [turn["status"] for turn in turns])

    def test_queued_jobs_stay_out_of_running_turn_and_align_when_executed(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队测试"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        # Stage 1: Job 1 running, Job 2 & Job 3 queued behind Job 1
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二（排队）", {"message_id": "web-q2"})
        append_history(hpath, "user", "任务三（排队）", {"message_id": "web-q3"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="queued", user_text="任务三（排队）", steer_target_job_id=2, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual([(q["job_id"], q["message_id"], q["text"]) for q in topic.get("queued_jobs", [])], [
            ("2", "web-q2", "任务二（排队）"),
            ("3", "web-q3", "任务三（排队）"),
        ])
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "", "running"),
        ])

        # Stage 2: Job 2 is withdrawn before starting
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="任务二（排队）", steer_target_job_id=1, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertEqual([q["job_id"] for q in topic.get("queued_jobs", [])], ["3"])
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "agent", ""),
        ])

        # Stage 3: Job 1 finishes and Job 3 starts running
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="running", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "", "running"),
        ])

        # Stage 4: Job 3 finishes
        append_history(hpath, "assistant", "任务三答复", {"job_id": 3})
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="done", user_text="任务三（排队）", steer_target_job_id=2, model="opus")
        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        self.assertEqual([(t["seq"], t["role"], t["body"], t["status"]) for t in turns], [
            (1, "owner", "任务一", "done"),
            (2, "agent", "任务一答复", "done"),
            (3, "owner", "任务三（排队）", "done"),
            (4, "agent", "任务三答复", "done"),
        ])

    def test_supplement_stays_with_first_turn_while_queued_job_moves_after_it(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "补充与排队共存"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "补一句给任务一", {"message_id": "web-s1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "任务一"),
            (2, "owner", "补一句给任务一"),
            (3, "agent", "任务一答复"),
            (4, "owner", "任务二排队"),
            (5, "agent", "任务二答复"),
        ])

    def test_lead_internal_wakeup_is_not_exposed_in_queued_jobs(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="m-lead",
                  status="running", user_text="整理进度", model="opus")
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="lead-wake-1",
                  status="queued", user_text="成员回执", model="opus")
        self.sync.push_once(T0 + 20)
        lead = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == LEAD)
        self.assertNotIn("queued_jobs", lead)

    def test_queued_turn_with_supplement_keeps_stable_order_before_and_after_completion(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "排队轮再收补充"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "任务一", {"message_id": "m1"})
        append_history(hpath, "user", "任务二排队", {"message_id": "web-q2"})
        append_history(hpath, "assistant", "任务一答复", {"job_id": 1})
        append_history(hpath, "user", "给任务二的补充", {"message_id": "web-s2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="任务一", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="running", user_text="任务二排队", steer_target_job_id=1, model="opus")

        _, running_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in running_turns[:4]], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
        ])

        append_history(hpath, "assistant", "任务二答复", {"job_id": 2})
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="任务二排队", steer_target_job_id=1, model="opus")
        _, done_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in done_turns], [
            (1, "owner", "任务一"),
            (2, "agent", "任务一答复"),
            (3, "owner", "任务二排队"),
            (4, "owner", "给任务二的补充"),
            (5, "agent", "任务二答复"),
        ])

    def test_over_twenty_queued_jobs_keeps_fifo_head_exposes_total_and_hides_all_from_turns(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "超长排队"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="主任务", model="opus")
        for idx in range(2, 25):
            mid = f"web-q{idx}"
            append_history(hpath, "user", f"排队第 {idx} 条", {"message_id": mid})
            write_job(self.state, f"k{idx}", topic_id=TOPIC, chat_id=CHAT, job_id=idx, message_id=mid,
                      status="queued", user_text=f"排队第 {idx} 条", steer_target_job_id=idx - 1, model="opus")

        topic, turns = self._topic_and_turns()
        self.assertEqual(len(topic.get("queued_jobs", [])), 20)
        self.assertEqual(topic["queued_jobs"][0]["job_id"], "2")
        self.assertEqual(topic["queued_jobs"][-1]["job_id"], "21")
        self.assertEqual(topic.get("queued_total"), 23)
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
            (2, "agent", ""),
        ])

    def test_lead_queued_job_stays_after_previous_reply_before_and_after_dispatch(self):
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "title": "测试专项", "goal": "验证",
            "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1")
        hpath = self.state / "topics" / LEAD / "history.jsonl"
        hpath.parent.mkdir(parents=True, exist_ok=True)
        hpath.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in (
            {"role": "user", "content": "第一句", "message_id": "lm1", "time": at(0)},
            {"role": "user", "content": "排队第二句", "message_id": "web-lq2", "time": at(5)},
            {"role": "assistant", "content": "第一句答复", "job_id": 1, "time": at(20)},
        )) + "\n", encoding="utf-8")
        write_job(self.state, "kl1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="lm1",
                  status="done", user_text="第一句", model="opus", timings={"backend_started": T0}, updated_at=at(20))
        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="queued", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5}, updated_at=at(21))

        self.sync.push_once(T0 + 22)
        turns_before = sorted(
            [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == LEAD],
            key=lambda item: item["seq"],
        )
        self.assertEqual([(t["role"], t["body"]) for t in turns_before[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

        write_job(self.state, "kl2", topic_id=LEAD, chat_id=CHAT, job_id=2, message_id="web-lq2",
                  status="running", user_text="排队第二句", steer_target_job_id=1, model="opus",
                  timings={"queued": T0 + 5, "dispatched": T0 + 20}, updated_at=at(23))
        self.sync.push_once(T0 + 24)
        latest_by_seq = {}
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == LEAD:
                latest_by_seq[item["data"]["seq"]] = item["data"]
        turns_after = [latest_by_seq[seq] for seq in sorted(latest_by_seq)]
        self.assertEqual([(t["role"], t["body"]) for t in turns_after[:3]], [
            ("owner", "第一句"),
            ("agent", "第一句答复"),
            ("owner", "排队第二句"),
        ])

    def test_withdrawn_queued_job_does_not_attach_unstarted_words_to_previous_turn(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "撤回不误挂"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        append_history(hpath, "user", "被撤回的排队消息", {"message_id": "web-q2"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="done", user_text="主任务", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="cancelled", never_started=True, status_message="已取消排队，未执行",
                  user_text="被撤回的排队消息", steer_target_job_id=1, model="opus")

        _, turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "主任务"),
        ])

    def test_queued_jobs_v75_supports_4000_chars_truncated_attachments_and_body_empty(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "长正文与附件队列"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        long_mid = "正" * 1500
        too_long = "长" * 4500
        with_att = f"请先核对这张图\n\n收到的附件（已下载到本地）：\n- 图片 1: `/fake/secret/shot.png`\n{ATTACHMENTS_HINT}"
        only_att = f"收到的附件（已下载到本地）：\n- 文件 1: `/fake/secret/report.pdf`\n{ATTACHMENTS_HINT}"
        append_history(hpath, "user", "主任务", {"message_id": "m1"})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="running", user_text="主任务", model="opus")
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text=long_mid, steer_target_job_id=1, model="opus")
        write_job(self.state, "k3", topic_id=TOPIC, chat_id=CHAT, job_id=3, message_id="web-q3",
                  status="queued", user_text=too_long, steer_target_job_id=2, model="opus")
        write_job(self.state, "k4", topic_id=TOPIC, chat_id=CHAT, job_id=4, message_id="web-q4",
                  status="queued", user_text=with_att, steer_target_job_id=3, model="opus")
        write_job(self.state, "k5", topic_id=TOPIC, chat_id=CHAT, job_id=5, message_id="web-q5",
                  status="queued", user_text=only_att, steer_target_job_id=4, model="opus")

        topic, _ = self._topic_and_turns()
        q = {item["job_id"]: item for item in topic.get("queued_jobs", [])}
        self.assertEqual(len(q["2"]["text"]), 1500)
        self.assertNotIn("truncated", q["2"])

        self.assertEqual(len(q["3"]["text"]), 4000)
        self.assertTrue(q["3"].get("truncated"))

        self.assertEqual(q["4"]["text"], "请先核对这张图")
        self.assertEqual(q["4"].get("attachments"), ["附件：图片 1 张"])
        self.assertNotIn("body_empty", q["4"])
        self.assertNotIn("/fake/secret", json.dumps(q["4"], ensure_ascii=False))

        self.assertTrue(q["5"].get("body_empty"))
        self.assertEqual(q["5"].get("attachments"), ["附件：文件 1 个"])
        self.assertTrue(q["5"]["text"])
        self.assertNotIn("/fake/secret", json.dumps(q["5"], ensure_ascii=False))

    def test_say_and_steer_write_source_op_and_collect_exposes_it_on_web_turns(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=9,
                    origin={"title": "source_op 对账"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"
        append_history(hpath, "user", "飞书发起的首轮", {"message_id": "om_feishu_1"})
        append_history(hpath, "user", "网页补充一条", {"message_id": "web-op-steer-1", "source_op": "op-steer-1"})
        append_history(hpath, "user", "仅靠前缀的旧历史", {"message_id": "web-op-legacy-2"})
        append_history(hpath, "assistant", "首轮回复", {"job_id": 1})
        append_history(hpath, "assistant", "新轮次回复", {"job_id": 2})
        write_job(self.state, "om_feishu_1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="om_feishu_1",
                  status="done", user_text="飞书发起的首轮", model="opus")
        write_job(self.state, "web-op-q9", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-op-q9",
                  status="done", user_text="网页新轮次无历史行", source_op="op-q9", model="opus")

        # 验证 web_ops.say 在 steer 与入队时都会写入结构化 source_op
        running = make_live_job(1, "om_feishu_1", started=True)
        self.jobs[TOPIC] = [running]
        self.web.op("say", 1, "op-steer-live", TOPIC, text="实时补充一句")
        self.assertEqual(self.sync.inbox_once(), 1)
        rec_run = read_job_record(job_path(self.state, "om_feishu_1"))
        self.assertEqual(rec_run.get("last_source_op"), "op-steer-live")
        self.assertIn("op-steer-live", rec_run.get("source_ops") or [])

        # 验证新入队任务也会落盘 source_op 到 history.jsonl 和已有 job 记录
        orig_enqueue = self.app.submission.enqueue_chat_job

        def enqueue_and_persist(ctx, content, chat, message, **fields):
            job = orig_enqueue(ctx, content, chat, message, **fields)
            write_job(self.state, message, topic_id=ctx.topic_id, chat_id=chat, job_id=job.job_id,
                      message_id=message, status="queued", user_text=content, model="opus")
            return job

        self.app.submission = SimpleNamespace(precheck=lambda *a, **k: "", event_context=self.app.event_context,
                                              enqueue_chat_job=enqueue_and_persist)
        self.web.op("say", 2, "op-new-q", TOPIC, text="排到下一轮的新话", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)
        rec_new = read_job_record(job_path(self.state, "web-op-new-q"))
        self.assertEqual(rec_new.get("source_op"), "op-new-q")
        hist_rows = recent_history(hpath, 20)
        new_hist = next(r for r in hist_rows if r.get("message_id") == "web-op-new-q")
        self.assertEqual(new_hist.get("content"), "排到下一轮的新话")

        # 验证 web_collect 仅对网页来源 owner 轮次透出 source_op 与 web-<op_id> message_id，不污染飞书轮次
        _, turns = self._topic_and_turns()
        by_body = {t["body"]: t for t in turns if t["role"] == "owner"}
        self.assertNotIn("source_op", by_body["飞书发起的首轮"])
        self.assertEqual(by_body["网页补充一条"].get("source_op"), "op-steer-1")
        self.assertEqual(by_body["网页补充一条"].get("message_id"), "web-op-steer-1")
        self.assertEqual(by_body["仅靠前缀的旧历史"].get("source_op"), "op-legacy-2")
        self.assertEqual(by_body["仅靠前缀的旧历史"].get("message_id"), "web-op-legacy-2")
        self.assertEqual(by_body["网页新轮次无历史行"].get("source_op"), "op-q9")
        self.assertEqual(by_body["网页新轮次无历史行"].get("message_id"), "web-op-q9")
