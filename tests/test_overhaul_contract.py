"""The overhaul's frozen contract (A0, FINAL-SPEC): the web's v43 memory keys on both sides and their golden samples, the
absolute similarity and the ranking, the new store's short codes, and the prompt's hooks that change nothing until a
package fills them (a turn's rules and message as before; a resumed session's turn records the memory it carries).

The web's data contract both sides copy by hand (T1161, docs/web.md 数据约定): the outbox's kinds, the sync items' types,
the settings' ``what``, memory_edit's actions and the limits written twice (core/web_sync.py, app/web_*.py and core/* on
Covey's side; web/shared/ and web/server/ on the page's), each a list or a number on both sides with the differences
that are meant named below; and the self-hosted page's tables (web/server/selfhost/schema.ts) against the one-command
deploy's (web/deploy/<platform>/schema.sql, docs/web.md), the known differences named too."""
from __future__ import annotations

import dataclasses
import inspect
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import UNSET_OFF, make_context, quiet
from support.fake_backends import FakeBackend
from support.world import harness_app
from covey.app.proxy import owner_send as owner_send_app
from covey.app.turns import home_turn, repos_turn
from covey.app.web import web_collect, web_files, web_memory, web_ops, web_panel_slot, web_plugins, web_report_dm, web_settings
from covey.cards import owner_send as owner_send_cards
from covey.app.memory import memory_turn
from covey.app.questions import question_dedup
from covey.app.prompts import turn_tail
from covey.backends.claude.bridge import CLAUDE_SPEC
from covey.backends.claude.sessions import ClaudeSessionStore
from covey.core import (avatars, gates, home, home_files, home_switch, memory_rank, memstore, night_auto_advance, notes, owner_send as owner_send_core, plugin_manifest, projects, quota, repomap, revisit_checks, role_rules, run_dir, schedules,
                        topic_repos, web_sync)
from covey.core.jobs import BridgeReplyJob as ReplyJob

REPO = Path(__file__).resolve().parents[1]
API = REPO / "web" / "shared" / "api.interface.ts"
SCHEDULES_TS = REPO / "web" / "shared" / "schedules.ts"
MEMORY_EDIT_TS = REPO / "web" / "server" / "modules" / "workbench" / "workbench.memory-edit.ts"
PLUGINS_TS = REPO / "web" / "server" / "modules" / "workbench" / "workbench.plugins.ts"
SNAPSHOT_TS = REPO / "web" / "server" / "modules" / "workbench" / "workbench.snapshot.ts"
UTIL_TS = REPO / "web" / "server" / "modules" / "workbench" / "workbench.util.ts"
PANELS_TS = REPO / "web" / "server" / "modules" / "workbench" / "workbench.panels.ts"
QUOTA_TS = REPO / "web" / "client" / "src" / "cv" / "quota.ts"
QUOTA_TSX = REPO / "web" / "client" / "src" / "cv" / "Quota.tsx"
SELFHOST_SCHEMA = REPO / "web" / "server" / "selfhost" / "schema.ts"
# The one-command deploy's tables (docs/web.md 一键部署): the one schema.sql under web/deploy/.
HOSTED_SCHEMA = next((REPO / "web" / "deploy").glob("*/schema.sql"))
GOLDEN = REPO / "tests" / "golden" / "web_memory_v43.json"
ENTRY_FIELDS = {"key", "code", "kind", "scope", "title", "text", "status", "said", "by", "origin", "rev"}


def ts_array(name: str, path: Path | None = None) -> list[str]:
    found = re.search(rf"export const {name} = \[(.*?)\] as const;", (path or API).read_text(encoding="utf-8"), re.S)
    return re.findall(r"'([^']+)'", re.sub(r"//[^\n]*", "", found.group(1)))


def ts_number(name: str, path: Path | None = None) -> int:
    """A number constant of the page's TypeScript (``const NAME = 20 * 1024 * 1024;``), exported or not."""
    found = re.search(rf"(?:export )?const {name}(?:: number)? = ([0-9_ *]+);", (path or API).read_text(encoding="utf-8"))
    value = 1
    for factor in found.group(1).split("*"):
        value *= int(factor.strip().replace("_", ""))
    return value


class WebContractTest(unittest.TestCase):
    def test_both_sides_have_the_seven_keys_and_the_same_memory_key_pattern(self):
        self.assertEqual(ts_array("SETTINGS_KEYS"), list(web_sync.SETTINGS_KEYS))
        self.assertIn("quota", web_sync.SETTINGS_KEYS)
        literal = re.search(r"export const MEMORY_KEY_RE = /(.*)/;", API.read_text(encoding="utf-8")).group(1)
        self.assertEqual(literal, web_sync.MEMORY_KEY_RE.pattern)
        for bad in ("memory:t:" + "a" * 32, "memory:p:AB12CD", "memory:p:abc", "memory:", "memory:import:1000", "memory:index2"):
            self.assertIsNone(web_sync.MEMORY_KEY_RE.match(bad), bad)
        for name in ("memory:p:" + "z" * 32, "memory:import:999"):
            self.assertLessEqual(len(name), 64)  # sync_state.name is varchar(64).
        # v80: plugin center keys match on both sides and fit inside sync_state.name varchar(64).
        api_text = API.read_text(encoding="utf-8")
        plugin_id_lit = re.search(r"export const PLUGIN_ID_RE = /(.*)/;", api_text).group(1)
        plugin_key_lit = re.search(r"export const PLUGIN_KEY_RE = /(.*)/;", api_text).group(1)
        self.assertEqual(plugin_id_lit, web_sync.PLUGIN_ID_RE.pattern)
        self.assertEqual(plugin_key_lit, web_sync.PLUGIN_KEY_RE.pattern)
        self.assertEqual(web_sync.PLUGINS_FROM, 80)
        for ok in ("plugin:index", "plugin:item:feishu-personal", "plugin:item:" + "a" * 32):
            self.assertIsNotNone(web_sync.PLUGIN_KEY_RE.match(ok), ok)
            self.assertLessEqual(len(ok), 64)
        for bad in ("plugin:", "plugin:item:", "plugin:item:BadUpper", "plugin:item:-bad", "plugin:item:" + "a" * 33):
            self.assertIsNone(web_sync.PLUGIN_KEY_RE.match(bad), bad)

    def test_the_golden_samples_have_every_key_and_entries_of_the_frozen_shape(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(golden["version"], 45)  # v45: the one-page 记忆 (no previews, imports, 体检, rooms).
        keys = set(golden["keys"])
        self.assertTrue(all(web_sync.MEMORY_KEY_RE.match(key) for key in keys), keys)
        for kind in ("index", "global", "topics"):
            self.assertIn(f"memory:{kind}", keys)
        self.assertTrue(any(key.startswith("memory:p:") for key in keys))
        self.assertFalse(any(key == "memory:previews" or key.startswith("memory:import:") for key in keys))
        self.assertEqual(golden["keys"]["memory:index"]["version"], web_memory.V45)
        self.assertFalse({"health", "imports"} & set(golden["keys"]["memory:index"]))
        entries = [*golden["keys"]["memory:global"]["entries"],
                   *(e for topic in golden["keys"]["memory:topics"]["topics"] for e in topic["entries"]),
                   *next(v for k, v in golden["keys"].items() if k.startswith("memory:p:"))["entries"]]
        self.assertTrue(entries)
        for entry in entries:
            self.assertLessEqual(ENTRY_FIELDS, set(entry), entry.get("key"))
            self.assertIn(entry["kind"], memstore.KINDS)
            self.assertIn(entry["scope"], memstore.SCOPES)
            self.assertIn(entry["status"], memstore.STATUSES)
            self.assertIn(entry["by"], memstore.BY)
            self.assertTrue(memstore.is_code(entry["code"]), entry["code"])
            self.assertLessEqual(len(entry["title"]), memstore.TITLE_CHARS)
            limit = memstore.DECISION_CHARS if entry["kind"] == "decision" else memstore.TEXT_CHARS
            self.assertLessEqual(len(entry["text"]), limit)
        actions = {edit["action"] for edit in golden["edits"]}
        self.assertEqual(actions, set(ts_array("MEMORY_EDIT_ACTIONS_V43")))
        self.assertEqual(list(web_memory.ACTIONS_V43), ts_array("MEMORY_EDIT_ACTIONS_V43"))  # The Bridge does each of them (M4).
        self.assertTrue(all(edit.get("v") == 43 for edit in golden["edits"]))
        self.assertLessEqual({"repos_set", "repos_add", "repos_remove", "worktrees_prune"}, set(ts_array("SETTINGS_WHATS")))
        self.assertNotIn("/home/", GOLDEN.read_text(encoding="utf-8"))


# Names on one side only, each with the reason; a name here that is on both sides, or on neither, fails the test.
COVEY_ONLY_KINDS = {"login": "自托管网页的登录确认：服务端自己写进发件箱（server/selfhost/auth.service.ts），页面不发"}
PAGE_ONLY_KINDS: dict[str, str] = {}
PAGE_ONLY_TYPES = {"login": "自托管网页收 Covey 推来的登录结果（login_requests 表）；Covey 一侧是 app/web/web_login.py 推的，不进 TYPES"}
COVEY_ONLY_WHATS = {"redaction": "已下线功能的拒收存根（web_settings.change_redaction），网页早已不发（docs/legacy.md）",
                    "terms": "已下线功能的拒收存根（web_settings.change_terms），网页早已不发（docs/legacy.md）"}


class WebSyncContractTest(unittest.TestCase):
    """The lists and limits Covey's side and the page's side each write down (T1161); a change on one side alone fails here."""

    def one_sided(self, covey: set, page: set, covey_only: dict, page_only: dict, what: str):
        self.assertEqual(covey - page, set(covey_only), f"{what}: only on Covey's side")
        self.assertEqual(page - covey, set(page_only), f"{what}: only on the page's side")

    def test_the_contract_version_is_the_same_on_both_sides(self):
        # The handshake (docs/compat.md 弃用预告): Covey pushes CONTRACT_VERSION, the page answers with its own; a bump on one
        # side alone would tell every page it is out of date, or never tell one that is.
        page = re.search(r"^export const CONTRACT_VERSION = (\d+);$", API.read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(page, "web/shared/api.interface.ts has no CONTRACT_VERSION")
        self.assertEqual(int(page.group(1)), web_sync.CONTRACT_VERSION)

    def test_the_harness_actions_are_the_gate_tables_features_on_both_sides(self):
        # v62: a topic's ``actions`` (app/web/web_switch.py harness_fields) are core/gates.py FEATURES keys, in its order; the
        # page's server keeps only those it knows (workbench.shapes.ts harnessActionsOf), so a key on one side alone is lost.
        self.assertEqual(ts_array("HARNESS_ACTIONS"), list(gates.FEATURES))

    def test_the_outbox_kinds_are_the_same_on_both_sides_and_covey_does_each(self):
        page = ts_array("OUTBOX_KINDS")
        self.assertEqual(len(page), len(set(page)))
        self.one_sided(set(web_sync.KINDS), set(page), COVEY_ONLY_KINDS, PAGE_ONLY_KINDS, "outbox kinds")
        handled = set(re.findall(r'"(\w+)": self\.', inspect.getsource(web_ops.Ops.run)))  # Ops.run's table of handlers.
        self.assertEqual(handled, set(web_sync.KINDS))
        self.assertNotIn("memory_fix", page)  # Gone on both sides (v31; Covey T908, the page T1161).
        for schema in (SELFHOST_SCHEMA, HOSTED_SCHEMA):
            width = int(re.search(r"\bkind varchar\((\d+)\)", schema.read_text(encoding="utf-8")).group(1))
            self.assertTrue(all(len(kind) <= width for kind in {*web_sync.KINDS, *page}), schema.name)  # outbox.kind's column.

    def test_the_sync_types_and_the_settings_whats_are_the_same_on_both_sides(self):
        self.one_sided(set(web_sync.TYPES), set(ts_array("SYNC_TYPES")), {}, PAGE_ONLY_TYPES, "sync types")
        whats = ts_array("SETTINGS_WHATS")
        self.assertEqual(len(whats), len(set(whats)))
        self.one_sided(set(web_settings.CHANGES), set(whats), COVEY_ONLY_WHATS, {}, "settings whats")

    def test_the_autonomy_override_modes_are_the_same_on_both_sides(self):
        # v102: a topic's or a project's own 托管 (topic_autonomy, project_autonomy): the page's server lets a mode through by
        # this list (workbench.outbox-check.ts autonomyShape), Covey sets it (core/autonomy_scope.py parse_mode).
        from covey.core import autonomy_scope

        self.assertEqual(ts_array("AUTONOMY_OVERRIDE_MODES"), list(autonomy_scope.MODES))

    def test_the_autonomy_ops_are_the_same_on_both_sides(self):
        # v101: the page's server lets an ``autonomy`` change through by its op (workbench.outbox-check.ts), Covey makes it
        # (core/night_auto_advance.py edit): an op on one side alone is refused by the other.
        self.assertEqual(ts_array("AUTONOMY_OPS"), list(night_auto_advance.OPS))

    def test_memory_edit_has_the_same_actions_and_batch_on_both_sides(self):
        self.assertEqual(list(web_memory.ACTIONS_V43), ts_array("MEMORY_EDIT_ACTIONS_V43"))
        self.assertEqual(list(web_memory.BATCH_ACTIONS), ts_array("MEMORY_BATCH_ACTIONS"))
        self.assertEqual(web_memory.BATCH_MAX, ts_number("MEMORY_BATCH_MAX", MEMORY_EDIT_TS))
        self.assertEqual(list(memstore.KINDS), ts_array("MEMORY_KINDS"))
        self.assertEqual(list(memstore.SCOPES), ts_array("MEMORY_SCOPES"))

    def test_a_turns_plain_body_reaches_the_page_from_either_server(self):
        # v97: the self-hosted and the hosted page run one server (web/server), which stores a turn's data whole (turns.data,
        # both schemas) but hands the page only the turn fields its turnExtras lists, dropping the others without a word.
        extras = re.search(r"^function turnExtras\(.*?^}", SNAPSHOT_TS.read_text(encoding="utf-8"), re.M | re.S)
        self.assertIsNotNone(extras, "workbench.snapshot.ts has no turnExtras")
        self.assertIn("out.plain_body = clipBody(d.plain_body)", extras.group(0))
        self.assertRegex(API.read_text(encoding="utf-8"), r"(?m)^  plain_body\?: string;$")  # TurnView, what the page reads.
        self.assertEqual(web_sync.BODY_BYTES, ts_number("MAX_BODY_BYTES", UTIL_TS))  # Cut alike on both sides, as the body is.

    def test_a_member_turns_handed_back_line_reaches_the_page_from_either_server(self):
        # An optional field, the contract's version unchanged: turnExtras hands ``handed_back`` on (cut to HANDED_BACK_MAX),
        # which holds the line of a project with the longest name, and TurnView has it for the page.
        from covey.cards.answer_card import handed_words
        from covey.core import limits

        extras = re.search(r"^function turnExtras\(.*?^}", SNAPSHOT_TS.read_text(encoding="utf-8"), re.M | re.S)
        self.assertIsNotNone(extras, "workbench.snapshot.ts has no turnExtras")
        self.assertIn("out.handed_back = oneLine(d.handed_back, HANDED_BACK_MAX)", extras.group(0))
        self.assertRegex(API.read_text(encoding="utf-8"), r"(?m)^  handed_back\?: string;$")
        longest = handed_words("名" * limits.PROJECT_NAME_CHARS)
        self.assertLessEqual(len(longest), ts_number("HANDED_BACK_MAX", SNAPSHOT_TS))

    def test_an_answers_files_line_reaches_the_page_from_either_server(self):
        # v100: the answer turn's ``attachments`` (app/web/web_said.py answer_view) is one of the turn fields turnExtras hands on.
        extras = re.search(r"^function turnExtras\(.*?^}", SNAPSHOT_TS.read_text(encoding="utf-8"), re.M | re.S)
        self.assertIsNotNone(extras, "workbench.snapshot.ts has no turnExtras")
        self.assertIn("out.attachments = attachments", extras.group(0))
        self.assertRegex(API.read_text(encoding="utf-8"), r"(?m)^  attachments\?: string\[\];$")  # TurnView, what the page reads.

    def test_running_live_output_fields_reach_the_page_from_either_server(self):
        # Optional live-turn output signals (first_output, last_activity_at, has_steps): Covey writes them from one helper
        # (app/web/web_turns.py live_activity) and the web server forwards them through turnView, RUNNING_DATA/runningNow, and progressOf.
        from covey.app.web import web_turns

        self.assertTrue(callable(getattr(web_turns, "live_activity", None)))
        snap_ts = SNAPSHOT_TS.read_text(encoding="utf-8")
        shapes_ts = (REPO / "web" / "server" / "modules" / "workbench" / "workbench.shapes.ts").read_text(encoding="utf-8")
        api_ts = API.read_text(encoding="utf-8")
        for field in ("first_output", "last_activity_at", "has_steps"):
            self.assertIn(f"d.{field}", snap_ts, f"workbench.snapshot.ts must forward {field}")
            self.assertIn(f"'{field}'", snap_ts, f"RUNNING_DATA must include {field}")
            self.assertRegex(api_ts, rf"(?m)^  {field}\?:", f"api.interface.ts must declare {field}")
        for field in ("first_output", "has_steps"):
            self.assertIn(f"d.{field}", shapes_ts, f"workbench.shapes.ts progressOf must forward {field}")

    def test_the_panel_slot_is_the_same_on_both_sides(self):
        # v110 插件面板槽: Covey pushes a panel's events and bundle (app/web/web_panel_slot.py) and takes a say from it and its
        # calls; the page's server keeps or lets through only what its own copies of these say (workbench.panels.ts).
        from covey.app.plugins import panel_events
        from covey.core import mcp_tap

        api = API.read_text(encoding="utf-8")

        def ts_regex(name):
            return re.search(rf"^export const {name} = /(.*)/;$", api, re.M).group(1)

        self.assertLessEqual(web_sync.PANEL_FROM, web_sync.CONTRACT_VERSION)
        self.assertEqual(ts_regex("PANEL_ID_RE"), plugin_manifest.PANEL_ID_RE.pattern)
        self.assertEqual(ts_regex("PANEL_ACTION_RE"), web_sync.PANEL_ACTION_RE.pattern)
        self.assertEqual(ts_regex("PANEL_TOOL_RE"), plugin_manifest.MCP_TOOL_NAME_RE.pattern)
        self.assertEqual(ts_number("PANEL_BUNDLE_MAX_BYTES"), plugin_manifest.PANEL_MAX_TOTAL_BYTES)
        self.assertEqual(ts_number("PANEL_CALL_ARGS_MAX_BYTES"), web_plugins.MAX_PANEL_CALL_ARGS_BYTES)
        self.assertEqual(ts_number("PANEL_EVENT_INLINE_MAX_BYTES"), web_sync.PANEL_EVENT_INLINE_MAX_BYTES)
        self.assertEqual(ts_number("PANEL_STRUCTURED_MAX_BYTES"), web_sync.PANEL_STRUCTURED_MAX_BYTES)
        self.assertEqual(ts_number("PANEL_EVENTS_KEPT"), web_sync.PANEL_EVENTS_KEPT)
        self.assertEqual(ts_number("PANEL_REFS_MAX"), web_sync.PANEL_REFS_MOST)
        self.assertEqual(ts_number("PANEL_READ_TOOLS_MAX"), web_sync.PANEL_READ_TOOLS_MAX)
        self.assertEqual(web_sync.PANEL_READ_TOOLS_MAX, plugin_manifest.MAX_MCP_TOOL_DECLS)
        plugin_op_union = re.search(r"export type PluginOpResultData =(.*?);", api, re.S).group(1)
        self.assertIn("PanelCallResult", plugin_op_union)
        self.assertGreaterEqual(ts_number("PANEL_POLL_EVENTS"), web_panel_slot.PUSH_MOST)
        self.assertEqual((ts_number("PANEL_SUMMARY_MAX_CHARS"), ts_number("PANEL_SUMMARY_KPIS_MAX"), ts_number("PANEL_KPI_KEY_MAX_CHARS"),
                          ts_number("PANEL_KPI_VALUE_MAX_CHARS")),
                         (mcp_tap.SUMMARY_TEXT_MAX, mcp_tap.SUMMARY_KPIS_MAX, mcp_tap.SUMMARY_KPI_KEY_MAX, mcp_tap.SUMMARY_KPI_VAL_MAX))
        self.assertEqual(set(ts_array("PANEL_EVENT_KINDS")), set(panel_events._PANEL_EVENT_KINDS))
        self.assertEqual(set(ts_array("PANEL_SUMMARY_TONES")), set(mcp_tap.SUMMARY_TONES))
        phases = re.search(r"const PHASES = \[(.*?)\] as const;", PANELS_TS.read_text(encoding="utf-8")).group(1)
        self.assertEqual(set(re.findall(r"'([^']+)'", phases)), set(panel_events._PANEL_EVENT_PHASES))
        panels = PANELS_TS.read_text(encoding="utf-8")
        exclusive = re.search(r"export const PANEL_SAY_EXCLUSIVE = \[(.*?)\];", panels).group(1)
        self.assertEqual(re.findall(r"'([^']+)'", exclusive), list(web_panel_slot.SAY_EXCLUSIVE))
        origin_keys = re.search(r"const ORIGIN_KEYS = \[(.*?)\];", panels).group(1)
        self.assertEqual(set(re.findall(r"'([^']+)'", origin_keys)), set(web_panel_slot.ORIGIN_KEYS))
        extras = re.search(r"^function turnExtras\(.*?^}", SNAPSHOT_TS.read_text(encoding="utf-8"), re.M | re.S)
        self.assertIn("out.panel_origin = panelOrigin", extras.group(0))  # The owner's turn says which panel its words came from.
        self.assertIn("t.data->'panel_refs' as panel_refs", SNAPSHOT_TS.read_text(encoding="utf-8"))

    def test_question_provenance_and_by_number_contract_reach_both_servers(self):
        # v115: Bridge's web_pairing.question writes summary, source_topics (up to MAX_SOURCE_TOPICS) and source_topics_omitted
        # into questions.data; web/server must forward them via questionView and expose GET /api/topics/by-number/:number.
        from covey.app.web import web_pairing

        api = API.read_text(encoding="utf-8")
        snap = SNAPSHOT_TS.read_text(encoding="utf-8")
        ctrl = (REPO / "web/server/modules/workbench/workbench.controller.ts").read_text(encoding="utf-8")
        self.assertEqual(ts_number("QUESTION_SOURCE_TOPICS_MAX"), web_pairing.MAX_SOURCE_TOPICS)
        self.assertRegex(api, r"(?m)^  summary\?: string;$")
        self.assertRegex(api, r"(?m)^  source_topics\?: QuestionSourceRef\[\];$")
        self.assertRegex(api, r"(?m)^  source_topics_omitted\?: number;$")
        self.assertIn("export type TopicByNumberResponse =", api)
        qview = re.search(r"^export function questionView\(.*?^}", snap, re.M | re.S)
        self.assertIsNotNone(qview, "workbench.snapshot.ts has no questionView")
        for needle in ("questionSummaryOf(d.summary)", "questionSourcesOf(d.source_topics)", "source_topics_omitted"):
            self.assertIn(needle, qview.group(0))
        self.assertIn("@Get('topics/by-number/:number')", ctrl)

    def test_the_groups_and_the_sidebar_are_the_same_on_both_sides(self):
        # v112 分组和侧栏偏好: Covey checks a group_create, a group_upgrade and a sidebar_prefs (app/web/web_group_ops.py,
        # core/sidebar_store.py); the page's server lets through only what its own copies of these say (workbench.outbox-check.ts).
        from covey.app.web import web_group_ops
        from covey.core import sidebar_store

        api = API.read_text(encoding="utf-8")
        self.assertEqual(web_sync.SIDEBAR_FROM, 112)
        self.assertEqual(ts_array("PROJECT_MODES"), [projects.MODE_PROJECT, projects.MODE_GROUP])
        self.assertEqual(ts_array("SIDEBAR_SORTS"), list(sidebar_store.SORTS))
        self.assertEqual(ts_array("SIDEBAR_OPS"), list(sidebar_store.OPS))
        self.assertEqual(ts_array("SIDEBAR_CLEAR_SCOPES"), list(sidebar_store.CLEAR_SCOPES))
        self.assertEqual(ts_number("SIDEBAR_KEYS_MAX"), sidebar_store.KEYS_MAX)
        self.assertEqual(re.search(r"^export const SIDEBAR_KEY_RE = /\^(.*)\$/u;$", api, re.M).group(1), sidebar_store.KEY_RE.pattern)
        self.assertEqual(ts_number("GROUP_TOPICS_MAX"), web_group_ops.GROUP_TOPICS_MAX)
        self.assertEqual(ts_number("PROJECT_GOAL_MAX"), projects.GOAL_CHARS)
        fields = re.search(r"export interface SettingsSidebar \{(.*?)\n\}", api, re.S).group(1)
        self.assertEqual(re.findall(r"^  (\w+):", fields, re.M), list(sidebar_store.empty()))

    def test_the_v113_desk_state_custody_and_inline_context_contract(self):
        # v113 工作台一期状态、双态托管与内联问题上下文: 校验双端枚举、上限、3 个新 kind 与 snapshot 透传（compact=1 不剥离）.
        from covey.app.project import custody
        from covey.core import desk_state

        self.assertEqual(ts_array("DESK_STATES"), [desk_state.STATE_OPEN, desk_state.STATE_CLOSED, desk_state.STATE_EPHEMERAL])
        self.assertEqual(ts_array("DESK_CLOSED_BYS"), [desk_state.CLOSED_BY_OWNER, desk_state.CLOSED_BY_AUTO])
        self.assertEqual(ts_array("TOPIC_CUSTODIES"), [desk_state.CUSTODY_DELEGATED, desk_state.CUSTODY_OWNER])
        self.assertEqual(ts_array("LEAD_ATTENTION_KINDS"), ["report", "blocked", "finish", "reply"])
        self.assertEqual(ts_number("TOPIC_CUSTODY_NOTE_MAX"), custody.HANDBACK_NOTE_MAX)
        for kind in ("topic_desk", "mark_unseen", "topic_custody"):
            self.assertLessEqual(len(kind.encode("utf-8")), 16)
            self.assertIn(kind, web_sync.KINDS)
            self.assertIn(kind, ts_array("OUTBOX_KINDS"))
        snap_src = SNAPSHOT_TS.read_text(encoding="utf-8")
        for col in ("desk_state", "desk_closed_at", "desk_closed_by", "manual_unseen", "custody", "custody_at"):
            self.assertIn(f"as {col}", snap_src)
        self.assertIn("inlineContextOf(d.inline_context)", snap_src)
        self.assertIn("leadAttentionOf(d.lead_attention)", snap_src)

    def test_the_limits_written_twice_are_the_same(self):
        self.assertEqual((web_files.MAX_FILES, web_files.MAX_BYTES), (ts_number("UPLOAD_MAX_FILES"), ts_number("UPLOAD_MAX_BYTES")))
        self.assertEqual(web_report_dm.PNG_BYTES, ts_number("USAGE_REPORT_PNG_MAX_BYTES"))  # v104 usage_report_dm's picture.
        self.assertEqual((web_sync.ACK_ITEMS_MOST, web_sync.ACK_ITEMS_BYTES), (ts_number("ACK_ITEMS_MAX"), ts_number("ACK_ITEMS_MAX_BYTES")))
        self.assertEqual(web_sync.SKIP_MOST, ts_number("INBOX_SKIP_MAX"))
        self.assertEqual(projects.NAME_CHARS, ts_number("PROJECT_TITLE_MAX"))
        self.assertEqual(list(avatars.POOL), ts_array("PROJECT_AVATARS"))
        self.assertEqual(home_files.MAX_BYTES, ts_number("HOME_TEXT_MAX", MEMORY_EDIT_TS))
        limits = dict(re.findall(r"(\w+): (\d+)", re.search(r"SCHEDULE_LIMITS = \{(.*?)\}", SCHEDULES_TS.read_text(encoding="utf-8")).group(1)))
        self.assertEqual({k: int(v) for k, v in limits.items()},
                         {"title": schedules.TITLE_CHARS, "prompt": schedules.PROMPT_CHARS, "count": schedules.COUNT, "hours_max": schedules.HOURS_MAX})
        self.assertEqual([*schedules.EVERY, schedules.CHECK], ts_array("SCHEDULE_EVERY"))  # v63: 条件满足时.
        check_minutes = dict(re.findall(r"(\w+): (\d+)", re.search(r"CHECK_MINUTES = \{(.*?)\}", SCHEDULES_TS.read_text(encoding="utf-8")).group(1)))
        self.assertEqual({k: int(v) for k, v in check_minutes.items()},
                         {"min": revisit_checks.EVERY_MIN, "max": revisit_checks.EVERY_MAX, "default": revisit_checks.EVERY_DEFAULT})
        self.assertEqual(list(quota.STATES), ts_array("QUOTA_STATES"))
        self.assertEqual(list(quota.SOURCE_KINDS), ts_array("QUOTA_KINDS"))
        self.assertEqual(list(quota.WINDOW_KINDS), ts_array("QUOTA_WINDOW_COLS", QUOTA_TS))
        api_window_match = re.search(r"export interface QuotaWindow \{.*?kind:\s*([^;]+);", API.read_text(encoding="utf-8"), re.S)
        self.assertIsNotNone(api_window_match, "web/shared/api.interface.ts QuotaWindow.kind not found")
        self.assertEqual(re.findall(r"'([^']+)'", api_window_match.group(1)), list(quota.WINDOW_KINDS))
        gauge_lab_match = re.search(r"const GAUGE_LAB: Record<QuotaCol, string> = \{([^}]+)\};", QUOTA_TSX.read_text(encoding="utf-8"))
        self.assertIsNotNone(gauge_lab_match, "web/client/src/cv/Quota.tsx GAUGE_LAB not found")
        gauge_map = {(k1 or k2): v for k1, k2, v in re.findall(r"(?:'([^']+)'|(\w+)):\s*'([^']+)'", gauge_lab_match.group(1))}
        self.assertEqual(set(gauge_map), set(quota.WINDOW_KINDS))
        self.assertEqual(gauge_map["other"], "剩余")
        self.assertEqual(list(quota.MODES), ts_array("QUOTA_MODES"))
        self.assertEqual(list(quota.ACTIONS), ts_array("QUOTA_ACTIONS"))
        from covey.backends.agy import accounts as agy_accounts
        self.assertEqual(list(agy_accounts.SWITCH_RULES), ts_array("QUOTA_SWITCH_RULES"))
        self.assertEqual(list(home_switch.STATES), ts_array("HOME_SWITCH_STATES"))
        self.assertEqual(list(web_collect.DRAFT_STATES), ts_array("OWNER_SEND_STATES"))
        self.assertEqual(list(owner_send_app.WEB_ACTIONS), ts_array("OWNER_SEND_ACTIONS"))
        self.assertEqual(owner_send_core.TEXT_LIMIT, ts_number("OWNER_SEND_TEXT_MAX"))
        self.assertEqual(owner_send_cards.PICKS, ts_number("OWNER_SEND_PICKS_MAX"))
        self.assertEqual(list(web_plugins.READ_ACTIONS), ts_array("PLUGIN_READ_ACTIONS"))
        self.assertEqual(list(web_plugins.WRITE_ACTIONS), ts_array("PLUGIN_WRITE_ACTIONS"))
        self.assertEqual(list(plugin_manifest.RUN_STATUSES), ts_array("PLUGIN_RUN_STATUSES"))
        self.assertEqual(list(plugin_manifest.AUTH_STATES), ts_array("PLUGIN_AUTH_STATES"))
        self.assertEqual(web_plugins.SECRET_MAX_BYTES, ts_number("PLUGIN_SECRET_MAX_BYTES", PLUGINS_TS))
        self.assertEqual(web_plugins.CONFIG_MAX_BYTES, ts_number("PLUGIN_CONFIG_MAX_BYTES", PLUGINS_TS))
        # v82: sidebar notes and Feishu docs integration constants match across Python and TypeScript.
        self.assertEqual(web_sync.NOTES_FROM, 82)
        self.assertIn("note_op", web_sync.LEFT_GROUP_OPS)
        # v89/v90: verified interactive figure canvas (sandbox + native) sync constants match across Python and TypeScript.
        self.assertEqual(web_sync.CANVAS_FROM, 89)
        self.assertEqual(web_sync.CANVAS_NATIVE_FROM, 90)
        self.assertEqual(web_sync.CANVAS_MAX_PER_TURN, ts_number("TURN_CANVAS_MAX"))
        self.assertEqual(web_sync.CANVAS_HTML_MAX_BYTES, ts_number("TURN_CANVAS_HTML_MAX_BYTES"))
        self.assertEqual(web_sync.CANVAS_TURN_TOTAL_MAX_BYTES, ts_number("TURN_CANVAS_TOTAL_MAX_BYTES"))
        self.assertEqual(list(notes.ACTIONS), ts_array("NOTE_OP_ACTIONS"))
        self.assertEqual(list(notes.SCOPES), ts_array("NOTE_SCOPES"))
        self.assertEqual(list(notes.SYNC_MODES), ts_array("NOTE_SYNC_MODES"))
        self.assertEqual(list(notes.CONFLICT_KINDS), ts_array("NOTE_CONFLICT_KINDS"))
        self.assertEqual(notes.MAX_BYTES, ts_number("NOTE_MAX_BYTES"))
        self.assertEqual(notes.TITLE_MAX_CHARS, ts_number("NOTE_TITLE_MAX"))
        # A role's addition: Covey cuts at role_rules.LIMIT after trimming; the page's server only checks the shape with room
        # to spare (blank lines around the text) and says Covey's number when it refuses.
        self.assertGreaterEqual(ts_number("ROLE_RULE_TEXT_MAX", MEMORY_EDIT_TS), role_rules.LIMIT)
        self.assertIn(f"最多 {role_rules.LIMIT} 字", MEMORY_EDIT_TS.read_text(encoding="utf-8"))


def sql_tables(text: str) -> tuple[dict, dict]:
    """({table: {column: definition}}, {index: (table, what)}) of CREATE TABLE / ALTER TABLE ADD COLUMN / CREATE INDEX."""
    tables, indexes = {}, {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\)\s*(?:;|$)", text, re.S | re.M):
        columns, depth, start = {}, 0, 0
        parts = []
        for i, ch in enumerate(body):
            depth += ch == "("
            depth -= ch == ")"
            if ch == "," and depth == 0:
                parts.append(body[start:i])
                start = i + 1
        parts.append(body[start:])
        for part in (" ".join(p.split()) for p in parts):
            if part and not part.upper().startswith("PRIMARY KEY"):
                column, _, rest = part.partition(" ")
                columns[column] = rest
        tables[name] = columns
    for name, column, rest in re.findall(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+) ([^;]+);", text):
        tables[name][column] = rest
    for name, table, what in re.findall(r"CREATE INDEX IF NOT EXISTS (\w+) ON (\w+)\s*(.+?)(?:;|\n|$)", text):
        indexes[name] = (table, " ".join(what.split()).rstrip(";"))
    return tables, indexes


def column_type(definition: str) -> str:
    """The column's type alone, both files' spellings made one (timestamptz(3) is TIMESTAMP(3) WITH TIME ZONE)."""
    kind = re.split(r" (?:NOT NULL|PRIMARY KEY|DEFAULT|UNIQUE|REFERENCES)\b", definition, maxsplit=1)[0].strip().lower()
    return kind.replace("timestamp(3) with time zone", "timestamptz(3)")


def selfhost_ddl() -> str:
    """server/selfhost/schema.ts's SCHEMA as SQL: its strings, ${TS} spelt out, one statement a line."""
    text = SELFHOST_SCHEMA.read_text(encoding="utf-8")
    ts = re.search(r"const TS = '([^']+)';", text).group(1)
    body = text[text.index("export const SCHEMA"):]
    found = re.findall(r"`([^`]*)`|'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"", body)
    return "\n".join((a or b or c).replace("${TS}", ts) + ";" for a, b, c in found)


# What the self-hosted page's tables have that the hosted app's have not, and the other way round, on purpose or not yet.
HOSTED_ONLY_COLUMNS = {
    # Every hosted table: the platform's audit columns and its own uuid key (the business key is then NOT NULL UNIQUE).
    "*": {"id", "_created_by", "_updated_by"},
    # D2 (T1161 report §5): v44's file-storage paths. The self-hosted page has no file storage and keeps bytes in bytea; it marks
    # the columns missing at start (BLOB_PATH_COLUMNS) instead of meeting 42703. Adding them would move storage: decided apart.
    "images": {"thumb_path", "full_path"},
    "upload_parts": {"path", "bytes"},
}
SELFHOST_ONLY_TABLES = {"login_requests", "web_sessions"}  # The self-hosted page's own sign-in.
KNOWN_INDEX_DIFFERENCES = {
    # The self-hosted turns index has been (topic_key, seq) from the start; the hosted app added idx_turns_topic_seq (schema.ts's header).
    "idx_turns_topic_key": "definition",
    "idx_turns_topic_seq": "hosted only",
    "idx_outbox_topic_key": "hosted only",  # D2: not added to the self-hosted outbox yet.
}


class WebSchemaTest(unittest.TestCase):
    """The self-hosted page's tables against the hosted app's: the same ten tables, columns, types and indexes but the differences
    named above (T1161); a column or an index added to one file alone fails here."""

    def test_the_two_schemas_have_the_same_tables_columns_and_indexes_but_the_known_differences(self):
        mine, mine_idx = sql_tables(selfhost_ddl())
        theirs, theirs_idx = sql_tables(HOSTED_SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual(len(theirs), 15)
        self.assertEqual(set(mine) - set(theirs), SELFHOST_ONLY_TABLES)
        self.assertEqual(set(theirs) - set(mine), set())
        for table, columns in theirs.items():
            known = HOSTED_ONLY_COLUMNS.get(table, set())
            self.assertLessEqual(set(columns) - set(mine[table]), HOSTED_ONLY_COLUMNS["*"] | known, table)
            self.assertEqual(set(mine[table]) - set(columns), set(), table)
            # A known difference that is gone (added to schema.ts, or dropped from schema.sql) comes off the list.
            self.assertEqual(known - set(mine[table]), known, f"{table}: now in schema.ts too, take it off HOSTED_ONLY_COLUMNS")
            self.assertLessEqual(known, set(columns), table)
            for column in set(columns) & set(mine[table]):
                self.assertEqual(column_type(mine[table][column]), column_type(columns[column]), f"{table}.{column}")
        differs = {name for name in set(mine_idx) & set(theirs_idx) if mine_idx[name] != theirs_idx[name]}
        found = {**{name: "definition" for name in differs}, **{name: "hosted only" for name in set(theirs_idx) - set(mine_idx)},
                 **{name: "selfhost only" for name in set(mine_idx) - set(theirs_idx) if mine_idx[name][0] not in SELFHOST_ONLY_TABLES}}
        self.assertEqual(found, KNOWN_INDEX_DIFFERENCES)
        self.assertGreaterEqual(len(set(mine_idx) & set(theirs_idx)), 15)  # The parsers did read the indexes.


class RankTest(unittest.TestCase):
    def test_similarity_is_absolute_and_a_duplicate_needs_both_directions(self):
        self.assertEqual(memory_rank.similarity(0.05, 4.0), 0.0125)  # A weak lone hit stays weak (no rel = final / max).
        self.assertEqual(memory_rank.similarity(9.0, 4.0), 1.0)
        self.assertEqual(memory_rank.similarity(1.0, 0.0), 1.0)
        self.assertEqual(memory_rank.mutual(4.0, 4.0, 1.0, 8.0), 0.125)
        self.assertFalse(memory_rank.covered({"部署"}, {"部署": 1.0}))
        self.assertTrue(memory_rank.covered({"部署", "网页"}, {}))
        self.assertTrue(memory_rank.covered({"ep-xyz"}, {"ep-xyz": 4.2}))

    def test_the_ranking_has_a_bounded_usefulness_and_a_bonus_only_for_the_never_carried(self):
        self.assertEqual(memory_rank.usefulness(0, 0), 0.25)
        self.assertEqual(memory_rank.usefulness(50, 1), 1.0)
        self.assertAlmostEqual(memory_rank.rank(0.6, 0, 0), 0.6 * (0.85 + 0.3 * 0.25) + 0.1)
        self.assertAlmostEqual(memory_rank.rank(0.4, 0, 0), 0.4 * (0.85 + 0.3 * 0.25))
        self.assertAlmostEqual(memory_rank.rank(0.6, 0, 6), 0.6 * (0.85 + 0.3 * 0.1))
        now = 1_800_000_000.0
        self.assertEqual(memory_rank.freshness("note", now - 61 * 86400, now), memory_rank.STALE_FRESHNESS)
        self.assertEqual(memory_rank.freshness("note", 0, now), 1.0)
        self.assertEqual(memory_rank.freshness("rule", now - 400 * 86400, now), 1.0)
        self.assertEqual(memory_rank.SCOPE_WEIGHTS, {"topic": 1.2, "project": 1.1, "global": 1.0, "other_project": 0.85, "done": 0.6})


class StoreShapeTest(unittest.TestCase):
    def test_codes_old_ids_and_the_files_beside_what_an_older_release_rewrites(self):
        self.assertTrue(memstore.is_code("R7K2Q"))
        self.assertFalse(memstore.is_code("RIL0O"))  # Crockford: no I, L, O, U.
        state = Path("/absolute/state")
        self.assertEqual(memstore.sidecar_path(state, "project", "p1").as_posix(), "/absolute/state/projects/p1/memory-v2.json")
        self.assertEqual(memstore.usage_path(state).as_posix(), "/absolute/state/memory/usage.json")
        self.assertEqual(memstore.decisions_path(state, "topic", "t1").as_posix(), "/absolute/state/topics/t1/decisions.jsonl")
        with self.assertRaises(ValueError):
            memstore.sidecar_path(state, "global", "")
        self.assertEqual(run_dir.REPOS, "repos.json")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(home.read(tmp), home.HomeConfig())
            self.assertEqual(repomap.read(tmp), [])
            self.assertEqual(topic_repos.requests(tmp), [])
            memstore.touch_rev(tmp, now=1_800_000_000.0)
            self.assertEqual(memstore.rev_path(tmp).stat().st_mtime, 1_800_000_000.0)
            Path(tmp, "repos.json").write_text(json.dumps({"repos": [
                {"name": "core", "path": "/absolute/core", "status": "frozen", "write_mode": "inplace", "future": 1},
                {"name": "", "path": "/absolute/x"}, {"name": "rel", "path": "relative"}]}))
            (repo,) = repomap.read(tmp)
            self.assertEqual((repo.status, repo.write_mode, repo.extra), ("frozen", "inplace", {"future": 1}))
            self.assertIs(repomap.find([repo], "/absolute/core/"), repo)
        self.assertEqual(home.render("{home}/tasks/{date}-T{no}", home="/h", date="20261127", no=7), "/h/tasks/20261127-T7")
        self.assertEqual(question_dedup.q_hash({"question": " 部署吗 ", "options": [{"label": "是"}]}),
                         question_dedup.q_hash({"question": "部署吗", "options": [{"label": "是"}]}))


class HookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                               if not name.startswith(("COVEY_", "LARK_BRIDGE_"))} | UNSET_OFF, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = make_context(Path(tmp.name))
        app = harness_app(CLAUDE_SPEC, FakeBackend(), ClaudeSessionStore())
        quiet(app)
        app.runtime.state_dir = self.ctx.state_dir
        self.runs = app.runs
        self.job = ReplyJob(job_id=5, user_text="看一下", chat_id="oc_dm", message_id="om5", timeout=0, sender_id="ou_owner")

    def test_the_empty_hooks_leave_the_rules_and_the_message_as_they_were(self):
        self.assertEqual(turn_tail("", ""), "")
        self.assertEqual(turn_tail("A", "", "B"), "\n\nA\n\nB")
        self.assertEqual(home_turn.static_block(self.ctx), "")  # A topic that did not start in the home keeps its workspace block.
        environment = home_turn.env(self.ctx)  # W1: every Harness process gets the home, the topic and the state, covey on PATH.
        self.assertEqual({k: environment[k] for k in ("COVEY_HOME", "COVEY_TOPIC", "COVEY_STATE")},
                         {"COVEY_HOME": str(self.ctx.default_workdir), "COVEY_TOPIC": self.ctx.topic_id,
                          "COVEY_STATE": str(self.ctx.state_dir)})
        self.assertEqual(environment["PATH"].split(os.pathsep)[0], str(home.bin_dir()))
        self.assertEqual(repos_turn.tail(self.ctx, self.job), "")
        self.assertEqual(memory_turn.tail(self.ctx, self.job, lambda: True), "")
        self.assertEqual(self.runs._turn_tail(self.ctx, self.job), "")
        rules = self.runs.bridge_rules(self.ctx, self.job)
        self.assertIn(str(self.ctx.workdir), rules)  # The workspace block, as before (home_section without a home).
        with mock.patch.object(home_turn, "static_block", return_value="主目录：/absolute/home"):
            homed = self.runs.bridge_rules(self.ctx, self.job)
        self.assertIn("主目录：/absolute/home", homed)
        with mock.patch.object(repos_turn, "tail", return_value="仓库块"), \
                mock.patch.object(memory_turn, "tail", return_value="记忆块"):
            self.assertEqual(self.runs._turn_tail(self.ctx, self.job), "\n\n记忆块\n\n仓库块")

    def test_a_bound_feishu_note_is_named_at_the_tail_and_the_rules_stay_the_same(self):
        """A topic's 笔记 and its project's 专项总记 bound to Feishu docs are named in the turn's dynamic tail (title, link,
        doc_token, how to read them when asked); binding one changes the tail only, so the cached rules prefix stays."""
        topic = "d" * 32
        ctx = dataclasses.replace(self.ctx, topic_id=topic)
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            rec = projects.new_record(chat_id="oc_dm", name="笔记专项")
            projects.create(ctx.state_dir, rec)
            topics_dir = Path(ctx.state_dir) / "topics" / topic
            topics_dir.mkdir(parents=True, exist_ok=True)
            (topics_dir / "topic.json").write_text(json.dumps({"chat_id": "oc_dm", "project": projects.project_field(
                rec["id"], projects.MEMBER)}), encoding="utf-8")
            rules_before = self.runs.bridge_rules(ctx, self.job)
            self.assertEqual(self.runs._turn_tail(ctx, self.job), "")  # Nothing bound: nothing said.

            notes.write_note(ctx.state_dir, "topic", topic, "- 只有本地正文，没关联飞书", base_rev="")
            self.assertEqual(self.runs._turn_tail(ctx, self.job), "")
            notes.update_feishu_meta(ctx.state_dir, "topic", topic, notes.NoteFeishuMeta(
                doc_token="doxcnTopic001", doc_url="https://example.feishu.cn/docx/doxcnTopic001", doc_title="话题精读笔记"))
            notes.update_feishu_meta(ctx.state_dir, "project", rec["id"], notes.NoteFeishuMeta(
                doc_token="doxcnProj0001", doc_url="https://example.feishu.cn/wiki/wikcnProj0001", doc_type="wiki",
                doc_title="专项总记"))
            tail = self.runs._turn_tail(ctx, self.job)
            self.assertEqual(self.runs.bridge_rules(ctx, self.job), rules_before)
            for words in ("《话题精读笔记》", "https://example.feishu.cn/docx/doxcnTopic001", "doxcnTopic001",
                          "专项「笔记专项」", "《专项总记》", "https://example.feishu.cn/wiki/wikcnProj0001", "doxcnProj0001",
                          "lark-cli docs +fetch --as user", "lark-cli drive +list-comments --as user"):
                self.assertIn(words, tail)
            self.assertTrue(tail.startswith("\n\n"))
            self.assertNotIn("\n\n", tail[2:])  # One block, beside the memory's and the repositories'.

            projects.set_state(ctx.state_dir, rec["id"], projects.CANCELLED)  # A cancelled project's members are on their own.
            tail = self.runs._turn_tail(ctx, self.job)
            self.assertIn("doxcnTopic001", tail)
            self.assertNotIn("doxcnProj0001", tail)
            with mock.patch("covey.app.turns.runs.proxy_topic", return_value=True):
                self.assertEqual(self.runs._turn_tail(ctx, self.job), "")  # A 代答 topic's tail stays empty, as before.

    def test_a_resumed_session_with_the_rules_at_system_level_records_the_memory_it_carries(self):
        with mock.patch.object(memory_turn, "record") as record:
            out = self.runs._with_rules(self.ctx, self.job, "MSG", "RULES", system=True, fresh=False, rules_session=True)
        self.assertEqual(out, "MSG")  # The message itself is as before.
        record.assert_called_once()
        with mock.patch.object(memory_turn, "record") as record, \
                mock.patch("covey.app.turns.runs.proxy_topic", return_value=True):
            self.runs._with_rules(self.ctx, self.job, "MSG", "RULES", system=True, fresh=False, rules_session=True)
        record.assert_not_called()  # A 代答 topic's resumed turn records nothing, as before.


if __name__ == "__main__":
    unittest.main()
