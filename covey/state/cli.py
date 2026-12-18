"""``covey state`` (bin/covey_state.py, docs/state-service.md): ``serve`` runs the state service of a state directory
(the command its launcher runs, service/state_host.py); ``status``, ``stop`` and ``start`` are a person's and a deploy's.

Every command names the state directory (``--state-dir``) and takes the lock directory as ``--lock-root``: the services'
COVEY_LOCK_ROOT, an empty one for none (this package reads no environment). Without it, the commands go by the lock
directory the running service wrote down in ``state/service.json``; with neither, the private one under /tmp (place.py).

- ``status``: what the service says of itself, or why it is not running (stopped, damaged, its last exits); ``--json``
  for a script (scripts/deploy_bridge.sh). Exit 0 while it answers, 1 otherwise.
- ``stop``: marks it stopped (``state/stopped.json``: no launcher starts it again) and drains it. Exit 0 once it no
  longer answers.
- ``start``: takes the mark away and, when no service answers, starts this release's in a session of its own. Never
  past a damaged database: docs/state-service.md says what to do. Exit 0 once one answers.

Standard library and covey/state only."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from covey.state import client, place, server

WAIT = 15.0  # Seconds ``stop`` waits for the service to go and ``start`` for one to answer.
ENTRY = Path(__file__).resolve().parents[2] / "bin" / "covey_state.py"


def where(state_dir: Path, lock_root: str | None) -> tuple[Path, str | None]:
    """The socket to ask and the lock directory a start uses (see the module's docstring)."""
    if lock_root is None:
        try:
            known = place.load(place.folder(state_dir) / place.SERVICE) or {}
        except (OSError, ValueError):
            known = {}  # No record of a running service to go by: the private directory, as without a lock directory.
        lock_root = known.get("lock_root") if isinstance(known.get("lock_root"), str) else ""
    root = lock_root or None
    return place.socket_path(root, place.service_key(state_dir)), root


def answering(path: Path) -> bool:
    try:
        client.ping(path)
    except (client.Unreachable, client.Refused):
        return False
    return True


def status(state_dir: Path, lock_root: str | None, as_json: bool) -> int:
    path, root = where(state_dir, lock_root)
    try:
        answer = client.request(path, "status")
    except (client.Unreachable, client.Refused) as exc:
        answer, problem = None, str(exc)
    report = {"running": answer is not None, "socket": str(path), "status": answer}
    if answer is None:
        report.update(problem=problem, **place.marks(state_dir, root))
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if answer else 1
    if answer:
        print(f"状态服务在运行：pid {answer['pid']}，版本 {answer['service_version']}，模式 {answer['mode']}，"
              f"第 {answer['epoch']} 次启动，已运行 {answer['uptime'] / 60:.0f} 分钟")
        print(f"库 {answer['db_bytes'] // 1024} KB，WAL {answer['wal_bytes'] // 1024} KB，连接 {answer['clients']} 个；"
              f"socket {path}")
        return 0
    print(f"状态服务没在运行（socket {path}：{problem}）")
    if report["stopped"]:
        print("- 已用 covey state stop 停用：covey state start 恢复")
    if report["corrupt"]:
        print(f"- 库损坏，不会自动拉起：{report['corrupt']}；处理办法见 docs/state-service.md")
    for item in report["exits"][-3:]:
        when = time.strftime("%m-%d %H:%M:%S", time.localtime(item.get("at") or 0))
        print(f"- {when} 退出码 {item.get('code')}：{item.get('why')}")
    return 1


def stop(state_dir: Path, lock_root: str | None) -> int:
    path, _ = where(state_dir, lock_root)
    folder = place.folder(state_dir)
    folder.mkdir(mode=0o700, exist_ok=True)
    place.save(folder / place.STOPPED, {"at": time.time(), "pid": os.getpid()})
    try:
        client.request(path, "drain", {"by": "covey state stop"})
    except (client.Unreachable, client.Refused) as exc:
        print(f"状态服务没在运行（{exc}）；已标记停用，covey state start 恢复")
        return 0
    deadline = time.monotonic() + WAIT
    while answering(path) and time.monotonic() < deadline:
        time.sleep(0.1)
    if answering(path):
        print(f"已标记停用，但 {WAIT:.0f} 秒后状态服务还在应答")
        return 1
    print("状态服务已停下并标记停用；covey state start 恢复")
    return 0


def start(state_dir: Path, lock_root: str | None) -> int:
    path, root = where(state_dir, lock_root)
    folder = place.folder(state_dir)
    corrupt = place.marks(state_dir, root)["corrupt"]
    if corrupt:
        print(f"状态服务的库损坏过，不拉起：{corrupt}；处理办法见 docs/state-service.md")
        return 1
    with contextlib.suppress(FileNotFoundError):
        os.unlink(folder / place.STOPPED)
    if answering(path):
        print(f"状态服务已在运行（socket {path}）")
        return 0
    folder.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(folder / place.LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child = subprocess.Popen([sys.executable, "-B", str(ENTRY), "serve", "--state-dir", str(state_dir),
                                  "--lock-root", root or ""], stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                                 start_new_session=True, cwd="/")
    finally:
        os.close(fd)
    threading.Thread(target=child.wait, daemon=True, name="state-reaper").start()  # No zombie while this waits.
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if answering(path):
            print(f"状态服务已拉起：pid {child.pid}，socket {path}")
            return 0
        if child.poll() not in (None, 0):
            break  # 0 is another service taking the single instance first: it answers soon.
        time.sleep(0.1)
    print(f"状态服务没拉起来（退出码 {child.poll()}）：看 {folder / place.LOG}")
    return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="covey_state.py", description="状态服务（docs/state-service.md）")
    parser.add_argument("command", choices=("serve", "status", "stop", "start"))
    parser.add_argument("--state-dir", type=Path, required=True, help="状态目录")
    parser.add_argument("--lock-root", help="服务的锁目录（COVEY_LOCK_ROOT 的值，空串表示没有）；不给时用运行中的服务记下的")
    parser.add_argument("--json", action="store_true", help="status 打一个 JSON 对象")
    args = parser.parse_args(argv)
    state_dir = args.state_dir.expanduser().resolve()
    if args.command == "serve":
        return server.serve(state_dir, args.lock_root or None)
    if args.command == "status":
        return status(state_dir, args.lock_root, args.json)
    return stop(state_dir, args.lock_root) if args.command == "stop" else start(state_dir, args.lock_root)


if __name__ == "__main__":
    sys.exit(main())
