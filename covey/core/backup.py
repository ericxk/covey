"""The daily backup of a state directory: what it holds, writing and verifying one, restoring it, and which old ones go.

A backup copies with no lock held (core/maintenance.py says why that is safe); ``back_up`` is today's alone,
jobs running or not. In DB mode the records kept in the state service go in as one copy of its database (STATE_DB_MEMBER),
which the service writes as of one instant."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import tarfile
import time
from pathlib import Path

from covey.core import local_paths, state_adapter, state_router, web_backup
from covey.core.state import DAY, read_json, read_object, write_json
from covey.state import version
from covey.state.wal_ship import verify_sqlite_integrity


BACKUP_KEEP = 7


BACKUP_BYTES = 400 * 1024 * 1024  # The newest backup is kept whatever its size.


STATE_DB_MEMBER = "state/covey.sqlite"  # Where the service of a restored directory finds its database (docs/state-service.md).
CHUNK = 1024 * 1024  # A member is hashed and copied this much at a time: a database of hundreds of MB never sits in memory.


BACKUP_DIRS = {
    "rules",  # 用户追加的管家、负责人做法 (core/role_rules.py), with the copies a save kept.
    "topics",
    "jobs",
    "checkpoints",
    "browse-cards",
    "artifact-deliveries",
    "questions",
    "held-notes",  # The notes kept while several questions wait: they go with the answer (questions/ is backed up).
    "interaction-deliveries",
    "result-files",
    "model-settings",
    "verified-results",
    "native-session-guards",
    "system-rules-sessions",
    "delivery-receipts",
    "backend-health",
    "launch-forms",
    "workspace-managers",
    "traces",
    "queued",
    "groups",  # Which groups serve their members: a group the owner turned off stays off after a restore.
    "launch-defaults",  # Each chat's last launch, one small file per chat: launch cards preselect as before a restore.
    # 代答: of proxy/ only its settings, whitelist and the owner's style note; never web/
    # (the owner's Feishu web login), send-as-user/ (the send tool's credentials), shots/, batches/ or tmp/.
    "proxy/contacts",
    # 专项 (core/projects.py) and 整理专项's decisions (projects/tidy/); of a project's folder its memory, index and inbox,
    # not the files its library copied (BACKUP_SKIP).
    "projects",
    "knowledge",  # 知识条目 (core/knowledge.py): what the owner asked to be remembered.
    # The memory (core/memstore.py): the global entries, 待审核, what of the Harnesses' own memory was imported or ignored,
    # the change log (its 撤销 still works after a restore), the short codes, the counts of use and the topic index.
    "memory",
    "status-cards",  # 手上的事's topic cards it pinned: Feishu lists no pins of a private chat (app/panels/pins.py).
    # 网页工作台 (core/web_sync.py): the ledger of the page's operations, so a restore does none of them twice; its key
    # is in the config's key_file, outside the state directory.
    "web",
}


# model-usage.json: the chats' recent model selections, so the model selects keep their order after a restore.
# principles.json and main-thread.json are the owner's: his principles (and so his memory's, core/memory.py) and the
# butler's settings. owner-chat.json names the private chat the menu,
# 手上的事 and the digests go to; migrations.json the migrations the records backed up with it have had (core/migrate.py).
# The pinned board's records (pinned-overview.json, pinned-topics.json, board-priority.json, topic-seen.json) and
# digest.json: what is pinned and sent is known from them alone, so a restore pins and sends nothing twice; so is the
# welcome card's (welcome.json, core/welcome.py), sent once a deployment. top-notices.json: the alerts sent at the top
# level of a chat (app/panels/pins.py remember_notice), so a reply to one is still the butler's after a restore. memory-candidates.json: an older release's
# evening candidates (you can roll back to one): what the owner declined is not offered again by it after a restore.
# memory-usage.json, memory-tidy.json, memory-harvest.json (记忆自己长, on with the memory): when each memory line was last of
# use (without it every older line would read as unused and 整理记忆 put it away), what each night's 整理记忆 put away (its
# 撤销 still works after a restore) and what of the Harnesses' own memory was read (not offered again). repos.json, the
# repo map (core/repomap.py), and home.json, the home directory's settings (core/home.py): the owner's, written by hand or
# by the 仓库 page.
BACKUP_FILES = {"workspace-config.json", "session_index.jsonl", "bot-identity.json", "owner-identity.json",
                "launch-defaults.json",
                "model-usage.json", "proxy/settings.json", "proxy/style.md", "proxy/owner-context.md",
                "principles.json", "main-thread.json", "owner-chat.json", "migrations.json",
                "pinned-overview.json", "pinned-topics.json", "board-priority.json", "topic-seen.json", "topic-pins.json",
                "sidebar-prefs.json", "desk-state.json",
                "digest.json",
                "welcome.json", "memory-candidates.json", "top-notices.json", "memory-usage.json", "memory-tidy.json",
                "memory-harvest.json", "repos.json", "home.json",
                "path-observations.json",
                "upgrade.json"}  # How this bot is checked and upgraded (core/upgrader.py): a restore keeps it upgrading itself.


# Folders under a backed-up directory that a backup leaves out, by the directory: a project's library/ holds copies of
# the files the owner gave it, up to core/project_library.py PROJECT_LIMIT a project; its index library.json goes.
BACKUP_SKIP = {"projects": frozenset({"library"})}


# What a backup leaves out of a state directory, and why. With BACKUP_DIRS and BACKUP_FILES it decides every entry
# docs/operations.md's 状态目录 lists (tests/test_maintenance.py BackupListTest): an entry added there, or a new name
# the code puts under a state directory, says here or there whether a backup holds it. A directory backed up in
# part (proxy/) is decided by its parts in the two lists.
NOT_BACKED_UP = {
    "bridge.pid": "the running Bridge's process number",
    "repo-checks.jsonl*": "what 仓库出口检查 found in the repositories turns wrote to (core/repo_check.py), and its older "
                          "file: a log to calibrate its patterns with, read by hand; what it names is in those repositories",
    "group-gate-log.jsonl": "desensitized group reply gate and quiet-skip audit log (core/group_reply.py), trimmed after 7 days",
    "group-gate-state.json": "short-lived group unmentioned reply cooldown and sliding-window counters (core/group_reply.py), trimmed after 7 days",
    "upgrade": "the last check and upgrade of 版本与更新 and the daily automatic upgrade (app/panels/self_upgrade.py, app/panels/auto_upgrade.py): "
               "the next check writes them again, and a restored upgrade would read as one under way",
    "home-switch.json": "how the latest change of home went (core/home_switch.py): a restored one under way would be carried "
                        "on, or rolled back by the Manager, against a manifest it was never written for",
    "home-switch.lock": "the lock of home-switch.json",
    "redaction": "what the retired 敏感词脱敏 left (T947): its term list and records, no longer read or written",
    "claude-upstream.json": "a cache of where the claude command's --gateway-status says requests go, for 10 minutes",
    "bridge.log*": "logs",
    "bridge-console.log*": "logs",
    "maintenance-status.json": "what the last maintenance of this directory did",
    "backups": "the backups themselves",
    "state": "the 状态服务's own files (covey/state, docs/state-service.md): its WAL, replica, logs and mode.json; in DB mode "
             "its database goes in as STATE_DB_MEMBER, a copy the service makes of one instant (backup.create)",
    "tmp": "temporary files of the Bridge and its task runners",
    "turn-index": "the 老对话全文索引 (core/turn_index.py), built again from jobs/ and checkpoints/ when it is not there",
    "skill-scope": "dsh's skills roots, one per policy (core/skill_scope.py scoped_root): links made again by the next turn",
    "skill-scope-bound.json": "the skills each 专项 that is on binds (core/projects.py bound_skills), made again from the "
                              "project records when it is not there",
    "runs": "task runners' run directories: a restore starts no task",
    "panel-events": "sandboxed plugin panel tool/event jsonl streams per topic (app/plugins/panel_events.py, core/mcp_tap.py): runtime event cache not replayed on restore",
    "question-samples": "controlled read-only cached visual samples for question cards (app/questions/question_samples.py, cleaned after 14 days by QuestionSamples): binary image cache left out of state backups",
    "inbound-messages": "marks against Feishu delivering a message twice, kept 7 days",
    "event-spool": "events taken in and not handled yet, which the next start hands over: a restore hands none over",
    "turn-ends": "turns handed to a task runner whose end the next start runs: a restore runs none",
    "revisits": "到点回来看's turns to queue: a restore starts no task",
    "bg": "长命令's running records (core/bg.py): a restore starts no task and watches no old process",
    "limit-notices": "the once-only record of a notice already sent: a restore sends nothing again",
    "autonomy-recap.json": "托管小结's ledger of the stretch under way (core/autonomy_recap.py): a restored one would send "
                           "the recap held when it was backed up, or count a stretch from then; without it the next look "
                           "starts one afresh",
    "stranger-replies": "marks of the one line a day a person who is not the owner got, kept 7 days",
    "answer-cards": "answer cards of the last 7 days, for their 产物 links",
    "fold-cards": "relays of the last 7 days whose 这一轮中途的汇报 closes on its text: without them only its title closes it",
    "job-diffs": "each turn's diff report, up to 200 MiB, uploaded to the cloud space",
    "artifact-drive": "the uploads of 产物 to the cloud space",
    "artifact-upload": "files on their way to the cloud space",
    "policy-stops": "official refusals' stop records (policy-stop.md)",
    "policy-inbox": "the feed of official refusals to the running Bridge",
    "policy-source*.json": "the feed of official refusals to the running Bridge",
    "cards": "card locks",
    "switch-forms": "the state of cards already sent",
    "rewind-forms": "the state of cards already sent",
    "menu-panels.json": "the state of cards already sent",
    "settings-cards": "the state of cards already sent",
    "group-managers": "the state of cards already sent",
    "main-thread-panels": "the state of cards already sent",
    "weekly-usage-cards": "the state of cards already sent",
    "digest-boards": "the state of cards already sent",
    "dashboard-links": "the state of cards already sent",
    "topic-links.json": "a cache of what Feishu said of messages (app/topic_links.py)",
    "main-thread": "the butler's tool requests and send-once ledgers, kept 7 days",
    "scheduler-failover.json": "runtime failover state for butler and project leads (core/scheduler_failover.py): static backup choice lives in main-thread.json, and a restore should not carry stale failover state",
    "worker-failover.json": "the routes the 干活话题备用池 put to rest (core/worker_failover.py): minutes of runtime state, a restore should not carry it",
    "app-setup": "自动补齐飞书应用's runs",
    "owner-send": "代发's drafts and sends, tied to cards already sent",
    "butler-asks": "话题转交管家's send-once records of messages already sent: a restore hands nothing on again",
    "patrol": "the retired patrol's records (no longer written)",
    "devices": "a device's working files on the hub",
    "nodes": "节点's keys (credentials) and samples",
    "stuck-check": "the working directory of a small model's run",
    "track-judge": "the working directory of a small model's run",
    "memory-candidates": "the working directory of a small model's run",
    "memory-learn": "the working directory of a small model's run",
    "memory-tidy": "the working directory of a small model's run",
    "memory-harvest": "the working directory of a small model's run",
    "codex-judge": "the working directory of a small model's run",
    "agy-judge": "the working directory of a small model's run",
    "repos.md": "the repo map drawn for the turns, made again from repos.json (core/repomap.py)",
    "launch-models": "model lists, asked again",
    "native-models": "model lists, asked again",
    "acp-models": "an ACP agent's model list, asked again (backends/acp/bridge.py)",
    "acp-offers": "each ACP agent's last initialize offer cache, not backed up and probed again after restart or on the next turn (backends/acp/offer.py)",
    "agy-tool-lists": "each MCP server's tools as it last listed them before an Antigravity turn, listed again each turn",
    "pi-sessions": "a backend's own sessions: no Harness's session store is backed up",
    "<网关名>": "a model gateway's relay log",
    "<扩展>-sessions": "a backend's own sessions: no Harness's session store is backed up",
    "claude-diagnostics": "diagnostics",
    "<扩展>-diagnostics": "diagnostics",
}


def backup_paths(state):
    """The files a backup holds: no lock files, writers' temporary files, symlinked folders or ``BACKUP_SKIP``; in DB mode
    none the database keeps (STATE_DB_MEMBER holds them; a file left at such a path is from before the import, and a
    restored DB-mode directory never reads it)."""
    paths = [state / name for name in sorted(BACKUP_FILES)]
    for name in sorted(BACKUP_DIRS):
        if (state / name).is_symlink():
            continue
        skipped = BACKUP_SKIP.get(name, frozenset())
        for folder, dirs, files in os.walk(state / name):
            dirs[:] = sorted(d for d in dirs if d != ".locks" and d not in skipped)
            paths += [Path(folder) / f for f in sorted(files) if not (f.startswith(".") and f.endswith(".tmp"))]
    if state_adapter.is_db_mode(state):
        paths = [path for path in paths if not state_router.is_routed(path)]
    return paths


def _backup_bytes(path):
    """One file's content for the backup; None when it is gone or not a regular file.

    Records are replaced whole, so this reads one version of them. An append-only log
    (.jsonl) may be mid-append: its copy ends at the last complete line."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return data[:data.rfind(b"\n") + 1] if path.suffix == ".jsonl" else data


def create_backup(state, extra=()):
    """Write a verified backup of ``state``; it takes no lock (see the module docstring). ``extra``: (member name, bytes) pairs
    written into the package and its manifest besides the state's files (the self-hosted page's database, core/web_backup.py)."""
    folder = state / "backups"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = folder / f"bridge-{time.time_ns()}"
    archive = base.with_suffix(".tar.gz")
    temporary = base.with_suffix(".tmp")
    # The service writes its copy on this host's disk, not in backups/ (often a network disk): the copy, its check and
    # its hash read and write the whole database, and only this process's streaming of it into the archive need cross.
    # In file mode there is no copy, and no folder is made for one.
    snapshot = (local_paths.state_cache_dir(state, "state-backup", probe_write=True) / f"{base.name}.sqlite"
                if state_adapter.is_db_mode(state) else None)
    manifest = {}
    metadata = {"source_state": str(state.resolve()), "created_at": time.time()}
    try:
        # A service that does not answer fails the backup, and so the day's cleanup (core/maintenance.py): a backup
        # without the database would verify and leave nothing to restore.
        database = None if snapshot is None else state_adapter.backup_database(state, snapshot)
        if database is not None:
            metadata["state_db"] = {name: database[name] for name in ("sha256", "bytes", "epoch", "generation")}
        with tarfile.open(temporary, "w:gz") as tar:
            for path in backup_paths(state):
                data = _backup_bytes(path)
                if data is None:
                    continue
                rel = str(path.relative_to(state))
                manifest[rel] = hashlib.sha256(data).hexdigest()
                info = tarfile.TarInfo(rel)
                info.size = len(data)
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))
            if database is not None:
                with open(snapshot, "rb") as handle:
                    info = tarfile.TarInfo(STATE_DB_MEMBER)
                    info.size = os.fstat(handle.fileno()).st_size
                    info.mode = 0o600
                    tar.addfile(info, handle)
                manifest[STATE_DB_MEMBER] = database["sha256"]  # The service's hash: verify_backup checks the bytes against it.
            for rel, data in extra:
                if Path(rel).is_absolute() or ".." in Path(rel).parts or rel in manifest:
                    raise ValueError("额外的备份成员名不安全")
                manifest[rel] = hashlib.sha256(data).hexdigest()
                info = tarfile.TarInfo(rel)
                info.size = len(data)
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))
    finally:
        if snapshot is not None:
            snapshot.unlink(missing_ok=True)
            for leftover in snapshot.parent.glob(f".{snapshot.name}.*.tmp"):  # A copy the service did not finish.
                leftover.unlink(missing_ok=True)
    os.chmod(temporary, 0o600)
    write_json(base.with_suffix(".manifest.json"), manifest, ensure_ascii=False, indent=2)
    write_json(base.with_suffix(".metadata.json"), metadata)
    verify_backup(temporary, manifest)
    # Last: a .tar.gz is always complete and verified. Earlier leftovers are swept (old_backups).
    temporary.replace(archive)
    return archive


def _metadata(archive) -> dict:
    """The .metadata.json beside ``archive``; {} for one an older release wrote without it (one that does not read raises)."""
    path = archive.with_name(archive.name.removesuffix(".tar.gz") + ".metadata.json")
    return read_json(path) if path.exists() else {}


def verify_backup(archive, manifest=None):
    """Check every file of ``archive`` against ``manifest`` (default: its .manifest.json), a member read a chunk at a time."""
    if manifest is None:
        manifest = read_json(archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.json"))
        # The snapshot goes with its metadata: a restore moves the snapshot's paths and turns DB mode on from it, so a
        # backup with only one of the two (the metadata lost or edited) is refused rather than restored half.
        if ("state_db" in _metadata(archive)) != (STATE_DB_MEMBER in manifest):
            raise ValueError("备份的状态库快照和它的元数据对不上")
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        if len(members) != len(manifest):
            raise ValueError("备份文件数不一致")
        for member in members:
            relative = Path(member.name)
            if not member.isfile() or relative.is_absolute() or ".." in relative.parts:
                raise ValueError("备份包含不安全路径")
            digest = hashlib.sha256()
            with tar.extractfile(member) as stream:
                for chunk in iter(lambda: stream.read(CHUNK), b""):
                    digest.update(chunk)
            if digest.hexdigest() != manifest.get(member.name):
                raise ValueError("备份校验失败")
    return manifest


# What a restore leaves as it was in the database: the change feed and the counters, the claims and receipts (what a
# message said), the saved replies (signed: one changed byte fails their check) and the memories (the user's words).
RELOCATE_SKIP_TABLES = frozenset({"changes", "meta", "card_sequences", "client_ops", "verified_results", "memories",
                                  "memory_codes", "memory_aliases"})
# The plain text columns that hold a path; the others are words and names. A JSON column has its values moved, except a
# ``*_raw_json`` one: the text of a question as it came, which a hash beside it checks.
RELOCATE_PATH_COLUMNS = {"topics": frozenset({"workdir"}), "turns": frozenset({"trace_path"})}


def _relocated(value, old: str, new: str):
    """``value`` with each string under ``old`` (a directory with its trailing slash) moved under ``new``: a string that
    only mentions the directory further on is words, and stays."""
    if isinstance(value, str):
        return new + value[len(old):] if value.startswith(old) else value
    if isinstance(value, dict):
        return {key: _relocated(each, old, new) for key, each in value.items()}
    if isinstance(value, list):
        return [_relocated(each, old, new) for each in value]
    return value


def _relocate_database(database: Path, old_root: str, new_root: str) -> None:
    """A restored state database names the new directory where it named the old one, as restore_backup moves the JSON
    files' values: a path column, or a value of a JSON column, that starts with ``<old>/`` starts with ``<new>/`` instead,
    the JSON written back whole (a quote or a backslash in the new directory's name stays valid JSON)."""
    old, new = old_root + "/", new_root + "/"
    with contextlib.closing(sqlite3.connect(database)) as conn, conn:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            if table in RELOCATE_SKIP_TABLES:
                continue
            columns = [column for _cid, column, kind, _notnull, _default, key in conn.execute(f'PRAGMA table_info("{table}")')
                       if kind.upper() == "TEXT" and not key and (column in RELOCATE_PATH_COLUMNS.get(table, ())
                                                                  or (column.endswith("_json") and not column.endswith("_raw_json")))]
            if not columns:
                continue
            names = ", ".join(f'"{column}"' for column in columns)
            updates = []
            for rowid, *values in conn.execute(f'SELECT rowid, {names} FROM "{table}"'):
                moved = {}
                for column, raw in zip(columns, values):
                    if not isinstance(raw, str):
                        continue
                    if not column.endswith("_json"):
                        if raw.startswith(old):
                            moved[column] = new + raw[len(old):]
                        continue
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue  # Not JSON: no value in it to move.
                    relocated = _relocated(parsed, old, new)
                    if relocated != parsed:
                        moved[column] = json.dumps(relocated, ensure_ascii=False, separators=(",", ":"))
                if moved:
                    updates.append((rowid, moved))
            for rowid, moved in updates:
                assignments = ", ".join(f'"{column}" = ?' for column in moved)
                conn.execute(f'UPDATE "{table}" SET {assignments} WHERE rowid = ?', [*moved.values(), rowid])
    if not verify_sqlite_integrity(database, immutable=False):
        raise ValueError("状态库换路径后 integrity_check 不通过")


def restore_backup(archive, destination):
    """Unpack ``archive`` into ``destination``, a new directory, its paths moved there. A backup with the state database
    restores it and turns DB mode on last: until then the directory reads as file mode, the JSON files written on disk."""
    verify_backup(archive)
    if destination.exists():
        raise ValueError("恢复目标必须是尚不存在的新目录")
    metadata = _metadata(archive)
    destination.mkdir(parents=True, mode=0o700)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if member.name.startswith(web_backup.PREFIX):
                continue  # The page's database: web_selfhost.restore_db puts it back, not a state directory's restore.
            target = destination / member.name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tar.extractfile(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output, CHUNK)
            target.chmod(0o600)
    database = destination / STATE_DB_MEMBER
    if "state_db" in metadata:
        if not verify_sqlite_integrity(database, immutable=True):
            raise ValueError("恢复出的状态库 integrity_check 不通过")
        with contextlib.closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            found = conn.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
        if found is None or int(found[0]) > version.SCHEMA_VERSION:
            raise ValueError("状态库没有表版本，或者比这个 Covey 新")
    if metadata:
        old_root = metadata["source_state"]
        for path in destination.rglob("*.json"):
            write_json(path, _relocated(read_json(path), old_root + "/", f"{destination.resolve()}/"), ensure_ascii=False)
        if "state_db" in metadata:
            _relocate_database(database, old_root, str(destination.resolve()))
            write_json(destination / "state" / "mode.json", {"mode": "db"})


def backup_sets(state):
    """The backups in backups/, newest first: (base name, bytes, complete, last change). One is
    complete once its .tar.gz exists (create_backup renames it last); before that it is a
    backup being written, or what a stop in the middle left (.tmp, manifest, metadata)."""
    sets = {}
    folder = state / "backups"
    for path in folder.glob("bridge-*") if folder.is_dir() else []:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        entry = sets.setdefault(path.name.split(".", 1)[0], [0, False, 0.0])
        entry[0] += info.st_size
        entry[1] = entry[1] or path.name.endswith(".tar.gz")
        entry[2] = max(entry[2], info.st_mtime)
    return [(base, *entry) for base, entry in sorted(sets.items(), reverse=True)]


def old_backups(state, keep=BACKUP_KEEP, max_bytes=BACKUP_BYTES, *, now=None, incoming=None):
    """Backups to remove: past the newest ``keep`` or past ``max_bytes`` in total, newest kept
    first, and what an interrupted backup left a day ago. A backup still being written counts
    towards ``max_bytes`` and is never removed. ``incoming``: the size of a backup about to be
    written, counted as the newest (a preview). Each is named by its .tar.gz, or its base name."""
    now = time.time() if now is None else now
    total, number, old = incoming or 0, 0 if incoming is None else 1, []
    for base, size, complete, changed in backup_sets(state):
        name = str(state / "backups" / (base + ".tar.gz" if complete else base))
        total += size
        if not complete:
            if changed < now - DAY:
                old.append(name)
            continue
        if number and (number >= max(1, keep) or total > max_bytes):
            old.append(name)
        number += 1
    return old


def remove_backup(name):
    """Remove one backup of ``old_backups``: its archive or leftover .tmp, manifest and metadata."""
    path = Path(name)
    base = path.name.removesuffix(".tar.gz")
    for suffix in (".tar.gz", ".tmp", ".manifest.json", ".metadata.json"):
        (path.parent / (base + suffix)).unlink(missing_ok=True)


def web_extra(now):
    """(extra members for ``create_backup``, the ``web_backup`` entry of maintenance-status.json) of the self-hosted page's database
    now: ((), None) with COVEY_WEB_SELFHOST off, nothing asked of anyone. A failure is only recorded: the state directory's backup
    never depends on the page."""
    name, data, info = web_backup.snapshot()
    if not info:
        return (), None
    return ((((name, data),) if data is not None else ()), {"at": now, **info})


def back_up(state, *, keep=BACKUP_KEEP, now=None):
    """Today's backup alone, jobs running or not: it reads the state and holds no lock (``create_backup``), and
    the oldest backups go as after any. ``last_backup`` in maintenance-status.json says when; the cleanup's
    ``last_completed`` and plan stay as they were."""
    state = state.resolve()
    now = time.time() if now is None else now
    extra, web = web_extra(now)
    backup = create_backup(state, extra)
    for name in old_backups(state, keep, now=now):
        remove_backup(name)
    status = state / "maintenance-status.json"
    write_json(status, {**read_object(status), "last_backup": now, **({"web_backup": web} if web else {})}, ensure_ascii=False)
    return backup


def last_backup(status):
    """When the last daily backup was made, from maintenance-status.json: ``last_backup``, or before there was
    one (an older release's) the last maintenance, which always made one."""
    return float(status.get("last_backup") or status.get("last_completed") or 0)
