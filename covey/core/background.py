"""The work a task runner finishes before it exits (app/turns/runner.py BACKGROUND waits for these threads by
name): a thread under another name dies with the runner, which left a card streaming ([生成中...] in the
chat list) or an upload cut off."""
import threading

UPLOAD = "artifact-upload"  # A task's artifacts going up to Drive (app/artifacts.py); waited for longest.
CARD_UPDATES = "card-updates"  # Card writes off the event thread: CoalescedUpdates, receipts, repaints.
CARD_CLOSE = "card-close"  # The streaming reply's close (app/turns/turn_delivery.py close_streaming_reply_async).
WARMUP = "sdk-warmup"  # The SDK client built and warmed (feishu/sdk.py warm_sdk); a task runner waits for it too.
RECORDS = "records-warmup"  # The job and question stores caught up (app/turns/runner.py warm_records); not waited for.
# A relay that goes after the topic is freed, waited for then, as the uploads are: a 做完了 waiting for the others of its chat to
# go out with them (app/butler/relay_send.py send_merged), a stopped turn's (app/butler/butler_relay.py _stopped).
RELAY = "relay-merge"
# A turn's reply looked at (core/fact_check.py settle): what it found goes on the job's record, waited for a short while
# after the topic is freed.
FACT_CHECK = "fact-check"
# A working turn's reply looked at before it goes out (core/fact_check.py send_back), waited for by the turn itself and
# by no task runner: what it finds counts only until the reply goes.
FACT_SEND_BACK = "fact-send-back"
# The Bridge's own, with the 本机实时通道 on (app/turns/live.py); not task runners' work, none waited for: the copy of the files the web
# page and the boards read, looked at behind them (core/file_cache.py).
FILE_CACHE = "file-cache"


def start(kind, target, *args):
    """``target(*args)`` on a daemon thread named ``kind``, started; the thread. Raises what
    Thread.start raises (RuntimeError when no thread can be had)."""
    thread = threading.Thread(target=target, args=args, daemon=True, name=kind)
    thread.start()
    return thread
