// ⌘K 快速切换（数据约定 v68）：本地怎么筛、怎么排、点了去哪，没字时列什么，服务端的结果怎么接上；外壳、侧栏、搜索页和负责人调度行的接法。
// 跑：npm run test:quick
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { archivePath, convPath, flatItems, matchPages, matchProjects, matchTopics, moveIndex, parseAtScope, quickSections } from '../client/src/cv/quickSwitch.ts';
import { searchTerms } from '../shared/search.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (f) => readFileSync(join(CV, f), 'utf8');

const topic = (key, number, title, extra = {}) => ({
  key, number, title, kind: 'topic', project_key: null, state: '空闲', unseen: false, updated_at: 100, ...extra,
});
const PROJECTS = [{ key: 'p1', title: '产品打磨 Covey', goal: '网页搜索与快切', status: '在做', updated_at: 50, counts: { topics: 3, waiting: 0, running: 1 } }];
const TOPICS = [
  topic('a', 514, '妙搭发布流程', { updated_at: 10 }),
  topic('b', 9, '日志报错排查', { state: '等你', updated_at: 20 }),
  topic('c', 77, '搜索弹窗', { project_key: 'p1', updated_at: 30, gist: { essence: '按会话聚合', goal: '' } }),
  topic('d', 12, '发布妙搭前的检查', { updated_at: 40, pinned_at: 5 }),
  { ...topic('lead', null, '负责人', { project_key: 'p1' }), kind: 'lead' },
  { ...topic('butler', null, '管家'), kind: 'butler' },
];
const projectsMap = new Map(PROJECTS.map((p) => [p.key, p]));
const keys = (list) => list.map((t) => t.key);

test('本地话题：号对上最前，标题打头、标题里有、别处依次，只列普通话题，只中专项名的不列', () => {
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('514'))), ['a']);
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('T77'))), ['c']);
  // “发布”：d 标题打头（档 1），a 标题里有（档 2）
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('发布'))), ['d', 'a']);
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('聚合'))), ['c'], '要点也算');
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('covey'))), [], '只中专项名不列');
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('covey 弹窗'))), ['c'], '专项名加标题');
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('妙搭 检查'))), ['d'], '多词都要中');
  assert.deepEqual(keys(matchTopics(TOPICS, projectsMap, searchTerms('负责人'))), [], '负责人随专项走');
});

test('专项、页面：名字或目标里每个词都中；T 号不找专项；没有管家时没有大厅；历史专项与 /projects 随时可搜', () => {
  assert.deepEqual(matchProjects(PROJECTS, searchTerms('快切')).map((p) => p.key), ['p1']);
  assert.deepEqual(matchProjects(PROJECTS, searchTerms('T1')).map((p) => p.key), []);
  assert.deepEqual(matchPages(searchTerms('设置'), true).map((p) => p.to), ['/settings']);
  assert.deepEqual(matchPages(searchTerms('memory'), true).map((p) => p.to), ['/settings/memory']);
  assert.deepEqual(matchPages(searchTerms('历史专项'), true).map((p) => p.to), ['/projects']);
  assert.deepEqual(matchPages(searchTerms('projects'), true).map((p) => p.to), ['/projects']);
  assert.ok(matchPages(searchTerms('管家'), false).length === 0);
  assert.ok(matchPages([], true).length <= 4);

  // 多个历史专项均可被 ⌘K 命中（上限 8 条不被 4 条截断），且 meta 明确标出已结束/收起/已停止/已取消状态
  const manyProjects = [
    ...PROJECTS,
    { key: 'h1', title: '归档排查一', goal: '历史记录', status: '做完', updated_at: 40, counts: { topics: 5, waiting: 0, running: 0 } },
    { key: 'h2', title: '归档排查二', goal: '历史记录', status: '收起', updated_at: 39, counts: { topics: 2, waiting: 0, running: 0 } },
    { key: 'h3', title: '归档排查三', goal: '历史记录', status: '停住', status_reason: '主人停止', updated_at: 38, counts: { topics: 1, waiting: 0, running: 0 } },
    { key: 'h4', title: '归档排查四', goal: '历史记录', status: '已取消', updated_at: 37, counts: { topics: 0, waiting: 0, running: 0 } },
    { key: 'h5', title: '归档排查五', goal: '历史记录', status: '做完', updated_at: 36, counts: { topics: 3, waiting: 0, running: 0 } },
    { key: 'h6', title: '归档排查六', goal: '历史记录', status: '做完', updated_at: 35, counts: { topics: 4, waiting: 0, running: 0 } },
  ];
  const qs = quickSections({ ...base, projects: manyProjects, q: '归档排查' });
  const projSec = qs.find((s) => s.key === 'projects');
  assert.ok(projSec, '⌘K 应返回命中的历史专项分组');
  assert.equal(projSec.items.length, 6, '6 个历史专项全部命中，不被 4 条上限截断');
  assert.equal(projSec.items[0].meta, '做完 · 5 个话题');
  assert.equal(projSec.items[1].meta, '收起 · 2 个话题');
  assert.equal(projSec.items[2].meta, '已停止 · 1 个话题');
  assert.equal(projSec.items[3].meta, '已取消');
});

test('地址：话题页、大厅、负责人在专项页的对话，seq 定位到那一轮；历史话题带 fetch=1', () => {
  assert.equal(convPath('topic', 'a b', null, 3), '/topics/a%20b?seq=3');
  assert.equal(convPath('butler', 'x', null, 2), '/butler?seq=2');
  assert.equal(convPath('lead', 'l', 'p1', 7), '/projects/p1/chat?seq=7');
  assert.equal(convPath('lead', 'l', null), '/topics/l');
  assert.equal(archivePath('k'), '/topics/k?fetch=1');
});

const base = { topics: TOPICS, projects: PROJECTS, hasButler: true, memory: [], server: null, now: 1000 * 86400 };

test('没字时：置顶、等你和在做、最近、页面', () => {
  const s = quickSections({ ...base, q: '' });
  assert.deepEqual(s.map((x) => x.key), ['pinned', 'live', 'recent', 'pages']);
  assert.deepEqual(s[0].items.map((i) => i.id), ['t:d']);
  assert.deepEqual(s[1].items.map((i) => i.id), ['t:b']);
  assert.ok(!s[2].items.some((i) => i.id === 't:d' || i.id === 't:b'), '不重复');
});

test('有字时：本地先出，服务端的对话正文和历史话题接在后面，已经列过的会话不重复；最后一条去搜索页', () => {
  const server = {
    terms: ['发布'],
    groups: [
      { topic_key: 'a', number: 514, title: '妙搭发布流程', kind: 'topic', project_key: null, fields: ['title'], count: 2, hits: [{ seq: 4, role: 'agent', by: null, snippet: '发布时报错', at: 1 }], at: 1 },
      { topic_key: 'lead', number: null, title: '负责人', kind: 'lead', project_key: 'p1', fields: [], count: 1, hits: [{ seq: 9, role: 'agent', by: null, snippet: '派了发布', at: 2 }], at: 2 },
    ],
    projects: [],
    archived: [{ key: 'old', number: 178, title: '老的发布记录', project: '', essence: '', at: 960 * 86400 }],
    more: false,
  };
  const s = quickSections({ ...base, q: '发布', server });
  assert.deepEqual(s.map((x) => x.key), ['topics', 'turns', 'archive', 'all']);
  assert.deepEqual(s[1].items.map((i) => [i.title, i.to]), [['产品打磨 Covey · 负责人', '/projects/p1/chat?seq=9']]);
  assert.deepEqual(s[2].items.map((i) => [i.number, i.to, i.meta, i.fetch]), [[178, '/topics/old?fetch=1', '40 天前', true]]);
  assert.equal(s.at(-1).items[0].to, '/search?q=%E5%8F%91%E5%B8%83');
  // T 号只在历史里：历史排最前
  const t = quickSections({ ...base, q: 'T178', server: { ...server, archived: [server.archived[0]] } });
  assert.equal(t[0].key, 'archive');
  // 本地有这个号：话题排最前
  assert.equal(quickSections({ ...base, q: 'T514', server })[0].key, 'topics');
  assert.equal(flatItems(s).length, s.reduce((n, x) => n + x.items.length, 0));
});

test('上下键绕回', () => {
  assert.equal(moveIndex(0, -1, 5), 4);
  assert.equal(moveIndex(4, 1, 5), 0);
  assert.equal(moveIndex(2, 1, 0), 0);
});

test('作用域与 @负责人 语法：限定管家或指定专项时同步过滤本地话题、服务端正文与 30 天归档', () => {
  assert.deepEqual(parseAtScope('@管家 发布', PROJECTS, true), { scope: 'butler', rest: '发布', prefix: null });
  assert.deepEqual(parseAtScope('@产品 弹窗', PROJECTS, true), { scope: 'p1', rest: '弹窗', prefix: null });
  assert.deepEqual(parseAtScope('@管', PROJECTS, true), { scope: null, rest: '', prefix: '管' });
  assert.deepEqual(parseAtScope('@不存在 词', PROJECTS, true), { scope: null, rest: '@不存在 词', prefix: null });

  const server = {
    terms: ['发布'],
    groups: [
      { topic_key: 'x1', number: 88, title: '管家正文命中', kind: 'topic', project_key: null, fields: [], count: 1, hits: [{ seq: 2, role: 'agent', by: null, snippet: '管家发布', at: 1 }], at: 1 },
      { topic_key: 'g_chat', number: 89, title: '群聊正文命中', kind: 'topic', project_key: null, fields: [], count: 1, hits: [{ seq: 3, role: 'agent', by: null, snippet: '群聊发布', at: 1 }], at: 1 },
      { topic_key: 'lead', number: null, title: '负责人', kind: 'lead', project_key: 'p1', fields: [], count: 1, hits: [{ seq: 9, role: 'agent', by: null, snippet: '专项发布', at: 2 }], at: 2 },
    ],
    projects: [],
    archived: [
      { key: 'old_b', number: 178, title: '管家老发布', project: '', essence: '', at: 960 * 86400 },
      { key: 'old_p', number: 179, title: '专项老发布', project: '产品打磨 Covey', essence: '', at: 950 * 86400 },
    ],
    more: false,
  };
  const chatTopic = topic('g_chat', 89, '群聊里的话题', { chat: { key: 'c_1', space: 'team', name: '测试群' } });

  // 通过 @管家 前缀限定只看管家散话题、管家正文（排除群聊正文）和无专项归档
  const butlerRes = quickSections({ ...base, topics: [...TOPICS, chatTopic], q: '@管家 发布', server });
  assert.deepEqual(butlerRes.map((x) => x.key), ['topics', 'turns', 'archive', 'all']);
  assert.deepEqual(butlerRes[0].items.map((i) => i.id), ['t:d', 't:a']);
  assert.deepEqual(butlerRes[1].items.map((i) => i.id), ['g:x1']);
  assert.deepEqual(butlerRes[2].items.map((i) => i.id), ['a:old_b']);
  assert.equal(butlerRes.at(-1).items[0].to, '/search?q=%E5%8F%91%E5%B8%83');

  // 通过显式 scope='p1' 限定只看专项 p1 下的话题、负责人正文与专项归档
  const projRes = quickSections({ ...base, q: '发布', scope: 'p1', server });
  assert.deepEqual(projRes.map((x) => x.key), ['turns', 'archive', 'all']);
  assert.deepEqual(projRes[0].items.map((i) => i.id), ['g:lead']);
  assert.deepEqual(projRes[1].items.map((i) => i.id), ['a:old_p']);
});

test('接法：外壳挂快切，侧栏不再抢 ⌘K、角标点了打开快切；支持作用域胶囊与 ⌘1–9 直达；搜索页走按会话聚合；负责人调度是折叠的一行；老话题先取回', () => {
  assert.match(src('Shell.tsx'), /<QuickSwitch \/>/);
  const side = src('Sidebar.tsx');
  assert.doesNotMatch(side, /e\.key\.toLowerCase\(\) === 'k'/);
  assert.match(side, /openQuickSwitch\(\)/);
  const qs = src('QuickSwitch.tsx');
  assert.match(qs, /e\.key\.toLowerCase\(\) === 'k'/);
  assert.match(qs, /e\.nativeEvent\.isComposing/);
  assert.match(qs, /role="listbox"/);
  assert.match(qs, /data-testid="qs-scopes"/);
  assert.match(qs, /\/\^\[1-9\]\$\/u\.test\(e\.key\)/);
  assert.match(src('Search.tsx'), /useSearchResult\(term\)/);
  assert.match(src('Conversation.tsx'), /<ActRow\b/u);
  assert.match(src('ActRow.tsx'), /aria-expanded=\{open\}/u);
  assert.match(src('TopicPage.tsx'), /<ArchiveFetch topicKey=\{key\} here=\{false\} \/>/);
  assert.match(src('ArchiveFetch.tsx'), /kind: 'topic_fetch'/);
});
