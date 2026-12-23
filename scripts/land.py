#!/usr/bin/env python3
"""批量合入：本机各话题的 worktree 把改完的分支交给它，攒成一批、整批跑一次全量，绿了快进推 main。

    python3 -B scripts/land.py check                  # 送审前在 worktree 里跑：交卷检查 + 改动选中的测试
    python3 -B scripts/land.py submit --why "<原因>"   # 在话题的 worktree 里交卷，等结果（默认最多 540 秒）
    python3 -B scripts/land.py wait [名字]             # 接着等（默认等本 worktree 分支交的那一份）
    python3 -B scripts/land.py status                  # 队列、正在跑的一批、最近的结果

What it does (docs/testing.md 批量合入):

- The queue is in the clone's shared git directory (``git rev-parse --git-common-dir``), so every worktree of the
  clone sees it and nothing is pushed before a batch lands: ``refs/land/<name>`` holds what was handed in,
  ``covey-land/queue/<name>.json`` why and when, ``covey-land/results/<name>.json`` how it ended.
- One driver at a time (``covey-land/lock``). ``submit`` starts one, detached, when none runs; it ends when the
  queue is empty. A driver that was stopped half way leaves the queue as it was: the next one starts the batch again.
- A batch: every queued branch's own commits, in the order they were handed in, cherry-picked onto origin/main in a
  worktree of the driver's (``covey-land/batch``). Commits that only change tests/test_map.json are left out and
  where only the map conflicts main's map is kept: the map is refreshed once a batch, not once a branch. A branch
  whose commits conflict otherwise goes back (``kicked``) and the batch goes on without it.
- Then the full suite once for the batch: ``test_map.py run --full``, or ``build`` when the map is stale (it
  refreshes the map, committed with the batch), with test_map.py's retry of a few failed modules. The driver keeps its
  own ledger (LEDGER), whoever's hand-in started it. A full run the ledger skips (its fingerprint, the Python side and the
  docs, already passed) still runs the modules the map has reading the top-level folders the batch changed (web/ above
  all), which the fingerprint does not cover.
- The web checks a branch passed at hand-in are not run again where their inputs are the same in the batch (``web_record``:
  web/'s tree, that and the recorded answers for the self-hosted API test, or the whole tree for the checks that also read
  the bridge's code; the lock file and node's version).
- The web checks' node_modules: the worktree's own, else a shared install per lock file under covey-land (SHARED_WEB_DEPS,
  ``npm ci`` once per lock, the latest older one kept).
- Green: a fast-forward push of the batch to main. Main having moved meanwhile, the batch is moved onto it and
  pushed; where the new commits changed the batch's files too, the tests the batch's changes select run on the new
  main first. A move that conflicts, or those tests failing, starts the batch again.
- Red: what fails on main alone is main's own (named in the results, the batch lands). Otherwise the driver runs
  only the failed modules on longer prefixes of the batch (bisection), sends back the first branch that brings a
  failure in, with the tests it breaks, and starts the batch again without it. A failure that does not come back
  where the full run had it is a loaded machine's chance (named as ``flaky``; the batch lands).
- Before a branch goes to review, ``check`` runs on its commit what the hand-in runs, the tests its changes select and,
  when it touched web/, every web test: ``covey-land/checks/<commit>.json`` keeps what came of it (the Bridge's 实查 reads
  it: covey/core/land_checks.py), and handing in the same commit does not run the hand-in checks again.
- Before a branch is queued, GATE's seconds-long modules run in its worktree (``gate``), and, when the clone names the
  deployment's internal-word list (PRIVACY_LIST), privacy_check.py on the files the branch changed, the extension smoke
  and code_taste_check; the web checks only when those passed: one failing, nothing is queued.
- Landed: the command ``git config covey.land-hook`` names, if any, starts detached (HOOK, ``fire_hook``): the owner's
  machine has its release follow main with it (docs/testing.md 批量合入). With more branches queued it waits for the last
  batch of the run (HOOK_PENDING), so a release does not run its tests next to the next batch's full suite.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve()
if str(SCRIPT.parent) not in sys.path:
    sys.path.append(str(SCRIPT.parent))
import test_host  # noqa: E402 - standard library only

STATE = "covey-land"  # Under the shared git directory.
MAP = "tests/test_map.json"
WAIT = 540  # Seconds submit and wait wait by default: under a shell tool's ten minutes.
REMOTE, MAIN = "origin", "main"
SANDBOX_HOME_PREFIXES = ("agy-home-", "agy-scratch-", "agy-account-")
# A command run after each batch lands (docs/testing.md 批量合入), as `git config covey.land-hook '<command>'` in the clone
# sets it: unset, nothing runs. Filled in: {commit} (main's new head), {batch} (the names, comma separated) and {tested}
# (1: this very commit passed the full suite in the batch, 0: it did not, or the batch moved onto a newer main).
HOOK = "covey.land-hook"
# What landed since the hook last started (under covey-land): main's head, the batches' names, whether that head was
# tested and since when the hook waits. A batch that lands with more branches queued leaves the hook to the last batch of
# the run, but not for longer than HOOK_DEFER_SECONDS (about two batches), so a busy queue still releases.
HOOK_PENDING = "hook-pending.json"
HOOK_DEFER_SECONDS = 20 * 60
# The driver's ledger, under covey-land: whatever hand-in started the driver (topics of different Harnesses keep different
# ledgers), a tree it ran is a tree it skips.
LEDGER = "test-ledger.jsonl"
# What ``check`` found, by commit (covey-land/checks/<commit>.json), and its own ledger: tests that fail on a branch still
# being worked on are not counted among the batches' failures.
CHECKS = "checks"
CHECK_LEDGER = f"{CHECKS}/{LEDGER}"
PASSED, NOT_PASSED, UNFINISHED = "passed", "failed", "unfinished"  # A check record's ``state``.
# test_map.py run --no-full's line naming the changed files no test module maps to (its LEFT_OUT).
LEFT_OUT = "# left to a full run"
RETRIED = 4  # The most failed modules a test_map.py run runs once more by itself (its RETRY).
# test_map.py run's line when the ledger has a passing run on the same fingerprint (covey/ bin/ tests/ scripts/
# extensions/ and the docs): a batch that changed only what is outside it (web/) is skipped as tested.
SKIPPED = "skipped, this tree already passed"
# Seconds-long modules run in the branch's worktree before it is queued (``gate``): most branches sent back were sent back
# by these (a topic number or a date in a public doc, a path or an address the privacy check knows), each after a whole
# batch's full run (T1174). A clone without them (a test's) skips the gate.
GATE = ("test_glossary", "test_privacy_check", "test_copy")
# The deployment's internal-word list (docs/testing.md 隐私检查), as `git config covey.privacy-denylist <file>` in the
# clone or COVEY_PRIVACY_DENYLIST names it: the gate checks the files the branch changed against it, so a company word in
# a test sample or a doc goes back at hand-in instead of failing the extension's check after the batch landed.
PRIVACY_LIST = "covey.privacy-denylist"
PRIVACY_ENV = "COVEY_PRIVACY_DENYLIST"
PRIVACY_SHOWN = 8  # Hits named in the hand-in error; the rest counted.
FAILED_SHOWN = 5  # Failures of one check named in a line (``told``); the rest counted.
FLAKY_DETAIL_LIMIT = 240  # Max characters kept for a flaky first-run key error line.
# Node's default --test concurrency uses host os.availableParallelism() (e.g. 216 on a 56-core container), which
# launches all 170+ test files at once and triggers cgroup CPU throttling; share test_host.JOBS instead.
WEB_TEST_JOBS = test_host.JOBS
WEB_CORE_TESTS = (
    "sensitivity.test.mjs",
    "short-tags.test.mjs",
    "scheme1.test.mjs",
    "words.test.mjs",
    "search.test.mjs",
    "quick-switch.test.mjs",
    "settings-search.test.mjs",
    "memory-center.test.mjs",
    "workspace.test.mjs",
    "cross-view-consistency.test.mjs",
    "view-raw-state-guard.test.mjs",
    "snapshot-merge.test.mjs",
    "snap-props.test.mjs",
    "snap-cache.test.mjs",
    "op-track.test.mjs",
    "op-core.test.mjs",
    "formal-web-ops.test.mjs",
    "feed-window.test.mjs",
    "send-handover.test.mjs",
    "queue-send.test.mjs",
    "launch-repos.test.mjs",
    "harness-actions.test.mjs",
    "phone-rules.test.mjs",
    "actions.test.mjs",
    "wrap-legacy-layer.test.mjs",
    "layer-order.test.mjs",
    "virtual-hidden.test.mjs",
)
# The web checks that run node's test files: which tests failed is known by name (``failing_tests``).
WEB_TEST_CHECKS = ("web_core_tests", "web_view_guards")
WEB_VIEW_GUARD_TESTS = (
    "cross-view-consistency.test.mjs",
    "view-raw-state-guard.test.mjs",
)
WEB_BRIDGE_GUARD_PATHS = (
    "covey/app/web/web_collect.py",
    "covey/app/web/web_ops.py",
    "covey/core/board_read.py",
    "covey/core/look.py",
    "covey/core/waiting.py",
)
WEB_BUILD_TEST_FILES = frozenset({
    "scripts/selfhost-api.test.mjs",
    "scripts/selfhost-tls.test.mjs",
    "scripts/api-contract.test.mjs",
})
# A batch that touches the web server (or what it shares with the page) also runs its API test against a fresh self-hosted
# build (``npm run test:selfhost-api``): two branches can each pass alone and still break a query together. The same script
# checks that server against the recorded answers of the web API (WEB_ANSWER_PATHS), so a change to those runs it too.
WEB_ANSWER_PATHS = ("tests/golden/web_contract", "tests/fixtures/web_contract", "tests/support/web_contract",
                    "scripts/web_contract.py")
WEB_SELFHOST_API_PATHS = ("web/server", "web/shared", "web/scripts/selfhost-api.test.mjs", "web/scripts/api-contract.test.mjs",
                          *WEB_ANSWER_PATHS)
WEB_SELFHOST_API_SCRIPT = "test:selfhost-api"
WEB_SELFHOST_API_SECONDS = 900  # The build is most of it: about 3 minutes on a shared disk.
WEB_TEST_FILE_RE = re.compile(r"(scripts/[A-Za-z0-9._-]+\.test\.mjs)")
# What a web check's result depends on, a key of ``web_record``: the hand-in's holds for a batch where that is the same.
# gen-look's look.json and eslint/tsc/stylelint read web/ only, the self-hosted API test web/ and WEB_ANSWER_PATHS. A check
# not named here (the page's tests, which also run the bridge's python and read tests/ fixtures) depends on the whole tree.
WEB_CHECK_INPUTS = {"web_gen_look": "web_tree", "web_lint": "web_tree", "web_selfhost_api": "selfhost_api_tree"}
# The web checks' node_modules shared by every worktree of the clone, under covey-land: <lock file sha256>/node_modules,
# one `npm ci` per lock file (one at a time, under SHARED_WEB_DEPS/lock), the latest older one kept for branches still on
# an older main. A topic's own node_modules is not needed, and removing worktrees does not leave hand-ins without one.
SHARED_WEB_DEPS = "web-node-modules"
SHARED_WEB_DEPS_KEPT = 2
NPM_CI_SECONDS = 900  # npm ci took 197-269 s on the shared disk.
LOCK_STAMP = ".covey-lock.sha256"  # In a node_modules: the sha256 of the lock file it was installed from.
GATE_SECONDS = 300
EXT_SMOKE_SECONDS = 60
EXT_PACKAGE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EXT_IMPORT_SNIPPET = (
    "import importlib, sys\n"
    "from covey.core import extensions, providers, roster\n"
    "from covey.app.unified import UnifiedBridgeApp\n"
    "loaded = extensions.load()\n"
    "if not loaded:\n"
    "    sys.exit('no extensions loaded')\n"
    "problems = []\n"
    "for ext in loaded:\n"
    "    for err in extensions.import_problems(ext):\n"
    "        problems.append(f'{ext.package}: {err}')\n"
    "    for hname, cfg in ext.harnesses.items():\n"
    "        for field in ('module', 'store_module'):\n"
    "            mod = cfg.get(field)\n"
    "            if mod:\n"
    "                try:\n"
    "                    importlib.import_module(mod)\n"
    "                except Exception as exc:\n"
    "                    problems.append(f'{ext.package}.{hname}.{field} ({mod}): {type(exc).__name__}: {exc}')\n"
    "if problems:\n"
    "    sys.exit('extension import problems: ' + '; '.join(problems))\n"
    "names = ', '.join(ext.package for ext in loaded)\n"
    "print(f'extension smoke ok: {names} (harnesses={len(roster.NAMES)}, providers={len(providers.PROVIDERS)}, app={UnifiedBridgeApp.__name__})')\n"
)
# unittest's lines as test_map.py prints them: "FAIL: name (test_x.Case.test_y)", and a module whose child process
# ended without its report "ERROR: test_x (exit code 3)".
FAILED = re.compile(r"^(?:FAIL|ERROR): (?:.*?\((test_\w+(?:\.\w+)+)\)|(test_\w+) \()", re.M)
PASSED_SECOND_TIME = re.compile(r"^passed the second time: .+? \(failed the first time: (.+)\)\s*$", re.M)
PY_HEADER_RE = re.compile(r"^(?:FAIL|ERROR): (.+?)\s*$")
PY_EXCEPTION_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Failure|Warning|Exit)\b.*:|AssertionError\b|test_\w+: no report from its child process)"
)
FIRST_RUN_MARKER = "# first-run failure: "
NODE_ERROR_HEAD_RE = re.compile(r"^(?:[A-Za-z_]\w*(?:Error|Exception)\b(?:\s*\[[^\]]+\])?:|error\s+TS\d+:)")
STDERR_ERROR_RE = re.compile(
    r"(?:AssertionError|TypeError|ReferenceError|SyntaxError|RangeError|Error\b|ERR_[A-Z0-9_]+|error\s+TS\d+|Cannot find|timed out|FAIL\b)"
)
STDERR_NOISE_PREFIXES = (
    "(node:",
    "Reparsing as ES module",
    "To eliminate this warning",
    "(Use `node --trace-warnings",
    "Node.js v",
)
NPM_BANNER_PREFIXES = (
    "> ",
    "npm notice ",
    "npm warn ",
)
NODE_SUMMARY_PREFIXES = (
    "✔",
    "✖",
    "ℹ",
    "▶",
    "ok ",
    "not ok ",
    "test at ",
)
NODE_DETAIL_SKIP_PREFIXES = (
    "at ",
    "{",
    "}",
    "---",
    "...",
    "generatedMessage:",
    "code:",
    "actual:",
    "expected:",
    "operator:",
    "diff:",
    "failureType:",
    "cause:",
    "location:",
    "duration_ms:",
    "name:",
    "stack:",
)


class LandError(Exception):
    """What stops a command, said to its caller."""


def is_ancestor(commit, of, cwd=None) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], cwd=cwd).returncode == 0


def git(*args, cwd=None, check=True, env=None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if check and done.returncode:
        raise LandError(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()[-800:]}")
    return done.stdout


def home(cwd=None) -> Path:
    root = Path(git("rev-parse", "--git-common-dir", cwd=cwd).strip())
    root = (Path(cwd or os.getcwd()) / root).resolve() if not root.is_absolute() else root
    path = root / STATE
    for sub in ("queue", "results", CHECKS):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def name_of(branch: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.") or "branch"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def say(text: str) -> None:
    """A line of the driver's output (covey-land/driver.log) with its time: what a batch reused, ran again or put off."""
    print(f"{now()} {text}", flush=True)


def read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def write(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    temp.replace(path)


def queued(state: Path) -> list[dict]:
    entries = [entry for path in (state / "queue").glob("*.json") if (entry := read(path))]
    return sorted(entries, key=lambda entry: (entry.get("at", ""), entry["name"]))


@contextlib.contextmanager
def queue_lock(state: Path):
    """Held while a hand-in replaces a queue file and while a batch's outcome removes one."""
    with open(state / "queue.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def finish(state: Path, entry: dict, outcome: str, cwd=None, **facts) -> None:
    """The entry's result, its queue file and its ref gone (it is merged or back with its topic). A branch handed in again
    while this copy was in the batch keeps the new copy queued, and no result is written for the old one: the topic
    waits for the new one's."""
    name = entry["name"]
    with queue_lock(state):
        newer = read(state / "queue" / f"{name}.json")
        if newer and newer["commit"] != entry["commit"]:
            say(f"{name}: {outcome} at {entry['commit'][:8]}, but handed in again at {newer['commit'][:8]} meanwhile: "
                "that one stays queued")
            return
        write(state / "results" / f"{name}.json",
              {"name": name, "branch": entry.get("branch"), "handed_in": entry.get("commit"),
               "state": outcome, "at": now(), **facts})
        (state / "queue" / f"{name}.json").unlink(missing_ok=True)
        git("update-ref", "-d", f"refs/land/{name}", entry["commit"], cwd=cwd, check=False)


# --- the batch ------------------------------------------------------------------------------------------------------


def worktree(state: Path, cwd, base: str) -> Path:
    """The driver's worktree, on ``base`` and clean."""
    path = state / "batch"
    if not (path / ".git").exists():
        git("worktree", "prune", cwd=cwd, check=False)
        git("worktree", "add", "--detach", "-f", str(path), base, cwd=cwd)
    git("cherry-pick", "--abort", cwd=path, check=False)
    git("checkout", "-q", "--detach", "-f", base, cwd=path)
    git("reset", "-q", "--hard", base, cwd=path)
    git("clean", "-q", "-fdx", cwd=path)
    return path


def own_commits(entry: dict, base: str, cwd) -> list[str]:
    """The entry's commits not on ``base``, oldest first, without those that only change the map."""
    commits = git("rev-list", "--reverse", "--no-merges", f"{base}..{entry['commit']}", cwd=cwd).split()
    return [commit for commit in commits
            if set(git("diff-tree", "--no-commit-id", "--name-only", "-r", commit, cwd=cwd).split()) != {MAP}]


def pick(batch: Path, commit: str) -> list[str]:
    """Cherry-pick ``commit`` onto the batch -> [] when it went on (or was already there), else the files that
    conflict (the pick undone)."""
    env = {**os.environ, "GIT_EDITOR": "true"}
    done = subprocess.run(["git", "cherry-pick", commit], cwd=batch, capture_output=True, text=True, env=env)
    if done.returncode == 0:
        return []
    conflicts = git("diff", "--name-only", "--diff-filter=U", cwd=batch).split()
    if not conflicts and "empty" in (done.stdout + done.stderr):
        git("cherry-pick", "--skip", cwd=batch, check=False)  # Already on main by another way.
        return []
    if conflicts == [MAP]:  # Only the map: main's is kept, the batch refreshes it.
        git("checkout", "--ours", "--", MAP, cwd=batch)
        git("add", "--", MAP, cwd=batch)
        if subprocess.run(["git", "cherry-pick", "--continue"], cwd=batch, capture_output=True, env=env).returncode:
            git("cherry-pick", "--skip", cwd=batch, check=False)
        return []
    git("cherry-pick", "--abort", cwd=batch, check=False)
    return conflicts or ["(cherry-pick: " + (done.stderr or done.stdout).strip()[-200:] + ")"]


def assemble(state: Path, entries: list[dict], base: str, cwd) -> tuple[Path, list[tuple[dict, str]]]:
    """The batch on ``base``: -> (its worktree, [(entry, the batch's commit after the entry's last one)]). An
    entry that conflicts is kicked and left out."""
    batch = worktree(state, cwd, base)
    applied = []
    for entry in entries:
        start = git("rev-parse", "HEAD", cwd=batch).strip()
        conflicts = []
        for commit in own_commits(entry, base, cwd):
            conflicts = pick(batch, commit)
            if conflicts:
                break
        if conflicts:
            git("reset", "-q", "--hard", start, cwd=batch)
            finish(state, entry, "kicked", cwd=cwd, reason="conflict", files=conflicts,
                   note="和 main 或这一批前面的分支冲突：rebase 到最新 main、解决冲突后重新交卷")
            continue
        applied.append((entry, git("rev-parse", "HEAD", cwd=batch).strip()))
    return batch, applied


# --- checks ---------------------------------------------------------------------------------------------------------


def _core_only_env(extra=None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("COVEY_EXTENSIONS", "LARK_BRIDGE_EXTENSIONS")}
    env["COVEY_EXTENSIONS"] = ""
    if extra:
        env.update(extra)
    return env


def map_readers(batch: Path, paths) -> list[str] | None:
    """The test modules (as tests/<name>.py) the batch's map has running or reading anything in the top-level folders
    of ``paths`` (a file at the top: that file); None when the map cannot tell (none, or not of test_map.py's form)."""
    data = read(batch / MAP)
    if not data or not {"modules", "sets", "files"} <= data.keys():
        return None
    names = list(data["modules"])
    tops = {path.split("/", 1)[0] + "/" if "/" in path else path for path in paths}
    picked = {names[index] for file, functions in data["files"].items()
              if file in tops or any(top.endswith("/") and file.startswith(top) for top in tops)
              for number in functions.values() for index in data["sets"][number]}
    return sorted(f"tests/{name}.py" for name in picked if (batch / "tests" / f"{name}.py").is_file())


def suite(batch: Path, why: str, paths=(), diff=None, base=None, ledger=LEDGER, never_full=False
          ) -> tuple[bool, set[str], str]:
    """The batch's tests -> (passed, the failed test ids, the output's tail). No paths: the full suite, ``build``
    when the map is stale, and when the ledger skips it as tested, the modules reading what the batch changed since
    ``base`` outside the ledger's fingerprint (``map_readers``); paths: those test modules (``run --force``); diff: the
    modules the changes since that commit select (``run --diff``). ``never_full``: with paths or diff, a changed file no
    test module maps to is named instead of running the full suite for it."""
    env = _core_only_env({"BRIDGE_TEST_LEDGER": str(home(batch) / ledger)})
    narrow = ("--no-full",) if never_full else ()

    def run(*args):
        done = subprocess.run([sys.executable, "-B", "scripts/test_map.py", *args, "--why", why], cwd=batch,
                              env=env, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    if diff:
        code, out = run("run", "--force", *narrow, "--diff", diff)
    elif paths:
        code, out = run("run", "--force", *narrow, *paths)
    else:
        code, out = run("run", "--full")  # No --force: on a stale map it refuses, and build refreshes the map.
        if code == 2 and "stale map" in out:
            code, out = run("build")
        elif code == 0 and SKIPPED in out and base:
            changed = set(git("diff", "--name-only", base, "HEAD", cwd=batch).split()) - {MAP}
            readers = map_readers(batch, changed)
            if readers is None:
                say("full suite skipped as tested, and the map cannot tell what reads the batch's other files: "
                    "the full suite runs anyway")
                code, out = run("run", "--full", "--force")
            elif readers:
                say(f"full suite skipped as tested (same Python side and docs); the {len(readers)} modules reading "
                    f"what else the batch changed run: {' '.join(Path(path).stem for path in readers)}")
                code, out = run("run", "--force", *readers)
            else:
                say("full suite skipped as tested; no test module reads what else the batch changed")
    for line in out.splitlines():
        if line.startswith(LEFT_OUT):
            say(line.removeprefix("# "))
    # test_map.py prints the first run's failures, then, when it retried, the retried modules' own: the last say.
    last = out.rfind("retrying the failed module")
    final = out[last:] if last >= 0 else out
    final_failed = {test or module for test, module in FAILED.findall(final)}
    lines = out.splitlines()
    tail_lines = lines[-30:]
    if len(lines) > 30:
        head_out = out[:last] if last >= 0 else out
        retried_ids, _ = parse_python_retried(out)
        tail_text = "\n".join(tail_lines)
        extra: list[str] = []
        if retried_ids:
            already_retried = {item["test"]: item["error"] for item in parse_python_retried(tail_text)[1]}
            for detail in python_failure_details(head_out, retried_ids, stop_at_retry=True):
                if detail["error"] and not already_retried.get(detail["test"]):
                    extra.append(f"{FIRST_RUN_MARKER}{detail['test']} | {detail['error']}")
            for line in lines:
                if PASSED_SECOND_TIME.match(line) and line not in tail_lines:
                    extra.append(line)
        final_only = sorted(final_failed - set(retried_ids))
        if final_only:
            already_final = {item["test"]: item["error"] for item in python_failure_details(tail_text, final_only)}
            from_final = {item["test"]: item["error"] for item in python_failure_details(final, final_only)}
            missing = [tid for tid in final_only if not from_final.get(tid)]
            from_head = ({item["test"]: item["error"]
                          for item in python_failure_details(head_out, missing, stop_at_retry=True)}
                         if missing else {})
            for tid in final_only:
                err = from_final[tid] if from_final[tid] else from_head.get(tid, "")
                if err and not already_final[tid]:
                    extra.append(f"{FIRST_RUN_MARKER}{tid} | {err}")
        if extra:
            tail_lines = extra + tail_lines
    return code == 0, final_failed, "\n".join(tail_lines)


def modules(tests) -> list[str]:
    return sorted({f"tests/{test.split('.')[0]}.py" for test in tests})


def culprit(batch: Path, applied, failed: set[str], why: str) -> tuple[int, set[str]] | None:
    """The first entry of ``applied`` whose commits bring in one of ``failed`` (failed modules only, run on longer
    and longer prefixes, by halves) -> (its index, the tests that fail there); None when they do not fail again
    where the batch said they would (a loaded machine's chance failure: the batch lands)."""
    paths = modules(failed)
    low, high, seen = 0, len(applied), set()  # The prefix up to low passes these tests, up to high fails them.
    while high - low > 1:
        middle = (low + high) // 2
        git("checkout", "-q", "--detach", "-f", applied[middle - 1][1], cwd=batch)
        _, found, _ = suite(batch, f"{why}：二分第 {middle}/{len(applied)} 个分支", paths)
        if found & failed:
            high, seen = middle, found & failed
        else:
            low = middle
    if not seen:  # Not seen failing since the full run: once more where it would be.
        git("checkout", "-q", "--detach", "-f", applied[high - 1][1], cwd=batch)
        _, found, _ = suite(batch, f"{why}：确认第 {high}/{len(applied)} 个分支", paths)
        seen = found & failed
    return (high - 1, seen) if seen else None


def bisect_applied(batch: Path, applied, check_fn):
    """Find the first entry in ``applied`` whose prefix makes ``check_fn()`` return a truthy failure detail."""
    low, high, seen = 0, len(applied), None
    while high - low > 1:
        middle = (low + high) // 2
        git("checkout", "-q", "--detach", "-f", applied[middle - 1][1], cwd=batch)
        found = check_fn()
        if found:
            high, seen = middle, found
        else:
            low = middle
    if not seen:
        git("checkout", "-q", "--detach", "-f", applied[high - 1][1], cwd=batch)
        seen = check_fn()
    return (high - 1, seen) if seen else None


def valid_node_modules(cand: Path, web_dir: Path) -> bool:
    if not cand.is_dir():
        return False
    if (web_dir / "package-lock.json").is_file():
        return (cand / "postcss").is_dir() and (cand / "typescript").is_dir()
    return True


def lock_matches(cand: Path, want_sha: str) -> bool:
    if not want_sha:
        return True
    target = cand.resolve() if cand.is_symlink() else cand
    stamp = target / LOCK_STAMP
    if stamp.is_file():
        return stamp.read_text(encoding="utf-8").strip() == want_sha
    sibling = target.parent / "package-lock.json"
    if sibling.is_file():
        return hashlib.sha256(sibling.read_bytes()).hexdigest() == want_sha
    return False


def install_shared_web_deps(shared: Path, web_dir: Path, sha: str) -> tuple[Path | None, str]:
    """``npm ci`` of web_dir's package.json and lock file into shared/<sha>/node_modules -> (it, "") or (None, why
    not). One install at a time: a second caller waits for the first and takes its result. Installed, the installs but
    the SHARED_WEB_DEPS_KEPT latest used go (the one just made among them)."""
    shared.mkdir(parents=True, exist_ok=True)
    target = shared / sha
    with open(shared / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if valid_node_modules(target / "node_modules", web_dir):
            return target / "node_modules", ""
        for left in shared.glob(".*.tmp"):  # An install stopped half way: only the lock's holder installs.
            shutil.rmtree(left, ignore_errors=True)
        temp = shared / f".{sha}.tmp"
        temp.mkdir(exist_ok=True)  # What a removal above left, npm ci clears.
        for name in ("package.json", "package-lock.json", ".npmrc"):
            if (web_dir / name).is_file():
                shutil.copy2(web_dir / name, temp / name)
        say(f"installing the shared web dependencies for lock file {sha[:12]} in {shared} (npm ci, a few minutes)")
        began = time.monotonic()
        try:
            done = subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=temp, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=NPM_CI_SECONDS)
        except subprocess.TimeoutExpired:
            shutil.rmtree(temp, ignore_errors=True)
            return None, f"npm ci: no result in {NPM_CI_SECONDS} s"
        if done.returncode or not valid_node_modules(temp / "node_modules", web_dir):
            shutil.rmtree(temp, ignore_errors=True)
            lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
            return None, "npm ci: " + ("; ".join(lines[-3:]) or f"exit code {done.returncode}")
        (temp / "node_modules" / LOCK_STAMP).write_text(sha + "\n")
        temp.rename(target)
        say(f"installed the shared web dependencies for lock file {sha[:12]} in {time.monotonic() - began:.0f} s")
        installs = sorted((path for path in shared.iterdir() if path.is_dir() and not path.name.startswith(".")),
                          key=lambda path: path.stat().st_mtime, reverse=True)
        for old in installs[SHARED_WEB_DEPS_KEPT:]:
            say(f"removing the shared web dependencies for lock file {old.name[:12]} (not used lately)")
            shutil.rmtree(old, ignore_errors=True)
    return target / "node_modules", ""


def find_web_node_modules(root: Path) -> tuple[Path | None, list[str], Path]:
    """Locate a usable web/node_modules directory for ``root`` without scanning arbitrary data trees: the worktree's own,
    COVEY_WEB_NODE_MODULES, the main checkout's, the clone's shared install for this lock file (made with ``npm ci``
    when there is none yet), next to COVEY_WEB_SELFHOST_DIR, and only when installing failed, another worktree's."""
    web_dir = root / "web"
    common = Path(git("rev-parse", "--git-common-dir", cwd=root).strip())
    common = (root / common).resolve() if not common.is_absolute() else common
    main_clone = common.parent
    lock_file = web_dir / "package-lock.json"
    want_sha = hashlib.sha256(lock_file.read_bytes()).hexdigest() if lock_file.is_file() else ""
    shared = common / STATE / SHARED_WEB_DEPS
    checked: list[str] = []

    direct: list[Path] = [web_dir / "node_modules"]
    env_nm = os.environ.get("COVEY_WEB_NODE_MODULES", "").strip()
    if env_nm:
        direct.append(Path(env_nm))
    direct.append(main_clone / "web" / "node_modules")
    if want_sha:
        direct.append(shared / want_sha / "node_modules")
    selfhost = os.environ.get("COVEY_WEB_SELFHOST_DIR", "").strip()
    if selfhost:
        direct.append(Path(selfhost).resolve().parent / "node_modules")

    seen: set[str] = set()
    for cand in direct:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if valid_node_modules(cand, web_dir):
            if lock_matches(cand, want_sha):
                checked.append(key)
                if cand.parent.parent == shared:
                    os.utime(cand.parent)  # Used lately: kept when a newer lock file's install clears older ones.
                return cand, checked, main_clone
            checked.append(f"{key} (lockfile mismatch)")
        else:
            checked.append(key)

    if want_sha and shutil.which("npm"):
        installed, why_not = install_shared_web_deps(shared, web_dir, want_sha)
        if installed:
            return installed, checked, main_clone
        checked.append(f"{shared / want_sha} ({why_not})")

    # Only when installing failed (no registry, say): git-registered worktrees of this clone, preferring real
    # directories with matching lockfile sha256. Listing them takes seconds with hundreds of worktrees.
    real_matches: list[Path] = []
    link_matches: list[Path] = []
    wt_out = git("worktree", "list", "--porcelain", cwd=root, check=False)
    for line in wt_out.splitlines():
        if not line.startswith("worktree "):
            continue
        wt_path = Path(line[len("worktree "):].strip())
        cand = wt_path / "web" / "node_modules"
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if valid_node_modules(cand, web_dir) and lock_matches(cand, want_sha):
            (link_matches if cand.is_symlink() else real_matches).append(cand)
    if real_matches:
        return real_matches[0], checked, main_clone
    if link_matches:
        return link_matches[0].resolve(), checked, main_clone
    checked.append("git worktree list (lockfile-matched)")
    return None, checked, main_clone


@contextlib.contextmanager
def web_node_modules(web_dir: Path, shared: Path | None):
    if shared is None:
        yield
        return
    link = web_dir / "node_modules"
    target = shared.resolve()
    if link.exists() and not link.is_symlink():
        yield
        return
    if link.is_symlink() and link.exists() and link.resolve() == target:
        yield
        return
    prior_target = os.readlink(link) if link.is_symlink() else None
    if prior_target is not None:
        link.unlink()
    link.symlink_to(target)
    try:
        yield
    finally:
        link.unlink(missing_ok=True)
        if prior_target is not None:
            link.symlink_to(prior_target)


def run_taste_check(root: Path, base: str, env: dict[str, str]) -> tuple[bool, str, str]:
    taste_script = root / "scripts" / "code_taste_check.py"
    if not taste_script.is_file():
        return False, "", ""
    try:
        taste = subprocess.run([sys.executable, "-B", str(taste_script), "--base", base, "--strict"],
                               cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               timeout=GATE_SECONDS)
    except subprocess.TimeoutExpired:
        msg = f"no result in {GATE_SECONDS} s"
        return True, msg, msg
    if taste.returncode == 0:
        return True, "", ""
    out = taste.stdout + taste.stderr
    lines = [line for line in out.splitlines() if line.strip()]
    return True, "; ".join(lines[:5]) or f"exit code {taste.returncode}", "\n".join(lines[-30:])


def run_privacy_words(root: Path, base: str, env: dict[str, str], denylist: str) -> tuple[bool, str, str]:
    """(ran, the hits or why it could not check, the command that reproduces it): the files the branch changed since
    ``base``, checked against the deployment's internal-word list (PRIVACY_LIST) when the clone names one."""
    script = root / "scripts" / "privacy_check.py"
    if not denylist or not script.is_file():
        return False, "", ""
    repro = f"{PRIVACY_ENV}={shlex.quote(denylist)} python3 -B scripts/privacy_check.py --since {base}"
    if not Path(denylist).is_file():
        return True, (f"the internal-word list {denylist} ({PRIVACY_ENV} or git config {PRIVACY_LIST}) is not a file: "
                      f"point it at the list, or `git config --unset {PRIVACY_LIST}`"), repro
    try:
        done = subprocess.run([sys.executable, "-B", str(script), "--since", base], cwd=root,
                              env={**env, PRIVACY_ENV: denylist}, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=GATE_SECONDS)
    except subprocess.TimeoutExpired:
        return True, f"no result in {GATE_SECONDS} s", repro
    if done.returncode == 0:
        return True, "", repro
    hits = done.stdout.strip().splitlines() or done.stderr.strip().splitlines()[-3:]
    more = f" …and {len(hits) - PRIVACY_SHOWN} more" if len(hits) > PRIVACY_SHOWN else ""
    return True, "; ".join(hits[:PRIVACY_SHOWN]) + more, repro


def failing_tests(output: str) -> list[str]:
    """The failed tests node --test names in ``output`` (the ``✖`` lines of its spec reporter, the ``not ok`` ones of its tap
    reporter), each once, without how long they took."""
    names = [match.group(1) for line in output.splitlines()
             if (match := re.match(r"\s*(?:✖|not ok \d+ -)\s+(.+?)(?:\s+\([\d.]+ms\))?\s*$", line))]
    return [name for name in dict.fromkeys(names) if name != "failing tests:"]


def failing_test_files(output: str, files: list[str]) -> list[str]:
    """The test files among ``files`` that node --test's ``output`` names as failing, in ``files``' order; [] when a
    failure points outside ``files`` (e.g. a shared helper), so callers fall back to all of them."""
    known = set(files)
    hit: set[str] = set()
    for line in output.splitlines():
        if match := re.match(r"\s*test at\s+(\S+?)(?::\d+:\d+)?\s*$", line):
            rel = match.group(1).removeprefix("./")
            if rel not in known:
                return []
            hit.add(rel)
        elif match := re.match(r"\s*✖\s+(\S+?)\s+\([\d.]+ms\)\s*$", line):
            if (rel := match.group(1).removeprefix("./")) in known:
                hit.add(rel)
    return [path for path in files if path in hit]


def discover_web_tests(web_dir: Path, pkg: dict | None, every=False) -> list[str]:
    """Collect all non-build web test files declared in package.json (plus WEB_CORE_TESTS fallback); ``every``: the ones
    package.json does not declare too."""
    found: list[str] = []
    seen: set[str] = set()
    scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
    if isinstance(scripts, dict):
        for key in sorted(scripts):
            if not key.startswith("test:"):
                continue
            cmd = scripts.get(key)
            if not isinstance(cmd, str) or "build:" in cmd or "npm run" in cmd:
                continue
            match = WEB_TEST_FILE_RE.search(cmd)
            if not match:
                continue
            rel = match.group(1)
            if rel in WEB_BUILD_TEST_FILES or rel in seen:
                continue
            if (web_dir / rel).is_file():
                seen.add(rel)
                found.append(rel)
    for name in WEB_CORE_TESTS:
        rel = f"scripts/{name}"
        if rel in WEB_BUILD_TEST_FILES or rel in seen:
            continue
        if (web_dir / rel).is_file():
            seen.add(rel)
            found.append(rel)
    if every:
        found += [rel for path in sorted((web_dir / "scripts").glob("*.test.mjs"))
                  if (rel := f"scripts/{path.name}") not in seen and rel not in WEB_BUILD_TEST_FILES]
    return found


def web_trigger_scope(root: Path, base: str) -> tuple[bool, bool, bool]:
    """Return ``(web_changed, bridge_guard_changed, server_changed)`` for ``base...HEAD``."""
    web_changed = bool(git("diff", "--name-only", f"{base}...HEAD", "--", "web", cwd=root, check=False).strip())
    bridge_changed = bool(
        git("diff", "--name-only", f"{base}...HEAD", "--", *WEB_BRIDGE_GUARD_PATHS, cwd=root, check=False).strip()
    )
    server_changed = bool(
        git("diff", "--name-only", f"{base}...HEAD", "--", *WEB_SELFHOST_API_PATHS, cwd=root, check=False).strip()
    )
    return web_changed, bridge_changed, server_changed


def clip_text(text: str, limit: int = FLAKY_DETAIL_LIMIT) -> str:
    """Fold whitespace and trim ``text`` to ``limit`` characters, marking truncation with an ellipsis."""
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[:limit - 1] + "…"


def format_flaky_item(item: dict[str, str]) -> str:
    """Format one structured flaky record into a readable identifier naming check, script and test case."""
    check_name = item.get("check", "")
    file_path = item.get("file", "")
    test_name = item.get("test", "")
    if check_name == "tests":
        return test_name or file_path or "tests"
    body = f"{file_path} :: {test_name}" if file_path and test_name and test_name != file_path else (test_name or file_path)
    if check_name and body:
        return f"{check_name}: {body}"
    return check_name or body


def _pick_error_line(text: str, *, skip_summary: bool = False, fallback_any: bool = False,
                     hint: str = "") -> str:
    """Pick the most informative error line from node/npm output, skipping banners, noise and trace frames."""
    candidates: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if (not line or line == "^" or line.startswith("at ") or line.startswith("throw ")
                or line.startswith(STDERR_NOISE_PREFIXES) or line.startswith(NPM_BANNER_PREFIXES)):
            continue
        if skip_summary and (line.startswith(NODE_SUMMARY_PREFIXES) or line.startswith(NODE_DETAIL_SKIP_PREFIXES)):
            continue
        candidates.append(line)
    if hint:
        hint_base = Path(hint).name
        for pattern in (NODE_ERROR_HEAD_RE, STDERR_ERROR_RE):
            for line in candidates:
                if (hint in line or hint_base in line) and pattern.search(line):
                    return clip_text(line)
    for pattern in (NODE_ERROR_HEAD_RE, STDERR_ERROR_RE):
        for line in candidates:
            if pattern.search(line):
                return clip_text(line)
    if fallback_any and candidates:
        return clip_text(candidates[0])
    return ""


def _python_test_module(tid: str) -> str:
    """Extract the leading ``test_*`` module name from a unittest test or fixture id."""
    match = re.search(r"\b(test_\w+)", tid)
    return match.group(1) if match else ""


def _web_test_cmd(base_cmd: list[str], target_files: list[str]) -> list[str]:
    """Build a ``node --test`` command bounded by ``WEB_TEST_JOBS`` when running multiple test files."""
    jobs = max(1, min(WEB_TEST_JOBS, len(target_files)))
    return [*base_cmd, *([f"--test-concurrency={jobs}"] if len(target_files) > 1 else []), *target_files]


def web_failure_details(check_name: str, stdout: str, stderr: str, test_files: list[str],
                        fallback: str) -> list[dict[str, str]]:
    """Extract structured first-run failure details ({check, file, test, error}) from a web check's output."""
    stderr_err = _pick_error_line(stderr, fallback_any=True)
    known = set(test_files)
    details: list[dict[str, str]] = []
    if check_name in WEB_TEST_CHECKS or "✖ failing tests:" in stdout:
        marker = stdout.rfind("✖ failing tests:")
        pre_stdout = stdout[:marker] if marker >= 0 else ""
        section = stdout[marker:] if marker >= 0 else stdout
        pending_file = ""
        pending_loc = ""
        current: dict[str, str] | None = None
        seen_keys: set[tuple[str, str]] = set()
        for raw in section.splitlines():
            if loc := re.match(r"\s*test at\s+(\S+?)(?::(\d+:\d+))?\s*$", raw):
                pending_file = loc.group(1).removeprefix("./")
                pending_loc = f"{pending_file}:{loc.group(2)}" if loc.group(2) else ""
                continue
            if fail_match := re.match(r"\s*(?:✖|not ok \d+ -)\s+(.+?)(?:\s+\([\d.]+ms\))?\s*$", raw):
                name = fail_match.group(1).strip()
                if name == "failing tests:":
                    continue
                rel = pending_file or (name.removeprefix("./") if name.removeprefix("./") in known else "")
                loc_key = pending_loc
                pending_file, pending_loc = "", ""
                if marker < 0:
                    key = (rel, name)
                    if key in seen_keys:
                        current = None
                        continue
                    seen_keys.add(key)
                elif loc_key:
                    key = (loc_key, name)
                    if key in seen_keys:
                        current = None
                        continue
                    seen_keys.add(key)
                current = {"check": check_name, "file": rel, "test": name, "error": ""}
                details.append(current)
                continue
            if current is not None and not current["error"]:
                stripped = raw.strip()
                if not stripped or stripped.startswith(NODE_DETAIL_SKIP_PREFIXES):
                    continue
                if stripped.startswith("error:"):
                    stripped = stripped[len("error:"):].strip().strip("'\"")
                if stripped in ("'test failed'", '"test failed"', "test failed"):
                    continue
                current["error"] = clip_text(stripped)
        for item in details:
            if not item["error"]:
                item["error"] = (
                    stderr_err
                    or (_pick_error_line(pre_stdout, skip_summary=True, hint=item["file"]) if pre_stdout else "")
                    or "test failed"
                )
        if not details:
            hit = failing_test_files(stdout, test_files)
            first_err = (
                _pick_error_line(stderr)
                or _pick_error_line(stdout, skip_summary=True)
                or _pick_error_line(fallback, fallback_any=True)
                or stderr_err
            )
            if hit:
                details = [{"check": check_name, "file": path, "test": "", "error": first_err} for path in hit]
            elif first_err:
                details = [{"check": check_name, "file": "", "test": "", "error": first_err}]
        return details

    first_line = (
        _pick_error_line(stdout, fallback_any=False)
        or _pick_error_line(stderr, fallback_any=False)
        or _pick_error_line(fallback, fallback_any=True)
        or stderr_err
        or _pick_error_line(stdout, fallback_any=True)
    )
    return [{"check": check_name, "file": "", "test": "", "error": clip_text(first_line)}] if first_line else []


def python_failure_details(output: str, tests, stop_at_retry: bool = False) -> list[dict[str, str]]:
    """Extract key error lines per Python test or fixture id from ``test_map.py`` / unittest output."""
    ordered = list(dict.fromkeys(tests))
    if not ordered:
        return []
    wanted = set(ordered)
    wanted_modules = {_python_test_module(tid) for tid in ordered} - {""}
    marker_errors: dict[str, str] = {}
    exact_errors: dict[str, str] = {}
    module_errors: dict[str, str] = {}
    lines = output.splitlines()
    for line in lines:
        if line.startswith(FIRST_RUN_MARKER):
            body = line[len(FIRST_RUN_MARKER):]
            if " | " in body:
                tid, err = body.split(" | ", 1)
                if tid in wanted and err.strip():
                    marker_errors[tid] = clip_text(err)
    current_keys: list[str] = []
    current_mod_only = ""
    buf: list[str] = []

    def pick_from_buf(mod_only: str) -> str:
        if mod_only:
            for raw in buf:
                s = raw.strip()
                if "no report from its child process" in s:
                    return clip_text(s)
        for raw in reversed(buf):
            s = raw.strip()
            if s and PY_EXCEPTION_RE.match(s):
                return clip_text(s)
        for raw in reversed(buf):
            s = raw.strip()
            if (not s or set(s) <= {"-", "=", "^", "~", "+", "?", " "}
                    or s.startswith(("Traceback ", "File \"", "Ran ", "? ", "+ ", "- "))):
                continue
            return clip_text(s)
        for raw in reversed(buf):
            s = raw.strip()
            if not s or set(s) <= {"-", "="} or s.startswith(("Traceback ", "File \"", "Ran ")):
                continue
            return clip_text(s)
        return ""

    def flush() -> None:
        nonlocal current_keys, current_mod_only, buf
        if current_keys:
            picked = pick_from_buf(current_mod_only)
            if picked:
                for key in current_keys:
                    if key in wanted and (not stop_at_retry or key not in exact_errors):
                        exact_errors[key] = picked
                if current_mod_only and current_mod_only in wanted_modules:
                    if not stop_at_retry or current_mod_only not in module_errors:
                        module_errors[current_mod_only] = picked
        current_keys, current_mod_only, buf = [], "", []

    for line in lines:
        if line.startswith(("retrying the failed module", "passed the second time:")):
            flush()
            if stop_at_retry:
                break
            continue
        if match := PY_HEADER_RE.match(line):
            flush()
            header = match.group(1).strip()
            keys = [header]
            if paren := re.search(r"\((test_\w+(?:\.\w+)*)\)", header):
                if paren.group(1) not in keys:
                    keys.append(paren.group(1))
            mod_only = ""
            if mod_match := re.match(r"^(test_\w+)\s+\(", header):
                mod_only = mod_match.group(1)
                if mod_only not in keys:
                    keys.append(mod_only)
            current_keys, current_mod_only = keys, mod_only
            continue
        if current_keys:
            stripped = line.strip()
            if set(stripped) == {"="} and len(stripped) >= 60:
                flush()
            else:
                buf.append(line)
    flush()
    out: list[dict[str, str]] = []
    for tid in ordered:
        mod = _python_test_module(tid)
        if tid in marker_errors:
            err = marker_errors[tid]
        elif tid in exact_errors:
            err = exact_errors[tid]
        else:
            err = module_errors.get(mod, "")
        out.append({"check": "tests", "file": f"tests/{mod}.py" if mod else "", "test": tid, "error": err})
    return out


def parse_python_retried(output: str) -> tuple[list[str], list[dict[str, str]]]:
    """Return ``(retried_test_ids, details)`` for modules ``test_map.py`` retried and passed on the second run."""
    names: list[str] = []
    for match in PASSED_SECOND_TIME.finditer(output):
        for item in match.group(1).split(","):
            tid = item.strip()
            if tid and tid not in names:
                names.append(tid)
    if not names:
        return [], []
    head = output[:pos] if (pos := output.rfind("retrying the failed module")) >= 0 else output
    return names, python_failure_details(head, names, stop_at_retry=True)


def record_flaky_ledger(state: Path, ledger_rel: str, root: Path, why: str, command: str,
                        scope: list[str], details: list[dict[str, str]], seconds: float) -> None:
    """Append a flaky-pass record to ``state / ledger_rel`` so ``test_map.py flaky`` aggregates retried failures."""
    if not details:
        return
    flaky_names = list(dict.fromkeys(format_flaky_item(item) for item in details))
    head = git("rev-parse", "--short", "HEAD", cwd=root, check=False).strip()
    stamp = now()
    record = {
        "start": stamp,
        "end": stamp,
        "seconds": round(seconds, 1),
        "why": why,
        "command": command,
        "scope": scope,
        "head": head,
        "tree": "",
        "result": "pass",
        "flaky": flaky_names,
        "flaky_details": details,
    }
    ledger_path = state / ledger_rel
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_web_checks_detailed(root: Path, base: str, only: set[str] | None = None, skip=frozenset(), every=False,
                            files: dict[str, list[str]] | None = None
                            ) -> tuple[list[str], dict[str, str], dict[str, str], str, str, list[str],
                                       dict[str, list[str]], dict[str, list[dict[str, str]]]]:
    """Run conditional web/ gate checks (gen-look, web tests, view guards, npm run lint, and the self-hosted API test when the
    server changed) using local or shared node_modules -> (ran, failed: why, a line each, repro commands, why they could not
    run, the output's tail, the wanted ones left out as ``skip`` names them: their result is reused, the test files node
    named as failing per check, structured failure details per check). ``every``: also the test files package.json does not
    declare; ``files``: narrow a test check to those files (existing ones only)."""
    web_dir = root / "web"
    if not (web_dir / "scripts").is_dir():
        return [], {}, {}, "", "", [], {}, {}

    web_changed = False
    bridge_guard_changed = False
    server_changed = False
    if only is None:
        web_changed, bridge_guard_changed, server_changed = web_trigger_scope(root, base)
        if not web_changed and not bridge_guard_changed and not server_changed:
            return [], {}, {}, "", "", [], {}, {}

    gen_look = web_dir / "scripts" / "gen-look.mjs"
    pkg: dict | None = None
    has_lint = False
    has_selfhost_api = False
    pkg_file = web_dir / "package.json"
    if pkg_file.is_file():
        try:
            parsed = json.loads(pkg_file.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                pkg = parsed
                scripts = pkg.get("scripts")
                has_lint = isinstance(scripts, dict) and "lint" in scripts
                has_selfhost_api = isinstance(scripts, dict) and WEB_SELFHOST_API_SCRIPT in scripts
        except (OSError, ValueError):
            pkg = None
            has_lint = False

    discovered_web = discover_web_tests(web_dir, pkg, every)
    discovered_guards = [f"scripts/{name}" for name in WEB_VIEW_GUARD_TESTS
                         if (web_dir / "scripts" / name).is_file()]
    if files and "web_core_tests" in files:
        allowed_web = set(discovered_web)
        web_tests = [rel for rel in files["web_core_tests"] if rel in allowed_web]
    else:
        web_tests = discovered_web
    if files and "web_view_guards" in files:
        allowed_guards = set(discovered_guards)
        view_guard_tests = [rel for rel in files["web_view_guards"] if rel in allowed_guards]
    else:
        view_guard_tests = discovered_guards

    if only is None:
        want_look = gen_look.is_file() and web_changed
        want_tests = bool(web_tests) and web_changed
        want_view_guards = bool(view_guard_tests) and not web_changed and bridge_guard_changed
        want_lint = has_lint and web_changed
        want_selfhost_api = has_selfhost_api and server_changed
    else:
        want_look = gen_look.is_file() and "web_gen_look" in only
        want_tests = bool(web_tests) and "web_core_tests" in only
        want_view_guards = bool(view_guard_tests) and "web_view_guards" in only and not want_tests
        want_lint = has_lint and "web_lint" in only
        want_selfhost_api = has_selfhost_api and "web_selfhost_api" in only
    wanted = {"web_gen_look": want_look, "web_core_tests": want_tests, "web_view_guards": want_view_guards,
              "web_lint": want_lint, "web_selfhost_api": want_selfhost_api}
    reused = [name for name, want in wanted.items() if want and name in skip]
    want_look, want_tests, want_view_guards, want_lint, want_selfhost_api = (
        want and name not in skip for name, want in wanted.items())
    if not (want_look or want_tests or want_view_guards or want_lint or want_selfhost_api):
        return [], {}, {}, "", "", reused, {}, {}

    if not shutil.which("node"):
        return [], {}, {}, "node is not on PATH; install Node 22+ before landing web/ changes", "", [], {}, {}
    if (want_lint or want_selfhost_api) and not shutil.which("npm"):
        return [], {}, {}, "npm is not on PATH; install Node 22+/npm before landing web/ changes", "", [], {}, {}

    shared: Path | None = None
    if want_tests or want_view_guards or want_lint or want_selfhost_api:
        shared, checked, main_clone = find_web_node_modules(root)
        if shared is None:
            hint = f"cd {main_clone / 'web'} && npm ci --no-audit --no-fund"
            return ([], {}, {},
                    f"web/node_modules not found (checked {', '.join(checked)}); "
                    f"install shared dependencies once with `{hint}` or set COVEY_WEB_NODE_MODULES",
                    "", reused, {}, {})

    ran: list[str] = []
    failed: dict[str, str] = {}
    repro: dict[str, str] = {}
    failed_files: dict[str, list[str]] = {}
    failure_details: dict[str, list[dict[str, str]]] = {}
    tails: list[str] = []
    with web_node_modules(web_dir, shared):
        if want_look:
            ran.append("web_gen_look")
            repro["web_gen_look"] = "node web/scripts/gen-look.mjs --check"
            try:
                res = subprocess.run(["node", str(gen_look), "--check"], cwd=web_dir, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=GATE_SECONDS)
            except subprocess.TimeoutExpired:
                failed["web_gen_look"] = f"no result in {GATE_SECONDS} s"
                failure_details["web_gen_look"] = [
                    {"check": "web_gen_look", "file": "", "test": "", "error": failed["web_gen_look"]}
                ]
            else:
                if res.returncode != 0:
                    lines = [line for line in (res.stdout + res.stderr).splitlines() if line.strip()]
                    failed["web_gen_look"] = "\n".join(lines[:5]) or f"exit code {res.returncode}"
                    failure_details["web_gen_look"] = web_failure_details(
                        "web_gen_look", res.stdout, res.stderr, [], failed["web_gen_look"])
                    tails.extend(lines[-20:])
        for check_name, test_files in (
            ("web_core_tests", web_tests if want_tests else []),
            ("web_view_guards", view_guard_tests if want_view_guards else []),
        ):
            if not test_files:
                continue
            ran.append(check_name)
            alias = web_dir / "scripts" / "alias.mjs"
            base_cmd = ["node", *(["--import", "./scripts/alias.mjs"] if alias.is_file() else []), "--test"]
            cmd = _web_test_cmd(base_cmd, test_files)
            repro[check_name] = "(cd web && " + shlex.join(cmd) + ")"
            try:
                res = subprocess.run(cmd, cwd=web_dir, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                     timeout=GATE_SECONDS)
            except subprocess.TimeoutExpired:
                failed[check_name] = f"no result in {GATE_SECONDS} s"
                failure_details[check_name] = [
                    {"check": check_name, "file": "", "test": "", "error": failed[check_name]}
                ]
            else:
                if res.returncode != 0:
                    lines = [line for line in (res.stdout + res.stderr).splitlines() if line.strip()]
                    failed[check_name] = ("\n".join(failing_tests(res.stdout) or lines[:5])
                                          or f"exit code {res.returncode}")
                    if hit := failing_test_files(res.stdout, test_files):
                        failed_files[check_name] = hit
                        repro[check_name] = "(cd web && " + shlex.join(_web_test_cmd(base_cmd, hit)) + ")"
                    failure_details[check_name] = web_failure_details(
                        check_name, res.stdout, res.stderr, test_files, failed[check_name])
                    tails.extend(lines[-20:])
        for check_name, script, wanted, seconds in (("web_lint", "lint", want_lint, GATE_SECONDS),
                                                    ("web_selfhost_api", WEB_SELFHOST_API_SCRIPT, want_selfhost_api,
                                                     WEB_SELFHOST_API_SECONDS)):
            if not wanted:
                continue
            ran.append(check_name)
            repro[check_name] = f"(cd web && npm run {script})"
            try:
                res = subprocess.run(["npm", "run", script], cwd=web_dir, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=seconds)
            except subprocess.TimeoutExpired:
                failed[check_name] = f"no result in {seconds} s"
                failure_details[check_name] = [
                    {"check": check_name, "file": "", "test": "", "error": failed[check_name]}
                ]
            else:
                if res.returncode != 0:
                    lines = [line for line in (res.stdout + res.stderr).splitlines() if line.strip()]
                    # node --test lists the failing tests last; the first lines are the build's.
                    failing = [line for line in lines if line.lstrip().startswith("✖")]
                    failed[check_name] = "\n".join((failing or lines)[:5]) or f"exit code {res.returncode}"
                    failure_details[check_name] = web_failure_details(
                        check_name, res.stdout, res.stderr, [], failed[check_name])
                    tails.extend(lines[-20:])
    return ran, failed, repro, "", "\n".join(tails[-30:]), reused, failed_files, failure_details


def run_web_checks(root: Path, base: str, only: set[str] | None = None, skip=frozenset(), every=False,
                   files: dict[str, list[str]] | None = None
                   ) -> tuple[list[str], dict[str, str], dict[str, str], str, str, list[str], dict[str, list[str]]]:
    """Compatibility wrapper returning ``run_web_checks_detailed`` without its structured failure details."""
    return run_web_checks_detailed(root, base, only=only, skip=skip, every=every, files=files)[:7]


def _ext_package_root(folder: Path) -> Path:
    """Prefer ``folder/extensions`` when it holds ``<pkg>/manifest.py`` packages; otherwise ``folder``."""
    nested = folder / "extensions"
    if nested.is_dir() and any(nested.glob("*/manifest.py")):
        return nested
    return folder


def _read_enabled_packages(folder: Path) -> list[str]:
    """Package names listed in ``enabled`` whose ``<pkg>/manifest.py`` exists (supporting ``extensions/`` layout)."""
    pkg_root = _ext_package_root(folder)
    enabled_file = pkg_root / "enabled" if (pkg_root / "enabled").is_file() else folder / "enabled"
    if not enabled_file.is_file():
        return []
    packages: list[str] = []
    try:
        lines = enabled_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in lines:
        name = raw.split("#", 1)[0].strip()
        if name and EXT_PACKAGE_RE.match(name) and (pkg_root / name / "manifest.py").is_file() and name not in packages:
            packages.append(name)
    return packages


def discover_extensions(root: Path, cwd=None) -> tuple[list[Path], list[str]]:
    """Locate companion extension checkout(s) on this machine without hardcoding names or scanning arbitrary trees.

    Returns ``(paths, packages)``, or ``([], [])`` on standalone core clones so open-source runs stay self-contained.
    """
    env_path = os.environ.get("COVEY_EXTENSION_PATH", "").strip()
    env_exts = os.environ.get("COVEY_EXTENSIONS")
    if env_path:
        raw_dirs = [Path(item).expanduser().resolve() for item in env_path.split(os.pathsep) if item.strip()]
        dirs = [_ext_package_root(item) for item in raw_dirs if item.is_dir()]
        if not dirs:
            return [], []
        if env_exts is not None:
            wanted = [item.strip() for item in env_exts.split(",") if item.strip()]
            packages = [pkg for pkg in wanted if any((folder / pkg / "manifest.py").is_file() for folder in dirs)]
            return (dirs, packages) if packages else ([], [])
        packages = []
        for raw_dir, folder in zip(raw_dirs, dirs):
            found = _read_enabled_packages(raw_dir) or [
                p.parent.name for p in sorted(folder.glob("*/manifest.py")) if EXT_PACKAGE_RE.match(p.parent.name)
            ]
            for pkg in found:
                if pkg not in packages:
                    packages.append(pkg)
        return (dirs, packages) if packages else ([], [])

    if env_exts == "":
        return [], []

    candidates: list[Path] = []
    seen: set[str] = set()

    def consider(folder: Path) -> None:
        try:
            resolved = folder.resolve()
        except OSError:
            return
        key = str(resolved)
        if key not in seen and resolved.is_dir():
            seen.add(key)
            candidates.append(resolved)

    hook_cmd = git("config", "--get", HOOK, cwd=cwd or root, check=False).strip()
    if hook_cmd:
        try:
            tokens = shlex.split(hook_cmd)
        except ValueError:
            tokens = []
        for token in tokens:
            if os.sep not in token and "/" not in token:
                continue
            probe = Path(token).expanduser()
            for ancestor in (probe, probe.parent, probe.parent.parent, probe.parent.parent.parent):
                consider(ancestor)

    common_raw = git("rev-parse", "--git-common-dir", cwd=cwd or root, check=False).strip()
    if common_raw:
        common = Path(common_raw)
        common = ((Path(cwd or root) / common).resolve() if not common.is_absolute() else common.resolve())
        main_clone = common.parent
        parent = main_clone.parent
        if parent.is_dir():
            try:
                siblings = sorted(parent.iterdir())
            except OSError:
                siblings = []
            for sib in siblings:
                if sib == main_clone or sib.name.startswith(".") or sib.name.endswith("-data"):
                    continue
                if sib.is_dir():
                    consider(sib)

    ext_dirs: list[Path] = []
    packages = []
    for cand in candidates:
        found = _read_enabled_packages(cand)
        if found:
            ext_dirs.append(_ext_package_root(cand))
            for pkg in found:
                if pkg not in packages:
                    packages.append(pkg)
    return ext_dirs, packages


def run_extension_checks(root: Path, cwd=None) -> tuple[dict, str, str]:
    """Run fast companion-extension import and core contract smoke checks against ``root``.

    Skips cleanly when no companion extension checkout exists (standalone open-source clone).
    Returns ``(summary_dict, error_summary, output_tail)``.
    """
    if not (root / "covey" / "core" / "extensions.py").is_file():
        return {"status": "skipped", "reason": "no_core_extensions"}, "", ""
    ext_dirs, packages = discover_extensions(root, cwd)
    if not ext_dirs or not packages:
        return {"status": "skipped", "reason": "no_companion_extension"}, "", ""

    began = time.monotonic()
    env = dict(os.environ)
    env["COVEY_EXTENSION_PATH"] = os.pathsep.join(str(folder) for folder in ext_dirs)
    env["COVEY_EXTENSIONS"] = ",".join(packages)
    env["PYTHONPATH"] = str(root)

    ran: list[str] = []
    failures: list[str] = []
    tails: list[str] = []

    ran.append("ext_import_smoke")
    try:
        res = subprocess.run([sys.executable, "-B", "-c", EXT_IMPORT_SNIPPET], cwd=root, env=env,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=EXT_SMOKE_SECONDS)
    except subprocess.TimeoutExpired:
        failures.append(f"ext_import_smoke: no result in {EXT_SMOKE_SECONDS} s")
    else:
        out = res.stdout + res.stderr
        lines = [line for line in out.splitlines() if line.strip()]
        if res.returncode != 0:
            failures.append("ext_import_smoke: " + ("; ".join(lines[-5:]) or f"exit code {res.returncode}"))
            tails.extend(lines[-25:])

    hook_test = root / "tests" / "test_extension_hooks.py"
    if not failures and hook_test.is_file():
        ran.append("test_extension_hooks")
        try:
            res = subprocess.run([sys.executable, "-B", "-m", "unittest", "test_extension_hooks"],
                                 cwd=root / "tests", env=env, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=EXT_SMOKE_SECONDS)
        except subprocess.TimeoutExpired:
            failures.append(f"test_extension_hooks: no result in {EXT_SMOKE_SECONDS} s")
        else:
            out = res.stdout + res.stderr
            lines = [line for line in out.splitlines() if line.strip()]
            if res.returncode not in (0, 5):
                bad = [line for line in lines if line.startswith(("FAIL:", "ERROR:"))]
                failures.append("test_extension_hooks: " + ("; ".join(bad[:5]) or "; ".join(lines[-5:]) or f"exit code {res.returncode}"))
                tails.extend(lines[-25:])

    elapsed = round(time.monotonic() - began, 2)
    err = " | ".join(failures)
    summary = {
        "status": "failed" if failures else "passed",
        "mode": "smoke",
        "packages": packages,
        "checks": ran,
        "elapsed_s": elapsed,
    }
    if failures:
        print(f"extension check FAILED ({elapsed:.2f}s, mode=smoke, packages={','.join(packages)}): {err}", flush=True)
    else:
        print(f"extension check passed ({elapsed:.2f}s, mode=smoke, packages={','.join(packages)}, checks={','.join(ran)})",
              flush=True)
    return summary, err, "\n".join(tails[-30:])


def host_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Return a child environment with an isolated agy sandbox HOME restored to the OS user's real home."""
    env = dict(os.environ if base is None else base)
    current = env.get("HOME")
    sandboxed = not current or not str(current).strip() or any(
        part.startswith(SANDBOX_HOME_PREFIXES) for part in Path(str(current)).parts
    )
    if sandboxed:
        try:
            pw_dir = pwd.getpwuid(os.getuid()).pw_dir
        except (KeyError, OSError):
            pw_dir = ""
        if pw_dir:
            env["HOME"] = pw_dir
    return env


def fire_hook(state, head, names, *, tested, cwd=None):
    """Start the HOOK command, if set, detached from the driver (which goes on with the next batch) in the clone's
    main checkout, its output appended to covey-land/hook.log. One that cannot start is a line in driver.log: the batch
    has landed all the same. Returns the process, or None."""
    command = git("config", "--get", HOOK, cwd=cwd, check=False).strip()
    if not command:
        return None
    fill = {"{commit}": head, "{batch}": ",".join(names), "{tested}": "1" if tested else "0"}
    try:
        args = shlex.split(command)
        for key, value in fill.items():
            args = [arg.replace(key, value) for arg in args]
        where = state.parent.parent  # <clone>/.git/covey-land -> the clone's main checkout.
        with open(state / "hook.log", "a") as log:
            log.write(f"{now()} {shlex.join(args)}\n")
            log.flush()
            return subprocess.Popen(args, cwd=where, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=host_env())
    except (OSError, ValueError) as error:
        print(f"land hook not started: {error}", flush=True)
        return None


def drive(cwd=None, why_prefix="批量合入") -> int:
    """Batches until the queue is empty; 0, or 0 at once when another driver runs."""
    state = home(cwd)
    lock = open(state / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another driver runs this queue")
        return 0
    try:
        while True:
            git("fetch", "-q", REMOTE, MAIN, cwd=cwd)
            base = git("rev-parse", f"{REMOTE}/{MAIN}", cwd=cwd).strip()
            entries = []
            for entry in queued(state):
                if is_ancestor(entry["commit"], base, cwd):
                    finish(state, entry, "merged", cwd=cwd, commit=base, note="已经在 main 上")
                elif not own_commits(entry, base, cwd):
                    finish(state, entry, "merged", cwd=cwd, commit=base, note="改动已经在 main 上")
                else:
                    entries.append(entry)
            if not entries:
                (state / "driver.json").unlink(missing_ok=True)
                return 0  # The hook for what landed starts on the way out (finally).
            pending = read(state / HOOK_PENDING)
            if pending and time.time() - pending["since"] >= HOOK_DEFER_SECONDS:
                say(f"the hook waited {HOOK_DEFER_SECONDS // 60} min for the queue to empty: it starts now")
                start_pending_hook(state, cwd)
            names = [entry["name"] for entry in entries]
            write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                          "phase": "assembling"})
            batch, applied = assemble(state, entries, base, cwd)
            if not applied:
                continue
            names = [entry["name"] for entry, _ in applied]
            why = f"{why_prefix}：{'、'.join(names)}"
            notes = {}
            say(f"batch {', '.join(names)} on {base[:8]}")
            # Quick checks first (seconds), each one failing sends its branch back before the minutes of the web
            # checks and the full suite run.
            write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                          "phase": "batch gates"})
            gate_env = _core_only_env({"PYTHONPATH": os.pathsep.join(filter(None, [str(batch), os.environ.get("PYTHONPATH")]))})
            _, taste_err, taste_tail = run_taste_check(batch, base, gate_env)
            if taste_err:
                write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                              "phase": "bisecting taste"})
                found = bisect_applied(batch, applied, lambda: run_taste_check(batch, base, gate_env)[1])
                if found:
                    index, detail = found
                    finish(state, applied[index][0], "kicked", cwd=cwd, reason="code_taste",
                           failed=["code_taste_check"], tail=taste_tail or detail,
                           note="整批合并复验时 code_taste_check --strict 未通过，二分下来是这个分支带进来的；修好后重新交卷")
                    continue
                git("checkout", "-q", "--detach", "-f", applied[-1][1], cwd=batch)
            write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                          "phase": "extension check"})
            ext_summary, ext_err, ext_tail = run_extension_checks(batch, cwd)
            if ext_summary.get("status") != "skipped":
                notes["ext_check"] = ext_summary
            if ext_err:
                git("checkout", "-q", "--detach", "-f", base, cwd=batch)
                _, base_ext_err, _ = run_extension_checks(batch, cwd)
                if base_ext_err:
                    notes["mains_own_ext"] = base_ext_err
                    git("checkout", "-q", "--detach", "-f", applied[-1][1], cwd=batch)
                else:
                    write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                                  "phase": "bisecting extension"})
                    found = bisect_applied(batch, applied, lambda: run_extension_checks(batch, cwd)[1])
                    if found:
                        index, detail = found
                        finish(state, applied[index][0], "kicked", cwd=cwd, reason="extension",
                               failed=["extension_smoke"], tail=ext_tail or detail,
                               note="整批合并复验时扩展校验未通过，二分下来是这个分支带进来的；修好后重新交卷")
                        continue
                    git("checkout", "-q", "--detach", "-f", applied[-1][1], cwd=batch)
            write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                          "phase": "web checks"})
            web_began = time.monotonic()
            web_ran, web_failed, _, web_env_err, web_tail, web_reused, _, web_details = (
                run_web_checks_detailed(batch, base, skip=reusable_web_checks(batch, applied))
            )
            if web_reused:
                notes["web_reused"] = web_reused
                say(f"web checks passed at hand-in on the same inputs, not run again: {', '.join(web_reused)}")
            if web_ran:
                say(f"web checks run: {', '.join(web_ran)}")
            if web_env_err:
                touched_web = [entry for entry, _ in applied
                               if git("diff", "--name-only", f"{base}...{entry['commit']}", "--",
                                      "web", *WEB_BRIDGE_GUARD_PATHS, *WEB_SELFHOST_API_PATHS, cwd=cwd, check=False).strip()]
                for entry in (touched_web or [entry for entry, _ in applied]):
                    finish(state, entry, "kicked", cwd=cwd, reason="web_env", failed=["web_env"],
                           tail=web_tail or web_env_err, note=web_env_err)
                continue
            if web_failed:
                failed_kinds = set(web_failed)
                git("checkout", "-q", "--detach", "-f", base, cwd=batch)
                on_main_web = run_web_checks_detailed(batch, base, only=failed_kinds)[1]
                if failed_kinds & set(on_main_web):
                    notes["mains_own_web"] = sorted(failed_kinds & set(on_main_web))
                remaining_web = failed_kinds - set(on_main_web)
                if remaining_web:
                    write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                                  "phase": "bisecting web"})
                    found = bisect_applied(
                        batch, applied,
                        lambda: set(run_web_checks_detailed(batch, base, only=remaining_web)[1]),
                    )
                    if found:
                        index, breaks = found
                        finish(state, applied[index][0], "kicked", cwd=cwd, reason="web", failed=sorted(breaks),
                               tail=web_tail, note="整批合并复验时前端门禁未通过，二分下来是这个分支带进来的；修好后重新交卷")
                        continue
                    web_flaky_details = [
                        item
                        for check_name in sorted(remaining_web)
                        for item in (web_details.get(check_name)
                                     or [{"check": check_name, "file": "", "test": "", "error": clip_text(web_failed[check_name])}])
                    ]
                    web_flaky = list(dict.fromkeys(format_flaky_item(item) for item in web_flaky_details))
                    notes["flaky"] = list(dict.fromkeys([*notes.get("flaky", ()), *web_flaky]))
                    notes["flaky_details"] = [*notes.get("flaky_details", ()), *web_flaky_details]
                    for item in web_flaky_details[:FAILED_SHOWN]:
                        err = f": {item['error']}" if item.get("error") else ""
                        say(f"flaky web check passed on rerun ({format_flaky_item(item)}){err}")
                    if len(web_flaky_details) > FAILED_SHOWN:
                        say(f"…and {len(web_flaky_details) - FAILED_SHOWN} more flaky web failures")
                    record_flaky_ledger(state, LEDGER, batch, why, "web_check", sorted(remaining_web),
                                        web_flaky_details, time.monotonic() - web_began)
                git("checkout", "-q", "--detach", "-f", applied[-1][1], cwd=batch)
            write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                          "phase": "full suite"})
            passed, failed, tail = suite(batch, why, base=base)
            retried_names, retried_details = parse_python_retried(tail)
            if retried_names:
                notes["flaky"] = list(dict.fromkeys([*notes.get("flaky", ()), *retried_names]))
                notes["flaky_details"] = [*notes.get("flaky_details", ()), *retried_details]
                for item in retried_details[:FAILED_SHOWN]:
                    err = f": {item['error']}" if item.get("error") else ""
                    say(f"flaky test passed on retry ({format_flaky_item(item)}){err}")
                if len(retried_details) > FAILED_SHOWN:
                    say(f"…and {len(retried_details) - FAILED_SHOWN} more flaky tests")
            if not passed:
                if not failed:  # Red without a test id (a crash before any test): the batch cannot land.
                    for entry, _ in applied:
                        finish(state, entry, "kicked", cwd=cwd, reason="red", tail=tail,
                               note="整批全量红了，但认不出是哪个测试；单独跑全量看看")
                    continue
                git("checkout", "-q", "--detach", "-f", base, cwd=batch)
                _, on_main, _ = suite(batch, f"{why}：main 本身", modules(failed))
                if failed & on_main:
                    notes["mains_own"] = sorted(failed & on_main)
                failed -= on_main
                if failed:
                    write(state / "driver.json", {"pid": os.getpid(), "at": now(), "base": base, "batch": names,
                                                  "phase": "bisecting"})
                    found = culprit(batch, applied, failed, why)
                    if found:
                        index, breaks = found
                        finish(state, applied[index][0], "kicked", cwd=cwd, reason="tests", failed=sorted(breaks),
                               tail=tail, note="整批全量里这些测试失败，二分下来是这个分支带进来的；修好后重新交卷")
                        continue
                    chance_list = sorted(failed)
                    chance_details = python_failure_details(tail, chance_list)
                    notes["flaky"] = list(dict.fromkeys([*notes.get("flaky", ()), *chance_list]))
                    if chance_details:
                        notes["flaky_details"] = [*notes.get("flaky_details", ()), *chance_details]
                        for item in chance_details[:FAILED_SHOWN]:
                            err = f": {item['error']}" if item.get("error") else ""
                            say(f"flaky test passed on bisect rerun ({format_flaky_item(item)}){err}")
                        if len(chance_details) > FAILED_SHOWN:
                            say(f"…and {len(chance_details) - FAILED_SHOWN} more flaky tests")
                        # test_map.py already logged the failed full run to LEDGER; do not append a duplicate flaky row.
                git("checkout", "-q", "--detach", "-f", applied[-1][1], cwd=batch)
            if git("status", "--porcelain", "--", MAP, cwd=batch).strip():
                git("add", "--", MAP, cwd=batch)
                git("commit", "-q", "-m", f"Test map rebuilt for the batch of {', '.join(names)}", cwd=batch)
            landed = push(batch, base, cwd, why)
            if not landed:
                print("main moved under the batch, and moving it over did not hold: the batch starts again", flush=True)
                continue
            head, moved_onto = landed
            for entry, commit in applied:  # Moved onto a newer main, the entries' own commits have new ids.
                finish(state, entry, "merged", cwd=cwd, commit=head if moved_onto else commit, batch=names,
                       **({**notes, "moved_onto_newer_main": True} if moved_onto else notes))
            earlier = read(state / HOOK_PENDING) or {"batch": [], "since": time.time()}
            write(state / HOOK_PENDING, {"commit": head, "batch": earlier["batch"] + names,
                                         "tested": passed and not moved_onto, "since": earlier["since"]})
            if waiting := queued(state):
                say(f"landed {head[:8]}; the hook waits for the {len(waiting)} branch(es) queued meanwhile: "
                    "the last batch of the run starts it")
    finally:
        start_pending_hook(state, cwd)
        with contextlib.suppress(OSError):
            fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def start_pending_hook(state: Path, cwd=None) -> None:
    """Start the hook for what landed since it last started (HOOK_PENDING), if anything did: main's head then, all those
    batches' names. The file goes once the hook is started, so a driver stopped before that leaves it to the next."""
    pending = read(state / HOOK_PENDING)
    if not pending:
        return
    fire_hook(state, pending["commit"], pending["batch"], tested=pending["tested"], cwd=cwd)
    (state / HOOK_PENDING).unlink(missing_ok=True)


def changed(old, new, cwd) -> set[str]:
    return set(git("diff", "--name-only", old, new, cwd=cwd).split()) - {MAP}


def push(batch: Path, base: str, cwd, why: str, tries=3) -> tuple[str, bool] | None:
    """Push the batch to main -> (the main commit it is now, whether it was moved). Main having moved meanwhile, the
    batch is moved onto it and pushed: its own files are as tested, the others as their authors tested them (its map
    commit is left to the next batch); where both changed the same files, the tests the batch's changes select run
    again on the new main first. None when the move conflicts or those tests fail: the batch starts again."""
    moved_onto = False
    for _ in range(tries):
        if subprocess.run(["git", "push", "-q", REMOTE, f"HEAD:{MAIN}"], cwd=batch, capture_output=True).returncode == 0:
            return git("rev-parse", "HEAD", cwd=batch).strip(), moved_onto
        git("fetch", "-q", REMOTE, MAIN, cwd=cwd)
        moved = git("rev-parse", f"{REMOTE}/{MAIN}", cwd=cwd).strip()
        both = changed(base, moved, cwd) & changed(base, "HEAD", batch)
        if git("log", "-1", "--format=%s", cwd=batch).startswith("Test map rebuilt for the batch"):
            git("reset", "-q", "--hard", "HEAD~1", cwd=batch)
        rebased = subprocess.run(["git", "rebase", "-q", "--onto", moved, base], cwd=batch, capture_output=True,
                                 text=True, env={**os.environ, "GIT_EDITOR": "true"})
        if rebased.returncode:
            git("rebase", "--abort", cwd=batch, check=False)
            return None
        if both:  # Quick checks first, as in drive.
            gate_env = _core_only_env({"PYTHONPATH": os.pathsep.join(filter(None, [str(batch), os.environ.get("PYTHONPATH")]))})
            if run_taste_check(batch, moved, gate_env)[1] or run_extension_checks(batch, cwd)[1]:
                return None
            _, web_failed, _, web_env_err, _, _, _ = run_web_checks(batch, moved)
            if web_failed or web_env_err:
                return None
            shown = "、".join(sorted(both)[:3]) + (f" 等 {len(both)} 个文件" if len(both) > 3 else "")
            if not suite(batch, f"{why}：搬到新 main（同改了 {shown}）", diff=moved)[0]:
                return None
        base, moved_onto = moved, True
    return None


# --- commands -------------------------------------------------------------------------------------------------------


def current_name(cwd=None) -> str:
    branch = git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd).strip()
    if branch == "HEAD":
        raise LandError("HEAD is detached: hand in from a branch")
    return name_of(branch)


def driver_alive(state: Path) -> bool:
    try:
        with open(state / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def start_driver(state: Path, cwd=None) -> None:
    if driver_alive(state):
        return
    log = open(state / "driver.log", "a")
    subprocess.Popen([sys.executable, "-B", str(SCRIPT), "drive"], cwd=cwd or os.getcwd(), stdin=subprocess.DEVNULL,
                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=host_env())
    log.close()


def web_record(root: Path) -> dict:
    """What a web check's result depends on at ``root``'s HEAD (WEB_CHECK_INPUTS; the others: ``tree``, the whole of it),
    with the lock file's sha256 and node's version."""
    lock = root / "web" / "package-lock.json"
    node = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("node") else ""
    selfhost_api = git("ls-tree", "HEAD", "--", "web", *WEB_ANSWER_PATHS, cwd=root)
    return {"web_tree": git("rev-parse", "HEAD:web", cwd=root, check=False).strip(),
            "selfhost_api_tree": hashlib.sha256(selfhost_api.encode()).hexdigest(),
            "tree": git("rev-parse", "HEAD^{tree}", cwd=root).strip(),
            "lock": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file() else "", "node": node}


def reusable_web_checks(batch: Path, applied) -> set[str]:
    """The web checks a branch of the batch passed at hand-in (its queue entry's ``web_checks``) on the inputs the batch
    has now: those the driver does not run again."""
    here = web_record(batch)
    if not here["node"] or not here["web_tree"]:
        return set()
    reused = set()
    for entry, _ in applied:
        done = entry.get("web_checks")  # None: no web check ran at hand-in, or an older land.py queued it.
        if not done or (done["node"], done["lock"]) != (here["node"], here["lock"]):
            continue
        for check in done["passed"]:
            key = WEB_CHECK_INPUTS.get(check, "tree")
            if done.get(key) == here[key]:  # None: queued by a land.py that did not record it.
                reused.add(check)
    return reused


def word_list(root: Path) -> str:
    """The deployment's internal-word list (PRIVACY_LIST), '' for none."""
    return os.environ.get(PRIVACY_ENV) or git("config", "--get", PRIVACY_LIST, cwd=root, check=False).strip()


def quick_checks(root: Path, base_ref: str, cwd=None) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """GATE's modules, the internal-word check of the changed files, the extension smoke and code_taste_check --strict in
    the worktree ``root`` -> (what ran, what failed: why, the commands that reproduce a failure)."""
    names = [name for name in GATE if (root / "tests" / f"{name}.py").is_file()]
    env = _core_only_env({"PYTHONPATH": os.pathsep.join(filter(None, [str(root), os.environ.get("PYTHONPATH")]))})
    runs = [subprocess.Popen([sys.executable, "-B", "-m", "unittest", name], cwd=root / "tests", env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for name in names]
    ran = list(names)
    failed: dict[str, str] = {}
    repro: dict[str, str] = {}
    ran_privacy, privacy_err, privacy_repro = run_privacy_words(root, base_ref, env, word_list(root))
    if ran_privacy:
        ran.append("privacy_check --since")
        if privacy_err:
            failed["privacy_check"] = privacy_err
            repro["privacy_check"] = privacy_repro

    ext_summary, ext_err, _ = run_extension_checks(root, cwd)
    if ext_summary.get("status") != "skipped":
        ran.append(f"extension_smoke({','.join(ext_summary['packages'])})")
        if ext_err:
            failed["extension_smoke"] = ext_err

    ran_taste, taste_err, _ = run_taste_check(root, base_ref, env)
    if ran_taste:
        ran.append("code_taste_check")
        if taste_err:
            failed["code_taste_check"] = taste_err
            repro["code_taste_check"] = f"python3 -B scripts/code_taste_check.py --base {base_ref} --strict"

    for name, run in zip(names, runs):
        try:
            out, _ = run.communicate(timeout=GATE_SECONDS)
        except subprocess.TimeoutExpired:
            run.kill()
            out, _ = run.communicate()
            failed[name] = f"no result in {GATE_SECONDS} s"
        else:
            if run.returncode in (0, 5):  # 5: no tests in it (unittest on Python 3.12+), nothing failed.
                continue
            lines = [line for line in out.splitlines() if line.startswith(("FAIL:", "ERROR:"))]
            failed[name] = "\n".join(lines) or (out.strip().splitlines() or ["failed"])[-1]
        repro[name] = f"python3 -B scripts/test_map.py run --why ... tests/{name}.py"
    return ran, failed, repro


def told(failed: dict[str, str]) -> str:
    """``failed`` (name: why, a line each) in one line for a hand-in or a check that did not pass."""
    parts = []
    for name, why in failed.items():
        lines = why.splitlines()
        more = f" …and {len(lines) - FAILED_SHOWN} more" if len(lines) > FAILED_SHOWN else ""
        parts.append(f"{name}: {'; '.join(lines[:FAILED_SHOWN])}{more}")
    return " | ".join(parts)


def gate(cwd=None) -> dict | None:
    """Run ``quick_checks`` in the branch's worktree, then, when they all passed, the conditional web/ checks (minutes, not
    seconds: a branch that fails a quick check does not wait for them). -> the web checks' record for the queue entry
    (``web_record`` and ``passed``), None when none ran."""
    root = Path(git("rev-parse", "--show-toplevel", cwd=cwd).strip())
    base_ref = f"{REMOTE}/{MAIN}"
    web_wanted = any(web_trigger_scope(root, base_ref))
    if (not any((root / "tests" / f"{name}.py").is_file() for name in GATE)
            and not (root / "scripts" / "code_taste_check.py").is_file()
            and not (word_list(root) and (root / "scripts" / "privacy_check.py").is_file())
            and not extensions_key(root, cwd)["packages"]
            and not (web_wanted and (root / "web" / "scripts").is_dir())):
        return None

    def refuse(failed, repro, later=""):
        again = f" (reproduce with `{' && '.join(repro.values())}`, fix, commit, hand in again)" if repro else ""
        raise LandError(f"the hand-in checks failed, nothing was queued{again}{later}: {told(failed)}")

    ran, failed, repro = quick_checks(root, base_ref, cwd)
    if failed:
        refuse(failed, repro, "; the web checks did not run yet" if web_wanted else "")
    web_ran, web_failed, web_repro, web_env_err, _, _, _ = run_web_checks(root, base_ref)
    if web_env_err:
        web_failed = {"web_env": web_env_err, **web_failed}
    if web_failed:
        refuse(web_failed, {name: command for name, command in web_repro.items() if name in web_failed})
    print(f"hand-in checks passed: {', '.join(ran + web_ran)}", flush=True)
    return {**web_record(root), "passed": web_ran} if web_ran else None


def committed(cwd=None) -> str:
    """The branch's commit, everything in its worktree committed (the map aside), after fetching main."""
    dirty = [line for line in git("status", "--porcelain", cwd=cwd).splitlines() if line[3:] != MAP]
    if dirty:
        raise LandError("uncommitted changes (commit them first): " + "; ".join(dirty[:5]))
    git("fetch", "-q", REMOTE, MAIN, cwd=cwd)
    return git("rev-parse", "HEAD", cwd=cwd).strip()


def words_digest(root: Path) -> str:
    """What the internal-word list says now, '' for none (a configured path whose file is missing gets a non-empty
    sentinel so it never matches an unconfigured check): a check that passed another list is run again."""
    path = word_list(root)
    if not path:
        return ""
    file = Path(path)
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else f"missing:{path}"


def extensions_key(root: Path, cwd=None) -> dict[str, list[str]]:
    """Companion extensions active for ``root`` now: a check run with a different set (e.g. COVEY_EXTENSIONS='') is not
    reused."""
    if not (root / "covey" / "core" / "extensions.py").is_file():
        return {"dirs": [], "packages": []}
    dirs, packages = discover_extensions(root, cwd)
    return {"dirs": [str(folder) for folder in dirs], "packages": list(packages)}


@contextlib.contextmanager
def checkout_at(state: Path, commit: str, cwd=None):
    """A throwaway worktree on ``commit``, to see what fails there without the branch."""
    path = Path(tempfile.mkdtemp(prefix="main-", dir=state / CHECKS))
    try:
        git("worktree", "add", "-q", "--detach", "-f", str(path), commit, cwd=cwd)
        yield path
    finally:
        git("worktree", "remove", "--force", str(path), cwd=cwd, check=False)
        shutil.rmtree(path, ignore_errors=True)


def split_failures(here: dict[str, str], there: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """``here`` (name: why) without what fails ``there`` too -> (it, what was taken out). Tests are compared one by one
    (their names are the lines of why), another check as one."""
    left, taken = {}, []
    for name, why in here.items():
        if name not in there:
            left[name] = why
        elif name not in (*GATE, *WEB_TEST_CHECKS):
            taken.append(name)
        else:
            known = set(there[name].splitlines())
            taken += [line for line in why.splitlines() if line in known]
            if new := [line for line in why.splitlines() if line not in known]:
                left[name] = "\n".join(new)
    return left, taken


def check_quick(root: Path, fork: str, state: Path, cwd=None) -> dict:
    """``check``'s part "quick": what a hand-in runs first (``quick_checks``)."""
    ran, failed, repro = quick_checks(root, f"{REMOTE}/{MAIN}", cwd)
    # The word and taste checks look at what the branch changed: what they find is never main's.
    own = {name: why for name, why in failed.items() if name in (*GATE, "extension_smoke")}
    mains: list[str] = []
    if own:
        with checkout_at(state, fork, cwd) as main:
            left, mains = split_failures(own, quick_checks(main, fork, cwd)[1])
        failed = {name: left.get(name, why) for name, why in failed.items() if name in left or name not in own}
    return {"ran": ran, "failed": failed, "repro": {name: repro[name] for name in failed if name in repro},
            "mains_own": mains}


def check_tests(root: Path, fork: str, state: Path, cwd=None) -> dict:
    """``check``'s part "tests": the test modules the branch's changes select, never the full suite (the batch runs it)."""
    why = f"送审前检查：{git('log', '-1', '--format=%s', cwd=root).strip()}"
    passed, failed, tail = suite(root, why, diff=fork, ledger=CHECK_LEDGER, never_full=True)
    retried_names, retried_details = parse_python_retried(tail)
    if passed or not failed:  # Red without a test's name (a crash before any test): only the output tells.
        why_red = {} if passed else {"tests": "\n".join(tail.splitlines()[-FAILED_SHOWN:])}
        return {"ran": ["affected tests"], "failed": why_red, "repro": {}, "mains_own": [],
                **({"flaky": retried_names, "flaky_details": retried_details} if retried_names else {})}
    on_main = set()
    with checkout_at(state, fork, cwd) as main:
        if paths := [path for path in modules(failed) if (main / path).is_file()]:
            on_main = suite(main, f"{why}：main 本身", paths, ledger=CHECK_LEDGER, never_full=True)[1]
    left, chance = sorted(failed - on_main), []
    if left and len(modules(left)) <= RETRIED < len(modules(failed)):  # Not run again there: main's own were too many.
        again = suite(root, f"{why}：扣掉 main 的再跑一次", modules(left), ledger=CHECK_LEDGER, never_full=True)[1]
        left, chance = [test for test in left if test in again], [test for test in left if test not in again]
    chance_details = python_failure_details(tail, chance)
    # test_map.py already recorded the initial failing run in CHECK_LEDGER; avoid double-counting in `test_map.py flaky`.
    flaky_names = list(dict.fromkeys([*retried_names, *chance]))
    flaky_details = [*retried_details, *chance_details]
    return {"ran": ["affected tests"], "failed": {"tests": "\n".join(left)} if left else {},
            "repro": {"tests": f"python3 -B scripts/test_map.py run --why ... {' '.join(modules(left))}"} if left else {},
            "mains_own": sorted(failed & on_main), "flaky": flaky_names,
            **({"flaky_details": flaky_details} if flaky_details else {})}


def check_web(root: Path, fork: str, state: Path, cwd=None) -> dict:
    """``check``'s part "web": the hand-in's web checks, with every web test file. What fails runs once more (only the
    failed test files when node named them, as test_map.py does with a few failed modules), then where the branch left
    main."""
    base_ref = f"{REMOTE}/{MAIN}"
    began = time.monotonic()
    ran, failed, repro, env_err, _, _, failed_files, first_details = run_web_checks_detailed(root, base_ref, every=True)
    if env_err:
        return {"ran": ran, "failed": {"web_env": env_err}, "repro": {}, "mains_own": []}
    first, mains, again_err = failed, [], ""
    second_details: dict[str, list[dict[str, str]]] = {}
    if first:
        _, failed, repro_again, again_err, _, _, failed_files, second_details = run_web_checks_detailed(
            root, base_ref, only=set(first), every=True, files=failed_files)
        if again_err:
            failed = {"web_env": again_err, **failed}
        repro.update(repro_again)
    red = set(failed)
    flaky_details: list[dict[str, str]] = []
    if first and not again_err:
        for name in first:
            items = first_details.get(name) or [{"check": name, "file": "", "test": "", "error": clip_text(first[name])}]
            if name not in red:
                flaky_details.extend(items)
            elif name in WEB_TEST_CHECKS:
                second_items = second_details.get(name, ())
                # Only treat subset passes as flaky when the rerun actually identified failing files/cases
                # (never on a rerun timeout or unparsed crash where file == "" and test == "").
                if second_items and all(item["file"] or item["test"] for item in second_items):
                    still_keys = {(item["file"], item["test"])
                                  for item in second_items if item["test"]}
                    still_nameless_tests = {item["test"]
                                            for item in second_items if not item["file"] and item["test"]}
                    still_whole_files = {item["file"]
                                         for item in second_items if item["file"] and not item["test"]}
                    for item in items:
                        item_file = item["file"]
                        item_test = item["test"]
                        if not item_file and not item_test:
                            continue
                        if item_file and item_file in still_whole_files:
                            continue
                        if item_test:
                            if item_file:
                                if (item_file, item_test) in still_keys or item_test in still_nameless_tests:
                                    continue
                            elif any(s_test == item_test for _, s_test in still_keys) or item_test in still_nameless_tests:
                                continue
                        elif any(s["file"] == item_file for s in second_items):
                            continue
                        flaky_details.append(item)
    flaky_names = list(dict.fromkeys(format_flaky_item(item) for item in flaky_details))
    if flaky_details:
        why = f"送审前检查：{git('log', '-1', '--format=%s', cwd=root).strip()}"
        record_flaky_ledger(state, CHECK_LEDGER, root, why, "web_check",
                            sorted({item["check"] for item in flaky_details}), flaky_details, time.monotonic() - began)
    if red:
        with checkout_at(state, fork, cwd) as main:
            on_main = run_web_checks_detailed(main, fork, only=red, every=True, files=failed_files)[1]
            failed, mains = split_failures(failed, on_main)
    return {"ran": ran, "failed": failed, "repro": {name: repro[name] for name in failed if name in repro},
            "mains_own": mains, "flaky": flaky_names,
            **({"flaky_details": flaky_details} if flaky_details else {}),
            "web_checks": {**web_record(root), "passed": [name for name in ran if name not in red]} if ran else None}


def passed_check(state: Path, root: Path, commit: str, cwd=None) -> dict | None:
    """What ``check`` kept of ``commit`` when it passed on the same fork, internal-word list and companion extensions as
    now, else None."""
    kept = read(state / CHECKS / f"{commit}.json")
    if not kept or kept.get("state") != PASSED:
        return None
    fork = git("merge-base", f"{REMOTE}/{MAIN}", commit, cwd=root).strip()
    want = (fork, words_digest(root), extensions_key(root, cwd or root))
    return kept if (kept.get("fork"), kept.get("words"), kept.get("extensions")) == want else None


def check(cwd=None) -> int:
    """Before review: what a hand-in checks, the tests the branch's changes select, and all of web/'s when it changed
    web/. -> 0 passed, 1 not. Kept by commit (CHECKS) part by part, so a run cut short goes on where it stopped and a part
    that passed is not run again. Every part runs whatever the ones before found: one run names all there is to fix."""
    state = home(cwd)
    root = Path(git("rev-parse", "--show-toplevel", cwd=cwd).strip())
    commit = committed(cwd)
    fork = git("merge-base", f"{REMOTE}/{MAIN}", commit, cwd=cwd).strip()
    if fork == commit:
        raise LandError(f"nothing to check: {REMOTE}/{MAIN} has every commit of this branch")
    path, words, exts = state / CHECKS / f"{commit}.json", words_digest(root), extensions_key(root, cwd)
    kept = read(path) or {}
    same = (kept.get("fork"), kept.get("words"), kept.get("extensions")) == (fork, words, exts)
    parts = {name: part for name, part in kept["parts"].items() if not part["failed"]} if same else {}
    for name, run in (("quick", check_quick), ("tests", check_tests), ("web", check_web)):
        if name in parts:
            print(f"{name}: passed on {commit[:8]} before, not run again", flush=True)
        else:
            began = time.monotonic()
            part = run(root, fork, state, cwd)
            parts[name] = {**part, "seconds": round(time.monotonic() - began)}
            found = f"FAILED {told(part['failed'])}" if part["failed"] else "passed" if part["ran"] else "nothing to run"
            print(f"{name}: {found} ({parts[name]['seconds']} s)", flush=True)
        failed = {key: why for part in parts.values() for key, why in part["failed"].items()}
        done = PASSED if len(parts) == 3 else UNFINISHED
        write(path, {"commit": commit, "fork": fork, "words": words, "extensions": exts, "at": now(),
                     "state": NOT_PASSED if failed else done, "failed": list(failed), "parts": parts})
    for name, words_of in (("mains_own", "fails where the branch left main too, not held against it"),
                           ("flaky", "failed once and passed when run again")):
        if named := [item for part in parts.values() for item in part.get(name, ())]:
            print(f"{words_of}: {', '.join(named)}")
    if details := [item for part in parts.values() for item in part.get("flaky_details", ())]:
        for item in details[:FAILED_SHOWN]:
            label = format_flaky_item(item)
            err = item.get("error", "")
            print(f"  flaky detail ({label}): {err}" if err else f"  flaky detail ({label})")
        if len(details) > FAILED_SHOWN:
            print(f"  …and {len(details) - FAILED_SHOWN} more flaky details")
    if failed:
        repro = [command for part in parts.values() for command in part["repro"].values()]
        print(f"check FAILED on {commit[:8]}: {', '.join(failed)}. Fix, commit and run it again"
              + (f"; to reproduce: {' && '.join(repro)}" if repro else ""))
        return 1
    print(f"check passed on {commit[:8]}: ready for review; submit takes this result for the same commit")
    return 0


def submit(why: str, wait_seconds: int, cwd=None, spawn=True) -> int:
    state, name = home(cwd), current_name(cwd)
    commit = committed(cwd)
    entry = {"name": name, "branch": git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd).strip(), "commit": commit,
             "why": why, "at": now(), "worktree": str(Path(cwd or os.getcwd()).resolve())}
    if git("rev-list", "--merges", f"{REMOTE}/{MAIN}..HEAD", cwd=cwd).strip():
        raise LandError("the branch has merge commits: rebase it on origin/main instead")
    if not own_commits(entry, f"{REMOTE}/{MAIN}", cwd):
        raise LandError(f"nothing to land: {name} has no commit that {REMOTE}/{MAIN} lacks")
    checked = passed_check(state, Path(git("rev-parse", "--show-toplevel", cwd=cwd).strip()), commit, cwd)
    if checked:
        print(f"checked before review at {checked['at']}: the hand-in checks do not run again on {commit[:8]}", flush=True)
    web_checks = checked["parts"]["web"].get("web_checks") if checked else gate(cwd)
    if web_checks:  # The driver does not run these again on the same inputs (reusable_web_checks).
        entry["web_checks"] = web_checks
    with queue_lock(state):
        git("update-ref", f"refs/land/{name}", commit, cwd=cwd)
        (state / "results" / f"{name}.json").unlink(missing_ok=True)
        write(state / "queue" / f"{name}.json", entry)
    print(f"handed in {name} at {commit[:8]} ({len(queued(state))} in the queue)")
    if spawn:
        start_driver(state, cwd)
    return wait(name, wait_seconds, cwd)


def wait(name: str | None, seconds: int, cwd=None) -> int:
    """0 merged, 1 sent back, 3 not decided yet (wait again)."""
    state, name = home(cwd), name or current_name(cwd)
    deadline, said = time.monotonic() + seconds, None
    while True:
        result = read(state / "results" / f"{name}.json")
        if result:
            print(json.dumps(result, ensure_ascii=False, indent=1))
            return 0 if result["state"] == "merged" else 1
        driver = read(state / "driver.json") or {}
        line = (f"{name}: in the batch ({driver.get('phase')}: {', '.join(driver.get('batch', []))})"
                if name in driver.get("batch", []) else f"{name}: queued")
        if line != said:
            print(line, flush=True)
            said = line
        if not (state / "queue" / f"{name}.json").exists():
            print(f"{name}: not in the queue and no result: hand it in with submit")
            return 1
        if time.monotonic() >= deadline:
            print(f"{name}: not decided yet; `python3 -B scripts/land.py wait {name}` waits again")
            return 3
        if not driver_alive(state):
            start_driver(state, cwd)
        time.sleep(5)


def status(cwd=None) -> int:
    state = home(cwd)
    driver = read(state / "driver.json")
    print(f"driver: {'running ' + json.dumps(driver, ensure_ascii=False) if driver_alive(state) and driver else 'none'}")
    for entry in queued(state):
        print(f"queued  {entry['at']}  {entry['name']}  {entry['commit'][:8]}  {entry.get('why', '')}")
    results = sorted((read(path) or {} for path in (state / "results").glob("*.json")),
                     key=lambda result: result.get("at", ""), reverse=True)
    for result in results[:10]:
        print(f"{result.get('state', '?'):7} {result.get('at', '')}  {result.get('name')}  "
              f"{(result.get('commit') or '')[:8]}  {result.get('reason', '')}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="before review: the hand-in checks and the tests this branch's changes select")
    hand_in = commands.add_parser("submit", help="hand this worktree's branch in and wait for its batch")
    hand_in.add_argument("--why", required=True, help="what the branch changes (goes to the ledger)")
    hand_in.add_argument("--wait", type=int, default=WAIT, help=f"seconds to wait for the result (default {WAIT})")
    waiting = commands.add_parser("wait", help="wait for a branch handed in")
    waiting.add_argument("name", nargs="?", help="its name (default: this worktree's branch)")
    waiting.add_argument("--wait", type=int, default=WAIT, help=f"seconds to wait (default {WAIT})")
    commands.add_parser("status", help="the queue, the batch running and the latest results")
    commands.add_parser("drive", help="run the queue's batches until it is empty (submit starts this)")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            return check()
        if args.command == "submit":
            return submit(args.why, args.wait)
        if args.command == "wait":
            return wait(args.name, args.wait)
        if args.command == "status":
            return status()
        return drive()
    except LandError as error:
        print(f"land: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
