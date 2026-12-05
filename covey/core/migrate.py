"""One-time migrations of old records, so the code that reads records needs no compat branch for them.

``migrate`` runs at the Bridge's start before any event is handled (app/unified.py) and in maintenance
``--apply`` (core/maintenance.py ``maintain``), so a deployer who skips releases is migrated before any reader
runs. Each step is marked done in <state>/migrations.json once every record it touches is done; from then on
it is one read of that file. Until then it runs again from the top: each file is written whole (an atomic
replace) under the lock its writer holds, and only when it is still missing, so a run cut short resumes where
it stopped. Nobody sees a change: the records keep what older releases read.

- desk-retire: a front-desk topic (前台话题: one the butler opened with main-thread.json's desk_topics on in
  an older release, registered by an empty file <state>/main-thread/desk/<topic_id>) is frozen: its topic.json gets
  ``retired: "desk"`` (core/topics.py retired_topic), every field it had kept, and nothing goes into it from then on
  (core/topics.py retired_topic). The registry stays as it is; no current release adds to it.
- project-joined: a project's record says when each member topic came in (``joined``, core/projects.py add_member).
  An older record has none: a member gets the start of its first task the 专项卡 counted (``token_jobs``:
  the tasks that ended once it was in). With none counted, no task of it has ended since it came in: it gets the time of the
  migration, unless ``token_jobs`` is full (its oldest keys dropped), then the project's ``created_at``. The web page's
  专项报告 counts a member's turns from then, as the 专项卡 does; without it the turns of members from before they came in
  were counted too.
- memory_v2 (docs/operations.md 记忆的存储与迁移, ``RECURRING``): the global memory an older release keeps (principles.json,
  knowledge/) taken into memory/global.json and 待审核 once (core/memstore.py import_legacy, until ``imported``), and each
  changed project's lines given their codes. A lead's line puts nothing in 待审核 any more: what an earlier run kept a rule
  stays one (负责人记的). The first run copies those files to backups/memory-v2-<time>/ first. What a release from before
  memory_v2 writes to principles.json or knowledge/ after a rollback is not taken again. Each start compares a few stats
  (each project's memory.json) with what the last run saw and runs again only when one changed. No topic directory is
  read: a topic's lines get their codes the first time something reads them.
- retired-topics: a topic bound to a removed Harness (core/roster.py RETIRED) gets ``retired: "harness"`` in its topic.json, one
  on a removed provider's model (core/providers.py RETIRED_PREFIXES) ``retired: "provider"``, every field it had kept: frozen as
  a desk-retire one is (core/topics.py retired_topic), its messages and clicks told why (core/topics.py RETIRED_TEXTS). The same
  step takes a removed provider's model out of the launch defaults (app/launch/launch.py ``launch_defaults``: ``model_choice`` and its
  ``effort``) and the recent model choices (app/launch/model_usage.py). Before its first write it copies every file it is about to
  change to backups/retired-topics-<time>/ (their paths under the state directory kept); with no copy it writes nothing. Its
  mark keeps the names it covered (``COVERS``): a Harness or provider removed later (an extension's too) runs it again at the
  next start. ``plan`` lists what it would still change, reading only (maintenance --dry-run names the topics).

The steps of ``HOME_STEPS`` need the home, the service's ``--workdir``: they run at the Bridge's start, which passes it
(``migrate(..., workdir=)``), before anything else; maintenance ``--apply`` has none and leaves them to it, and its
``--dry-run`` (``pending``) does not list them (docs/configuration.md 主目录与常用路径).
Each is W1's ``migrate_v1``: it writes a file only when it is missing, so an older release (which reads neither file) and a
run cut short are safe, and a step that raised is run again at the next start.

- home_v1: a home Covey made gets ``home.json``'s defaults (core/home.py migrate_v1); a taken-over one none.
- repos_v1: ``repos.json`` from the old workspace list and the git repositories one level under the home, then ``repos.md``
  (core/repomap.py migrate_v1). The old files stay; a workspace an older release adds after a rollback is not in the map
  (the settings page adds it).
- prefs_v1: one-time migration of old personal preference environment variables (COVEY_DIGEST_TIMES, COVEY_QUIET_HOURS,
  COVEY_AUTO_UPGRADE, COVEY_PROXY_REPLY_CHECK) into main-thread.json and proxy/settings.json. Runs in HOME_STEPS (Bridge
  startup only) so an offline ``maintenance --apply`` without the service's manifest environment never marks it done early.
"""
from __future__ import annotations

import functools
import shutil
import time
from pathlib import Path

from covey.core import memstore, projects
from covey.core.jobs import find_job_record
from covey.core.locks import LOCK, resource_lock
from covey.core.state import epoch_seconds, read_for_write, read_object, write_json

MIGRATIONS = "migrations.json"
DESK_RETIRE = "desk-retire"
PROJECT_JOINED = "project-joined"
HOME_V1 = "home_v1"
REPOS_V1 = "repos_v1"
PREFS_V1 = "prefs_v1"
MEMORY_V2 = "memory_v2"
MEMORY_BACKUP = "memory-v2-"  # backups/memory-v2-<time>/: the memory files as the first memory_v2 run found them.
DESK_REGISTRY = Path("main-thread") / "desk"  # One empty file per front-desk topic id (older releases).
RETIRED, RETIRED_DESK = "retired", "desk"  # topic.json's key and value (core/topics.py retired_topic).
RETIRED_TOPICS = "retired-topics"
RETIRED_HARNESS, RETIRED_PROVIDER = "harness", "provider"  # topic.json's ``retired`` values retired-topics writes.
RETIRED_BACKUP = "retired-topics-"  # backups/retired-topics-<time>/: the files retired-topics changed, as it found them.
# app/launch/launch.py CHAT_DEFAULTS and LATEST_DEFAULTS (a chat's last launch, the latest anywhere), app/launch/model_usage.py USAGE.
LAUNCH_DEFAULTS, LATEST_DEFAULTS, MODEL_USAGE = "launch-defaults", "launch-defaults.json", "model-usage.json"
DEFAULTS_DROPPED = ("model_choice", "effort")  # A launch default's model and the budget it had for it.
FAILED_KEYS = 20  # Keys named in the summary line per step.


def done(state_dir: Path) -> dict:
    """The steps marked done in ``state_dir`` (name -> what it did); one of ``COVERS`` only while its mark covers every
    name it covers now."""
    return {name: value for name, value in read_object(Path(state_dir) / MIGRATIONS).items()
            if (name in STEPS or name in HOME_STEPS) and isinstance(value, dict) and value.get("done")
            and (name not in COVERS or set(COVERS[name]()) <= set(value.get("covers") or ()))}


def _mark(state_dir: Path, name: str, value: dict) -> None:
    path = Path(state_dir) / MIGRATIONS
    with resource_lock("migrations", str(path.absolute())):
        write_json(path, {**read_object(path), name: value}, ensure_ascii=False, indent=2, sort_keys=True)


def pending(state_dir: Path) -> dict:
    """What the steps not marked done would still do (step -> records), reading only: maintenance --dry-run."""
    state_dir = Path(state_dir)
    finished = done(state_dir)
    return {name: still(state_dir) for name, (_, still) in STEPS.items()
            if name not in finished or (name in RECURRING and still(state_dir))}


def _desk_topics(state_dir: Path):
    """(topic id, its topic.json path) of each registered front-desk topic whose topic.json is there."""
    folder = Path(state_dir) / DESK_REGISTRY
    for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
        name = entry.name
        if name.startswith(".") or "/" in name or not entry.is_file():
            continue
        path = Path(state_dir) / "topics" / name / "topic.json"
        if path.is_file():
            yield name, path


def retire_desk_topics(state_dir: Path) -> tuple[int, list[str]]:
    """Mark each registered front-desk topic's topic.json retired (``RETIRED``), once: (files written, ids of the
    topics it could not write). One already marked, or whose topic.json is gone or unreadable (no route reaches
    it), is left alone."""
    written, failed = 0, []
    for topic_id, path in _desk_topics(state_dir):
        try:
            with LOCK:  # The lock topic.json's writers hold (core/topics.py bind_topic).
                data = read_object(path)
                if not data or data.get(RETIRED) == RETIRED_DESK:
                    continue
                write_json(path, {**data, RETIRED: RETIRED_DESK}, ensure_ascii=False, indent=2)
            written += 1
        except Exception:
            failed.append(topic_id)
    return written, failed


def _desk_left(state_dir: Path) -> int:
    """The registered front-desk topics not marked retired yet."""
    return sum(1 for _, path in _desk_topics(state_dir)
               if (data := read_object(path)) and data.get(RETIRED) != RETIRED_DESK)


# compat(d3aaeb6): a topic bound to a Harness since removed is frozen here (core/roster.py RETIRED, kept for this step), so
# routing it needs no branch of its own (app/topics.py); retire when no topic.json names one unfrozen in any deployment,
# RETIRED with it (compat_report: retired-harness)
def _retired_names() -> list[str]:
    """The removed Harnesses and providers retired-topics covers now (``COVERS``): the core's and the enabled extensions'."""
    from covey.core.providers import RETIRED_PREFIXES
    from covey.core.roster import RETIRED as REMOVED_HARNESSES
    return [f"harness:{name}" for name in REMOVED_HARNESSES] + [f"provider:{prefix}" for prefix in RETIRED_PREFIXES]


# compat(826a0d9): a topic, a launch default or a recent model choice on a removed provider's model is frozen or taken out
# here (core/providers.py RETIRED_PREFIXES, kept for this step); retire when none is left unfrozen in any deployment
# (compat_report: retired-provider)
def removed_model(key) -> bool:
    """Whether ``key``, a model id or a menu's route key "<Harness>:<model>", is a removed provider's model."""
    from covey.core.providers import retired_provider
    key = str(key or "")
    return bool(retired_provider(key) or retired_provider(key.partition(":")[2]))


def retirement(data) -> str:
    """What freezes the topic whose topic.json is ``data``: RETIRED_HARNESS, RETIRED_PROVIDER, or '' for nothing (one frozen
    already too). Only a Harness the roster lists as removed: one of an extension switched off is not frozen for good."""
    from covey.core.roster import RETIRED as REMOVED_HARNESSES
    if not isinstance(data, dict) or data.get(RETIRED):
        return ""
    if isinstance(data.get("harness_id"), str) and data["harness_id"] in REMOVED_HARNESSES:
        return RETIRED_HARNESS
    return RETIRED_PROVIDER if removed_model(data.get("model")) else ""


def _defaults_files(state_dir: Path) -> list[Path]:
    """The launch defaults: each chat's last launch, then the latest anywhere."""
    folder = state_dir / LAUNCH_DEFAULTS
    found = [path for path in sorted(folder.glob("*.json")) if not path.name.startswith(".")] if folder.is_dir() else []
    return found + [state_dir / LATEST_DEFAULTS]


def _removed_choices(data) -> int:
    """The recent model choices of model-usage.json ``data`` that name a removed provider's model."""
    events = data.get("events") if isinstance(data, dict) else None
    return sum(1 for event in events if isinstance(event, dict) and removed_model(event.get("model"))) \
        if isinstance(events, list) else 0


def plan(state_dir: Path) -> dict:
    """What retired-topics would still change, reading only: the ids of the topics it would freeze, by why (RETIRED_HARNESS,
    RETIRED_PROVIDER), the launch defaults it would change (paths under the state directory) and the recent model choices it
    would take out (``choices``, a number)."""
    state_dir = Path(state_dir)
    found = {RETIRED_HARNESS: [], RETIRED_PROVIDER: [], "defaults": [], "choices": 0}
    folder = state_dir / "topics"
    for path in sorted(folder.glob("*/topic.json")) if folder.is_dir() else ():
        if kind := retirement(read_object(path)):
            found[kind].append(path.parent.name)
    found["defaults"] = [str(path.relative_to(state_dir)) for path in _defaults_files(state_dir)
                         if removed_model(read_object(path).get("model_choice"))]
    found["choices"] = _removed_choices(read_object(state_dir / MODEL_USAGE))
    return found


def _retired_left(state_dir: Path) -> int:
    """The topics, launch defaults and recent model choices retired-topics would still change."""
    found = plan(state_dir)
    return len(found[RETIRED_HARNESS]) + len(found[RETIRED_PROVIDER]) + len(found["defaults"]) + found["choices"]


def _retired_backup(state_dir: Path, found: dict) -> Path:
    """The files ``found`` (``plan``) names copied to backups/retired-topics-<time>/, each at its path under the state
    directory; its path. Raises OSError when one cannot be copied."""
    target = state_dir / "backups" / (RETIRED_BACKUP + time.strftime("%Y%m%d-%H%M%S"))
    files = [Path("topics") / topic / "topic.json" for topic in found[RETIRED_HARNESS] + found[RETIRED_PROVIDER]]
    files += [Path(name) for name in found["defaults"]] + ([Path(MODEL_USAGE)] if found["choices"] else [])
    for name in files:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(state_dir / name, target / name)
    return target


def retire_topics(state_dir: Path) -> tuple[int, list[str]]:
    """The retired-topics step (the module's docstring): (files written, the topics and files it could not write). Nothing
    is written when the backup fails."""
    return _retire(Path(state_dir), plan(state_dir))


def _retire(state_dir: Path, found: dict) -> tuple[int, list[str]]:
    """retire_topics on what ``plan`` found: each file read again under its writers' lock (``read_for_write``) and written
    only when it still needs it."""
    if not (found[RETIRED_HARNESS] or found[RETIRED_PROVIDER] or found["defaults"] or found["choices"]):
        return 0, []
    try:
        _retired_backup(state_dir, found)
    except OSError:
        return 0, ["backup"]  # Nothing is changed before the files are kept.
    written, failed = 0, []
    for kind in (RETIRED_HARNESS, RETIRED_PROVIDER):
        for topic_id in found[kind]:
            path = state_dir / "topics" / topic_id / "topic.json"
            try:
                with LOCK:  # The lock topic.json's writers hold (core/topics.py bind_topic).
                    data = read_for_write(path)
                    if not data or retirement(data) != kind:
                        continue  # Gone, or changed meanwhile.
                    write_json(path, {**data, RETIRED: kind}, ensure_ascii=False, indent=2)
                written += 1
            except Exception:  # noqa: BLE001 - tried again at the next start
                failed.append(topic_id)
    for name in found["defaults"]:
        path = state_dir / name
        try:
            # Each is replaced whole by a launch (app/launch/launch_submit.py remember_launch): no lock to take.
            data = read_for_write(path)
            if not removed_model(data.get("model_choice")):
                continue
            write_json(path, {key: value for key, value in data.items() if key not in DEFAULTS_DROPPED}, ensure_ascii=False)
            written += 1
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append(name)
    if found["choices"]:
        path = state_dir / MODEL_USAGE
        try:
            with resource_lock("model-usage", str(path)):  # app/launch/model_usage.py record's lock.
                data = read_for_write(path)
                events = data.get("events")
                if isinstance(events, list) and _removed_choices(data):
                    kept = [event for event in events if not (isinstance(event, dict) and removed_model(event.get("model")))]
                    write_json(path, {**data, "events": kept}, ensure_ascii=False)
                    written += 1
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append(MODEL_USAGE)
    return written, failed


# What maintenance --dry-run says a step not done yet would still do, by its count (``describe``).
PENDING_WORDS = {DESK_RETIRE: "待冻结的前台话题 {} 个",
                 PROJECT_JOINED: "成员缺加入时间的专项 {} 个", MEMORY_V2: "待导入或补短码的记忆 {} 处",
                 PREFS_V1: "待迁入网页设置的个人偏好 {} 项"}


def describe(state_dir: Path, name: str, count: int) -> str:
    """What step ``name`` would still do (``pending``'s ``count``), for maintenance --dry-run: retired-topics names the topics
    it would freeze, one line each after its counts."""
    if name != RETIRED_TOPICS:
        return PENDING_WORDS.get(name, "待改的记录 {} 条").format(count)
    found = plan(state_dir)
    topics = [(kind, topic) for kind in (RETIRED_HARNESS, RETIRED_PROVIDER) for topic in found[kind]]
    why = {RETIRED_HARNESS: "Harness 已下架", RETIRED_PROVIDER: "供应商已下线"}
    return (f"待冻结的话题 {len(topics)} 个（{why[RETIRED_HARNESS]} {len(found[RETIRED_HARNESS])}、"
            f"{why[RETIRED_PROVIDER]} {len(found[RETIRED_PROVIDER])}），待去掉已下线供应商模型的启动默认 {len(found['defaults'])} 个、"
            f"最近选择 {found['choices']} 条" + "".join(f"\n  {why[kind]}：topics/{topic}" for kind, topic in topics)
            + "".join(f"\n  启动默认：{name}" for name in found["defaults"]))


def steps(workdir=None) -> dict:
    """The steps a run takes, in order: ``STEPS``, then ``HOME_STEPS`` given ``workdir`` (the home), none of them without."""
    if not workdir:
        return dict(STEPS)
    return {**STEPS, **{name: (functools.partial(run, workdir=workdir), still) for name, (run, still) in HOME_STEPS.items()}}


def migrate(state_dir: Path, log=None, *, workdir=None) -> dict:
    """Run the steps not marked done in ``state_dir``; what each did. ``log`` gets one summary line when one ran,
    naming the first records a step could not write. ``workdir``: the home, for ``HOME_STEPS`` (the Bridge's start)."""
    state_dir = Path(state_dir)
    finished = done(state_dir)
    summary, unwritten = {}, {}
    started = time.monotonic()
    for name, (run, still) in steps(workdir).items():
        if name in finished and (name not in RECURRING or not still(state_dir)):
            continue
        covers = sorted(COVERS[name]()) if name in COVERS else None  # Before the run: what it is about to cover.
        written, failed = run(state_dir)
        summary[name] = {"written": written, "failed": len(failed)}
        if failed:
            unwritten[name] = failed
        else:
            _mark(state_dir, name, {"done": True, "at": int(time.time()), "written": written,
                                    **({"covers": covers} if covers is not None else {})})
    if summary and log is not None:
        log("record migrations " + " ".join(f"{name}:" + ",".join(f"{key}={value}" for key, value in facts.items())
                                             for name, facts in summary.items())
            + f" elapsed_ms={(time.monotonic() - started) * 1000:.0f}"
            + "".join(f" {name}:failed_keys=" + ",".join(keys[:FAILED_KEYS])
                      + (f",+{len(keys) - FAILED_KEYS}" if len(keys) > FAILED_KEYS else "")
                      for name, keys in unwritten.items()))
    return summary


def _unjoined(state_dir: Path) -> list:
    """[(project record, its member topics with no ``joined`` time)] of the projects that have such a member."""
    found = []
    for record in projects.records(state_dir):
        missing = [topic for topic in record.get("threads") or () if projects.joined_at(record, topic) is None]
        if missing:
            found.append((record, missing))
    return found


def _joined_left(state_dir: Path) -> int:
    return len(_unjoined(state_dir))


def stamp_joined(state_dir: Path) -> tuple[int, list[str]]:
    """``joined`` for the members a project's record has no time for: (records written, ids of those it could not write)."""
    written, failed = 0, []
    for record, missing in _unjoined(state_dir):
        first = {}
        for key in record.get("token_jobs") or ():
            job = find_job_record(state_dir, str(key)) or {}
            topic, began = job.get("topic_id"), epoch_seconds(job.get("created_at"))
            if topic in missing and began and began < first.get(topic, float("inf")):
                first[topic] = began
        full = len(record.get("token_jobs") or ()) >= projects.TOKEN_JOBS_KEPT
        start = (record.get("created_at") if isinstance(record.get("created_at"), (int, float)) else 0) if full else time.time()

        def change(current, first=first, start=start):
            joined = current.get("joined") if isinstance(current.get("joined"), dict) else {}
            added = {topic: round(first.get(topic) or start, 3) for topic in current.get("threads") or ()
                     if projects.joined_at(current, topic) is None and (first.get(topic) or start)}
            if added:
                current["joined"] = {**joined, **added}
        try:
            projects.update(state_dir, record["id"], change, stamp=False)  # A migration: no move of the project.
            written += 1
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append(str(record.get("id")))
    return written, failed


def _memory_left(state_dir: Path) -> int:
    """What memory_v2 would take: 1 while the global files of an older release are not imported, one more for each
    project whose memory.json changed (a few stats, whatever the number of topics)."""
    seen = memstore.global_path(state_dir).is_file() and read_object(memstore.global_path(state_dir)).get("projects_seen")
    if not isinstance(seen, dict):
        return 1
    now = memstore.project_sources(state_dir)
    return int(not memstore.imported(state_dir)) + sum(1 for pid, sig in now.items() if seen.get(pid) != sig)


MEMORY_FILES = ("principles.json", "knowledge", "memory-candidates.json", "memory-usage.json")


def _memory_backup(state_dir: Path) -> Path:
    """The memory files as they are (the global ones, each project's memory*.json and answers are untouched anyway) copied
    to backups/memory-v2-<time>/; its path."""
    target = state_dir / "backups" / (MEMORY_BACKUP + time.strftime("%Y%m%d-%H%M%S"))
    if not any((state_dir / name).exists() for name in MEMORY_FILES) and not memstore.project_sources(state_dir):
        return target  # A deployment with no memory yet: nothing to keep.
    target.mkdir(parents=True, exist_ok=True)
    for name in MEMORY_FILES:
        source = state_dir / name
        if source.is_dir():
            shutil.copytree(source, target / name, dirs_exist_ok=True)
        elif source.is_file():
            shutil.copy2(source, target / name)
    for pid in memstore.project_sources(state_dir):
        folder = projects.folder(state_dir) / pid
        for file in sorted(folder.glob("memory*.json")) if folder.is_dir() else ():
            (target / "projects" / pid).mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target / "projects" / pid / file.name)
    return target


def memory_v2(state_dir: Path, *, now=None) -> tuple[int, list[str]]:
    """The memory_v2 step (the module's docstring): (entries and review items written, the parts it could not do)."""
    state_dir = Path(state_dir)
    stamp = time.time() if now is None else now
    written, failed = 0, []
    first = not memstore.global_path(state_dir).is_file()
    if first:
        try:
            _memory_backup(state_dir)
        except OSError:
            return 0, ["backup"]  # Nothing is migrated before the files are kept.
    if not memstore.imported(state_dir):
        try:
            found = memstore.import_legacy(state_dir, now=stamp)
            written += sum(found.values())
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append("global")
    seen = read_object(memstore.global_path(state_dir)).get("projects_seen")
    seen = seen if isinstance(seen, dict) else {}
    sources = memstore.project_sources(state_dir)
    changed = [pid for pid, sig in sources.items() if seen.get(pid) != sig]
    for pid in changed:
        try:
            memstore.entries(state_dir, scope="project", owner_key=pid, statuses=None)  # Its codes given now.
            seen[pid] = memstore.project_sources(state_dir).get(pid)
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append(pid)
    try:
        memstore.mark_migrated(state_dir, projects_seen={pid: seen[pid] for pid in sources if pid in seen})
    except OSError:
        failed.append("mark")
    return written, failed


def _home_left(state_dir: Path) -> int:
    """1 while ``home.json`` is missing (a taken-over home keeps it missing: the Bridge's start marks the step done)."""
    from covey.core import home
    return int(not home.configured(state_dir))


def home_v1(state_dir: Path, *, workdir) -> tuple[int, list[str]]:
    """core/home.py migrate_v1: (1 when it wrote ``home.json``, [] or the file when it raised)."""
    from covey.core import home
    had = home.configured(state_dir)
    try:
        home.migrate_v1(state_dir, workdir)
    except Exception:  # noqa: BLE001 - tried again at the next start
        return 0, ["home.json"]
    return int(not had and home.configured(state_dir)), []


def _repos_left(state_dir: Path) -> int:
    """1 while ``repos.json`` is missing."""
    from covey.core import repomap
    return int(not repomap.path(state_dir).exists())


def repos_v1(state_dir: Path, *, workdir) -> tuple[int, list[str]]:
    """core/repomap.py migrate_v1: (1 when it wrote ``repos.json``, [] or the file when it raised)."""
    from covey.core import repomap
    had = repomap.path(state_dir).exists()
    try:
        repomap.migrate_v1(state_dir, workdir)
    except Exception:  # noqa: BLE001 - tried again at the next start
        return 0, ["repos.json"]
    return int(not had and repomap.path(state_dir).exists()), []


def _prefs_wanted(state_dir: Path, environ=None) -> tuple[dict, dict]:
    """(main-thread.json fields, proxy/settings.json fields) to migrate from old preference environment variables.

    Only reads explicitly set environment variables and never overwrites keys already present in the JSON files."""
    from covey.core import butler_settings, env as cenv, proxy as proxy_records

    main_data = read_object(butler_settings.path(state_dir))
    main_add = {}
    if "digest_times" not in main_data:
        raw = cenv.get("COVEY_DIGEST_TIMES", None, environ)
        if raw is not None:
            text = str(raw).strip()
            parsed = butler_settings.parse_digest_times(text) if text else None
            if parsed is not None:
                main_add["digest_times"] = parsed
    if "quiet_hours" not in main_data:
        raw = cenv.get("COVEY_QUIET_HOURS", None, environ)
        if raw is not None:
            text = str(raw).strip()
            parsed = butler_settings.parse_quiet_hours(text) if text else None
            if parsed is not None:
                main_add["quiet_hours"] = parsed
    if "auto_upgrade" not in main_data:
        raw = cenv.get("COVEY_AUTO_UPGRADE", None, environ)
        if raw is not None:
            text = str(raw).strip()
            parsed = butler_settings.parse_auto_upgrade(text) if text else None
            if parsed is not None:
                main_add["auto_upgrade"] = parsed

    proxy_add = {}
    proxy_data = proxy_records.read_settings(state_dir)
    if "reply_check" not in proxy_data:
        raw = cenv.get("COVEY_PROXY_REPLY_CHECK", None, environ)
        if raw is not None:
            text = str(raw).strip()
            parsed = proxy_records.parse_reply_check(text) if text else None
            if parsed is not None:
                proxy_add["reply_check"] = parsed
    return main_add, proxy_add


def prefs_v1(state_dir: Path, environ=None, workdir=None) -> tuple[int, list[str]]:
    """One-time migration of old personal preference environment variables into main-thread.json and proxy/settings.json."""
    from covey.core import butler_settings, proxy as proxy_records

    state_dir = Path(state_dir)
    main_add, proxy_add = _prefs_wanted(state_dir, environ)
    written, failed = 0, []
    if main_add:
        target = butler_settings.path(state_dir)
        try:
            with resource_lock("main-thread-settings", str(target)):
                data = read_for_write(target)
                add = {k: v for k, v in main_add.items() if k not in data}
                if add:
                    write_json(target, {**data, **add}, ensure_ascii=False, indent=1)
                    written += len(add)
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append("main-thread.json")
    if proxy_add:
        proxy_target = proxy_records.proxy_dir(state_dir) / "settings.json"
        try:
            with proxy_records.LOCK:
                data = read_for_write(proxy_target)
                add = {k: v for k, v in proxy_add.items() if k not in data}
                if add:
                    proxy_records.write_settings(state_dir, {**data, **add})
                    written += len(add)
        except Exception:  # noqa: BLE001 - tried again at the next start
            failed.append("proxy/settings.json")
    return written, failed


# The steps in the order they run: name -> (what it does: files written and the keys of the records it could not
# write; what it would still do: records, reading only). A new step is one more row: of STEPS when it needs the state
# directory alone, of HOME_STEPS (its ``run`` given ``workdir=``) when it needs the Bridge's startup context (home or manifest env).
STEPS = {DESK_RETIRE: (retire_desk_topics, _desk_left),
         PROJECT_JOINED: (stamp_joined, _joined_left), MEMORY_V2: (memory_v2, _memory_left),
         RETIRED_TOPICS: (retire_topics, _retired_left)}
HOME_STEPS = {HOME_V1: (home_v1, _home_left), REPOS_V1: (repos_v1, _repos_left),
              PREFS_V1: (prefs_v1, lambda state_dir: sum(len(item) for item in _prefs_wanted(state_dir)))}
# Steps that run again whenever what they would do is not nothing (``still``), done or not: what an older release wrote
# after a rollback is taken again.
RECURRING = frozenset({MEMORY_V2})
# Steps whose mark keeps the names they covered (name -> the names now, ``done``): one covering a name its mark lacks runs again.
COVERS = {RETIRED_TOPICS: _retired_names}
