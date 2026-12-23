// 数据约定 v42（covey docs/web.md 账号与额度）：Covey 推的设置条目 quota 怎么理、表里每一格写什么和什么颜色、折起来的来源一行写什么、
// 侧栏胶囊什么时候出现，发件 quota_refresh 的校验。跑：npm run test:quota
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as Q from '../client/src/cv/quota.ts';
import * as QS from '../client/src/cv/quotaSelectors.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as S from '../server/modules/workbench/workbench.quota.ts';
import { CONTRACT_VERSION, OUTBOX_KINDS, QUOTA_ACTIONS, QUOTA_MODES, SETTINGS_KEYS, isSettingsKey } from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const read = (name) => readFileSync(join(CV, name), 'utf8');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机底栏、页头、共用的导航零件（T1171），接起来读 */
const shellSrc = () => ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map(read).join('\n');
// 2026-11-26 14:32（上海）
const NOW = Date.parse('2026-11-26T14:32:00+08:00') / 1000;
const at = (h, m = 0, days = 0) => Date.parse(`2026-11-26T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00+08:00`) / 1000 + days * 86400;

const win = (kind, left, over = {}) => ({ kind, label: kind === '5h' ? '5 小时' : '周', left, resets_at: at(19, 5), checked_at: NOW - 60, ...over });
const pool = (windows, over = {}) => ({ key: '', label: '', active: false, state: 'ok', available_at: null, windows, ...over });
const acct = (name, pools, over = {}) => ({ name, state: 'ok', available_at: null, pools, ...over });
const source = (over = {}) => ({
  id: 'gw', kind: 'gateway', title: 'Claude 网关', collected_at: NOW - 30, ttl: 600, stale_after: 600, read_at: NOW - 30, failing: false,
  usable: 7, total: 8, next_available_at: null, low: false, dry: false, expand: false, relogin: [], accounts: [], ...over,
});

test('新操作和新的设置条目网页认得：发件 quota_refresh，settings 的 quota', () => {
  assert.ok(OUTBOX_KINDS.includes('quota_refresh'));
  assert.ok(SETTINGS_KEYS.includes('quota'));
  assert.equal(isSettingsKey('quota'), true);
});

test('发件 quota_refresh：不带话题和专项，payload 是空的', () => {
  assert.deepEqual(S.quotaRefreshShape({}, '', ''), { ok: true });
  assert.match(S.quotaRefreshShape({}, 't1', '').error, /不带 topic_key/u);
  assert.match(S.quotaRefreshShape({}, '', 'p1').error, /不带 topic_key/u);
  assert.match(S.quotaRefreshShape({ all: true }, '', '').error, /空的/u);
});

test('Covey 推来的条目理成页面要的形状：读不到是 null 不是 0，坏的字段当没有，只留 https 链接和像邮箱的登录', () => {
  assert.equal(S.quotaOf(null), undefined);
  assert.equal(S.quotaOf([]), undefined);
  assert.deepEqual(S.quotaOf({ sources: [] }).sources, []); // 没有来源也照给：页面据此收起这一页
  const d = S.quotaOf({
    at: NOW, read_at: NOW, relogin: [{ source: 'VPS', name: 'V2' }, { name: '' }, 5],
    refresh: { at: NOW - 100, busy: true, cooldown: 300 },
    sources: [
      { id: 'agy', kind: 'agy', title: 'agy', collected_at: NOW, ttl: 600, stale_after: 3600, accounts: [
        { name: '主号', login: 'main@example.com', state: 'ok', pools: [{ key: 'gemini', label: 'Gemini', active: true, state: 'ok', windows: [
          { kind: '5h', label: '5 小时', left: null }, { kind: '7d', left: 3 }, { kind: 'weird', left: 0.5 }, 7] }] },
        { name: '副号', login: 'not an email', state: 'nope', pools: [] }, { login: 'x@example.com' }] },
      { id: 'gw', kind: 'mystery', title: '', link: 'http://insecure.example.com', failing: 'yes', accounts: 'many' }, 'nope'],
  });
  assert.equal(d.sources.length, 2);
  const [agy, gw] = d.sources;
  assert.equal(agy.accounts.length, 2); // 没有名字的号丢掉
  const [main, spare] = agy.accounts;
  assert.equal(main.login, 'main@example.com');
  assert.equal(spare.login, undefined); // 不像邮箱的不留
  assert.equal(spare.state, 'unknown');
  assert.deepEqual(main.pools[0].windows.map((w) => [w.kind, w.left]), [['5h', null], ['7d', 1], ['other', 0.5]]);
  assert.equal(main.pools[0].active, true);
  assert.equal(gw.kind, 'command');
  assert.equal(gw.title, 'gw');
  assert.equal(gw.link, undefined);
  assert.equal(gw.failing, false);
  assert.deepEqual(gw.accounts, []);
  assert.deepEqual(d.relogin, [{ source: 'VPS', name: 'V2' }]);
  assert.deepEqual(d.refresh, { at: NOW - 100, busy: true, cooldown: 300 });
  assert.equal(S.quotaOf({ sources: [{ id: 'x', link: 'https://ops.example.com/a' }] }).sources[0].link, 'https://ops.example.com/a');
  const many = S.quotaOf({ sources: Array.from({ length: 30 }, (_, i) => ({ id: `s${i}` })) });
  assert.equal(many.sources.length, S.QUOTA_MAX.sources);
});

test('时刻怎么写：上海时间的几月几号几点几分，当天、明天、周窗口、过去的别的天一个写法（主人 11-27）', () => {
  assert.equal(Q.whenWords(at(19, 5)), '11 月 26 日 19:05');
  assert.equal(Q.whenWords(at(3, 30, 1)), '11 月 27 日 03:30'); // 不写“明天”、不写周几
  assert.equal(Q.whenWords(at(8, 0, 2)), '11 月 28 日 08:00');
  assert.equal(Q.whenWords(at(0, 1, 7)), '12 月 3 日 00:01');
  assert.equal(Q.whenWords(at(9, 0, 20)), '12 月 16 日 09:00');
  assert.equal(Q.whenWords(at(22, 0, -1)), '11 月 25 日 22:00');
  assert.equal(Q.whenWords(0), '');
  assert.equal(Q.agoWords(NOW - 6 * 3600, NOW), '6 小时前');
  assert.equal(Q.agoWords(NOW - 20, NOW), '刚刚');
});

test('leftWords 剩余时长四舍五入进位：不写出“60 分钟”“2 小时 60 分”“1 天 24 小时”', () => {
  assert.equal(Q.leftWords(NOW, NOW), '');
  assert.equal(Q.leftWords(NOW + 45, NOW), '剩不到 1 分钟');
  assert.equal(Q.leftWords(NOW + 18 * 60, NOW), '剩约 18 分钟');
  assert.equal(Q.leftWords(NOW + 59 * 60 + 50, NOW), '剩约 1 小时');
  assert.equal(Q.leftWords(NOW + 2 * 3600 + 15 * 60, NOW), '剩约 2 小时 15 分');
  assert.equal(Q.leftWords(NOW + 2 * 3600 + 59 * 60 + 40, NOW), '剩约 3 小时');
  assert.equal(Q.leftWords(NOW + 23 * 3600 + 59 * 60 + 40, NOW), '剩约 1 天');
  assert.equal(Q.leftWords(NOW + 86400 + 23 * 3600 + 2000, NOW), '剩约 2 天');
});

test('跨零点、跨月、跨年：几月几号几点几分都是上海的，半夜写 00:00 不写 24:00', () => {
  const sh = (iso) => Date.parse(`${iso}+08:00`) / 1000;
  assert.equal(Q.whenWords(sh('2026-11-27T00:00:00')), '11 月 27 日 00:00');
  assert.equal(Q.whenWords(sh('2026-12-01T08:00:00')), '12 月 1 日 08:00');
  assert.equal(Q.whenWords(sh('2027-01-01T03:00:00')), '1 月 1 日 03:00');
  assert.equal(Q.whenWords(sh('2026-12-31T23:59:00')), '12 月 31 日 23:59');
  assert.equal(Q.whenWords(Date.parse('2026-11-26T16:00:00Z') / 1000 + 3720), '11 月 27 日 01:02'); // UTC 还是 26 日，上海已是 27 日
});

test('用完的格、侧栏胶囊、标题行的读数时刻：同一个写法', () => {
  const s = source();
  const out = (back) => Q.cellOf(s, pool([], { state: 'spent', available_at: back }), '5h', NOW).at;
  assert.equal(out(at(23, 20)), '11 月 26 日 23:20 恢复');
  assert.equal(out(at(8, 0, 1)), '11 月 27 日 08:00 恢复');
  assert.equal(out(at(15, 2, 7)), '12 月 3 日 15:02 恢复');
  const bar = Q.cellOf(s, pool([win('7d', 0.6, { resets_at: at(9, 0, 4) })]), '7d', NOW);
  assert.equal(bar.at, '11 月 30 日 09:00'); // 没用完：只写重置时刻
  const dry = (back) => ({ at: NOW, read_at: NOW, relogin: [], refresh: { at: 0, busy: false, cooldown: 300 },
    sources: [source({ title: 'agy', low: true, dry: true, next_available_at: back })] });
  assert.equal(Q.capsuleOf(dry(at(8, 0, 1))), 'agy 额度见底 · 11 月 27 日 08:00 恢复');
  assert.equal(Q.readWords(dry(0)), '11 月 26 日 14:32');
});

test('恢复时刻与倒计时独享满宽底行：数字等宽、不裁剪“12 月 31 日 15:02 恢复”；手机端单列堆叠；侧栏胶囊时刻整块换行', () => {
  const css = read('quota.css');
  const foot = css.match(/\.cv \.mq-g-foot\s*\{([^}]*)\}/u)?.[1] ?? '';
  assert.ok(foot, 'quota.css 须定义满宽底行 .mq-g-foot');
  assert.match(foot, /font-variant-numeric:\s*tabular-nums/u);
  assert.match(foot, /flex-wrap:\s*wrap/u);
  assert.doesNotMatch(foot, /text-overflow:\s*ellipsis/u, '恢复时刻底行严禁省略号截断');
  assert.doesNotMatch(foot, /overflow:\s*hidden/u, '恢复时刻底行严禁裁剪溢出');
  const phone = css.slice(css.indexOf('@media (max-width: 767px)'));
  assert.match(phone, /\.cv \.mq-row,\s*\.cv \.mq-row\.has-act\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/u);
  assert.match(phone, /\.cv \.mq-gauges,\s*\.cv \.mq-dual-row,\s*\.cv \.mq-skel-row\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/u);
  assert.match(css, /\.cv \.qcap-w\s*\{[^}]*white-space:\s*nowrap/u);
  assert.match(shellSrc(), /capsule\.split\(' · '\)[\s\S]*?className="qcap-w"/u);
});

test('一格：百分比、细条、时刻；剩余不到 20% 红；用完写“用完”和“几月几号几点几分 恢复”；读不到写“—”', () => {
  const s = source();
  const ok = Q.cellOf(s, pool([win('5h', 0.64, { resets_at: at(19, 5) })]), '5h', NOW);
  assert.deepEqual([ok.kind, ok.pct, ok.at, ok.tight, ok.stale], ['bar', 64, '11 月 26 日 19:05', false, false]);
  const week = Q.cellOf(s, pool([win('7d', 0.71, { resets_at: at(9, 0, 1) })]), '7d', NOW);
  assert.equal(week.at, '11 月 27 日 09:00');
  const tight = Q.cellOf(s, pool([win('5h', 0.12)]), '5h', NOW);
  assert.deepEqual([tight.kind, tight.pct, tight.tight], ['bar', 12, true]);
  assert.equal(Q.cellOf(s, pool([win('5h', 0.2)]), '5h', NOW).tight, false); // 正好 20% 不红
  const out = Q.cellOf(s, pool([win('5h', 0, { resets_at: at(17, 10) })], { state: 'spent', available_at: at(17, 10) }), '5h', NOW);
  assert.deepEqual([out.kind, out.pct, out.at, out.tight], ['out', 0, '11 月 26 日 17:10 恢复', false]);
  const none = Q.cellOf(s, pool([win('5h', null)]), '5h', NOW);
  assert.deepEqual([none.kind, none.pct, none.at], ['none', null, '']); // 读不到：不画条、不写 0
  assert.equal(Q.cellOf(s, pool([]), '7d', NOW).kind, 'none');
  assert.equal(Q.cellOf(s, pool([win('5h', 1)], { state: 'ok' }), '7d', NOW).kind, 'none'); // 没有这个窗口
});

test('号 state 是用完而读数里没有哪个窗口为 0：写在 5 小时那一列；读数里为 0 的窗口写在它那一列', () => {
  const s = source();
  const spent = pool([], { state: 'spent', available_at: at(17, 10) });
  assert.equal(Q.cellOf(s, spent, '5h', NOW).at, '11 月 26 日 17:10 恢复');
  assert.equal(Q.cellOf(s, spent, '7d', NOW).kind, 'none');
  const weekOut = pool([win('5h', 0.6), win('7d', 0, { resets_at: at(9, 0, 2) })], { state: 'spent', available_at: at(9, 0, 2) });
  assert.equal(Q.cellOf(s, weekOut, '5h', NOW).kind, 'bar');
  assert.equal(Q.cellOf(s, weekOut, '7d', NOW).at, '11 月 28 日 09:00 恢复');
});

test('旧读数数字灰、悬停说多旧；已重置还没有新读数写“—”；太旧的来源整份写“—”；读取没成功的灰', () => {
  const agy = source({ kind: 'agy', stale_after: 3600 });
  const old = Q.cellOf(agy, pool([win('7d', 0.93, { checked_at: NOW - 6 * 3600, resets_at: at(9, 0, 2) })]), '7d', NOW);
  assert.deepEqual([old.kind, old.stale], ['bar', true]);
  assert.match(old.title, /6 小时前的读数（11 月 26 日 08:32）/u);
  assert.equal(Q.cellOf(agy, pool([win('5h', 1, { checked_at: NOW - 600 })]), '5h', NOW).stale, false); // 10 分钟前不算旧
  const reset = Q.cellOf(agy, pool([win('5h', 0.3, { checked_at: at(10), resets_at: at(13) })]), '5h', NOW);
  // 已重置还没有新读数：数字写“—”，时刻那里写“已重置”，悬停说几点重置、重置前剩多少（不再是一格什么都没有）
  assert.deepEqual([reset.kind, reset.at, reset.title], ['none', '已重置', '11 月 26 日 13:00 已重置，还没有新读数（重置前剩 30%）']);
  const stale = source({ collected_at: NOW - 3000, ttl: 600 });
  const gone = Q.cellOf(stale, pool([win('5h', 0.5, { checked_at: NOW - 3000 })]), '5h', NOW);
  assert.equal(gone.kind, 'none'); // 超过两倍 ttl
  assert.equal(gone.title, '读数停在 11 月 26 日 13:42（50 分钟前），太旧不显示');
  const failing = source({ failing: true });
  assert.equal(Q.cellOf(failing, pool([win('5h', 0.5)]), '5h', NOW).stale, true);
});

test('同一种窗口有几个取剩得最少的', () => {
  const p = pool([win('7d', 0.9), win('7d', 0.3, { label: 'Fable 周' }), win('5h', 0.5)]);
  assert.equal(Q.pickWindow(p, '7d').left, 0.3);
  assert.equal(Q.pickWindow(pool([win('7d', null), win('7d', 0.4)]), '7d').left, 0.4);
  assert.equal(Q.pickWindow(pool([]), '5h'), null);
});

test('号的名字：登录邮箱完整写出来，读不到才用名字；要重新登录、暂停、到期是整行的话', () => {
  assert.equal(Q.nameOf(acct('主号', [], { login: 'main@example.com' })), 'main@example.com');
  assert.equal(Q.nameOf(acct('主号', [])), '主号');
  assert.equal(Q.rowNote(acct('V2', [], { state: 'login_required' })), '要重新登录');
  assert.equal(Q.rowNote(acct('V2', [], { state: 'paused' })), '已暂停');
  assert.equal(Q.rowNote(acct('V2', [], { state: 'expired' })), '已到期');
  assert.equal(Q.rowNote(acct('V2', [pool([win('5h', 0.5)])])), '');
  assert.equal(Q.accountActive(acct('a', [pool([], { key: 'gemini', active: true })])), true);
  assert.equal(Q.accountActive(acct('a', [pool([], { key: 'gemini', active: true }), pool([], { key: '3p' })])), false); // 两个池：蓝点在池名前
});

test('折起来的来源：各列取平均，k/n 个能用，有冷却或低额度的号时一个红点；展开的别的来源写“N 个号”，agy 写“用完自动顺延”', () => {
  const accounts = [
    acct('A1', [pool([win('5h', 0.78), win('7d', 0.9)])]),
    acct('A2', [pool([win('5h', 0.22), win('7d', 0.5)])]),
    acct('A3', [pool([win('5h', null), win('7d', 0.1)])]),
    acct('A4', [pool([], { state: 'cooling', available_at: at(15) })], { state: 'cooling' }),
    acct('A5', [], { state: 'login_required' }),
  ];
  const s = source({ accounts });
  const five = Q.avgCell(s, '5h', NOW);
  // (78 + 22 + 0 冷却 + 0 要重新登录) / 4：用不了的号按 0，读不到的（A3 的 5 小时）不算
  assert.deepEqual([five.kind, five.pct, five.at], ['bar', 25, '4 个号平均']);
  assert.match(five.title, /^4 个号的5 小时剩余平均：（78\+22\+0\+0）÷ 4 ≈ 25%/u);
  assert.match(five.title, /按 0 算：A4 冷却中，11 月 26 日 15:00 恢复；A5 要重新登录/u);
  assert.match(five.title, /没算进去：A3 读不到/u);
  const week = Q.avgCell(s, '7d', NOW);
  assert.deepEqual([week.pct, week.at], [30, '5 个号平均']); // (90 + 50 + 10 + 0 + 0) / 5
  assert.equal(Q.avgCell(source({ accounts: [] }), '5h', NOW).kind, 'none');
  assert.equal(Q.avgCell(source({ accounts, collected_at: NOW - 3000 }), '5h', NOW).kind, 'none'); // 来源太旧：不拿旧状态算出个 0%
  assert.equal(Q.sourceWarn(s, NOW), true);
  assert.equal(Q.sourceWarn(source({ accounts: [acct('A1', [pool([win('5h', 0.78), win('7d', 0.9)])])] }), NOW), false);
  assert.equal(Q.groupNote(s, false), '7/8 个可用');
  assert.equal(Q.groupNote(s, true), '7/8 个可用'); // 网关展开了也写几个可用
  assert.equal(Q.groupNote(source({ kind: 'command', accounts }), true), '5 个号');
  assert.equal(Q.groupNote(source({ kind: 'agy', accounts: [acct('a', []), acct('b', [])] }), true), '2 个号 · 用完自动切换');
  // v62：账号池按 Covey 说的 rotates 认，不看 kind；旧 Covey 不推 rotates 时才按 kind 为 agy 认
  assert.equal(Q.groupNote(source({ kind: 'command', rotates: true, accounts: [acct('a', [])] }), true), '1 个号 · 用完自动切换');
  assert.equal(Q.groupNote(source({ kind: 'agy', rotates: false, accounts: [acct('a', []), acct('b', [])] }), true), '2 个号');
  assert.equal(Q.isOpen(source({ expand: true }), undefined), true);
  assert.equal(Q.isOpen(source({ expand: true }), false), false); // 点过的听点的
  assert.equal(Q.isOpen(source(), undefined), false);
});

test('侧栏胶囊：只在某个来源整体见底或有号要重新登录时出现，否则空串；设置页签只在认 quota_refresh 且有来源时出现', () => {
  const fine = { at: NOW, read_at: NOW, relogin: [], sources: [source()], refresh: { at: 0, busy: false, cooldown: 300 } };
  assert.equal(Q.capsuleOf(fine), '');
  assert.equal(Q.capsuleOf(null), '');
  const dry = { ...fine, sources: [source({ title: 'agy', low: true, dry: true, next_available_at: at(17, 10) })] };
  assert.equal(Q.capsuleOf(dry), 'agy 额度见底 · 11 月 26 日 17:10 恢复');
  assert.equal(Q.capsuleOf({ ...fine, sources: [source({ title: 'agy', low: true })] }), 'agy 额度见底'); // 能用的号只是剩得少：没有恢复时刻
  const login = { ...fine, relogin: [{ source: '我的 VPS', name: 'V2' }, { source: '我的 VPS', name: 'V3' }, { source: 'agy', name: 'a@example.com' }] };
  assert.equal(Q.capsuleOf(login), '我的 VPS 有 2 个号要重新登录');
  assert.equal(Q.capsuleOf({ ...login, sources: [source({ low: true, title: 'X' })] }), 'X 额度见底'); // 两样都有：先说见底
  assert.equal(Q.reloginLine(login), '我的 VPS · V2 要重新登录；我的 VPS · V3 要重新登录；agy · a@example.com 要重新登录');
  const r = { rev: '1', data: fine, at: '' };
  assert.equal(Q.quotaOn(undefined, r), false); // 旧 Covey 没有 ops
  assert.equal(Q.quotaOn(['say', 'upgrade'], r), false);
  assert.equal(Q.quotaOn(['say', 'quota_refresh'], null), false);
  assert.equal(Q.quotaOn(['say', 'quota_refresh'], { ...r, data: { ...fine, sources: [] } }), false); // 来源都没了：收起
  assert.equal(Q.quotaOn(['say', 'quota_refresh'], r), true);
  assert.equal(Q.readWords(fine), '11 月 26 日 14:32');
  assert.equal(Q.readWords({ ...fine, read_at: 0 }), '');
});

test('发出 quota_refresh 或 quota_account 以后重取 quota 条目', () => {
  assert.deepEqual(K.pullPlan({ kind: 'quota_refresh', payload: {} }), { all: [{ t: 'quota' }], follow: [{ t: 'quota' }] });
  assert.deepEqual(K.pullPlan({ kind: 'quota_account', payload: { source: 'agy', action: 'auto' } }), { all: [{ t: 'quota' }], follow: [{ t: 'quota' }] });
  assert.equal(K.pullId({ t: 'quota' }), 'quota');
});

test('页面接线（方案 A 同表整合）：刷新与账号操作均走发件，仅在支持 quota_account 且来源开放 actions 时挂行尾菜单与模式条；设置页和侧栏只在认 quota_refresh 时取条目', () => {
  const panel = read('Quota.tsx');
  const controls = read('QuotaControls.tsx');
  assert.match(panel, /kind: 'quota_refresh', payload: \{\}/u);
  assert.match(panel, /useOutboxOp\('quota:refresh'\)/u);
  assert.match(panel, /useOutboxOp\('quota:account'\)/u);
  assert.match(panel, /kind: 'quota_account'/u);
  assert.match(panel, /disabled=\{busy\}/u);
  assert.equal(panel.includes('查全部账号'), false, '不放易触发风控的「查全部账号」批量探测按钮');
  assert.equal(controls.includes('查全部账号'), false);
  assert.match(panel, /<span>运维台<\/span>\s*<ExternalLink/u);
  assert.match(panel, /createInFlightLock\(/u);
  assert.match(panel, /selectQuotaSourceControls\(ops,/u);
  assert.match(panel, /data-testid="quota-modebar"/u);
  assert.match(panel, /data-testid="quota-single-note"/u);
  assert.match(panel, /data-testid="quota-receipt"/u);
  assert.match(controls, /variant="brand"/u);
  assert.equal((controls.match(/variant="brand"/gu) ?? []).length, 2, '桌面 Dialog 与手机 Sheet 各只保留一颗主按钮');
  assert.match(controls, /保留旧号容灾/u);
  assert.match(controls, /同机多号接力可能被谷歌关联/u);
  assert.match(panel, /rel="noopener noreferrer"/u); // 运维台链接
  const qcss = read('quota.css');
  assert.match(qcss, /\.cv \.mq-link\s*\{[^}]*display:\s*inline-flex;[^}]*align-items:\s*center/u);
  assert.match(qcss, /\.cv \.mq-link svg\s*\{[^}]*flex:\s*none/u);
  const settings = read('Settings.tsx');
  assert.match(settings, /canDo\(snap\?\.data\.ops, 'quota_refresh'\)/u);
  assert.match(settings, /useQuota\(quotable\)/u);
  const shell = shellSrc();
  assert.match(shell, /canDo\(ops, 'quota_refresh'\)/u);
  assert.match(shell, /useQuota\(on\)/u);
  assert.match(shell, /to="\/settings\/quota"/u);
});

test('窄条侧栏（收起）：同一个 capsule 条件，带红点的图标，悬停是胶囊那一句，点了到设置 → 账号与额度；不放进底部（那里是设置和深浅色）', () => {
  const shell = shellSrc();
  const mini = shell.match(/\{capsule && mini \? \(\s*<Link to="\/settings\/quota" className="qcap-mini" title=\{capsule\} aria-label=\{capsule\}>[\s\S]*?<\/Link>\s*\) : null\}/u);
  assert.ok(mini, '窄条的标记：条件、链接、悬停和读屏文字都是 capsule');
  assert.match(mini[0], /<i aria-hidden="true" \/>/u, '红点');
  assert.match(shell, /\{capsule && !mini \? \(/u, '展开时的胶囊仍在');
  const foot = shell.slice(shell.indexOf('className="sidefoot"'));
  assert.equal(foot.slice(0, foot.indexOf('</aside>')).includes('qcap'), false, '底部没有额度标记');
  const css = read('quota.css');
  const rule = css.match(/\.cv \.qcap-mini\s*\{([^}]*)\}/u)?.[1] ?? '';
  assert.match(rule, /width:\s*40px/u, '和窄条里别的图标位同宽，56px 的窄条（padding 6）放得下');
  assert.match(css, /\.cv \.qcap-mini i\s*\{[^}]*position:\s*absolute/u);
  // 条件和展开时的胶囊一样：capsuleOf 给空串就不画
  assert.equal(Q.capsuleOf({ at: NOW, read_at: NOW, relogin: [], sources: [source()], refresh: { at: 0, busy: false, cooldown: 300 } }), '');
});

// 用户 11-29 的截图（T974）：Max-5x-8 周额度用完、不能用，5 小时窗口本身还剩 100%。
// 原来 5 小时平均把它当 100% 算（(100+44+80+100+73+25)/6≈70%），周平均却按 0 算（38%），两列口径不一样。
const shot = () => {
  const w5 = (left, over = {}) => win('5h', left, { label: '5 小时', ceiling: 0.98, ...over });
  const w7 = (left, over = {}) => win('7d', left, { label: '周', ceiling: 0.99, resets_at: at(19, 59, 4), ...over });
  const fable = (left) => win('7d', left, { label: 'Fable 周', resets_at: at(19, 59, 4), checked_at: NOW - 5 * 3600 });
  const one = (name, windows, over = {}) => acct(name, [pool(windows, over)], over);
  return source({
    usable: 5, total: 6, accounts: [
      one('Max-5x-4', [w5(1, { resets_at: undefined, checked_at: NOW - 25 * 60 }), w7(0.09, { checked_at: NOW - 25 * 60 }), fable(0.56)]),
      one('Max-5x-7', [w5(0.44), w7(0.45), fable(0.86)]),
      one('Max-5x-6', [w5(0.8), w7(0.75), fable(1)]),
      one('Max-5x-8', [w5(1, { resets_at: undefined }), w7(0.01, { resets_at: at(2, 59, 5) }), fable(0.77)], { state: 'spent', available_at: at(3, 2, 5) }),
      one('Max-5x-9', [w5(0.73), w7(0.06), fable(0.53)]),
      one('Max-5x-10', [w5(0.25), w7(0.9), fable(1)]),
    ],
  });
};

test('截图那组：用完的号 5 小时按 0 算进平均，两列一个口径；悬停写出算式', () => {
  const s = shot();
  const five = Q.avgCell(s, '5h', NOW);
  assert.deepEqual([five.pct, five.at], [54, '6 个号平均']); // (100+44+80+0+73+25)/6
  assert.match(five.title, /（100\+44\+80\+0\+73\+25）÷ 6 ≈ 54%/u);
  assert.match(five.title, /按 0 算：Max-5x-8 周用完，12 月 1 日 03:02 恢复/u);
  const week = Q.avgCell(s, '7d', NOW);
  assert.deepEqual([week.pct, week.at], [38, '6 个号平均']); // (9+45+75+0+6+90)/6 = 37.5
  assert.match(week.title, /（9\+45\+75\+0\+6\+90）÷ 6/u);
  assert.equal(Q.usableTitle(s), '现在用不了的号\nMax-5x-8：周用完，12 月 1 日 03:02 恢复');
});

test('用不了的号：另一列只是窗口本身的读数，灰、不红，悬停说为什么、平均里按 0；用完那一列照旧写恢复时刻', () => {
  const s = shot();
  const a = s.accounts[3];
  const five = Q.cellOf(s, a.pools[0], '5h', NOW, a);
  assert.deepEqual([five.kind, five.pct, five.off, five.tight, five.at], ['bar', 100, true, false, '未开始计时']);
  assert.match(five.title, /^当前不可用（周用完，12 月 1 日 03:02 恢复），仅展示窗口原始读数，均值按 0 计入/u);
  const week = Q.cellOf(s, a.pools[0], '7d', NOW, a);
  assert.deepEqual([week.kind, week.at, week.off], ['out', '12 月 1 日 03:02 恢复', false]);
  assert.equal(Q.accountWarn(s, a, NOW), true);
  // 能用的号不灰；不传号（旧调用）也照旧
  const ok = s.accounts[1];
  assert.equal(Q.cellOf(s, ok.pools[0], '5h', NOW, ok).off, false);
  assert.equal(Q.cellOf(s, a.pools[0], '5h', NOW).off, false);
});

test('一格的悬停：同一种窗口都列出来（周、Fable 周），重置时刻、停派线；没开始计时的窗口写“未开始计时”', () => {
  const s = shot();
  const a = s.accounts[0];
  const week = Q.cellOf(s, a.pools[0], '7d', NOW, a);
  assert.equal(week.pct, 9); // 取剩得最少的
  const lines = week.title.split('\n');
  assert.equal(lines[0], '周 剩 9%，11 月 30 日 19:59 重置，用到 99% 停派');
  assert.equal(lines[1], 'Fable 周 剩 56%，11 月 30 日 19:59 重置');
  assert.match(lines[2], /^25 分钟前的读数/u);
  const five = Q.cellOf(s, a.pools[0], '5h', NOW, a);
  assert.deepEqual([five.pct, five.at, five.stale], [100, '未开始计时', true]);
  assert.match(five.title, /尚未开始计时/u);
  // 用过一点、来源没给重置时刻：不写“未开始计时”
  assert.equal(Q.cellOf(s, pool([win('5h', 0.5, { resets_at: undefined })]), '5h', NOW).at, '');
});

test('来源读不到时组名下一行说清楚：读数停在几点和原因；只是上次没读到也说；读得好好的什么都不写', () => {
  assert.equal(Q.sourceAlert(source(), NOW), '');
  assert.equal(Q.sourceAlert(source({ failing: true, why: 'HTTP 404', collected_at: NOW - 400 }), NOW), '上次读取失败 · HTTP 404，数据停留在 11 月 26 日 14:25');
  assert.equal(Q.sourceAlert(source({ failing: true, why: '连不上：URLError', collected_at: NOW - 3000 }), NOW),
    '读数停在 11 月 26 日 13:42（50 分钟前） · 连不上：URLError');
  assert.equal(Q.sourceAlert(source({ collected_at: NOW - 3000 }), NOW), '读数停在 11 月 26 日 13:42（50 分钟前）'); // 没在失败：Covey 没去读（比如 Bridge 停着）
  assert.equal(Q.sourceAlert(source({ failing: true, why: '', collected_at: 0, total: 0 }), NOW), '读取失败');
  assert.equal(Q.groupNote(source({ failing: true, total: 0 }), false), ''); // 原因在 sourceAlert，不重复写“读不到”
  // 服务端：原因只在 failing 时留，最多 60 字
  const d = S.quotaOf({ sources: [{ id: 'gw', failing: true, why: 'x'.repeat(80) }, { id: 'ok', failing: false, why: 'stale' }, { id: 'old' }] });
  assert.deepEqual(d.sources.map((x) => x.why.length), [60, 0, 0]);
});

test('v84 来源自己附带的提醒：warning 灰字一行；降级没说什么写“来源暂时降级”；数是上次留下的接“读数停在几点”；和红字重复的不写', () => {
  assert.equal(Q.sourceNotice(source(), NOW), ''); // 旧 Covey 不推这三项：什么都不写
  assert.equal(Q.sourceNotice(source({ status: 'ok', warning: '令牌 1 小时后过期' }), NOW), '令牌 1 小时后过期');
  assert.equal(Q.sourceNotice(source({ status: 'degraded', warning: '' }), NOW), '来源暂时降级');
  assert.equal(Q.sourceNotice(source({ status: 'degraded', warning: '额度接口 503，去控制台看', stale: true, collected_at: NOW - 400 }), NOW),
    '额度接口 503，去控制台看 · 读数停在 11 月 26 日 14:25');
  // 红字已经说了几点、原因的：不再重复
  assert.equal(Q.sourceNotice(source({ status: 'error', failing: true, why: 'HTTP 401', warning: 'HTTP 401', stale: true }), NOW), '');
  assert.equal(Q.sourceNotice(source({ status: 'error', failing: true, why: 'HTTP 401', warning: '个人密钥过期，换一个', stale: true }), NOW),
    '个人密钥过期，换一个');
  assert.equal(Q.sourceNotice(source({ status: 'degraded', warning: '慢', stale: true, collected_at: NOW - 3000 }), NOW), '慢'); // 太旧：红字写了读数停在几点
  // 留下来的旧读数和读取失败一样变灰，悬停说是降级
  const a = acct('A1', [pool([win('5h', 0.6)])]);
  const c = Q.cellOf(source({ stale: true, status: 'degraded' }), a.pools[0], '5h', NOW, a);
  assert.equal(c.stale, true);
  assert.match(c.title, /最近一次读取降级/u);
  assert.equal(Q.cellOf(source(), a.pools[0], '5h', NOW, a).stale, false);
  // 服务端：只认三种 status，旧 Covey 不推时按 failing 补；warning 最多 160 字；stale 只认 true
  const d = S.quotaOf({ sources: [
    { id: 'a', status: 'degraded', warning: 'w'.repeat(200), stale: true }, { id: 'b', failing: true, status: 'weird' }, { id: 'c', stale: 'yes' }] });
  assert.deepEqual(d.sources.map((x) => [x.status, x.warning.length, x.stale]), [['degraded', 160, true], ['error', 0, false], ['ok', 0, false]]);
  // 接线：统一在节内满宽横幅（或满额收敛条）展示，长串任意处折行不挤左列
  const panel = read('Quota.tsx');
  assert.match(panel, /<div className="mq-banner" data-testid="quota-notice">/u);
  assert.match(panel, /<span data-testid="quota-notice"> · \{notice\}<\/span>/u);
  assert.match(read('quota.css'), /\.cv \.mq-banner\s*\{[^}]*overflow-wrap:\s*anywhere/u);
});

test('页面接线：格子传号进去（用不了的号才灰）、组内告警横幅、取不到时说会再取并支持重试', () => {
  const panel = read('Quota.tsx');
  assert.match(panel, /cellOf\(s, p0, k, now, a\)/u);
  assert.match(panel, /sourceAlert\(s, now\)/u);
  assert.match(panel, /className="mq-banner is-err"/u);
  assert.deepEqual(Q.COL_HEAD, { '5h': '5 小时剩余', '7d': '周剩余', day: '日剩余', other: '剩余' });
  assert.match(panel, /q\.isError \? '加载额度失败，30 秒后自动重试'/u);
  assert.match(read('Settings.tsx'), /tab === QUOTA_TAB\.key && quotable && \(qt\.isLoading \|\| \(qt\.isError && !qt\.data\)\)/u);
  assert.match(read('quota.css'), /\.cv \.mq-g-num\.off,\s*\.cv \.mq-g-num\.is-stale\s*\{[^}]*color:\s*var\(--ui-ink-3\)/u);
});

test('日窗口（每个模型一份每日额度）：一格照样写剩余、细条、几点重置；用完写“用完”和恢复时刻，悬停说“今日额度用完”', () => {
  const s = source({ kind: 'command', pooled: false, expand: true });
  const day = (left, over = {}) => ({ kind: 'day', label: '今日', left, resets_at: at(0, 0, 1), checked_at: NOW - 60, ...over });
  const ok = Q.cellOf(s, pool([day(0.6)]), 'day', NOW);
  assert.deepEqual([ok.kind, ok.pct, ok.at, ok.tight], ['bar', 60, '11 月 27 日 00:00', false]);
  assert.match(ok.title, /^今日 剩 60%，11 月 27 日 00:00 重置/u);
  const spent = pool([day(0)], { state: 'spent', available_at: at(0, 0, 1) });
  const out = Q.cellOf(s, spent, 'day', NOW);
  assert.deepEqual([out.kind, out.at], ['out', '11 月 27 日 00:00 恢复']);
  assert.equal(Q.offWords(acct('m', [spent], { state: 'spent', available_at: at(0, 0, 1) }), spent), '今日额度用完，11 月 27 日 00:00 恢复');
  // 只有日窗口、读数里也没写哪个用完：写在日那一列，不写到它没有的 5 小时
  const bare = pool([day(null)], { state: 'spent', available_at: at(0, 0, 1) });
  assert.equal(Q.cellOf(s, bare, 'day', NOW).kind, 'out');
  assert.equal(Q.cellOf(s, bare, '5h', NOW).kind, 'none');
  assert.equal(Q.accountWarn(s, acct('m', [pool([day(0.1)])]), NOW), true); // 剩不到 20% 也有红点
});

test('几张表：5 小时、周的来源照旧一张；只有日窗口的来源另一张，表头是“日剩余”；agy、网关、没有窗口的来源都在第一张', () => {
  const day = (left) => ({ kind: 'day', label: '今日', left, resets_at: at(0, 0, 1) });
  const gw = source({ id: 'gw', accounts: [acct('A1', [pool([win('5h', 0.5), win('7d', 0.5)])])] });
  const models = source({ id: 'models', kind: 'command', pooled: false, accounts: [acct('pro-model', [pool([day(0.14)])])] });
  const empty = source({ id: 'vps', kind: 'command', accounts: [] });
  const agy = source({ id: 'agy', kind: 'agy', accounts: [acct('主号', [pool([day(0.5)])])] });
  assert.deepEqual(Q.colsOf(models), ['day']);
  assert.deepEqual(Q.colsOf(empty), ['5h', '7d']);
  assert.deepEqual(Q.colsOf(agy), ['5h', '7d']);
  assert.deepEqual(Q.colsOf({ ...models, rotates: true }), ['5h', '7d']); // v62：Harness 的账号池照旧两列
  assert.deepEqual(Q.colsOf({ ...agy, rotates: false }), ['day']);
  const tables = Q.tablesOf([models, gw, empty, agy]);
  assert.deepEqual(tables.map((t) => [t.cols, t.sources.map((x) => x.id)]), [[['5h', '7d'], ['gw', 'vps', 'agy']], [['day'], ['models']]]);
  assert.deepEqual(Q.tablesOf([gw]).map((t) => t.cols), [['5h', '7d']]); // 纯函数仍向后兼容
  // 方案 A：页面取消上下双表割裂，统一单列通纸分节
  const panel = read('Quota.tsx');
  assert.match(panel, /d\.sources\.map\(\(s: QuotaSource\) =>/u);
  assert.doesNotMatch(panel, /tablesOf\(d\.sources\)/u);
  assert.match(read('quota.css'), /\.cv \.mq-page\s*\{[^}]*max-width:\s*840px/u);
});

test('各管各的来源（pooled 为 false）：不算平均、组名旁写“N 项”；旧 Covey 不给 pooled 当一池号；服务端只认 false', () => {
  const models = source({ kind: 'command', pooled: false, expand: true, accounts: [acct('a', []), acct('b', [])] });
  assert.equal(Q.sumsOf(models), false);
  assert.equal(Q.groupNote(models, true), '2 项');
  assert.equal(Q.sumsOf(source()), true);
  assert.match(read('Quota.tsx'), /foldable && sumsOf\(s\) && /u);
  const kept = S.quotaOf({ sources: [{ id: 'm', kind: 'command', pooled: false }, { id: 'g', kind: 'gateway' }, { id: 'x', kind: 'url', pooled: 'no' }] });
  assert.deepEqual(kept.sources.map((x) => x.pooled), [false, true, true]);
});

test('v62 Harness 自己的账号池（rotates）：额度页按它，不按 kind 认；旧 Covey 没有这个键时按 kind 为 agy 认', () => {
  assert.equal(Q.rotatesOf(source({ kind: 'agy' })), true); // 旧 Covey
  assert.equal(Q.rotatesOf(source({ kind: 'agy', rotates: false })), false);
  assert.equal(Q.rotatesOf(source({ kind: 'command', rotates: true })), true);
  assert.equal(Q.rotatesOf(source({ kind: 'gateway' })), false);
  // 服务端照收：Covey 推了就带上，没推不带（不替旧 Covey 编一个 false）
  const shaped = (over) => S.quotaOf({ at: NOW, read_at: NOW, relogin: [], sources: [{ id: 'agy', kind: 'agy', title: 'Antigravity', accounts: [], ...over }] }).sources[0];
  assert.equal(shaped({ rotates: true }).rotates, true);
  assert.equal('rotates' in shaped({}), false);
  // 面板里不再按名字判断：一直展开、不能折起、用完不标红点都看 rotatesOf
  const panel = read('Quota.tsx');
  const lib = read('quota.ts');
  assert.doesNotMatch(panel, /kind [!=]== 'agy'/u);
  assert.equal((lib.match(/kind === 'agy'/gu) ?? []).length, 1); // 只剩 rotatesOf 里给旧 Covey 的兜底
  assert.match(panel, /rotatesOf\(s\)/u);
});

test('额度页细节收口：同池伴生窗口耗尽标灰受限、红点与均值口径行内解释、别名加邮箱与图例接线', () => {
  // 同池 7d 已用完而 pool.state 仍为 ok 时，5h 满格也应标 off（受限灰条），避免亮黑 100% 误导
  const agySrc = source({ id: 'agy', kind: 'agy', rotates: true });
  const p = pool([win('5h', 1, { resets_at: undefined }), win('7d', 0, { resets_at: at(12, 0, 2) })], { key: 'gemini', label: 'Gemini', state: 'ok' });
  const a = acct('副号 16', [p], { login: 'acct16@example.com', state: 'ok' });
  const five = Q.cellOf(agySrc, p, '5h', NOW, a);
  assert.equal(five.kind, 'bar');
  assert.equal(five.pct, 100);
  assert.equal(five.off, true);
  assert.equal(five.tight, false);
  assert.match(five.title, /^同池周用完，11 月 28 日 12:00 恢复，当前受限/u);

  // 全部可用但有账号低于 20% 且有账号待读时，行内补充解释红点与均值分母差异
  const gw = source({
    usable: 5,
    total: 5,
    accounts: [
      acct('A1', [pool([win('5h', 0.8), win('7d', 0.8)])]),
      acct('A2', [pool([win('5h', 0.12), win('7d', 0.6)])]),
      acct('A3', [pool([win('5h', null), win('7d', 0.7)])]),
      acct('A4', [pool([win('5h', 0.6), win('7d', 0.5)])]),
      acct('A5', [pool([win('5h', 0.9), win('7d', 0.9)])]),
    ],
  });
  const hints = Q.sourceInlineHints(gw, ['5h', '7d'], NOW, true);
  assert.match(hints.warnTitle, /1 个低于 20%：A2/u);
  assert.match(hints.note, /1 个低于 20%/u);
  assert.match(hints.note, /1 个待读未计均值/u);
  assert.match(hints.noteTitle, /A3/u);

  const panel = read('Quota.tsx');
  assert.match(panel, /data-testid="quota-inspect-strip"/u);
  assert.match(panel, /mq-alias/u);
  assert.match(panel, /mq-g-off short/u);
  assert.match(panel, /sourceInlineHints\(/u);
  assert.match(read('quota.css'), /\.cv \.mq-fill\.off\s*\{/u);
});

test('手机上账号默认脱敏：邮箱留头两个字和域名，名字不是邮箱的原样', () => {
  assert.equal(Q.maskEmail('demo.user@example.com'), 'de***@example.com');
  assert.equal(Q.maskEmail('ab@example.com'), 'a***@example.com', '@ 前只有两个字时留一个，免得一眼看全');
  assert.equal(Q.maskEmail('a@example.com'), 'a***@example.com');
  assert.equal(Q.maskEmail('张三丰@例子.test'), '张三***@例子.test', '按字算，不按字节');
  assert.equal(Q.maskEmail('工作号'), '工作号');
  assert.equal(Q.maskEmail('@example.com'), '@example.com', '@ 打头、结尾不是邮箱');
  assert.equal(Q.maskEmail('me@'), 'me@');
});

test('手机设置首页的额度概览一行：见底或要重新登录先说那件事，否则每个来源几个号可用，读不到写读不到', () => {
  const src = (over) => ({ id: 'a', kind: 'agy', title: 'Antigravity', collected_at: 1, ttl: 60, stale_after: 600, read_at: 1, failing: false, why: '',
    usable: 2, total: 2, next_available_at: null, low: false, dry: false, expand: true, accounts: [], ...over });
  const data = (sources) => ({ sources, relogin: [], read_at: 1, refresh: { busy: false } });
  assert.equal(Q.quotaSummary(null), '');
  assert.equal(Q.quotaSummary(data([])), '');
  assert.equal(Q.quotaSummary(data([src({}), src({ id: 'g', kind: 'gateway', title: 'Claude 网关', usable: 5, total: 6 }), src({ id: 'v', title: '我的 VPS', failing: true })])),
    'Antigravity 2/2 可用 · Claude 网关 5/6 可用 · 我的 VPS 读不到');
  assert.equal(Q.quotaSummary(data([src({ low: true })])), 'Antigravity 额度见底');
});

test('数据约定 v109：发件 quota_account 形状校验与 quota 条目只加不改新字段透传', () => {
  assert.ok(CONTRACT_VERSION >= 109);
  assert.ok(OUTBOX_KINDS.includes('quota_account'));
  assert.equal('quota_account'.length <= 16, true);
  assert.deepEqual([...QUOTA_MODES], ['auto', 'manual', 'locked']);
  assert.deepEqual([...QUOTA_ACTIONS], ['use', 'pause', 'resume', 'only', 'auto', 'probe']);

  assert.deepEqual(
    S.quotaAccountShape({ source: 'agy', action: 'use', name: ' 副号 ', groups: ['gemini', 'gemini', '3p'], move: true }, '', ''),
    { ok: true, payload: { source: 'agy', action: 'use', name: '副号', groups: ['gemini', '3p'], move: true } },
  );
  assert.deepEqual(
    S.quotaAccountShape({ source: 'agy', action: 'use', name: '副号', move: false }, '', ''),
    { ok: true, payload: { source: 'agy', action: 'use', name: '副号', move: false } },
  );
  for (const action of ['pause', 'resume', 'only', 'probe']) {
    assert.deepEqual(
      S.quotaAccountShape({ source: 'agy', action, name: '主号' }, '', ''),
      { ok: true, payload: { source: 'agy', action, name: '主号' } },
    );
  }
  assert.deepEqual(S.quotaAccountShape({ source: 'agy', action: 'auto' }, '', ''), { ok: true, payload: { source: 'agy', action: 'auto' } });
  assert.deepEqual(S.quotaAccountShape({ source: 'agy', action: 'auto', name: '' }, '', ''), { ok: true, payload: { source: 'agy', action: 'auto' } });

  const badCases = [
    [{ source: 'agy', action: 'auto' }, 't1', '', /不带 topic_key/u],
    [{ source: 'agy', action: 'auto' }, '', 'p1', /不带 topic_key/u],
    [{ source: 'agy', action: 'auto', extra: 1 }, '', '', /不认识 extra/u],
    [{ source: 'BAD!', action: 'auto' }, '', '', /source 不合法/u],
    [{ source: 'agy', action: 'delete', name: '主号' }, '', '', /action 只能是/u],
    [{ source: 'agy', action: 'auto', name: '主号' }, '', '', /不需要传账号名/u],
    [{ source: 'agy', action: 'pause', name: '' }, '', '', /账号名/u],
    [{ source: 'agy', action: 'pause', name: 'x'.repeat(21) }, '', '', /账号名/u],
    [{ source: 'agy', action: 'pause', name: '主号', groups: ['gemini'] }, '', '', /不需要传 groups/u],
    [{ source: 'agy', action: 'probe', name: '主号', move: true }, '', '', /不需要传 move/u],
    [{ source: 'agy', action: 'use', name: '副号', groups: [] }, '', '', /groups 要是/u],
    [{ source: 'agy', action: 'use', name: '副号', groups: ['Bad Group'] }, '', '', /模型组名不合法/u],
    [{ source: 'agy', action: 'use', name: '副号', move: 'yes' }, '', '', /move 要是布尔值/u],
  ];
  for (const [payload, tk, pk, pattern] of badCases) {
    const res = S.quotaAccountShape(payload, tk, pk);
    assert.ok('error' in res, JSON.stringify(payload));
    assert.match(res.error, pattern);
  }

  const parsed = S.quotaOf({
    at: NOW, read_at: NOW, relogin: [], refresh: { at: 0, busy: false, cooldown: 300 },
    sources: [
      {
        id: 'agy', kind: 'agy', title: 'Antigravity', collected_at: NOW, ttl: 600, stale_after: 3600,
        mode: 'manual', actions: ['use', 'pause', 'bogus', 'use', 'probe'], switch_rule: 'order', only: '主号',
        manual: { gemini: { to: '副号', at: NOW - 60, move: true }, 'Bad!': { to: 'x', at: NOW, move: true } },
        switched: { gemini: { at: NOW - 60, from: '主号', to: '副号', why: '手动切换（交接强切）' } },
        accounts: [
          {
            name: '副号', login: 'spare@example.com', state: 'ok', pinned: true, topics: 6, probed_at: NOW - 30,
            pools: [{ key: 'gemini', label: 'Gemini', active: true, pinned: true, topics: 4, state: 'ok', windows: [] }],
          },
          { name: '主号', state: 'ok', pinned: 'yes', topics: -1, pools: [{ key: 'gemini', label: 'Gemini', active: false, topics: 1.5, state: 'ok', windows: [] }] },
        ],
      },
      { id: 'gw', kind: 'gateway', title: 'Claude 网关', collected_at: NOW, ttl: 600, stale_after: 600, accounts: [] },
    ],
  });
  const [agy, gw] = parsed.sources;
  assert.equal(agy.mode, 'manual');
  assert.deepEqual(agy.actions, ['use', 'pause', 'probe']);
  assert.equal(agy.only, undefined); // only 只在 locked 模式透传
  assert.equal(agy.switch_rule, 'order');
  assert.deepEqual(agy.manual, { gemini: { to: '副号', at: NOW - 60, move: true } });
  assert.equal(agy.switched.gemini.to, '副号');
  assert.equal(agy.accounts[0].pinned, true);
  assert.equal(agy.accounts[0].topics, 6);
  assert.equal(agy.accounts[0].probed_at, NOW - 30);
  assert.equal(agy.accounts[0].pools[0].pinned, true);
  assert.equal(agy.accounts[0].pools[0].topics, 4);
  assert.equal(agy.accounts[1].pinned, undefined);
  assert.equal(agy.accounts[1].topics, undefined);
  assert.equal(agy.accounts[1].pools[0].topics, undefined);
  assert.equal(gw.mode, undefined);
  assert.equal(gw.actions, undefined);
});

const agyPool = (over = {}) => {
  const accounts = over.accounts ?? [
    acct('主号', [
      pool([win('5h', 0.62, { checked_at: NOW - 120 }), win('7d', 0.78, { checked_at: NOW - 120 })], { key: 'gemini', label: 'Gemini', active: true, topics: 3 }),
      pool([win('5h', 0.14, { checked_at: NOW - 120 }), win('7d', 0.45, { checked_at: NOW - 120 })], { key: '3p', label: 'Claude / GPT', active: true, topics: 2 }),
    ], { login: 'main@example.com', topics: 5, probed_at: NOW - 120 }),
    acct('副号', [
      pool([win('5h', 0.88, { checked_at: NOW - 300 }), win('7d', 0.92, { checked_at: NOW - 300 })], { key: 'gemini', label: 'Gemini', active: false, topics: 1 }),
      pool([win('5h', 0.81, { checked_at: NOW - 300 }), win('7d', 0.84, { checked_at: NOW - 300 })], { key: '3p', label: 'Claude / GPT', active: false, topics: 0 }),
    ], { login: 'spare@example.com', topics: 1, probed_at: NOW - 300 }),
    acct('备用号', [
      pool([win('5h', 0.5, { checked_at: NOW - 600 }), win('7d', 0.6, { checked_at: NOW - 600 })], { key: 'gemini', label: 'Gemini', active: false, topics: 0 }),
      pool([win('5h', 0.5, { checked_at: NOW - 600 }), win('7d', 0.6, { checked_at: NOW - 600 })], { key: '3p', label: 'Claude / GPT', active: false, topics: 0 }),
    ], { login: 'backup@example.com', state: 'paused', topics: 0 }),
    acct('过期号', [], { login: 'expired@example.com', state: 'login_required', topics: 0 }),
  ];
  return source({
    id: 'agy',
    kind: 'agy',
    title: 'Antigravity',
    rotates: true,
    expand: true,
    stale_after: 3600,
    mode: 'auto',
    switch_rule: 'order',
    actions: ['use', 'pause', 'resume', 'only', 'auto', 'probe'],
    accounts,
    ...over,
  });
};

test('方案 A 操作权限闸门：需同时认 quota_account、来源有 actions 且账号数 >= 2；单号隐藏并展示加号指引；只读网关与 Codex 不露控件', () => {
  const ops = ['quota_refresh', 'quota_account'];
  const multi = agyPool();
  const cMulti = QS.selectQuotaSourceControls(ops, multi);
  assert.equal(cMulti.controllable, true);
  assert.equal(cMulti.singleRotates, false);
  assert.equal(cMulti.canUse, true);
  assert.equal(cMulti.canPause, true);
  assert.equal(cMulti.canResume, true);
  assert.equal(cMulti.canOnly, true);
  assert.equal(cMulti.canAuto, true);
  assert.equal(cMulti.canProbe, true);
  assert.ok(cMulti.modeBar);
  assert.deepEqual(cMulti.groups, [{ key: 'gemini', label: 'Gemini' }, { key: '3p', label: 'Claude / GPT' }]);

  // 缺 quota_account 能力时不展示控件
  assert.equal(QS.selectQuotaSourceControls(['quota_refresh'], multi).controllable, false);
  assert.equal(QS.selectQuotaSourceControls(undefined, multi).controllable, false);

  // 仅 1 个 Antigravity 号：有 quota_account 权限时隐藏菜单与模式条、展示底部加号指引；缺 quota_account 时连指引也不画
  const single = agyPool({ accounts: [multi.accounts[0]], actions: ['probe'] });
  const cSingle = QS.selectQuotaSourceControls(ops, single);
  assert.equal(cSingle.controllable, false);
  assert.equal(cSingle.modeBar, null);
  assert.equal(cSingle.singleRotates, true);
  assert.equal(QS.selectQuotaSourceControls(['quota_refresh'], single).singleRotates, false);
  assert.equal(QS.selectQuotaSourceControls(undefined, single).singleRotates, false);
  assert.equal(Q.groupNote(single, true), '1 个号 · 仅单号运行');

  // 只读网关和 Codex：既没有菜单也没有模式条，也不是 singleRotates
  const gw = source({ id: 'gw', kind: 'gateway', accounts: [acct('A1', []), acct('A2', [])] });
  const cGw = QS.selectQuotaSourceControls(ops, gw);
  assert.equal(cGw.controllable, false);
  assert.equal(cGw.modeBar, null);
  assert.equal(cGw.singleRotates, false);
  const codex = source({ id: 'codex', kind: 'command', title: 'Codex', accounts: [acct('cx', [])] });
  const cCodex = QS.selectQuotaSourceControls(ops, codex);
  assert.equal(cCodex.controllable, false);
  assert.equal(cCodex.modeBar, null);
  assert.equal(cCodex.singleRotates, false);
});

test('方案 A 三态模式条：自动态取最近 switched 记录、手动指定列各组态并带回到自动、锁定只用展示停自动换警示', () => {
  const ops = ['quota_refresh', 'quota_account'];
  const autoEmpty = agyPool({ mode: 'auto', switch_rule: 'order' });
  const bEmpty = QS.selectQuotaSourceControls(ops, autoEmpty).modeBar;
  assert.equal(bEmpty.mode, 'auto');
  assert.equal(bEmpty.badge, '自动模式');
  assert.equal(bEmpty.switched, null);
  assert.match(bEmpty.ruleText, /按名单顺序自动选号/u);
  assert.equal(bEmpty.ruleText.includes('暂无'), false);
  assert.equal(bEmpty.canBackAuto, false);

  const autoSwitched = agyPool({
    mode: 'auto',
    switched: {
      gemini: { at: at(10, 15), from: '主号', to: '副号', why: '5 小时额度用完' },
      '3p': { at: at(13, 40), from: '副号', to: '主号', why: '触发 429 冷却' },
    },
  });
  const bSw = QS.selectQuotaSourceControls(ops, autoSwitched).modeBar;
  assert.equal(bSw.switched.from, '副号');
  assert.equal(bSw.switched.to, '主号');
  assert.equal(bSw.switched.atText, '11 月 26 日 13:40');
  assert.equal(bSw.switched.why, '触发 429 冷却');

  const manual = agyPool({
    mode: 'manual',
    manual: { '3p': { to: '副号', at: at(14, 10), move: true } },
  });
  const bManual = QS.selectQuotaSourceControls(ops, manual).modeBar;
  assert.equal(bManual.mode, 'manual');
  assert.equal(bManual.badge, '手动指定');
  assert.equal(bManual.canBackAuto, true);
  assert.equal(bManual.lines.length, 2);
  assert.equal(bManual.lines[0].isAutoFollow, false);
  assert.equal(bManual.lines[0].to, '副号');
  assert.equal(bManual.lines[0].tierText, '交接强切');
  assert.equal(bManual.lines[1].isAutoFollow, true);
  assert.equal(bManual.lines[1].activeName, '主号');
  assert.equal(Q.groupNote(manual, true), '4 个号 · 手动指定（用完仍自动接力）');

  const locked = agyPool({ mode: 'locked', only: '副号' });
  const bLocked = QS.selectQuotaSourceControls(ops, locked).modeBar;
  assert.equal(bLocked.mode, 'locked');
  assert.equal(bLocked.badge, '锁定只用');
  assert.equal(bLocked.only, '副号');
  assert.equal(bLocked.canBackAuto, true);
  assert.equal(Q.groupNote(locked, true), '4 个号 · 已锁定只用「副号」');
});

test('方案 A 账号行 6 态短标签、池级标记与冷却格口径', () => {
  const sAuto = agyPool();
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[0], NOW).tag, '在用');
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[0], NOW).usableForSwitch, true);
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[1], NOW).tag, '');
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[2], NOW).tag, '已暂停');
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[2], NOW).usableForSwitch, false);
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[2], NOW).unusableHint, '需先恢复');
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[3], NOW).tag, '需重登');
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[3], NOW).usableForSwitch, false);
  assert.equal(Q.accountStatusOf(sAuto, sAuto.accounts[3], NOW).unusableHint, '需先重登');

  const coolingAcct = acct('冷号', [
    pool([win('5h', 0.5)], { key: 'gemini', label: 'Gemini', state: 'cooling', available_at: at(15, 0) }),
  ], { state: 'cooling', available_at: at(15, 0) });
  const stCool = Q.accountStatusOf(sAuto, coolingAcct, NOW);
  assert.equal(stCool.tag, '冷却中');
  assert.equal(stCool.dot, 'amberdot');
  const coolCell = Q.cellOf(sAuto, coolingAcct.pools[0], '5h', NOW, coolingAcct);
  assert.equal(coolCell.cool, true);
  assert.equal(coolCell.at, '11 月 26 日 15:00 再查');

  const sManual = agyPool({
    mode: 'manual',
    manual: { '3p': { to: '副号', at: at(14, 10), move: true } },
    accounts: [
      sAuto.accounts[0],
      {
        ...sAuto.accounts[1],
        pinned: true,
        pools: [
          sAuto.accounts[1].pools[0],
          { ...sAuto.accounts[1].pools[1], active: true, pinned: true },
        ],
      },
    ],
  });
  assert.equal(Q.accountStatusOf(sManual, sManual.accounts[1], NOW).tag, '手动指定');
  assert.deepEqual(Q.poolBadgeOf(sManual, sManual.accounts[1], sManual.accounts[1].pools[1]), { dotMode: 'active', tag: '手动' });

  const sLocked = agyPool({ mode: 'locked', only: '副号' });
  assert.equal(Q.accountStatusOf(sLocked, sLocked.accounts[1], NOW).tag, '只用锁定');
  assert.equal(Q.accountStatusOf(sLocked, sLocked.accounts[1], NOW).dot, 'amberdot');
  assert.deepEqual(Q.poolBadgeOf(sLocked, sLocked.accounts[1], sLocked.accounts[1].pools[0]), { dotMode: 'locked', tag: '锁定' });
});

test('方案 A 切号浮层数据：受影响老会话数汇总、各组剩余预警、2 分钟单号探测冷却、撤销反调与同步防连点锁', async () => {
  const s = agyPool();
  // 副号切 Gemini 组：主号上 Gemini 挂了 3 个
  assert.deepEqual(Q.affectedTopicsForSwitch(s, '副号', ['gemini']), { count: 3, groups: ['gemini'], fromNames: ['主号'], fromLabel: '主号' });
  // 副号两组都切：主号 Gemini 3 + 3p 2 = 5 个
  assert.deepEqual(Q.affectedTopicsForSwitch(s, '副号', ['gemini', '3p']), { count: 5, groups: ['gemini', '3p'], fromNames: ['主号'], fromLabel: '主号' });
  // 主号切 3p 组：副号 3p 挂 0 个
  assert.deepEqual(Q.affectedTopicsForSwitch(s, '主号', ['3p']), { count: 0, groups: ['3p'], fromNames: [], fromLabel: '其他号' });

  // 组剩余预警：主号 3p 仅剩 14% 触发 tight，Gemini 剩 62% 正常
  assert.equal(Q.groupQuotaBrief(s, s.accounts[0], 'gemini', NOW).tight, false);
  assert.equal(Q.groupQuotaBrief(s, s.accounts[0], 'gemini', NOW).text, '5h 62% · 周 78%');
  assert.equal(Q.groupQuotaBrief(s, s.accounts[0], '3p', NOW).tight, true);
  assert.equal(Q.groupQuotaBrief(s, s.accounts[0], '3p', NOW).text, '5h 14% · 周 45%');

  // 单号探测 2 分钟冷却边界（probed_at 与本地乐观时间戳取较大值）
  assert.equal(Q.probeCooldownLeft(acct('a', [], { probed_at: NOW - 30 }), NOW), 90);
  assert.equal(Q.probeCooldownLeft(acct('a', [], { probed_at: NOW - 120 }), NOW), 0);
  assert.equal(Q.probeCooldownLeft(acct('a', [], { probed_at: NOW - 200 }), NOW, NOW - 15), 105);
  assert.equal(Q.probeCooldownLeft(acct('a', [], { probed_at: NOW + 30 }), NOW), 120); // 轻微时钟偏差钳制在 120 秒内

  // 撤销反调动作：pause ↔ resume，use/only → auto（或原锁定/指定态），probe 不可撤销
  const acts = ['use', 'pause', 'resume', 'only', 'auto', 'probe'];
  assert.deepEqual(Q.undoPayloadFor(s, { source: 'agy', action: 'pause', name: '主号' }, acts), { source: 'agy', action: 'resume', name: '主号' });
  assert.deepEqual(Q.undoPayloadFor(s, { source: 'agy', action: 'resume', name: '备用号' }, acts), { source: 'agy', action: 'pause', name: '备用号' });
  assert.deepEqual(Q.undoPayloadFor(s, { source: 'agy', action: 'use', name: '副号', groups: ['gemini'], move: true }, acts), { source: 'agy', action: 'auto' });
  assert.deepEqual(Q.undoPayloadFor(s, { source: 'agy', action: 'only', name: '副号' }, acts), { source: 'agy', action: 'auto' });
  assert.equal(Q.undoPayloadFor(s, { source: 'agy', action: 'probe', name: '副号' }, acts), null);
  const lockedSrc = agyPool({ mode: 'locked', only: '主号' });
  assert.deepEqual(Q.undoPayloadFor(lockedSrc, { source: 'agy', action: 'auto' }, acts), { source: 'agy', action: 'only', name: '主号' });

  // 同步在途防连点锁：并发连点只进一次，结束后自动释放
  const lock = Q.createInFlightLock();
  let calls = 0;
  let release;
  const p1 = lock.run(async () => {
    calls += 1;
    await new Promise((r) => { release = r; });
    return 'ok';
  });
  const p2 = lock.run(async () => { calls += 1; return 'dup'; });
  assert.equal(lock.locked(), true);
  assert.equal(await p2, null);
  assert.equal(calls, 1);
  release();
  assert.equal(await p1, 'ok');
  assert.equal(lock.locked(), false);
  assert.equal(await lock.run(async () => { calls += 1; return 'next'; }), 'next');
  assert.equal(calls, 2);

  // 行级元数据选择器：展示“N 个活跃话题”，悬停附带模型组明细与真实统计范围，0 个活跃话题行内隐藏
  const meta = QS.selectQuotaAccountMeta(s, s.accounts[0], NOW, NOW - 10);
  assert.equal(meta.topics.text, '5 个活跃话题');
  assert.equal(meta.topics.count, 5);
  assert.equal('zero' in meta.topics, false);
  assert.equal(
    meta.topics.title,
    `Gemini 3 个活跃话题 · Claude / GPT 2 个活跃话题\n${Q.ACTIVE_TOPICS_SCOPE}`,
  );
  // 仅单池有活跃话题时，悬停只列有活跃话题的模型组；小于 1 的小数池向下取整为 0 后不拼进悬停明细
  const metaSpare = QS.selectQuotaAccountMeta(s, s.accounts[1], NOW, 0);
  assert.equal(metaSpare.topics.text, '1 个活跃话题');
  assert.equal(metaSpare.topics.title, `Gemini 1 个活跃话题\n${Q.ACTIVE_TOPICS_SCOPE}`);
  const fractional = Q.accountTopicsOf(
    acct('小数号', [pool([], { key: 'gemini', label: 'Gemini', topics: 0.5 })], { topics: 1 }),
  );
  assert.equal(fractional.title, `当前共 1 个活跃话题\n${Q.ACTIVE_TOPICS_SCOPE}`);
  // 活跃话题数为 0 时行内不展示“挂着 0 个话题”（返回 null），无 topics 字段的只读网关也返回 null
  assert.equal(QS.selectQuotaAccountMeta(s, s.accounts[2], NOW, 0).topics, null);
  assert.equal(Q.accountTopicsOf(acct('零号', [pool([], { key: 'gemini', label: 'Gemini', topics: 0 })], { topics: 0 })), null);
  assert.equal(Q.accountTopicsOf(acct('网关号', [pool([], { key: '', label: '' })])), null);
  assert.equal(meta.probeCooldownSec, 110);
  assert.equal(meta.isPaused, false);
});

test('切号回归：浮层重渲染防重置、耗尽/冷却不可切、无损撤销、冷却不覆写与双端接线', () => {
  const acts = ['use', 'pause', 'resume', 'only', 'auto', 'probe'];

  // 区分低额度可切（<20%）与耗尽/冷却不可切（spent / cooling），并优先默认选未在用且可用组
  const mixedAcc = acct('副号', [
    pool([win('5h', 0, { resets_at: at(23, 0) }), win('7d', 0.4)], { key: 'gemini', label: 'Gemini', active: false, state: 'spent', available_at: at(23, 0) }),
    pool([win('5h', 0.12, { resets_at: at(18, 0) }), win('7d', 0.6)], { key: '3p', label: 'Claude / GPT', active: false, state: 'ok' }),
  ]);
  const coolAcc = acct('冷组号', [
    pool([win('5h', 0.8)], { key: 'gemini', label: 'Gemini', active: false, state: 'cooling', available_at: at(15, 30) }),
    pool([win('5h', 0.7)], { key: '3p', label: 'Claude / GPT', active: true, state: 'ok' }),
  ]);
  const srcSpent = agyPool({ accounts: [agyPool().accounts[0], mixedAcc, coolAcc] });
  const bSpent = Q.groupQuotaBrief(srcSpent, mixedAcc, 'gemini', NOW);
  assert.equal(bSpent.blocked, true);
  assert.equal(bSpent.blockReason, 'spent');
  assert.equal(bSpent.low, false);
  assert.equal(bSpent.recoverAt, '11 月 26 日 23:00');
  const bLow = Q.groupQuotaBrief(srcSpent, mixedAcc, '3p', NOW);
  assert.equal(bLow.blocked, false);
  assert.equal(bLow.low, true);
  assert.equal(bLow.tight, true);
  const bCool = Q.groupQuotaBrief(srcSpent, coolAcc, 'gemini', NOW);
  assert.equal(bCool.blocked, true);
  assert.equal(bCool.blockReason, 'cooling');
  assert.equal(bCool.recoverAt, '11 月 26 日 15:30');
  const groups = Q.sourceGroupsOf(srcSpent);
  // 副号 Gemini 已耗尽、3p 未在用且低额度可切 -> 默认选 3p 避开耗尽组
  assert.equal(Q.pickDefaultSwitchGroup(srcSpent, mixedAcc, groups, NOW), '3p');
  // 冷组号 Gemini 冷却不可切、3p 在用但可用 -> 宁选可用组 3p，也不落到冷却组 Gemini
  assert.equal(Q.pickDefaultSwitchGroup(srcSpent, coolAcc, groups, NOW), '3p');

  // 部分组手动指定或异号多组指定时，不能单条无损还原绝不回落全局 auto；同目标同档重复操作不生成假撤销
  const partialManual = agyPool({
    mode: 'manual',
    manual: { gemini: { to: '主号', at: NOW - 120, move: true } },
  });
  // 原 gemini 在主号、3p 自动；仅切 3p 到副号 -> 无法单条还原 3p 回自动而不清掉 gemini -> 隐藏撤销
  assert.equal(Q.undoPayloadFor(partialManual, { source: 'agy', action: 'use', name: '副号', groups: ['3p'], move: true }, acts), null);
  // 两组都切到副号 -> 无法单条把 3p 还原回自动同时把 gemini 还原回主号 -> 隐藏撤销
  assert.equal(Q.undoPayloadFor(partialManual, { source: 'agy', action: 'use', name: '副号', groups: ['gemini', '3p'], move: true }, acts), null);
  // 仅把已手动的 gemini 换号到副号 -> 可用单条 use 无损还原 gemini 回主号
  assert.deepEqual(
    Q.undoPayloadFor(partialManual, { source: 'agy', action: 'use', name: '副号', groups: ['gemini'], move: false }, acts),
    { source: 'agy', action: 'use', name: '主号', groups: ['gemini'], move: true },
  );
  // 对同一组重复切同一号同一档 -> 无变化，隐藏撤销
  assert.equal(Q.undoPayloadFor(partialManual, { source: 'agy', action: 'use', name: '主号', groups: ['gemini'], move: true }, acts), null);
  // 异号多组指定：切两组或锁定只用都无法单条还原 -> 隐藏撤销；仅改其中一组可单条无损还原该组
  const splitManual = agyPool({
    mode: 'manual',
    manual: {
      gemini: { to: '主号', at: NOW - 120, move: true },
      '3p': { to: '副号', at: NOW - 60, move: false },
    },
  });
  assert.equal(Q.undoPayloadFor(splitManual, { source: 'agy', action: 'use', name: '备用号', groups: ['gemini', '3p'], move: true }, acts), null);
  assert.equal(Q.undoPayloadFor(splitManual, { source: 'agy', action: 'only', name: '备用号' }, acts), null);
  assert.deepEqual(
    Q.undoPayloadFor(splitManual, { source: 'agy', action: 'use', name: '备用号', groups: ['3p'], move: true }, acts),
    { source: 'agy', action: 'use', name: '副号', groups: ['3p'], move: false },
  );
  // 已经锁定同一号或已暂停号重复触发 -> 隐藏撤销
  assert.equal(Q.undoPayloadFor(agyPool({ mode: 'locked', only: '主号' }), { source: 'agy', action: 'only', name: '主号' }, acts), null);
  assert.equal(Q.undoPayloadFor(agyPool(), { source: 'agy', action: 'pause', name: '备用号' }, acts), null);

  // 探测命中已有冷却或收到服务端更新后 probed_at 时，本地乐观时间戳绝不覆盖服务端真实剩余秒数
  assert.equal(Q.isProbeCooldownHit('「副号」刚查过额度，请 20 秒后再试'), true);
  assert.equal(Q.isProbeCooldownHit('100 秒前刚查过，请 20 秒后再试'), true);
  assert.equal(Q.isProbeCooldownHit('已更新「副号」的最新额度读数（2 分钟内不重复探测）'), false);
  const coolingProbeAcc = acct('副号', [], { probed_at: NOW - 100 });
  assert.equal(Q.probeCooldownLeft(coolingProbeAcc, NOW, NOW), 20, '服务端剩余 20 秒冷却时不被本地 Date.now() 拉回 120 秒');
  assert.equal(Q.probeCooldownLeft(coolingProbeAcc, NOW, { at: NOW, prevServerProbedAt: NOW - 100 }), 20);
  const updatedProbeAcc = acct('副号', [], { probed_at: NOW - 5 });
  assert.equal(Q.probeCooldownLeft(updatedProbeAcc, NOW, { at: NOW, prevServerProbedAt: NOW - 500 }), 115, '服务端推回新版 probed_at 后让位于服务端真实值');
  const staleProbeAcc = acct('副号', [], { probed_at: NOW - 500 });
  assert.equal(Q.probeCooldownLeft(staleProbeAcc, NOW, { at: NOW - 10, prevServerProbedAt: NOW - 500 }), 110, '服务端尚未推回新版前临时用本地占位');

  // 切号浮层稳定性与双端接线守卫
  const panel = read('Quota.tsx');
  const controls = read('QuotaControls.tsx');
  assert.match(controls, /const targetKey: string = target \? `\$\{target\.source\.id\}:\$\{target\.account\.name\}` : '';/u);
  assert.match(controls, /\}, \[targetKey\]\);/u, 'SwitchAccountDialog 仅按打开目标身份重置，不依赖每帧新建对象引用');
  assert.match(controls, /data-testid="quota-switch-blocked"/u);
  assert.match(controls, /disabled=\{submitting \|\| hasBlocked\}/u);
  assert.equal(controls.includes('默认当前查看的模型组'), false, '移除残留方案 B 副文案');
  assert.equal(panel.includes('AGY 号'), false, '页头统一用 Antigravity 替代 AGY 简称');
  assert.match(controls, /maskEmail\(account\.login\)/u, '手机端菜单与切号抽屉头延续邮箱脱敏');
  assert.match(panel, /accountOp\.busy/u, '接入跨卸载共享操作锁');
  assert.match(panel, /res\.settled/u, '等 quota 重拉落定后再释放按钮');
  assert.match(panel, /sourceId\?: string/u, '回执仅记 sourceId，撤销时查最新快照');
  assert.match(panel, /aria-label=\{badge\.dotMode === 'locked' \? '锁定只用' : '在用'\}/u, '手机锁定池圆点读屏区分锁定只用');
  // 活跃话题文案与统计范围守卫：不再出现易误会的“挂着 N 个话题 / 老会话”，弹窗明示统计范围
  assert.equal(read('quota.ts').includes('挂着'), false);
  assert.equal(controls.includes('老会话'), false);
  assert.equal(controls.includes('挂着'), false);
  assert.match(controls, /ACTIVE_TOPICS_SCOPE/u);
  assert.match(controls, /data-testid="quota-switch-scope"/u);
  assert.match(controls, /确认交接强切（\$\{aff\.count\} 个活跃话题）/u);
});

test('账号额度页排版防错：红字告警按段纵向排布防行尾悬空分隔点，恢复时刻与倒计时独享满宽底行不压扁进度条', () => {
  const panel = read('Quota.tsx');
  assert.match(panel, /alert\.split\(' · '\)\.map/u, '读数失败/过旧告警须按分隔段纵向排布，避免行尾悬空 ·');
  assert.match(panel, /data-testid="quota-reset-at"/u);
  assert.match(read('quota.css'), /\.cv \.mq-why-lines\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*column/u);
  assert.match(read('quota.css'), /\.cv \.mq-g-foot\s*\{[^}]*display:\s*flex;[^}]*flex-wrap:\s*wrap/u);
  const phoneCss = read('m/board-settings.css');
  assert.match(phoneCss, /\.cv\.m \.mq-row,\.cv\.m \.mq-row\.has-act\{grid-template-columns:minmax\(0,1fr\);/u);
  assert.match(phoneCss, /\.cv\.m \.mq-gauges,\.cv\.m \.mq-dual-row,\.cv\.m \.mq-skel-row\{grid-template-columns:minmax\(0,1fr\);/u);
});

test('方案 A 平铺节奏仪表条列：4 档水位着色、共享重置时刻、通用满额收敛、新旧预算文案兼容与 3 秒巡检条', () => {
  // 1. 4 档水位语义色
  const mkBar = (pct, over = {}) => ({ kind: 'bar', pct, at: '', stale: false, tight: pct < 20, off: false, title: '', ...over });
  assert.equal(Q.cellToneOf(mkBar(100)), 'full');
  assert.equal(Q.cellToneOf(mkBar(85)), 'ok');
  assert.equal(Q.cellToneOf(mkBar(50)), 'ok');
  assert.equal(Q.cellToneOf(mkBar(49)), 'warn');
  assert.equal(Q.cellToneOf(mkBar(20)), 'warn');
  assert.equal(Q.cellToneOf(mkBar(19)), 'critical');
  assert.equal(Q.cellToneOf({ kind: 'out', pct: 0, at: '12 月 31 日 15:02 恢复', stale: false, tight: false, off: false, title: '' }), 'spent');
  assert.equal(Q.cellToneOf({ kind: 'out', cool: true, pct: 0, at: '12 月 31 日 15:02 再查', stale: false, tight: false, off: false, title: '' }), 'cooling');
  assert.equal(Q.cellToneOf(mkBar(90, { off: true })), 'off');
  assert.equal(Q.cellToneOf({ kind: 'none', pct: null, at: '', stale: false, tight: false, off: false, title: '' }), 'none');

  // 2. 新旧两种预算型文案兼容与已用金额底行直出
  assert.deepEqual(Q.parseAccountDisplay('个人 剩¥2859/¥5000'), { name: '个人', money: '剩¥2859/¥5000', isMoney: true });
  assert.deepEqual(Q.parseAccountDisplay('团队 剩¥49.2万/¥50万'), { name: '团队', money: '剩¥49.2万/¥50万', isMoney: true });
  assert.deepEqual(Q.parseAccountDisplay('个人日额（¥5000）'), { name: '个人日额', money: '总额 ¥5000', isMoney: true });
  assert.deepEqual(Q.parseAccountDisplay('团队日池（¥50万）'), { name: '团队日池', money: '总额 ¥50万', isMoney: true });
  assert.deepEqual(Q.parseAccountDisplay('model-pro'), { name: 'model-pro', money: '', isMoney: false });
  assert.deepEqual(Q.parseAccountDisplay('A1（主中继节点）'), { name: 'A1（主中继节点）', money: '', isMoney: false });

  const dayWin = (left, label = '今日', resets = at(0, 0, 1)) => ({ kind: 'day', label, left, resets_at: resets, checked_at: NOW - 60 });
  const budgetNew = source({
    id: 'budget',
    kind: 'command',
    title: '预算 每日额度',
    pooled: false,
    expand: true,
    accounts: [
      acct('个人 剩¥2859/¥5000', [pool([dayWin(0.59, '已用¥2058')])]),
      acct('团队 剩¥49.2万/¥50万', [pool([dayWin(0.98, '已用¥7832')])]),
    ],
  });
  assert.equal(Q.isBudgetPairSource(budgetNew, ['day']), true);
  assert.equal(Q.cellOf(budgetNew, budgetNew.accounts[0].pools[0], 'day', NOW, budgetNew.accounts[0]).detail, '已用¥2058');
  assert.equal(Q.sharedResetOf(budgetNew, ['day'], NOW), '11 月 27 日 00:00');
  // 常规窗口名不重复显示在 detail
  const normalDay = source({ id: 'm', kind: 'command', pooled: false, accounts: [acct('m1', [pool([dayWin(0.8, '今日')])])] });
  assert.equal(Q.cellOf(normalDay, normalDay.accounts[0].pools[0], 'day', NOW, normalDay.accounts[0]).detail, undefined);

  // 旧版预算格式同样自动走双列预算排布且不丢 warning
  const budgetOld = source({
    id: 'budget-old',
    kind: 'command',
    title: '预算 每日额度',
    pooled: false,
    expand: true,
    warning: '团队 #86 今日：个人已用 ¥2,058.44 / ¥5,000（剩 ¥2,941.56）',
    accounts: [
      acct('个人日额（¥5000）', [pool([dayWin(0.59, '今日')])]),
      acct('团队日池（¥50万）', [pool([dayWin(0.98, '今日')])]),
    ],
  });
  assert.equal(Q.isBudgetPairSource(budgetOld, ['day']), true);
  assert.match(Q.sourceNotice(budgetOld, NOW), /个人已用/u);

  // 3. 通用 pooled: false 满额收敛（所有独立分项来源共用同一规则，不写单源特判）
  const mkFlat = (id, items, over = {}) => source({
    id,
    kind: 'command',
    title: id,
    pooled: false,
    expand: true,
    accounts: items.map(([nm, left, st = 'ok']) => acct(nm, [pool([dayWin(left)], { state: st })], { state: st })),
    ...over,
  });
  const modelPool = mkFlat('models-daily', [
    ['model-pro', 0.8],
    ['m1', 1], ['m2', 1], ['m3', 1], ['m4', 1], ['m5', 1], ['m6', 1],
  ]);
  const partModels = Q.partitionFlatAccounts(modelPool, ['day'], NOW);
  assert.deepEqual(partModels.visible.map((a) => a.name), ['model-pro']);
  assert.equal(partModels.foldedFull.length, 6);
  assert.equal(Q.sharedResetOf(modelPool, ['day'], NOW), '11 月 27 日 00:00');

  // 满额项不超过 3 项时不收敛，全部直接露在外面
  const flatSmall = mkFlat('token-pool', [['a', 0.45], ['b', 1], ['c', 1], ['d', 1]]);
  const partSmall = Q.partitionFlatAccounts(flatSmall, ['day'], NOW);
  assert.equal(partSmall.visible.length, 4);
  assert.equal(partSmall.foldedFull.length, 0);

  // 全部 5 项均满额 100% 时全部收进折叠条；降级 stale 时绝不折叠隐藏
  const allFull = mkFlat('token-pool-full', [['m1', 1], ['m2', 1], ['m3', 1], ['m4', 1], ['m5', 1]]);
  assert.equal(Q.partitionFlatAccounts(allFull, ['day'], NOW).visible.length, 0);
  assert.equal(Q.partitionFlatAccounts(allFull, ['day'], NOW).foldedFull.length, 5);
  const staleFlat = mkFlat('token-pool-stale', [['m1', 1], ['m2', 1], ['m3', 1], ['m4', 1], ['m5', 1]], { stale: true });
  assert.equal(Q.partitionFlatAccounts(staleFlat, ['day'], NOW).foldedFull.length, 0);

  // 存在不同重置时刻或双窗口（5h + 周）来源时不提取共享重置，避免把周重置误标到组头
  const diffReset = source({
    id: 'diff',
    kind: 'command',
    pooled: false,
    accounts: [
      acct('a', [pool([dayWin(0.8, '今日', at(0, 0, 1))])]),
      acct('b', [pool([dayWin(0.8, '今日', at(12, 0, 1))])]),
    ],
  });
  assert.equal(Q.sharedResetOf(diffReset, ['day'], NOW), '');
  const twoWinReset = source({
    id: 'gw-two-win',
    kind: 'gateway',
    accounts: [
      acct('A1', [pool([win('5h', 0, { resets_at: at(18, 0) }), win('7d', 0.74, { resets_at: at(15, 0, 5) })], { state: 'spent', available_at: at(18, 0) })], { state: 'spent', available_at: at(18, 0) }),
      acct('A2', [pool([win('5h', 0.4, { resets_at: at(18, 0) }), win('7d', 0.41, { resets_at: at(15, 0, 5) })], { state: 'cooling', available_at: at(18, 0) })], { state: 'cooling', available_at: at(18, 0) }),
    ],
  });
  assert.equal(Q.sharedResetOf(twoWinReset, ['5h', '7d'], NOW), '');

  // 4. 顶部 3 秒巡检条与来源健康度
  const gwLow = source({
    id: 'relay-gw',
    title: '中继 Claude 网关',
    accounts: [acct('A1', [pool([win('5h', 0.15), win('7d', 0.74)])])],
  });
  const agySingle = agyPool({
    accounts: [
      acct('副号2', [
        pool([win('5h', 0.85), win('7d', 0.7)], { key: 'gemini', label: 'Gemini', active: true, topics: 13 }),
        pool([win('5h', 1), win('7d', 1)], { key: '3p', label: 'Claude / GPT', active: true, topics: 0 }),
      ], { login: 'spare2@example.com', topics: 13 }),
    ],
  });
  const inspect = Q.inspectionOf({
    at: NOW,
    read_at: NOW,
    relogin: [],
    refresh: { at: 0, busy: false, cooldown: 300 },
    sources: [agySingle, gwLow, budgetNew, modelPool],
  }, NOW);
  assert.equal(inspect.tone, 'alert');
  assert.equal(inspect.alerts.length, 1);
  assert.equal(inspect.alerts[0].sourceId, 'relay-gw');
  assert.equal(inspect.alerts[0].badge, '低于 20%');
  assert.equal(inspect.activeSummary, '在用 副号2 · 13 话题');
  assert.equal(inspect.budgetSummary, '预算 剩¥2859/¥5000');

  const okInspect = Q.inspectionOf({
    at: NOW,
    read_at: NOW,
    relogin: [],
    refresh: { at: 0, busy: false, cooldown: 300 },
    sources: [agySingle, budgetNew, modelPool],
  }, NOW);
  assert.equal(okInspect.tone, 'ok');
  assert.deepEqual(okInspect.alerts, []);

  // 5. 令牌表与业务样式零裸 hex + 4 档条色令牌接线
  const qcss = read('quota.css');
  assert.match(qcss, /var\(--ui-bar-track\)/u);
  assert.match(qcss, /var\(--ui-ok-bar\)/u);
  assert.match(qcss, /var\(--ui-ok-full\)/u);
  assert.doesNotMatch(qcss.replace(/\/\*[\s\S]*?\*\//gu, ''), /#[0-9a-fA-F]{3,8}\b/u);
});

test('回归 M1：来源读数过旧（超过 2 倍 TTL）时仍保留账号行与行尾操作菜单，仅隐藏均值行', () => {
  const oldAgy = agyPool({
    collected_at: NOW - 3600,
    ttl: 600,
    read_at: NOW - 3600,
    stale: true,
    failing: true,
    why: '本机守护进程长时间未响应',
  });
  assert.equal(QS.isQuotaSourceOld(oldAgy, NOW), true);
  // 过旧时单号控制能力（含单号定点 probe）仍保持开放，不能因为读数旧就禁用或藏起菜单
  const ctrl = QS.selectQuotaSourceControls(['quota_refresh', 'quota_account'], oldAgy);
  assert.equal(ctrl.controllable, true);
  assert.equal(ctrl.canProbe, true);
  // 每个窗口格底层会安全回退为 OLD（— / 太旧不显示），不会渲染陈旧百分比条
  const oldCell = Q.cellOf(oldAgy, oldAgy.accounts[0].pools[0], '5h', NOW, oldAgy.accounts[0]);
  assert.equal(oldCell.kind, 'none');
  assert.equal(oldCell.pct, null);
  assert.match(oldCell.title, /太旧不显示/u);
  // 巡检条将该来源列为读数过旧告警，用户点直达后分节内必须能看见账号行与 ⋯ 菜单
  const inspect = Q.inspectionOf({
    at: NOW,
    read_at: NOW - 3600,
    relogin: [],
    refresh: { at: 0, busy: false, cooldown: 300 },
    sources: [oldAgy],
  }, NOW);
  assert.equal(inspect.alerts[0]?.badge, '读数过旧');

  const qtsx = read('Quota.tsx');
  // 均值行在读数过旧时继续隐藏
  assert.match(qtsx, /\{sums\s*&&\s*!old\s*\?\s*\(/u);
  // 账号行与双列预算行绝不能用 !old 门控藏掉，避免停更超时后丢失单号探测与切换入口
  assert.doesNotMatch(qtsx, /\{open\s*&&\s*!old\s*\?\s*\(/u);
  assert.match(qtsx, /\{open\s*\?\s*\(\s*budgetPair\s*\?/u);
});

test('回归 M2：顶部 3 秒巡检直达钮在 390px 窄屏与超长来源名下限宽并显式省略号截断，不裁剪状态徽标', () => {
  const declMap = (cssText, selector) => {
    const out = {};
    postcss.parse(cssText).walkRules((rule) => {
      if (rule.selectors.some((s) => s.trim() === selector)) {
        rule.walkDecls((d) => { out[d.prop] = d.value.trim(); });
      }
    });
    return out;
  };
  const qcss = read('quota.css');
  const stripLeft = declMap(qcss, '.cv .mq-strip-left');
  assert.equal(stripLeft['max-width'], '100%');
  assert.equal(stripLeft['min-width'], '0');

  const jumpBtn = declMap(qcss, '.cv .mq-strip-jump');
  assert.equal(jumpBtn['max-width'], '100%');
  assert.equal(jumpBtn['min-width'], '0');

  const jumpTitle = declMap(qcss, '.cv .mq-strip-jump > span');
  assert.equal(jumpTitle['min-width'], '0');
  assert.equal(jumpTitle.overflow, 'hidden');
  assert.equal(jumpTitle['text-overflow'], 'ellipsis');
  assert.equal(jumpTitle['white-space'], 'nowrap');

  const jumpBadge = declMap(qcss, '.cv .mq-strip-jump em');
  assert.equal(jumpBadge['font-style'], 'normal');
  assert.match(jumpBadge.flex ?? '', /^none|0\s+0\s+auto$/u);

  // 按钮本身提供 title，长标题被省略号收起时桌面悬停仍可读全名
  const qtsx = read('Quota.tsx');
  assert.match(qtsx, /className=\{`mq-strip-jump[\s\S]{0,220}title=/u);
});

test('回归 M3：顶部 3 秒巡检条超过 2 项告警不静默截尾，提供 +N 项展开与收起入口且双端样式合规', () => {
  const alerts = [
    { sourceId: 's1', title: 'Claude 网关', level: 'critical', badge: '已用完' },
    { sourceId: 's2', title: '模型额度', level: 'critical', badge: '已用完' },
    { sourceId: 's3', title: '团队额度', level: 'error', badge: '读取失败' },
  ];
  // <= 2 项时全部直出，不出现多余展开钮
  const two = Q.sliceStripAlerts(alerts.slice(0, 2), false);
  assert.equal(two.shown.length, 2);
  assert.equal(two.hidden.length, 0);
  assert.equal(two.expandable, false);

  // 3 项默认折叠：先露出 2 项 + 显式标出剩余 1 项，不静默丢弃
  const collapsed = Q.sliceStripAlerts(alerts, false);
  assert.deepEqual(collapsed.shown.map((x) => x.sourceId), ['s1', 's2']);
  assert.deepEqual(collapsed.hidden.map((x) => x.sourceId), ['s3']);
  assert.equal(collapsed.expandable, true);

  // 展开后全部 3 项可见，仍保留收起能力
  const expanded = Q.sliceStripAlerts(alerts, true);
  assert.deepEqual(expanded.shown.map((x) => x.sourceId), ['s1', 's2', 's3']);
  assert.equal(expanded.hidden.length, 0);
  assert.equal(expanded.expandable, true);

  const qtsx = read('Quota.tsx');
  assert.doesNotMatch(qtsx, /inspect\.alerts\.slice\(0,\s*2\)/u, '巡检条禁止写死 slice(0, 2) 静默截尾');
  assert.match(qtsx, /sliceStripAlerts\(inspect\.alerts,\s*stripExpanded\)/u);
  assert.match(qtsx, /data-testid="quota-strip-more"/u);
  assert.match(qtsx, /\+\$\{stripAlerts\.hidden\.length\} 项/u);

  const tcss = read('tags.css');
  assert.ok(tcss.includes('.mq-strip-more'), 'tags.css 须登记 .mq-strip-more 防折行压缩');
  const mcss = read('m/board-settings.css');
  assert.match(mcss, /\.cv\.m \.mq-strip-jump,\.cv\.m \.mq-strip-more\{min-height:var\(--hit\)/u);
  const qcss = read('quota.css');
  assert.doesNotMatch(qcss.replace(/\/\*[\s\S]*?\*\//gu, ''), /#[0-9a-fA-F]{3,8}\b/u);
});

test('周期额度（kind=other）：单列标“剩余”并直出窗口标签，不干扰 5h/7d 来源，混排 day+other 不画多余空横杠，看板右栏按优先级兜底', () => {
  const otherWin = (left, label = '月度周期', resets = at(0, 0, 15)) => ({
    kind: 'other',
    label,
    left,
    resets_at: resets,
    checked_at: NOW - 60,
  });
  const dayWin = (left, label = '今日', resets = at(0, 0, 1)) => ({
    kind: 'day',
    label,
    left,
    resets_at: resets,
    checked_at: NOW - 60,
  });

  // 1. 常量与文案：QUOTA_WINDOW_COLS 含 other，GAUGE_LAB / COL_HEAD 的 other 标“剩余”而非“日剩余”
  assert.deepEqual([...Q.QUOTA_WINDOW_COLS], ['5h', '7d', 'day', 'other']);
  assert.equal(Q.COL_HEAD.other, '剩余');
  const panel = read('Quota.tsx');
  assert.match(panel, /const GAUGE_LAB: Record<QuotaCol, string> = \{ '5h': '5 小时', '7d': '周', day: '日剩余', other: '剩余' \};/u);

  // 2. 仅有 other 的独立来源：单列 ['other']，detail 直出“月度周期”/“加量包”等非标准标签，过滤泛词“剩余”/“other”
  const planSrc = source({
    id: 'plan-cycle',
    kind: 'command',
    title: '订阅套餐',
    pooled: false,
    expand: true,
    accounts: [
      acct('月度套餐', [pool([otherWin(0.68, '月度周期')])]),
      acct('加量包', [pool([otherWin(0.15, '加量包')])]),
      acct('通用项', [pool([otherWin(0.5, '剩余')])]),
    ],
  });
  assert.deepEqual(Q.colsOf(planSrc), ['other']);
  const cCycle = Q.cellOf(planSrc, planSrc.accounts[0].pools[0], 'other', NOW, planSrc.accounts[0]);
  assert.deepEqual([cCycle.kind, cCycle.pct, cCycle.detail, cCycle.tight], ['bar', 68, '月度周期', false]);
  assert.match(cCycle.title, /^月度周期 剩 68%/u);
  const cPack = Q.cellOf(planSrc, planSrc.accounts[1].pools[0], 'other', NOW, planSrc.accounts[1]);
  assert.deepEqual([cPack.kind, cPack.pct, cPack.detail, cPack.tight], ['bar', 15, '加量包', true]);
  assert.equal(Q.accountWarn(planSrc, planSrc.accounts[1], NOW), true);
  assert.equal(Q.cellOf(planSrc, planSrc.accounts[2].pools[0], 'other', NOW, planSrc.accounts[2]).detail, undefined);

  // 用完的 other 窗口：outKind 落到 other，offWords 写“周期额度用完”
  const spentPool = pool([otherWin(0, '月度周期', at(0, 0, 5))], { state: 'spent', available_at: at(0, 0, 5) });
  const cOut = Q.cellOf(planSrc, spentPool, 'other', NOW);
  assert.deepEqual([cOut.kind, cOut.at, cOut.detail], ['out', '12 月 1 日 00:00 恢复', '月度周期']);
  assert.equal(
    Q.offWords(acct('月度套餐', [spentPool], { state: 'spent', available_at: at(0, 0, 5) }), spentPool),
    '周期额度用完，12 月 1 日 00:00 恢复',
  );
  const bareSpent = pool([otherWin(null, '加量包')], { state: 'spent', available_at: at(0, 0, 5) });
  assert.equal(Q.cellOf(planSrc, bareSpent, 'other', NOW).kind, 'out');
  assert.equal(Q.cellOf(planSrc, bareSpent, '5h', NOW).kind, 'none');

  // 3. 已有 5h/7d 的来源（含 gateway / rotates）即使附带 other 窗口仍保持两列不加第三列
  const with5h = source({
    id: 'cmd-5h',
    kind: 'command',
    accounts: [acct('A1', [pool([win('5h', 0.6), otherWin(0.8, '月度')])])],
  });
  const gwWithOther = source({
    id: 'gw-other',
    kind: 'gateway',
    accounts: [acct('A1', [pool([otherWin(0.8, '月度')])])],
  });
  assert.deepEqual(Q.colsOf(with5h), ['5h', '7d']);
  assert.deepEqual(Q.colsOf(gwWithOther), ['5h', '7d']);
  const daySrc = source({ id: 'daily', kind: 'command', pooled: false, accounts: [acct('m1', [pool([dayWin(0.7)])])] });
  const tables = Q.tablesOf([planSrc, daySrc, with5h]);
  assert.deepEqual(
    tables.map((t) => [t.cols, t.sources.map((x) => x.id)]),
    [
      [['5h', '7d'], ['cmd-5h']],
      [['day'], ['daily']],
      [['other'], ['plan-cycle']],
    ],
  );

  // 4. pooled: false 混有 day 和 other 行：整块 cols 为 ['day', 'other']，每行通过 poolDisplayCols 只画自己有的列，不画多余空横杠
  const mixed = source({
    id: 'mixed-plan',
    kind: 'command',
    title: '综合套餐',
    pooled: false,
    expand: true,
    accounts: [
      acct('每日体验', [pool([dayWin(1.0)])]),
      acct('月度订阅', [pool([otherWin(0.45, '月度')])]),
      acct('双窗组合', [pool([dayWin(0.8), otherWin(0.6, '加量包')])]),
      acct('暂无读数', [pool([])]),
    ],
  });
  const mixedCols = Q.colsOf(mixed);
  assert.deepEqual(mixedCols, ['day', 'other']);
  assert.deepEqual(Q.poolDisplayCols(mixed, mixed.accounts[0].pools[0], mixedCols), ['day']);
  assert.deepEqual(Q.poolDisplayCols(mixed, mixed.accounts[1].pools[0], mixedCols), ['other']);
  assert.deepEqual(Q.poolDisplayCols(mixed, mixed.accounts[2].pools[0], mixedCols), ['day', 'other']);
  assert.deepEqual(Q.poolDisplayCols(mixed, mixed.accounts[3].pools[0], mixedCols), ['day']);
  assert.equal(Q.sourceHealthOf(mixed, mixedCols, NOW).level, 'warn');
  assert.equal(Q.sourceHealthOf(mixed, mixedCols, NOW).badge, '剩 45%');

  // 满额收敛对 mixed 来源按各自实有窗口判断，100% 满额项超过 3 项自动折叠
  const mixedFull = source({
    id: 'mixed-full',
    kind: 'command',
    pooled: false,
    accounts: [
      acct('已消耗月包', [pool([otherWin(0.5, '月度')])]),
      acct('日1', [pool([dayWin(1)])]),
      acct('日2', [pool([dayWin(1)])]),
      acct('月1', [pool([otherWin(1, '月度')])]),
      acct('月2', [pool([otherWin(1, '加量包')])]),
    ],
  });
  const partMixed = Q.partitionFlatAccounts(mixedFull, Q.colsOf(mixedFull), NOW);
  assert.deepEqual(partMixed.visible.map((a) => a.name), ['已消耗月包']);
  assert.equal(partMixed.foldedFull.length, 4);

  // 双预算来源：两项 other 或 day+other 各单窗均支持桌面双列并排
  const budgetOther = source({
    id: 'budget-other',
    kind: 'command',
    pooled: false,
    accounts: [
      acct('个人 剩¥120/¥500', [pool([otherWin(0.24, '月度')])]),
      acct('团队 剩¥800/¥2000', [pool([otherWin(0.4, '季度')])]),
    ],
  });
  assert.equal(Q.isBudgetPairSource(budgetOther, Q.colsOf(budgetOther)), true);
  const budgetMix = source({
    id: 'budget-mix',
    kind: 'command',
    pooled: false,
    accounts: [
      acct('个人 剩¥120/¥500', [pool([dayWin(0.24)])]),
      acct('加量 剩¥800/¥2000', [pool([otherWin(0.4, '加量包')])]),
    ],
  });
  assert.equal(Q.isBudgetPairSource(budgetMix, Q.colsOf(budgetMix)), true);

  // 5. 看板右栏 selectBoardQuotaRows：无 7d/5h/day 时改读 other，已有任意标准窗时不混入 other
  const boardRows = QS.selectBoardQuotaRows(
    source({
      id: 'board-other',
      kind: 'command',
      pooled: false,
      accounts: [
        acct('月度充足', [pool([otherWin(0.72, '月度')])]),
        acct('加量偏紧', [pool([otherWin(0.12, '加量包')])]),
        acct('日窗优先', [pool([dayWin(0.8), otherWin(0.05, '加量包')])]),
        acct('周窗优先', [pool([win('7d', 0.65), otherWin(0.02, '月度')])]),
      ],
    }),
    NOW,
  );
  assert.deepEqual(
    boardRows.map((r) => [r.name, r.pct, r.tone]),
    [
      ['月度充足', 72, 'ok'],
      ['加量偏紧', 12, 'tight'],
      ['日窗优先', 80, 'ok'],
      ['周窗优先', 65, 'ok'],
    ],
  );
});
