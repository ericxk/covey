// 数据约定 v48（covey docs/web.md 周期任务）：规则怎么认、中文怎么写、下一次在什么时候（UTC+8，和 Covey 的 core/schedules.py 一样算），
// 页面上的时刻、预览、表单校验、每一次结果的字，Covey 推的条目怎么理，发件 schedule_save、schedule_remove 的校验。跑：npm run test:schedules
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as R from '../shared/schedules.ts';
import * as P from '../client/src/cv/schedules.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as S from '../server/modules/workbench/workbench.schedules.ts';
import { OUTBOX_KINDS, SETTINGS_KEYS, isOutboxKind, isSettingsKey } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const read = (name) => readFileSync(join(CV, name), 'utf8');
/** 上海时间的一个时刻（秒） */
const at = (s) => Date.parse(`${s}+08:00`) / 1000;
const rule = (over) => ({ every: 'day', at: '09:00', days: [], hours: 0, ...over });
const TOPIC = 'a'.repeat(32);

test('新操作和新的设置条目网页认得：发件 schedule_save、schedule_remove，settings 的 schedules', () => {
  for (const k of ['schedule_save', 'schedule_remove']) {
    assert.ok(OUTBOX_KINDS.includes(k), k);
    assert.equal(isOutboxKind(k), true, k);
  }
  assert.ok(SETTINGS_KEYS.includes('schedules'));
  assert.equal(isSettingsKey('schedules'), true);
});

test('认规则：字段补齐、9:00 补成 09:00、星期去重升序，坏的说哪里不对（同 Covey 的说法）', () => {
  assert.deepEqual(R.ruleOf({ every: 'workday', at: '9:00', days: [3], hours: 5 }), { every: 'workday', at: '09:00', days: [], hours: 0 });
  assert.deepEqual(R.ruleOf({ every: 'week', at: '18:30', days: [5, 1, 3, 1] }), { every: 'week', at: '18:30', days: [1, 3, 5], hours: 0 });
  assert.deepEqual(R.ruleOf({ every: 'hours', at: '09:00', hours: 2 }), { every: 'hours', at: '09:00', days: [], hours: 2 });
  assert.match(R.ruleOf(null), /every, at/u);
  assert.match(R.ruleOf({ every: 'month', at: '09:00' }), /every 只能是/u);
  for (const bad of ['24:00', '9:60', '0900', '', 9]) assert.match(R.ruleOf({ every: 'day', at: bad }), /HH:MM/u, String(bad));
  for (const bad of [[], [0], [8], [1.5], ['1'], [true], 'x']) assert.match(R.ruleOf({ every: 'week', at: '09:00', days: bad }), /星期几/u, JSON.stringify(bad));
  for (const bad of [0, 13, 1.5, '2', true, undefined]) assert.match(R.ruleOf({ every: 'hours', at: '09:00', hours: bad }), /1 到 12/u, String(bad));
});

test('规则的中文写法：每天、工作日、周末、每周几、每天从几点起每几小时', () => {
  assert.equal(R.ruleText(rule({ every: 'day' })), '每天 09:00');
  assert.equal(R.ruleText(rule({ every: 'workday' })), '工作日 09:00');
  assert.equal(R.ruleText(rule({ every: 'week', days: [1, 2, 3, 4, 5] })), '工作日 09:00');
  assert.equal(R.ruleText(rule({ every: 'week', days: [1, 2, 3, 4, 5, 6, 7] })), '每天 09:00');
  assert.equal(R.ruleText(rule({ every: 'week', days: [6, 7], at: '10:00' })), '周末 10:00');
  assert.equal(R.ruleText(rule({ every: 'week', days: [1, 3, 5], at: '18:30' })), '每周一、三、五 18:30');
  assert.equal(R.ruleText(rule({ every: 'week', days: [7] })), '每周日 09:00');
  assert.equal(R.ruleText(rule({ every: 'hours', hours: 2 })), '每天 09:00 起每 2 小时');
});

test('下一次：严格晚于现在，按 UTC+8 的日子和星期算', () => {
  // 2026-11-29 是周日
  assert.equal(R.nextAfter(rule({ every: 'workday' }), at('2026-11-29T11:48:40')), at('2026-11-30T09:00:00'));
  assert.equal(R.nextAfter(rule(), at('2026-11-29T08:00:00')), at('2026-11-29T09:00:00'));
  assert.equal(R.nextAfter(rule(), at('2026-11-29T09:00:00')), at('2026-11-30T09:00:00')); // 正好到点：下一次是明天
  assert.equal(R.nextAfter(rule({ every: 'week', days: [1, 3, 5], at: '18:30' }), at('2026-11-27T19:00:00')), at('2026-11-30T18:30:00'));
  const two = rule({ every: 'hours', hours: 2 });
  assert.equal(R.nextAfter(two, at('2026-11-29T10:30:00')), at('2026-11-29T11:00:00'));
  assert.equal(R.nextAfter(two, at('2026-11-29T23:30:00')), at('2026-11-30T09:00:00'));
  assert.equal(R.nextAfter(two, at('2026-11-29T05:00:00')), at('2026-11-29T09:00:00'));
  // 每 5 小时：09、14、19 点，过了 19 点是明天 09 点（不过当天 24:00）
  assert.equal(R.nextAfter(rule({ every: 'hours', hours: 5 }), at('2026-11-29T19:00:00')), at('2026-11-30T09:00:00'));
  // 上海已是周一 00:05、UTC 还是周日 16:05：日子和星期按上海算
  assert.equal(R.nextAfter(rule({ every: 'workday', at: '00:10' }), at('2026-11-30T00:05:00')), at('2026-11-30T00:10:00'));
  assert.equal(R.weekdayOf(at('2026-11-30T00:05:00')), 1);
  assert.equal(R.weekdayOf(at('2026-11-29T23:59:00')), 7);
  // 周五晚上的工作日规则跳过周末
  assert.equal(R.nextAfter(rule({ every: 'workday' }), at('2026-11-27T09:00:00')), at('2026-11-30T09:00:00'));
});

test('页面上的时刻和预览：今天、明天、昨天只写时刻，其余写日期和星期', () => {
  const now = at('2026-11-29T11:48:40');
  assert.equal(P.whenWords(at('2026-11-29T18:00:00'), now), '今天 18:00');
  assert.equal(P.whenWords(at('2026-11-30T09:00:00'), now), '明天 09:00');
  assert.equal(P.whenWords(at('2026-11-28T09:00:00'), now), '昨天 09:00');
  assert.equal(P.whenWords(at('2026-12-01T09:05:00'), now), '12-01 周二 09:05');
  assert.equal(P.whenWords(at('2026-11-27T09:00:00'), now), '11-27 周五 09:00');
  assert.deepEqual(P.previewLine(rule({ every: 'workday' }), now), { text: '工作日 09:00 · 下一次 明天 09:00', bad: false });
  assert.deepEqual(P.previewLine(rule({ every: 'workday' }), at('2026-11-27T12:00:00')), { text: '工作日 09:00 · 下一次 11-30 周一 09:00', bad: false });
  assert.deepEqual(P.previewLine('时间要写成 HH:MM（00:00 到 23:59）', now), { text: '时间要写成 HH:MM（00:00 到 23:59）', bad: true });
});

test('表单：新建从交给第一个、工作日 09:00 起；按表单从上到下说还差什么；payload 带理过的规则', () => {
  const targets = [{ key: 'butler', label: '管家' }, { key: TOPIC, label: 'T12 看 CI' }];
  const d = P.draftOf(null, targets);
  assert.equal(d.target, 'butler');
  assert.equal(d.every, 'workday');
  assert.equal(d.at, '09:00');
  assert.equal(P.draftProblem(d), '写一个标题');
  assert.equal(P.draftProblem({ ...d, target: '' }), '选交给谁');
  assert.equal(P.draftProblem({ ...d, title: '一'.repeat(21) }), '标题最多 20 字');
  assert.equal(P.draftProblem({ ...d, title: '晨会前看 CI' }), '写要做的事');
  assert.match(P.draftProblem({ ...d, title: '晨会前看 CI', every: 'week', days: [] }), /星期几/u);
  assert.equal(P.draftProblem({ ...d, title: '晨会前看 CI', prompt: '字'.repeat(2001) }), '要做的事最多 2000 字');
  const ok = { ...d, title: ' 晨会前看 CI ', prompt: ' 看一遍 CI ', every: 'week', days: [5, 1] };
  assert.equal(P.draftProblem(ok), '');
  assert.deepEqual(P.savePayload(ok), { title: '晨会前看 CI', prompt: '看一遍 CI', target: 'butler', rule: { every: 'week', at: '09:00', days: [1, 5], hours: 0 } });
  assert.equal(P.savePayload(ok, 'ab12cd34').id, 'ab12cd34');
  // 换了种类，星期、小时还留着：再换回来不用重填
  const hours = { ...ok, every: 'hours', hours: 3 };
  assert.deepEqual(P.draftRule(hours), { every: 'hours', at: '09:00', days: [], hours: 3 });
  assert.deepEqual(P.draftRule({ ...hours, every: 'week' }).days, [1, 5]);
  // 改一条：从它现在的样子起
  const item = { id: 'ab12cd34', title: '周报', prompt: '写周报', target: { key: TOPIC, label: 'T12 看 CI' }, rule: rule({ every: 'week', days: [5], at: '17:00' }), rule_text: '每周五 17:00', enabled: true, paused_why: '', next_at: null, running: false, created_at: 1, updated_at: 1, created_by: 'web', runs: [] };
  assert.deepEqual(P.draftOf(item, targets), { target: TOPIC, title: '周报', prompt: '写周报', every: 'week', at: '17:00', days: [5], hours: 2, enabled: true });
});

test('“交给”的选项从快照拼：管家在时排第一，再是普通话题（不是专项的、不是管家和负责人）新的在前，最多 40 个', () => {
  const t = (n, over = {}) => ({ key: n.toString(16).padStart(32, '0'), number: n, title: `话题 ${n}`, kind: 'topic', project_key: null, updated_at: n, ...over });
  const snap = {
    butler_key: 'b'.repeat(32),
    topics: [t(1), t(3), t(2, { project_key: 'p1' }), t(4, { kind: 'lead' }), t(5, { kind: 'butler' }), t(6, { key: 'not-hex' }), t(7, { number: null, title: '  没号的 ' })],
  };
  assert.deepEqual(P.targetsOf(snap), [
    { key: 'butler', label: '管家' }, { key: t(7).key, label: '没号的' }, { key: t(3).key, label: 'T3 话题 3' }, { key: t(1).key, label: 'T1 话题 1' },
  ]);
  assert.deepEqual(P.targetsOf({ ...snap, butler_key: null }).map((x) => x.key)[0], t(7).key); // 管家关着：没有管家这一项
  assert.deepEqual(P.targetsOf(null), []);
  const many = { butler_key: null, topics: Array.from({ length: 60 }, (_, i) => t(i + 1)) };
  assert.equal(P.targetsOf(many).length, P.TARGET_TOPICS);
  assert.equal(P.targetsOf(many)[0].label, 'T60 话题 60');
  assert.equal(P.topicLabel({ number: 12, title: '一'.repeat(40) }), `T12 ${'一'.repeat(30)}`);
});

test('“交给”下拉：改一条时它交给的不在能选的里也列上（用 Covey 给的写法），不在了写明；快照没到时新建用下拉第一个', () => {
  const targets = [{ key: 'butler', label: '管家' }];
  assert.deepEqual(P.targetOptions(targets, null), [{ value: 'butler', label: '管家' }]);
  const item = { target: { key: TOPIC, label: 'T9 旧话题', gone: true } };
  assert.deepEqual(P.targetOptions(targets, item).map((o) => o.label), ['管家', 'T9 旧话题（不在了）']);
  assert.deepEqual(P.targetOptions([], { target: { key: TOPIC, label: 'T9 旧话题' } }), [{ value: TOPIC, label: 'T9 旧话题' }]);
  const d = P.draftOf(null, []);
  assert.equal(d.target, ''); // 快照还没到
  assert.equal(P.withTarget(d, [{ value: 'butler' }]).target, 'butler');
  assert.equal(P.withTarget({ ...d, target: TOPIC }, [{ value: 'butler' }]).target, TOPIC); // 选过的不动
  assert.equal(P.draftProblem(P.withTarget(d, [])), '选交给谁');
});

test('一条的第二行、先后；每一次结果的字和颜色；打开去哪', () => {
  const now = at('2026-11-29T11:48:40');
  const base = { id: '00000001', title: 'a', prompt: '', target: { key: 'butler', label: '管家' }, rule: rule({ every: 'workday' }), rule_text: '工作日 09:00', enabled: true, paused_why: '', next_at: at('2026-11-30T09:00:00'), running: false, created_at: 1, updated_at: 5, created_by: 'web', runs: [] };
  assert.equal(P.itemLine(base, now), '工作日 09:00 · 下一次 明天 09:00');
  assert.equal(P.itemLine({ ...base, enabled: false, next_at: null }, now), '已停用 · 工作日 09:00');
  assert.equal(P.itemLine({ ...base, enabled: false, next_at: null, paused_why: '交给的话题不在了' }, now), '已停用 · 交给的话题不在了');
  const later = { ...base, id: '00000002', next_at: base.next_at + 3600 };
  const off = { ...base, id: '00000003', enabled: false, next_at: null, updated_at: 9 };
  const off2 = { ...base, id: '00000004', enabled: false, next_at: null, updated_at: 1 };
  assert.deepEqual(P.sortItems([off2, later, off, base]).map((x) => x.id), ['00000001', '00000002', '00000003', '00000004']);
  const run = (over) => ({ at: at('2026-11-28T09:00:00'), fired_at: null, state: 'done', why: '', late: false, missed: 0, topic_key: '', ...over });
  assert.deepEqual(P.runWords(run(), now), { when: '昨天 09:00', text: '做完了', tone: 'ok' });
  assert.equal(P.runWords(run({ state: 'skipped', why: '上一次（11-27 周五 09:00）还没跑完' }), now).text, '跳过：上一次（11-27 周五 09:00）还没跑完');
  assert.equal(P.runWords(run({ state: 'skipped' }), now).tone, 'faint');
  assert.deepEqual(P.runWords(run({ state: 'failed', why: '没有排上' }), now).tone, 'bad');
  assert.equal(P.runWords(run({ state: 'failed' }), now).text, '没做成');
  assert.equal(P.runWords(run({ state: 'running', why: '在等你回答' }), now).text, '在做（在等你回答）');
  assert.equal(P.runWords(run({ late: true, missed: 2 }), now).text, '做完了（补跑：那时 Covey 停着，之前还错过 2 次，只补了这一次）');
  assert.equal(P.runHref(run(), 'b'.repeat(32)), null);
  assert.equal(P.runHref(run({ topic_key: 'b'.repeat(32) }), 'b'.repeat(32)), '/butler');
  assert.equal(P.runHref(run({ topic_key: TOPIC }), 'b'.repeat(32)), `/topics/${TOPIC}`);
  assert.equal(P.removeAsk({ title: '周报' }), '删除「周报」？到点不再发起，删了找不回。');
});

test('侧栏画不画：Covey 认 schedule_save 就画，推了 {on:false} 才不画；没推过当空列表、上限用默认', () => {
  const on = { rev: 'r', at: '', data: { on: true, limits: R.SCHEDULE_LIMITS, items: [] } };
  assert.equal(P.schedulesOn(['schedule_save'], on), true);
  assert.equal(P.schedulesOn([], on), false); // 旧 Covey：不认这个操作
  assert.equal(P.schedulesOn(undefined, on), false);
  assert.equal(P.schedulesOn(['schedule_save'], null), true); // 一条都没有时 Covey 不推：照画
  assert.equal(P.schedulesOn(['schedule_save'], undefined), true);
  assert.equal(P.schedulesOn(['schedule_save'], { ...on, data: { ...on.data, on: false } }), false); // 关着
  assert.deepEqual(P.dataOf(null), { on: true, limits: { title: 20, prompt: 2000, count: 30, hours_max: 12 }, items: [] });
  assert.equal(P.dataOf(on), on.data);
  assert.equal(P.canAdd(P.dataOf(null)), true);
  assert.equal(P.canAdd({ ...on.data, limits: { ...R.SCHEDULE_LIMITS, count: 0 } }), false);
});

test('回执以后拉周期任务（先一次，再补取一会儿）', () => {
  for (const kind of ['schedule_save', 'schedule_remove']) {
    const plan = K.pullPlan({ kind, payload: { id: 'ab12cd34' } });
    assert.deepEqual(plan.all.map(K.pullId), ['schedules']);
    assert.deepEqual(plan.follow.map(K.pullId), ['schedules']);
  }
});

test('Covey 推来的条目理成页面要的形状：坏的条目和不认识的结果丢掉，停着没有下一次，关着只给空的', () => {
  assert.equal(S.schedulesOf(null), undefined);
  assert.equal(S.schedulesOf([]), undefined);
  assert.deepEqual(S.schedulesOf({ on: false }), { on: false, limits: { title: 20, prompt: 2000, count: 30, hours_max: 12 }, items: [] });
  assert.deepEqual(S.schedulesOf({ on: true }), { on: true, limits: { title: 20, prompt: 2000, count: 30, hours_max: 12 }, items: [] }); // limits 没推用默认
  const d = S.schedulesOf({
    on: true,
    limits: { title: 20, prompt: 2000, count: 5, hours_max: 12 },
    targets: [{ key: 'butler', label: '管家' }, { key: TOPIC, label: 'T12 看 CI' }, { key: 'nope', label: 'x' }, 3],
    items: [
      { id: 'ab12cd34', title: '晨会前看 CI', prompt: '看 CI', target: { key: 'butler', label: '管家', gone: false }, rule: { every: 'workday', at: '09:00', days: [], hours: 0 },
        rule_text: '工作日 09:00', enabled: true, next_at: 1764464400, running: true, created_at: 1, updated_at: 2, created_by: 'web',
        runs: [{ at: 1764378000, fired_at: 1764378003, state: 'done', why: '', late: false, missed: 0, topic_key: 'b'.repeat(32) },
          { at: 1764291600, state: 'exploded' }, { at: 1764205200, fired_at: null, state: 'skipped', why: '上一次还没跑完', topic_key: 'not hex' }] },
      { id: 'ab12cd35', title: '停着的', prompt: 'x', target: { key: TOPIC, label: 'T12 看 CI', gone: true }, rule: { every: 'week', at: '18:30', days: [5, 1] },
        enabled: false, paused_why: '交给的话题不在了', next_at: 1764464400, runs: 'many' },
      { id: 'ab12cd36', title: '坏规则', prompt: 'x', target: { key: 'butler', label: '管家' }, rule: { every: 'month' }, rule_text: '每月 1 日', enabled: true },
      { id: 'BAD', target: { key: 'butler' } },
      { id: 'ab12cd37', target: { key: '../etc' } },
    ],
  });
  assert.equal(d.on, true);
  assert.equal(d.limits.count, 5);
  assert.equal('targets' in d, false); // 旧约定的 targets 不认：“交给谁”页面从快照拼
  assert.deepEqual(d.items.map((x) => x.id), ['ab12cd34', 'ab12cd35', 'ab12cd36']);
  const [a, b, c] = d.items;
  assert.equal(a.running, true);
  assert.deepEqual(a.runs.map((r) => r.state), ['done', 'skipped']); // 不认识的结果不画
  assert.equal(a.runs[1].topic_key, ''); // 不像话题 id 的不留
  assert.equal(a.runs[1].fired_at, null);
  assert.equal(b.next_at, null); // 停着：没有下一次
  assert.equal(b.target.gone, true);
  assert.deepEqual(b.rule.days, [1, 5]);
  assert.equal(b.rule_text, '每周一、五 18:30'); // Covey 没给就自己写
  assert.deepEqual(b.runs, []);
  assert.equal(c.rule, null); // 形状不对：照写 Covey 的字，编辑从默认规则起
  assert.equal(c.rule_text, '每月 1 日');
});

test('发件 schedule_save：新建四项都要、改一条至少一项；不带话题和专项；给回去的是理过的', () => {
  const good = { title: ' 晨会前看 CI ', prompt: ' 看一遍 CI ', target: 'butler', rule: { every: 'workday', at: '9:00' } };
  assert.deepEqual(S.scheduleSaveShape(good, '', ''), { payload: { title: '晨会前看 CI', prompt: '看一遍 CI', target: 'butler', rule: { every: 'workday', at: '09:00', days: [], hours: 0 } } });
  assert.deepEqual(S.scheduleSaveShape({ ...good, target: TOPIC, enabled: false }, '', '').payload.enabled, false);
  assert.match(S.scheduleSaveShape(good, 't1', '').error, /不带 topic_key/u);
  assert.match(S.scheduleSaveShape(good, '', 'p1').error, /不带 topic_key/u);
  for (const k of ['title', 'prompt', 'target', 'rule']) {
    const less = { ...good };
    delete less[k];
    assert.match(S.scheduleSaveShape(less, '', '').error, new RegExp(`新建周期任务要 ${k}`, 'u'), k);
  }
  assert.match(S.scheduleSaveShape({ ...good, title: '   ' }, '', '').error, /标题不能是空的/u);
  assert.match(S.scheduleSaveShape({ ...good, title: '一'.repeat(21) }, '', '').error, /标题最多 20 字/u);
  assert.equal('payload' in S.scheduleSaveShape({ ...good, title: '😀'.repeat(20) }, '', ''), true); // 按字数，不按 UTF-16 长度
  assert.match(S.scheduleSaveShape({ ...good, prompt: '字'.repeat(2001) }, '', '').error, /最多 2000 字/u);
  assert.match(S.scheduleSaveShape({ ...good, prompt: 5 }, '', '').error, /要是文字/u);
  assert.match(S.scheduleSaveShape({ ...good, target: 'T12' }, '', '').error, /管家或一个话题/u);
  assert.match(S.scheduleSaveShape({ ...good, rule: { every: 'week', at: '09:00', days: [] } }, '', '').error, /星期几/u);
  assert.match(S.scheduleSaveShape({ ...good, enabled: 'yes' }, '', '').error, /布尔/u);
  assert.match(S.scheduleSaveShape({ ...good, owner: 'x' }, '', '').error, /不认识 owner/u);
  // 改一条
  assert.deepEqual(S.scheduleSaveShape({ id: 'ab12cd34', enabled: false }, '', ''), { payload: { id: 'ab12cd34', enabled: false } });
  assert.deepEqual(S.scheduleSaveShape({ id: 'ab12cd34', title: '新标题' }, '', ''), { payload: { id: 'ab12cd34', title: '新标题' } });
  assert.match(S.scheduleSaveShape({ id: 'ab12cd34' }, '', '').error, /改哪一项/u);
  assert.match(S.scheduleSaveShape({ id: 'AB12CD34', enabled: true }, '', '').error, /id 不合法/u);
  assert.match(S.scheduleSaveShape({ id: 'ab12cd3', enabled: true }, '', '').error, /id 不合法/u);
});

test('发件 schedule_remove：只有 id', () => {
  assert.deepEqual(S.scheduleRemoveShape({ id: 'ab12cd34' }, '', ''), { ok: true });
  assert.match(S.scheduleRemoveShape({ id: 'ab12cd34' }, TOPIC, '').error, /不带 topic_key/u);
  assert.match(S.scheduleRemoveShape({}, '', '').error, /要周期任务的 id/u);
  assert.match(S.scheduleRemoveShape({ id: '../x' }, '', '').error, /要周期任务的 id/u);
  assert.match(S.scheduleRemoveShape({ id: 'ab12cd34', all: true }, '', '').error, /只有 id/u);
});

test('页面：表单提示写背景、有实时预览；侧栏在看板和记忆之间；路由在', () => {
  const page = read('SchedulesPage.tsx');
  assert.equal(P.PROMPT_HINT, '到点时看不到现在的对话，把背景写进去：为什么做、看哪里、做完怎么交给你。');
  assert.match(page, /\{PROMPT_HINT\}/u);
  assert.match(page, /data-testid="schedule-preview"/u);
  assert.match(page, /removeAsk\(item\)/u); // 删除先问一句
  const shell = read('Shell.tsx');
  const board = shell.indexOf('<span className="t">看板</span>');
  const sched = shell.indexOf('<span className="t">周期任务</span>');
  const memory = shell.indexOf('<span className="t">记忆</span>');
  assert.ok(board > 0 && sched > board && memory > sched, '侧栏：看板 → 周期任务 → 记忆');
  assert.match(shell, /<CalendarClock className="ic" \/>/u); // 线条图标，同看板、记忆
  const app = readFileSync(join(CV, '..', 'app.tsx'), 'utf8');
  assert.match(app, /<Route path="schedules" element=\{<SchedulesPage \/>\} \/>/u);
});
