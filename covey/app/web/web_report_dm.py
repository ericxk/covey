"""网页战报图一键发到飞书私聊 (data contract v104 ``usage_report_dm``, docs/web.md): the usage report the page drew (the same
templates as /report, app/panels/usage_report.py) comes as one PNG through the page's chunked uploads and goes to the owner's
private chat with the bot on Feishu, so he forwards it from there.

- ``picture`` checks the payload once: ``files`` alone, exactly one image/png the page's server says is at most PNG_BYTES.
- ``send`` sends it to ``Runtime.access.feishu_owner_chat()`` and nowhere else: never a group, never as 代发, whatever chat the
  operation runs in. Without Feishu, or before the Bridge knows that chat, nothing is taken from the page. The picture is taken
  into a folder of its own under ``<state>/usage-report/outgoing/``, sent only when its head is a PNG's with a width and a height,
  under the Feishu idempotency key of its op_id, and the folder is removed in ``finally`` whether it went or not; one a process
  that stopped halfway left behind goes with the next send, past OUTGOING_STALE.
"""
from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

from covey.app.panels import usage_report
from covey.app.web import web_files

# web/shared/api.interface.ts USAGE_REPORT_PNG_MAX_BYTES: half of a say's file cap (web_files.MAX_BYTES), so one click never
# takes tens of megabytes from the page; the page draws the 1200 × 1640 poster of app/panels/usage_report.py.
PNG_BYTES = 10 * 1024 * 1024
PNG_MIME = "image/png"
OUTGOING, OUTGOING_STALE = "outgoing", 3600
SENT_NAME = "usage-report.png"


def picture(payload) -> dict:
    """The page's ``usage_report_dm`` payload checked: ``files`` alone, exactly one, image/png, and the ``size`` the page's server
    put on it at most PNG_BYTES. Its web_files.listed entry (id, name, mime); ValueError says what is wrong."""
    if set(payload) != {"files"}:
        raise ValueError("发战报图只带 files 一项")
    files = payload["files"]
    if not isinstance(files, list) or len(files) != 1:
        raise ValueError("一次只发一张战报图")
    [listed] = web_files.listed(files)
    if listed["mime"] != PNG_MIME:
        raise ValueError("战报图要是 PNG")
    size = files[0].get("size")
    if size is not None and (not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= PNG_BYTES):
        raise ValueError(f"战报图不能超过 {PNG_BYTES // 1024 // 1024} MB")
    return listed


def sweep(outgoing, log) -> None:
    """The folders under ``outgoing`` older than OUTGOING_STALE (a send whose process stopped halfway) removed; one that cannot be
    is logged."""
    if not outgoing.is_dir():
        return
    cutoff = time.time() - OUTGOING_STALE
    for old in outgoing.iterdir():
        try:
            if old.stat().st_mtime < cutoff:
                shutil.rmtree(old)
        except OSError as exc:
            log(f"usage report outgoing folder not swept ({type(exc).__name__})")


def send(env, fetch, op_id, listed) -> str:
    """``listed`` (``picture``) taken from the page with ``fetch`` (app/web/web_push_client.py Client.request) and sent to the owner's
    private chat with the bot on Feishu under the key of ``op_id``; its message id. ValueError says why it was not: no Feishu,
    that chat not known yet, no upload channel, the file (gone, over PNG_BYTES, not a PNG), or Feishu gave no message id."""
    access = env.runtime.access
    if not access.channel_enabled("feishu"):
        raise ValueError("这个 Covey 没接飞书，发不了")
    chat = access.feishu_owner_chat()
    if not chat:
        raise ValueError("还不知道你和机器人的飞书私聊，先在飞书里给机器人发一句话")
    if fetch is None:
        raise ValueError("网页附件通道还没准备好，稍后再点")
    outgoing = usage_report.folder(env.state_dir) / OUTGOING
    sweep(outgoing, env.runtime.log)
    outgoing.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="web-", dir=outgoing))
    try:
        [saved] = web_files.fetch(fetch, stage, [listed], max_bytes=PNG_BYTES)
        # lark-cli takes the picture by its name in the folder it runs in: a plain one, whatever the page called it.
        png = Path(saved.path).rename(stage / SENT_NAME)
        width, height = usage_report.png_size(png)
        if not width or not height:
            raise ValueError("战报图不是 PNG，没发")
        sent = env.messenger.send_image(env.profile, chat, png, f"usage-report-web-{op_id}", voice=env.voice)
    finally:
        try:
            shutil.rmtree(stage)
        except OSError as exc:
            env.runtime.log(f"usage report outgoing folder not removed ({type(exc).__name__})")
    if not sent:
        raise ValueError("战报图没发到飞书：飞书没回消息编号。私聊里要是已经有这张图，就不用再发")
    return sent
