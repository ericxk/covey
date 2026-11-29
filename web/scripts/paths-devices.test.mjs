// 「记忆」页的「路径与设备」一段（T985）：两段怎么认、设置页旧地址跳到哪、常用设备收不收成一行、常用路径每行的标签、
// 记忆页搜索和 ⌘K 里的常用路径命中；再读页面源码核对设置页摘掉了两个页签、记忆页有两段切换。
// 跑：node --import ./scripts/alias.mjs --test scripts/paths-devices.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as P from '../client/src/cv/pathsDevices.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (f) => readFileSync(join(CV, f), 'utf8');
const item = (extra = {}) => ({ name: 'demo-app', tail: 'work/demo-app', note: '', status: 'active', write_mode: 'worktree', branch: 'main', rules: [], live_topics: 0, ...extra });
const repos = (items, devices) => ({ home: { tail: 'absolute/work' }, items, worktrees: { total: 0, prunable: [] }, ...(devices ? { devices } : {}) });
const row = (extra = {}) => ({ alias: 'gpu-a', title: '训练机 A', note: '', access: 'read', listed: true, ssh: 'me@gpu-a', runs: true, link: null,
  node: null, check: null, checking: null, local: false, ...extra });
const LOCAL = row({ alias: 'local', title: '本机', listed: false, ssh: '', runs: false, local: true });
const nodes = (rows, extra = {}) => ({ summary: '', items: [], rows, can_add: true, can_add_device: true, adding: [], joins: [], ...extra });

test('两段：/settings/memory 是规矩与资料，/settings/memory/paths（和旧页签名 repos、devices、nodes）是路径与设备', () => {
  assert.equal(P.MEMORY_TO, '/settings/memory');
  assert.equal(P.PATHS_TO, '/settings/memory/paths');
  assert.deepEqual(P.SEGS.map((s) => [s.key, s.label, s.to]), [['memory', '规矩与资料', '/settings/memory'], ['paths', '路径与设备', '/settings/memory/paths']]);
  assert.equal(P.segOf(undefined), 'memory');
  assert.equal(P.segOf('review'), 'memory');
  assert.equal(P.segOf('log'), 'memory');
  for (const t of ['paths', 'repos', 'devices', 'nodes']) assert.equal(P.segOf(t), 'paths', t);
});

test('设置页的旧地址：常用路径、工作区（仓库模式下）去路径与设备，设备页去它的常用设备，别的不跳', () => {
  assert.equal(P.movedTo('repos', true), '/settings/memory/paths');
  assert.equal(P.movedTo('repos', false), '/settings/memory/paths');
  assert.equal(P.movedTo('workspace', true), '/settings/memory/paths');
  assert.equal(P.movedTo('workspace', false), null, '旧 Covey 没推 repos：「工作区」页照旧留在设置里');
  assert.equal(P.movedTo('nodes', true), '/settings/memory/paths?at=devices');
  assert.equal(P.movedTo('devices', false), '/settings/memory/paths?at=devices');
  for (const t of ['config', 'groups', 'proxy', 'quota', 'upgrade', 'memory', undefined]) assert.equal(P.movedTo(t, true), null, String(t));
  const tabs = [{ key: 'config', label: '配置' }, { key: 'repos', label: '常用路径' }, { key: 'groups', label: '群聊' }, { key: 'nodes', label: '设备' }, { key: 'proxy', label: '代答' }];
  assert.deepEqual(P.settingsTabsLeft(tabs).map((t) => t.key), ['config', 'groups', 'proxy']);
});

test('以前的记忆页地址：/memory、/memory/<页签> 都跳进设置里的「记忆」，路径与设备的几个去那一段，设备的再滚到常用设备', () => {
  assert.equal(P.memoryMoved(undefined), '/settings/memory');
  assert.equal(P.memoryMoved(''), '/settings/memory');
  assert.equal(P.memoryMoved('paths'), '/settings/memory/paths');
  assert.equal(P.memoryMoved('repos'), '/settings/memory/paths');
  assert.equal(P.memoryMoved('devices'), '/settings/memory/paths?at=devices');
  assert.equal(P.memoryMoved('nodes'), '/settings/memory/paths?at=devices');
  assert.equal(P.memoryMoved('review'), '/settings/memory/review');
  assert.equal(P.memoryMoved('log'), '/settings/memory/log');
});

test('跳转不丢参数：原地址的参数全带上，目标自带的（at=devices）留着，同名的以原地址为准', () => {
  assert.deepEqual(P.withSearch('/settings/memory', '?code=RK7M2Q'), { pathname: '/settings/memory', search: '?code=RK7M2Q' });
  assert.deepEqual(P.withSearch('/settings/memory', ''), { pathname: '/settings/memory', search: '' });
  assert.deepEqual(P.withSearch('/settings/memory/paths', '?path=covey'), { pathname: '/settings/memory/paths', search: '?path=covey' });
  assert.deepEqual(P.withSearch('/settings/memory/paths?at=devices', '?device=gpu-a'), { pathname: '/settings/memory/paths', search: '?at=devices&device=gpu-a' });
  assert.deepEqual(P.withSearch('/settings/memory/paths?at=devices', '?at=x'), { pathname: '/settings/memory/paths', search: '?at=x' });
  const many = P.withSearch('/settings/memory', '?scope=p%3Aabc&view=log&code=R1');
  assert.equal(many.pathname, '/settings/memory');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(many.search)), { scope: 'p:abc', view: 'log', code: 'R1' });
  // 中文名字也原样
  assert.equal(new URLSearchParams(P.withSearch(P.PATHS_TO, `?path=${encodeURIComponent('推荐服务')}`).search).get('path'), '推荐服务');
});

test('有没有路径与设备：推了 repos 或 nodes（错误条目也算），都没推就没有', () => {
  assert.equal(P.hasPaths(null), false);
  assert.equal(P.hasPaths({}), false);
  assert.equal(P.hasPaths({ repos: repos([]) }), true);
  assert.equal(P.hasPaths({ nodes: { error: 'x' } }), true);
  assert.equal(P.reposOf({ repos: { error: 'x' } }), null);
  assert.equal(P.errorOf({ error: '读不出来' }), '读不出来');
  assert.equal(P.errorOf(nodes([], { error: 'devices.json 坏了' })), '', '页里带 error 的设备页不是错误条目');
  assert.notEqual(P.nodesOf({ nodes: nodes([], { error: 'devices.json 坏了' }) }), null);
});

test('链接：?path= 指常用路径，?device= 指设备，?at=devices 滚到常用设备；太长的截断', () => {
  const q = (o) => ({ get: (k) => o[k] ?? null });
  assert.deepEqual(P.parsePathsLink(q({ path: ' covey ' })), { path: 'covey', device: '', at: '' });
  assert.equal(P.parsePathsLink(q({ path: 'x'.repeat(200) })).path.length, 64);
  assert.equal(P.pathHref('a b/c'), '/settings/memory/paths?path=a%20b%2Fc');
  assert.equal(P.deviceHref('gpu-a'), '/settings/memory/paths?device=gpu-a');
  assert.equal(P.homeLine(repos([])), '…/absolute/work');
  assert.equal(P.homeLine(null), '');
});

test('常用设备：没开多设备、只有本机、没有在加的，收成一行；有远端机器、有在加的、devices.json 坏了都展开', () => {
  assert.equal(P.devicesFolded(null), true, '没推设备页（没开多设备也没节点）');
  assert.equal(P.devicesFolded(nodes([LOCAL])), true, '只有 Covey 自己这台');
  assert.equal(P.devicesFolded(nodes([])), true);
  assert.equal(P.devicesFolded(nodes([LOCAL, row()])), false);
  assert.equal(P.devicesFolded(nodes([LOCAL], { adding: [{ alias: 'x', state: 'checking', message: '' }] })), false);
  assert.equal(P.devicesFolded(nodes([LOCAL], { adding: [{ alias: 'x', state: 'done', message: '' }] })), true);
  assert.equal(P.devicesFolded(nodes([LOCAL], { error: 'bad' })), false);
  // 旧 Covey（v45 及以前）没有 rows：看节点列表里有没有远端的
  assert.equal(P.devicesFolded({ summary: '', items: [{ alias: 'local', title: '本机', line: '', grey: false, local: true }] }), true);
  assert.equal(P.devicesFolded({ summary: '', items: [{ alias: 'b', title: 'b', line: '', grey: false, local: false }] }), false);
  assert.deepEqual(P.remoteRows(nodes([LOCAL, row()])).map((r) => r.alias), ['gpu-a']);
  assert.equal(P.canAddDevice(null), false);
  assert.equal(P.canAddDevice(nodes([], { can_add_device: false })), false);
  assert.equal(P.canAddDevice(nodes([])), true);
  assert.equal(P.canAddDevice({ summary: '', items: [] }), true, '旧 Covey 的节点页默认能加节点');
  assert.match(P.NO_DEVICES, /COVEY_DEVICES=1/u);
});

test('常用路径每行：所在设备（有设备才写）、类型、状态（可用 / 只读 / 已冻结）', () => {
  const local = repos([item(), item({ name: 'notes', kind: 'dir', status: 'readonly' }), item({ name: 'old', status: 'frozen' })]);
  assert.deepEqual(P.rowTags(local.items[0], local), [{ text: '仓库', tone: 'queued' }, { text: '可用', tone: 'result' }]);
  assert.deepEqual(P.rowTags(local.items[1], local).map((t) => t.text), ['目录', '只读']);
  assert.deepEqual(P.rowTags(local.items[2], local), [{ text: '仓库', tone: 'queued' }, { text: '已冻结', tone: 'stopped' }]);
  const far = repos([item(), item({ name: 'logs', kind: 'dir', device: 'gpu-a' }), item({ name: 'gone', device: 'gone' })], [{ alias: 'gpu-a', title: '训练机 A', access: 'read' }]);
  assert.deepEqual(far.items.map((it) => P.rowTags(it, far)[0].text), ['本机', '训练机 A', 'gone']);
  assert.equal(P.showPlace(local), false);
  assert.equal(P.showPlace(far), true);
});

test('搜索：名字、用途、路径尾巴、所在设备都能搜到，名字开头一样的在前，最多 n 条', () => {
  const p = repos([
    item({ name: 'covey-internal', note: '公司扩展' }),
    item({ name: 'covey', note: 'Covey 核心' }),
    item({ name: 'edge', tail: 'work/edge-gateway', note: '演示网关' }),
    item({ name: 'logs', kind: 'dir', device: 'gpu-a', tail: 'data/train/logs' }),
  ], [{ alias: 'gpu-a', title: '训练机 A', access: 'read' }]);
  assert.deepEqual(P.searchPaths(p, 'covey').map((h) => h.name), ['covey', 'covey-internal']);
  assert.deepEqual(P.searchPaths(p, 'COVEY').map((h) => h.name), ['covey', 'covey-internal'], '不分大小写');
  assert.deepEqual(P.searchPaths(p, '网关').map((h) => h.name), ['edge']);
  assert.deepEqual(P.searchPaths(p, 'gateway').map((h) => h.name), ['edge'], '路径尾巴');
  assert.deepEqual(P.searchPaths(p, '训练机').map((h) => h.name), ['logs'], '所在设备');
  assert.equal(P.searchPaths(p, 'covey')[0].line, '本机 · 仓库 · Covey 核心');
  assert.equal(P.searchPaths(p, 'logs')[0].line, '训练机 A · 目录 · …/data/train/logs');
  assert.deepEqual(P.searchPaths(p, ''), []);
  assert.deepEqual(P.searchPaths(null, 'covey'), []);
  assert.equal(P.searchPaths(p, 'o', 2).length, 2);
});

test('页面：「记忆」收进设置左侧目录（配置下面）、右边嵌记忆，侧栏没有记忆、待审核挂在「设置」上；设置页摘掉了常用路径、设备两页签，旧地址带参数跳走', () => {
  const st = src('Settings.tsx');
  for (const gone of ['ReposTab', 'DevicesTab', 'NodesTab', 'RepoRow', 'DeviceAdd', "case 'repos'", "case 'nodes'", 'repoRedirect', 'to="/memory"']) assert.ok(!st.includes(gone), gone);
  assert.match(st, /settingsTabsLeft\(RP\.tabsWithRepos\(/u);
  assert.match(st, /const moved: string \| null = movedTo\(tab,/u);
  assert.match(st, /if \(moved\) return <Navigate to=\{withSearch\(moved, loc\.search\)\} replace \/>;/u);
  assert.match(st, /\[\.\.\.covTabs\.slice\(0, 1\), MEMORY_TAB, \.\.\.covTabs\.slice\(1\)\]/u);
  assert.match(st, /<MemoryPane sub=\{sub\} \/>/u);
  assert.match(st, /mem\.mode === 'v37' \? <MainMemory \/>/u);
  assert.ok(st.includes('data-testid="settings-memory-pending"'));
  assert.ok(!st.includes("from './Settings'") && !src('PathsDevices.tsx').includes("from './Settings'"), '设置页和记忆不互相引用，共用的在 settingsOps.tsx');
  const mc = src('MemoryCenter.tsx');
  assert.match(mc, /<SegBar seg="paths"/u);
  assert.match(mc, /<PathsDevices \/>/u);
  assert.match(mc, /PD\.searchPaths\(repos, q\)/u);
  assert.ok(!mc.includes('<Head'), '嵌在设置页里，不另画页头');
  assert.ok(mc.includes('mc mc-embed'));
  assert.ok(mc.includes('data-testid="memory-path-hit"'));
  assert.ok(src('Search.tsx').includes('data-testid="search-path-hit"'));
  const pd = src('PathsDevices.tsx');
  for (const have of ['data-testid="paths-home"', '添加远端设备', '添加常用路径', 'id="pd-devices"', 'pd-path-', "what: 'device_check'", 'DV.accessPayload', 'RP.repoSetPayload', 'RP.prunePayload']) assert.ok(pd.includes(have), have);
  const shell = src('Shell.tsx');
  assert.ok(!shell.includes('nav-memory') && !shell.includes('<span className="t">记忆</span>'), '侧栏主导航没有记忆');
  assert.ok(shell.includes('data-testid="settings-pending"') && shell.includes('data-testid="tab-settings-pending"'), '左下角和手机底栏的「设置」透出待审核');
  assert.match(shell, /pending \? MEMORY_TO : upMark \? '\/settings\/upgrade' : '\/settings'/u);
  const app = readFileSync(join(CV, '..', 'app.tsx'), 'utf8');
  assert.match(app, /<Route path="settings\/:tab\/:sub" element=\{<SettingsPage \/>\} \/>/u);
  assert.match(app, /<Route path="memory" element=\{<MemoryMoved \/>\} \/>/u);
  assert.match(app, /<Route path="memory\/:tab" element=\{<MemoryMoved \/>\} \/>/u);
});

test('样式：路径与设备不写死颜色，不横向滚动；两段切换的字不折行，手机上点按区够高', () => {
  const css = src('pathsdevices.css');
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/iu);
  assert.doesNotMatch(css, /overflow-x:\s*(auto|scroll)/u);
  assert.match(css, /prefers-reduced-motion/u);
  const mc = src('memorycenter.css');
  assert.match(mc, /\.cv \.mc-seg a\{[^}]*white-space:nowrap/u);
  assert.match(mc.slice(mc.indexOf('@media (max-width:640px)')), /\.cv \.mc-seg a\{[^}]*height:38px/u);
});
