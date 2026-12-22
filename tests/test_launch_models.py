"""What the launch card preselects and offers (app/launch/preselection.py, app/launch/model_usage.py, app/launch_models.py): model
order, budgets and a topic's model settings. Split from test_launch. An extension's own catalog (MASO's presets and work
modes) is that extension's test."""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import re
import time
import unittest
from unittest import mock

from support import make_job
from support.fake_lark import FakeCardKit
from support.cards import (current_token, page_options, selects, settings_rows)
from support.git import commit_all, init_git_repo
from support.processes import leftover_check
from support.world import TopicFixture, UnifiedCase

from covey.core import butler_settings, plugin_cache, plugin_manifest, plugin_store, providers
from covey.core.jobs import context_for_job
from covey.app.form_cards import save_record
from covey.app.launch.launch import build_launch_card, card_token, chat_defaults_path, topic_budget
from covey.app.launch.launch_submit import submit_launch_form
from covey.cards.launch_config import SUBMIT_PREFIX
from covey.app.launch_models import available_models, harness_rank, provider_name
from test_launch import InChat
from covey.cards.launch_config import MODEL_ACTION
from covey.core.menu_choice import model_tiers, parse_budget, tier_pick
from covey.cards.launch_receipt import build_receipt_card
from covey.core.model_settings import settings
from covey.core.roster import NAMES
from covey.core.state import write_private_text
from covey.core.topics import read_topic
from covey.core.workspaces import load_config

setUpModule, tearDownModule = leftover_check()


class ModelOrderTests(UnifiedCase):
    """Every model select: a block per Harness in MENU_ORDER (Claude first), each in its catalog's order,
    after the preselected model and the ones the chat chose lately (RecentUseTests)."""

    def test_the_tiers_list_the_harnesses_the_chosen_ones_providers_and_that_providers_models(self):
        # The owner, 2026-11-03: the launch card in tiers like 换配置, Harness → 供应商 → 模型.
        def entry(harness, title, provider, provider_title, name):
            return {'harness': harness, 'title': title, 'provider': provider, 'provider_title': provider_title,
                    'display_name': name}
        choices = {'claude:opus': entry('claude', 'Claude', '', 'Claude 自带', 'Opus 5.5'),
                   'claude:claude/claude-opus-5': entry('claude', 'Claude', '', 'Claude 自带', 'Opus 5'),
                   'codex:gpt-6-astra': entry('codex', 'Codex', '', 'Codex 自带', 'GPT-6 Astra'),
                   'codex:acme/gpt-6-astra': entry('codex', 'Codex', 'acme', 'Acme', 'GPT-6 Astra'),
                   'acme:old': {'label': 'Acme · Old'}}  # Saved before the Harness and provider fields.
        self.assertEqual(model_tiers(choices, 'claude:opus'), (
            'claude', '', {'claude': 'Claude', 'codex': 'Codex', 'acme': 'acme'}, {'': 'Claude 自带'},
            {'claude:opus': 'Opus 5.5', 'claude:claude/claude-opus-5': 'Opus 5'}))
        self.assertEqual(model_tiers(choices, 'codex:gpt-6-astra')[3:], (
            {'': 'Codex 自带', 'acme': 'Acme'}, {'codex:gpt-6-astra': 'GPT-6 Astra'}))
        self.assertEqual(model_tiers(choices, 'acme:old')[3:], ({'': '自带'}, {'acme:old': 'Acme · Old'}))
        self.assertEqual(tier_pick(choices, 'claude:opus', harness='codex'), 'codex:gpt-6-astra')
        self.assertEqual(tier_pick(choices, 'claude:opus', harness='acme'), 'acme:old')
        self.assertIsNone(tier_pick(choices, 'claude:opus', harness='claude'))  # Its own Harness: no change.
        self.assertEqual(tier_pick(choices, 'codex:gpt-6-astra', provider='acme'), 'codex:acme/gpt-6-astra')
        self.assertEqual(tier_pick(choices, 'codex:acme/gpt-6-astra', provider=''), 'codex:gpt-6-astra')
        self.assertIsNone(tier_pick(choices, 'claude:opus', harness='gone'))
        # 换配置 prefers the topic's own model where the choice leaves it, else the first; None when that is selected.
        self.assertEqual(tier_pick(choices, 'claude:opus', harness='claude', prefer='claude:claude/claude-opus-5'),
                         'claude:claude/claude-opus-5')
        self.assertIsNone(tier_pick(choices, 'claude:opus', harness='claude', prefer='codex:gpt-6-astra'))
        self.assertEqual(tier_pick(choices, 'claude:opus', harness='codex', prefer='claude:opus'), 'codex:gpt-6-astra')
        # A 思考预算 row's value is <revision>:<budget option>.
        budgets = {'levels': ['high', 'low']}
        self.assertEqual([parse_budget(option, 2, budgets) for option in ('2:high', '2:default', '1:high', '2:max')],
                         ['high', 'default', None, None])

    def setUp(self):
        super().setUp()
        claude = {'default': 'Default (recommended)', 'opus': 'Opus 5.5', 'fable': 'Fable 5.1'}
        write_private_text(self.ctx.state_dir / 'launch-models' / 'claude.json', json.dumps({
            'updated_at': time.time(), 'models': {m: {'display_name': n, 'levels': ['high', 'max'], 'default': ''}
                                                  for m, n in claude.items()}}))

    def model_select(self, saved=None):
        if saved:
            save_record(self.ctx.state_dir / 'launch-defaults.json', {'model_choice': saved, 'effort': 'top_minus_one'})
        card = build_launch_card(self.child.topics, self.target)
        # The model row, with the options its page lists.
        page = build_launch_card(self.child.topics, self.target, draft={'page': 'model'})
        element = {**selects(card)['model'], 'options': [{'value': value} for value, _ in page_options(page)]}
        return element, self.launch_form(card_token(card))

    def test_blocks_keep_a_fixed_order_before_any_recorded_choice(self):
        self.remembered_launch_card()
        fixed = list(available_models(self.app.topics, self.ctx))
        for saved in ('claude:fable', 'codex:codex-model', 'dsh:dsh-model'):
            element, record = self.model_select(saved)
            self.assertEqual(element['initial_option'], saved)  # The last launch is still preselected,
            self.assertEqual(record['selected_model'], saved)
            listed = list(record['models'])
            self.assertEqual(listed, [saved] + [key for key in fixed if key != saved])  # listed first, the rest fixed.
            # The model select: the saved model's Harness and provider only, in that order; Claude Code's "Default
            # (recommended)" names no model, so the card lists it no more (docs/ui.md 13 U5), though the menu keeps it.
            same = [key for key in listed if key.split(':')[0] == saved.split(':')[0]
                    and record['models'][key].get('provider', '') == record['models'][saved].get('provider', '')
                    and key != 'claude:default']
            self.assertEqual([o['value'] for o in element['options']], same)
        harnesses = [key.split(':', 1)[0] for key in fixed]
        self.assertEqual([name for name, _ in itertools.groupby(harnesses)], sorted((n for n in NAMES if n != 'acp'), key=harness_rank))  # One block each (ACP is on with an agent only).
        self.assertEqual([key for key in fixed if key.startswith('claude:')],
                         ['claude:default', 'claude:opus', 'claude:fable'])  # The catalog's order.

    def test_the_new_topic_default_budget_is_preselected(self):
        # The 设置卡's 新话题默认 budget comes before the chat's last launch's (owner 2026-11-10), for its Harness only.
        self.remembered_launch_card()
        codex_before = self.model_select('codex:codex-model')[1]['selected_effort']
        # Its last launch's 推荐: the model's default, max (core/budgets.py: high below it is not xhigh or deeper).
        self.assertEqual(self.model_select('claude:fable')[1]['selected_effort'], 'max')
        # A Harness and a budget alone: the last launch's model of that Harness, with that budget.
        butler_settings.update(self.ctx.state_dir, topic_defaults=butler_settings.TopicDefaults(
            harness='claude', effort='high'))
        record = self.model_select('claude:fable')[1]
        self.assertEqual((record['selected_model'], record['selected_effort']), ('claude:fable', 'high'))
        # The last launch on another Harness: the page's Harness wins (T546), the budget stays its own elsewhere.
        self.assertEqual(self.model_select('codex:codex-model')[1]['selected_model'].split(':')[0], 'claude')
        butler_settings.update(self.ctx.state_dir, topic_defaults=butler_settings.TopicDefaults())
        self.assertEqual(self.model_select('codex:codex-model')[1]['selected_effort'], codex_before)
        # A model named on the page wins over the last launch (T546).
        butler_settings.update(self.ctx.state_dir, topic_defaults=butler_settings.TopicDefaults(
            harness='claude', model='opus', effort='high'))
        record = self.model_select('claude:fable')[1]
        self.assertEqual((record['selected_model'], record['selected_effort']), ('claude:opus', 'high'))
        self.assertEqual(topic_budget(self.ctx.state_dir), ('claude', 'high'))
        (self.ctx.state_dir / 'main-thread.json').write_text('{')  # Unreadable: as before.
        self.assertEqual(topic_budget(self.ctx.state_dir), ('', ''))

    def test_a_saved_launch_naming_a_removed_providers_model_is_skipped(self):
        self.remembered_launch_card()
        for saved in ('claude:traex/claude-opus-5-5', 'claude:doubao/claude-opus-5-5', 'doubao:claude-opus-5-5'):
            with self.subTest(saved=saved):
                element, record = self.model_select(saved)
                self.assertIn(record['selected_model'], record['models'])
                self.assertNotEqual(record['selected_model'], saved)
                self.assertFalse([key for key in record['models'] if 'traex/' in key or 'doubao' in key])

    def test_a_claude_gateway_model_reads_like_claudes_own_and_a_removed_providers_is_not_offered(self):
        # Claude Code lists its login's gateway models with a slash, and keeps them as its own
        # (backends/claude/models.py keep_gateway_models): they are Claude Code's own, not a missing gateway's.
        own = {'claude/claude-opus-5': {'display_name': 'Claude Opus 5', 'levels': ['high'], 'default': ''},
               'claude/claude-fable-5': {'display_name': 'Claude Fable 5', 'levels': [], 'default': ''}}
        write_private_text(self.ctx.state_dir / 'native-models' / 'claude-gateway.json',
                           json.dumps({'at': time.time(), 'models': own}))
        write_private_text(self.ctx.state_dir / 'launch-models' / 'claude.json', json.dumps({'updated_at': time.time(), 'models': {
            'opus': {'display_name': 'Opus 5.5', 'levels': ['high'], 'default': ''}, **own,
            # A catalog saved while TRAE and 豆包 were providers (removed 2026-11-05) still lists theirs.
            'traex/claude-opus-5-5': {'display_name': 'Opus 5.5', 'levels': ['xhigh'], 'default': 'xhigh'},
            'traex/hxy/claude-opus-5-5': {'display_name': '华星遥 · Opus 5.5', 'levels': ['xhigh'], 'default': 'xhigh'},
            'doubao/claude-opus-5-5': {'display_name': 'Opus 5.5', 'levels': ['xhigh'], 'default': 'xhigh'}}}))
        choices = available_models(self.app.topics, self.ctx)
        self.assertEqual({key: choice['label'] for key, choice in choices.items() if key.startswith('claude:')},
                         {'claude:opus': 'Claude Code · Opus 5.5', 'claude:claude/claude-opus-5': 'Claude Code · Opus 5',
                          'claude:claude/claude-fable-5': 'Claude Code · Fable 5'})
        self.assertEqual(choices['claude:claude/claude-opus-5']['model'], 'claude/claude-opus-5')  # Runs by its id.

    def test_task_details_name_the_model_as_the_model_select_does(self):
        # S26 client run: 任务详情 said "模型：gpt-6-astra · 推理强度：max" under a receipt saying Codex · GPT-6-Astra.
        cards = self.app.apps['claude'].cards
        self.assertEqual(cards.model_label(self.ctx, 'retired'), '')  # Not listed: the card shows the id.
        cards.streaming = True
        job = make_job(model='fable', effort='high')
        with FakeCardKit({'code': 0, 'data': {'card_id': 'card-t'}}) as lark:
            type(cards).create_streaming_reply(cards, self.ctx, job, '已入队')
        self.assertEqual(job.model_label, 'Claude Code · Fable 5.1')  # Carried to the task runner with the job.
        card = json.loads(lark.calls[0].data['data'])
        # The 输入/输出 box's 输入 names it, as the select does (the "E" sample, 2026-11-08; the title bar's subtitle
        # did before, and the card has no title bar since 2026-11-22); 任务详情 no longer repeats it (2026-11-04 15:07).
        self.assertEqual(job.input_parts[:4], ['Claude Code', 'Claude 自带', 'Fable 5.1', '思考 high'])
        box = next(e for e in card['body']['elements'] if e.get('element_id') == 'task_io')
        words = json.dumps(box, ensure_ascii=False).replace('\\u2060', '').replace('\u2060', '').replace('\u00a0', ' ')
        self.assertIn('Claude Code', words)
        self.assertIn('Fable 5.1', words)
        self.assertNotIn('header', card)  # Its title row says the topic and the turn's title, not what it runs with.
        # Nor any 任务详情 with nothing else to say (the owner, 2026-11-09).
        self.assertFalse(any(e.get('element_id') == 'task_details' for e in card['body']['elements']))

    def test_names_that_only_spell_out_the_id_read_like_the_other_entries(self):
        models = {'gpt-6-astra': 'gpt 6 astra', 'gpt-5.6-sol': 'GPT 5.6 sol', 'gpt-5.5-2026-04-24': 'GPT 5.5 2026-04-24',
                  'ali-deepseek-v4-pro': 'DeepSeek V4 Pro', 'ali-deepseek-v4.1-flash': 'ali-deepseek-v4.1-flash'}
        write_private_text(self.ctx.state_dir / 'launch-models' / 'dsh.json', json.dumps({
            'updated_at': time.time(), 'models': {m: {'display_name': n, 'levels': [], 'default': ''} for m, n in models.items()}}))
        choices = available_models(self.app.topics, self.ctx)
        self.assertEqual({key: entry['label'] for key, entry in choices.items() if key.startswith('dsh:')}, {
            'dsh:gpt-6-astra': 'DeepSeek Harness · GPT-6 Astra', 'dsh:gpt-5.6-sol': 'DeepSeek Harness · GPT-5.6 Sol',
            'dsh:gpt-5.5-2026-04-24': 'DeepSeek Harness · GPT-5.5 (2026-04-24)',
            'dsh:ali-deepseek-v4-pro': 'DeepSeek Harness · DeepSeek V4 Pro',  # A name of its own.
            'dsh:ali-deepseek-v4.1-flash': 'DeepSeek Harness · DeepSeek V4.1 Flash'})
        self.assertEqual(choices['claude:default']['label'], 'Claude Code · Default (recommended)')  # Claude's own text.


def save_defaults(state_dir, value, chat='chat'):
    """What a launch in ``chat`` leaves: the chat's own record and the most recent launch anywhere."""
    save_record(chat_defaults_path(state_dir, chat), {**value, 'chat_id': chat})
    save_record(state_dir / 'launch-defaults.json', value)


def settle(picker):
    """Run the card redraws launch card choices queued (model_picker.process), as the picker's workers would."""
    with FakeCardKit():
        while not picker.queue.empty():
            handler, *args = picker.queue.get_nowait()
            handler(*args)


class RedactionLaunchTests(InChat, UnifiedCase):
    """敏感词脱敏 is retired (T947): the launch card has no 脱敏 row, and an older card's or form's ``redaction`` is ignored."""

    def setUp(self):
        super().setUp()
        self.picker = self.app.launch_model_picker
        self.picker.started = True

    def card(self, mid, model='claude:claude-model'):
        save_defaults(self.ctx.state_dir, {'model_choice': model, 'effort': 'high'}, self.chat)
        return self.remembered_launch_card(mid)

    def click(self, token, kind, option, *, redraw=True):
        """A choice on the card the topic shows now; with ``redraw`` its redraw is run (it moves the card to a
        new token), else left queued."""
        self.picker.dispatch(self.ctx, {'operator_id': 'owner', 'chat_id': self.chat, 'message_id': 'mid',
                                        'action_value': {'kind': kind, 'token': current_token(self.ctx.state_dir, token)},
                                        'option': option})
        if redraw:
            settle(self.picker)

    def rebuild(self, token, model):
        self.picker.dispatch(self.ctx, {'operator_id': 'owner', 'chat_id': self.chat, 'message_id': 'mid',
                                        'action_value': {'kind': MODEL_ACTION, 'token': current_token(self.ctx.state_dir, token)},
                                        'option': model})
        _, ctx, path, revision = self.picker.queue.get_nowait()
        with FakeCardKit() as lark:
            self.picker.process(ctx, path, revision)
        return lark.last.card, card_token(lark.last.card)

    def start(self, token):
        with FakeCardKit():
            submit_launch_form(self.child, self.target, {'chat_id': self.chat, 'message_id': 'mid',
                                                         'action_name': SUBMIT_PREFIX + token, 'form_value': {'path': ''}})
        return self.app.runtime.jobs.queue.get_nowait()

    def test_the_new_topic_pages_run_mode_no_longer_reaches_the_card(self):
        # The home start (docs/configuration.md): no 工作区 or 运行方式 row, whatever the 新话题 page keeps; the topic starts in the home.
        butler_settings.update(self.ctx.state_dir, topic_defaults=butler_settings.TopicDefaults(run_mode='worktree'))
        card, token, _ = self.card('worktree')
        self.assertNotIn('run_mode', settings_rows(card))
        self.assertNotIn('workspace', settings_rows(card))
        self.assertNotIn('run_mode', self.launch_form(token)['form_defaults'])

    def submit(self, token):
        """开始任务 on the form ``token``; the cards CardKit was sent meanwhile."""
        with FakeCardKit() as lark:
            submit_launch_form(self.child, self.target, {'chat_id': self.chat, 'message_id': 'mid',
                                                         'action_name': SUBMIT_PREFIX + token, 'form_value': {'path': ''}})
        return lark

    def test_the_card_has_no_redaction_row_and_an_older_forms_choice_is_ignored(self):
        butler_settings.update(self.ctx.state_dir, topic_defaults=butler_settings.TopicDefaults(workspace=''))
        for mid, model in (('claude', 'claude:claude-model'), ('codex', 'codex:codex-model')):
            with self.subTest(mid):
                card, token, path = self.card(mid, model)
                self.assertNotIn('redaction', settings_rows(card))
                self.assertNotIn('脱敏', json.dumps(card, ensure_ascii=False))
                saved = self.launch_form(token)
                self.assertNotIn('selected_redaction', saved)
                # A card drawn before (it recorded the choice, and for a model that cannot redact the question): started as any.
                saved.update(selected_redaction='on', redaction_asked=model)
                path.write_text(json.dumps(saved))
                self.start(token)
                self.assertNotIn('redaction', read_topic(self.target))
                form = self.launch_form(current_token(self.ctx.state_dir, token))
                self.assertNotIn('redaction', form['selection'])
                self.assertNotIn('敏感词脱敏', json.dumps(build_receipt_card(form['selection']), ensure_ascii=False))

    def test_a_worktree_launch_keeps_its_place_in_its_pending_plan(self):
        init_git_repo(self.work)
        (self.work / 'README').write_text('x')
        commit_all(self.work, 'init')
        _, token, path = self.card('tree')
        # A card that names a workspace is an older card's (a butler's worktree launch): only it can ask for a worktree.
        self.click(token, 'bridge_launch_workspace', load_config(self.ctx.state_dir, self.work)['default'])
        self.click(token, 'bridge_launch_mode', 'worktree')
        with FakeCardKit(), mock.patch('covey.app.launch.launch_submit.run_in_background'):
            submit_launch_form(self.child, self.target, {'chat_id': self.chat, 'message_id': 'mid',
                                                         'action_name': SUBMIT_PREFIX + token, 'form_value': {'path': ''}})
        self.assertEqual(self.launch_form(current_token(self.ctx.state_dir, token))['pending']['run_mode'], 'worktree')


CATALOG = {
    "model-a": {
        "display_name": "Model A",
        "default_reasoning_level": "high",
        "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}],
    },
    "model-b": {
        "display_name": "Model B",
        "default_reasoning_level": "low",
        "supported_reasoning_levels": [{"effort": "low"}],
    },
}


class ModelSettingsTest(TopicFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.app.harness.spec = dataclasses.replace(self.app.spec, name="codex")
        self.ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "harness_id": "codex"})
        self.patch = mock.patch("covey.core.model_settings.model_catalog", return_value=CATALOG)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def change(self, ctx, **values):
        # Settings cards are retired; existing saved settings are still honored.
        path = self.app.harness.model_settings_path(ctx.state_dir)
        saved = json.loads(path.read_text()) if path.exists() else {"model": ctx.model, "effort": ctx.effort}
        write_private_text(path, json.dumps({**saved, **values}))

    def test_settings_only_change_future_jobs_and_survive_reload(self):
        from covey.core import model_settings as ms_mod
        ms_mod._IGNORED_LOGGED.clear()
        self.receive("om_a", "first")
        first = self.app.runtime.jobs.queue.queue[0]
        old = (first.model, first.effort)
        ctx = self.topic("om_a")
        # Legacy on-disk model-settings/<harness>.json is smoothly ignored with a one-time warning.
        self.change(ctx, model="stale-file-model", effort="low")
        with self.assertLogs("covey.core.model_settings", level="WARNING") as captured:
            self.assertEqual(settings(self.app.models.configured_context(ctx)), old)
        self.assertTrue(any("legacy model settings file ignored" in msg for msg in captured.output))
        # Runtime context updates apply only to future jobs; earlier jobs keep their recorded snapshots.
        self.ctx = dataclasses.replace(self.ctx, model="model-a", effort="xhigh")
        self.receive("om_a2", "second", root="om_a")
        second = self.app.runtime.jobs.queue.queue[1]
        self.assertEqual((first.model, first.effort), old)
        self.assertEqual((second.model, second.effort), ("model-a", "xhigh"))
        effective = context_for_job(self.topic("om_a"), second)
        self.assertEqual((effective.model, effective.effort), ("model-a", "xhigh"))
        records = self.app.harness.topic_records(ctx, "oc_chat")
        saved = next(r for r in records if r["message_id"] == "om_a2")
        self.assertEqual(saved["model"], "model-a")
        restored = self.app.submission.job_from_record(self.topic("om_a"), saved)
        self.assertEqual(restored.effort, "xhigh")


NIMBUS = {
    "manifest_version": 1, "id": "nimbus", "name": "Nimbus 网关", "version": "1.0.0", "description": "测试用的模型网关插件",
    "publisher": "covey-test", "homepage": "", "license": "MIT", "official_protocol": True, "risk_notice": "",
    "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
    "contributes": {"model_gateways": [{"id": "nimbus", "display": "Nimbus", "prefix": "nimbus/",
                                        "base_url": "https://api.nimbus.example",
                                        "protocols": ["openai-responses", "anthropic-messages"], "secret_key": "api_key"}]},
    "secrets": [{"key": "api_key", "title": "个人密钥", "description": "", "managed_by": "user", "required": False}],
    "permissions": {"network_hosts": ["api.nimbus.example"], "local_data": False, "connections": [],
                    "write_confirmation": "confirm_always", "risk_level": "low", "summary": ["调用 Nimbus 模型"]},
}


class OneMenuOneProviderTable(UnifiedCase):
    """A task card, the web page's settings and every model select build the model menu (available_models). Each entry
    worked out core/providers.py ``providers()`` again, each of those asked the plugin cache (core/plugin_cache.py) for the
    gateways and the ACP agents, and a menu of 73 entries asked it 815 times: 0.6 s alone, 1-3 s on the Bridge's task card
    (2026-12-12). It is worked out once a menu now; a slow menu says where its time went."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {'COVEY_DATA_HOME': str(self.root / 'data')})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(plugin_cache.changed)
        paths = plugin_store.resolve_paths()
        plugin_store.ensure_layout(paths)
        version_dir = paths.plugin_version_dir('nimbus', '1.0.0')
        version_dir.mkdir(parents=True)
        (version_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(NIMBUS), encoding='utf-8')
        plugin_store.upsert_installed(paths, 'nimbus', {'id': 'nimbus', 'name': NIMBUS['name'], 'current_version': '1.0.0',
                                                        'enabled': True})
        for name, models in (('codex', {'gpt-6-astra': 'GPT-6 Astra', 'nimbus/gpt-6-luna': 'gpt-6-luna (Nimbus)'}),
                             ('claude', {'opus': 'Opus 5.5', 'nimbus/claude-opus-5': 'Claude Opus 5 (Nimbus)'})):
            write_private_text(self.ctx.state_dir / 'launch-models' / f'{name}.json', json.dumps({
                'updated_at': time.time(), 'models': {m: {'display_name': n, 'levels': ['high'], 'default': ''}
                                                      for m, n in models.items()}}))

    def test_one_menu_works_out_the_providers_once_and_asks_the_plugin_cache_a_few_times(self):
        available_models(self.app.topics, self.ctx)  # What the plugin cache keeps, built.
        tables, uses = [], []
        real_providers, real_kept = providers.providers, plugin_cache.kept

        def table():
            tables.append(1)
            return real_providers()

        def kept(key, build):
            uses.append(key[0])
            return real_kept(key, build)

        with mock.patch.object(providers, 'providers', table), \
                mock.patch('covey.app.launch_models.providers', table, create=True), \
                mock.patch.object(plugin_cache, 'kept', kept):
            menu = available_models(self.app.topics, self.ctx)
        # The menu as before: the gateway's models under its name, the Harness's own under its own login.
        self.assertEqual({key: (entry['label'], entry['provider_title']) for key, entry in menu.items()
                          if key.split(':')[0] in ('codex', 'claude')}, {
            'codex:gpt-6-astra': ('Codex · GPT-6 Astra', 'Codex 自带'),
            'codex:nimbus/gpt-6-luna': ('Codex · Nimbus · GPT-6 Luna', 'Nimbus'),
            'claude:opus': ('Claude Code · Opus 5.5', 'Claude 自带'),
            'claude:nimbus/claude-opus-5': ('Claude Code · Nimbus · Opus 5', 'Nimbus')})
        self.assertEqual(len(tables), 1, "providers() once a menu, not once an entry")
        self.assertLess(len(uses), 10, f"the plugin cache asked a few times a menu, not hundreds: {uses}")

    def test_a_slow_menu_says_where_its_time_went(self):
        available_models(self.app.topics, self.ctx)  # What the plugin cache keeps, built.
        with mock.patch('covey.app.launch_models.SLOW_MENU', 0.0):
            menu = available_models(self.app.topics, self.ctx)
        [line] = [line for line in self.logs if line.startswith('model menu built in ')]
        found = re.fullmatch(r'model menu built in \d+ms: harnesses=(\d+) entries=(\d+) plugin_uses=(\d+) stats=\d+ '
                             r'reused=\d+', line)
        self.assertIsNotNone(found, line)
        self.assertEqual((int(found[1]), int(found[2])), (len(self.app.topics.apps), len(menu)))
        self.assertLess(int(found[3]), 10)
        self.logs.clear()
        with mock.patch('covey.app.launch_models.SLOW_MENU', 60.0):
            available_models(self.app.topics, self.ctx)
        self.assertEqual([line for line in self.logs if line.startswith('model menu built in ')], [])

    def test_gateway_names_and_folded_menu_with_missing_extension_and_relay_models_keep_one_table(self):
        from covey.app.launch_models import gateway_names
        from covey.core import plugin_gateways, same_account

        models = {f'gonegw-{i}/claude-opus-5': {'display_name': f'Opus {i}'} for i in range(20)}
        models['hex/claude-opus-5'] = {'display_name': 'Opus Hex'}
        relay = plugin_gateways.TurnRelay(name='hex', plugin_id='hex', display='Hex', prefix='hex/')
        tables, uses = [], []
        real_providers, real_kept = providers.providers, plugin_cache.kept

        def table():
            tables.append(1)
            return real_providers()

        def kept(key, build):
            uses.append(key[0])
            return real_kept(key, build)

        with mock.patch.object(providers, 'providers', table), \
                mock.patch('covey.app.launch_models.providers', table, create=True), \
                mock.patch.object(plugin_gateways, 'turn_relays', return_value=(relay,)), \
                mock.patch.object(plugin_cache, 'kept', kept):
            out = gateway_names('claude', models)
        self.assertEqual(len(out), 21)
        self.assertEqual(len(tables), 1, f"gateway_names must build providers() once, not per entry: {len(tables)}")
        self.assertLess(len(uses), 10, f"gateway_names plugin_cache uses should stay bounded: {uses}")

        # Full menu with missing_gateway + turn_relay + fold_same_account also keeps providers() == 1.
        write_private_text(self.ctx.state_dir / 'launch-models' / 'claude.json', json.dumps({
            'updated_at': time.time(),
            'models': {
                'opus': {'display_name': 'Opus 5.5', 'levels': ['high'], 'default': ''},
                'nimbus/claude-opus-5': {'display_name': 'Opus 5', 'levels': ['high'], 'default': ''},
                'hex/claude-opus-5': {'display_name': 'Opus Hex', 'levels': ['high'], 'default': ''},
                **{f'gonegw-{i}/claude-opus-5': {'display_name': f'Gone {i}', 'levels': ['high'], 'default': ''}
                   for i in range(10)},
            },
        }))
        tables.clear()
        uses.clear()
        with mock.patch.object(providers, 'providers', table), \
                mock.patch('covey.app.launch_models.providers', table, create=True), \
                mock.patch.object(plugin_gateways, 'turn_relays', return_value=(relay,)), \
                mock.patch.object(same_account, 'folded', return_value=('nimbus',)), \
                mock.patch.object(plugin_cache, 'kept', kept):
            menu = available_models(self.app.topics, self.ctx)
        self.assertEqual(len(tables), 1, f"available_models with fold_same_account must build providers() once: {len(tables)}")
        self.assertLess(len(uses), 10, f"available_models plugin_cache uses should stay bounded: {uses}")
        # Stale missing_gateway entries are not offered at all: never under the native provider 'anthropic', nor
        # under an empty provider of their own (a second 自带).
        self.assertFalse([key for key in menu if 'gonegw-' in key])


class ProviderNameTest(unittest.TestCase):
    """How the web page names a model's provider between the Harness and the model (Codex · Acme · GPT-6 Astra): its menu entry's
    ``source``, else the provider its prefix names; '' for the Harness's own."""

    def test_the_menu_entry_says_it_else_the_prefix(self):
        from covey.core.providers import Provider
        menu = {"codex:acme/gpt-6-astra": {"source": "Acme"}, "codex:gpt-6-astra": {}}
        self.assertEqual(provider_name(menu, "codex", "acme/gpt-6-astra"), "Acme")
        self.assertEqual(provider_name(menu, "codex", "gpt-6-astra"), "")
        gateway = Provider("acme", "codex", "Acme", "acme/", "gateway")
        with mock.patch("covey.app.launch_models.provider_of", return_value=gateway):
            self.assertEqual(provider_name({}, "codex", "acme/gpt-6-astra_reasoning_high"), "Acme")  # Not on the menu (a preset id).
        with mock.patch("covey.app.launch_models.provider_of", return_value=None):
            self.assertEqual(provider_name({}, "nope", "x"), "")


class CatalogRefreshRecoveryTests(unittest.TestCase):
    """Login-state fingerprint changes wake the 5-minute catalog refresh early, and a successful turn on a model
    missing from the saved catalog triggers a throttled background self-heal refresh."""

    def test_wait_wakes_early_when_catalog_fingerprint_changes(self):
        import threading
        from types import SimpleNamespace
        from covey.app import launch_models as lm

        fingerprints = iter([("main", ((False, False), (1, 10))), ("main", ((False, False), (2, 20)))])
        logs = []
        app = SimpleNamespace(
            spec=SimpleNamespace(name="agy"),
            backend=SimpleNamespace(catalog_fingerprint=lambda ctx: next(fingerprints)),
        )
        topics = SimpleNamespace(
            apps={"agy": app},
            runtime=SimpleNamespace(shutdown=threading.Event(), log=logs.append),
        )
        with mock.patch.object(lm, "CATALOG_REFRESH_SECONDS", 300), \
                mock.patch.object(lm, "FINGERPRINT_POLL_SECONDS", 0.01), \
                mock.patch.object(lm, "FINGERPRINT_MIN_GAP", 0.0):
            stopped = lm._wait_for_next_refresh(
                topics, "agy", app, SimpleNamespace(), ("main", ((False, False), (1, 10))), time.monotonic() - 20.0,
            )
        self.assertFalse(stopped)
        self.assertTrue(any("fingerprint changed" in line for line in logs))

    def test_refresh_if_missing_self_heals_with_cooldown_and_skips_present_or_inactive(self):
        import tempfile
        import threading
        from pathlib import Path
        from types import SimpleNamespace
        from covey.app import launch_models as lm

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            folder = state / "launch-models"
            folder.mkdir(parents=True)
            (folder / "agy.json").write_text(json.dumps({
                "updated_at": time.time(),
                "models": {
                    "claude-sonnet-5-5": {"display_name": "Claude Sonnet 5.5", "levels": ["high"]},
                    "gemini-4-hydrogen": {"display_name": "Gemini 4 Hydrogen", "levels": ["high"],
                                          "family": {"high": "gemini-4-hydrogen-high"}},
                },
            }))
            logs = []
            app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=state)),
                backend=SimpleNamespace(),
            )
            topics = SimpleNamespace(
                apps={"agy": app},
                runtime=SimpleNamespace(shutdown=threading.Event(), log=logs.append),
            )
            # Inactive refresh loop (e.g. unit tests without start_catalog_refresh): never spawns threads.
            with mock.patch.object(lm, "ensure_catalog_refresh") as trigger:
                self.assertFalse(lm.refresh_if_missing(topics, "agy", "gemini-4-neon"))
                trigger.assert_not_called()
            # Active refresh loop: present model, [1m] suffix, or family preset skips refresh.
            app._catalog_refresh_topics = topics
            with mock.patch.object(lm, "ensure_catalog_refresh") as trigger:
                self.assertFalse(lm.refresh_if_missing(topics, "agy", "claude-sonnet-5-5"))
                self.assertFalse(lm.refresh_if_missing(topics, "agy", "claude-sonnet-5-5[1m]"))
                self.assertFalse(lm.refresh_if_missing(topics, "agy", "gemini-4-hydrogen-high"))
                trigger.assert_not_called()
                # Missing working model triggers immediate refresh once, then respects cooldown.
                self.assertTrue(lm.refresh_if_missing(topics, "agy", "gemini-4-neon"))
                trigger.assert_called_once_with(topics, "agy", app, trigger_now=True)
                self.assertFalse(lm.refresh_if_missing(topics, "agy", "gemini-4-neon"))
                self.assertEqual(trigger.call_count, 1)
            self.assertTrue(any("missing working model" in line for line in logs))

    def test_dsh_background_refresh_skips_silently_without_gateway_and_recovers_on_config_change(self):
        import tempfile
        import threading
        from pathlib import Path
        from types import SimpleNamespace
        from support import acme as acme_gateway
        from covey.app import launch_models as lm
        from covey.backends.dsh.bridge import DshBackend, NO_GATEWAY
        from covey.core import gateways

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            folder = state / "launch-models"
            folder.mkdir(parents=True)
            cache_path = folder / "dsh.json"
            cache_path.write_text(json.dumps({
                "updated_at": time.time(),
                "models": {"stale-model": {"display_name": "Stale Model", "levels": [], "default": ""}},
            }))
            ctx = SimpleNamespace(state_dir=state, options={})
            backend = DshBackend()
            app = SimpleNamespace(spec=SimpleNamespace(name="dsh", title="DeepSeek Harness"), backend=backend,
                                  harness=SimpleNamespace(context=ctx))
            logs = []
            topics = SimpleNamespace(apps={"dsh": app},
                                     runtime=SimpleNamespace(shutdown=threading.Event(), log=logs.append))

            # 1) Unconfigured gateway: background refresh skips silently and prunes stale cache once,
            #    while explicit refresh_catalog still raises ValueError with clear error semantics.
            with mock.patch.object(gateways, "all_gateways", return_value=()):
                # No gateway for dsh: its saved models are offered no more even before the refresh prunes them.
                self.assertNotIn("dsh:stale-model", lm.available_models(topics, ctx))
                lm.refresh_once(topics, app, ctx)
                lm.refresh_once(topics, app, ctx)
                self.assertEqual(logs, [])
                fp_none = lm._safe_fingerprint(app, ctx)
                self.assertIsNotNone(fp_none)
                self.assertEqual(lm.available_models(topics, ctx), {})
                with self.assertRaisesRegex(ValueError, NO_GATEWAY[:12]):
                    lm.refresh_catalog(app, ctx)

            # 2) Gateway appears: fingerprint changes, waking _wait_for_next_refresh early, and refresh_once recovers.
            gw = acme_gateway()
            gw_seq = iter([(), (gw,)])
            with mock.patch.object(gateways, "all_gateways", side_effect=lambda: next(gw_seq)), \
                    mock.patch.object(lm, "CATALOG_REFRESH_SECONDS", 300), \
                    mock.patch.object(lm, "FINGERPRINT_POLL_SECONDS", 0.01), \
                    mock.patch.object(lm, "FINGERPRINT_MIN_GAP", 0.0):
                stopped = lm._wait_for_next_refresh(topics, "dsh", app, ctx, fp_none, time.monotonic() - 20.0)
            self.assertFalse(stopped)
            self.assertTrue(any("fingerprint changed" in line and "harness=dsh" in line for line in logs))

            live_catalog = {
                "ali-deepseek-v4.1-flash": {
                    "display_name": "DeepSeek V4.1 Flash",
                    "supported_reasoning_levels": [{"effort": "high"}],
                    "default_reasoning_level": "high",
                },
            }
            logs.clear()
            with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                    mock.patch("covey.backends.dsh.bridge.connection.catalog_for_harness", return_value=live_catalog):
                fp_live = lm._safe_fingerprint(app, ctx)
                self.assertNotEqual(fp_live, fp_none)
                lm.refresh_once(topics, app, ctx)
                self.assertIn("dsh:ali-deepseek-v4.1-flash", lm.available_models(topics, ctx))
            self.assertEqual(logs, [])

            # 3) Gateway removed again: background refresh prunes stale entries and returns to silent skip.
            with mock.patch.object(gateways, "all_gateways", return_value=()):
                lm.refresh_once(topics, app, ctx)
                lm.refresh_once(topics, app, ctx)
                self.assertEqual(lm.available_models(topics, ctx), {})
            self.assertEqual(logs, [])


class GatewayPluginsChangedTest(unittest.TestCase):
    """app/launch_models.py ``on_gateway_plugins_changed``, what every change of a plugin's model gateways goes through
    (the plugin manager's lifecycle events, a ``gateways.dirty``): what was kept goes at once, and the saved catalogs
    lose the models no route takes now."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / 'state'
        self.state.mkdir()

    def saved(self, name, legacy=False):
        from covey.core import local_paths
        path = (self.state / 'launch-models' / f'{name}.json' if legacy
                else local_paths.state_cache_file(self.state, 'launch-models', f'{name}.json', for_write=True))
        return json.loads(path.read_text())

    def test_every_kept_answer_goes_and_gone_models_leave_every_saved_catalog_old_or_new(self):
        from covey.app import availability, launch_models as lm
        from covey.core import gateways, local_paths, plugin_catalog, plugin_gateways
        row = {'display_name': 'X', 'levels': ['high'], 'default': ''}
        # Codex's catalog only in the older place under the state directory (read only), Claude Code's on this machine.
        write_private_text(self.state / 'launch-models' / 'codex.json', json.dumps({'updated_at': 1000.0, 'models': {
            'gpt-big': row, 'gonegw/gpt-x': row, 'traex/gpt-y': row}}))
        write_private_text(local_paths.state_cache_file(self.state, 'launch-models', 'claude.json', for_write=True),
                           json.dumps({'updated_at': 2000.0, 'unanswered_at': 2100.0,
                                       'models': {'opus': row, 'gonegw/claude-x': row}}))
        calls = []
        with mock.patch.object(gateways, 'all_gateways', return_value=()), \
                mock.patch.object(plugin_gateways, 'turn_relays', return_value=()), \
                mock.patch.object(plugin_catalog, 'invalidate_secret_cache',
                                  side_effect=lambda paths, pid: calls.append(('secrets', pid))), \
                mock.patch.object(plugin_gateways, 'invalidate_resolve_cache',
                                  side_effect=lambda pid: calls.append(('resolve', pid))), \
                mock.patch.object(plugin_cache, 'changed', side_effect=lambda: calls.append(('files',))), \
                mock.patch.object(availability, 'invalidate_gateway_cache',
                                  side_effect=lambda pid: calls.append(('ready', pid))):
            lm.on_gateway_plugins_changed(self.state, 'gonegw')
        self.assertEqual(calls, [('secrets', 'gonegw'), ('resolve', 'gonegw'), ('files',), ('ready', 'gonegw')])
        codex, claude = self.saved('codex'), self.saved('claude')
        self.assertEqual(sorted(codex['models']), ['gpt-big'])
        self.assertEqual(sorted(claude['models']), ['opus'])
        # Dropping entries verifies none: the catalog keeps its age, and says it is stale.
        self.assertEqual((codex['updated_at'], claude['updated_at'], claude['unanswered_at']), (1000.0, 2000.0, 2100.0))
        self.assertIn('stale_at', codex)
        self.assertIn('stale_at', claude)
        self.assertIn('gonegw/gpt-x', self.saved('codex', legacy=True)['models'])  # The older copy is only read.

    def test_a_plugin_change_lifts_the_assist_breaks_and_keeps_the_coolings(self):
        """A key written or a login done may make the 辅助模型's failed lane pass now: its 15-minute break goes at once
        (core/assist.py ``clear`` without the coolings). A refusal is of the content, not of the key: its cooling stays."""
        from covey.app import launch_models as lm
        from covey.core import assist as records, gateways
        lane = records.Lane('codex', 'nimbus/gpt-x', 'nimbus')
        for code, batch in (('authentication_error', False), ('policy_refusal', True)):
            records.settle(self.state, feature='tidy', harness='codex', model='nimbus/gpt-x', gateway='nimbus',
                           code=code, batch=batch)
        before = records.read(self.state, fresh=True)
        self.assertIsNotNone(records.broken(before, lane))
        self.assertIsNotNone(records.cooling(before, lane, 'tidy'))
        with mock.patch.object(gateways, 'all_gateways', return_value=()):
            lm.on_gateway_plugins_changed(self.state, 'nimbus')
        after = records.read(self.state, fresh=True)
        self.assertIsNone(records.broken(after, lane))
        self.assertIsNotNone(records.cooling(after, lane, 'tidy'))
        self.assertEqual(records.refusals_today(after, lane), 1)

    def test_a_gateways_unlisted_models_leave_the_catalog_with_its_age_and_never_over_a_refresh_meanwhile(self):
        """``_prune_gateway_models`` asks the gateways for their lists first (an adapter may run), without the lock; then
        reads the catalog again under it: a refresh that wrote meanwhile is not written back over, and the catalog
        written keeps its ``updated_at`` (dropping entries verifies none)."""
        from types import SimpleNamespace
        from support import acme
        from covey.app import launch_models as lm
        from covey.core import local_paths
        acme()
        row = {'display_name': 'X', 'levels': ['high'], 'default': ''}
        path = local_paths.state_cache_file(self.state, 'launch-models', 'codex.json', for_write=True)
        ctx = SimpleNamespace(state_dir=self.state)

        def catalog(at, *models):
            write_private_text(path, json.dumps({'updated_at': at, 'models': {m: row for m in models}}))

        catalog(2000.0, 'gpt-big', 'acme/x', 'acme/old')
        with mock.patch.object(lm, '_cached_gateway_model_ids', return_value={'x'}):
            lm._prune_gateway_models(ctx, 'codex')
        self.assertEqual(self.saved('codex'), {'updated_at': 2000.0, 'models': {'gpt-big': row, 'acme/x': row}})

        catalog(2000.0, 'gpt-big', 'acme/x', 'acme/old')

        def refreshed_meanwhile(state_dir, gw, harness_name):
            catalog(3000.0, 'gpt-big', 'acme/x', 'acme/new', 'gonegw/y')
            return {'x', 'new'}
        with mock.patch.object(lm, '_cached_gateway_model_ids', side_effect=refreshed_meanwhile) as asked:
            lm._prune_gateway_models(ctx, 'codex')
        asked.assert_called_once()  # Acme alone; a model only the newer catalog has is judged by its route.
        self.assertEqual(self.saved('codex'), {'updated_at': 3000.0, 'models': {
            'gpt-big': row, 'acme/x': row, 'acme/new': row}})

    def test_a_state_directory_with_no_saved_catalog_and_a_failed_write_change_nothing_else(self):
        from covey.app import launch_models as lm
        from covey.core import gateways, local_paths
        with mock.patch.object(gateways, 'all_gateways', return_value=()):
            lm.on_gateway_plugins_changed(self.state)  # No catalog anywhere: nothing written, nothing raised.
            lm.on_gateway_plugins_changed(None)  # No state directory (a process without one): the caches alone.
        self.assertFalse(local_paths.state_cache_dir(self.state, 'launch-models', probe_write=False).exists())
        write_private_text(self.state / 'launch-models' / 'agy.json', json.dumps({'updated_at': 1.0, 'models': {
            'gonegw/gemini-x': {}}}))
        with mock.patch.object(gateways, 'all_gateways', return_value=()), \
                mock.patch.object(lm, 'write_json', side_effect=OSError('disk full')), \
                self.assertLogs('covey.app.launch_models', 'WARNING'):
            lm.on_gateway_plugins_changed(self.state, 'gonegw')

    def test_the_plugin_manager_drops_them_before_any_listener_hears(self):
        """Every lifecycle event of the plugin manager (a key or settings saved, a login, enabled, disabled, ...) goes
        through it first, so a listener (app/unified.py) and every caller after it see the plugin as it is now."""
        import tempfile
        from pathlib import Path
        from covey.app.plugins import manager as plugin_manager
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = plugin_store.PluginPaths(Path(folder.name), self.state)
        mgr = plugin_manager.PluginManager(paths)
        self.addCleanup(mgr.close)
        order = []
        mgr.add_lifecycle_listener(lambda event, pid: order.append(('listener', event, pid)))
        with mock.patch.object(plugin_manager, 'on_gateway_plugins_changed',
                               side_effect=lambda state, pid, got: order.append(('changed', state, pid, got))):
            mgr._emit_lifecycle('configured', 'nimbus')
        self.assertEqual(order, [('changed', self.state, 'nimbus', paths), ('listener', 'configured', 'nimbus')])
