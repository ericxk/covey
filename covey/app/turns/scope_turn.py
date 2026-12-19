"""The skills and instruction files a turn keeps, put together from its 专项 and its repositories (core/skill_scope.py).

``scoped`` reads the turn's topic.json once: its 专项 (``project``) and the repositories it works with
(core/topic_repos.py ``works_with``, and the repository of its workdir), each of the map's (``repos.json``) by its name,
or by its path as given or its real path (a repository listed through a link is found from a workdir by its real one);
and the bound skills: those every 专项 that is on binds (core/projects.py ``bound_skills``, one small file, not every
record) and every repository of the map allows. It writes the result into the turn's options as plain values
(core/harness.py SKILL_POLICY, DOC_EXCLUDES), which the backends read without importing anything of the app's. A topic
whose 专项 and repositories say nothing, while nothing is bound anywhere, gets neither key: its turns run as before.
What it gets is sorted, so the same topic and records give the same options at every turn (a Harness that caches its
prompt keeps it).
"""
from __future__ import annotations

import dataclasses
import os

from covey.core import home, projects, repomap, skill_scope, topic_repos
from covey.core.harness import DOC_EXCLUDES, SKILL_POLICY
from covey.core.state import read_object
from covey.core.topics import topic_file


def _topic(ctx, job) -> dict:
    topic = getattr(job, "topic_id", "") or ctx.topic_id
    if not topic:
        return {}
    return read_object(topic_file(ctx.state_dir, topic))


def _worked(ctx, data, repos, mapped) -> list[tuple[repomap.Repo, tuple[str, ...]]]:
    """The map's repositories (``repos``; ``mapped``: each by its path as given and its real path) the topic works with,
    each with the places its files are (its path, the topic's worktree of it): those topic.json lists as worked with,
    then the one its workdir is in."""
    by_name = {repo.name: repo for repo in repos}
    found: dict[str, tuple[repomap.Repo, list[str]]] = {}
    for entry in topic_repos.of_topic(data):
        repo = by_name.get(entry.name)
        if repo is None or not topic_repos.works_with(entry):
            continue
        places = found.setdefault(repo.name, (repo, [repo.path]))[1]
        if entry.worktree:
            places.append(entry.worktree)
    # repo_of names the repository by its real path: a repository listed through a link is found by that form.
    git = topic_repos.repo_of(str(ctx.workdir)) if not ctx.device else ""
    repo = mapped.get(os.path.dirname(git)) if git else None
    if repo is not None:
        top, linked = topic_repos.checkout_of(str(ctx.workdir))
        places = found.setdefault(repo.name, (repo, [repo.path]))[1]
        if linked and top:
            places.append(top)
    return [(repo, tuple(dict.fromkeys(places))) for repo, places in found.values()]


def scoped(ctx, job, log):
    """``ctx`` with its turn's SKILL_POLICY and DOC_EXCLUDES in its options (core/skill_scope.py ``policy``, ``docs``);
    ``ctx`` itself when it has neither. A record that cannot be read now counts as one that says nothing: the turn runs, a
    line in the log says why."""
    try:
        data = _topic(ctx, job)
        repos = [repo for repo in repomap.read(ctx.state_dir) if not repo.device]
        mapped = {form: repo for repo in repos for form in (os.path.normpath(repo.path), os.path.realpath(repo.path))}
        found = projects.project_in(data)
        record = projects.read_record(ctx.state_dir, found.id, readonly=True) if found is not None else {}
        if record:
            projects.note_bound(ctx.state_dir, record)  # A record edited by hand: its line follows at its own turn.
        own = projects.scope_of(record if projects.is_managed(record) else {})  # A group sets nothing of its topics' skills.
        worked = _worked(ctx, data, repos, mapped)
        bound = projects.bound_skills(ctx.state_dir) + [name for repo in repos for name in repo.skills_allow]
        skills = skill_scope.policy([own, *(repomap.scope_of(repo) for repo, _ in worked)], bound)
        excluded = skill_scope.docs(own.docs, [str(home.of(ctx, data))]) if own.docs else []
        for repo, places in worked:
            excluded += skill_scope.docs(repo.exclude_docs, places)
    except Exception as exc:  # noqa: BLE001 - what the records say never stops a turn
        log(f"skill scope of topic {ctx.topic_id or '?'} not read ({type(exc).__name__}): the turn keeps every skill")
        return ctx
    options = {key: value for key, value in ctx.options.items() if key not in (SKILL_POLICY, DOC_EXCLUDES)}
    if skills:
        options[SKILL_POLICY] = skills
    if excluded:
        options[DOC_EXCLUDES] = sorted(dict.fromkeys(excluded))
    return dataclasses.replace(ctx, options=options) if options != ctx.options else ctx
