#!/bin/bash
# Deploy Covey from a git checkout, following docs/deploy.md#部署新版本 steps 1-4.
# Prints one JSON line on stdout (exit 0: ok, 1: a check failed, 2: bad arguments, 3: another deploy is running);
# command logs go to the run dir.
#
#   deploy_bridge.sh --workdir DIR --profile NAME [--app-id ID] [--state-dir DIR] [--harness-config FILE]
#                    [--check-only] [--repo CHECKOUT] [--commit REV] [--run-dir DIR] [--allow-command-change]
#                    [--ext-repo CHECKOUT [--ext-commit REV]]... [--allow-core-mismatch] [--allow-rollback]
#                    [--allow-extension-checks] [--allow-dropped-config] [--restart-gate DIR] [-- BRIDGE_OPTION ...]
#
# Names as in docs/operations.md: COVEY_DATA_HOME (required), APP_ID and STATE_DIR when --app-id and
# --state-dir are absent (STATE_DIR defaults to $COVEY_DATA_HOME/harness-$APP_ID), the service root from
# bin/covey_paths.py service-root, --harness-config defaults to $COVEY_DATA_HOME/harnesses.json.
# The options after -- go to bootstrap as they are (e.g. --sandbox workspace-write). The run dir defaults to
# $TMPDIR/bridge-deploy-<time>; its tmp/ becomes TMPDIR. HTTPS_PROXY is unset (a task shell inherits the Manager's).
#
# One deploy at a time: a deploy (not --check-only) takes the lock <service root>/deploy.lock (flock, released when
# this process exits, also on a crash) before its pre-checks and keeps it to the end. The lock file says who holds it
# (pid, host, commit, release, start, run dir, task). When another deploy holds it, the script exits 3 at once with
# "deploy_running" (that holder) and touches nothing: wait and run it again, each try a short command (that is the
# queue). --check-only takes no lock; it reports "pre.deploy_running" (the holder or null) and is not blocked by it.
# Pre-checks (abort on any): the records were read (no status.records_unread: in DB mode the 状态服务 answered),
# status.restart_blockers empty, no launch form creating_worktree, no 代答 batch with
# status sending, the manifest's environment == runtime_environment() (names and values), neither of them nor the
# manifest of another running service in the service root keeping a permission variable the backends no longer
# read with a value that restricted them (core/ignored_env.py loosened: LARK_BRIDGE_CODEX_SANDBOX other than
# danger-full-access, LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS off; the services covey_doctor --runtime-only fails on), and
# the Bridge command bootstrap would register == the manifest's (python, arguments; --allow-command-change lets
# it differ), and no rollback: the live release's commits (the manifest's entry script under
# $COVEY_DATA_HOME/releases/<id>/, its RELEASE_MANIFEST or the id) must be ancestors of --commit (and of each
# --ext-commit, in order, when the live release has as many extensions); "pre.rollback" says which is not, or which
# the checkout does not have (fetch it); --allow-rollback lets it go back on purpose. A live service not run from a
# release under releases/ is not compared ("pre.live_release" is null).
# And no configuration the upgrade would drop (core/dropped_config.py, T786): "pre.dropped_config" lists what this
# deployment set up (an option, a Harness, a gateway, a variable) that the checkout's release reads no more and the live
# release still did (its own list, run from releases/<live>/, lacks it); --allow-dropped-config lets it go once the deployer
# has read it. What both list is only counted ("pre.dropped_config_known"); a live release without the list adds nothing.
# And no archived job record the release would not find (按月归档, core/job_archive.py): "pre.archive" says how many are in
# <state>/jobs/archive/ when --commit has no job_archive.py of their FORMAT; run covey_maintenance.py --unarchive first.
# And no release that would write the job records behind the 状态服务 (docs/state-service.md): "pre.state_mode" when
# <state>/state/mode.json says the records are its database's and --commit's covey/state/version.py has CLIENT_PROTO below 2.
# --check-only stops there. Then: git archive REV into releases/<sha>, write its .pyc files (below), bootstrap from it.
# --restart-gate DIR lets another step run beside the deploy and hold the restart until it is safe (an installer updating
# the web page, whose database migrations come before the new Bridge): once the pre-checks passed and the release is
# complete, the script writes DIR/ready ({"release_id", "release"}), and right before bootstrap restarts the service it
# waits for DIR/restart, up to GATE_SECONDS; "restart_gate" says how long it waited and whether it gave up waiting.
# Precompiling: the service runs every Python process with -B, so a release without __pycache__ is compiled from source
# again at each process start. Before bootstrap, scripts/precompile_release.py runs under the python3 bootstrap
# registers (the one the pre-check compared with the manifest), also for a release that already exists. A compile
# failure is only a warning (result "precompile"), never a failed deploy; compiled files are skipped the next time.
# Extensions (docs/deploy.md 核心和扩展分开检出): each --ext-repo (repeatable; --ext-commit pairs with it in order, default
# HEAD) is an extension checkout laid out as scripts/export_extension.py writes it. The release is then assembled by
# scripts/assemble_release.py (core at --commit + the extensions, the shape of the old single repository) and its id
# is <core 8>-<extension 8>[-<extension 8>...] instead of <sha>. More pre-checks: the checkouts and commits exist; the
# core.lock of an extension names --commit (--allow-core-mismatch lets it differ); the manifest environment and this
# shell have neither COVEY_EXTENSION_PATH nor COVEY_EXTENSIONS (they would override the release's extensions/); and
# the enabled extensions' own checks pass ("pre.extension_checks", notes in "pre.extension_notes"): the release is
# assembled into the run dir's tmp/ (or the existing release used) and `bin/covey_plugins.py deploy-check` run in it
# with --harness-config, so an extension finds what this release would run with (an isolated interpreter whose
# source is not the revision the release pins, say); --allow-extension-checks lets a failing one go. A release whose
# core has no deploy-check (an older one, for a rollback) is not checked (a note says so).
# Personal extensions (covey/service/personal_extensions.py, docs/deploy.md 个人扩展): each git checkout under
# $COVEY_DATA_HOME/extensions/ with a package at HEAD is packed too, after the --ext-repo ones (assemble_release.py
# --personal; RELEASE_MANIFEST "personal" lines, which the rollback check leaves out), its 8 characters added to the release
# id; "personal_extensions" lists them. A checkout another user could change, or one without a commit, stops the deploy
# ("pre.personal_problems"); what is not packed is said in "pre.personal_notes". When the extension check fails for a
# package no --ext-repo has (a personal one, or one the data home still enables), "pre.extension_disable" gives the command
# that turns it off for this deployment (covey_plugins.py disable, the data home's choice), to upgrade without it until it
# is fixed.
# Without --ext-repo and personal extensions nothing changes.
# Said, never stopping: "pre.deprecated_in_use", the compatibility
# code the next release removes, or the last one removed, that this deployment still needs ("<check> <count>[：<what>]",
# the checkout's scripts/compat_report.py --deprecated); "post.owner_todo", what covey_doctor lists for this service to do
# by hand (its "todo").
# Post-checks: a new `bridge started … release=<id>` line, two `ready event_key=` after it,
# /proc/<pid>/cmdline runs the new release, covey_doctor --runtime-only exits 0, (reported only) what the
# Feishu app lacks (bin/covey_app_setup.py check),
# status.health.workers.proxy is true (or absent), every task runner alive before the deploy is adopted.
# Reported only: "post.state_service", what bin/covey_state.py status --json says of the 状态服务 after the deploy.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
unset HTTPS_PROXY
exec python3 -I - "$ROOT" "$@" <<'PY'
import argparse, ast, atexit, fcntl, glob, hashlib, json, os, re, shlex, shutil, socket, stat, subprocess, sys, time
from pathlib import Path

result = {"ok": False}


def finish(code=None, **kw):
    result.update(kw)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    sys.exit(code if code is not None else 0 if result["ok"] else 1)


ap = argparse.ArgumentParser(prog="deploy_bridge.sh")
ap.add_argument("--check-only", action="store_true")
ap.add_argument("--repo", default=sys.argv[1])
ap.add_argument("--commit", default="HEAD")
ap.add_argument("--run-dir")
ap.add_argument("--allow-command-change", action="store_true")
ap.add_argument("--ext-repo", action="append", default=[])
ap.add_argument("--ext-commit", action="append", default=[])
ap.add_argument("--allow-core-mismatch", action="store_true")
ap.add_argument("--allow-rollback", action="store_true")
ap.add_argument("--allow-extension-checks", action="store_true")
ap.add_argument("--allow-dropped-config", action="store_true")
ap.add_argument("--restart-gate")
ap.add_argument("--app-id", default=os.environ.get("APP_ID"))
ap.add_argument("--state-dir", default=os.environ.get("STATE_DIR"))
ap.add_argument("--workdir")
ap.add_argument("--profile")
ap.add_argument("--harness-config")
ap.add_argument("bridge_options", nargs="*")
args = ap.parse_args(sys.argv[2:])
if len(args.ext_commit) > len(args.ext_repo):
    finish(2, error="--ext-commit needs a --ext-repo before it")

# COVEY_DATA_HOME, or the old name LARK_BRIDGE_DATA_HOME (core/env.py): either one does.
DATA_HOME = os.environ.get("COVEY_DATA_HOME") or os.environ.get("LARK_BRIDGE_DATA_HOME")
if not DATA_HOME:
    finish(2, error="set COVEY_DATA_HOME (docs/operations.md)")
DATA = Path(DATA_HOME)
missing = [name for name, value in (("--app-id or APP_ID", args.app_id), ("--workdir", args.workdir),
                                    ("--profile", args.profile)) if not value]
if missing:
    finish(2, error=f"missing {', '.join(missing)}")
if not Path(args.workdir).is_dir():
    finish(2, error=f"--workdir {args.workdir} is not a directory")
if not args.run_dir and not os.environ.get("TMPDIR"):
    finish(2, error="set --run-dir or TMPDIR (the run dir holds the logs)")
S = Path(args.state_dir or DATA / f"harness-{args.app_id}")
HARNESS_CONFIG = args.harness_config or str(DATA / "harnesses.json")
run = Path(args.run_dir or Path(os.environ["TMPDIR"]) / f"bridge-deploy-{time.strftime('%Y%m%d-%H%M%S')}").absolute()
run.mkdir(parents=True, exist_ok=True)


def resolve_local_path(code_dir, command, *extra_args):
    """Query ``covey.core.local_paths`` in an isolated interpreter from ``code_dir``; None on pre-M1 releases or error."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from covey.core import local_paths; "
        "sys.exit(local_paths.main(sys.argv[2:]))"
    )
    try:
        done = subprocess.run(["python3", "-B", "-I", "-c", code, str(code_dir), command, *map(str, extra_args)],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    line = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""
    return Path(line) if line else None


_deploy_tmp_candidate = resolve_local_path(sys.argv[1], "deploy-tmp", DATA, run.name)
_deploy_tmp_fallback = run / "tmp"
_deploy_tmp_created = False
deploy_tmp_dir = _deploy_tmp_fallback
if _deploy_tmp_candidate is not None:
    try:
        _existed = _deploy_tmp_candidate.exists()
        _prep_code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from covey.core import local_paths; "
            "local_paths.prepare_local_dir(sys.argv[2], probe_write=False)"
        )
        _prep = subprocess.run(["python3", "-B", "-I", "-c", _prep_code, str(sys.argv[1]), str(_deploy_tmp_candidate)],
                               capture_output=True, text=True, timeout=15)
        if _prep.returncode == 0:
            deploy_tmp_dir = _deploy_tmp_candidate
            _deploy_tmp_created = not _existed
    except (OSError, subprocess.TimeoutExpired):
        deploy_tmp_dir = _deploy_tmp_fallback
if deploy_tmp_dir == _deploy_tmp_fallback:
    _deploy_tmp_fallback.mkdir(parents=True, exist_ok=True, mode=0o700)


def _cleanup_deploy_tmp():
    if not _deploy_tmp_created or deploy_tmp_dir == _deploy_tmp_fallback:
        return
    shutil.rmtree(deploy_tmp_dir, ignore_errors=True)
    if deploy_tmp_dir.parent.parent.name == "deploy-tmp":
        try:
            deploy_tmp_dir.parent.rmdir()
        except OSError:
            pass


atexit.register(_cleanup_deploy_tmp)
os.environ["TMPDIR"] = str(deploy_tmp_dir)
os.environ["TMP"] = str(deploy_tmp_dir)
os.environ["TEMP"] = str(deploy_tmp_dir)
BOOTSTRAP = ["--workdir", args.workdir, "--profile", args.profile, "--app-id", args.app_id, "--state-dir", str(S),
             "--harness-config", HARNESS_CONFIG, *args.bridge_options]
# What bootstrap_harness_bridge.sh registers after the entry script, from the arguments above.
BRIDGE_ARGS = ["--harness", "unified", "--state-dir", str(S), "--workdir", args.workdir, "--profile", args.profile,
               "--app-id", args.app_id, "--sandbox", "danger-full-access",
               "--harness-config", HARNESS_CONFIG, *args.bridge_options]
result.update(run_dir=str(run), state_dir=str(S), bootstrap=BOOTSTRAP)


def sh(cmd, cwd=None, timeout=120, log=None, env=None):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if log:
        (run / log).write_text(f"$ {' '.join(cmd)}\nexit={p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}")
    return p


def json_of(cmd, cwd, what, env=None):
    p = sh(cmd, cwd=cwd, timeout=60, env=env)
    try:
        return json.loads(p.stdout)
    except ValueError:
        finish(error=f"{what} failed (exit {p.returncode}): {(p.stderr or p.stdout).strip()[-300:]}")


def status(code_dir):
    return json_of(["python3", "-B", "bin/covey_service.py", "status", "--state-dir", str(S)], code_dir, "status")


def runners():
    """pid -> job number of live task runners whose --run-dir is under this bot's runs/ (None when its runner.json was
    not read: a prestarted runner before its handoff)."""
    found = {}
    for proc in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            argv = Path(proc).read_bytes().split(b"\0")
        except OSError:
            continue
        argv = [a.decode(errors="replace") for a in argv]
        if not any(a.endswith("/covey_runner.py") for a in argv) or "--run-dir" not in argv:
            continue
        run_dir = Path(argv[argv.index("--run-dir") + 1])
        if run_dir.parent != S / "runs":
            continue
        try:
            job = json.loads((run_dir / "runner.json").read_text()).get("job_id")
        except (OSError, ValueError):
            job = None
        found[int(proc.split("/")[2])] = job
    return found


def runner_jobs(jobs):
    """Job numbers in order, the ones whose runner.json was not read (None) last: sorted() alone raised TypeError
    on a None among numbers, and the post-checks ended there."""
    return sorted(jobs, key=lambda job: (job is None, job if isinstance(job, int) else 0))


def adopted_pids(text):
    """The pids of the task runners the new Bridge's log says it adopted (app/turns/detached.py adopt_runners)."""
    return {int(pid) for pid in re.findall(r"adopted task runner job=#\S+ pid=(\d+)", text)}


def not_adopted(live, text):
    """The live runners of ``live`` (pid -> job number) the new Bridge has not adopted yet. One without a job number (a
    prestarted runner whose handoff never came) has nothing to adopt: it stays in runners_before, not waited for."""
    adopted = adopted_pids(text)
    return {pid: job for pid, job in live.items()
            if job is not None and pid not in adopted and os.path.exists(f"/proc/{pid}")}


def log_lines(path, tail=0):
    """The lines of ``path`` (of its last ``tail`` bytes when given, without the cut first line); None when it cannot be
    read."""
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if tail and size > tail:
                handle.seek(size - tail)
            data = handle.read()
    except OSError:
        return None
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if tail and size > tail else lines


def log_after_start(release_id, log=None, release_dir=None):
    """bridge.log lines after the last `bridge started` line of this release (None if not there yet). Probes both the
    target release's host-local bridge.log and legacy ``<state>/bridge.log`` (deduplicated by inode) so upgrades to M1
    and rollbacks to pre-M1 releases both verify cleanly. Also reads bridge.log.1 tail across startup rotation."""
    candidates = []
    if log is not None:
        candidates.append(Path(log))
    else:
        target_dir = release_dir or globals().get("release")
        primary = resolve_local_path(target_dir, "bridge-log", S) if target_dir else None
        if primary is not None:
            candidates.append(primary)
        candidates.append(S / "bridge.log")
    seen_inodes = set()
    for candidate in candidates:
        try:
            st = candidate.stat()
        except OSError:
            continue
        ident = (st.st_dev, st.st_ino)
        if ident in seen_inodes:
            continue
        seen_inodes.add(ident)
        log_str = str(candidate)
        lines = log_lines(log_str)
        if lines is None:
            continue
        if not any("bridge started pid=" in line for line in lines):
            rotated = log_lines(log_str + ".1", tail=1024 * 1024)
            if rotated is None:
                real_str = os.path.realpath(log_str)
                if real_str != log_str:
                    rotated = log_lines(real_str + ".1", tail=1024 * 1024)
            lines = (rotated or []) + lines
        for i in range(len(lines) - 1, -1, -1):
            if "bridge started pid=" in lines[i]:
                if f"release={release_id}" in lines[i]:
                    return lines[i], lines[i + 1:]
                break
    return None, None


repo = Path(args.repo).absolute()
commit = sh(["git", "rev-parse", "--verify", f"{args.commit}^{{commit}}"], cwd=repo).stdout.strip()
if not commit:
    finish(2, error=f"{args.commit} is not a commit in {repo}")
exts = []  # (checkout, full commit, core.lock's commit or None)
for number, ext_dir in enumerate(args.ext_repo):
    ext_path = Path(ext_dir).absolute()
    rev = args.ext_commit[number] if number < len(args.ext_commit) else "HEAD"
    if not ext_path.is_dir() or sh(["git", "rev-parse", "--git-dir"], cwd=ext_path).returncode:
        finish(2, error=f"--ext-repo {ext_dir} is not a git checkout")
    ext_sha = sh(["git", "rev-parse", "--verify", f"{rev}^{{commit}}"], cwd=ext_path).stdout.strip()
    if not ext_sha:
        finish(2, error=f"{rev} is not a commit in {ext_path}")
    lock = sh(["git", "show", f"{ext_sha}:core.lock"], cwd=ext_path)
    words = [ln.split()[0] for ln in lock.stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    exts.append((ext_path, ext_sha, words[0] if lock.returncode == 0 and words else None))
# The data home's personal extensions, found by this script's own checkout (the module is not in an older --repo).
personal_code = "import sys; from covey.service.personal_extensions import main; sys.exit(main())"
mine_found = json_of(["python3", "-B", "-c", personal_code, str(DATA), *(str(path) for path, _, _ in exts)], sys.argv[1],
                     "personal extensions")
personal = []  # (checkout, full commit, core.lock's commit or None, packages)
for found_repo in mine_found.get("repos") or []:
    lock = sh(["git", "show", f"{found_repo['commit']}:core.lock"], cwd=found_repo["path"])
    words = [ln.split()[0] for ln in lock.stdout.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    personal.append((Path(found_repo["path"]), found_repo["commit"], words[0] if lock.returncode == 0 and words else None,
                     list(found_repo["packages"])))
packed = exts + [(path, sha, lock) for path, sha, lock, _ in personal]  # Everything the release is assembled from.
release_id = "-".join([commit[:8], *(sha[:8] for _, sha, _ in packed)]) if packed else commit
release = DATA / "releases" / release_id
result.update(commit=commit, release=str(release))
if packed:
    result.update(ext_commits=[sha for _, sha, _ in exts], release_id=release_id)
if personal:
    result["personal_extensions"] = [{"path": str(path), "commit": sha, "packages": packages}
                                     for path, sha, _, packages in personal]
packed_env = None
if packed:
    ext_paths = [str(p) for p, _, _ in packed]
    prev = os.environ.get("COVEY_EXTENSION_PATH") or os.environ.get("LARK_BRIDGE_EXTENSION_PATH") or ""
    if prev:
        ext_paths.extend(p for p in prev.split(os.pathsep) if p and p not in ext_paths)
    packed_env = {**os.environ, "COVEY_EXTENSION_PATH": os.pathsep.join(ext_paths)}

service_root = Path(sh(["python3", "-B", "bin/covey_paths.py", "service-root"], cwd=repo).stdout.strip())


def deploy_lock():
    """(fd, None) with <service root>/deploy.lock held, or (None, what its holder wrote). On NFS flock is a POSIX
    lock, which any close of the file in this process drops: the holder never opens the file again."""
    path = service_root / "deploy.lock"
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        finish(error=f"cannot open {path}: {exc}")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            said = json.loads(os.pread(fd, 4096, 0) or b"null")
        except ValueError:
            said = None
        os.close(fd)
        return None, said if isinstance(said, dict) else {"holder": "unknown (it is starting)"}
    return fd, None


# ---- one deploy at a time
held, running = deploy_lock()
if args.check_only:
    if held is not None:
        os.close(held)  # A check only looks.
        held = None
elif held is not None:
    os.ftruncate(held, 0)
    os.pwrite(held, json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "commit": commit,
                                "release_id": release_id, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                "run_dir": str(run), "task": os.environ.get("COVEY_TASK_DIR")},
                               ensure_ascii=False).encode(), 0)
else:
    finish(3, deploy_running=running, error="another deploy is running (deploy_running): wait and run this again")

# ---- pre-checks
pre = {"deploy_running": running}
pre["personal_problems"] = list(mine_found.get("problems") or [])
if mine_found.get("notes"):
    pre["personal_notes"] = list(mine_found["notes"])
before = status(repo)
pre["restart_blockers"] = before.get("restart_blockers")
pre["records_unread"] = before.get("records_unread")  # The 状态服务 did not answer: nothing says a restart is safe.
if "creating_worktree" in before:  # Read by the Manager as the Bridge reads them (in DB mode, the database's rows).
    pre["creating_worktree"], pre["proxy_sending"] = before["creating_worktree"], before["proxy_sending"]
else:  # A checkout older than the database mode says neither: its records are files.
    pre["creating_worktree"] = [Path(p).name for p in glob.glob(str(S / "launch-forms" / "*.json"))
                                if '"status": "creating_worktree"' in Path(p).read_text(errors="replace")]
    sending = []
    for p in glob.glob(str(S / "proxy" / "batches" / "*.json")):
        try:
            if json.loads(Path(p).read_text()).get("status") == "sending":
                sending.append(Path(p).stem)
        except (OSError, ValueError):
            sending.append(Path(p).stem + ":unreadable")
    pre["proxy_sending"] = sending
manifests, others = [], {}
for p in glob.glob(str(service_root / "services" / "*.json")):
    try:
        found = json.loads(Path(p).read_text())
        if found.get("state_dir") == str(S.resolve()):
            manifests.append(p)
        elif found.get("desired_state") == "running":
            # Another running service: covey_doctor --runtime-only after the deploy checks its environment too.
            env = found.get("environment")
            others[str(found.get("id") or Path(p).stem)] = env if isinstance(env, dict) else {}
    except (OSError, ValueError, AttributeError):
        pass
if len(manifests) != 1:
    finish(pre=pre, error=f"expected one manifest for {S} in {service_root}/services, found {manifests}")
manifest = json.loads(Path(manifests[0]).read_text())
env_code = ("import json; from covey.service.manager import runtime_environment; "
            "print(json.dumps(runtime_environment()))")
mine = json_of(["python3", "-B", "-c", env_code], repo, "runtime_environment()")
# A manifest keeps the old LARK_BRIDGE_ names (runtime_environment() saves them so, a renamed variable under its old name,
# LARK_BRIDGE_MAIN_THREAD for COVEY_BUTLER); a COVEY_ one is read as its old name (core/env.py canonical).
canon_code = "import json, sys; from covey.core import env; print(json.dumps(env.canonical(json.loads(sys.argv[1]))))"
theirs = json_of(["python3", "-B", "-c", canon_code, json.dumps(manifest.get("environment") or {})], repo, "env.canonical()")
pre["env_names"] = len(theirs)
pre["env_missing"] = sorted(set(theirs) - set(mine))
pre["env_extra"] = sorted(set(mine) - set(theirs))
pre["env_value_diff"] = sorted(k for k in set(mine) & set(theirs) if mine[k] != theirs[k])
# A shell with BASH_ENV (or sh's ENV) set ran that file before this script's first line (some ssh setups point it at
# .bashrc), so PATH may differ from the manifest's for no reason the diff shows: said, so the deployer knows what to unset.
startup = [name for name in ("BASH_ENV", "ENV") if os.environ.get(name)]
if startup:
    pre["shell_startup_env"] = startup
    pre["shell_startup_note"] = (f"this shell sets {' and '.join(startup)}: bash ran that file before this script and may have "
                                 f"changed PATH; run it again without them (env -u BASH_ENV -u ENV bash ...)")
loose_code = ("import json, sys; from covey.core.ignored_env import loosened; "
              "print(json.dumps(sorted(set(loosened(json.loads(sys.argv[1])) + loosened(json.loads(sys.argv[2]))))"
              " + [f'service {name}: {line}' for name, env in sorted(json.loads(sys.argv[3]).items())"
              " for line in loosened(env)]))")
pre["permission_env"] = json_of(["python3", "-B", "-c", loose_code, json.dumps(theirs), json.dumps(mine),
                                 json.dumps(others)], repo, "loosened()", env=packed_env)
live = manifest.get("command") or []
planned = [shutil.which("python3") or "python3", "-B"]
same = live[:2] == planned and live[3:] == BRIDGE_ARGS
pre["command_diff"] = {} if same else {"live": live[:2] + live[3:], "planned": planned + BRIDGE_ARGS}
if packed:
    pre["core_lock_mismatch"] = [f"{path.name}: core.lock {lock} vs --commit {commit[:8]}" for path, _, lock in packed
                                 if lock and not commit.startswith(lock) and not lock.startswith(commit[:len(lock)])]
    pre["extension_env"] = sorted({name for env in (manifest.get("environment") or {}, mine) for name in env
                                   if name.removeprefix("COVEY_").removeprefix("LARK_BRIDGE_")
                                   in ("EXTENSION_PATH", "EXTENSIONS")})
    if pre["extension_env"]:
        pre["extension_env_note"] = ("COVEY_EXTENSION_PATH / COVEY_EXTENSIONS override the release's extensions/: "
                                     "unset them in the shell and re-register without them")


def assemble_command(out):
    cmd = ["python3", "-B", "-I", str(Path(sys.argv[1]) / "scripts" / "assemble_release.py"), "--core", str(repo),
           "--core-ref", commit, "--out", str(out)]
    for path, sha, _ in exts:
        cmd += ["--ext", str(path), "--ext-ref", sha]
    for path, sha, _, _ in personal:
        cmd += ["--personal", str(path), "--personal-ref", sha]
    return cmd


def extension_checks():
    """(problems, notes, packages with a problem) of `covey_plugins.py deploy-check` run in the release this deploy would
    make: the existing one, else one assembled into the run dir's tmp/ and removed after (a check touches nothing outside
    the run dir)."""
    probe = release if (release / "bin" / "covey_bridge.py").exists() else deploy_tmp_dir / "extension-check-release"
    try:
        if probe != release:
            shutil.rmtree(probe, ignore_errors=True)
            built = sh(assemble_command(probe), timeout=600, log="extension-check-assemble.log")
            if built.returncode:
                return [f"assembling the release to check failed: {(built.stderr or built.stdout).strip()[-300:]}"], [], []
        if "deploy-check" not in sh(["python3", "-B", "bin/covey_plugins.py", "--help"], cwd=probe).stdout:
            return [], ["this release's core has no covey_plugins.py deploy-check: extensions not checked"], []
        done = sh(["python3", "-B", "bin/covey_plugins.py", "deploy-check", "--harness-config", HARNESS_CONFIG],
                  cwd=probe, timeout=300, log="extension-check.log")
        try:
            said = json.loads(done.stdout.strip().splitlines()[-1])
            return list(said.get("problems") or []), list(said.get("notes") or []), list(said.get("packages") or [])
        except (ValueError, IndexError, AttributeError):
            return [f"deploy-check failed (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-300:]}"], [], []
    except subprocess.TimeoutExpired as exc:
        return [f"extension checks timed out: {exc}"], [], []
    finally:
        if probe != release:
            shutil.rmtree(probe, ignore_errors=True)


if packed:
    pre["extension_checks"], pre["extension_notes"], failing = extension_checks()
    # A package that stopped it and is not an --ext-repo one (a personal one, or one the data home still enables that the
    # release no longer has): the command that turns it off for this deployment until it is fixed.
    plugins = Path(sys.argv[1]) / "bin" / "covey_plugins.py"
    theirs_packages = {match.group(1) for path, sha, _ in exts
                       for name in sh(["git", "ls-tree", "-r", "--name-only", sha], cwd=path).stdout.splitlines()
                       if (match := re.fullmatch(r"(?:extensions/)?([^/]+)/manifest\.py", name))}
    disable = {name: f"COVEY_DATA_HOME={shlex.quote(str(DATA))} python3 -B {shlex.quote(str(plugins))} disable {name}"
               for name in failing if name not in theirs_packages}
    if disable:
        pre["extension_disable"] = disable


def live_commits(entry):
    """(release id, [core commit, extension commits...]) of the live entry script, (None, []) when it is not run
    from a release under $COVEY_DATA_HOME/releases/."""
    try:
        rel = Path(entry).resolve().relative_to((DATA / "releases").resolve())
    except (ValueError, OSError, TypeError):
        return None, []
    rid = rel.parts[0] if len(rel.parts) > 1 else None
    if not rid:
        return None, []
    try:
        lines = (DATA / "releases" / rid / "RELEASE_MANIFEST").read_text().splitlines()
        found = [ln.split()[1] for ln in lines if ln.split()[:1] in (["core"], ["extension"]) and len(ln.split()) > 1]
    except OSError:
        found = []
    return rid, found or rid.split("-")


def not_after(live_sha, checkout, new_sha, what):
    """Why deploying new_sha would go back from live_sha (None when it contains it)."""
    full = sh(["git", "rev-parse", "--verify", "--quiet", f"{live_sha}^{{commit}}"], cwd=checkout).stdout.strip()
    if not full:
        return f"{what}: the live {live_sha[:12]} is not in {checkout} (fetch it first)"
    if sh(["git", "merge-base", "--is-ancestor", full, new_sha], cwd=checkout).returncode:
        return f"{what}: {new_sha[:8]} does not contain the live {full[:8]} (an older or another line)"
    return None


live_id, live_shas = live_commits(live[2] if len(live) > 2 else None)
pre["live_release"] = live_id
# Configuration the new release no longer uses (core/dropped_config.py), from the checkout; what the live release listed
# already is not new. A live release without the module (older, or not run from releases/) lists nothing to compare with.
drop_code = ("import json, sys\ntry:\n    from covey.core.dropped_config import dropped, read_config\n"
             "except ImportError:\n    print('null'); raise SystemExit(0)\n"
             "print(json.dumps(dropped(read_config(sys.argv[1]), json.loads(sys.argv[2]), json.loads(sys.argv[3])), ensure_ascii=False))")
dropped_now = json_of(["python3", "-B", "-c", drop_code, HARNESS_CONFIG, json.dumps(BRIDGE_ARGS), json.dumps(mine)], repo,
                      "dropped_config()", env=packed_env) or []
live_dir = DATA / "releases" / live_id if live_id else None
dropped_live = None
if live_dir and (live_dir / "covey").is_dir():
    found = sh(["python3", "-B", "-c", drop_code, HARNESS_CONFIG, json.dumps(live[3:]), json.dumps(theirs)], cwd=live_dir,
               timeout=60)
    try:
        dropped_live = json.loads(found.stdout) if found.returncode == 0 else None
    except ValueError:
        dropped_live = None  # The live release's own list could not be read: nothing to compare with, as without one.
known = None if dropped_live is None else {item["key"] for item in dropped_live}
pre["dropped_config"] = [f"{item['what']}；{item['instead']}" for item in dropped_now
                         if known is not None and item["key"] not in known]
pre["dropped_config_known"] = len(dropped_now) - len(pre["dropped_config"])
pairs = [(live_shas[0], repo, commit, "core")] if live_shas else []
if live_shas and len(live_shas) - 1 == len(exts):
    pairs += [(sha, path, new, f"extension {path.name}") for sha, (path, new, _) in zip(live_shas[1:], exts)]
pre["rollback"] = [why for why in (not_after(*pair) for pair in pairs) if why]
# 按月归档 (core/job_archive.py): records in <state>/jobs/archive/ are found only by a release that knows the archive's FORMAT;
# an older one takes them for gone and writes new ones beside them. "pre.archive" says how many and what to run first
# (covey_maintenance.py --unarchive puts them back); no switch lets it go, --allow-rollback neither.
archive_root = S / "jobs" / "archive"
archived = 0
if archive_root.is_dir():
    for month in archive_root.iterdir():
        if month.is_dir() and re.fullmatch(r"\d{4}-\d{2}", month.name):
            archived += sum(1 for item in month.iterdir() if item.name.endswith(".json") and not item.name.startswith("."))
if archived:
    shown = sh(["git", "show", f"{commit}:covey/core/job_archive.py"], cwd=repo)
    knows = re.search(r"^FORMAT = (\d+)", shown.stdout, re.M) if shown.returncode == 0 else None
    try:
        needs = int(json.loads((archive_root / "FORMAT").read_text()).get("format", 1))
    except (OSError, ValueError, TypeError, AttributeError):
        needs = 1
    if knows is None or int(knows.group(1)) < needs:
        pre["archive"] = [f"jobs/archive/ holds {archived} archived job records that {commit[:8]} does not know (core/job_archive.py "
                          f"FORMAT {needs}): first run python3 -B bin/covey_maintenance.py --state-dir {S} --unarchive"]
# The 状态服务's mode (docs/state-service.md, <state>/state/mode.json, its one source): while the job records are the
# state service's database ("db") — or mode.json is unreadable, non-regular (a FIFO would hang with deploy.lock held),
# a dangling link, oversized or names an unknown mode (fail-closed) — a release whose clients do not speak that
# (covey/state/version.py CLIENT_PROTO below 2, parsed by AST as one top-level int literal) would write the files behind
# its back. "pre.state_mode" stops such a deploy until the records are the files' again; --allow-rollback neither lets it go.
def state_client_proto(source):
    try:
        tree = ast.parse(source.lstrip("\ufeff"))
    except SyntaxError as exc:
        return None, f"covey/state/version.py is not valid Python (line {exc.lineno}: {exc.msg})"
    bound = [node for node in ast.walk(tree)
             if isinstance(node, ast.Name) and node.id == "CLIENT_PROTO" and isinstance(node.ctx, ast.Store)]
    if len(bound) != 1:
        return None, f"covey/state/version.py binds CLIENT_PROTO {len(bound)} times (expected 1)"
    line = next((node for node in tree.body
                 if isinstance(node, ast.Assign) and len(node.targets) == 1 and node.targets[0] is bound[0]
                 or isinstance(node, ast.AnnAssign) and node.target is bound[0]), None)
    if line is None:
        return None, "covey/state/version.py does not bind CLIENT_PROTO at top level"
    if not (isinstance(line.value, ast.Constant) and type(line.value.value) is int):
        return None, f"covey/state/version.py CLIENT_PROTO is not an integer literal (line {line.lineno})"
    return line.value.value, ""


STATE_MODE_BYTES = 64 * 1024
mode_path = S / "state" / "mode.json"
mode_seen = None
try:
    mode_link = mode_path.lstat()
except FileNotFoundError:
    mode_seen = None
except OSError as exc:
    mode_seen = f"state/mode.json cannot be inspected ({type(exc).__name__}: {exc})"
else:
    try:
        mode_info = mode_path.stat() if stat.S_ISLNK(mode_link.st_mode) else mode_link
        if not stat.S_ISREG(mode_info.st_mode) or mode_info.st_size > STATE_MODE_BYTES:
            raise ValueError(f"not a regular file within {STATE_MODE_BYTES // 1024} KiB "
                             f"({stat.filemode(mode_info.st_mode)}, {mode_info.st_size} bytes)")
        parsed_mode = json.loads(mode_path.read_text(encoding="utf-8"))
        if not isinstance(parsed_mode, dict) or "mode" not in parsed_mode:
            raise ValueError("not a JSON object with a mode key")
        mode_value = parsed_mode["mode"]
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        mode_seen = f"state/mode.json is unreadable ({type(exc).__name__}: {exc})"
    else:
        if mode_value == "file":
            mode_seen = None
        elif mode_value == "db":
            mode_seen = "state/mode.json says db"
        else:
            shown_mode = repr(mode_value)
            shown_mode = shown_mode[:80] + "…" if len(shown_mode) > 80 else shown_mode
            mode_seen = f"state/mode.json says unknown mode {shown_mode}"
if mode_seen is not None:
    try:
        shown = sh(["git", "show", f"{commit}:covey/state/version.py"], cwd=repo)
    except UnicodeDecodeError as exc:
        proto, proto_why = None, f"covey/state/version.py is not valid UTF-8 ({exc.reason})"
    else:
        if shown.returncode != 0:
            proto, proto_why = None, f"covey/state/version.py could not be read from {commit[:8]}"
        else:
            proto, proto_why = state_client_proto(shown.stdout)
    if proto is None or proto < 2:
        detail = proto_why or f"CLIENT_PROTO={proto}, needs >= 2"
        pre["state_mode"] = [f"the job records are on the state service's database ({mode_seen}) and {commit[:8]} "
                             f"does not write through it ({detail}): give the records back to the files first "
                             "(docs/state-service.md)"]
# Compatibility code the next release removes or the last one removed (scripts/compat_report.py --deprecated, CHANGELOG
# 弃用 and 移除) that this deployment still counts: said, never stopping. A checkout without the option (older) or a report that fails says nothing.
if (repo / "scripts" / "compat_report.py").is_file():
    try:
        found = sh(["python3", "-B", "scripts/compat_report.py", "--state", str(S), "--harness-config", HARNESS_CONFIG,
                    "--service-root", str(service_root), "--deprecated", "--json"], cwd=repo, timeout=300, env=packed_env)
        rows = json.loads(found.stdout) if found.returncode in (0, 1) else []
    except (subprocess.TimeoutExpired, ValueError):
        rows = []
    pre["deprecated_in_use"] = [f"{row['check']} {row['count']}" + (f"：{row['detail']}" if row.get("detail") else "")
                                for row in rows if isinstance(row, dict) and row.get("deprecated") and row.get("count")]
old = before.get("status") or {}
result.update(pre=pre, old={"generation": old.get("generation"), "pid": (old.get("process") or {}).get("pid")})
blocked = [k for k in ("personal_problems", "records_unread", "restart_blockers", "creating_worktree", "proxy_sending",
                       "env_missing", "env_extra", "env_value_diff", "permission_env", "command_diff",
                       "extension_env", "core_lock_mismatch", "extension_checks", "rollback", "dropped_config", "archive",
                       "state_mode")
           if pre.get(k)
           and not (k == "command_diff" and args.allow_command_change)
           and not (k == "dropped_config" and args.allow_dropped_config)
           and not (k == "extension_checks" and args.allow_extension_checks)
           and not (k == "rollback" and args.allow_rollback)
           and not (k == "core_lock_mismatch" and args.allow_core_mismatch)]
if blocked:
    finish(error=f"pre-checks failed: {blocked}")
if args.check_only:
    finish(ok=True, note="check only, nothing deployed")

# ---- pack and bootstrap
live_runners = runners()
result["runners_before"] = {str(pid): job for pid, job in sorted(live_runners.items())}
if not (release / "bin" / "covey_bridge.py").exists():
    release.mkdir(parents=True, exist_ok=True)
    if packed:
        pack = sh(assemble_command(release), timeout=600, log="assemble.log")
        what = "assemble_release.py"
    else:
        pack = subprocess.run(f"git archive {commit} | tar -x -C '{release}'", shell=True, cwd=repo,
                              capture_output=True, text=True, timeout=300)
        what = "git archive"
    if pack.returncode:
        finish(error=f"{what} failed: {pack.stderr[-500:]}")


def ensure_web_v2_dist(release_dir, repo_dir, data_dir, tmp_dir, run_dir):
    """Build ``<release>/web/dist-v2`` strictly from the archived release's ``web/`` tree (never the dirty checkout).

    Runs on host-local ``tmp_dir`` with lock-hashed ``node_modules`` reuse, writes the log to ``run_dir/web-v2-build.log``,
    and atomically places ``dist-v2`` into the release before the restart gate or bootstrap runs.
    """
    release_web = release_dir / "web"
    if not (release_web / "vite.v2.config.ts").is_file() or not (release_web / "package.json").is_file():
        return {"ok": True, "skipped": True, "reason": "no web/vite.v2.config.ts"}
    dist_dir = release_web / "dist-v2"
    if (dist_dir / "index.html").is_file():
        return {"ok": True, "cached": True, "dist": str(dist_dir)}

    npm_bin = shutil.which("npm")
    if not npm_bin:
        return {"ok": False, "error": "npm is not on PATH"}

    lock_file = release_web / "package-lock.json"
    lock_sha = hashlib.sha256(lock_file.read_bytes()).hexdigest() if lock_file.is_file() else ""
    lock_stamp = ".covey-lock.sha256"

    def usable_deps(cand, allow_unstamped=False):
        if not cand.is_dir() or not (cand / ".bin" / "vite").exists():
            return False
        if not lock_sha:
            return True
        stamp = cand / lock_stamp
        if stamp.is_file():
            try:
                return stamp.read_text(encoding="utf-8").strip() == lock_sha
            except OSError:
                return False
        return allow_unstamped

    deps_dir, deps_source = None, ""
    env_nm = os.environ.get("COVEY_WEB_NODE_MODULES", "").strip()
    if env_nm:
        cand = Path(env_nm)
        if usable_deps(cand, allow_unstamped=True):
            deps_dir, deps_source = cand, "env"

    if deps_dir is None and lock_sha:
        data_cand = data_dir / "web-node-modules" / lock_sha / "node_modules"
        if usable_deps(data_cand, allow_unstamped=True):
            deps_dir, deps_source = data_cand, "data_cache"

    if deps_dir is None and lock_sha:
        common_out = sh(["git", "rev-parse", "--git-common-dir"], cwd=repo_dir, timeout=15)
        if common_out.returncode == 0 and common_out.stdout.strip():
            common = Path(common_out.stdout.strip())
            common = (repo_dir / common).resolve() if not common.is_absolute() else common
            land_cand = common / "covey-land" / "web-node-modules" / lock_sha / "node_modules"
            if usable_deps(land_cand, allow_unstamped=True):
                deps_dir, deps_source = land_cand, "land_cache"

    if deps_dir is None:
        shared_root = data_dir / "web-node-modules"
        shared_root.mkdir(parents=True, exist_ok=True)
        cache_key = lock_sha or "nolock"
        target_root = shared_root / cache_key
        lock_fd = os.open(shared_root / "lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            cached = target_root / "node_modules"
            if usable_deps(cached, allow_unstamped=True):
                deps_dir, deps_source = cached, "data_cache"
            else:
                temp_root = shared_root / f".install-{cache_key[:12]}-{os.getpid()}"
                shutil.rmtree(temp_root, ignore_errors=True)
                temp_root.mkdir(parents=True, exist_ok=True)
                for fname in ("package.json", "package-lock.json", ".npmrc"):
                    src = release_web / fname
                    if src.is_file():
                        shutil.copy2(src, temp_root / fname)
                ci_cmd = [npm_bin, "ci", "--no-audit", "--no-fund"] if lock_file.is_file() else [
                    npm_bin, "install", "--no-audit", "--no-fund"]
                try:
                    ci_done = sh(ci_cmd, cwd=temp_root, timeout=900, log="web-v2-npm-ci.log")
                except subprocess.TimeoutExpired:
                    shutil.rmtree(temp_root, ignore_errors=True)
                    return {"ok": False, "error": "npm ci timed out after 900s (see web-v2-npm-ci.log)"}
                if ci_done.returncode or not (temp_root / "node_modules" / ".bin" / "vite").exists():
                    shutil.rmtree(temp_root, ignore_errors=True)
                    tail = (ci_done.stderr or ci_done.stdout).strip()[-300:]
                    return {"ok": False, "error": f"npm ci failed (exit {ci_done.returncode}): {tail}"}
                if lock_sha:
                    (temp_root / "node_modules" / lock_stamp).write_text(lock_sha + "\n", encoding="utf-8")
                if target_root.exists():
                    shutil.rmtree(temp_root, ignore_errors=True)
                else:
                    temp_root.rename(target_root)
                deps_dir, deps_source = target_root / "node_modules", "npm_ci"
                installs = sorted(
                    (p for p in shared_root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for old_dir in installs[2:]:
                    shutil.rmtree(old_dir, ignore_errors=True)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    stage = tmp_dir / f"web-v2-build-{os.getpid()}"
    tmp_dest = release_web / f".dist-v2.tmp.{os.getpid()}"
    try:
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True, exist_ok=True)
        for fname in ("package.json", "package-lock.json", "vite.v2.config.ts", "tsconfig.v2.json", ".npmrc"):
            src = release_web / fname
            if src.is_file():
                shutil.copy2(src, stage / fname)
        if not (release_web / "v2").is_dir():
            return {"ok": False, "error": "archived release is missing web/v2 directory"}
        shutil.copytree(release_web / "v2", stage / "v2", symlinks=False)
        (stage / "node_modules").symlink_to(deps_dir.resolve())
        build_env = {**os.environ, "NODE_ENV": "production"}
        try:
            built = sh([npm_bin, "run", "build:v2"], cwd=stage, timeout=600, log="web-v2-build.log", env=build_env)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "npm run build:v2 timed out after 600s (see web-v2-build.log)"}
        if built.returncode:
            tail = (built.stderr or built.stdout).strip()[-300:]
            return {"ok": False, "error": f"npm run build:v2 exited {built.returncode}: {tail}"}
        built_dist = stage / "dist-v2"
        if not (built_dist / "index.html").is_file():
            return {"ok": False, "error": "build succeeded without dist-v2/index.html (see web-v2-build.log)"}
        shutil.rmtree(tmp_dest, ignore_errors=True)
        shutil.copytree(built_dist, tmp_dest, symlinks=False)
        try:
            tmp_dest.rename(dist_dir)
        except OSError:
            shutil.rmtree(tmp_dest, ignore_errors=True)
            if not (dist_dir / "index.html").is_file():
                return {"ok": False, "error": f"failed to place {dist_dir}"}
        return {"ok": True, "cached": False, "dist": str(dist_dir), "deps_source": deps_source}
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(tmp_dest, ignore_errors=True)


web_v2 = ensure_web_v2_dist(release, repo, DATA, deploy_tmp_dir, run)
result["web_v2"] = web_v2
if not web_v2.get("ok"):
    finish(error=f"web/dist-v2 build failed: {web_v2.get('error', 'unknown error')}")
GATE_SECONDS = 300
gate = Path(args.restart_gate) if args.restart_gate else None
if gate is not None:
    # Pre-checks passed and the release is complete: the step waiting on the gate may start (written whole, then renamed).
    gate.mkdir(parents=True, exist_ok=True)
    (gate / ".ready").write_text(json.dumps({"release_id": release_id, "release": str(release)}))
    os.replace(gate / ".ready", gate / "ready")
# The service never writes bytecode itself (-B, PYTHONDONTWRITEBYTECODE=1), so compile once here, with the interpreter
# bootstrap registers; a failure is a warning only.
try:
    comp = sh([planned[0], "-B", "-I", str(Path(sys.argv[1]) / "scripts" / "precompile_release.py"), str(release)],
              timeout=600, log="precompile.log")
    try:
        result["precompile"] = json.loads(comp.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        result["precompile"] = {"ok": False, "exit": comp.returncode, "failed": [(comp.stderr or comp.stdout)[-200:]]}
except (OSError, subprocess.TimeoutExpired) as exc:
    result["precompile"] = {"ok": False, "failed": [str(exc)]}
if gate is not None:
    held = time.monotonic()
    while not (gate / "restart").exists() and time.monotonic() - held < GATE_SECONDS:
        time.sleep(1)
    result["restart_gate"] = {"waited": round(time.monotonic() - held, 1), "timed_out": not (gate / "restart").exists()}
boot = sh(["./scripts/bootstrap_harness_bridge.sh", *BOOTSTRAP], cwd=release, timeout=300, log="bootstrap.log")
result["bootstrap_exit"] = boot.returncode
if boot.returncode:
    finish(error="bootstrap failed, see bootstrap.log")
# <data home>/bin/covey (core/home.py ensure_shim) names the live release's bin/: point it at this one. A warning only.
shim_code = ("import sys; sys.path.insert(0, sys.argv[1]); from covey.core import home; "
             "from pathlib import Path; sys.exit(0 if home.ensure_shim(sys.argv[2], tool_bin=Path(sys.argv[1]) / 'bin', "
             "force=True) else 1)")
try:
    shim = sh([planned[0], "-B", "-c", shim_code, str(release), str(DATA)], cwd=release, timeout=60, log="shim.log")
    result["shim_exit"] = shim.returncode
    if shim.returncode:
        print(f"warning: the covey command in {DATA}/bin was not updated, see shim.log", file=sys.stderr)
except (OSError, subprocess.TimeoutExpired) as exc:
    result["shim_exit"] = str(exc)
    print(f"warning: the covey command in {DATA}/bin was not updated: {exc}", file=sys.stderr)

# ---- post-checks
DOCTOR_SETTLE = 90
post = {}
deadline = time.time() + 240
started, after = None, None
while time.time() < deadline:
    started, after = log_after_start(release_id)
    if started and sum("ready event_key=" in line for line in after) >= 2:
        break
    time.sleep(3)
post["started_line"] = started
post["ready_lines"] = sum("ready event_key=" in line for line in after or [])
pending = {}
while started and time.time() < deadline:
    _, after = log_after_start(release_id)
    text = "\n".join(after or [])
    pending = not_adopted(live_runners, text)
    if not pending:
        break
    time.sleep(3)
text = "\n".join(after or [])
post["adopted"] = sorted(int(m) for m in re.findall(r"adopted task runner job=#(\d+)", text))
post["not_adopted_alive"] = {str(pid): job for pid, job in pending.items()}
post["ended_meanwhile"] = runner_jobs(job for pid, job in live_runners.items() if not os.path.exists(f"/proc/{pid}"))
now = status(release)
st = now.get("status") or {}
pid = (st.get("process") or {}).get("pid")
try:
    cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
except (OSError, TypeError):
    cmdline = []
post.update(generation=st.get("generation"), pid=pid, health=(st.get("health") or {}).get("status"),
            cmdline_release=any(a.decode().startswith(str(release) + "/") for a in cmdline))
workers = (st.get("health") or {}).get("workers") or {}
post["workers_proxy"] = workers.get("proxy") if "proxy" in workers else "absent"
# The transport watchdog's first look, seconds after the start, can find the event bus still connecting: the doctor
# says degraded and is ready a few seconds later (generations 444 and 446, 2026-11-20). Asked again for up to
# DOCTOR_SETTLE seconds before its answer counts; doctor_tries says how many it took.
doctor_until = time.time() + DOCTOR_SETTLE
tries = 0
while True:
    tries += 1
    doctor = sh(["python3", "-B", "bin/covey_doctor.py", "--runtime-only"], cwd=release, timeout=180, log="doctor.log")
    if doctor.returncode == 0 or time.time() >= doctor_until:
        break
    time.sleep(10)
post["doctor_exit"] = doctor.returncode
post["doctor_tries"] = tries
# What the doctor lists for this service to do by hand (its "todo": the event transport, the Feishu app, the page's publish
# tool); a doctor without the list says nothing.
try:
    post["owner_todo"] = next((list(row.get("todo") or []) for row in json.loads(doctor.stdout).get("services") or []
                               if row.get("id") == manifest.get("id")), [])
except (ValueError, AttributeError, TypeError):
    post["owner_todo"] = []
# The 状态服务 (docs/state-service.md) after the deploy: reported, never a failed deploy nor part of the doctor's runtime
# status, while it runs beside a Manager of an older release that does not start it (the new Bridge does). Asked with the
# lock directory of the manifest, under either spelling.
if (release / "bin" / "covey_state.py").is_file():
    env = manifest.get("environment") or {}
    try:
        found = sh(["python3", "-B", "bin/covey_state.py", "status", "--state-dir", str(S), "--lock-root",
                    env.get("COVEY_LOCK_ROOT") or env.get("LARK_BRIDGE_LOCK_ROOT") or "", "--json"],
                   cwd=release, timeout=30, log="state-service.log")
        post["state_service"] = json.loads(found.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        post["state_service"] = {"error": f"{type(exc).__name__}: {exc}"}
# The Feishu app's configuration (docs/feishu-app.md 自动补齐飞书应用): reported, never a failed deploy; the Bridge
# itself offers the owner what is missing.
check = sh(["python3", "-B", "bin/covey_app_setup.py", "check", "--profile", args.profile, "--app-id", args.app_id,
            "--json"], cwd=release, timeout=120, log="app-check.log")
try:
    post["app_config"] = json.loads(check.stdout.strip().splitlines()[-1])
except (ValueError, IndexError, AttributeError):
    post["app_config"] = {"exit": check.returncode}
post["errors_after_start"] = [line[:300] for line in after or []
                              if "Traceback" in line or " failed" in line or "ERROR" in line][:10]
ok = (bool(started) and post["ready_lines"] >= 2 and post["cmdline_release"] and doctor.returncode == 0
      and post["workers_proxy"] in (True, "absent") and not pending)
if ok:
    try:
        sys.path.insert(0, sys.argv[1])
        from covey.core import upgrader
        short_rel = upgrader.normalize_release(release_id)
        upgrader.record_cli_upgrade(
            S, DATA, release_id, previous=live_id or "", code=0, log=str(run / "bootstrap.log"),
            tail=[f"Bridge 升级完成（第 {post.get('generation') or '?'} 代，release {short_rel}）"], scope="bridge",
        )
    except (OSError, ImportError, ValueError) as exc:
        print(f"warning: failed to update upgrade run status: {exc}", file=sys.stderr)
finish(ok=ok, post=post)
PY
