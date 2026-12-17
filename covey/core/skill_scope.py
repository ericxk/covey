"""Which skills and instruction files a turn keeps, by its 专项 and its repositories: the records' fields and what the
Harnesses read of a turn's ``options``.

A 专项's record (``<state>/projects/<id>.json``) and a repository of the map (``repos.json``) may say, each optional:

- ``skills_allow``: skills that belong to it. Such a skill is bound: a turn keeps it only when its 专项 or one of the
  repositories it works with allows it (a plugin skill it allows is mounted, not just named in the plugin index:
  core/plugin_inject.py), and every other turn has it hidden.
- ``skills_deny``: skills its turns never get, whoever else allows them (a deny wins).
- ``exclude_docs``: instruction files its turns leave out (``AGENTS.md``, one in a folder, an absolute path, a glob);
  a relative one is under the home for a 专项 and under the repository (and each of the topic's worktrees of it) for a
  repository.

app/turns/scope_turn.py puts these together for a turn (``policy``, ``docs``) as plain values in ``ctx.options``
(core/harness.py SKILL_POLICY and DOC_EXCLUDES); each backend reads them back with ``policy_of`` and ``excludes_of`` and
uses what its Harness has: Claude Code ``skillOverrides`` and ``claudeMdExcludes``; Codex ``skills.config`` and no
project doc when an excluded one is on its chain (``chain_excluded``); Antigravity a private skills directory without the
denied ones (``left_out``); dsh a skills root of its own (``scoped_root``) and no project instruction file when one on its
chain is excluded; an ACP agent gets both in the session's ``_meta``. A skill is known by its directory's name or the
``name`` of its SKILL.md, a plugin's by its skill name, its link name or its plugin id.

Standard library and core only (core/plugin_inject.py imports it).
"""
from __future__ import annotations

import dataclasses
import fnmatch
import hashlib
import json
import logging
import os
import re
from collections.abc import Iterable
from pathlib import Path

from covey.core.file_lock import file_lock
from covey.core.harness import DOC_EXCLUDES, SKILL_POLICY
from covey.core.private_home import mirror
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

ALLOW, DENY, DOCS = "skills_allow", "skills_deny", "exclude_docs"
FIELDS = (ALLOW, DENY, DOCS)
ITEMS_MAX = 64  # Of one field: what a record holds past it is not read, and the log says so (``names``).
ITEM_CHARS = 512
# The directory under the state directory that holds the skills roots of dsh's turns (``scoped_root``), one per policy.
SCOPED_DIR = "skill-scope"
# What a CLI that reads a project's instruction files from its top down to where it starts calls the top (Codex, dsh).
ROOT_MARKERS = (".git",)
FRONTMATTER_BYTES = 8192
_NAME_RE = re.compile(r"^name\s*:\s*(.+?)\s*$")


def names(value, field="") -> tuple[str, ...]:
    """A field's value as the strings it holds, stripped, each once, in order; a value that is no list (or a string
    alone) holds nothing. Only printable ones of at most ``ITEM_CHARS`` (a skill's name goes into a CLI's config as it
    is), and the first ``ITEMS_MAX``: what a record's ``field`` holds besides is said in the log."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return ()
    given = tuple(dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip()))
    found = tuple(item for item in given if len(item) <= ITEM_CHARS and item.isprintable())
    if field and (len(found) < len(given) or len(found) > ITEMS_MAX):
        LOG.warning("%s: %d of its %d entries not read (longer than %d characters or not printable, or past the "
                    "first %d)", field, len(given) - min(len(found), ITEMS_MAX), len(given), ITEM_CHARS, ITEMS_MAX)
    return found[:ITEMS_MAX]


@dataclasses.dataclass(frozen=True)
class Scope:
    """What one record says (``of``): its own skills, the skills it never has, the instruction files it leaves out."""

    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.allow or self.deny or self.docs)


def of(data) -> Scope:
    """The scope a project record or a ``repos.json`` entry (``data``, a mapping) says; an empty one for anything else."""
    if not isinstance(data, dict):
        return Scope()
    return Scope(names(data.get(ALLOW), ALLOW), names(data.get(DENY), DENY), names(data.get(DOCS), DOCS))


def as_fields(scope: Scope) -> dict:
    """``scope`` as a record writes it: only the fields it has, each a list."""
    return {key: list(value) for key, value in zip(FIELDS, (scope.allow, scope.deny, scope.docs)) if value}


def policy(own: Iterable[Scope], bound: Iterable[str]) -> dict:
    """The SKILL_POLICY value of a turn whose 专项 and repositories say ``own`` while every 专项 and repository together
    allow ``bound``: what they allow and deny not, and what they deny with every bound skill they do not allow. {} when
    the turn keeps every skill as it is."""
    allowed, denied = set(), set()
    for scope in own:
        allowed.update(scope.allow)
        denied.update(scope.deny)
    hidden = (set(bound) - allowed) | denied
    kept = allowed - denied
    return {"allow": sorted(kept), "deny": sorted(hidden)} if kept or hidden else {}


def docs(entries: Iterable[str], anchors: Iterable[str]) -> list[str]:
    """``exclude_docs`` entries as the paths (or globs) a turn leaves out: an absolute one as it is, a relative one under
    each of ``anchors``; each also by its real path, so a file reached through a link is left out too. Never one with a
    ``..`` (absolute or not: it would leave out what is outside where it reads), nor one that is a whole directory (``.``,
    ``/``)."""
    found = []
    anchors = [str(anchor) for anchor in anchors if str(anchor).startswith("/")]
    for entry in entries:
        if ".." in Path(entry).parts or os.path.normpath(entry) in (".", "/"):
            continue
        places = [entry] if entry.startswith("/") else [os.path.join(anchor, entry) for anchor in anchors]
        for place in places:
            found += [os.path.normpath(place), os.path.realpath(place)]
    return sorted(dict.fromkeys(found))


@dataclasses.dataclass(frozen=True)
class Policy:
    """A turn's SKILL_POLICY as a backend reads it (``policy_of``)."""

    allow: frozenset = frozenset()
    deny: frozenset = frozenset()

    def __bool__(self) -> bool:
        return bool(self.allow or self.deny)

    def denies(self, *keys) -> bool:
        """Whether any of ``keys`` (the names a skill is known by) is denied."""
        return any(key in self.deny for key in keys if key)

    def allows(self, *keys) -> bool:
        """Whether one of ``keys`` is allowed and none denied."""
        return not self.denies(*keys) and any(key in self.allow for key in keys if key)

    @property
    def digest(self) -> str:
        """12 hex digits that are the same for the same policy (a directory made for it is named so)."""
        text = json.dumps([sorted(self.allow), sorted(self.deny)], ensure_ascii=False)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def policy_of(ctx) -> Policy:
    """The SKILL_POLICY of ``ctx``'s turn; an empty one when its options have none."""
    raw = ctx.options.get(SKILL_POLICY)
    if not isinstance(raw, dict):
        return Policy()
    return Policy(frozenset(names(raw.get("allow"))), frozenset(names(raw.get("deny"))))


def excludes_of(ctx) -> tuple[str, ...]:
    """The DOC_EXCLUDES of ``ctx``'s turn, absolute ones only; () when it has none."""
    return tuple(item for item in names(ctx.options.get(DOC_EXCLUDES)) if item.startswith("/"))


def skill_name(folder: Path) -> str:
    """The ``name`` of ``folder``'s SKILL.md frontmatter; '' when it has none or cannot be read."""
    try:
        with open(Path(folder) / "SKILL.md", "rb") as handle:
            lines = handle.read(FRONTMATTER_BYTES).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            return ""
        match = _NAME_RE.match(line)
        if match:
            return match.group(1).strip("\"'")
    return ""


def left_out(source: Path, policy: Policy) -> frozenset:
    """The entries of the skills directory ``source`` that ``policy`` denies, by their directory's name or their
    SKILL.md's ``name``; none when nothing is denied or ``source`` cannot be listed."""
    if not policy.deny:
        return frozenset()
    try:
        entries = list(os.scandir(source))
    except OSError:
        return frozenset()
    found = set()
    for entry in entries:
        # A flat ``<name>.md`` skill (dsh reads them) is known by its stem; a directory also by its SKILL.md's name.
        key = entry.name[:-3] if entry.name.endswith(".md") and not entry.is_dir() else entry.name
        if policy.denies(key) or (entry.is_dir() and policy.denies(skill_name(Path(entry.path)))):
            found.add(entry.name)
    return frozenset(found)


def named(roots: Iterable[Path], policy: Policy) -> frozenset:
    """The SKILL.md ``name`` of each skill under ``roots`` (skills directories) that ``policy`` denies by its directory's
    name, for a CLI that knows a skill by that name alone (Codex); printable ones only. Only the denied names are looked
    at, never a whole directory."""
    found = set()
    for root in roots:
        for key in policy.deny:
            if "/" in key or key.startswith("."):
                continue
            name = skill_name(Path(root) / key)
            if name and name != key and name.isprintable():
                found.add(name)
    return frozenset(found)


def filtered(source: Path, folder: Path, policy: Policy) -> None:
    """``folder`` (made, the owner's alone) a link to each entry of the skills directory ``source`` but those ``policy``
    denies, brought up to date: a link whose entry went or is denied now is removed."""
    ensure_private_dir(folder)
    mirror(Path(source), Path(folder), left_out(source, policy))


def scoped_root(state_dir, name: str, source: Path, policy: Policy) -> Path:
    """A root of ``policy``'s own named ``name`` (``<state>/skill-scope/<digest>/<name>``, kept: the same for every turn of
    the policy, as a Harness that caches its prompt wants it) whose ``skills`` is the skills directory ``source`` without
    the denied ones. Brought up to date under ``<digest>.lock``: the turns of one policy share it, and one that changes
    nothing touches no link (dsh watches its skills roots). The digest's directory is touched each time: the daily
    cleanup (core/maintenance_rules.py Temporary) takes one no turn used for a week."""
    top = Path(state_dir) / SCOPED_DIR
    root = top / policy.digest / name
    ensure_private_dir(top)
    with file_lock(top / f"{policy.digest}.lock"):
        for folder in (root.parent, root):
            ensure_private_dir(folder)
        filtered(source, root / "skills", policy)
        os.utime(root.parent)
    return root


def chain(cwd, markers=ROOT_MARKERS) -> list[Path]:
    """The directories whose instruction files a CLI that reads them from the project's top down to where it starts
    reads: ``cwd`` and each directory above it up to the nearest holding one of ``markers``; ``cwd`` alone when none does."""
    here = Path(cwd)
    found = []
    for folder in (here, *here.parents):
        found.append(folder)
        if any(os.path.lexists(folder / marker) for marker in markers):
            return found
    return [here]


def chain_excluded(cwd, excludes: Iterable[str], candidates: Iterable[str], markers=ROOT_MARKERS) -> bool:
    """Whether one of the instruction files (``candidates``, by name) on ``cwd``'s ``chain`` is among ``excludes``
    (paths or globs), by its path or its real path."""
    patterns = tuple(excludes)
    if not patterns:
        return False
    for folder in chain(cwd, markers):
        for name in candidates:
            path = folder / name
            if not os.path.lexists(path):
                continue
            forms = (os.path.normpath(str(path)), os.path.realpath(path))
            if any(fnmatch.fnmatchcase(form, pattern) for form in forms for pattern in patterns):
                return True
    return False
