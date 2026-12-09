"""能做什么 (app/panels/about_panel.py): what this deployment can do and what it lacks, read only, as the web page's 设置 shows it
(app/web/web_settings.py ``about``): every feature in its group, what it does for the owner, on or off, and a check that fails
said on its row."""
from __future__ import annotations

import json
import os
from unittest import mock

from support.world import UnifiedCase
from covey.app.panels import about_panel


class AboutFactsTests(UnifiedCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {'COVEY_BUTLER': '1'}))
        super().setUp()
        self.state = self.ctx.state_dir

    def test_it_lists_what_every_deployment_has_and_the_new_install_s_defaults(self):
        """T647 D6: 重启不打断, 换配置, 回退 and 限流后自动继续 were not listed; the 看板 ./install turns on read as off (only the
        digest's switch was read); 知识条目 was a feature of its own beside 记忆 (docs/glossary.md: one word, 记忆)."""
        (self.state / 'main-thread.json').write_text(json.dumps({'digest_times': 'off'}))
        env = {'COVEY_REVISIT': '1', 'COVEY_MEMORY': '1', 'COVEY_KNOWLEDGE': '1'}
        with mock.patch.dict(os.environ, env):
            rows = {row['name']: row for row in about_panel.features(about_panel.Probe(self.state, self.app.topics.apps,
                                                                                        self.app.runtime))}
        for name in ('重启不打断', '换配置不断上下文', '回退一步', '限流后自动继续', '撤回和编辑跟着变', '在跑时补一句', '看板',
                     '到点回来看', '记忆'):
            self.assertTrue(rows[name]['on'], name)
        self.assertNotIn('独立复核', rows)  # Taken out (T937).
        self.assertFalse(rows['早晚汇总']['on'])
        self.assertNotIn('知识条目', rows)
        self.assertEqual({row['group'] for row in rows.values()}, {about_panel.WORK, about_panel.SAFE, about_panel.SEE})
        for row in rows.values():
            self.assertTrue(row['good'], row['name'])  # What it does for him, on or off.
        with mock.patch.dict(os.environ, {'COVEY_MEMORY': '1', 'COVEY_KNOWLEDGE': '0'}):
            half = about_panel._memory(None)
        self.assertEqual(half[:2], (True, '知识条目未启用'))

    def test_without_claude_code_the_butler_runs_on_codex_and_without_any_it_says_how_to_get_one(self):
        """T664: no Harness named, no Claude Code: the butler runs on Codex (app/butler_harness.py); only with no Harness
        that takes the Bridge's tools is there none, and the row says how to get one. 回退 still needs Claude Code."""
        def row(apps, name):
            rows = about_panel.features(about_panel.Probe(self.state, apps, self.app.runtime))
            return next(row for row in rows if row['name'] == name)
        apps = {name: app for name, app in self.app.topics.apps.items() if name != 'claude'}
        self.assertTrue(row(apps, '管家')['on'])
        self.assertFalse(row(apps, '回退一步')['on'])
        self.assertFalse(any(row['name'] == '敏感词脱敏' for row in about_panel.features(
            about_panel.Probe(self.state, apps, self.app.runtime))))  # 敏感词脱敏 was taken out (T947).
        # DeepSeek Harness takes the Bridge's tools too since T700: with it alone the butler runs.
        self.assertTrue(row({name: app for name, app in apps.items() if name == 'dsh'}, '管家')['on'])
        from covey.app.butler_harness import takes_tools  # An enabled extension's that takes them too (MASO) goes as well.
        none = {name: app for name, app in apps.items() if not takes_tools(app)}
        butler = row(none, '管家')
        self.assertFalse(butler['on'])
        self.assertIn('安装并登录 Claude Code、Codex 或 Antigravity 之一', butler['line'])

    def test_a_check_that_fails_says_so_and_the_page_stays(self):
        def broken(probe):
            raise RuntimeError('boom')
        with mock.patch.object(about_panel, 'FEATURES', (('坏的', about_panel.WORK, '做点事', broken), *about_panel.FEATURES[:1])):
            rows = about_panel.features(about_panel.Probe(self.state, self.app.topics.apps, self.app.runtime))
        self.assertEqual(rows[0], {'name': '坏的', 'group': about_panel.WORK, 'good': '做点事', 'on': False,
                                   'line': '读不出来（RuntimeError）', 'switch': ''})
        self.assertEqual(len(rows), 2)

    def test_the_facts_name_the_machine_the_harnesses_the_groups_and_the_state_directory(self):
        found = about_panel.facts(self.state, self.app.topics.apps, self.app.runtime)
        self.assertEqual(set(found), {'host', 'harnesses', 'down', 'groups', 'features', 'extensions', 'state_dir', 'hosting'})
        self.assertEqual([key for key, _ in found['groups']], [about_panel.WORK, about_panel.SAFE, about_panel.SEE])
        self.assertEqual(found['state_dir'], str(self.state))
        memory = next(row for row in found['features'] if row['name'] == '记忆')
        self.assertIn('网页设置「记忆」', memory['good'])
