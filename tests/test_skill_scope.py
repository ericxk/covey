"""专项和仓库作用域的技能与文档过滤：记录里的三个可选字段（core/skill_scope.py、core/projects.py、core/repomap.py），一轮怎么
拼出 SKILL_POLICY 和 DOC_EXCLUDES（app/turns/scope_turn.py），五套 Harness 各自怎么用（Claude Code、Codex、Antigravity、
dsh、ACP），以及插件技能默认按需读的轻索引（core/plugin_store.py INDEX.md、core/plugin_inject.py）。"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from covey.app.turns import runs, scope_turn
from covey.backends.acp import bridge as acp_bridge, offer as acp_offer
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.codex import appserver
from covey.backends.dsh import bridge as dsh_bridge
from covey.core import (claude_retention, maintenance_rules, plugin_inject, plugin_manifest, plugin_store, private_home,
                        projects, repomap, skill_scope, topic_repos)
from covey.core.harness import DOC_EXCLUDES, EXTERNAL, SKILL_POLICY, HarnessSpec
from covey.core.topics import topic_file

TOPIC = "a" * 32


def skill(root: Path, folder: str, name: str | None = None) -> Path:
    """A skill directory ``root/folder`` whose SKILL.md says ``name`` (its folder's name by default)."""
    path = root / folder
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(f"---\nname: {name or folder}\ndescription: {folder} 的说明。第二句。\n---\n# x\n",
                                   encoding="utf-8")
    return path


def with_scope(ctx, allow=(), deny=(), docs=()):
    options = {**ctx.options}
    if allow or deny:
        options[SKILL_POLICY] = {"allow": sorted(allow), "deny": sorted(deny)}
    if docs:
        options[DOC_EXCLUDES] = sorted(docs)
    return dataclasses.replace(ctx, options=options)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.ctx = make_context(self.home, state_dir=self.state, topic_id=TOPIC)
        topic_repos.cache.clear()


class CoreTest(Case):
    def test_a_field_holds_its_strings_once_in_order(self):
        self.assertEqual(skill_scope.names([" a ", "b", "a", 3, "", None, "x" * 600]), ("a", "b"))
        self.assertEqual(skill_scope.names("one"), ("one",))
        self.assertEqual(skill_scope.names({"a": 1}), ())
        self.assertEqual(len(skill_scope.names([f"s{i}" for i in range(100)])), skill_scope.ITEMS_MAX)
        # Only printable names: a control character or a lone surrogate would go into a CLI's config as it is.
        self.assertEqual(skill_scope.names(["ok🚀", "tab\there", "bad\ud83d", "del\x7f"]), ("ok🚀",))
        # What a record holds past the limit, or cannot be read, is said in the log (by field), never dropped silently.
        with self.assertLogs(skill_scope.LOG, "WARNING") as logged:
            skill_scope.of({"skills_allow": [f"s{i}" for i in range(70)] + ["x" * 600]})
        self.assertIn("skills_allow: 7 of its 71 entries not read", logged.output[0])
        scope = skill_scope.of({"skills_allow": ["p"], "skills_deny": "q", "exclude_docs": ["AGENTS.md"], "x": 1})
        self.assertEqual(scope, skill_scope.Scope(("p",), ("q",), ("AGENTS.md",)))
        self.assertEqual(skill_scope.as_fields(skill_scope.Scope(allow=("p",))), {"skills_allow": ["p"]})
        self.assertFalse(skill_scope.of(None))

    def test_a_bound_skill_is_hidden_where_nothing_allows_it_and_a_deny_wins(self):
        mine = skill_scope.Scope(allow=("polish", "shared"), deny=("shared",))
        self.assertEqual(skill_scope.policy([mine], ["polish", "rlcr", "shared"]),
                         {"allow": ["polish"], "deny": ["rlcr", "shared"]})
        self.assertEqual(skill_scope.policy([skill_scope.Scope()], ["rlcr"]), {"allow": [], "deny": ["rlcr"]})
        self.assertEqual(skill_scope.policy([skill_scope.Scope()], []), {})
        ctx = with_scope(self.ctx, allow={"polish"}, deny={"rlcr"})
        policy = skill_scope.policy_of(ctx)
        self.assertTrue(policy.allows("x", "polish"))
        self.assertTrue(policy.denies("rlcr"))
        self.assertFalse(policy.allows("rlcr"))
        self.assertEqual(policy.digest, skill_scope.policy_of(with_scope(self.ctx, allow={"polish"}, deny={"rlcr"})).digest)
        self.assertFalse(skill_scope.policy_of(self.ctx))

    def test_a_relative_doc_is_under_each_anchor_by_its_path_and_its_real_path_and_never_climbs(self):
        real = self.root / "real"
        real.mkdir()
        os.symlink(real, self.root / "link")
        found = skill_scope.docs(["AGENTS.md", "/abs/X.md", "../out.md", "docs/*.md"],
                                 [str(self.root / "link"), "relative/anchor"])
        self.assertIn(str(self.root / "link" / "AGENTS.md"), found)
        self.assertIn(str(real / "AGENTS.md"), found)
        self.assertIn(str(real / "docs" / "*.md"), found)
        self.assertIn("/abs/X.md", found)
        self.assertFalse(any("out.md" in item or "relative" in item for item in found))
        # No ``..`` in an absolute one either, and never a whole directory.
        anchor = str(self.root / "link")
        self.assertEqual(skill_scope.docs(["/etc/foo/../AGENTS.md", ".", "./", "/", "a/./AGENTS.md"], [anchor]),
                         sorted({os.path.join(anchor, "a", "AGENTS.md"), str(real / "a" / "AGENTS.md")}))
        self.assertEqual(skill_scope.excludes_of(dataclasses.replace(self.ctx, options={DOC_EXCLUDES: ["x", "/y"]})),
                         ("/y",))

    def test_a_denied_skill_is_left_out_by_its_folder_or_its_name_and_the_scoped_root_follows_the_policy(self):
        source = self.root / "skills"
        skill(source, "keep")
        skill(source, "polish")
        skill(source, "renamed", name="hidden-by-name")
        (source / "flat.md").write_text("---\nname: flat\n---\n", encoding="utf-8")
        policy = skill_scope.Policy(deny=frozenset({"polish", "hidden-by-name", "flat"}))
        self.assertEqual(skill_scope.left_out(source, policy), {"polish", "renamed", "flat.md"})
        self.assertEqual(skill_scope.left_out(source, skill_scope.Policy()), frozenset())
        root = skill_scope.scoped_root(self.state, "agents", source, policy)
        self.assertEqual(root, self.state / skill_scope.SCOPED_DIR / policy.digest / "agents")
        self.assertEqual(sorted(path.name for path in (root / "skills").iterdir()), ["keep"])
        # The same policy's root is brought up to date: a skill added since gets a link, one removed loses it.
        skill(source, "new")
        (source / "keep" / "SKILL.md").unlink()
        os.rmdir(source / "keep")
        skill_scope.scoped_root(self.state, "agents", source, policy)
        self.assertEqual(sorted(path.name for path in (root / "skills").iterdir()), ["new"])

    def test_turns_of_one_policy_bring_its_root_up_to_date_at_once_without_meeting(self):
        source = self.root / "skills"
        for index in range(6):
            skill(source, f"s{index}")
        skill(source, "polish")
        policy = skill_scope.Policy(deny=frozenset({"polish"}))
        errors = []
        folder = self.root / "links"
        folder.mkdir()
        targets = [str(self.root / "t1"), str(self.root / "t2")]

        def relinks(index):
            try:
                for turn in range(60):
                    private_home.relink(targets[(index + turn) % 2], folder / "keep")
            except OSError as exc:
                errors.append(exc)

        def roots():
            try:
                for _ in range(10):
                    skill_scope.scoped_root(self.state, "agents", source, policy)
            except OSError as exc:
                errors.append(exc)

        threads = [threading.Thread(target=relinks, args=(index,)) for index in range(8)]
        threads += [threading.Thread(target=roots) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual([path.name for path in folder.iterdir()], ["keep"])  # No spare left behind.
        root = self.state / skill_scope.SCOPED_DIR / policy.digest / "agents" / "skills"
        self.assertEqual(sorted(path.name for path in root.iterdir()), [f"s{index}" for index in range(6)])
        # The daily cleanup takes a policy's root no turn used for a week; a turn touches the one it uses.
        self.assertIn(skill_scope.SCOPED_DIR, maintenance_rules.Temporary.folders)

    def test_the_chain_runs_from_the_working_directory_up_to_the_project_top(self):
        repo = self.root / "repo"
        deep = repo / "a" / "b"
        deep.mkdir(parents=True)
        (repo / ".git").mkdir()
        (repo / "AGENTS.md").write_text("top")
        (repo / "a" / "AGENTS.md").write_text("mid")
        self.assertEqual(skill_scope.chain(deep), [deep, repo / "a", repo])
        self.assertTrue(skill_scope.chain_excluded(deep, [str(repo / "AGENTS.md")], ["AGENTS.md"]))
        self.assertTrue(skill_scope.chain_excluded(deep, [str(repo) + "/*/AGENTS.md"], ["AGENTS.md"]))
        self.assertFalse(skill_scope.chain_excluded(deep, [str(self.root / "AGENTS.md")], ["AGENTS.md"]))
        self.assertFalse(skill_scope.chain_excluded(deep, [], ["AGENTS.md"]))
        loose = self.root / "loose"
        loose.mkdir()
        self.assertEqual(skill_scope.chain(loose), [loose])


class RecordFieldsTest(Case):
    def test_a_repository_keeps_the_fields_it_has_and_one_without_writes_as_before(self):
        repomap.write(self.state, [
            repomap.Repo(name="alpha", path="/absolute/alpha", skills_allow=("polish",), exclude_docs=("docs/big.md",)),
            repomap.Repo(name="beta", path="/absolute/beta"),
        ])
        raw = json.loads(repomap.path(self.state).read_text(encoding="utf-8"))["repos"]
        self.assertEqual(raw[0]["skills_allow"], ["polish"])
        self.assertEqual(raw[0]["exclude_docs"], ["docs/big.md"])
        self.assertNotIn("skills_deny", raw[0])
        self.assertFalse(any(key in raw[1] for key in skill_scope.FIELDS))
        alpha, beta = repomap.read(self.state)
        self.assertEqual(repomap.scope_of(alpha), skill_scope.Scope(("polish",), (), ("docs/big.md",)))
        self.assertFalse(repomap.scope_of(beta))
        self.assertEqual(repomap.to_json(repomap.from_json(raw[0])), raw[0])

    def test_a_project_record_says_its_scope_and_an_old_one_says_nothing(self):
        record = projects.new_record(chat_id="oc_1", name="产品", project_id="proj001")
        self.assertFalse(projects.scope_of(record))
        record["skills_allow"] = ["polish"]
        self.assertEqual(projects.scope_of(record).allow, ("polish",))


class ScopeTurnTest(Case):
    def project(self, project_id, state=projects.ACTIVE, **fields):
        record = projects.new_record(chat_id="oc_1", name=project_id, project_id=project_id)
        record.update(state=state, **fields)
        projects.create(self.state, record)

    def topic(self, **data):
        path = topic_file(self.state, TOPIC)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"chat_id": "oc_1", **data}), encoding="utf-8")

    def test_a_member_topic_keeps_its_projects_and_repositorys_skills_and_loses_the_bound_ones(self):
        alpha = self.root / "alpha"
        tree = self.root / "worktrees" / "alpha"
        self.project("mine01", skills_allow=["polish"], exclude_docs=["AGENTS.md"])
        self.project("other1", skills_allow=["rlcr"])
        self.project("gone01", state=projects.CANCELLED, skills_allow=["old"])
        repomap.write(self.state, [repomap.Repo(name="alpha", path=str(alpha), skills_allow=("alpha-skill",),
                                                skills_deny=("lark",), exclude_docs=("docs/big.md",)),
                                   repomap.Repo(name="beta", path=str(self.root / "beta"), skills_allow=("beta-skill",))])
        self.topic(project={"id": "mine01", "role": projects.MEMBER},
                   repos=[{"name": "alpha", "path": str(alpha), "mode": "write", "worktree": str(tree), "source": "cli"}])
        ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), self.fail)
        self.assertEqual(ctx.options[SKILL_POLICY], {"allow": ["alpha-skill", "polish"],
                                                     "deny": ["beta-skill", "lark", "rlcr"]})
        excluded = ctx.options[DOC_EXCLUDES]
        for path in (self.home / "AGENTS.md", alpha / "docs" / "big.md", tree / "docs" / "big.md"):
            self.assertIn(str(path), excluded)
        self.assertEqual(excluded, sorted(excluded))

    def test_a_topic_of_nothing_is_left_as_it_is_and_one_beside_a_binding_project_loses_its_skills(self):
        self.topic()
        ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), self.fail)
        self.assertIs(ctx, self.ctx)
        self.project("mine01", skills_allow=["polish"])
        ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), self.fail)
        self.assertEqual(ctx.options[SKILL_POLICY], {"allow": [], "deny": ["polish"]})
        self.assertNotIn(DOC_EXCLUDES, ctx.options)

    def test_the_repository_of_the_workdir_counts(self):
        repo = self.root / "gamma"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        repomap.write(self.state, [repomap.Repo(name="gamma", path=str(repo), skills_allow=("gamma-skill",))])
        self.topic()
        ctx = scope_turn.scoped(dataclasses.replace(self.ctx, workdir=repo), make_job(topic_id=TOPIC), self.fail)
        self.assertEqual(ctx.options[SKILL_POLICY], {"allow": ["gamma-skill"], "deny": []})

    def test_a_turn_reads_the_bound_skills_file_not_every_record(self):
        self.topic()
        self.project("mine01", skills_allow=["polish"])
        self.project("done01", state=projects.DONE, skills_allow=["old"])
        self.assertEqual(projects.bound_skills(self.state), ["polish"])  # Made once from every record.
        self.assertEqual(json.loads(projects.bound_path(self.state).read_text())["projects"], {"mine01": ["polish"]})
        with mock.patch.object(projects, "_records_iter", side_effect=AssertionError("every record read")), \
                mock.patch.object(projects.file_cache, "dir_entries", side_effect=AssertionError("projects/ listed")):
            ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), self.fail)
            self.assertEqual(ctx.options[SKILL_POLICY], {"allow": [], "deny": ["polish"]})
            # A write of a record keeps its line: a new 专项, one that stops, one turned back.
            self.project("other1", skills_allow=["rlcr"])
            self.assertEqual(projects.bound_skills(self.state), ["polish", "rlcr"])
            projects.set_state(self.state, "mine01", projects.DONE)
            self.assertEqual(projects.bound_skills(self.state), ["rlcr"])
            projects.update(self.state, "other1", lambda record: record.update(skills_allow=["rlcr", "more"]))
            self.assertEqual(projects.bound_skills(self.state), ["more", "rlcr"])
        # Gone: the next turn makes it again from every record.
        projects.bound_path(self.state).unlink()
        self.assertEqual(projects.bound_skills(self.state), ["more", "rlcr"])

    def test_a_record_edited_by_hand_binds_from_its_own_topics_next_turn(self):
        self.topic(project={"id": "mine01", "role": projects.MEMBER})
        self.project("mine01")
        self.assertEqual(projects.bound_skills(self.state), [])
        path = projects.record_path(self.state, "mine01")
        record = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**record, "skills_allow": ["polish"]}), encoding="utf-8")
        self.assertEqual(projects.bound_skills(self.state), [])
        ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), self.fail)
        self.assertEqual(ctx.options[SKILL_POLICY], {"allow": ["polish"], "deny": []})
        self.assertEqual(projects.bound_skills(self.state), ["polish"])

    def test_a_repository_listed_through_a_link_keeps_its_own_skills(self):
        real = self.root / "real-repo"
        (real / ".git").mkdir(parents=True)
        (real / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        link = self.root / "link-repo"
        os.symlink(real, link)
        repomap.write(self.state, [repomap.Repo(name="linked", path=str(link), skills_allow=("repo-only",))])
        self.topic()
        for workdir in (link, real):
            topic_repos.cache.clear()
            ctx = scope_turn.scoped(dataclasses.replace(self.ctx, workdir=workdir), make_job(topic_id=TOPIC), self.fail)
            self.assertEqual(ctx.options[SKILL_POLICY], {"allow": ["repo-only"], "deny": []}, workdir)

    def test_records_that_cannot_be_read_leave_the_turn_as_it_is_with_a_line_in_the_log(self):
        logged = []
        with mock.patch.object(projects, "bound_skills", side_effect=OSError("disk")):
            ctx = scope_turn.scoped(self.ctx, make_job(topic_id=TOPIC), logged.append)
        self.assertIs(ctx, self.ctx)
        self.assertIn("OSError", logged[0])

    def test_runs_puts_the_scope_in_before_the_plugins_are_sorted(self):
        source = Path(runs.__file__).read_text(encoding="utf-8")
        prompt = source[source.index("    def _prompt("):source.index("    def _inject_plugins(")]
        self.assertLess(prompt.index("scope_turn.scoped("), prompt.index("self._inject_plugins("))


class ClaudeTest(Case):
    def settings(self, ctx) -> dict:
        argv = claude_argv.stream_argv(ClaudeBackend(), ctx)
        return json.loads(argv[argv.index("--settings") + 1]) if "--settings" in argv else {}

    def test_denied_skills_are_hidden_over_the_users_own_and_excluded_docs_join_the_externals(self):
        user = self.root / "claude-user"
        user.mkdir()
        (user / "settings.json").write_text(json.dumps({"skillOverrides": {"mine": "off", "rlcr": "off", "x": "on"}}))
        ctx = with_scope(self.ctx, deny={"polish", "rlcr"}, docs={"/absolute/repo/AGENTS.md"})
        ctx = dataclasses.replace(ctx, options={**ctx.options, EXTERNAL: {"home": str(self.home), "dir": "/out"}})
        with mock.patch.object(claude_retention, "settings_path", return_value=user / "settings.json"):
            settings = self.settings(ctx)
        self.assertEqual(settings["skillOverrides"], {"mine": "off", "polish": claude_argv.HIDDEN, "rlcr": "off", "x": "on"})
        self.assertIn("/absolute/repo/AGENTS.md", settings["claudeMdExcludes"])
        self.assertIn(str(self.home / "AGENTS.md"), settings["claudeMdExcludes"])

    def test_the_users_own_settings_are_the_ones_claude_code_reads_and_their_excludes_stay(self):
        config, home = self.root / "a-config", self.root / "z-home"
        config.mkdir()
        (home / ".claude").mkdir(parents=True)
        (config / "settings.json").write_text(json.dumps({"skillOverrides": {"s1": "off"},
                                                          "claudeMdExcludes": ["/user/keep-out.md"]}))
        (home / ".claude" / "settings.json").write_text(json.dumps({"skillOverrides": {"s1": "on", "s2": "on"}}))
        ctx = with_scope(self.ctx, deny={"polish"}, docs={"/absolute/repo/AGENTS.md"})
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config), "HOME": str(home)}):
            self.assertEqual(claude_argv.skill_overrides(ctx), {"polish": claude_argv.HIDDEN, "s1": "off"})
            self.assertEqual(claude_argv.md_excludes(ctx), ["/user/keep-out.md", "/absolute/repo/AGENTS.md"])
            self.assertEqual(claude_argv.md_excludes(self.ctx), [])  # Nothing of the turn's: the user's own are theirs.

    def test_a_turn_without_a_scope_has_neither_and_a_device_turn_gives_only_the_denied(self):
        with mock.patch.object(claude_retention, "settings_path", return_value=self.root / "none.json"):
            settings = self.settings(self.ctx)
        self.assertNotIn("skillOverrides", settings)
        self.assertNotIn("claudeMdExcludes", settings)
        device = dataclasses.replace(with_scope(self.ctx, deny={"polish"}), device="gpu-1")
        with mock.patch.object(claude_retention, "settings_path", side_effect=AssertionError("a device's are its own")):
            self.assertEqual(claude_argv.skill_overrides(device), {"polish": claude_argv.HIDDEN})


class CodexTest(Case):
    def test_denied_skills_are_turned_off_by_name(self):
        flags = appserver.server_flags(with_scope(self.ctx, allow={"a"}, deny={"polish", 'odd"name'}))
        self.assertIn('skills.config=[{name="odd\\"name",enabled=false},{name="polish",enabled=false}]', flags)
        self.assertEqual(flags[flags.index(next(f for f in flags if f.startswith("skills.config"))) - 1], "-c")
        self.assertFalse(any(flag.startswith("skills.config") for flag in appserver.server_flags(self.ctx)))

    def test_a_name_past_u_ffff_goes_in_as_it_is_and_a_folder_name_brings_its_skills_name(self):
        user = self.root / "user"
        skill(user / ".agents" / "skills", "dir-mismatch", name="front-name")
        skill(user / ".codex" / "skills", "codex-own", name="codex-front")
        ctx = with_scope(self.ctx, deny={"bad🚀skill", "dir-mismatch", "codex-own"})
        with mock.patch.object(Path, "home", return_value=user), mock.patch.dict(os.environ, {"CODEX_HOME": ""}):
            flag = appserver.skills_flag(ctx)[0]
            self.assertEqual(appserver.skills_flag(dataclasses.replace(ctx, device="gpu-1"))[0].count("name="), 3)
        self.assertIn('{name="bad🚀skill",enabled=false}', flag)
        self.assertNotIn("\\ud83d", flag)
        for name in ("dir-mismatch", "front-name", "codex-own", "codex-front"):
            self.assertIn(f'{{name="{name}",enabled=false}}', flag)

    def test_no_project_doc_only_when_an_excluded_one_is_on_its_chain(self):
        (self.home / ".git").mkdir()
        (self.home / "AGENTS.md").write_text("rules")
        on_chain = with_scope(self.ctx, docs={str(self.home / "AGENTS.md")})
        self.assertIn(appserver.NO_PROJECT_DOC, appserver.server_flags(on_chain))
        elsewhere = with_scope(self.ctx, docs={"/absolute/other/AGENTS.md"})
        self.assertNotIn(appserver.NO_PROJECT_DOC, appserver.server_flags(elsewhere))
        self.assertNotIn(appserver.NO_PROJECT_DOC, appserver.server_flags(dataclasses.replace(on_chain, device="gpu-1")))


class AntigravityTest(Case):
    def test_the_private_home_leaves_denied_skills_out_of_each_skills_directory(self):
        real = self.root / "real"
        skill(real / ".agents" / "skills", "keep")
        skill(real / ".agents" / "skills", "polish")
        skill(real / ".gemini" / "skills", "rlcr")
        skill(real / ".gemini" / "skills", "other")
        skill(real / ".gemini" / "config" / "skills", "rlcr")
        (real / ".agents" / "AGENTS.md").write_text("own")
        ctx = with_scope(self.ctx, deny={"polish", "rlcr"})
        homes = agy_home.Homes(ctx)
        try:
            private = Path(homes.env({"HOME": str(real)})["HOME"])
            self.assertEqual(sorted(p.name for p in (private / ".agents" / "skills").iterdir()), ["keep"])
            self.assertEqual(sorted(p.name for p in (private / ".gemini" / "skills").iterdir()), ["other"])
            self.assertEqual(list((private / ".gemini" / "config" / "skills").iterdir()), [])
            self.assertTrue((private / ".agents" / "AGENTS.md").is_symlink())
        finally:
            homes.close()
        self.assertEqual(sorted(p.name for p in (real / ".agents" / "skills").iterdir()), ["keep", "polish"])

    def test_a_home_without_agents_gets_no_empty_skills_directory(self):
        real = self.root / "real"
        skill(real / ".gemini" / "skills", "rlcr")
        homes = agy_home.Homes(with_scope(self.ctx, deny={"rlcr"}))
        try:
            private = Path(homes.env({"HOME": str(real)})["HOME"])
            self.assertFalse(os.path.lexists(private / ".agents"))
            self.assertEqual(list((private / ".gemini" / "skills").iterdir()), [])
        finally:
            homes.close()

    def test_without_a_policy_the_skills_directories_are_the_real_ones(self):
        real = self.root / "real"
        skill(real / ".agents" / "skills", "polish")
        homes = agy_home.Homes(self.ctx)
        try:
            private = Path(homes.env({"HOME": str(real)})["HOME"])
            self.assertTrue((private / ".agents").is_symlink())
        finally:
            homes.close()


class DshTest(Case):
    def test_denied_skills_come_from_roots_of_the_policys_own_and_an_excluded_doc_drops_the_project_files(self):
        agents = self.root / "user"
        skill(agents / ".agents" / "skills", "keep")
        skill(agents / ".agents" / "skills", "polish")
        (self.home / "AGENTS.md").write_text("home rules")
        ctx = with_scope(self.ctx, deny={"polish"}, docs={str(self.home / "AGENTS.md")})
        with mock.patch.object(Path, "home", return_value=agents), \
                mock.patch.object(dsh_bridge, "native_home", return_value=self.root / "dsh-home"):
            rows = {row["id"]: row["config"] for row in dsh_bridge.scope_rows(ctx)}
        root = Path(rows["skill-filesystem"]["agentsHome"])
        self.assertEqual(sorted(p.name for p in (root / "skills").iterdir()), ["keep"])
        self.assertTrue(Path(rows["skill-filesystem"]["dshHome"]).is_dir())
        self.assertEqual(rows["agent-instructions"], {"maxBytes": dsh_bridge.INSTRUCTION_BYTES,
                                                      "instructionFileCandidates": [], "localInstructionFileCandidates": []})
        self.assertEqual(dsh_bridge.scope_rows(self.ctx), [])
        self.assertEqual(dsh_bridge.scope_rows(with_scope(self.ctx, docs={"/absolute/x/AGENTS.md"})), [])


class AcpTest(Case):
    def test_the_session_requests_carry_the_scope_in_their_meta_only_when_there_is_one(self):
        ctx = with_scope(self.ctx, allow={"a"}, deny={"b"}, docs={"/absolute/AGENTS.md"})
        meta = acp_bridge.scope_meta(ctx)
        self.assertEqual(meta, {"covey": {"skillPolicy": {"allow": ["a"], "deny": ["b"]},
                                          "docExcludes": ["/absolute/AGENTS.md"]}})
        self.assertEqual(acp_bridge.scope_meta(self.ctx), {})
        sent = []
        session = acp_bridge.Session(SimpleNamespace(name="fake"), ctx, [], {}, self.home)
        session.offer = acp_offer.Offer()
        with mock.patch.object(acp_bridge.Session, "authed",
                               side_effect=lambda method, params: sent.append((method, params)) or {"sessionId": "s1"}):
            session.opened("", mcp=(), meta=meta)
            session.opened("", mcp=())
        self.assertEqual(sent[0], ("session/new", {"cwd": str(self.home), "mcpServers": [], "_meta": meta}))
        self.assertEqual(sent[1], ("session/new", {"cwd": str(self.home), "mcpServers": []}))


def install(paths, plugin_id, skill_name, description="用内网浏览器读文档。第二句话不进索引。"):
    version_dir = paths.plugin_version_dir(plugin_id, "1.0.0")
    folder = version_dir / "skills" / skill_name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {skill_name}\ndescription: {description}\n---\n# s\n", encoding="utf-8")
    manifest = {
        "manifest_version": 1, "id": plugin_id, "name": plugin_id, "version": "1.0.0", "description": "d",
        "publisher": "covey-test", "homepage": "https://example.com", "license": "MIT", "official_protocol": True,
        "risk_notice": "", "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "contributes": {"declarative": {"skills": [{"name": skill_name, "path": f"skills/{skill_name}",
                                                    "scopes": ["topic"]}], "prompts": []}, "mcp_servers": []},
        "permissions": {"network_hosts": [], "local_data": True, "connections": [], "write_confirmation": "none",
                        "risk_level": "low", "summary": ["t"]},
    }
    (version_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    plugin_store.upsert_installed(paths, plugin_id, {"id": plugin_id, "name": plugin_id, "current_version": "1.0.0",
                                                     "enabled": True, "runtime_kind": "declarative",
                                                     "activation": "declarative"})


class PluginIndexTest(Case):
    def setUp(self):
        super().setUp()
        self.paths = plugin_store.PluginPaths(data_home=self.root / "data", state_dir=self.state)
        plugin_store.ensure_layout(self.paths)
        install(self.paths, "browser", "covey-browser")
        install(self.paths, "phone", "covey-phone", description="x" * 200)
        install(self.paths, "fleet", "covey-fleet")
        plugin_store.rebuild_active_skills(self.paths)
        self.index = self.paths.active_skills_dir / plugin_store.INDEX_FILE

    def test_the_index_has_one_line_per_skill_with_its_first_sentence_and_path(self):
        lines = [line for line in self.index.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
        live = self.paths.active_skills_dir
        self.assertEqual(lines[0], f"- browser/covey-browser：用内网浏览器读文档。（`{live / 'browser-covey-browser' / 'SKILL.md'}`）")
        self.assertIn("x" * plugin_store.INDEX_SUMMARY_CHARS + "…", lines[2])
        self.assertEqual(plugin_store.index_summary("Reads pages, e.g. wiki ones. Then more."), "Reads pages, e.g. wiki ones.")
        self.assertEqual(len(lines), 3)
        # Disabled plugins leave the index with their links.
        plugin_store.set_enabled(self.paths, "fleet", False)
        plugin_store.rebuild_active_skills(self.paths)
        self.assertNotIn("covey-fleet", self.index.read_text(encoding="utf-8"))

    def test_skills_are_on_demand_unless_resident_or_allowed_and_a_denied_one_is_withheld(self):
        record = plugin_store.read_registry(self.paths)["fleet"]
        plugin_store.upsert_installed(self.paths, "fleet", {**record, plugin_store.RESIDENT_KEY: True})
        ctx = with_scope(self.ctx, allow={"browser"}, deny={"covey-phone"})
        bundle = plugin_inject.prepare_turn(ctx, paths=self.paths)
        self.assertEqual([(item.name, item.resident) for item in bundle.skills],
                         [("covey-browser", False), ("covey-fleet", True)])
        self.assertEqual(bundle.on_demand, ())
        self.assertEqual(bundle.withheld, ("covey-phone",))
        plain = plugin_inject.prepare_turn(self.ctx, paths=self.paths)
        self.assertEqual([item.name for item in plain.on_demand], ["covey-browser", "covey-phone"])
        self.assertEqual(plain.index, self.index)
        # Only the resident one goes into the workspace's shared projection; the one this scope allows is named by path.
        seeded = self.root / "seeded"
        (seeded / ".skills").mkdir(parents=True)
        (seeded / ".covey-home").write_text("{}")
        projected, rest = plugin_inject.sync_workspace_plugin_skills(seeded, bundle)
        self.assertTrue(projected)
        self.assertEqual(sorted(p.name for p in (seeded / ".skills" / "_covey_plugins").iterdir()), ["fleet-covey-fleet"])
        self.assertEqual([item.name for item in rest], ["covey-browser"])
        # Antigravity mounts the mounted ones alone.
        links = plugin_inject.turn_skill_links(plugin_inject.apply_to_context(ctx, bundle))
        self.assertEqual([name for name, _ in links], ["browser-covey-browser", "fleet-covey-fleet"])
        self.assertEqual([name for name, _ in plugin_inject.turn_skill_links(plugin_inject.apply_to_context(self.ctx, plain))],
                         ["fleet-covey-fleet"])

    def test_one_topics_deny_never_changes_the_workspaces_shared_projection(self):
        for plugin_id in ("fleet", "browser"):
            record = plugin_store.read_registry(self.paths)[plugin_id]
            plugin_store.upsert_installed(self.paths, plugin_id, {**record, plugin_store.RESIDENT_KEY: True})
        seeded = self.root / "seeded"
        (seeded / ".skills").mkdir(parents=True)
        (seeded / ".covey-home").write_text("{}")
        shared = seeded / ".skills" / "_covey_plugins"
        both = ["browser-covey-browser", "fleet-covey-fleet"]
        for deny in ((), {"browser"}, {"browser", "fleet"}):
            bundle = plugin_inject.prepare_turn(with_scope(self.ctx, deny=deny), paths=self.paths)
            plugin_inject.sync_workspace_plugin_skills(seeded, bundle)
            self.assertEqual(sorted(p.name for p in shared.iterdir()), both, deny)
            self.assertFalse(any(item.plugin_id in deny for item in bundle.skills))
        # A turn that mounted some and one that mounts none: the second drops what the first put in its options.
        first = plugin_inject.prepare_turn(self.ctx, paths=self.paths)
        ctx = plugin_inject.apply_to_context(self.ctx, first)
        self.assertIn(plugin_inject.SKILLS_OPTION, ctx.options)
        none = plugin_inject.prepare_turn(with_scope(self.ctx, deny={"browser", "fleet"}), paths=self.paths)
        self.assertNotIn(plugin_inject.SKILLS_OPTION, plugin_inject.apply_to_context(ctx, none).options)
        self.assertNotIn(plugin_inject.SKILLS_DIR_OPTION, plugin_inject.apply_to_context(ctx, none).options)

    def test_the_turn_note_is_one_line_to_the_index_on_every_harness(self):
        bundle = plugin_inject.prepare_turn(with_scope(self.ctx, deny={"covey-fleet"}), paths=self.paths)
        note = plugin_inject.skills_prompt_note((), bundle)
        self.assertEqual(note.count("\n"), 0)
        self.assertIn(f"`{self.index}`", note)
        self.assertIn("covey-browser、covey-phone", note)
        self.assertIn("其余的这一轮不用", note)
        self.assertNotIn("covey-fleet", note)
        # No index yet (built by an older release): the on-demand ones are named by path as before.
        self.index.unlink()
        old = plugin_inject.prepare_turn(self.ctx, paths=self.paths)
        self.assertIsNone(old.index)
        self.assertIn("browser/covey-browser：`", plugin_inject.skills_prompt_note((), old))
        plugin_store.rebuild_active_skills(self.paths)
        for name in ("claude", "agy", "dsh", "acp", "codex"):
            harness = SimpleNamespace(spec=HarnessSpec(name, name, name, "c", "C", "c", "c", None, None),
                                      backend=SimpleNamespace())
            runner = runs.Runs(harness, runtime=SimpleNamespace(log=lambda _msg: None), interaction=None, forks=None,
                               switch=None, cards=None, questions=None, compaction=None, rewinds=None,
                               record_job_state=None)
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.root / "data")}):
                ctx, note = runner._inject_plugins(self.ctx, make_job(topic_id=TOPIC))
            self.assertIn("[插件技能按需读]", note, name)
            self.assertNotIn("[已启用的插件技能", note, name)
            self.assertNotIn(plugin_inject.SKILLS_OPTION, ctx.options, name)


if __name__ == "__main__":
    unittest.main()
