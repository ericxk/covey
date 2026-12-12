// 干活话题备用池前端与服务端白名单单测：覆盖 recover backup 放行、规则校验与最多 2 条上限、冷却列表、
// 话题顶栏切备提示条与切回刷新、设置页搜索索引及样式层/零裸色守卫。
// 跑：npm run test:worker-failover
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as WF from '../client/src/cv/workerFailover.ts';
import * as R from '../client/src/cv/recover.ts';
import * as SS from '../client/src/cv/settingsSearch.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as FP from '../client/src/data/feedPage.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import { RECOVER_ACTIONS } from '../shared/api.interface.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');
const NOW = Date.parse('2026-12-12T10:00:00+08:00') / 1000;

const CATALOG = [
  {
    harness: 'claude',
    label: 'Claude Code',
    providers: [
      {
        id: 'default',
        label: '自带',
        models: [
          {
            id: 'claude-opus-5-5',
            label: 'Opus 5.5',
            default_effort: 'high',
            efforts: [
              { value: 'medium', label: 'medium' },
              { value: 'high', label: 'high' },
              { value: 'xhigh', label: 'xhigh' },
            ],
          },
        ],
      },
    ],
  },
  {
    harness: 'agy',
    label: 'Antigravity',
    providers: [
      {
        id: 'default',
        label: '自带',
        models: [
          {
            id: 'gemini-4-neon',
            label: 'Gemini 4 Neon',
            default_effort: 'high',
            efforts: [
              { value: 'high', label: 'high' },
              { value: 'max', label: 'max' },
            ],
          },
        ],
      },
      {
        id: 'flux',
        label: 'Flux',
        models: [
          {
            id: 'flux/gemini-4-neon',
            label: 'Gemini 4 Neon',
            default_effort: 'high',
            efforts: [{ value: 'high', label: 'high' }],
          },
        ],
      },
    ],
  },
];

test('服务端与共享白名单：放行 recover backup 动作并透传 topic.worker_failover 与 turn.failure.backup', () => {
  assert.ok(RECOVER_ACTIONS.includes('backup'));
  assert.deepEqual(C.recoverShape({ job_id: 108, action: 'backup' }, 'topic-a', ''), { job_id: '108' });
  assert.deepEqual(C.recoverShape({ job_id: '109', action: 'backup' }, 'topic-a', ''), { job_id: '109' });
  assert.match(C.recoverShape({ job_id: '109', action: 'backup' }, '', '').error, /topic_key/u);

  // checkSettings 放行备用池四类 row kind
  for (const [kind, option] of [
    ['bridge_worker_backup', 'on'],
    ['bridge_worker_backup_refusal', 'off'],
    ['bridge_worker_backup_rules', JSON.stringify([{ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high' } }])],
    ['bridge_worker_backup_restore', 'topic-a'],
  ]) {
    assert.doesNotThrow(() => C.checkSettings({ what: 'row', kind, option }));
  }

  // shapes 透传 topic.worker_failover，畸形输入被滤掉
  const wf = S.workerFailoverOf({
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity · Gemini 4 Neon（high）' },
    reason: 'policy_refusal',
    reason_words: '安全拒答',
    auto: true,
    at: NOW - 30,
    job_id: 42,
  });
  assert.deepEqual(wf, {
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity · Gemini 4 Neon（high）' },
    reason: 'policy_refusal',
    reason_words: '安全拒答',
    auto: true,
    at: NOW - 30,
    job_id: 42,
  });
  assert.equal(S.workerFailoverOf({ from: { harness: '' }, to: { harness: 'agy' } }), undefined);
  assert.equal(S.workerFailoverOf(null), undefined);

  // snapshot SQL 选取 worker_failover，feedPage.withTurnsConfig 也能兜底补齐
  const snapSrc = readFileSync(join(WEB, 'server', 'modules', 'workbench', 'workbench.snapshot.ts'), 'utf8');
  assert.match(snapSrc, /t\.data->'worker_failover' as worker_failover/u);
  assert.match(snapSrc, /workerFailoverOf\(r\.worker_failover\)/u);
  const hydrated = FP.withTurnsConfig({ key: 't1' }, { worker_failover: wf });
  assert.equal(hydrated.worker_failover, wf);
});

test('规则校验与最多 2 条上限：拦截超限、同路由、重源、未知模型与不支持的思考预算，放行同 Harness 通配转具体备用', () => {
  const r1 = { from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high' } };
  const r2 = { from: { harness: 'agy', model: 'gemini-4-neon' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: 'high' } };
  assert.equal(WF.validateWorkerRuleDraft(r1, [], CATALOG), null);
  assert.equal(WF.validateWorkerRuleDraft(r2, [r1], CATALOG), null);
  assert.equal(WF.validateWorkerRules([r1, r2], CATALOG, 2), null);

  // 超 2 条上限拦截
  const r3 = { from: { harness: 'agy', model: 'flux/gemini-4-neon' }, to: { harness: 'claude', model: 'claude-opus-5-5', effort: '' } };
  assert.match(WF.validateWorkerRuleDraft(r3, [r1, r2], CATALOG, { maxRules: 2 }), /最多配置 2 条/u);
  assert.match(WF.validateWorkerRules([r1, r2, r3], CATALOG, 2), /最多配置 2 条/u);

  // 编辑已有条目时允许保持在上限内、不与自身重源冲突
  assert.equal(WF.validateWorkerRuleDraft(r2, [r1, r2], CATALOG, { editIndex: 1, maxRules: 2 }), null);

  // 同路由拦截，但同 Harness 空原模型通配到具体备用模型放行
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'agy', model: 'gemini-4-neon' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: '' } }, [], CATALOG),
    /不能是同一个/u,
  );
  assert.equal(
    WF.validateWorkerRuleDraft({ from: { harness: 'agy', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: '' } }, [], CATALOG),
    null,
  );

  // 重源拦截
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: '' } }, [r1], CATALOG),
    /已有相同原线路/u,
  );

  // 未知模型与不支持的思考预算拦截
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'nope', effort: '' } }, [], CATALOG),
    /不在可用目录/u,
  );
  assert.match(
    WF.validateWorkerRuleDraft({ from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'flux/gemini-4-neon', effort: 'max' } }, [], CATALOG),
    /不支持思考预算/u,
  );

  // 序列化剥离 label，仅留协议字段
  const payload = WF.workerRulesPayload([
    { from: { harness: 'claude', model: '', label: 'Claude Code' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity' } },
  ]);
  assert.equal(payload.what, 'row');
  assert.equal(payload.kind, 'bridge_worker_backup_rules');
  assert.deepEqual(JSON.parse(payload.option), [
    { from: { harness: 'claude', model: '' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high' } },
  ]);
});

test('模型目录展开、默认规则草稿与冷却线路倒计时：多供应商区分同名模型，自动过滤已过冷却', () => {
  const agyModels = WF.catalogModelsFor(CATALOG, 'agy');
  assert.equal(agyModels.length, 2);
  assert.match(agyModels[0].label, /自带 · Gemini 4 Neon/u);
  assert.match(agyModels[1].label, /Flux · Gemini 4 Neon/u);

  const draft = WF.pickDefaultRuleDraft(CATALOG, []);
  assert.equal(draft.from.harness, 'claude');
  assert.equal(draft.from.model, '');
  assert.equal(draft.to.harness, 'agy');
  assert.equal(draft.to.model, 'gemini-4-neon');

  const resting = WF.activeRestingRoutes([
    { harness: 'claude', model: 'claude-opus-5-5', label: 'Claude Code · Opus 5.5', code: 'rate_limited', until: NOW + 15 * 60 },
    { harness: 'agy', model: 'gemini-4-neon', label: 'Antigravity · Gemini 4 Neon', code: 'quota_exhausted', until: NOW - 10 },
  ], NOW);
  assert.equal(resting.length, 1);
  assert.equal(resting[0].reason, '限流');
  assert.match(resting[0].left, /15 分钟/u);
});

test('话题顶栏切备提示文案、一键切回载荷与 opTrack 刷新/收敛计划', () => {
  const bar = WF.formatTopicFailoverBar({
    from: { harness: 'claude', model: 'claude-opus-5-5', effort: 'xhigh', label: 'Claude Code · Opus 5.5（xhigh）' },
    to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity · Gemini 4 Neon（high）' },
    reason: 'quota_exhausted',
    reason_words: '额度用完',
    auto: true,
    at: NOW,
    job_id: 12,
  });
  assert.equal(bar.lead, '已自动切备');
  assert.match(bar.summary, /Opus 5\.5/u);
  assert.match(bar.summary, /额度用完/u);
  assert.match(bar.summary, /Gemini 4 Neon/u);

  const manual = WF.formatTopicFailoverBar({
    from: { harness: 'claude', model: 'claude-opus-5-5', label: 'Claude Code · Opus 5.5' },
    to: { harness: 'agy', model: 'gemini-4-neon', label: 'Antigravity · Gemini 4 Neon' },
    reason: 'policy',
    reason_words: '',
    auto: false,
    at: NOW,
    job_id: 13,
  });
  assert.equal(manual.lead, '已切备用');
  assert.equal(manual.reasonLabel, '安全拒答');

  const restorePayload = WF.workerRestorePayload('topic-xyz');
  assert.deepEqual(restorePayload, { what: 'row', kind: 'bridge_worker_backup_restore', option: 'topic-xyz' });

  const plan = K.pullPlan({ kind: 'settings', payload: restorePayload });
  assert.deepEqual(plan.all.map(K.pullId), ['turns:topic-xyz', 'snapshot', 'settings']);
  assert.deepEqual(plan.follow.map(K.pullId), ['turns:topic-xyz', 'snapshot']);

  const expect = K.expectation({ op_id: 'op1', kind: 'settings', payload: restorePayload }, new Set());
  assert.ok(expect);
  assert.equal(expect({ turns: { topic: { key: 'topic-xyz', worker_failover: { from: {}, to: {} } } } }), false);
  assert.equal(expect({ turns: { topic: { key: 'topic-xyz' } } }), true);
  assert.equal(expect({ snap: { topics: [{ key: 'topic-xyz' }] } }), true);
});

test('设置页搜索覆盖干活话题备用池与安全拒答自动交接，并直达 #worker-failover', () => {
  const data = {
    config: {
      summary: '',
      topic: { title: '新话题', rows: [] },
      more: [],
      more_note: '',
      locked: '',
      worker_failover: {
        title: '干活话题备用池',
        note: '默认关，普通话题撞限流或额度用完时按规则切备',
        enabled: true,
        on_refusal: false,
        rules: [{ from: { harness: 'claude', model: '', label: 'Claude Code' }, to: { harness: 'agy', model: 'gemini-4-neon', effort: 'high', label: 'Antigravity · Gemini 4 Neon（high）' } }],
        max_rules: 2,
        kinds: WF.DEFAULT_WORKER_FAILOVER_KINDS,
        resting: [],
      },
    },
  };
  const tabs = [{ key: 'config', label: '模型' }];
  const groups = SS.searchGroups(data, tabs);
  const hitPool = SS.filterGroups(groups, '备用池');
  assert.equal(hitPool.length, 1);
  assert.equal(hitPool[0].id, 'config:worker_failover');
  assert.equal(hitPool[0].items[0].to, '/settings/config#worker-failover');

  const hitRefusal = SS.filterGroups(groups, '安全拒答');
  assert.equal(hitRefusal.length, 1);
  assert.equal(hitRefusal[0].items[0].key, 'wf:refusal');
});

test('页面接线与样式守卫：设置页、话题页与失败卡接线到位，样式全进 @layer 且零裸色', () => {
  assert.match(readCv('settings/ConfigTab.tsx'), /<WorkerFailoverCard/u);
  assert.match(readCv('TopicPage.tsx'), /<WorkerFailoverBar topicKey=\{key\} failover=\{t\?\.worker_failover\} \/>/u);
  // 与网页签接手回响卡自然共存
  assert.match(readCv('TopicPage.tsx'), /data-testid="chat-handoff-card"/u);
  assert.match(readCv('RecoverBits.tsx'), /data-testid=\{b\.key === 'backup' \? 'recover-backup-btn' : undefined\}/u);
  assert.match(readCv('RecoverBits.tsx'), /data-testid="recover-backup-note"/u);
  assert.equal(R.recoverPlan({ title: '限流', actions: ['retry'], backup: { harness: 'agy', model: 'gemini-4-neon', effort: '', label: 'Gemini 4 Neon', action: 'backup' } }, { canSwitch: true }).buttons[0].key, 'backup');

  const css = readCv('worker-failover.css');
  assert.match(css, /@layer ui/u);
  assert.match(css, /@layer phone/u);
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(css), false, '不允许裸 hex 色值');
});
