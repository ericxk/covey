"""``covey bg``: start, list, stop and watch local 长命令 from inside a topic turn.

Run as ``bin/covey_bg.py`` through ``<数据根>/bin/covey`` (core/home.py SHIM_TEXT). Exposes only ``--label``,
``--log`` and ``--all`` — no internal handshake flags, no new environment variables, and no checkpoint fields.
All model-side writes stay inside ``$COVEY_TASK_DIR/bg/<id>/`` so every Harness (including Codex ``workspace-write``)
uses the exact same path. Standard library and core only.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from covey.core import bg, env as cenv, private_home, topic_wake
from covey.core.process import process_identity
from covey.core.run_dir import HANDOFF
from covey.core.state import ensure_private_dir, read_object
from covey.core.task_processes import TASK_DIR_ENV, short_command
from covey.core.topics import load_topic

BASH_PATH = "/bin/bash"
REFUSED = 3
TAIL_LINES = 20
TAIL_MAX_BYTES = 64 * 1024

# Bash wrapper run in the detached grandchild (its own session and PGID): save the inherited log fd on fd 3 and
# point the wrapper's own stdout/stderr at /dev/null so bash ``set -m`` job-control notifications (``[1]+  Exit N ...``)
# never pollute ``out.log``; ``set -m`` places the target command in its own process group ($!) with stdout/stderr
# restored to fd 3 (and fd 3 closed), writes that pgid, waits for completion even if the command group receives
# SIGKILL, and atomically replaces ``exit.json`` before exiting.
WRAPPER_SCRIPT = (
    "exec 3>&1 >/dev/null 2>&1\n"
    "set -m\n"
    "dir=$1\n"
    "shift\n"
    "\"$@\" 1>&3 2>&3 3>&- &\n"
    "child=$!\n"
    "exec 3>&-\n"
    "printf '%s\\n' \"$child\" > \"$dir/.pgid.tmp.$$\" && mv -f \"$dir/.pgid.tmp.$$\" \"$dir/pgid\"\n"
    "wait \"$child\"\n"
    "rc=$?\n"
    "now=$(date +%s || echo 0)\n"
    "printf '{\"rc\":%d,\"ended_at\":%s}\\n' \"$rc\" \"$now\" > \"$dir/.exit.tmp.$$\" "
    "&& mv -f \"$dir/.exit.tmp.$$\" \"$dir/exit.json\"\n"
    "exit 0\n"
)


@dataclass(frozen=True)
class TurnContext:
    """Verified turn context resolved from ``COVEY_TASK_DIR`` and ``handoff.json``."""

    state_dir: Path
    task_dir: Path
    topic_id: str
    chat_id: str


def build_parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="covey_bg.py",
        description="covey bg：在本机起、看、停或盯住话题的长命令（结束时由 Covey 自动叫醒话题）",
    )
    subs = top.add_subparsers(dest="op", required=True)

    start = subs.add_parser("start", help="在后台启动一条长命令（-- 后面是命令和参数）")
    start.add_argument("--label", default="", help="给这条长命令起个短名字")
    start.add_argument("--log", default="", help="日志输出路径（默认写在本轮运行目录 out.log）")
    start.add_argument("command", nargs=argparse.REMAINDER, help="-- 命令 参数…")

    subs.add_parser("list", help="列出当前话题的长命令及日志活跃状态")

    stop = subs.add_parser("stop", help="停掉当前话题的指定长命令，或用 --all 停掉全部可停长命令")
    stop.add_argument("target", nargs="?", default="", help="要停掉的长命令编号（如 bg-3f9a2c）")
    stop.add_argument("--all", action="store_true", help="停掉当前话题所有可停的长命令")

    watch = subs.add_parser("watch", help="登记盯住一个已在跑的外部本机进程（无外壳、不提供停掉信号）")
    watch.add_argument("pid", type=int, help="要盯住的本机进程 PID")
    watch.add_argument("--label", default="", help="给这条外部进程起个短名字")
    return top


def resolve_turn(environ=None) -> tuple[TurnContext | None, str]:
    """Resolve and authorize the calling Covey turn from existing turn environment variables."""
    task_raw = str(cenv.get(TASK_DIR_ENV, "", environ) or "").strip()
    if not task_raw:
        return None, "不在 Covey 话题的一轮里（缺少 COVEY_TASK_DIR），无法使用 covey bg。"
    task_dir = Path(task_raw).absolute()
    if not task_dir.is_dir():
        return None, f"当前轮次运行目录不存在（{task_dir}），无法使用 covey bg。"

    handoff = read_object(task_dir / HANDOFF)
    raw_job = handoff.get("job") if isinstance(handoff, dict) else None
    fields = raw_job.get("fields") if isinstance(raw_job, dict) and isinstance(raw_job.get("fields"), dict) else {}
    extras = raw_job.get("extras") if isinstance(raw_job, dict) and isinstance(raw_job.get("extras"), dict) else {}
    job_record = {**fields, **extras} if (fields or extras) else None

    state_raw = str(cenv.get("COVEY_STATE", "", environ) or "").strip()
    if state_raw:
        state_dir = Path(state_raw)
    elif task_dir.parent.name == "runs":
        state_dir = task_dir.parents[1]
    else:
        return None, "找不到状态目录（缺少 COVEY_STATE），无法核验话题权限。"

    topic_id = str(fields.get("topic_id") or "")
    if not topic_id:
        topic_id = str(cenv.get("COVEY_TOPIC", "", environ) or "").strip()

    chat_id = str(fields.get("chat_id") or "")
    if not chat_id and topic_id:
        try:
            chat_id = str(load_topic(state_dir, topic_id).get("chat_id") or "")
        except (OSError, ValueError):
            chat_id = ""

    refusal = topic_wake.bg_refusal(state_dir, topic_id, chat_id, job_record=job_record)
    if refusal:
        return None, refusal
    return TurnContext(state_dir=state_dir, task_dir=task_dir, topic_id=topic_id, chat_id=chat_id), ""


def _read_all_fd(fd: int) -> bytes:
    chunks: list[bytes] = []
    try:
        while True:
            part = os.read(fd, 4096)
            if not part:
                break
            chunks.append(part)
    finally:
        os.close(fd)
    return b"".join(chunks)


def _close_extra_fds(keep_fd: int) -> None:
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        if keep_fd > 3:
            os.closerange(3, keep_fd)
        os.closerange(keep_fd + 1, 4096)
        return
    for name in names:
        if not name.isdigit():
            continue
        fd = int(name)
        if fd > 2 and fd != keep_fd:
            with contextlib.suppress(OSError):
                os.close(fd)


def _child_env(environ=None) -> dict[str, str]:
    """Copy the current environment, preserving COVEY_TASK_DIR and restoring real HOME only for agy sandbox homes."""
    env = dict(os.environ if environ is None else environ)
    current_home = env.get("HOME", "")
    if current_home and private_home.is_sandbox_home(current_home):
        env["HOME"] = str(private_home.real_home(current_home))
    return env


def spawn_detached(bg_dir: Path, log_path: Path, argv: list[str], cwd: Path, environ=None) -> dict:
    """Double-fork + setsid + fd cleanup + exec bash wrapper. Returns the grandchild's process identity dict."""
    ensure_private_dir(bg_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    child_env = _child_env(environ)
    pid_r, pid_w = os.pipe2(os.O_CLOEXEC)
    exec_r, exec_w = os.pipe2(os.O_CLOEXEC)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        mid_pid = os.fork()
    except BaseException:
        for fd in (pid_r, pid_w, exec_r, exec_w, log_fd):
            with contextlib.suppress(OSError):
                os.close(fd)
        raise

    if mid_pid == 0:
        os.close(pid_r)
        os.close(exec_r)
        try:
            grand = os.fork()
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.write(exec_w, f"fork: {exc}".encode("utf-8"))
            os._exit(1)
        if grand > 0:
            os._exit(0)
        try:
            os.setsid()
            os.chdir(str(cwd))
            ident = process_identity(os.getpid())
            if ident is None:
                raise RuntimeError("cannot read grandchild process identity")
            os.write(pid_w, json.dumps(ident).encode("utf-8"))
            os.close(pid_w)
            devnull = os.open(os.devnull, os.O_RDONLY)
            os.dup2(devnull, 0)
            os.dup2(log_fd, 1)
            os.dup2(log_fd, 2)
            if devnull > 2:
                os.close(devnull)
            if log_fd > 2:
                os.close(log_fd)
            fcntl.fcntl(exec_w, fcntl.F_SETFD, fcntl.FD_CLOEXEC)
            _close_extra_fds(exec_w)
            os.execve(BASH_PATH, [BASH_PATH, "-c", WRAPPER_SCRIPT, "covey-bg", str(bg_dir), *argv], child_env)
        except BaseException as exc:  # noqa: BLE001 - child before exec must report over exec_w and _exit
            with contextlib.suppress(OSError):
                os.write(exec_w, f"{type(exc).__name__}: {exc}".encode("utf-8"))
            os._exit(127)

    os.close(pid_w)
    os.close(exec_w)
    os.close(log_fd)
    os.waitpid(mid_pid, 0)
    pid_raw = _read_all_fd(pid_r)
    exec_raw = _read_all_fd(exec_r)
    if exec_raw:
        raise RuntimeError(exec_raw.decode("utf-8", "replace"))
    ident = json.loads(pid_raw.decode("utf-8"))
    if not isinstance(ident, dict) or not isinstance(ident.get("pid"), int):
        raise RuntimeError("missing grandchild process identity")
    return ident


def _tail_log(path: Path, limit: int = TAIL_LINES) -> tuple[list[str], bool]:
    """Read up to the last ``limit`` lines from the tail of ``path`` (bounded by ``TAIL_MAX_BYTES``)."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            truncated = size > TAIL_MAX_BYTES
            if truncated:
                handle.seek(-TAIL_MAX_BYTES, os.SEEK_END)
            else:
                handle.seek(0)
            data = handle.read(TAIL_MAX_BYTES)
    except OSError:
        return [], False
    lines = data.decode("utf-8", "replace").splitlines()
    if truncated and lines:
        lines = lines[1:]  # Drop partial leading line after byte-seeking into the middle.
    if len(lines) > limit:
        return lines[-limit:], True
    return lines, truncated


def _merged_items(turn: TurnContext) -> tuple[list[bg.BgCommand], dict[str, bg.StopMark]]:
    """Merge Bridge's ``<state>/bg/<topic>.json`` and this turn's ``$COVEY_TASK_DIR/bg/``."""
    topic_record = bg.read_topic_record(turn.state_dir, turn.topic_id)
    turn_snap = bg.scan_turn_bg(turn.task_dir)
    by_id: dict[str, bg.BgCommand] = {item.id: item for item in topic_record.items}
    for item in turn_snap.started:
        by_id[item.id] = item
    seen_set = set(turn_snap.seen_ids)
    stops = {mark.id: mark for mark in turn_snap.stop_marks}
    merged: list[bg.BgCommand] = []
    for item in sorted(by_id.values(), key=lambda entry: entry.started_at):
        cur = bg.refresh_item(item)
        if cur.id in seen_set and not cur.seen:
            cur = dataclasses.replace(cur, seen=True)
        mark = stops.get(cur.id)
        if mark is not None and mark.stopped and not cur.stopped:
            cur = dataclasses.replace(cur, state=bg.STATE_STOPPED, end_reason=bg.END_STOPPED, stopped=True)
        merged.append(cur)
    return merged, stops


def _isolated_pid_namespace() -> bool:
    """Whether this process runs inside a child PID namespace whose PID differs from ``/proc/self`` (e.g. bwrap)."""
    try:
        proc_pid = os.readlink("/proc/self")
    except OSError:
        return False
    return proc_pid.isdigit() and int(proc_pid) != os.getpid()


def cmd_start(args, turn: TurnContext) -> int:
    if _isolated_pid_namespace():
        print("[covey bg] 当前命令运行在独立 PID 命名空间沙箱中（如 Codex workspace-write / bwrap 隔离环境）："
              "命令退出时内核会连带结束后台子进程，宿主机也无法按沙箱内 PID 追踪。"
              "请改用宿主机 PID 命名空间（如 Codex 的 danger-full-access），或改用条件回看（revisit.check）。",
              file=sys.stderr)
        return REFUSED
    argv = list(args.command or [])
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        print("[covey bg] 请在 -- 后面提供要执行的命令，例如：covey bg start --label eval-1 -- python3 run.py",
              file=sys.stderr)
        return 2
    bg_id = bg.new_id(turn.task_dir)
    bg_dir = bg.run_bg_dir(turn.task_dir, bg_id)
    cwd = Path.cwd().absolute()
    log_path = Path(os.path.abspath(os.path.expanduser(args.log))) if args.log else (bg_dir / bg.DEFAULT_LOG).absolute()
    label = str(args.label or "").strip()

    try:
        ident = spawn_detached(bg_dir, log_path, argv, cwd)
    except (OSError, RuntimeError) as exc:
        print(f"[covey bg] 启动长命令出错：{exc}", file=sys.stderr)
        return 1

    item = bg.BgCommand(
        id=bg_id,
        kind=bg.KIND_MANAGED,
        label=label,
        command=tuple(argv),
        command_text=short_command(argv),
        cwd=str(cwd),
        log_path=str(log_path),
        task_dir=str(turn.task_dir),
        pid=int(ident["pid"]),
        start_ticks=str(ident["start_ticks"]),
        boot_id=str(ident["boot_id"]),
        pgid=bg.read_pgid(bg_dir),
        started_at=time.time(),
    )
    bg.write_bg_meta(bg_dir, item)

    deadline = time.monotonic() + bg.FAST_FAIL_SECONDS
    while True:
        if item.pgid <= 0:
            pgid = bg.read_pgid(bg_dir)
            if pgid > 0:
                item = dataclasses.replace(item, pgid=pgid)
                bg.write_bg_meta(bg_dir, item)
        alive, _ = bg.probe_identity(item)
        if not alive:
            exit_read = bg.read_exit_steady(bg_dir)
            state, end_reason, rc, ended_at = bg.classify_exit(bg.KIND_MANAGED, exit_read)
            item = dataclasses.replace(item, state=state, end_reason=end_reason, rc=rc, ended_at=ended_at, seen=True)
            bg.write_bg_meta(bg_dir, item)
            bg.write_seen_mark(turn.task_dir, item.id, rc=rc)
            tag = f"（{label}）" if label else ""
            print(f"{item.id}{tag} 在启动后 3 秒内已结束：{bg.describe_end(state, end_reason, rc)}；日志 {log_path}")
            tail, truncated = _tail_log(log_path, TAIL_LINES)
            if tail:
                if truncated:
                    print(f"（日志更早内容已略，仅显示最后 {TAIL_LINES} 行）")
                print("\n".join(tail))
            else:
                print("（日志为空）")
            return rc if isinstance(rc, int) and 0 <= rc < 256 else 1
        left = deadline - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(0.05, left))

    if item.pgid <= 0:
        pgid = bg.read_pgid(bg_dir)
        if pgid > 0:
            item = dataclasses.replace(item, pgid=pgid)
            bg.write_bg_meta(bg_dir, item)
    tag = f"（{label}）" if label else ""
    print(f"已在后台跑 {item.id}{tag}，日志 {item.log_path}；结束时 Covey 会叫醒这个话题，不用写 revisit，这一轮交代完就结束。")
    return 0


def cmd_list(turn: TurnContext) -> int:
    items, stops = _merged_items(turn)
    if not items:
        print("当前话题没有长命令。")
        return 0
    now = time.time()
    for item in items:
        tag = f"「{item.label}」" if item.label else ""
        kind_note = "（外部进程）" if item.kind == bg.KIND_WATCH else ""
        mark = stops.get(item.id)
        if mark is not None and mark.pending_bridge and not mark.stopped:
            status = "已请求停掉（轮尾由 Bridge 代停）"
        else:
            status = bg.describe_end(item.state, item.end_reason, item.rc)
        elapsed = bg.format_age(max(0.0, now - item.started_at))
        parts = [f"{item.id}{tag}{kind_note}", status, f"PID {item.pid}",
                 f"起于 {elapsed}" if elapsed != "刚刚" else "刚刚启动"]
        if item.command_text:
            parts.append(f"命令 {item.command_text}")
        if item.log_path:
            act = bg.log_activity(item.log_path, now=now)
            parts.append(f"日志 {item.log_path}（{bg.format_log_activity(act)}）")
        print(" | ".join(parts))
    return 0


def _stop_one(turn: TurnContext, item: bg.BgCommand) -> tuple[bool, str]:
    """Stop one command belonging to ``turn``; returns ``(ok, message)``."""
    tag = f"「{item.label}」" if item.label else ""
    if item.kind == bg.KIND_WATCH:
        return False, f"{item.id}{tag} 是外部进程（watch），不提供停掉信号。"

    check = bg.verify_stop_target(item)
    if check.already_exited:
        bg.write_stop_mark(turn.task_dir, item.id, stopped=True, pending_bridge=False, note=check.reason)
        return True, f"{item.id}{tag} 已经结束了，已标记不再叫醒。"
    if check.permission_denied:
        bg.write_stop_mark(turn.task_dir, item.id, stopped=False, pending_bridge=True, note=check.reason)
        return True, f"已记录请求停掉 {item.id}{tag}（当前沙箱无法直接向跨轮进程发信号，将在本轮结束时由 Bridge 代停）。"
    if not check.ok:
        return False, f"拒绝停掉 {item.id}{tag}：{check.reason}"

    outcome = bg.stop_process_group(check.pgid, session_id=item.pid, grace=bg.STOP_GRACE)
    if outcome.permission_denied:
        bg.write_stop_mark(turn.task_dir, item.id, stopped=False, pending_bridge=True, note="沙箱权限限制无法发信号")
        return True, f"已记录请求停掉 {item.id}{tag}（当前沙箱无法直接向跨轮进程发信号，将在本轮结束时由 Bridge 代停）。"
    if outcome.stopped:
        bg.write_stop_mark(turn.task_dir, item.id, stopped=True, pending_bridge=False)
        if item.task_dir == str(turn.task_dir):
            bg_dir = bg.run_bg_dir(turn.task_dir, item.id)
            exit_read = bg.read_exit_steady(bg_dir)
            rc = exit_read.info.rc if exit_read.status == bg.READ_OK and exit_read.info is not None else item.rc
            ended = exit_read.info.ended_at if exit_read.status == bg.READ_OK and exit_read.info is not None else time.time()
            updated = dataclasses.replace(item, state=bg.STATE_STOPPED, end_reason=bg.END_STOPPED,
                                          rc=rc, ended_at=ended, stopped=True)
            bg.write_bg_meta(bg_dir, updated)
        force_note = "（已强制结束）" if outcome.forced else ""
        return True, f"已停掉 {item.id}{tag}{force_note}。"
    bg.write_stop_mark(turn.task_dir, item.id, stopped=False, pending_bridge=True,
                       note=outcome.error or "进程组未在超时内退出")
    return False, f"停掉 {item.id}{tag} 未确认退出，已记入请求由轮尾 Bridge 复核。"


def cmd_stop(args, turn: TurnContext) -> int:
    if args.all and args.target:
        print("[covey bg] stop 不能同时指定编号和 --all。", file=sys.stderr)
        return 2
    if not args.all and not args.target:
        print("[covey bg] 请指定要停掉的长命令编号，或传 --all。", file=sys.stderr)
        return 2

    items, _ = _merged_items(turn)
    if args.all:
        targets = [item for item in items if item.state == bg.STATE_RUNNING and item.kind == bg.KIND_MANAGED]
        skipped_watch = [item for item in items if item.state == bg.STATE_RUNNING and item.kind == bg.KIND_WATCH]
        if not targets:
            if skipped_watch:
                print(f"当前没有可停掉的长命令（另有 {len(skipped_watch)} 条外部 watch 进程不提供停掉信号）。")
            else:
                print("当前话题没有正在跑的长命令。")
            return 0
        exit_code = 0
        for item in targets:
            ok, msg = _stop_one(turn, item)
            print(msg, file=sys.stdout if ok else sys.stderr)
            if not ok:
                exit_code = 1
        if skipped_watch:
            print(f"另有 {len(skipped_watch)} 条外部 watch 进程未发信号。")
        return exit_code

    by_id = {item.id: item for item in items}
    target = by_id.get(args.target)
    if target is None:
        print(f"[covey bg] 当前话题找不到长命令 {args.target}。", file=sys.stderr)
        return 1
    ok, msg = _stop_one(turn, target)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else REFUSED


def cmd_watch(args, turn: TurnContext) -> int:
    if _isolated_pid_namespace():
        print("[covey bg] 当前命令运行在独立 PID 命名空间沙箱中，沙箱内 PID 与宿主机不一致，无法登记外部进程。",
              file=sys.stderr)
        return REFUSED
    pid = int(args.pid)
    if pid <= 0 or pid == os.getpid():
        print(f"[covey bg] 无效的目标 PID：{pid}", file=sys.stderr)
        return 2
    ident = process_identity(pid)
    if ident is None:
        print(f"[covey bg] 找不到可盯住的本机进程 PID {pid}（可能已结束、已僵尸或不是当前用户的进程）。", file=sys.stderr)
        return 1
    try:
        raw_cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
        argv = [part.decode("utf-8", "replace") for part in raw_cmd.split(b"\0") if part]
    except OSError:
        argv = []
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = ""

    bg_id = bg.new_id(turn.task_dir)
    bg_dir = bg.run_bg_dir(turn.task_dir, bg_id)
    label = str(args.label or "").strip()
    item = bg.BgCommand(
        id=bg_id,
        kind=bg.KIND_WATCH,
        label=label,
        command=tuple(argv),
        command_text=short_command(argv) if argv else f"pid:{pid}",
        cwd=cwd,
        log_path="",
        task_dir=str(turn.task_dir),
        pid=int(ident["pid"]),
        start_ticks=str(ident["start_ticks"]),
        boot_id=str(ident["boot_id"]),
        pgid=0,
        started_at=time.time(),
    )
    bg.write_bg_meta(bg_dir, item)
    tag = f"（{label}）" if label else ""
    print(f"已登记盯住外部进程 {item.id}{tag}（PID {pid}，无外壳、不提供停掉信号）；进程结束时 Covey 会叫醒这个话题，不用写 revisit。")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    turn, refusal = resolve_turn()
    if turn is None:
        print(f"[covey bg] {refusal}", file=sys.stderr)
        return REFUSED
    if args.op == "start":
        return cmd_start(args, turn)
    if args.op == "list":
        return cmd_list(turn)
    if args.op == "stop":
        return cmd_stop(args, turn)
    if args.op == "watch":
        return cmd_watch(args, turn)
    return 2


if __name__ == "__main__":
    sys.exit(main())
