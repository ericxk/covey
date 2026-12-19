// 托管模式 v2（独立时段、三档程度、临时窗、全部暂停与旧版兼容）前端单测：服务端字段透传、状态推导与到期回落、
// 11 个 v101 操作载荷校验、24 小时三轨时间轴、时段表单与重叠提示、看板胶囊文案、问题卡与命名时段轮次展示、源码接线与样式守卫。
// 跑：npm run test:autonomy
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(HERE, '..');
const SRC = resolve(WEB, 'client', 'src');
const readSrc = (...parts) => readFileSync(resolve(SRC, ...parts), 'utf8');

const row = (key, kind, label, current, text, options = [], when = '') => ({
  key,
  kind,
  label,
  current,
  text,
  options,
  editable: true,
  ...(when ? { when } : {}),
});

const makeAutonomyConfig = (overrides = {}) => {
  const autonomy = {
    mode: 'manual',
    words: '严格手动',
    busy_until: null,
    busy_return_mode: null,
    night_minutes: 10,
    busy_wait_minutes: 10,
    max_per_topic: 2,
    window: '22:00-09:00',
    rows: [
      row('autonomy', 'bridge_main_autonomy_mode', '托管模式', 'manual', '严格手动（默认）', [
        { value: 'manual', text: '严格手动（默认）' },
        { value: 'night', text: '夜间托管' },
        { value: 'busy_2h', text: '忙碌 2 小时' },
        { value: 'busy_4h', text: '忙碌 4 小时' },
        { value: 'busy_today', text: '忙碌到今天结束' },
      ], '之后新发的问题卡照新模式；回到严格手动立即生效，忙碌托管到点自动回到开启前的模式'),
      row('busy_wait', 'bridge_main_busy_wait', '忙碌托管等待', '10', '10 分钟没人回就按推荐项继续（默认）', [
        { value: '5', text: '5 分钟没人回就按推荐项继续' },
        { value: '10', text: '10 分钟没人回就按推荐项继续（默认）' },
        { value: '15', text: '15 分钟没人回就按推荐项继续' },
        { value: '20', text: '20 分钟没人回就按推荐项继续' },
      ], '之后新发的问题卡生效'),
      row('auto_cap', 'bridge_main_auto_max_per_topic', '单话题上限', '2', '每个话题每段最多 2 次（默认）', [
        { value: '1', text: '每个话题每段最多 1 次' },
        { value: '2', text: '每个话题每段最多 2 次（默认）' },
        { value: '3', text: '每个话题每段最多 3 次' },
      ], '之后新发的问题卡生效'),
    ],
    ...(overrides.autonomy ?? {}),
  };
  return {
    summary: '',
    locked: '',
    more: [],
    more_note: '',
    topic: { title: '新话题', note: '', rows: [] },
    reminders: overrides.reminders ?? [
      row('digest_times', 'bridge_main_digest_times', '早晚汇总', '09:30,21:30', '早晚 09:30、21:30（默认）'),
      row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', '22:00-09:00', '22:00–09:00'),
    ],
    night_auto_advance: overrides.night_auto_advance ?? {
      ...row('night_auto_advance', 'bridge_main_night_auto_advance', '夜间自动推进', 'off', '关闭（默认）', [
        { value: 'off', text: '关闭（默认）' },
        { value: '5', text: '5 分钟没人回就按推荐项继续' },
        { value: '10', text: '10 分钟没人回就按推荐项继续' },
        { value: '20', text: '20 分钟没人回就按推荐项继续' },
        { value: '30', text: '30 分钟没人回就按推荐项继续' },
      ]),
      minutes: 0,
      window: autonomy.window,
    },
    autonomy: overrides.omitAutonomy ? undefined : autonomy,
  };
};

test('服务端 questionView 透传 auto_advance_mode 与 closed_by，非法或缺失值安全省略', async () => {
  const S = await import(resolve(WEB, 'server/modules/workbench/workbench.snapshot.ts'));
  const baseRow = {
    key: 'tok-auto-1',
    topic_key: 't1',
    turn_key: 't1:2',
    state: 'open',
    ver: 2,
    data: {
      questions: [{ id: 'q1', question: '选哪种格式？', options: [{ label: 'CSV（推荐）' }, { label: 'JSON' }] }],
      auto_advance_at: 1797055500,
      auto_advance_hint: '忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续',
      auto_advance_holdable: true,
      auto_advance_mode: 'busy',
    },
  };
  const busyView = S.questionView(baseRow);
  assert.equal(busyView.auto_advance_mode, 'busy');
  assert.equal(busyView.auto_advance_at, 1797055500);

  const nightView = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_advance_mode: 'night' } });
  assert.equal(nightView.auto_advance_mode, 'night');

  const bogusView = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_advance_mode: 'unknown' } });
  assert.equal(bogusView.auto_advance_mode, undefined);

  const settledView = S.questionView({
    ...baseRow,
    state: 'answered',
    data: { ...baseRow.data, closed_by: 'night_auto', answer: 'CSV（推荐）', closed_at: 1797055500 },
  });
  assert.equal(settledView.closed_by, 'night_auto');
});

test('resolveAutonomyState：正确推导严格手动、夜间托管、忙碌托管剩余与到点本地自动回落，兼容旧后端', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  // 2026-12-12 14:00:00 +08:00
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 默认严格手动
  const manual = A.resolveAutonomyState(makeAutonomyConfig(), DAY);
  assert.equal(manual.supported, true);
  assert.equal(manual.mode, 'manual');
  assert.equal(manual.modeLabel, '严格手动');
  assert.equal(manual.busyUntil, null);
  assert.equal(manual.quietHoursOff, false);
  assert.equal(manual.busyWaitMinutes, 10);
  assert.equal(manual.maxPerTopic, 2);
  assert.equal(manual.modeRow?.kind, 'bridge_main_autonomy_mode');
  assert.equal(manual.busyWaitRow?.kind, 'bridge_main_busy_wait');
  assert.equal(manual.capRow?.kind, 'bridge_main_auto_max_per_topic');

  // 2. 夜间托管 + 未开夜间免打扰
  const nightOff = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'night', words: '夜间托管', window: '' },
      reminders: [row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', 'off', '关闭')],
    }),
    DAY,
  );
  assert.equal(nightOff.mode, 'night');
  assert.equal(nightOff.modeLabel, '夜间托管');
  assert.equal(nightOff.quietHoursOff, true);

  // 3. 忙碌托管中（2 小时，到 16:00 回到夜间托管）
  const busyUntil = DAY + 2 * 3600;
  const busy = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: {
        mode: 'busy',
        words: '忙碌托管中，到 16:00 回到夜间托管',
        busy_until: busyUntil,
        busy_return_mode: 'night',
        busy_wait_minutes: 5,
        max_per_topic: 3,
      },
    }),
    DAY + 120, // 14:02 -> 剩 1 小时 58 分
  );
  assert.equal(busy.mode, 'busy');
  assert.equal(busy.busyUntilClock, '16:00');
  assert.equal(busy.busyLeftText, '1 小时 58 分');
  assert.equal(busy.returnMode, 'night');
  assert.equal(busy.returnModeLabel, '夜间托管');
  assert.equal(busy.busyWaitMinutes, 5);
  assert.equal(busy.maxPerTopic, 3);

  // 4. 忙碌托管到今天结束（次日 00:00）
  const midnight = Date.parse('2026-12-13T00:00:00+08:00') / 1000;
  const busyToday = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 00:00 回到严格手动', busy_until: midnight, busy_return_mode: 'manual' },
    }),
    DAY,
  );
  assert.equal(busyToday.mode, 'busy');
  assert.equal(busyToday.busyUntilClock, '次日 00:00');
  assert.equal(busyToday.returnModeLabel, '严格手动');

  // 5. 本地时钟越过 busy_until 时即时回落，不显示 0 分钟或负倒计时
  const expired = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 16:00 回到夜间托管', busy_until: busyUntil, busy_return_mode: 'night' },
    }),
    busyUntil + 10,
  );
  assert.equal(expired.mode, 'night');
  assert.equal(expired.busyUntil, null);
  assert.equal(expired.busyLeftText, '');

  // 6. 旧后端无 config.autonomy，仅推 night_auto_advance
  const legacyNight = A.resolveAutonomyState(
    makeAutonomyConfig({
      omitAutonomy: true,
      night_auto_advance: {
        ...row('night_auto_advance', 'bridge_main_night_auto_advance', '夜间自动推进', '20', '20 分钟没人回就按推荐项继续'),
        minutes: 20,
        window: '22:00-09:00',
      },
    }),
    DAY,
  );
  assert.equal(legacyNight.supported, false);
  assert.equal(legacyNight.mode, 'night');
  assert.equal(legacyNight.nightMinutes, 20);

  // 7. 缺省配置不崩
  const empty = A.resolveAutonomyState(undefined, DAY);
  assert.equal(empty.supported, false);
  assert.equal(empty.mode, 'manual');
});

test('autonomyCapsuleSummary：电脑与手机胶囊文案清晰区分三档与忙碌剩余/到期时刻', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;
  const busy = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', words: '忙碌托管中，到 16:00 回到严格手动', busy_until: DAY + 7200, busy_return_mode: 'manual' },
    }),
    DAY + 1800, // 剩 1 小时 30 分
  );
  const desk = A.autonomyCapsuleSummary(busy, false);
  assert.equal(desk.tone, 'busy');
  assert.equal(desk.label, '忙碌托管');
  assert.match(desk.detail, /剩 1 小时 30 分/u);
  assert.match(desk.aria, /16:00/u);
  assert.match(desk.aria, /严格手动/u);

  const mob = A.autonomyCapsuleSummary(busy, true);
  assert.equal(mob.tone, 'busy');
  assert.equal(mob.label, '忙碌');
  assert.equal(mob.detail, '至 16:00');
});

test('questionAutoAdvance：准确区分忙碌托管与夜间托管倒计时、提醒边界、暂停态、已到点与已自动推进结算', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 忙碌托管倒计时
  const busyQ = {
    token: 'q-busy',
    topic_key: 't1',
    turn_key: 't1:1',
    state: 'open',
    answer: null,
    questions: [{ id: '1', question: '选格式？', options: [{ label: 'CSV（推荐）' }] }],
    auto_advance_at: DAY + 300, // 14:05
    auto_advance_mode: 'busy',
    auto_advance_hint: '忙碌托管中（到 16:00）：14:05 前没人回，就按推荐项继续',
    auto_advance_holdable: true,
  };
  const busyInfo = A.questionAutoAdvance(busyQ, DAY, false);
  assert.equal(busyInfo?.kind, 'countdown');
  assert.equal(busyInfo?.mode, 'busy');
  assert.equal(busyInfo?.modeLabel, '忙碌托管');
  assert.equal(busyInfo?.clock, '14:05');
  assert.equal(busyInfo?.remainingText, '5 分钟');
  assert.equal(busyInfo?.due, false);
  assert.match(busyInfo?.text ?? '', /忙碌托管/u);
  assert.match(busyInfo?.boundary ?? '', /不算你本人|不写进长期决定/u);

  // 2. 倒计时不足 1 分钟与已到点
  const soon = A.questionAutoAdvance(busyQ, DAY + 265, false);
  assert.equal(soon?.remainingText, '不足 1 分钟');
  assert.equal(soon?.due, false);

  const due = A.questionAutoAdvance(busyQ, DAY + 305, false);
  assert.equal(due?.due, true);
  assert.match(due?.remainingText ?? '', /即将自动推进/u);
  assert.match(due?.text ?? '', /忙碌托管.*14:05/u);

  // 3. 点「先等我」暂停态按档区分
  const heldBusy = A.questionAutoAdvance(busyQ, DAY, true);
  assert.equal(heldBusy?.kind, 'paused');
  assert.match(heldBusy?.text ?? '', /已暂停.*忙碌托管/u);

  // 4. 夜间托管 + 旧后端缺省 auto_advance_mode 与 auto_advance_hint
  const NIGHT = Date.parse('2026-12-12T03:10:00+08:00') / 1000;
  const legacyNightQ = {
    token: 'q-night',
    topic_key: 't2',
    turn_key: 't2:1',
    state: 'open',
    answer: null,
    questions: [{ id: '1', question: '继续？', options: [{ label: '继续（推荐）' }] }],
    auto_advance_at: NIGHT + 600, // 03:20
    auto_advance_holdable: true,
  };
  const nightInfo = A.questionAutoAdvance(legacyNightQ, NIGHT, false);
  assert.equal(nightInfo?.kind, 'countdown');
  assert.equal(nightInfo?.mode, 'night');
  assert.equal(nightInfo?.modeLabel, '夜间托管');
  assert.equal(nightInfo?.clock, '03:20');
  assert.equal(nightInfo?.remainingText, '10 分钟');
  assert.match(nightInfo?.text ?? '', /夜间自动推进：03:20 前没人回，就按推荐项继续/u);
  assert.match(nightInfo?.boundary ?? '', /免打扰时段/u);

  // 5. 旧后端缺省 auto_advance_mode 但 hint 含“忙碌托管”时仍识别为 busy
  const inferredBusy = A.questionAutoAdvance(
    { ...busyQ, auto_advance_mode: undefined },
    DAY,
    false,
  );
  assert.equal(inferredBusy?.mode, 'busy');

  // 6. 已自动推进结算态（区分忙碌与夜间，并兼容缺省字段）
  const settledBusy = {
    ...busyQ,
    state: 'answered',
    closed_by: 'night_auto',
    closed_at: DAY + 300,
    answer: 'CSV（推荐）',
  };
  assert.equal(A.isAutoSettledQuestion(settledBusy), true);
  const sBusy = A.autoSettledSummary(settledBusy);
  assert.equal(sBusy.mode, 'busy');
  assert.equal(sBusy.title, '忙碌托管已自动推进');
  assert.equal(sBusy.answerText, 'CSV（推荐）');
  assert.match(sBusy.boundary, /不算.*授权|不写进长期决定/u);

  const settledNightLegacy = {
    ...legacyNightQ,
    state: 'answered',
    closed_by: 'night_auto',
    closed_at: NIGHT + 600,
    answer: '继续（推荐）',
  };
  assert.equal(A.isAutoSettledQuestion(settledNightLegacy), true);
  const sNight = A.autoSettledSummary(settledNightLegacy);
  assert.equal(sNight.mode, 'night');
  assert.equal(sNight.title, '夜间已自动推进');

  assert.equal(A.isAutoSettledQuestion({ ...legacyNightQ, state: 'answered', closed_by: 'owner' }), false);
  assert.equal(A.isAutoSettledQuestion({ ...legacyNightQ, state: 'answered' }), false);
});

test('topicText.saidLabel 区分忙碌托管自动推进与夜间自动推进，兼容无 body 的旧轮次', async () => {
  const T = await import(resolve(SRC, 'cv/topicText.ts'));
  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（忙碌托管自动推进：用户 10 分钟没回，Bridge 按推荐项替用户选的。）' }, true),
    '忙碌托管自动推进',
  );
  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（夜间自动推进：用户 10 分钟没回。）' }, true),
    '夜间自动推进',
  );
  assert.equal(T.saidLabel({ by: 'auto', body: '' }, true), '夜间自动推进');
});

test('resolveAutonomyState 与新纯函数：覆盖倒计时 HH:MM:SS、进度条、近期托管记录、超时轻提醒、自定义分钟校验与免打扰恢复', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-12T14:00:00+08:00') / 1000;

  // 1. 等宽倒计时与进度条
  assert.equal(A.formatClockHms(3661), '01:01:01');
  assert.equal(A.formatClockHms(0), '00:00:00');
  assert.equal(A.formatClockHms(-5), '00:00:00');
  assert.equal(A.busyProgressPercent(3600, 7200), 50);
  assert.equal(A.busyProgressPercent(60, 7200), 4, '极少剩余时保底 4% 细条可见');
  assert.equal(A.busyProgressPercent(0, 7200), 0);

  // 2. 近期自动推进相对时间与托管记录摘要（含 0 条、有在做、超 20 条显式截断标记）
  assert.equal(A.formatRelativeRecent(DAY - 20, DAY), '刚刚');
  assert.equal(A.formatRelativeRecent(DAY - 14 * 60, DAY), '14 分钟前');
  assert.equal(A.formatRelativeRecent(DAY - 2 * 3600, DAY), '2 小时前');
  assert.equal(A.formatRelativeRecent(Date.parse('2026-12-11T01:18:00+08:00') / 1000, DAY), '昨天 01:18');

  const emptySum = A.recentSummary([], 0, DAY, true);
  assert.equal(emptySum.empty, true);
  assert.equal(emptySum.title, '近 7 天没有自动推进记录');
  const unsupportedSum = A.recentSummary([], 0, DAY, false);
  assert.equal(unsupportedSum.empty, true);
  assert.equal(unsupportedSum.title, '近期自动推进记录暂时看不到');

  const sampleRecent = [
    {
      token: 'tok-1',
      topic_key: 't-1842',
      topic_number: 1842,
      title: '样式与静态门禁收尾检查',
      pick: '先跑受影响单测再收口（推荐）',
      mode: 'busy',
      at: DAY - 14 * 60,
      state: 'running',
      state_label: '在做',
      can_stop: true,
      can_override: true,
    },
    {
      token: 'tok-2',
      topic_key: 't-1839',
      topic_number: 1839,
      title: '前端构建缓存路径清理确认',
      pick: '保留默认缓存目录（推荐）',
      mode: 'night',
      at: DAY - 3 * 3600,
      state: 'done',
      state_label: '已做完',
      can_stop: false,
      can_override: true,
    },
  ];
  const fullSum = A.recentSummary(sampleRecent, 25, DAY);
  assert.equal(fullSum.empty, false);
  assert.equal(fullSum.title, '近 7 天自动推进 25 条');
  assert.equal(fullSum.sub, '最近 14 分钟前 · 1 条在做');
  assert.equal(fullSum.truncated, true);

  // 3. resolveAutonomyState 透传 wait_remind / recent / recent_total / quietRow / digestRow / nightOn / busyClockHms
  const rich = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: {
        mode: 'busy',
        words: '忙碌托管中，到 16:00 回到夜间托管',
        busy_until: DAY + 101 * 60 + 52,
        busy_return_mode: 'night',
        wait_remind: {
          ...row('wait_remind', 'bridge_main_wait_remind', '超时提醒', '30', '等你超过 30 分钟就提醒一次', [
            { value: 'off', text: '关闭（默认）' },
            { value: '30', text: '等你超过 30 分钟就提醒一次' },
            { value: '60', text: '等你超过 1 小时就提醒一次' },
            { value: '120', text: '等你超过 2 小时就提醒一次' },
          ]),
          minutes: 30,
        },
        recent: sampleRecent,
        recent_total: 25,
      },
    }),
    DAY,
  );
  assert.equal(rich.nightOn, true, '忙碌托管到期回落夜间托管时，夜间自动推进开关应保持开启');
  assert.equal(rich.busyClockHms, '01:41:52');
  assert.equal(rich.busyExtendCapped, false);
  assert.equal(rich.extendSupported, true);
  assert.equal(rich.waitRemindMinutes, 30);
  assert.equal(rich.waitRemindRow?.kind, 'bridge_main_wait_remind');
  assert.equal(rich.recentSupported, true);
  assert.equal(rich.recent.length, 2);
  assert.equal(rich.recentTotal, 25);
  assert.equal(rich.quietRow?.key, 'quiet_hours');
  assert.equal(rich.digestRow?.key, 'digest_times');

  // 3b. 12 小时延长上限（N1）与无 wait_remind/recent 的中间后端（N6）
  const capped = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', busy_until: DAY + 12 * 3600 + 60, busy_return_mode: 'manual', recent: [] },
    }),
    DAY,
  );
  assert.equal(capped.busyExtendCapped, true, '剩余 >= 12 小时应标为已达延长上限');
  assert.equal(capped.extendSupported, true);

  const midBackend = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', busy_until: DAY + 3600, busy_return_mode: 'manual' },
    }),
    DAY,
  );
  assert.equal(midBackend.extendSupported, false, '无 wait_remind 与 recent 的中间版本不显示 +1 小时延长');

  // 4. 折叠头摘要（含旧后端不写不支持的忙碌等待/上限 N3）、自定义分钟校验、免打扰一键恢复与新操作 payload
  assert.equal(A.advancedParamsSummary(rich), '忙碌等 10 分 · 上限 2 次 · 汇总 09:30 / 21:30 · 超时提醒 30 分');
  const legacyState = A.resolveAutonomyState(makeAutonomyConfig({ omitAutonomy: true }), DAY);
  assert.equal(A.advancedParamsSummary(legacyState), '汇总 09:30 / 21:30', '旧后端摘要不应虚写忙碌等待和单话题上限');
  assert.equal(A.validateWaitMinutes('15', 1, 120).value, 15);
  assert.notEqual(A.validateWaitMinutes('0', 1, 120).error, '');
  assert.notEqual(A.validateWaitMinutes('121', 1, 120).error, '');
  assert.notEqual(A.validateWaitMinutes('14', 15, 480).error, '');
  assert.equal(A.validateWaitMinutes('480', 15, 480).value, 480);
  assert.deepEqual(A.quietRecoveryChoice('09:30,23:30'), { option: '', buttonLabel: '恢复 23:30–09:30' });
  assert.deepEqual(A.quietRecoveryChoice('off'), { option: '22:00-09:00', buttonLabel: '恢复 22:00–09:00' });

  assert.deepEqual(A.autonomySwitchPayload('busy_extend_1h', rich), {
    what: 'row',
    kind: 'bridge_main_autonomy_mode',
    option: 'busy_extend_1h',
  });
  assert.deepEqual(A.nightAutoTogglePayload(true, 20), {
    what: 'row',
    kind: 'bridge_main_night_auto_advance',
    option: '20',
  });
  assert.deepEqual(A.nightAutoTogglePayload(false, 20), {
    what: 'row',
    kind: 'bridge_main_night_auto_advance',
    option: 'off',
  });
  assert.deepEqual(A.waitRemindPayload('60'), {
    what: 'row',
    kind: 'bridge_main_wait_remind',
    option: '60',
  });
  assert.deepEqual(A.autoControlPayload('tok-1', 'stop'), { token: 'tok-1', stop_auto: true });
  assert.deepEqual(A.autoControlPayload('tok-1', 'override'), { token: 'tok-1', override_auto: true });
});

const makeV2Payload = (overrides = {}) => ({
  version: 2,
  paused_until: 0,
  default_level: 'standard',
  scope: { default_mode: 'all_except', retroactive_stamp: true },
  schedules: [
    { id: 'night', label: '夜间', enabled: true, days: [1, 2, 3, 4, 5, 6, 7], start: '22:00', end: '09:00', level: null, wait_minutes: null },
    { id: 'lunch', label: '午休', enabled: true, days: [1, 2, 3, 4, 5], start: '12:00', end: '13:30', level: 'light', wait_minutes: 15 },
  ],
  temp_window: null,
  levels: {
    light: { wait_minutes: 15, max_per_topic: 1, allow_multi_q: false, allow_blocked: false },
    standard: { wait_minutes: 10, max_per_topic: 3, allow_multi_q: true, allow_blocked: false },
    trust: { wait_minutes: 5, max_per_topic: 5, max_hours: 4, allow_multi_q: true, allow_blocked: true },
  },
  materialized: true,
  paused: false,
  now: { on: false, why: '现在不在托管时段里', next_start: null },
  overlaps: [],
  limits: {
    light: { wait_minutes: [5, 60], max_per_topic: [1, 1] },
    standard: { wait_minutes: [1, 120], max_per_topic: [1, 5] },
    trust: { wait_minutes: [1, 60], max_per_topic: [3, 10], max_hours: [2, 8] },
  },
  schedules_max: 8,
  ...overrides,
});

test('托管 v2 状态推导：覆盖全部暂停、临时窗优先与 12h 上限、命名周期时段、allowlist 拦窗、next_start 与旧后端回退', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  // 2026-12-14 周一 12:30 +08:00
  const MON = Date.parse('2026-12-14T12:30:00+08:00') / 1000;

  // 1. 命名周期时段生效中
  const schedState = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      now: {
        on: true, source: 'schedule', label: '午休', level: 'light',
        wait_minutes: 15, max_per_topic: 1, until: MON + 3600, max_hours: 0,
        allow_multi_q: false, allow_blocked: false,
      },
    }),
  }, MON);
  assert.equal(schedState.v2Supported, true);
  assert.equal(schedState.v2?.heroKind, 'schedule');
  assert.equal(schedState.v2?.nowLabel, '午休');
  assert.equal(schedState.v2?.nowLevel, 'light');
  assert.equal(schedState.v2?.nowWaitMinutes, 15);
  assert.equal(schedState.v2?.nowUntilClock, '13:30');

  const schedCap = A.autonomyCapsuleSummary(schedState, false);
  assert.equal(schedCap.tone, 'night');
  assert.equal(schedCap.label, '午休');
  assert.equal(schedCap.levelTag, '轻度');
  assert.equal(schedCap.detail, '至 13:30');

  // 2. 临时窗（信任档 + 自定义名 + 12h 延长上限）
  const tempState = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      temp_window: { since: MON - 600, until: MON + 12 * 3600 + 30, level: 'trust', label: '代码评审', wait_minutes: null },
    }),
  }, MON);
  assert.equal(tempState.v2?.heroKind, 'temp');
  assert.equal(tempState.v2?.tempActive, true);
  assert.equal(tempState.v2?.tempLevel, 'trust');
  assert.equal(tempState.v2?.tempWaitMinutes, 5);
  assert.equal(tempState.v2?.tempExtendCapped, true);
  assert.equal(tempState.v2?.nowMaxHours, 4);

  const tempCap = A.autonomyCapsuleSummary(tempState, false);
  assert.equal(tempCap.tone, 'busy');
  assert.equal(tempCap.label, '代码评审');
  assert.equal(tempCap.levelTag, '信任');

  // 3. 全部暂停（手动恢复 -1 与定时暂停）压过临时窗与周期时段
  const pausedInf = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      paused: true,
      paused_until: -1,
      temp_window: { since: MON - 600, until: MON + 3600, level: 'standard', label: '开会', wait_minutes: null },
    }),
  }, MON);
  assert.equal(pausedInf.v2?.paused, true);
  assert.equal(pausedInf.v2?.pausedIndefinite, true);
  assert.equal(pausedInf.v2?.heroKind, 'paused');
  const pausedCap = A.autonomyCapsuleSummary(pausedInf, false);
  assert.equal(pausedCap.tone, 'paused');
  assert.equal(pausedCap.label, '托管已暂停');
  assert.equal(pausedCap.detail, '手动恢复');
  assert.equal(A.autonomyCapsuleSummary(pausedInf, true).label, '已暂停');

  const pausedTimed = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({ paused: true, paused_until: MON + 3600 }),
  }, MON);
  assert.equal(pausedTimed.v2?.pausedIndefinite, false);
  assert.equal(pausedTimed.v2?.pausedUntilClock, '13:30');

  // 4. allowlist 一期未选清单时提示暂不触发
  const allowState = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({ scope: { default_mode: 'allowlist', retroactive_stamp: false } }),
  }, MON);
  assert.equal(allowState.v2?.heroKind, 'allowlist');
  assert.equal(allowState.v2?.retroactiveStamp, false);
  assert.equal(A.autonomyCapsuleSummary(allowState, false).label, '只托勾选');

  // 5. 待命态带 next_start 格式化（今天 / 明天 / 跨天周几）
  const standby = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      now: { on: false, why: '现在不在托管时段里', next_start: Date.parse('2026-12-14T22:00:00+08:00') / 1000 },
    }),
  }, MON);
  assert.equal(standby.v2?.heroKind, 'standby');
  assert.equal(standby.v2?.nextStartText, '22:00');
  assert.equal(A.formatNextStart(Date.parse('2026-12-15T09:00:00+08:00') / 1000, MON), '明天 09:00');
  assert.equal(A.formatNextStart(Date.parse('2026-12-17T12:00:00+08:00') / 1000, MON), '周四 12:00');

  // 6. 旧后端不含 autonomy_v2 时平滑回退
  const legacy = A.resolveAutonomyState(makeAutonomyConfig(), MON);
  assert.equal(legacy.v2Supported, false);
  assert.equal(legacy.v2, null);
});

test('托管 v2 全部 11 个操作载荷构造与 v101 checkOutbox 严密对齐', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const C = await import(resolve(WEB, 'server/modules/workbench/workbench.outbox-check.ts'));
  const payloads = [
    A.autonomyPausePayload('1h'),
    A.autonomyPausePayload('until_resumed'),
    A.autonomyPausePayload('tomorrow'),
    A.autonomyResumePayload(),
    A.autonomyTempStartPayload({ span: '2h', level: null, label: '开会' }),
    A.autonomyTempStartPayload({ span: 90, level: 'trust', label: '发版值守', confirm: true }),
    A.autonomyTempExtendPayload(),
    A.autonomyTempEndPayload(),
    A.autonomyTempLevelPayload('light'),
    A.autonomyTempLevelPayload('trust', true),
    A.autonomyDefaultLevelPayload('light'),
    A.autonomyLevelRulePayload('standard', { wait_minutes: 15, max_per_topic: 4, allow_multi_q: true }),
    A.autonomyLevelRulePayload('trust', { max_hours: 6, allow_blocked: true }),
    A.autonomyScopePayload({ default_mode: 'all_except', retroactive_stamp: false }),
    A.autonomyScheduleSavePayload({
      id: 'lunch', label: '午休', enabled: true, days: [1, 2, 3, 4, 5], start: '12:00', end: '13:30', level: 'light', wait_minutes: 15,
    }),
    A.autonomyScheduleRemovePayload('lunch'),
  ];
  for (const p of payloads) {
    assert.equal(p.what, 'autonomy');
    assert.doesNotThrow(() => C.checkOutbox('settings', p, {}), `checkOutbox 拒绝了载荷: ${JSON.stringify(p)}`);
  }
  assert.equal(A.autonomyTempStartPayload({ span: '2h', level: 'trust', confirm: true }).confirm, true);
  assert.equal('confirm' in A.autonomyTempStartPayload({ span: '2h', level: 'standard' }), false);
});

test('24 小时三轨时间轴、独立免打扰解析、重叠保守提示与周期时段表单校验', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  // 2026-12-14 周一 14:00 +08:00
  const MON = Date.parse('2026-12-14T14:00:00+08:00') / 1000;
  const v2State = A.resolveAutonomyState({
    ...makeAutonomyConfig({
      reminders: [
        row('digest_times', 'bridge_main_digest_times', '早晚汇总', '09:30,21:30', '早晚 09:30、21:30'),
        row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', '', '跟随早晚汇总（21:30–09:30）'),
      ],
    }),
    autonomy_v2: makeV2Payload({
      temp_window: { since: MON - 1800, until: MON + 5400, level: 'standard', label: '评审', wait_minutes: null },
      overlaps: [['night', 'lunch']],
    }),
  }, MON);

  assert.equal(v2State.quietSpan.on, true);
  assert.equal(v2State.quietSpan.label, '21:30–09:30');
  assert.equal(A.resolveQuietHoursSpan(row('quiet_hours', 'bridge_main_quiet_hours', '夜间免打扰', 'off', '关闭'), undefined).on, false);

  const tl = A.buildAutonomyTimeline(v2State.v2, v2State.quietSpan, MON);
  assert.equal(tl.weekdayLabel, '周一');
  assert.equal(tl.nowClock, '14:00');
  assert.equal(tl.periodic.length, 3, '跨午夜夜间时段拆为接昨日 00:00-09:00 + 今晚 22:00-24:00，加午休 12:00-13:30 共 3 段');
  assert.equal(tl.temp.length, 1);
  assert.equal(tl.temp[0].range, '13:30–15:30');
  assert.equal(tl.quiet.length, 2, '跨午夜免打扰独立成轨，分凌晨与晚间两段');

  const ovs = A.describeAutonomyOverlaps(v2State.v2.schedules, [['night', 'lunch']], 'standard');
  assert.equal(ovs.length, 1);
  assert.equal(ovs[0].saferLevelLabel, '轻度');

  // 时段表单校验：合法全天、跨午夜、缺名、非法字符、同起止、超范围等待
  const okAllDay = A.validateScheduleDraft(
    { label: '周末全天', enabled: true, days: [6, 7], start: '00:00', end: '24:00', level: 'light', wait_minutes: '20' },
    ['night', 'lunch'],
  );
  assert.equal(okAllDay.error, '');
  assert.equal(okAllDay.schedule?.end, '24:00');
  assert.match(okAllDay.schedule?.id ?? '', /^[a-z][a-z0-9_]{0,23}$/u);

  const badPunct = A.validateScheduleDraft(
    { label: '午休：测试', enabled: true, days: [1], start: '12:00', end: '13:00', level: null, wait_minutes: '' },
    [],
  );
  assert.match(badPunct.error, /冒号|括号/u);

  const badSame = A.validateScheduleDraft(
    { label: '午休', enabled: true, days: [1], start: '12:00', end: '12:00', level: null, wait_minutes: '' },
    [],
  );
  assert.match(badSame.error, /同一时刻/u);

  const badDays = A.validateScheduleDraft(
    { label: '午休', enabled: true, days: [], start: '12:00', end: '13:00', level: null, wait_minutes: '' },
    [],
  );
  assert.match(badDays.error, /至少选一天/u);
});

test('topicText.saidLabel 与问题卡 / 已结算面板支持命名周期时段与 v101 档位标签', async () => {
  const T = await import(resolve(SRC, 'cv/topicText.ts'));
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-14T12:30:00+08:00') / 1000;

  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（午休自动推进：用户 15 分钟没回，Bridge 按推荐项替用户选的。）' }, true),
    '午休自动推进',
  );
  assert.equal(
    T.saidLabel({ by: 'auto', body: '用户补充回答：\n（工作日夜间自动推进：用户 10 分钟没回。）' }, true),
    '工作日夜间自动推进',
  );
  assert.equal(
    T.saidLabel({ by: 'auto', body: '答了 1 题：开启午休自动推进：好' }, true),
    '夜间自动推进',
    '无括号前缀时不得误抽正文里的片段，直接回落夜间自动推进',
  );

  const namedQ = {
    token: 'q-lunch',
    topic_key: 't1',
    turn_key: 't1:1',
    state: 'open',
    answer: null,
    questions: [{ id: '1', question: '继续？', options: [{ label: '继续（推荐）' }] }],
    auto_advance_at: DAY + 600,
    auto_advance_mode: 'night',
    auto_advance_level: 'light',
    auto_advance_label: '午休',
    auto_advance_hint: '午休自动推进（轻度）：12:40 前没人回，就按推荐项继续',
    auto_advance_holdable: true,
  };
  const info = A.questionAutoAdvance(namedQ, DAY, false);
  assert.equal(info?.windowLabel, '午休');
  assert.equal(info?.level, 'light');
  assert.equal(info?.levelLabel, '轻度');

  const settled = A.autoSettledSummary({
    ...namedQ,
    state: 'answered',
    closed_by: 'night_auto',
    closed_at: DAY + 600,
    answer: '继续（推荐）',
  });
  assert.equal(settled.title, '午休已自动推进');
  assert.equal(settled.windowLabel, '午休');
  assert.equal(settled.level, 'light');
  assert.equal(settled.levelLabel, '轻度');
});

test('托管 v2 状态边界：只托勾选临时窗档位徽标、胶囊待命计时周期与 12 小时延长封顶余量', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const MON = Date.parse('2026-12-14T12:30:00+08:00') / 1000;

  // 1. 只托勾选（无勾选项）+ 信任档临时窗：heroKind 为 allowlist 且 allowlistEmpty 为 true，heroBadgeLevel 仍取临时窗档位「信任」
  const allowTrust = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      default_level: 'standard',
      scope: { default_mode: 'allowlist', retroactive_stamp: true },
      temp_window: { since: MON - 120, until: MON + 7080, level: 'trust', label: '忙碌托管', wait_minutes: null },
    }),
  }, MON);
  assert.equal(allowTrust.v2?.heroKind, 'allowlist');
  assert.equal(allowTrust.v2?.allowlistEmpty, true);
  assert.equal(allowTrust.v2?.tempActive, true);
  assert.equal(allowTrust.v2?.heroBadgeLevel, 'trust');
  assert.equal(allowTrust.v2?.heroBadgeLevelLabel, '信任');

  // 1b. 只托勾选但已有勾选项（v102 overrides.picked > 0 或后端 now.on === true）开临时窗：必须走正常激活态，不进空范围提醒态
  const allowPickedTemp = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      default_level: 'standard',
      scope: { default_mode: 'allowlist', retroactive_stamp: true },
      temp_window: { since: MON - 120, until: MON + 7080, level: 'standard', label: '开会 2 小时', wait_minutes: null },
      now: {
        on: true, source: 'temp', label: '开会 2 小时', level: 'standard',
        wait_minutes: 10, max_per_topic: 2, until: MON + 7080, max_hours: 0,
        allow_multi_q: true, allow_blocked: false,
      },
      overrides: { projects: [], topics: [{ id: 't1', mode: 'standard', project_id: '', updated_at: MON - 60 }], topics_total: 1, picked: 1, exempt: 0 },
    }),
  }, MON);
  assert.equal(allowPickedTemp.v2?.allowlistEmpty, false);
  assert.equal(allowPickedTemp.v2?.pickedCount, 1);
  assert.equal(allowPickedTemp.v2?.heroKind, 'temp');
  assert.equal(allowPickedTemp.v2?.nowOn, true);
  assert.equal(allowPickedTemp.mode, 'busy');
  assert.equal(A.autonomyCapsuleSummary(allowPickedTemp, false).warnQuiet, false);

  // 1c. 只托勾选且仅靠后端 now.on === true（无 overrides 字段的兼容场景）开临时窗：同样不误进空范围提醒态
  const allowNowOnTemp = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      scope: { default_mode: 'allowlist', retroactive_stamp: true },
      temp_window: { since: MON - 120, until: MON + 7080, level: 'light', label: '忙碌托管', wait_minutes: null },
      now: {
        on: true, source: 'temp', label: '忙碌托管', level: 'light',
        wait_minutes: 15, max_per_topic: 1, until: MON + 7080, max_hours: 0,
        allow_multi_q: false, allow_blocked: false,
      },
    }),
  }, MON);
  assert.equal(allowNowOnTemp.v2?.allowlistEmpty, false);
  assert.equal(allowNowOnTemp.v2?.heroKind, 'temp');
  assert.equal(allowNowOnTemp.v2?.nowOn, true);

  // 1d. 只托勾选且 overrides.picked === 0、now.on === false：明确视为空范围拦窗
  const allowExplicitEmpty = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      scope: { default_mode: 'allowlist', retroactive_stamp: true },
      temp_window: { since: MON - 120, until: MON + 7080, level: 'light', label: '开会 2 小时', wait_minutes: null },
      now: { on: false, why: '范围是只托勾选且无勾选项', next_start: null },
      overrides: { projects: [], topics: [], topics_total: 0, picked: 0, exempt: 0 },
    }),
  }, MON);
  assert.equal(allowExplicitEmpty.v2?.allowlistEmpty, true);
  assert.equal(allowExplicitEmpty.v2?.heroKind, 'allowlist');
  assert.equal(allowExplicitEmpty.v2?.nowOn, false);

  // 2. 看板胶囊计时周期：待命也必须至少 60 秒跳一次，绝不停表；活跃态 30 秒
  assert.equal(A.autonomyCapsuleTickMs(false), 60000);
  assert.equal(A.autonomyCapsuleTickMs(true), 30000);

  // 3. 「+1 小时」到 12 小时上限后留 60 秒余量：剩 43199 秒（12h - 1s）与 43140 秒（12h - 60s）均应置灰；剩 43139 秒仍可延
  const at43199 = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      temp_window: { since: MON - 600, until: MON + 43199, level: 'standard', label: '开会', wait_minutes: null },
    }),
  }, MON);
  assert.equal(at43199.v2?.tempExtendCapped, true, '剩 43199 秒距 12 小时上限不足 60 秒，应置灰');

  const at43140 = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      temp_window: { since: MON - 600, until: MON + 43140, level: 'standard', label: '开会', wait_minutes: null },
    }),
  }, MON);
  assert.equal(at43140.v2?.tempExtendCapped, true, '剩 43140 秒（11h59m）应置灰');

  const at43139 = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({
      temp_window: { since: MON - 600, until: MON + 43139, level: 'standard', label: '开会', wait_minutes: null },
    }),
  }, MON);
  assert.equal(at43139.v2?.tempExtendCapped, false, '剩 43139 秒可继续延长');

  const legacyAt43199 = A.resolveAutonomyState(
    makeAutonomyConfig({
      autonomy: { mode: 'busy', busy_until: MON + 43199, busy_return_mode: 'manual', recent: [] },
    }),
    MON,
  );
  assert.equal(legacyAt43199.busyExtendCapped, true, '旧版忙碌托管剩 43199 秒也应置灰');
});

test('设置页、看板胶囊与问题卡源码接线、样式分层与名词表守卫', () => {
  const general = readSrc('cv', 'settings', 'GeneralTab.tsx');
  const autonomyTab = readSrc('cv', 'settings', 'AutonomyTab.tsx');
  const schedulePanel = readSrc('cv', 'settings', 'AutonomySchedulePanel.tsx');
  const scopePanel = readSrc('cv', 'settings', 'AutonomyScopePanel.tsx');
  const scopeControl = readSrc('cv', 'AutonomyScopeControl.tsx');
  const ledgerDrawer = readSrc('cv', 'settings', 'AutonomyLedgerDrawer.tsx');
  const dialogs = readSrc('cv', 'settings', 'AutonomyDialogs.tsx');
  const legacyTab = readSrc('cv', 'settings', 'AutonomyLegacyTab.tsx');
  const boundaryPop = readSrc('cv', 'settings', 'AutonomyBoundaryPopover.tsx');
  const ctlActions = readSrc('cv', 'AutoControlActions.tsx');
  const settings = readSrc('cv', 'Settings.tsx');
  const settingsHome = readSrc('cv', 'SettingsHome.tsx');
  const capsule = readSrc('cv', 'AutonomyCapsule.tsx');
  const autonomyCss = readSrc('cv', 'autonomy.css');
  const autonomyTabCss = readSrc('cv', 'autonomy-tab.css');
  const board = readSrc('cv', 'Board.tsx');
  const question = readSrc('cv', 'Question.tsx');
  const topicPage = readSrc('cv', 'TopicPage.tsx');
  const topicHeadMore = readSrc('cv', 'TopicHeadMore.tsx');
  const projectPage = readSrc('cv', 'ProjectPage.tsx');
  const projectOps = readSrc('cv', 'ProjectOps.tsx');
  const tagsCss = readSrc('cv', 'tags.css');

  // 1. GeneralTab 已瘦身；AutonomyTab 承载原生通纸行列表（860px 无框套框）并保留旧后端回退
  assert.doesNotMatch(general, /resolveAutonomyState|settings-autonomy-section|digest_times|quiet_hours/u);
  assert.match(autonomyTab, /resolveAutonomyState/u);
  assert.match(autonomyTab, /AutonomyLegacyTab/u);
  assert.match(autonomyTab, /AutonomySchedulePanel/u);
  assert.match(autonomyTab, /AutonomyScopePanel/u);
  assert.match(scopePanel, /TrustConfirmDialog/u);
  assert.match(scopePanel, /project_autonomy/u);
  assert.match(scopePanel, /topic_autonomy/u);
  assert.match(scopePanel, /autonomy-scope-add-btn/u);
  assert.match(scopePanel, /autonomy-overrides-list/u);
  assert.match(scopePanel, /autonomy-scope-switch-allexcept/u);
  assert.match(scopeControl, /TrustConfirmDialog/u);
  assert.match(scopeControl, /topic-autonomy-chip/u);
  assert.match(scopeControl, /topic-mobile-autonomy-btn/u);
  assert.match(scopeControl, /project-autonomy-chip/u);
  assert.match(topicPage, /TopicAutonomyChip/u);
  assert.doesNotMatch(topicPage, /TopicAutonomyMobileTrigger/u, '手机子话题顶栏去掉冗余盾牌钮，腾出标题宽度');
  assert.match(topicPage, /mobile-topic-autonomy-tag/u, '非默认托管态在手机子话题副文展示轻标签');
  assert.match(topicPage, /topic-more-autonomy/u);
  assert.match(topicHeadMore, /TopicAutonomyInlinePanel/u);
  assert.match(projectPage, /ProjectAutonomyChip/u);
  assert.match(projectPage, /project-sheet-autonomy/u);
  assert.match(projectOps, /ProjectAutonomyInlinePanel/u);
  assert.match(autonomyTab, /TrustConfirmDialog/u);
  assert.match(autonomyTab, /TempWindowDialog/u);
  assert.match(autonomyTab, /autonomy-focus-card/u);
  assert.match(autonomyTab, /autonomy-temp-trigger/u);
  assert.match(autonomyTab, /autonomy-temp-popover/u);
  assert.match(autonomyTab, /autonomy-start-\$\{c\.option\}/u);
  assert.match(autonomyTab, /autonomy-busy-extend/u);
  assert.match(autonomyTab, /autonomy-busy-stop/u);
  assert.match(autonomyTab, /autonomy-pause-trigger/u);
  assert.match(autonomyTab, /autonomy-resume-all/u);
  assert.match(autonomyTab, /autonomy-level-panel/u);
  assert.match(autonomyTab, /autonomy-default-level-seg/u);
  assert.match(autonomyTab, /autonomy-scope-panel/u);
  assert.match(autonomyTab, /autonomy-notify-section/u);
  assert.match(autonomyTab, /autonomy-quiet-row/u);
  assert.match(autonomyTab, /autonomy-wait-remind-switch/u);
  assert.match(autonomyTab, /autonomy-retro-row/u);
  assert.match(autonomyTab, /v2\.heroBadgeLevel/u);
  // 只托勾选且无勾选项时开临时窗必须进入提醒态并带「切到全托排除」快捷钮；已有勾选项时不进提醒态
  assert.match(autonomyTab, /v2\.heroKind === 'allowlist' && v2\.allowlistEmpty && v2\.tempActive/u);
  assert.match(autonomyTab, /临时窗已开，只托勾选下暂不推进/u);
  assert.match(autonomyTab, /autonomy-hero-allowlist-warn/u);
  assert.match(autonomyTab, /autonomy-hero-switch-allexcept/u);
  // 手机端「微调参数」行内按钮必须带 ui-hit 撑足 44px 触控热区
  assert.match(autonomyTab, /className="aut-inline-link ui-hit"/u);
  // 去掉旧版双栏镜像 KPI 与 24 小时斜纹时间轴，防止回潮
  assert.doesNotMatch(autonomyTab, /autonomy-live-panel/u);
  assert.doesNotMatch(schedulePanel, /autonomy-timeline/u);
  assert.match(ledgerDrawer, /autonomy-ledger-panel/u);
  assert.match(ledgerDrawer, /autonomy-ledger-trigger/u);
  assert.match(ledgerDrawer, /aut-ledger-topic ui-hit/u);
  assert.match(ledgerDrawer, /setOpenedAt\(Date\.now\(\) \/ 1000\)/u);
  assert.match(ledgerDrawer, /<AutoControlActions\b/u);
  assert.match(ledgerDrawer, /<TopicTag\b/u);
  assert.match(schedulePanel, /autonomy-overlap-banner/u);
  assert.match(schedulePanel, /autonomy-add-schedule/u);
  assert.match(dialogs, /autonomy-trust-confirm-dialog/u);
  assert.match(dialogs, /autonomy-temp-dialog/u);
  assert.match(dialogs, /autonomy-schedule-dialog/u);
  assert.match(legacyTab, /autonomy-audit-toggle/u);
  assert.match(legacyTab, /autonomy-night-switch/u);
  assert.match(legacyTab, /autonomy-quiet-warn/u);
  assert.doesNotMatch(legacyTab, /className="aut-min-inp"/u);
  assert.match(legacyTab, /if \(!capEditable \|\| capSaving\) return/u);
  assert.match(legacyTab, /if \(!busyWaitEditable \|\| busyWaitSaving\) return/u);

  // 1b. Settings.tsx / SettingsHome.tsx 接入 /settings/autonomy（回归 860px 通纸，不再加宽）、记录抽屉与放行边界浮层
  assert.match(settings, /AUTONOMY_TAB/u);
  assert.doesNotMatch(settings, /st-in-wide/u);
  assert.doesNotMatch(autonomyTabCss, /st-in-wide/u);
  assert.match(settings, /settings-autonomy-busy-dot/u);
  assert.match(settings, /<AutonomyLedgerTrigger\b/u);
  assert.match(settings, /<AutonomyLedgerTrigger\b[^>]*compact/u);
  assert.match(settings, /<AutonomyBoundaryPopover\b/u);
  assert.match(settings, /<AutonomyBoundaryPopover\s+compact\s*\/>/u);
  assert.match(settingsHome, /settings-home-autonomy-busy-dot/u);
  assert.match(boundaryPop, /from '@\/components\/ui\/popover'/u);
  assert.match(boundaryPop, /<Popover\b/u);

  // 2. AutonomyCapsule 读取 v2 状态 + 信任档二次确认，跳转至 /settings/autonomy 并挂入 Board 双端顶栏
  assert.match(capsule, /from '@\/components\/ui\/popover'/u);
  assert.match(capsule, /autonomyCapsuleTickMs\(hasLiveTimer\)/u);
  assert.doesNotMatch(capsule, /useTick\(hasLiveTimer \? 30000 : 0\)/u);
  assert.match(capsule, /if \(hasLiveTimer && !wasLive\) setClockNow\(Date\.now\(\) \/ 1000\)/u);
  assert.match(capsule, /TrustConfirmDialog/u);
  assert.match(capsule, /to="\/settings\/autonomy"/u);
  assert.match(capsule, /<Popover\b/u);
  assert.match(capsule, /<PopoverTrigger\b/u);
  assert.match(capsule, /<PopoverContent\b/u);
  assert.match(capsule, /board-autonomy-capsule/u);
  // 胶囊弹层三处空范围判断必须用 v2.allowlistEmpty，且不得留有过时的“一期暂未开放”文案
  assert.doesNotMatch(capsule, /v2\.scopeMode\s*===\s*'allowlist'/u, 'AutonomyCapsule 弹层不得按 scopeMode === allowlist 误拦已有勾选项');
  assert.doesNotMatch(capsule, /一期暂未开放/u, 'AutonomyCapsule 不得保留过时的“一期暂未开放”文案');
  assert.ok((capsule.match(/v2\.allowlistEmpty/gu) ?? []).length >= 3, 'AutonomyCapsule 弹层标签、横幅与切回按钮均须判断 v2.allowlistEmpty');
  assert.match(board, /import \{ AutonomyCapsule \} from '\.\/AutonomyCapsule'/u);
  assert.match(board, /<AutonomyCapsule\s*\/>/u);
  assert.match(board, /<AutonomyCapsule\s+compact\s*\/>/u);

  // 3. Question.tsx 与 Board.tsx 接入倒计时、档位与时段名标签、已自动推进结算展示与共用反悔控制组件
  assert.match(question, /questionAutoAdvance/u);
  assert.match(question, /isAutoSettledQuestion/u);
  assert.match(question, /question-auto-settled/u);
  assert.match(question, /q-auto-lvl-tag/u);
  assert.match(question, /<AutoControlActions\b/u);
  assert.match(ctlActions, /auto-control-stop/u);
  assert.match(ctlActions, /auto-control-override/u);
  assert.match(board, /questionAutoAdvance/u);
  assert.match(board, /q-auto-lvl-tag/u);
  assert.match(board, /board-question-auto-bar/u);

  // 4. autonomy.css 与 autonomy-tab.css 严格进 @layer、零裸 hex、浮层不脱流定位
  for (const [cssName, cssText] of [['autonomy.css', autonomyCss], ['autonomy-tab.css', autonomyTabCss]]) {
    const root = postcss.parse(cssText);
    root.each((node) => {
      if (node.type === 'comment') return;
      assert.equal(node.type, 'atrule', `${cssName} 顶层规则必须全部写在 @layer 内`);
      assert.equal(node.name, 'layer');
    });
    root.walkDecls((d) => {
      assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `${cssName} 禁止裸色值：${d.prop}: ${d.value}`);
    });
    root.walkRules((r) => {
      if (r.selectors.some((s) => /\.(?:aut-pop|aut-sc-pop|aut-boundary-pop|aut-pause-pop|aut-temp-pop)\b/u.test(s) && !/\.aut-pop-/u.test(s))) {
        r.walkDecls((d) => {
          if (d.prop === 'position') assert.equal(d.value.trim(), 'relative');
          if (['top', 'right', 'bottom', 'left'].includes(d.prop)) assert.equal(d.value.trim(), 'auto');
        });
      }
    });
  }

  // 5. 新增短标签均已登记进 tags.css
  for (const cls of [
    '.aut-cap-pill', '.aut-cap-lvl', '.aut-pop-tag', '.q-auto-tag', '.q-auto-lvl-tag', '.q-auto-st-tag',
    '.aut-state-tag', '.aut-mode-tag', '.aut-st-tag', '.aut-status-pill', '.aut-lvl-tag',
    '.aut-sched-tag', '.aut-lock-badge', '.aut-kpi-badge', '.aut-ledger-cnt',
    '.aut-ovr-cnt', '.aut-ovr-kind', '.aut-ovr-saving', '.aut-ovr-tag', '.aut-sc-chip', '.aut-sc-badge',
  ]) {
    assert.ok(tagsCss.includes(cls), `tags.css 缺少短标签类 ${cls}`);
  }

  // 6. 名词表与后端行名一致防回潮（docs/glossary.md + settings_rows.py）
  const retired = /自治档位|托管级别|勿扰托管|夜间超时自动推进|夜间自动选|高危卡超时轻提醒|夜间自动托管|单话题连续上限|到今晚结束|夜间稳态|专注窗|忙碌窗|托管等级|自治档/u;
  for (const [name, text] of [
    ['GeneralTab.tsx', general],
    ['AutonomyTab.tsx', autonomyTab],
    ['AutonomySchedulePanel.tsx', schedulePanel],
    ['AutonomyScopePanel.tsx', scopePanel],
    ['AutonomyScopeControl.tsx', scopeControl],
    ['AutonomyLedgerDrawer.tsx', ledgerDrawer],
    ['AutonomyDialogs.tsx', dialogs],
    ['AutonomyLegacyTab.tsx', legacyTab],
    ['AutonomyBoundaryPopover.tsx', boundaryPop],
    ['AutoControlActions.tsx', ctlActions],
    ['AutonomyCapsule.tsx', capsule],
    ['Question.tsx', question],
    ['Board.tsx', board],
  ]) {
    assert.doesNotMatch(text, retired, `${name} 不得出现名词表已停用或与后端不一致的说法`);
  }
  const nightFoldStart = legacyTab.indexOf('<Collapsible open={shownNightOn}>');
  const nightFoldEnd = legacyTab.indexOf('</Collapsible>', nightFoldStart);
  assert.ok(legacyTab.indexOf('data-testid="autonomy-quiet-row"') > nightFoldEnd, '旧回退页里夜间免打扰须在夜间自动推进折叠区之外');
  const advFoldStart = autonomyTab.indexOf('data-testid="autonomy-advanced-section"');
  assert.ok(autonomyTab.indexOf('data-testid="autonomy-quiet-row"') < advFoldStart, 'v2 页里夜间免打扰须常驻可见，在底部高级折叠区之外');
});

test('托管 v2 二期范围覆盖：专项文案修正、候选严格过滤、overrides 合并、原地视图与 pendingOps/opTrack 联动', async () => {
  const S = await import(resolve(SRC, 'cv/autonomyScope.ts'));
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const C = await import(resolve(WEB, 'server/modules/workbench/workbench.outbox-check.ts'));
  const T = await import(resolve(SRC, 'cv/opTrack.ts'));
  const P = await import(resolve(SRC, 'data/pendingOps.ts'));
  const O = await import(resolve(SRC, 'data/opCore.ts'));
  const MON = Date.parse('2026-12-14T12:30:00+08:00') / 1000;

  // 1. 专项语境文案替换
  assert.equal(
    S.formatProjectAutonomyWords('范围是「只托勾选」，这个话题和它的专项都没勾选'),
    '范围是「只托勾选」，这个专项还没勾选',
  );
  assert.equal(S.formatProjectAutonomyWords('标准托管 · 跟随全局'), '标准托管 · 跟随全局');

  // 2. payload 构造与 v102 checkOutbox 严密对齐
  for (const mode of ['inherit', 'manual', 'light', 'standard']) {
    assert.doesNotThrow(() => C.checkOutbox('topic_autonomy', S.topicAutonomyPayload(mode), { topic_key: 't1' }));
    assert.doesNotThrow(() => C.checkOutbox('project_autonomy', S.projectAutonomyPayload(mode), { project_key: 'p1' }));
  }
  assert.throws(() => C.checkOutbox('topic_autonomy', S.topicAutonomyPayload('trust', false), { topic_key: 't1' }), /confirm/u);
  assert.doesNotThrow(() => C.checkOutbox('topic_autonomy', S.topicAutonomyPayload('trust', true), { topic_key: 't1' }));
  assert.doesNotThrow(() => C.checkOutbox('project_autonomy', S.projectAutonomyPayload('trust', true), { project_key: 'p1' }));

  // 3. 候选资格过滤：排除群话题、外部直答、私聊系统直答、管家、负责人与已完结/已取消专项
  const projects = [
    { key: 'p-live', title: 'Covey 产品与体验', status: '在做', updated_at: MON - 60, autonomy: 'inherit' },
    { key: 'p-done', title: '已收尾专项', status: '做完', updated_at: MON - 120, autonomy: 'inherit' },
    { key: 'p-cancel', title: '已取消专项', status: '已取消', updated_at: MON - 180, autonomy: 'manual' },
  ];
  const topics = [
    { key: 't-normal', kind: 'topic', number: 2251, title: '普通私聊话题', project_key: 'p-live', updated_at: MON - 30, autonomy: 'inherit' },
    { key: 't-group', kind: 'topic', number: 2252, title: '群里话题', chat: { key: 'oc_1', name: '测试群' }, updated_at: MON - 20 },
    { key: 't-outside-v95', kind: 'topic', number: 2253, title: '旧版外部直答', outside: { title: '外群' }, ops: ['seen', 'stop'], updated_at: MON - 10 },
    {
      key: 't-outside-sys',
      kind: 'topic',
      number: 2255,
      title: 'v106 外部直答',
      outside: { title: '外群', chat_type: 'group', can_reply_external: true },
      ops: ['seen', 'say', 'topic_autonomy'],
      effective_autonomy: { level: '', from: 'system', explicit: false, why: '直答话题不自动推进', project_id: '', words: '直答话题不自动推进' },
      updated_at: MON - 8,
    },
    { key: 't-sys', kind: 'topic', number: 2254, title: '私聊直答', effective_autonomy: { level: '', from: 'system', explicit: false, why: '直答话题不自动推进', project_id: '', words: '直答话题不自动推进' }, updated_at: MON - 5 },
    { key: 't-butler', kind: 'butler', title: '管家', updated_at: MON },
    { key: 't-lead', kind: 'lead', title: '负责人', project_key: 'p-live', updated_at: MON },
  ];
  assert.equal(S.isEligibleAutonomyTopic(topics[0]), true);
  assert.equal(S.isEligibleAutonomyTopic(topics[1]), false, '群话题不可单设');
  assert.equal(S.isEligibleAutonomyTopic(topics[2]), false, '旧版外部直答（ops 不含 topic_autonomy）不可单设');
  assert.equal(S.isEligibleAutonomyTopic(topics[3]), false, 'v106 外部直答（系统标记 from=system）按系统规则排除');
  assert.equal(S.isEligibleAutonomyTopic(topics[4]), false, '系统排除（私聊直答/代答/已停用）不可单设');
  assert.equal(S.isEligibleAutonomyTopic(topics[5]), false, '管家不可单设');
  assert.equal(S.isEligibleAutonomyTopic(topics[6]), false, '负责人不可单设');
  assert.equal(
    S.isEligibleAutonomyTopic({
      key: 't-outside-open',
      kind: 'topic',
      number: 2256,
      title: '放开托管的外部话题',
      outside: { title: '私聊', chat_type: 'p2p', can_reply_external: true },
      ops: ['seen', 'say', 'topic_autonomy'],
      updated_at: MON - 4,
    }),
    true,
    'ops 放开 topic_autonomy 且未被系统排除时按统一规则允许单设',
  );
  assert.equal(S.isActiveAutonomyProject(projects[0]), true);
  assert.equal(S.isActiveAutonomyProject(projects[1]), false, '已做完专项不作为活跃候选');
  assert.equal(S.isActiveAutonomyProject(projects[2]), false, '已取消专项不可设');

  const filtered = S.filterAutonomyCandidates({
    query: '',
    tab: 'all',
    projects,
    topics,
    existingProjects: new Map(),
    existingTopics: new Map(),
    allowProject: true,
    allowTopic: true,
  });
  assert.deepEqual(filtered.items.map((x) => `${x.kind}:${x.id}`), ['project:p-live', 'topic:t-normal']);
  const byNumber = S.filterAutonomyCandidates({
    query: '2251',
    tab: 'all',
    projects,
    topics,
    existingProjects: new Map(),
    existingTopics: new Map(),
    allowProject: true,
    allowTopic: true,
  });
  assert.deepEqual(byNumber.items.map((x) => x.id), ['t-normal']);

  // 4. 专项与话题原地展示视图（含专项“这个专项还没勾选”文案修正）
  const v2Allow = A.resolveAutonomyState({
    ...makeAutonomyConfig(),
    autonomy_v2: makeV2Payload({ scope: { default_mode: 'allowlist', retroactive_stamp: true } }),
  }, MON).v2;
  const projAllowView = S.resolveProjectAutonomyView({
    key: 'p-live',
    title: 'Covey 产品与体验',
    status: '在做',
    autonomy: 'inherit',
    effective_autonomy: {
      level: '',
      from: 'global',
      explicit: false,
      why: '范围是「只托勾选」，这个话题和它的专项都没勾选',
      project_id: '',
      words: '范围是「只托勾选」，这个话题和它的专项都没勾选',
    },
  }, v2Allow);
  assert.equal(projAllowView.chipLabel, '未托管');
  assert.equal(projAllowView.detailText, '范围是「只托勾选」，这个专项还没勾选');
  assert.doesNotMatch(projAllowView.detailText, /这个话题和它的专项都没勾选/u);

  const topicInheritProj = S.resolveTopicAutonomyView(
    { key: 't-normal', project_key: 'p-live', autonomy: 'inherit' },
    { key: 'p-live', title: 'Covey 产品与体验', status: '在做', autonomy: 'light' },
    v2Allow,
  );
  assert.equal(topicInheritProj.chipLabel, '轻度托管');
  assert.equal(topicInheritProj.source, 'project');
  assert.equal(topicInheritProj.inheritLabel, '跟随专项');
  assert.match(topicInheritProj.sourceLabel, /Covey 产品与体验/u);

  const topicManual = S.resolveTopicAutonomyView(
    { key: 't-normal', project_key: 'p-live', autonomy: 'manual' },
    { key: 'p-live', title: 'Covey 产品与体验', status: '在做', autonomy: 'standard' },
    v2Allow,
  );
  assert.equal(topicManual.chipLabel, '已停托');
  assert.equal(topicManual.tone, 'manual');
  assert.equal(topicManual.source, 'topic');

  // 5. overrides 合并乐观新增、改档、移除、缺快照老话题与超 200 条截断标记
  const merged = S.mergeAutonomyOverrides(
    {
      projects: [{ id: 'p-live', name: 'Covey 产品与体验', mode: 'standard', updated_at: MON - 100 }],
      topics: [{ id: 't-old-9999', mode: 'manual', project_id: '', updated_at: MON - 200 }],
      topics_total: 205,
      picked: 1,
      exempt: 205,
    },
    [
      { kind: 'topic', id: 't-normal', mode: 'trust', createdAt: MON * 1000 },
      { kind: 'project', id: 'p-live', mode: 'inherit', createdAt: (MON + 1) * 1000 },
    ],
    topics,
    projects,
  );
  assert.equal(merged.projects.length, 0, '乐观改为 inherit 的专项应立即从覆盖列表移除');
  assert.equal(merged.topics.length, 2);
  assert.equal(merged.topics[0].id, 't-normal');
  assert.equal(merged.topics[0].number, 2251);
  assert.equal(merged.topics[0].pending, true);
  assert.equal(merged.topics[1].id, 't-old-9999');
  assert.equal(merged.topics[1].inSnapshot, false);
  assert.match(merged.topics[1].title, /话题 t-old-99/u);
  assert.equal(merged.topicsTruncated, true);
  assert.equal(merged.picked, 1);
  assert.equal(merged.exempt, 205, '截断尾数的 204 条隐藏停托计数在有在途操作时不得塌陷');

  // 5b. 场外改动 1 秒内跟上（overrides 领先于滞后 14–46 秒的非热话题快照时，不被冷快照覆写）+ settledBridge 等 overrides 收敛防本页操作闪回
  const freshRaw = {
    projects: [],
    topics: [
      { id: 't-normal', mode: 'light', project_id: 'p-live', updated_at: MON },
      { id: 't-cold', mode: 'manual', project_id: '', updated_at: MON + 1 },
    ],
    topics_total: 2,
    picked: 1,
    exempt: 1,
  };
  const staleSnap = {
    projects: [
      { key: 'p-live', title: 'Covey 产品与体验', status: '在做', autonomy: 'standard', updated_at: MON - 100 },
    ],
    topics: [
      { key: 't-normal', number: 2251, title: '普通话题', kind: 'topic', project_key: 'p-live', autonomy: 'standard', updated_at: MON - 90 },
      { key: 't-cold', number: 2258, title: '场外改过的冷话题', kind: 'topic', project_key: null, autonomy: 'inherit', updated_at: MON - 300 },
    ],
  };
  const mergedExternal = S.mergeAutonomyOverrides(freshRaw, [], staleSnap.topics, staleSnap.projects);
  assert.equal(mergedExternal.projects.length, 0, '场外在 overrides 里已移除的专项不被旧快照复活');
  assert.deepEqual(
    mergedExternal.topics.map((x) => [x.id, x.mode, x.title, x.number, x.pending]),
    [
      ['t-cold', 'manual', '场外改过的冷话题', 2258, false],
      ['t-normal', 'light', '普通话题', 2251, false],
    ],
    '场外改过的冷话题在快照尚未全量扫到时 1 秒内随 overrides 显示，并照常用快照补齐标题与 T 号',
  );
  assert.equal(mergedExternal.picked, 1);
  assert.equal(mergedExternal.exempt, 1);
  assert.equal(mergedExternal.topicsTotal, 2);

  // 本页刚操作完、overrides 滞后期间，由 settledBridge（pending: false）托住不闪回，且等 overrides 收敛再收
  const staleRaw = {
    projects: [{ id: 'p-live', name: 'Covey 产品与体验', mode: 'standard', updated_at: MON - 100 }],
    topics: [{ id: 't-normal', mode: 'standard', project_id: 'p-live', updated_at: MON - 90 }],
    topics_total: 1,
    picked: 2,
    exempt: 0,
  };
  const bridgeEntries = [
    { kind: 'project', id: 'p-live', mode: 'inherit', createdAt: MON * 1000, pending: false, baseRaw: staleRaw, doneAt: MON * 1000 + 500 },
    { kind: 'topic', id: 't-normal', mode: 'light', createdAt: MON * 1000 + 10, pending: false, baseRaw: staleRaw, doneAt: MON * 1000 + 510 },
    { kind: 'topic', id: 't-cold', mode: 'manual', createdAt: MON * 1000 + 20, pending: false, baseRaw: staleRaw, doneAt: MON * 1000 + 520 },
  ];
  const bridged = S.mergeAutonomyOverrides(staleRaw, bridgeEntries, staleSnap.topics, staleSnap.projects);
  assert.equal(bridged.projects.length, 0, '桥接移除的专项在 overrides 刷新前不闪回');
  assert.deepEqual(
    bridged.topics.map((x) => [x.id, x.mode, x.pending]),
    [['t-cold', 'manual', false], ['t-normal', 'light', false]],
    '桥接项保持最新状态且不标同步中',
  );
  // overrides 仍为旧值时，isScopeBridgeSettled 全部保持未收敛；overrides 推新后全部立即收敛
  for (const entry of bridgeEntries) {
    assert.equal(S.isScopeBridgeSettled(entry, staleRaw, staleSnap.projects, MON * 1000 + 2000), false);
    assert.equal(S.isScopeBridgeSettled(entry, freshRaw, staleSnap.projects, MON * 1000 + 2000), true);
  }
  // 桥接期间若场外新改动把该话题改到第三种档位，应立即让位而不死守旧桥接值；无关刷新仍停在 prevMode 时继续桥接
  const normalBridgeWithPrev = { ...bridgeEntries[1], prevMode: 'standard' };
  const supersededRaw = {
    ...staleRaw,
    topics: [{ id: 't-normal', mode: 'trust', project_id: 'p-live', updated_at: MON + 1 }],
  };
  const unrelatedRaw = {
    ...staleRaw,
    topics: [{ id: 't-normal', mode: 'standard', project_id: 'p-live', updated_at: MON - 90 }],
  };
  assert.equal(S.isScopeBridgeSettled(normalBridgeWithPrev, supersededRaw, staleSnap.projects, MON * 1000 + 1200), true);
  assert.equal(S.isScopeBridgeSettled(normalBridgeWithPrev, unrelatedRaw, staleSnap.projects, MON * 1000 + 1200), false);
  // 截断态移除不在可见区的隐藏项：旧 raw 引用下不得提前收敛，新 raw 引用到来后立即收敛；超时兜底也收敛
  const truncOldRaw = {
    projects: [],
    topics: [{ id: 't-vis', mode: 'manual', project_id: '', updated_at: MON - 10 }],
    topics_total: 203,
    picked: 3,
    exempt: 200,
  };
  const truncNewRaw = {
    ...truncOldRaw,
    topics_total: 202,
    picked: 2,
  };
  const hiddenRemoveBridge = {
    kind: 'topic',
    id: 't-hidden-201',
    mode: 'inherit',
    createdAt: MON * 1000,
    pending: false,
    prevMode: 'light',
    baseRaw: truncOldRaw,
    doneAt: MON * 1000 + 400,
  };
  assert.equal(S.isScopeBridgeSettled(hiddenRemoveBridge, truncOldRaw, [], MON * 1000 + 1000), false);
  assert.equal(S.isScopeBridgeSettled(hiddenRemoveBridge, truncNewRaw, [], MON * 1000 + 1000), true);
  assert.equal(
    S.isScopeBridgeSettled(hiddenRemoveBridge, truncOldRaw, [], MON * 1000 + 400 + S.SCOPE_BRIDGE_MAX_HOLD_MS),
    true,
    '超过最大桥接兜底时长后自动释放',
  );

  // 5c. 截断态移除可见行头 0.7 秒计数不得偏小（即便快照已被 overlaySnapshot 乐观改成 inherit），隐藏行移除与改档计数同样守恒
  const truncRawWithTwoVisible = {
    projects: [],
    topics: [
      { id: 't-vis-1', mode: 'manual', project_id: '', updated_at: MON - 10 },
      { id: 't-vis-2', mode: 'light', project_id: '', updated_at: MON - 20 },
    ],
    topics_total: 205,
    picked: 50,
    exempt: 155,
  };
  const truncRemoveVisible = S.mergeAutonomyOverrides(
    truncRawWithTwoVisible,
    [{ kind: 'topic', id: 't-vis-1', mode: 'inherit', createdAt: MON * 1000 }],
    [
      // 模拟 pendingOps.overlaySnapshot 已将 t-vis-1 覆写为 inherit
      { key: 't-vis-1', number: 2251, title: '可见停托话题', kind: 'topic', project_key: null, autonomy: 'inherit', updated_at: MON },
      { key: 't-vis-2', number: 2252, title: '可见轻度话题', kind: 'topic', project_key: null, autonomy: 'light', updated_at: MON - 20 },
    ],
    [],
  );
  assert.equal(truncRemoveVisible.topics.length, 1);
  assert.equal(truncRemoveVisible.topicsTotal, 204, '移除原始可见行仅少 1 条，绝不重复扣减隐藏尾数');
  assert.equal(truncRemoveVisible.picked, 50);
  assert.equal(truncRemoveVisible.exempt, 154);
  assert.equal(truncRemoveVisible.topicsTruncated, true);

  // 截断态下对隐藏区话题改档（发件在途项无 prevMode、桥接项有 prevMode）：
  // mergePendingScopeChanges 把桥接项的 prevMode 补到同键在途项上，发件在途与回执后计数全程守恒（总数不变、原档 -1、新档 +1）
  const hiddenInFlight = [{ kind: 'topic', id: 't-hidden-202', mode: 'manual', createdAt: MON * 1000 }];
  const hiddenBridge = new Map([
    [
      'topic:t-hidden-202',
      {
        kind: 'topic',
        id: 't-hidden-202',
        mode: 'manual',
        createdAt: MON * 1000 - 5,
        pending: false,
        prevMode: 'standard',
        baseRaw: truncRawWithTwoVisible,
        doneAt: 0,
      },
    ],
  ]);
  const combinedHiddenPending = S.mergePendingScopeChanges(hiddenInFlight, hiddenBridge);
  assert.equal(combinedHiddenPending.length, 1);
  assert.equal(combinedHiddenPending[0].prevMode, 'standard');
  assert.notEqual(combinedHiddenPending[0].pending, false, '发件在途期间保留在途标记，同时带出桥接项的 prevMode');
  const truncInFlightHiddenChange = S.mergeAutonomyOverrides(
    {
      projects: [],
      topics: truncRawWithTwoVisible.topics,
      topics_total: 204,
      picked: 52,
      exempt: 152,
    },
    combinedHiddenPending,
    // 模拟 pendingOps.overlaySnapshot 已把隐藏话题在快照里乐观覆写成新档位 manual
    [{ key: 't-hidden-202', number: 202, title: '隐藏区旧话题', kind: 'topic', project_key: null, autonomy: 'manual', updated_at: MON }],
    [],
  );
  assert.equal(truncInFlightHiddenChange.topics.length, 3);
  assert.equal(truncInFlightHiddenChange.topicsTotal, 204, '截断态隐藏行发件在途期间总数绝不多算 1');
  assert.equal(truncInFlightHiddenChange.picked, 51, '原标准档托管数在途期间同步减 1');
  assert.equal(truncInFlightHiddenChange.exempt, 153, '停托数在途期间同步加 1');

  // 截断态下对隐藏区话题改档（提供 prevMode）：从隐藏区迁至可见区，总数严格守恒
  const truncChangeHidden = S.mergeAutonomyOverrides(
    truncRawWithTwoVisible,
    [{ kind: 'topic', id: 't-hidden-201', mode: 'light', prevMode: 'manual', createdAt: MON * 1000 }],
    [{ key: 't-hidden-201', number: 99, title: '旧话题', kind: 'topic', project_key: null, autonomy: 'light', updated_at: MON }],
    [],
  );
  assert.equal(truncChangeHidden.topics.length, 3);
  assert.equal(truncChangeHidden.topicsTotal, 205, '隐藏话题改档迁入可见区时总数不虚增');
  assert.equal(truncChangeHidden.picked, 51);
  assert.equal(truncChangeHidden.exempt, 154);

  const truncView = S.mergeAutonomyOverrides(
    {
      projects: [],
      topics: [{ id: 't-vis', mode: 'manual', project_id: '', updated_at: MON - 10 }],
      topics_total: 203,
      picked: 3,
      exempt: 200,
    },
    [{ kind: 'topic', id: 't-vis', mode: 'manual', createdAt: MON * 1000 }],
    [],
    [],
  );
  assert.equal(truncView.picked, 3, '隐藏尾数里的 3 个勾选项不会因无关在途操作归零');
  assert.equal(truncView.exempt, 200);
  const truncRemoveHidden = S.mergeAutonomyOverrides(
    {
      projects: [],
      topics: [{ id: 't-vis', mode: 'manual', project_id: '', updated_at: MON - 10 }],
      topics_total: 203,
      picked: 3,
      exempt: 200,
    },
    [{ kind: 'topic', id: 't-hidden-201', mode: 'inherit', createdAt: MON * 1000 }],
    [{ key: 't-hidden-201', number: 99, title: '旧话题', kind: 'topic', project_key: null, autonomy: 'light', updated_at: MON - 500 }],
    [],
  );
  assert.equal(truncRemoveHidden.topicsTotal, 202);
  assert.equal(truncRemoveHidden.picked, 2);

  // 5d. S5 已取消专项里的单设话题，覆盖行不标已取消专项名，projectId 置空（恢复跟随全局）
  const cancelledProjView = S.mergeAutonomyOverrides(
    {
      projects: [],
      topics: [{ id: 't-in-cancel', mode: 'light', project_id: '', updated_at: MON - 20 }],
      topics_total: 1,
      picked: 1,
      exempt: 0,
    },
    [],
    [{ key: 't-in-cancel', number: 2260, title: '旧实验话题', kind: 'topic', project_key: 'p-cancel', autonomy: 'light', updated_at: MON - 20 }],
    [{ key: 'p-cancel', title: '放弃的实验', status: '已取消' }],
  );
  assert.equal(cancelledProjView.topics[0].projectId, '');
  assert.equal(cancelledProjView.topics[0].projectName, '');

  // 5e. S1 / S1b 专项改回跟随或全局切范围后，忽略陈旧的 effective_autonomy
  const topicAfterProjInherit = S.resolveTopicAutonomyView(
    {
      key: 't-normal',
      project_key: 'p-live',
      autonomy: 'inherit',
      effective_autonomy: { level: 'light', from: 'project', explicit: true, why: '', project_id: 'p-live', words: '轻度托管 · 专项单设' },
    },
    { key: 'p-live', title: 'Covey 产品与体验', status: '在做', autonomy: 'inherit' },
    v2Allow,
  );
  assert.equal(topicAfterProjInherit.source, 'global');
  assert.equal(topicAfterProjInherit.chipLabel, '未托管');

  const topicAfterGlobalAllowlist = S.resolveTopicAutonomyView(
    {
      key: 't-normal',
      project_key: null,
      autonomy: 'inherit',
      effective_autonomy: { level: 'standard', from: 'global', explicit: false, why: '', project_id: '', words: '标准托管 · 跟随全局' },
    },
    undefined,
    v2Allow,
  );
  assert.equal(topicAfterGlobalAllowlist.chipLabel, '未托管', '全局切到只托勾选后不沿用陈旧的 standard');

  // 5f. 必改 3 添加选择器档位推导：先手动选停托/轻度再选候选不被重置；未手动选时回显已单设档位或默认档
  assert.equal(S.nextPickerModeOnCandidate('manual', 'standard', true, null), 'manual');
  assert.equal(S.nextPickerModeOnCandidate('light', 'standard', true, null), 'light');
  assert.equal(S.nextPickerModeOnCandidate('light', 'standard', true, 'trust'), 'light');
  assert.equal(S.nextPickerModeOnCandidate('standard', 'standard', false, 'manual'), 'manual');
  assert.equal(S.nextPickerModeOnCandidate('manual', 'standard', false, null), 'standard');
  assert.equal(S.nextPickerModeOnCandidate('standard', 'manual', false, 'inherit'), 'manual');

  // 5g. S6 跨语言守卫：核对 Python autonomy_scope.py 的 NOT_PICKED 原文能被专项文案函数准确转写
  const pyScope = readFileSync(resolve(WEB, '..', 'covey', 'core', 'autonomy_scope.py'), 'utf8');
  const notPickedMatch = pyScope.match(/NOT_PICKED\s*=\s*"([^"]+)"/u);
  assert.ok(notPickedMatch, '应能在 covey/core/autonomy_scope.py 中读到 NOT_PICKED');
  const rewrittenNotPicked = S.formatProjectAutonomyWords(notPickedMatch[1]);
  assert.match(rewrittenNotPicked, /这个专项还没勾选/u);
  assert.doesNotMatch(rewrittenNotPicked, /这个话题和它的专项都没勾选/u);

  // 5h. 源码守卫：选择器 modeTouched、弹层打开清旧回执与防误关序号、报错停住专项窄桌面保留入口
  const scopePanelSrc = readSrc('cv', 'settings', 'AutonomyScopePanel.tsx');
  assert.match(scopePanelSrc, /modeTouched/u);
  assert.match(scopePanelSrc, /nextPickerModeOnCandidate/u);
  assert.match(scopePanelSrc, /isScopeBridgeSettled/u);
  assert.match(scopePanelSrc, /mergePendingScopeChanges/u);
  assert.match(scopePanelSrc, /aut-dlg-foot/u);
  const scopeCtlSrc = readSrc('cv', 'AutonomyScopeControl.tsx');
  assert.match(scopeCtlSrc, /clearFeedback/u);
  assert.match(scopeCtlSrc, /openSeqRef/u);
  assert.match(scopeCtlSrc, /decideScopeOpDelivery/u);
  assert.match(scopeCtlSrc, /toast\.success/u);
  assert.match(scopeCtlSrc, /toast\.error/u);
  const desktopCssSrc = readSrc('cv', 'desktop-v4.css');
  assert.match(desktopCssSrc, /\.pj-page:not\(\.is-halted\)\s+\.hd\s+\[data-pj-fold="autonomy"\]/u);

  // 5i. 原地托管操作回执投递判定：发件途中关弹层、关后重开或卸载时，失败与超时均改弹 toast，不无声吞错
  assert.equal(
    S.decideScopeOpDelivery({ phase: 'done', startedOpen: true, nowOpen: true, startedSeq: 1, nowSeq: 1, mounted: true, hasOnDone: true }),
    'close_and_toast',
  );
  assert.equal(
    S.decideScopeOpDelivery({ phase: 'done', startedOpen: true, nowOpen: true, startedSeq: 1, nowSeq: 1, mounted: true, hasOnDone: false }),
    'inline',
  );
  assert.equal(
    S.decideScopeOpDelivery({ phase: 'failed', startedOpen: true, nowOpen: true, startedSeq: 1, nowSeq: 1, mounted: true, hasOnDone: true }),
    'inline',
  );
  assert.equal(
    S.decideScopeOpDelivery({ phase: 'timeout', startedOpen: true, nowOpen: true, startedSeq: 1, nowSeq: 1, mounted: true, hasOnDone: true }),
    'inline',
  );
  // 发件途中关了弹层（nowOpen: false）：失败、超时与成功一律改走 toast，不写进关闭的弹层
  for (const phase of ['failed', 'unsent', 'timeout', 'done']) {
    assert.equal(
      S.decideScopeOpDelivery({ phase, startedOpen: true, nowOpen: false, startedSeq: 1, nowSeq: 1, mounted: true, hasOnDone: true }),
      'toast',
      `发件途中关弹层后 ${phase} 必须弹 toast`,
    );
  }
  // 发件途中关了又重开（nowSeq 递增）：不得串台写入新弹层或误关新弹层，一律改走 toast
  for (const phase of ['failed', 'unsent', 'timeout', 'done']) {
    assert.equal(
      S.decideScopeOpDelivery({ phase, startedOpen: true, nowOpen: true, startedSeq: 1, nowSeq: 2, mounted: true, hasOnDone: true }),
      'toast',
      `发件途中重开弹层后 ${phase} 必须弹 toast`,
    );
  }
  // 内联面板发件途中被卸载（mounted: false）：改走 toast
  for (const phase of ['failed', 'timeout', 'done']) {
    assert.equal(
      S.decideScopeOpDelivery({ phase, startedOpen: true, nowOpen: true, startedSeq: 0, nowSeq: 0, mounted: false, hasOnDone: false }),
      'toast',
    );
  }

  // 6. pendingOps 与 opTrack 对 topic_autonomy / project_autonomy 的槽位覆盖、乐观叠加、收敛与拉取计划
  const topicReq = { op_id: 'op-ta-1', kind: 'topic_autonomy', topic_key: 't-normal', payload: { mode: 'manual' } };
  const projReq = { op_id: 'op-pa-1', kind: 'project_autonomy', project_key: 'p-live', payload: { mode: 'trust', confirm: true } };
  assert.deepEqual(T.pullPlan(topicReq, true).all.map((p) => p.t), ['turns', 'snapshot', 'settings']);
  assert.deepEqual(T.pullPlan(projReq, true).all.map((p) => p.t), ['snapshot', 'settings']);

  const taIntent = P.buildIntentFromOutbox(topicReq);
  const paIntent = P.buildIntentFromOutbox(projReq);
  assert.deepEqual(taIntent, { type: 'topic_autonomy', mode: 'manual' });
  assert.deepEqual(paIntent, { type: 'project_autonomy', mode: 'trust', confirm: true });
  assert.equal(O.overwriteSlot({ intent: taIntent, topicKey: 't-normal' }), 'topic_autonomy:t-normal');
  assert.equal(O.overwriteSlot({ intent: paIntent, projectKey: 'p-live' }), 'project_autonomy:p-live');

  const store = P.createPendingOpsStore({ storage: () => null, now: () => MON * 1000 });
  store.upsert({
    opId: 'op-ta-1',
    kind: 'topic_autonomy',
    outboxKind: 'topic_autonomy',
    topicKey: 't-normal',
    phase: 'waiting',
    message: '',
    createdAt: MON * 1000,
    updatedAt: MON * 1000,
    settled: false,
    intent: taIntent,
  });
  store.upsert({
    opId: 'op-pa-1',
    kind: 'project_autonomy',
    outboxKind: 'project_autonomy',
    projectKey: 'p-live',
    phase: 'waiting',
    message: '',
    createdAt: MON * 1000,
    updatedAt: MON * 1000,
    settled: false,
    intent: paIntent,
  });
  const baseSnap = { topics, projects, questions: [], rev: 1 };
  const overlaid = P.overlaySnapshot(baseSnap, store.snapshotOps(), MON * 1000);
  assert.equal(overlaid.topics.find((x) => x.key === 't-normal')?.autonomy, 'manual');
  assert.equal(overlaid.projects.find((x) => x.key === 'p-live')?.autonomy, 'trust');

  // 服务端快照收敛后自动回收
  const convergedSnap = {
    ...baseSnap,
    topics: topics.map((x) => (x.key === 't-normal' ? { ...x, autonomy: 'manual' } : x)),
    projects: projects.map((x) => (x.key === 'p-live' ? { ...x, autonomy: 'trust' } : x)),
  };
  const removed = store.reconcileSnapshot(convergedSnap, MON * 1000 + 500);
  assert.deepEqual(removed.sort(), ['op-pa-1', 'op-ta-1']);
});

test('托管 v2 三期对齐：题型细控文案、动态放行边界、无倒计时熔断提示渲染与手机端弹窗 44px 触控高度', async () => {
  const A = await import(resolve(SRC, 'cv/autonomy.ts'));
  const DAY = Date.parse('2026-12-14T14:00:00+08:00') / 1000;

  // 1. 各档放行范围描述与细控开关严格同步，避免与已开细控自相矛盾
  assert.equal(A.describeLevelAllowedTypes('light', { allow_multi_q: true, allow_blocked: true }), '仅单题常规低风险单选');
  assert.equal(A.describeLevelAllowedTypes('standard', { allow_multi_q: false, allow_blocked: false }), '仅单题常规低风险单选');
  assert.equal(
    A.describeLevelAllowedTypes('standard', { allow_multi_q: true, allow_blocked: false }),
    '常规低风险单选与 2–4 题均为常规单选的多题卡',
  );
  assert.equal(
    A.describeLevelAllowedTypes('standard', { allow_multi_q: false, allow_blocked: true }),
    '常规低风险单选与有安全退路的卡住求助（仅限单题卡）',
  );
  const trustAll = A.describeLevelAllowedTypes('trust', { allow_multi_q: true, allow_blocked: true });
  assert.match(trustAll, /2–4 题均为常规单选的多题卡/u);
  assert.match(trustAll, /仅限单题卡/u);
  assert.equal(
    A.describeLevelAllowedTypes('trust', { allow_multi_q: false, allow_blocked: false }),
    '仅单题常规低风险单选',
    '信任档关闭两枚细控开关后不得再声称放行多题或卡住题',
  );

  // 2. 倒计时卡的 boundary 结合当前档位规则动态生成，不与细控开关矛盾
  const stdCountdownQ = {
    state: 'open',
    auto_advance_at: DAY + 600,
    auto_advance_mode: 'night',
    auto_advance_level: 'standard',
    auto_advance_label: '夜间',
    auto_advance_hint: '夜间自动推进：14:10 前没人回，就按推荐项继续',
    auto_advance_holdable: true,
  };
  const stdMultiInfo = A.questionAutoAdvance(stdCountdownQ, DAY, false, { allow_multi_q: true, allow_blocked: false });
  assert.equal(stdMultiInfo?.kind, 'countdown');
  assert.equal(stdMultiInfo?.fused, false);
  assert.match(stdMultiInfo?.boundary ?? '', /2–4 题均为常规单选的多题卡/u);
  assert.doesNotMatch(stdMultiInfo?.boundary ?? '', /卡住求助/u);

  const trustNarrowQ = {
    ...stdCountdownQ,
    auto_advance_mode: 'busy',
    auto_advance_level: 'trust',
    auto_advance_label: '忙碌托管',
  };
  const trustNarrowInfo = A.questionAutoAdvance(trustNarrowQ, DAY, false, { allow_multi_q: false, allow_blocked: false });
  assert.match(trustNarrowInfo?.boundary ?? '', /仅单题常规低风险单选/u);
  assert.doesNotMatch(trustNarrowInfo?.boundary ?? '', /多题卡|卡住求助/u);

  // 3. 无倒计时仅带熔断提示 auto_advance_hint：正常展示原因、标为 fused 且 kind='paused'（绝不出倒计时与「先等我」）
  const capFusedHints = [
    '这段夜间已自动推进 2 次，停下来等你把关',
    '这次忙碌托管已自动推进 5 次，停下来等你把关',
    '已连续自动推进 4 小时，停下来等你把关',
  ];
  for (const hint of capFusedHints) {
    assert.equal(A.isFusedAutoHint(hint), true, `应识别熔断提示：${hint}`);
    const view = A.questionAutoAdvance({ state: 'open', auto_advance_hint: hint }, DAY, false);
    assert.ok(view, `熔断提示应渲染提示条：${hint}`);
    assert.equal(view.kind, 'paused', '熔断无倒计时卡保持 kind=paused，确保 Board 与 Question 均不出「先等我」');
    assert.equal(view.fused, true);
    assert.equal(view.text, hint);
    assert.equal(view.boardText, hint);
    assert.equal(view.remainingText, '');
    assert.equal(view.clock, '');
  }
  const heldHint = '已暂停本题自动推进，会一直等你回复';
  assert.equal(A.isFusedAutoHint(heldHint), false);
  const heldView = A.questionAutoAdvance({ state: 'open', auto_advance_hint: heldHint }, DAY, false);
  assert.equal(heldView?.kind, 'paused');
  assert.equal(heldView?.fused, false);

  // 看板问题卡和话题页问题卡共用一枚标签：熔断写「已熔断」（不再看板写「已暂停」、话题页写「已熔断」），手动先等我才是「已暂停」
  for (const hint of capFusedHints) {
    const view = A.questionAutoAdvance({ state: 'open', auto_advance_hint: hint }, DAY, false);
    assert.deepEqual(A.autoAdvanceTag(view), { word: '已熔断', cls: 'is-fused' }, hint);
  }
  assert.deepEqual(A.autoAdvanceTag(heldView), { word: '已暂停', cls: '' });
  assert.deepEqual(A.autoAdvanceTag({ kind: 'countdown', fused: false, mode: 'busy', windowLabel: '午休' }), { word: '午休', cls: 'is-busy' });
  const boardSrc = readSrc('cv', 'Board.tsx');
  assert.match(boardSrc, /const autoTag = auto \? autoAdvanceTag\(auto\) : null;/u, '看板问题卡的标签走共用的 autoAdvanceTag');
  assert.match(boardSrc, /data-kind=\{auto\.fused \? 'fused' : auto\.kind\}/u);
  assert.doesNotMatch(boardSrc, /'已暂停'/u, '看板不再自己写死「已暂停」');

  // 4. 源码守卫：三期文案精确、放行边界动态同步、熔断态不出「先等我」、手机端弹窗底部按钮 >= 44px 且桌面不变
  const autonomyTab = readSrc('cv', 'settings', 'AutonomyTab.tsx');
  const dialogs = readSrc('cv', 'settings', 'AutonomyDialogs.tsx');
  const boundaryPop = readSrc('cv', 'settings', 'AutonomyBoundaryPopover.tsx');
  const capsule = readSrc('cv', 'AutonomyCapsule.tsx');
  const question = readSrc('cv', 'Question.tsx');
  const autonomyTabCss = readSrc('cv', 'autonomy-tab.css');

  assert.match(autonomyTab, /2–4 题均为常规单选/u);
  assert.match(autonomyTab, /仅限单题卡/u);
  assert.match(autonomyTab, /describeLevelAllowedTypes/u);
  assert.match(dialogs, /describeLevelAllowedTypes/u);
  assert.match(boundaryPop, /describeLevelAllowedTypes/u);
  assert.match(boundaryPop, /autonomy-boundary-live-rules/u);
  assert.doesNotMatch(capsule, /标准档：推常规卡与多题常规卡/u, '看板胶囊不得把标准档写死成默认放行多题卡');
  assert.match(capsule, /describeLevelAllowedTypes/u);
  assert.match(question, /const autoTag = auto \? autoAdvanceTag\(auto\) : null;/u, '话题页问题卡的标签走共用的 autoAdvanceTag');
  assert.match(question, /data-kind=\{auto\.fused \? 'fused' : auto\.kind\}/u);
  assert.match(question, /auto\.kind === 'countdown' && question\.auto_advance_holdable/u);

  const cssRoot = postcss.parse(autonomyTabCss);
  let phoneHitInCvM = false;
  let phoneHitInMedia = false;
  let desktopFootHeightTouched = false;
  cssRoot.walkAtRules('layer', (layerRule) => {
    if (layerRule.params.trim() === 'ui') {
      layerRule.walkRules((r) => {
        if (/\.aut-dlg-foot\b.*button/u.test(r.selector)) {
          r.walkDecls(/^(?:min-)?height$/u, () => { desktopFootHeightTouched = true; });
        }
      });
    }
    if (layerRule.params.trim() === 'phone') {
      layerRule.walkRules((r) => {
        if (/\.cv\.m\s+\.aut-dlg-foot\s+button/u.test(r.selector)) {
          r.walkDecls('min-height', (d) => { if (d.value.trim() === 'var(--hit)') phoneHitInCvM = true; });
        }
      });
      layerRule.walkAtRules('media', (mediaRule) => {
        if (!/max-width:\s*767px/u.test(mediaRule.params)) return;
        mediaRule.walkRules((r) => {
          if (/\.cv\s+\.aut-dlg-foot\s+button/u.test(r.selector)) {
            r.walkDecls('min-height', (d) => { if (d.value.trim() === 'var(--hit)') phoneHitInMedia = true; });
          }
        });
      });
    }
  });
  assert.equal(phoneHitInCvM, true, '@layer phone .cv.m 下弹窗底部按钮须设 min-height: var(--hit)');
  assert.equal(phoneHitInMedia, true, '@layer phone 767px 媒体查询下弹窗底部按钮须设 min-height: var(--hit)');
  assert.equal(desktopFootHeightTouched, false, '桌面端 @layer ui 不得改高弹窗底部按钮');
});

/* 两个标签页同开一个话题：甲点了停托、回执还没回来时，乙也要锁住同一个目标、写“停托中”，按那条操作的回执放开（pendingOps 跨标签同步） */

class FakeChannel {
  static open = new Map();
  constructor(name) {
    this.name = name;
    this.onmessage = null;
    if (!FakeChannel.open.has(name)) FakeChannel.open.set(name, new Set());
    FakeChannel.open.get(name).add(this);
  }
  postMessage(data) {
    // 和浏览器一样：结构化克隆、异步送到同名的别的频道，不送回自己
    const copy = structuredClone(data);
    for (const peer of FakeChannel.open.get(this.name)) if (peer !== this) queueMicrotask(() => peer.onmessage?.({ data: copy }));
  }
  close() {
    FakeChannel.open.get(this.name)?.delete(this);
  }
}

const fakeIdb = () => {
  const m = new Map();
  return {
    get: async (k) => (m.has(k) ? structuredClone(m.get(k)) : undefined),
    set: async (k, v) => void m.set(k, structuredClone(v)),
    del: async (k) => void m.delete(k),
    keys: async () => [...m.keys()],
    clear: async () => m.clear(),
  };
};

/** 像浏览器的 IndexedDB 一样一笔一笔排的库：读、写、读改写（update，单笔读写事务）都按发起的先后排队；
 *  hold() 占着一笔不放（别的页开着一笔长的读写事务），返回放开它的函数 */
const queuedIdb = () => {
  const m = new Map();
  let tail = Promise.resolve();
  const inTurn = (fn) => {
    const run = tail.then(fn);
    tail = run.then(() => undefined, () => undefined);
    return run;
  };
  return {
    get: (k) => inTurn(() => (m.has(k) ? structuredClone(m.get(k)) : undefined)),
    set: (k, v) => inTurn(() => void m.set(k, structuredClone(v))),
    del: (k) => inTurn(() => void m.delete(k)),
    keys: () => inTurn(() => [...m.keys()]),
    clear: () => inTurn(() => m.clear()),
    update: (k, updater) => inTurn(() => {
      const next = updater(m.has(k) ? structuredClone(m.get(k)) : undefined);
      if (next === undefined) m.delete(k);
      else m.set(k, structuredClone(next));
    }),
    hold: () => {
      let release;
      const gate = new Promise((r) => { release = r; });
      inTurn(() => gate);
      return release;
    },
  };
};

const tick = () => new Promise((r) => setImmediate(r));

/** 收不到广播的页（浏览器没把消息送到，或别的页那时还没打开）：频道建得起来，但谁的消息都收不到 */
class MuteChannel {
  postMessage() {}
  close() {}
}

// 几个标签页共用一份 IndexedDB、同站点同账号的频道；document 只为让 pendingOps 开频道（只在页面里开）
async function withTabs(fn, { channel = FakeChannel } = {}) {
  const PO = await import('../client/src/data/pendingOps.ts');
  const realChannel = globalThis.BroadcastChannel;
  globalThis.document = {};
  globalThis.BroadcastChannel = channel;
  try {
    const idb = fakeIdb();
    const site = 'https://covey.example';
    const tab = async (who = 'who-1', storage = () => idb) => {
      const st = PO.createPendingOpsStore({ storage });
      await st.setScope(site, who);
      return st;
    };
    let now = Date.now() - 10_000;
    const stopOp = (opId, mode = 'manual', topicKey = 't7') => ({
      opId,
      kind: 'topic_autonomy',
      outboxKind: 'topic_autonomy',
      topicKey,
      phase: 'sending',
      message: '',
      createdAt: (now += 1000),
      updatedAt: now,
      settled: false,
      intent: { type: 'topic_autonomy', mode },
    });
    const scope = (store, at = Date.now(), key = 't7') => PO.scopeOpOf(store.snapshotOps(), 'topic', key, at);
    await fn({ PO, idb, site, tab, stopOp, scope });
  } finally {
    for (const set of FakeChannel.open.values()) set.clear();
    delete globalThis.document;
    globalThis.BroadcastChannel = realChannel;
  }
}

test('停托跨标签同步：甲在保存时乙也锁住同一个目标、写停托中；按那条操作的回执放开；切回前台从 IndexedDB 补上没收到的', async () => {
  await withTabs(async ({ PO, idb, site, tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    const otherWho = await tab('who-2', fakeIdb);
    assert.deepEqual(tabB.scope(), { site, who: 'who-1' });

    // 甲点“手动停托”：乙马上看到同一个目标在停托，别的账号看不到
    tabA.upsert(stopOp('stop-1'));
    await tick();
    assert.equal(scope(tabB)?.op.opId, 'stop-1');
    assert.equal(scope(tabB).state, 'saving');
    assert.equal(scope(tabB).op.intent.mode, 'manual');
    assert.equal(scope(otherWho), undefined, '别的账号不同步');
    assert.equal(scope(tabB, Date.now(), 't8'), undefined, '别的话题不锁');
    assert.equal(tabB.get('stop-1').restored, true, '乙切回前台时也去查（查不到不算结束，见 send-op 的用例）');

    // 网页服务收下了：乙还锁着
    tabA.apply('stop-1', 'posted');
    await tick();
    assert.equal(tabB.get('stop-1').phase, 'waiting');
    assert.equal(scope(tabB).state, 'saving');

    // 甲那页关了没人报结果：锁到发起时定下的截止时间为止，之后写待确认、不当成已生效
    const end = PO.scopeLockEnd(tabB.get('stop-1'));
    assert.equal(scope(tabB, end - 1).state, 'saving');
    assert.equal(scope(tabB, end).state, 'unconfirmed');

    // Covey 回执办好：两边都放开；晚到的旧消息不会把它拉回去
    tabA.apply('stop-1', 'done', { message: '已停托' });
    await tick();
    assert.equal(tabB.get('stop-1').phase, 'done');
    assert.equal(scope(tabA), undefined);
    assert.equal(scope(tabB), undefined);
    new FakeChannel([...FakeChannel.open.keys()][0]).postMessage({ v: 1, site, who: 'who-1', op: { ...stopOp('stop-1'), phase: 'waiting' } });
    await tick();
    assert.equal(tabB.get('stop-1').phase, 'done', '办好以后不再退回等回执');

    // 改回标准档被 Covey 拒收：乙也按这条 op_id 放开，乐观的档位不再叠
    tabA.upsert(stopOp('std-2', 'standard'));
    await tick();
    assert.equal(scope(tabB)?.op.opId, 'std-2');
    tabA.apply('std-2', 'failed', { message: '话题已经结束' });
    await tick();
    assert.equal(tabB.get('std-2').phase, 'failed');
    assert.equal(scope(tabB), undefined);

    // 乙这页没收到广播（比如浏览器把后台页冻住了）：切回前台从 IndexedDB 补上，接着锁、接着查回执
    globalThis.BroadcastChannel = undefined;
    const tabC = await tab();
    globalThis.BroadcastChannel = FakeChannel;
    tabA.upsert(stopOp('stop-3'));
    tabA.apply('stop-3', 'posted');
    await tabA.flush();
    assert.equal(tabC.get('stop-3'), undefined);
    await tabC.pullShared();
    assert.equal(scope(tabC)?.op.opId, 'stop-3');
    assert.equal(tabC.get('stop-3').restored, true);
    assert.ok(idb);
  });
});

test('停托跨标签：别的页自己查不到结果、自己等超时都不告诉发起页；只有 Covey 的结论才互相传', async () => {
  await withTabs(async ({ tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    tabA.upsert(stopOp('stop-q'));
    tabA.apply('stop-q', 'posted');
    await tick();
    // 乙这边等满了（或查不到）转成待确认：甲照旧在等回执、照旧锁着，不跟着放开
    tabB.apply('stop-q', 'timeout');
    tabB.apply('stop-q', 'lost');
    await tick();
    assert.equal(tabA.get('stop-q').phase, 'waiting');
    assert.equal(scope(tabA).state, 'saving');
    // 发起页自己等满超时：告诉乙（各页都写待确认）
    tabA.apply('stop-q', 'timeout');
    await tick();
    assert.equal(scope(tabA).state, 'unconfirmed');
    // 乙从 Covey 那里查到了办好：这是结论，传给甲
    const tabC = await tab();
    tabA.upsert(stopOp('stop-r'));
    tabA.apply('stop-r', 'posted');
    await tick();
    tabC.apply('stop-r', 'done', { message: '已停托' });
    await tick();
    assert.equal(tabA.get('stop-r').phase, 'done');
  });
});

test('停托跨标签：一页已经有了结论，别的页手里的旧副本不再写回 IndexedDB、也不再把锁挂回来', async () => {
  await withTabs(async ({ tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    tabA.upsert(stopOp('stop-x'));
    tabA.apply('stop-x', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    assert.equal(tabB.get('stop-x').phase, 'waiting');
    // 甲拒收、落盘（这类没成的操作本身不再存），乙没收到广播、还拿着等回执的旧副本
    tabA.apply('stop-x', 'failed', { message: '话题已经结束' });
    await tabA.flush();
    tabB.upsert(stopOp('pin-other', 'standard', 't9'));
    await tabB.flush();
    assert.equal(tabB.get('stop-x').phase, 'failed', '乙落盘时照库里的结束记录收尾');
    const tabC = await tab();
    await tabC.pullShared();
    assert.equal(tabC.get('stop-x'), undefined, '旧副本没写回库里');
    assert.equal(scope(tabC), undefined, '新开的页不锁');

    // 对账收掉（服务端已经是这个档位）也算结束：旧副本同样不写回
    tabA.upsert(stopOp('stop-y'));
    tabA.apply('stop-y', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    tabA.remove('stop-y');
    await tabA.flush();
    await tabB.flush();
    const tabD = await tab();
    await tabD.pullShared();
    assert.equal(tabD.get('stop-y'), undefined);
    assert.equal(tabB.get('stop-y').phase, 'done');

    // 甲发送中直接失败（POST 没出去），乙只见过发送中：切回前台补读时照结束记录放开
    tabA.upsert(stopOp('stop-z'));
    await tabA.flush();
    await tabB.pullShared();
    assert.equal(scope(tabB)?.op.opId, 'stop-z');
    tabA.apply('stop-z', 'lost', { message: '网断了' });
    await tabA.flush();
    await tabB.pullShared();
    assert.equal(tabB.get('stop-z').phase, 'unsent');
    assert.equal(scope(tabB), undefined);
  }, { channel: MuteChannel });
});

test('停托跨标签：没有广播时，旧单过了截止时间才查回来（503 按超时）也不盖掉库里同一目标后发的新单；新开的页照旧锁着新单', async () => {
  await withTabs(async ({ PO, idb, tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    // 原单 80 秒前发起：已经过了锁的截止时间
    const old = { ...stopOp('stop-old', 'manual'), createdAt: Date.now() - 80_000, updatedAt: Date.now() - 80_000 };
    tabA.upsert(old);
    tabA.apply('stop-old', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    await tabB.flush();
    assert.equal(tabB.get('stop-old').phase, 'waiting', '乙从库里补到甲的停托');
    // 过了截止时间甲显示待确认，改成轻度：新单换掉旧单，换掉这件事随落盘记进库里
    tabA.apply('stop-old', 'timeout');
    const neo = { ...stopOp('stop-new', 'light'), createdAt: Date.now(), updatedAt: Date.now() };
    tabA.upsert(neo);
    tabA.apply('stop-new', 'posted');
    await tabA.flush();
    const [key] = await idb.keys();
    const env = await idb.get(key);
    assert.deepEqual(env.ops.map((o) => [o.opId, o.phase]), [['stop-new', 'waiting']]);
    assert.deepEqual(env.ended.map((e) => [e.opId, e.phase]), [['stop-old', 'replaced']]);
    // 乙没收到广播，这时才查回旧单：503，已过截止时间按超时（updatedAt 比新单晚），再落盘
    tabB.apply('stop-old', 'timeout');
    assert.ok(tabB.get('stop-old').updatedAt >= neo.updatedAt, '旧单的超时时间比新单晚');
    await tabB.flush();
    await tick();
    const after = await idb.get(key);
    assert.deepEqual(after.ops.map((o) => [o.opId, o.intent.mode, o.phase]), [['stop-new', 'light', 'waiting']], '库里新单还在，旧单没写回');
    assert.equal(tabB.get('stop-old'), undefined, '乙照结束记录收掉旧单');
    assert.equal(scope(tabB)?.op.opId, 'stop-new', '乙从库里补上新单');
    assert.equal(scope(tabB).state, 'saving');
    const tabC = await tab();
    await tabC.pullShared();
    assert.equal(scope(tabC)?.op.opId, 'stop-new', '新开的页锁着新单');
    assert.equal(scope(tabC).state, 'saving');
    assert.equal(PO.scopeOpOf(tabA.snapshotOps(), 'topic', 't7', Date.now()).op.opId, 'stop-new');

  }, { channel: MuteChannel });
});

test('停托跨标签：别的页自己等满 60 秒、发起页还在等（截止时间没到）：不写待确认、不盖库里的等回执，新开的页照旧锁着；发起页超时或过了截止时间才放开', async () => {
  await withTabs(async ({ idb, tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    tabA.upsert(stopOp('stop-wait'));
    tabA.apply('stop-wait', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    assert.equal(tabB.get('stop-wait').phase, 'waiting');
    // 乙比甲先开始轮询（甲的 POST 慢），乙先等满：这不是发起页说的超时
    tabB.apply('stop-wait', 'timeout');
    assert.equal(tabB.get('stop-wait').phase, 'waiting', '接收页自己等满不改成待确认');
    assert.equal(scope(tabB).state, 'saving', '照旧锁到截止时间');
    await tabB.flush();
    await tick();
    const [key] = await idb.keys();
    assert.deepEqual((await idb.get(key)).ops.map((o) => [o.opId, o.phase]), [['stop-wait', 'waiting']], '库里还是等回执');
    const tabC = await tab();
    await tabC.pullShared();
    assert.equal(scope(tabC).state, 'saving', '新开的页照旧锁着');
    // 甲自己等满：甲说了算，写待确认；乙、丙补读后跟着放开
    tabA.apply('stop-wait', 'timeout');
    assert.equal(tabA.get('stop-wait').phase, 'awaiting_confirm');
    await tabA.flush();
    await tabB.pullShared();
    await tabC.pullShared();
    assert.equal(tabB.get('stop-wait').phase, 'awaiting_confirm');
    assert.equal(scope(tabB).state, 'unconfirmed');
    assert.equal(scope(tabC).state, 'unconfirmed');

    // 过了截止时间（80 秒前发起）别的页自己等满：照常写待确认
    tabA.upsert({ ...stopOp('stop-past', 'manual', 't8'), createdAt: Date.now() - 80_000, updatedAt: Date.now() - 80_000 });
    tabA.apply('stop-past', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    tabB.apply('stop-past', 'timeout');
    assert.equal(tabB.get('stop-past').phase, 'awaiting_confirm');
  }, { channel: MuteChannel });
});

test('停托跨标签：漏收广播的旧页按旧单的状态以为可以改档：发新一档前在库里抢这个目标，同一目标别的页在保存就不发；旧单在这页晚一步办好，库里的“被换掉”也不改', async () => {
  await withTabs(async ({ idb, tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    tabA.upsert({ ...stopOp('stop-o', 'manual'), createdAt: Date.now() - 80_000, updatedAt: Date.now() - 80_000 });
    tabA.apply('stop-o', 'posted');
    await tabA.flush();
    await tabB.pullShared();
    // 过了截止时间：甲乙都显示待确认，甲改成轻度（乙没收到广播）
    tabA.apply('stop-o', 'timeout');
    tabA.upsert({ ...stopOp('stop-n', 'light'), createdAt: Date.now(), updatedAt: Date.now() });
    tabA.apply('stop-n', 'posted');
    await tabA.flush();
    assert.equal(scope(tabB).op.opId, 'stop-o');
    assert.equal(scope(tabB).state, 'unconfirmed', '乙还以为能改档');
    // 乙点标准档：发之前在库里抢这个目标，看到甲在保存轻度，不发、不登记
    const hit = await tabB.claimScopeOp(stopOp('stop-b', 'standard'));
    assert.equal(hit?.opId, 'stop-n');
    assert.equal(tabB.get('stop-o'), undefined, '乙照库里的结束记录收掉旧单');
    assert.equal(tabB.get('stop-b'), undefined, '没抢到不登记');
    assert.equal(scope(tabB).state, 'saving');
    assert.equal(await tabB.claimScopeOp(stopOp('stop-free', 'standard', 't-free')), undefined, '别的目标没人在保存，照常发');
    assert.equal(tabB.get('stop-free').phase, 'sending', '抢到的登记成发送中');

    // 丁发起的旧单被甲换掉了，丁漏收广播、没先补读就照旧单晚到的回执记了办好：落盘时库里的“被换掉”不改成办好，新单照旧在
    const tabD = await tab();
    tabD.upsert({ ...stopOp('stop-o2', 'manual', 't9'), createdAt: Date.now() - 80_000, updatedAt: Date.now() - 80_000 });
    tabD.apply('stop-o2', 'posted');
    await tabD.flush();
    await tabA.pullShared();
    tabA.upsert({ ...stopOp('stop-n2', 'light', 't9'), createdAt: Date.now(), updatedAt: Date.now() });
    tabA.apply('stop-n2', 'posted');
    await tabA.flush();
    tabD.apply('stop-o2', 'done');
    await tabD.flush();
    await tick();
    const [key] = await idb.keys();
    const env = await idb.get(key);
    assert.equal(env.ended.find((e) => e.opId === 'stop-o2')?.phase, 'replaced', '被换掉的不改记成办好');
    assert.deepEqual(env.ops.filter((o) => o.topicKey === 't9').map((o) => [o.opId, o.phase]), [['stop-n2', 'waiting']]);
    const tabC = await tab();
    await tabC.pullShared();
    assert.equal(scope(tabC, Date.now(), 't9')?.op.opId, 'stop-n2', '新开的页锁着新单');
  }, { channel: MuteChannel });
});

test('停托跨标签：两页同时改同一个目标、库被别的页的长事务占着排队：在同一笔读写事务里抢，只有一页登记并发，另一页接回那一条、不发；第三页跟着锁住，别的目标各自照常发，有了结论再放开', async () => {
  await withTabs(async ({ tab, stopOp, scope }) => {
    const q = queuedIdb();
    const tabA = await tab('who-1', () => q);
    const tabB = await tab('who-1', () => q);
    const tabC = await tab('who-1', () => q);
    const release = q.hold();
    const pa = tabA.claimScopeOp(stopOp('stop-a', 'manual'));
    const pb = tabB.claimScopeOp(stopOp('stop-b', 'light'));
    await tick();
    assert.equal(tabA.get('stop-a'), undefined, '库排着队：谁都还没登记');
    assert.equal(tabB.get('stop-b'), undefined);
    release();
    const got = await Promise.all([pa, pb]);
    assert.equal(got.filter((x) => x === undefined).length, 1, '只有一页抢到');
    const [winTab, loseTab, win, lose] = got[0] === undefined ? [tabA, tabB, 'stop-a', 'stop-b'] : [tabB, tabA, 'stop-b', 'stop-a'];
    assert.equal(got.find(Boolean).opId, win, '没抢到的那页拿到抢到的那条');
    assert.equal(winTab.get(win).phase, 'sending');
    assert.equal(loseTab.get(lose), undefined, '没抢到的不登记自己那条');
    assert.equal(scope(loseTab).op.opId, win);
    assert.equal(scope(loseTab).state, 'saving', '没抢到的那页跟着显示保存中');
    const [key] = await q.keys();
    assert.deepEqual((await q.get(key)).ops.map((o) => [o.opId, o.phase]), [[win, 'sending']], '库里只有一条');
    // 第三页没收到广播也锁着；再抢同一目标拿到的还是那一条
    await tabC.pullShared();
    assert.equal(scope(tabC).state, 'saving');
    assert.equal((await tabC.claimScopeOp(stopOp('stop-c', 'standard')))?.opId, win);
    assert.equal(tabC.get('stop-c'), undefined);
    // 别的目标各自抢得到
    assert.equal(await loseTab.claimScopeOp(stopOp('stop-t8', 'light', 't8')), undefined);
    assert.equal(await tabC.claimScopeOp(stopOp('stop-t9', 'standard', 't9')), undefined);
    assert.deepEqual((await q.get(key)).ops.map((o) => o.opId).sort(), [win, 'stop-t8', 'stop-t9'].sort());
    // 抢到的那页有了结论：别的页补读到结束记录，这个目标再抢就抢得到
    winTab.apply(win, 'posted');
    winTab.apply(win, 'done');
    await winTab.flush();
    assert.equal(await tabC.claimScopeOp(stopOp('stop-c2', 'standard')), undefined, '有了结论放开');
    assert.equal(tabC.get('stop-c2').phase, 'sending');
  }, { channel: MuteChannel });
});

test('停托跨标签：没有 IndexedDB 时只看本页手里的（加上广播补来的）：同一目标在保存就不发，别的目标照常登记', async () => {
  await withTabs(async ({ tab, stopOp, scope }) => {
    const tabA = await tab('who-1', () => null);
    const tabB = await tab('who-1', () => null);
    assert.equal(await tabA.claimScopeOp(stopOp('stop-a', 'manual')), undefined);
    await tick();
    assert.equal(scope(tabB)?.op.opId, 'stop-a', '乙从广播补上');
    assert.equal((await tabB.claimScopeOp(stopOp('stop-b', 'light')))?.opId, 'stop-a');
    assert.equal(tabB.get('stop-b'), undefined);
    assert.equal((await tabA.claimScopeOp(stopOp('stop-a2', 'light')))?.opId, 'stop-a', '本页自己在保存的也挡住');
    assert.equal(await tabB.claimScopeOp(stopOp('stop-b8', 'light', 't8')), undefined);
  });
});

test('停托跨标签：两页同一毫秒各发一条（没在库里抢到一起时）按 opId 定先后，两页都认同一条，不会各拿对方那条换掉自己的、两条一起被记成“被换掉”', async () => {
  await withTabs(async ({ idb, tab, stopOp, scope }) => {
    const tabA = await tab();
    const tabB = await tab();
    const at = Date.now();
    const x = { ...stopOp('stop-x', 'manual'), createdAt: at, updatedAt: at };
    const y = { ...stopOp('stop-y', 'light'), createdAt: at, updatedAt: at };
    tabA.upsert(x);
    tabB.upsert(y);
    await tick();
    await tick();
    for (const t of [tabA, tabB]) {
      assert.equal(scope(t).op.opId, 'stop-y', '同一毫秒 opId 大的算后发起');
      assert.equal(scope(t).state, 'saving');
    }
    assert.equal(tabA.get('stop-x'), undefined, '甲自己那条被换掉');
    assert.equal(tabB.get('stop-x'), undefined, '乙不收比自己那条早的');
    await tabA.flush();
    await tabB.flush();
    const [key] = await idb.keys();
    const env = await idb.get(key);
    assert.deepEqual(env.ops.map((o) => o.opId), ['stop-y'], '库里留下同一条');
    assert.deepEqual((env.ended ?? []).map((e) => [e.opId, e.phase]), [['stop-x', 'replaced']], '只有一条被换掉');
    const tabC = await tab();
    await tabC.pullShared();
    assert.equal(scope(tabC).op.opId, 'stop-y');
    assert.equal(scope(tabC).state, 'saving', '新开的页照样锁着');
  });
});

test('停托跨标签：锁从发起那一刻算，别的页很晚才补读也不续期；几个目标各自到点，没有新数据也能一个个放开', async () => {
  await withTabs(async ({ PO, tab, stopOp, scope }) => {
    const tabA = await tab();
    const op = stopOp('stop-late');
    tabA.upsert(op);
    tabA.apply('stop-late', 'posted');
    await tabA.flush();
    // 乙 76 秒后才补读到（错过了发送中转等回执那次通知）：这时甲早已放开，乙也不能重新锁上
    const tabB = await tab();
    await tabB.pullShared();
    assert.equal(tabB.get('stop-late').createdAt, op.createdAt, '截止时间随操作带过来');
    assert.equal(scope(tabB, op.createdAt + 76_000).state, 'unconfirmed');
    assert.equal(scope(tabB, op.createdAt + PO.SCOPE_SAVING_MS - 1).state, 'saving');

    // 两个目标，截止时间不同：到了第一个再算出第二个，都过了就不用再排
    const t1 = stopOp('stop-t1', 'manual', 'ta');
    const t2 = { ...stopOp('stop-t2', 'manual', 'tb'), createdAt: t1.createdAt + 30_000 };
    const ops = [t1, t2];
    assert.equal(PO.nextScopeLockEnd(ops, t1.createdAt), PO.scopeLockEnd(t1));
    assert.equal(PO.nextScopeLockEnd(ops, PO.scopeLockEnd(t1) + 50), PO.scopeLockEnd(t2));
    assert.equal(PO.nextScopeLockEnd(ops, PO.scopeLockEnd(t2) + 50), Infinity);
    assert.equal(PO.scopeOpOf(ops, 'topic', 'ta', PO.scopeLockEnd(t1) + 50).state, 'unconfirmed');
    assert.equal(PO.scopeOpOf(ops, 'topic', 'tb', PO.scopeLockEnd(t1) + 50).state, 'saving');
  });
});

test('停托跨标签：浏览器有 BroadcastChannel 却不让建（SecurityError）时照常初始化，切回前台从 IndexedDB 补', async () => {
  class Denied {
    constructor() {
      throw Object.assign(new Error('The operation is insecure.'), { name: 'SecurityError' });
    }
  }
  const realError = console.error;
  const logged = [];
  console.error = (...a) => logged.push(a);
  try {
    await withTabs(async ({ tab, stopOp, scope }) => {
      const tabA = await tab();
      const tabB = await tab();
      tabA.upsert(stopOp('stop-sec'));
      tabA.apply('stop-sec', 'posted');
      await tabA.flush();
      await tabB.pullShared();
      assert.equal(scope(tabB)?.op.opId, 'stop-sec');
    }, { channel: Denied });
  } finally {
    console.error = realError;
  }
  assert.ok(logged.some((a) => String(a[0]).includes('开不了')), '记一条日志');
});

test('停托锁接线：话题页、专项页的入口和设置页「托管范围」都按 useScopeSaving 锁住同一个目标，写“停托中…”，没等到确认写待确认', () => {
  const ctl = readSrc('cv', 'AutonomyScopeControl.tsx');
  assert.match(ctl, /const scope: ScopeSaving \| null = useScopeSaving\(\)\(opts\.kind, opts\.targetKey\);/u);
  assert.match(ctl, /const busy: boolean = sending \|\| scope\?\.state === 'saving';/u);
  assert.equal((ctl.match(/scope=\{act\.scope\}/gu) ?? []).length, 5, '五处托管面板都带上还没确认的那条');
  assert.match(ctl, /\{scope \? scopeWord\(scope\) : view\.statusLabel\}/u);
  assert.match(ctl, /\{scope \? \(\n\s+<p className="aut-sc-detail" data-testid=\{`\$\{kind\}-autonomy-detail`\} data-saving=\{scope\.state\}>\{scopeDetail\(scope, view\)\}<\/p>/u,
    '还没确认时面板正文换成在等确认，不写已停托');
  assert.equal((ctl.match(/title=\{chipTitle\(view, act\.scope\)\}/gu) ?? []).length, 3, '话题胶囊、手机入口、专项胶囊的悬停说明看同一个状态');
  assert.equal((ctl.match(/aria-label=\{chipAria\('(?:topic|project)', view, act\.scope\)\}/gu) ?? []).length, 3, '无障碍名称也看同一个状态');
  assert.doesNotMatch(ctl, /title=\{view\.detailText/u, '不再直接用按要改成的档位写的说明');
  assert.match(ctl, /if \(mode === curMode && scope\?\.state !== 'unconfirmed'\) \{/u, '待确认时再点同一档就是重发一次');
  const detail = ctl.slice(ctl.indexOf('export const scopeDetail'), ctl.indexOf('/** 胶囊、手机入口的悬停说明'));
  assert.doesNotMatch(detail, /已停托|已生效，|已保存/u, '在保存、待确认时的说法不承诺已停托');
  assert.match(detail, /等 Covey 确认后才生效/u);
  assert.match(detail, /还没等到 Covey 确认，不一定已生效/u);
  assert.match(ctl, /\}, \[ops, tick\]\);/u, '到点重画后再排下一个目标');
  const panel = readSrc('cv', 'settings', 'AutonomyScopePanel.tsx');
  assert.match(panel, /const scopeOf = useScopeSaving\(\);/u);
  assert.match(panel, /if \(refuseWhileSaving\(req\)\) return;/u, '确认信任档后发出前也再查一次');
  assert.match(panel, /if \(!editable \|\| busyKey \|\| refuseWhileSaving\(req\)\) return;/u);
  assert.equal((panel.match(/disabled=\{Boolean\(busyKey\) \|\| saving\}/gu) ?? []).length, 4, '专项和话题两行的档位与移除都锁');
  assert.match(panel, /disabled=\{busy \|\| !selected \|\| selSaving\}/u, '添加范围弹窗按选中的目标锁');
  assert.match(panel, /busy=\{Boolean\(busyKey\) \|\| \(pendingTrust !== null && scopeOf\(pendingTrust\.kind, pendingTrust\.id\)\?\.state === 'saving'\)\}/u, '信任确认弹窗按目标锁');
  // 发之前在库里抢这个目标（检查和登记在同一笔事务里），没抢到不发；抢到的那条就是 sendOp 发的那条（同一个 body）
  assert.match(panel, /const other: ScopeSaving \| null = await claimScopeSend\(qc, body\);\n\s+if \(other\) \{/u, '设置页发之前也抢');
  assert.ok(panel.indexOf('await claimScopeSend(qc, body)') < panel.indexOf('const r: OpResult = await sendOp(body, qc);'));
  assert.ok(ctl.indexOf('await claimScopeSend(qc, body)') < ctl.indexOf('const r: OpResult = await sendOp(body, qc);'), '话题页、专项页发之前抢');
  assert.match(ctl, /await pendingOps\.claimScopeOp\(pendingOpOf\(qc, body\)\)/u);
  for (const src of [ctl, panel]) assert.doesNotMatch(src, /savingInStore|savingScopeOp/u, '不再先读库判断、再在事务外登记');
  // 手机 ⋯ 面板、窄屏“更多”菜单和专项页的入口行：和胶囊一个说法，还没确认时不说已停托
  assert.equal((ctl.match(/chipLabel: scope \? scopeWord\(scope\) : view\?\.chipLabel \?\? ''/gu) ?? []).length, 2, '话题、专项摘要都先看还没确认的那条');
  for (const [file, want] of [['TopicPage.tsx', '{topicAutonomy.chipLabel}'], ['TopicHeadMore.tsx', '{topicAutonomy.chipLabel}'], ['ProjectOps.tsx', '{projAutonomy.chipLabel}'], ['ProjectPage.tsx', '{projAutonomy.chipLabel}']]) {
    const src = readSrc('cv', file);
    assert.ok(src.includes(want), `${file} 用摘要的 chipLabel`);
    assert.doesNotMatch(src, /Autonomy\.view\.chipLabel/u, `${file} 不再直接用按要改成的档位写的说法`);
  }
  const send = readSrc('cv', 'sendOp.ts');
  assert.match(send, /void pendingOps\.pullShared\(\)\.then\(\(\) => \{/u, '切回前台先补别的标签页的在途操作再查回执');
  assert.match(send, /if \(isSharedOp\(op\)\) await pendingOps\.pullShared\(\);\n\s+if \(!stillCurrent\(op\)\) return;/u, '查回执回来先补读库再核对');
});
