// 设置页「能做什么」（只读，/settings/about）：取数兜底、分组和先后、开关名切等宽、改开关命令、入口和搜索。跑：npm run test:about
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as A from '../client/src/cv/about.ts';
import * as S from '../client/src/cv/settingsSearch.ts';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');
const DEMO = JSON.parse(read('./fixtures/about-demo.json')).about;

test('about 缺了、形状不对是 null（旧 Covey 不推）；缺的列表当空的，开关只认 true', () => {
  assert.equal(A.aboutOf(undefined), null);
  assert.equal(A.aboutOf({}), null);
  assert.equal(A.aboutOf({ about: { host: 'x' } }), null);
  assert.equal(A.aboutOf({ about: { features: 'x' } }), null);
  const a = A.aboutOf({ about: { features: [{ name: '看板', on: 1 }, null, { group: 'see' }], down: [['Codex', '没装'], ['坏的']] } });
  assert.deepEqual(a, { host: '', harnesses: [], down: [['Codex', '没装']], groups: [], extensions: [], state_dir: '',
    features: [{ name: '看板', group: '', good: '', on: false, line: '', switch: '' }] });
  assert.equal(A.aboutOf({ about: DEMO }).features.length, 22);
});

test('按 groups 的先后分组，组名后的数是开着几项；开着的在前，同样开或关的照原来的先后', () => {
  const g = A.aboutGroups(A.aboutOf({ about: DEMO }));
  assert.deepEqual(g.map((x) => `${x.title} ${x.on}/${x.total}`), ['交给它办事 5/7', '不断、不丢 6/7', '看得全、记得住 6/8']);
  const work = g[0].features.map((f) => f.name);
  assert.deepEqual(work, ['管家', '同时做几件事', '专项', '负责人自己往下推', '到点回来看', '整理专项', '代答']);
});

test('组不在 groups 里的功能归最后一组（同卡片）；没给 groups 时全在“能做的”；空组不画', () => {
  const base = { host: '', harnesses: [], down: [], extensions: [], state_dir: '' };
  const f = (name, group, on) => ({ name, group, good: '', on, line: '', switch: '' });
  const g = A.aboutGroups({ ...base, groups: [['work', '交给它办事'], ['safe', '不断、不丢'], ['see', '看得全']],
    features: [f('甲', 'work', false), f('乙', 'zzz', true), f('丙', '', false)] });
  assert.deepEqual(g.map((x) => [x.key, x.features.map((y) => y.name).join('')]), [['work', '甲'], ['see', '乙丙']]);
  assert.deepEqual(A.aboutGroups({ ...base, groups: [], features: [f('甲', 'x', true)] }).map((x) => x.title), ['能做的']);
});

test('说明里的开关名切出来放等宽字，其余照原样', () => {
  assert.deepEqual(A.codeParts('设 COVEY_PROJECT_TIDY=suggest'), [{ code: false, text: '设 ' }, { code: true, text: 'COVEY_PROJECT_TIDY=suggest' }]);
  assert.deepEqual(A.codeParts('先开专项（COVEY_PROJECTS=1），再设这四个开关为 1：COVEY_PROJECT_ASK、COVEY_PROJECT_MEMORY').filter((p) => p.code).map((p) => p.text),
    ['COVEY_PROJECTS=1', 'COVEY_PROJECT_ASK', 'COVEY_PROJECT_MEMORY']);
  assert.deepEqual(A.codeParts('菜单「代答」管'), [{ code: false, text: '菜单「代答」管' }]);
  assert.deepEqual(A.codeParts(''), []);
});

test('改开关的命令带服务的状态目录，先 --dry-run；没给目录写占位', () => {
  assert.equal(A.switchCommand(A.aboutOf({ about: DEMO })), 'python3 -B bin/covey_service.py set --state-dir ~/covey-state --dry-run 开关=值');
  assert.match(A.switchCommand({ ...A.aboutOf({ about: DEMO }), state_dir: '' }), /--state-dir <状态目录> /);
});

test('设置搜索：推了 about 才有这一段；搜“能做什么”“扩展”“Harness”都中，点了去 /settings/about', () => {
  const tabs = [{ key: 'config', label: '配置' }, A.ABOUT_TAB];
  const data = { tabs: [], feishu: '', about: DEMO };
  const groups = S.searchGroups(data, tabs);
  const about = groups.find((x) => x.id === 'about:all');
  assert.ok(about);
  assert.equal(about.tab, 'about');
  assert.ok(about.items.every((i) => i.kind === 'link' && i.to === A.ABOUT_TO));
  for (const q of ['能做什么', '扩展', 'Harness', 'harness']) assert.ok(S.filterGroups(groups, q).some((x) => x.id === 'about:all'), q);
  assert.deepEqual(S.filterGroups(groups, '代答').find((x) => x.id === 'about:all').items.map((i) => i.key), ['about:f:代答']);
  assert.ok(S.filterGroups(groups, 'Antigravity').find((x) => x.id === 'about:all').items.some((i) => i.key === 'about:down:Antigravity'));
  assert.equal(S.searchGroups({ ...data, about: undefined }, tabs).some((x) => x.id === 'about:all'), false);
  assert.equal(S.searchGroups(data, [{ key: 'config', label: '配置' }]).some((x) => x.id === 'about:all'), false);
});

test('入口：设置页目录最后一项、手机首页有图标、直接打开不跳走；没推时一句还没同步，不用“暂无”开头', () => {
  const page = read('../client/src/cv/Settings.tsx');
  assert.match(page, /about \? \[\.\.\.withUpgrade, ABOUT_TAB\] : withUpgrade/);
  assert.match(page, /tab !== ABOUT_TAB\.key && \(desktop \?/);
  assert.match(page, /<AboutTab about=\{about\} \/>/);
  assert.match(read('../client/src/cv/SettingsHome.tsx'), /\n {2}about: Info,\n/);
  const view = read('../client/src/cv/settings/AboutTab.tsx');
  const missing = view.match(/data-testid="about-missing">([^<]+)</)[1];
  assert.ok(!missing.startsWith('暂无') && missing.includes('还没同步'), missing);
  assert.match(view, /开着 \{g\.on\}\/\{g\.total\}/);
  assert.equal(A.ABOUT_TO, `/settings/${A.ABOUT_TAB.key}`);
});

test('搜索结果里跳转的那一下：「能做什么」写“看详情”，别的段缺省“去<分类名>”（不再写死“去工作空间”）', () => {
  const view = read('../client/src/cv/settings/SearchResults.tsx');
  assert.match(view, /data-testid="settings-workspace-hit">\{g\.go \?\? `去\$\{g\.tabLabel\}`\}<\/Link>/);
  assert.match(view, /data-testid=\{`settings-\$\{g\.tab\}-hit`\}>\{g\.go \?\? `去\$\{g\.tabLabel\}`\}<\/Link>/);
  assert.doesNotMatch(view, />去工作空间</);
  const g = S.searchGroups({ tabs: [], feishu: '', about: DEMO }, [A.ABOUT_TAB]).find((x) => x.id === 'about:all');
  assert.equal(g.go, '看详情');
  assert.notEqual(g.title, g.tabLabel);
});
