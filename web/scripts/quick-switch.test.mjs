// ⌘K 快速切换（数据约定 v68）：本地怎么筛、怎么排、点了去哪，没字时列什么，服务端的结果怎么接上；外壳、侧栏、搜索页和负责人调度行的接法。
// 跑：npm run test:quick
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  archivePath,
  buildSearchPageUrl,
  convPath,
  flatItems,
  keepActiveAfterExpand,
  matchPages,
  matchProjects,
  matchTopics,
  moveIndex,
  parseAtScope,
  QUICK_MOST,
  QUICK_SCOPED_RENDER_BATCH,
  QUICK_SCOPED_RENDER_THRESHOLD,
  quickSections,
  sliceVisibleSections,
  stepQuickSwitchIndex,
  topicHit,
} from '../client/src/cv/quickSwitch.ts';
import {
  getSearchIndex,
  matchSidebarProject,
  matchSidebarTopicTier,
  searchTopicsIndexed,
} from '../client/src/cv/searchIndex.ts';
import { allowsOlderCatalog, markParts, searchTerms } from '../shared/search.ts';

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

test('地址：话题页、大厅、负责人在专项页的对话，seq 定位到那一轮；更早话题直接进话题页自动载入', () => {
  assert.equal(convPath('topic', 'a b', null, 3), '/topics/a%20b?seq=3');
  assert.equal(convPath('butler', 'x', null, 2), '/butler?seq=2');
  assert.equal(convPath('lead', 'l', 'p1', 7), '/projects/p1/chat?seq=7');
  assert.equal(convPath('lead', 'l', null), '/topics/l');
  assert.equal(archivePath('k'), '/topics/k');
});

const base = { topics: TOPICS, projects: PROJECTS, hasButler: true, memory: [], server: null, now: 1000 * 86400 };

test('没字时：置顶、等你和在做、最近、页面', () => {
  const s = quickSections({ ...base, q: '' });
  assert.deepEqual(s.map((x) => x.key), ['pinned', 'live', 'recent', 'pages']);
  assert.deepEqual(s[0].items.map((i) => i.id), ['t:d']);
  assert.deepEqual(s[1].items.map((i) => i.id), ['t:b']);
  assert.ok(!s[2].items.some((i) => i.id === 't:d' || i.id === 't:b'), '不重复');
});

test('有字时：近期与更早话题同列「话题」组（更早排在近期后，不单列历史分组），对话正文接在后面；最后一条去搜索页', () => {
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
  assert.deepEqual(s.map((x) => x.key), ['topics', 'turns', 'all']);
  // 近期命中 d、a 在前，更早命中 old 紧接其后，无单独历史分组且无 fetch 标记
  assert.deepEqual(s[0].items.map((i) => [i.id, i.to, i.older ?? false]), [
    ['t:d', '/topics/d', false],
    ['t:a', '/topics/a', false],
    ['t:old', '/topics/old', true],
  ]);
  assert.equal(s[0].items[2].meta, '40 天前');
  assert.deepEqual(s[1].items.map((i) => [i.title, i.to]), [['产品打磨 Covey · 负责人', '/projects/p1/chat?seq=9']]);
  assert.equal(s.at(-1).items[0].to, '/search?q=%E5%8F%91%E5%B8%83');
  // T 号只在更早里：在「话题」组内排首位
  const t = quickSections({ ...base, q: 'T178', server: { ...server, archived: [server.archived[0]] } });
  assert.equal(t[0].key, 'topics');
  assert.equal(t[0].items[0].number, 178);
  // 本地有这个号：排首位
  assert.equal(quickSections({ ...base, q: 'T514', server })[0].key, 'topics');
  // catalog 本地预热索引直接命中更早话题（无需等服务端）
  const fromCatalog = quickSections({
    ...base,
    q: '旧脚本',
    catalog: [{ key: 'cat1', number: 88, title: '旧脚本排查', project_key: 'p1', essence: '要点', at: 900 * 86400, chat: '' }],
  });
  assert.equal(fromCatalog[0].key, 'topics');
  assert.equal(fromCatalog[0].items[0].id, 't:cat1');
  assert.equal(fromCatalog[0].items[0].sub, '产品打磨 Covey');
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
      { topic_key: 'x1', number: 88, title: '管家正文命中', kind: 'topic', project_key: null, fields: [], count: 1, hits: [{ seq: 2, role: 'agent', by: null, snippet: '管家发布', at: 1 }], at: 1, chat: '' },
      { topic_key: 'g_chat', number: 89, title: '群聊正文命中', kind: 'topic', project_key: null, fields: [], count: 1, hits: [{ seq: 3, role: 'agent', by: null, snippet: '群聊发布', at: 1 }], at: 1, chat: 'c_1' },
      { topic_key: 'lead', number: null, title: '负责人', kind: 'lead', project_key: 'p1', fields: [], count: 1, hits: [{ seq: 9, role: 'agent', by: null, snippet: '专项发布', at: 2 }], at: 2 },
    ],
    projects: [],
    archived: [
      { key: 'old_b', number: 178, title: '管家老发布', project: '', essence: '', at: 960 * 86400, chat: '', project_key: null },
      { key: 'old_p', number: 179, title: '专项老发布', project: '产品打磨 Covey', essence: '', at: 950 * 86400, chat: '', project_key: 'p1' },
    ],
    more: false,
  };
  const chatTopic = topic('g_chat', 89, '群聊里的话题', { chat: { key: 'c_1', space: 'team', name: '测试群' } });

  // 通过 @管家 前缀限定只看管家散话题（近期在前、更早在后）与管家正文（排除群聊）
  const butlerRes = quickSections({ ...base, topics: [...TOPICS, chatTopic], q: '@管家 发布', server });
  assert.deepEqual(butlerRes.map((x) => x.key), ['topics', 'turns', 'all']);
  assert.deepEqual(butlerRes[0].items.map((i) => i.id), ['t:d', 't:a', 't:old_b']);
  assert.deepEqual(butlerRes[1].items.map((i) => i.id), ['g:x1']);
  assert.equal(butlerRes.at(-1).items[0].to, '/search?q=%E5%8F%91%E5%B8%83&scope=butler');

  // 通过显式 scope='p1' 限定只看专项 p1 下的话题（含更早）与负责人正文
  const projRes = quickSections({ ...base, q: '发布', scope: 'p1', server });
  assert.deepEqual(projRes.map((x) => x.key), ['topics', 'turns', 'all']);
  assert.deepEqual(projRes[0].items.map((i) => i.id), ['t:old_p']);
  assert.deepEqual(projRes[1].items.map((i) => i.id), ['g:lead']);
});

test('限定管家：服务端补来的更早群聊话题不混进来，旧响应没带群聊和专项键时先拿本地索引核对、核对不了不算管家', () => {
  const row = (key, number, title, extra = {}) => ({ key, number, title, project_key: null, essence: '', at: 900 * 86400, chat: '', ...extra });
  const hit = (key, number, title, extra = {}) => ({ key, number, title, project: '', essence: '', at: 900 * 86400, ...extra });
  const server = (archived) => ({ terms: [], groups: [], projects: [], archived, more: false });
  const ids = (res) => (res.find((x) => x.key === 'topics')?.items ?? []).map((i) => i.id);
  const ask = (q, archived, catalog = []) => quickSections({ ...base, q, scope: 'butler', server: server(archived), catalog });

  // 新服务端：带了 chat 和 project_key，群聊的、在现有专项里的都不算管家；专项已经删了的照旧算管家（同近期话题）
  const fresh = [
    hit('g7', 7, '报表甲', { chat: 'c_9', project_key: null }),
    hit('mine', 8, '报表甲私聊', { chat: '', project_key: null }),
    hit('inp', 9, '报表甲专项', { project: '产品打磨 Covey', chat: '', project_key: 'p1' }),
    hit('gonep', 10, '报表甲旧专项', { chat: '', project_key: 'p_deleted' }),
  ];
  assert.deepEqual(ids(ask('报表甲', fresh)), ['t:mine', 't:gonep']);
  // 服务端按号查只回号对上的那一条
  assert.deepEqual(ids(ask('T7', [fresh[0]])), [], '编号精确命中的群聊话题也不算管家');
  assert.deepEqual(ids(ask('T8', [fresh[1]])), ['t:mine']);

  // 旧响应没带两个字段：本地同键的索引行说是群聊就排除、说是私聊就收；本地也没有就不收
  const legacy = [hit('g7', 7, '报表甲'), hit('mine', 8, '报表甲私聊'), hit('unknown', 11, '报表甲不明')];
  const local = [row('g7', 7, '报表甲', { chat: 'c_9' }), row('mine', 8, '报表甲私聊')];
  assert.deepEqual(ids(ask('报表甲', legacy, local)), ['t:mine']);
  assert.deepEqual(ids(ask('T7', [legacy[0]], local)), []);
  assert.deepEqual(ids(ask('T11', [legacy[2]], [])), [], '核对不了的不当管家私聊');

  // 本地索引行自己也走同一套：群聊行不进管家范围；不限范围时群聊行的第二行写“群聊”不写“管家”
  assert.deepEqual(ids(ask('报表甲', [], local)), ['t:mine']);
  const all = quickSections({ ...base, q: '报表甲', server: server(fresh), catalog: [] });
  const subs = Object.fromEntries(all.find((x) => x.key === 'topics').items.map((i) => [i.id, i.sub]));
  assert.equal(subs['t:g7'], '群聊');
  assert.equal(subs['t:mine'], '管家');
  assert.equal(subs['t:inp'], '产品打磨 Covey');
});

test('归属按 key 逐项合并再过滤：服务端已归进专项的旧私聊只出现在专项里；只带专项键的也认；同名专项不靠名字猜；正文结果的群聊归属对齐', () => {
  const row = (key, number, title, extra = {}) => ({ key, number, title, project_key: null, essence: '', at: 900 * 86400, chat: '', ...extra });
  const hit = (key, number, title, extra = {}) => ({ key, number, title, project: '', essence: '', at: 900 * 86400, ...extra });
  const ids = (res) => (res.find((x) => x.key === 'topics')?.items ?? []).map((i) => i.id);
  const ask = (q, scope, archived, catalog = [], projects = PROJECTS) =>
    quickSections({ ...base, projects, q, scope, server: { terms: [], groups: [], projects: [], archived, more: false }, catalog });

  // 本地预热的索引还记着 K 是私聊，服务端这次说它已归进 p1：只在 p1 里，不同时出现在管家下
  const local = [row('k_moved', 31, '账单旧私聊')];
  const fresh = [hit('k_moved', 31, '账单旧私聊', { project: '产品打磨 Covey', chat: '', project_key: 'p1' })];
  assert.deepEqual(ids(ask('账单', 'butler', fresh, local)), [], '管家下不再列');
  assert.deepEqual(ids(ask('账单', 'p1', fresh, local)), ['t:k_moved'], '专项里列一次');
  const subs = Object.fromEntries(ask('账单', 'all', fresh, local).find((x) => x.key === 'topics').items.map((i) => [i.id, i.sub]));
  assert.equal(subs['t:k_moved'], '产品打磨 Covey', '第二行写合并后的专项名');

  // 只带了 project_key 没带 chat：已知的专项键照样用
  const halfKnown = [hit('k_half', 32, '账单半新', { project: '产品打磨 Covey', project_key: 'p1' })];
  assert.deepEqual(ids(ask('账单半新', 'p1', halfKnown)), ['t:k_half']);
  assert.deepEqual(ids(ask('账单半新', 'butler', halfKnown)), [], '群聊不知道，不算管家私聊');

  // 两个同名专项：旧响应没带归属、本地也没有时，不按名字猜它属于哪一个
  const twins = [...PROJECTS, { key: 'p2', title: '产品打磨 Covey', goal: '', status: '在做', updated_at: 40, counts: { topics: 1, waiting: 0, running: 0 } }];
  const legacy = [hit('k_old', 33, '账单老话题', { project: '产品打磨 Covey' })];
  assert.deepEqual(ids(ask('账单老话题', 'p1', legacy, [], twins)), []);
  assert.deepEqual(ids(ask('账单老话题', 'p2', legacy, [], twins)), []);
  assert.deepEqual(ids(ask('账单老话题', 'p1', legacy)), ['t:k_old'], '名字不重时照旧按名字认');

  // 正文结果：服务端带了群聊键就用；旧响应没带时近期快照里有、是私聊才算管家，快照还没到的新话题不算
  const group = (topic_key, number, extra = {}) => ({
    topic_key, number, title: `正文${number}`, kind: 'topic', project_key: null, fields: [], count: 1,
    hits: [{ seq: 1, role: 'agent', by: null, snippet: '提到账单', at: 1 }], at: 1, ...extra,
  });
  const turns = (groups, topics = TOPICS) => (quickSections({ ...base, topics, q: '账单', scope: 'butler', server: { terms: [], groups, projects: [], archived: [], more: false } })
    .find((x) => x.key === 'turns')?.items ?? []).map((i) => i.id);
  assert.deepEqual(turns([group('n_chat', 41, { chat: 'oc_new' }), group('n_dm', 42, { chat: '' })]), ['g:n_dm']);
  assert.deepEqual(turns([group('n_unknown', 43)]), [], '快照还没到、旧响应没带群聊键：不算管家私聊');
  assert.deepEqual(turns([group('a', 514)]), ['g:a'], '快照里有、是私聊');
  const chatSnap = [...TOPICS, topic('g_new', 44, '群里新话题', { chat: { key: 'oc_new', space: 'team', name: '新群' } })];
  assert.deepEqual(turns([group('g_new', 44)], chatSnap), [], '快照里是群聊');
});

test('限定范围空输入与筛选解除 8 条截断：43+ 条专项完整倒序列出、超大专项分批追加，全局 all 保持精简上限', () => {
  const bigProjects = [
    { key: 'p_big', title: '长标题专项瓶颈定位与消融分析', goal: '全量复盘与消融', status: '在做', updated_at: 999999, counts: { topics: 50, waiting: 1, running: 1 } },
    { key: 'p_other', title: '其他无关专项', goal: '对照隔离', status: '在做', updated_at: 888888, counts: { topics: 10, waiting: 0, running: 0 } },
  ];
  const bigTopics = [];
  // 2 条置顶
  for (let i = 1; i <= 2; i += 1) {
    bigTopics.push(topic(`pin_${i}`, 2000 + i, `关键排查置顶 ${i}`, {
      project_key: 'p_big',
      updated_at: 50000 + i * 10,
      pinned_at: 100 + i,
    }));
  }
  // 2 条活跃（等你 / 在做）
  bigTopics.push(topic('live_1', 2101, '关键排查等你确认', { project_key: 'p_big', state: '等你', updated_at: 60000 }));
  bigTopics.push(topic('live_2', 2102, '关键排查运行中', { project_key: 'p_big', state: '在做', updated_at: 60010 }));
  // 43 条最近完结话题（时间单调递增，编号 1001..1043）
  for (let i = 1; i <= 43; i += 1) {
    bigTopics.push(topic(`rec_${i}`, 1000 + i, `关键排查历史话题 ${i}`, {
      project_key: 'p_big',
      state: '做完',
      updated_at: 10000 + i * 100,
    }));
  }
  // 10 条其他专项话题 + 20 条管家话题 + 5 条群聊话题
  for (let i = 1; i <= 10; i += 1) {
    bigTopics.push(topic(`other_${i}`, 3000 + i, `关键排查别组话题 ${i}`, {
      project_key: 'p_other',
      state: '做完',
      updated_at: 40000 + i * 100,
    }));
  }
  for (let i = 1; i <= 20; i += 1) {
    bigTopics.push(topic(`butler_${i}`, 4000 + i, `管家独立事项 ${i}`, {
      project_key: null,
      state: '做完',
      updated_at: 30000 + i * 100,
    }));
  }
  for (let i = 1; i <= 5; i += 1) {
    bigTopics.push(topic(`chat_${i}`, 5000 + i, `群聊事项 ${i}`, {
      project_key: null,
      chat: { key: 'c1', space: 'team', name: '项目群' },
      state: '做完',
      updated_at: 35000 + i * 100,
    }));
  }

  // 1. 限定专项 scope='p_big' 空输入：置顶 2 + 等你和在做 2 + 最近 43 完整列出，分组头带总数，最近按时间倒序
  const scopedEmpty = quickSections({
    q: '',
    scope: 'p_big',
    topics: bigTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  assert.deepEqual(scopedEmpty.map((s) => s.key), ['pinned', 'live', 'recent']);
  assert.equal(scopedEmpty[0].label, '置顶 · 2');
  assert.equal(scopedEmpty[0].items.length, 2);
  assert.equal(scopedEmpty[1].label, '等你和在做 · 2');
  assert.equal(scopedEmpty[1].items.length, 2);
  assert.equal(scopedEmpty[2].label, '最近 · 43');
  assert.equal(scopedEmpty[2].items.length, 43, '限定专项空输入不得被 8 条上限截断');
  assert.equal(scopedEmpty[2].items[0].id, 't:rec_43', '最近第一条应为最新话题');
  assert.equal(scopedEmpty[2].items[42].id, 't:rec_1', '最近第 43 条应为最早话题');

  // 43 条 ≤ 渐进渲染阈值（60），首屏即全量渲染无折叠
  const vis43 = sliceVisibleSections(scopedEmpty, QUICK_SCOPED_RENDER_BATCH);
  assert.equal(vis43.hasMore, false);
  assert.equal(vis43.sections[2].items.length, 43);
  assert.equal(vis43.sections[2].hiddenCount, 0);

  // 2. 限定管家 scope='butler' 空输入：完整列出全部 20 条管家话题且排除群聊与其他专项
  const butlerEmpty = quickSections({
    q: '',
    scope: 'butler',
    topics: bigTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  assert.deepEqual(butlerEmpty.map((s) => s.key), ['recent']);
  assert.equal(butlerEmpty[0].label, '最近 · 20');
  assert.equal(butlerEmpty[0].items.length, 20);
  assert.ok(butlerEmpty[0].items.every((it) => it.id.startsWith('t:butler_')));

  // 3. 限定专项有词筛选：47 条全部命中「关键排查」，全部返回且分组头标清总数
  const scopedSearch = quickSections({
    q: '关键排查',
    scope: 'p_big',
    topics: bigTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  const scopedTopicSec = scopedSearch.find((s) => s.key === 'topics');
  assert.ok(scopedTopicSec);
  assert.equal(scopedTopicSec.label, '话题 · 47');
  assert.equal(scopedTopicSec.items.length, 47, '限定专项搜索不得被 8 条上限截断');

  // 4. 全局 scope='all' 保持现有精简上限（空输入 pinned<=6, live<=6, recent<=5；搜索 topics<=8）
  const globalEmpty = quickSections({
    q: '',
    scope: 'all',
    topics: bigTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  assert.ok((globalEmpty.find((s) => s.key === 'pinned')?.items.length ?? 0) <= QUICK_MOST.pinned);
  assert.ok((globalEmpty.find((s) => s.key === 'live')?.items.length ?? 0) <= QUICK_MOST.live);
  assert.equal(globalEmpty.find((s) => s.key === 'recent')?.items.length, QUICK_MOST.recent);
  assert.equal(globalEmpty.find((s) => s.key === 'recent')?.label, '最近');

  const globalSearch = quickSections({
    q: '关键排查',
    scope: 'all',
    topics: bigTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  assert.equal(globalSearch.find((s) => s.key === 'topics')?.items.length, QUICK_MOST.topics);
  assert.equal(globalSearch.find((s) => s.key === 'topics')?.label, '话题');

  // 5. 超大专项（120 条 > 阈值 60）：sliceVisibleSections 首屏渲染 40 条，按步长递增直至全部露出
  const hugeTopics = Array.from({ length: 120 }, (_, i) =>
    topic(`huge_${i + 1}`, 6000 + i + 1, `超大专项话题 ${i + 1}`, {
      project_key: 'p_big',
      state: '做完',
      updated_at: 20000 + i * 10,
    }),
  );
  const hugeSections = quickSections({
    q: '',
    scope: 'p_big',
    topics: hugeTopics,
    projects: bigProjects,
    hasButler: true,
    memory: [],
    server: null,
    now: 999999,
  });
  assert.equal(hugeSections[0].items.length, 120);
  assert.equal(hugeSections[0].label, '最近 · 120');
  assert.equal(QUICK_SCOPED_RENDER_THRESHOLD, 60);
  assert.equal(QUICK_SCOPED_RENDER_BATCH, 40);

  const page1 = sliceVisibleSections(hugeSections, 40);
  assert.equal(page1.hasMore, true);
  assert.equal(page1.sections[0].items.length, 40);
  assert.equal(page1.sections[0].hiddenCount, 80);
  assert.equal(page1.sections[0].totalCount, 120);

  const page2 = sliceVisibleSections(hugeSections, 80);
  assert.equal(page2.hasMore, true);
  assert.equal(page2.sections[0].items.length, 80);
  assert.equal(page2.sections[0].hiddenCount, 40);

  const page3 = sliceVisibleSections(hugeSections, 120);
  assert.equal(page3.hasMore, false);
  assert.equal(page3.sections[0].items.length, 120);
  assert.equal(page3.sections[0].hiddenCount, 0);

  // 6. 范围快切超 40 条命中 + 后续分组（turns / all）：连按 ↓ 必须顺着 t1..t100 平滑展开，绝不跳过 t41..t44 或跳回中段
  const mkItems = (prefix, count, kind = 'topic') =>
    Array.from({ length: count }, (_, idx) => ({
      id: `${prefix}${idx + 1}`,
      kind,
      title: `${prefix}${idx + 1}`,
      sub: '',
      meta: '',
      number: null,
      to: `/topics/${prefix}${idx + 1}`,
    }));
  const multiSec = [
    { key: 'topics', label: '话题 · 100', items: mkItems('t', 100, 'topic') },
    { key: 'turns', label: '对话里提到', items: mkItems('g', 3, 'turn') },
    { key: 'all', label: '', items: [{ id: 'all', kind: 'all', title: '搜索全部', sub: '', meta: '', number: null, to: '/search?q=x' }] },
  ];
  let limit = QUICK_SCOPED_RENDER_BATCH;
  let active = 0;
  const visited = [flatItems(sliceVisibleSections(multiSec, limit).sections)[active].id];
  for (let step = 0; step < 104; step += 1) {
    const res = stepQuickSwitchIndex(multiSec, limit, active, 1);
    limit = res.renderLimit;
    active = res.active;
    visited.push(flatItems(sliceVisibleSections(multiSec, limit).sections)[active].id);
  }
  const expectedOrder = [
    ...Array.from({ length: 100 }, (_, idx) => `t${idx + 1}`),
    'g1', 'g2', 'g3', 'all', 't1',
  ];
  assert.deepEqual(visited, expectedOrder, '命中超 40 条时连按 ↓ 须严格按顺序平滑展开 t1..t100 → g1..g3 → all → t1');

  // 双超长分组场景（pinned 70 + recent 100）：在第二组第 40 条按 ↓ 展开后须精准落到第二组第 41 条，不跳回第一组
  const twoHuge = [
    { key: 'pinned', label: '置顶 · 70', items: mkItems('p', 70, 'topic') },
    { key: 'recent', label: '最近 · 100', items: mkItems('r', 100, 'topic') },
  ];
  const r40Idx = 40 + 39; // p1..p40 后紧跟 r1..r40
  const stepTwo = stepQuickSwitchIndex(twoHuge, 40, r40Idx, 1);
  assert.equal(stepTwo.expanded, true);
  assert.equal(stepTwo.renderLimit, 80);
  const afterTwo = flatItems(sliceVisibleSections(twoHuge, stepTwo.renderLimit).sections);
  assert.equal(afterTwo[stepTwo.active].id, 'r41', '多组同时展开时仍须精准前进到当前组下一条 r41');

  // 点击「继续显示更多」或滚底展开时，若先前选中在后续分组 g2，展开后仍锚定在 g2 不漂移
  const g2Before = 40 + 1;
  const g2After = keepActiveAfterExpand(multiSec, 40, 80, g2Before);
  assert.equal(flatItems(sliceVisibleSections(multiSec, 80).sections)[g2After].id, 'g2');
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
  assert.match(qs, /sliceVisibleSections\(/);
  assert.match(qs, /stepQuickSwitchIndex\(/);
  assert.match(qs, /keepActiveAfterExpand\(/);
  assert.match(qs, /data-testid="qs-load-more"/);
  assert.doesNotMatch(qs, /在「\$\{activeScopeOpt\.label\}」下搜话题/);
  const qcss = src('chat-v4.css');
  assert.match(qcss, /\.cv \.qs-in input\s*\{[^}]*min-width:\s*0;[\s\S]{0,160}text-overflow:\s*ellipsis;/u);
  assert.match(qcss, /\.cv \.qs-in\s*>\s*kbd\s*\{[^}]*flex:\s*none;/u);
  assert.match(src('Search.tsx'), /useSearchResult\(term,\s*activeFilters\)/);
  assert.match(src('Conversation.tsx'), /<ActRow\b/u);
  assert.match(src('ActRow.tsx'), /aria-expanded=\{open\}/u);
  assert.match(src('TopicPage.tsx'), /<ArchiveFetch topicKey=\{key\} here=\{false\}/);
  assert.match(src('ArchiveFetch.tsx'), /kind: 'topic_fetch'/);
});

test('筛选胶囊那一行只放胶囊：“@ 切换范围”放进底栏按键提示，不再贴着横向滚动被裁的最后一个胶囊', () => {
  const qs = src('QuickSwitch.tsx');
  const rowAt = qs.indexOf('className="qs-scopes"');
  const listAt = qs.indexOf('className="qs-list"');
  assert.ok(rowAt > 0 && listAt > rowAt);
  assert.doesNotMatch(qs.slice(rowAt, listAt), /切换范围/u, '胶囊行里没有提示语');
  assert.match(qs.slice(qs.indexOf('className="qs-foot"')), /data-testid="qs-scope-tip"><kbd>@<\/kbd> 切换范围<\/span>/u, '底栏有“@ 切换范围”');
  const css = src('chat-v4.css');
  assert.doesNotMatch(css, /\.qs-scopes-tip/u);
  assert.match(css, /\.cv \.qs-foot\s*\{[^}]*flex-wrap:\s*wrap;/u, '底栏多一条提示也不横向溢出，放不下就换行');
  assert.match(css, /\.cv \.qs-foot\s*\{[^}]*gap:\s*4px 12px;/u, '列间距 12px：Windows 文案六段提示在 640px 弹窗里排一行');
});

test('纯数字精确编号（如“12”）在大量更早文本命中下仍优先挑出 T12，不被 olderCap 截断', () => {
  // 模拟本地 catalog 仅拉到前 6 条标题含“12”的新话题，而真正的 T12 在服务端 archived 中返回
  const catalog = Array.from({ length: 6 }, (_, i) => ({
    key: `old_24${i}12`,
    number: 2400 + i * 10 + 12,
    title: `常规任务 12 月复盘 ${i}`,
    project_key: null,
    essence: '',
    at: 900_000 - i * 100,
    chat: '',
  }));
  const server = {
    groups: [],
    archived: [
      { key: 'old_12', number: 12, title: '早期三栏重构方案', project: '', essence: '', at: 100_000 },
    ],
  };
  const secsFromServer = quickSections({
    q: '12',
    scope: 'all',
    topics: [topic('recent_1', 2500, '近期含 12 标题')],
    projects: [],
    hasButler: true,
    memory: [],
    server,
    now: 999_999,
    catalog,
  });
  const topicSec1 = secsFromServer.find((s) => s.key === 'topics');
  assert.ok(topicSec1);
  assert.equal(topicSec1.items[0].id, 't:old_12', '服务端补回的精确 T12 必须排在第一位，不被 olderCap 挤掉');

  // 本地全量索引包含 2500 条时，输入纯数字“12”同样直接置顶 T12
  const fullCatalog = [
    ...catalog,
    { key: 'old_12', number: 12, title: '早期三栏重构方案', project_key: null, essence: '', at: 100_000, chat: '' },
  ];
  const secsFromCatalog = quickSections({
    q: '12',
    scope: 'all',
    topics: [topic('recent_1', 2500, '近期含 12 标题')],
    projects: [],
    hasButler: true,
    memory: [],
    server: null,
    now: 999_999,
    catalog: fullCatalog,
  });
  const topicSec2 = secsFromCatalog.find((s) => s.key === 'topics');
  assert.ok(topicSec2);
  assert.equal(topicSec2.items[0].id, 't:old_12', '本地全量索引中的精确 T12 必须排在第一位');
});

test('按号直查（/api/catalog?number=N）回的那一行：服务端搜索还没回、预热也没翻到时，输“12”或“T12”都把 T12 置顶', () => {
  const recent = Array.from({ length: 30 }, (_, i) => topic(`r${i}`, 2200 + i, `12-13全员版本巡检 ${i}`, { updated_at: 1000 + i }));
  const numberHit = { key: 'old_12', number: 12, title: '早期三栏重构方案', project_key: null, essence: '', at: 100_000, chat: '' };
  for (const q of ['12', 'T12', 't12']) {
    const secs = quickSections({
      q, scope: 'all', topics: recent, projects: [], hasButler: true, memory: [], server: null, now: 999_999, catalog: [numberHit],
    });
    const topicSec = secs.find((s) => s.key === 'topics');
    assert.ok(topicSec, q);
    assert.equal(topicSec.items[0].id, 't:old_12', `输“${q}”时 T12 排第一`);
  }
  // 组件接线：只有一个号、近期和已拉更早里都没有时才按号直查，结果并进 ⌘K 的索引行
  const qs = src('QuickSwitch.tsx');
  assert.match(qs, /const n: number \| null = only\.length === 1 \? only\[0\]\.number : null;/u);
  assert.match(qs, /useCatalogNumber\(\s*enabled \? lookupNumber : null,/u);
  assert.match(qs, /catalog: catalogRows,/u);
});

test('对话里提到（kind=turn）摘录统一经 snippetText 清洗并保持关键词高亮，不误伤应用与专项副标题', () => {
  const server = {
    terms: ['熔断'],
    groups: [
      {
        topic_key: 'turn_md_1',
        number: 2383,
        title: '排查记录',
        kind: 'topic',
        project_key: null,
        chat: '',
        fields: [],
        count: 2,
        at: 100,
        hits: [{
          seq: 5,
          role: 'agent',
          by: null,
          snippet: '### 二、**熔断** 排查 - [ ] 改动 `quickSwitch.ts` 见 [部署文档](https://example.com/docs/deploy) | 第1列 | 第2列 | [回滚](https://example.com/docs/rol',
          at: 100,
        }],
      },
      {
        topic_key: 'turn_md_2',
        number: 2384,
        title: '表格与截断粗体',
        kind: 'topic',
        project_key: null,
        chat: '',
        fields: [],
        count: 1,
        at: 90,
        hits: [{
          seq: 2,
          role: 'agent',
          by: null,
          snippet: '档](https://example.com/docs/deploy) 命中 * [x] **未闭合熔断 | 状态 | 值 | |---|---| | 阈值 | `30s` | ~~~py',
          at: 90,
        }],
      },
    ],
    projects: [],
    archived: [],
    more: false,
  };
  const apps = [{
    key: 'app_path',
    title: '熔断看板应用',
    description: '路径 /srv/covey/app | **原样说明**',
    pluginName: '看板插件',
    route: '/apps/app_path',
    template: 'iframe',
    icon: { kind: 'lucide', name: 'layout-grid' },
    externalUrl: null,
  }];
  const projectsWithRawGoal = [
    ...PROJECTS,
    { key: 'p_md', title: '熔断专项', goal: '- 保持原样 | 路径 /srv/a/b', status: '在做', updated_at: 60, counts: { topics: 1, waiting: 0, running: 0 } },
  ];

  const secs = quickSections({
    ...base,
    projects: projectsWithRawGoal,
    apps,
    q: '熔断',
    server,
  });
  const turnItems = secs.find((s) => s.key === 'turns')?.items ?? [];
  assert.equal(turnItems.length, 2);
  assert.equal(
    turnItems[0].sub,
    '二、熔断 排查 改动 quickSwitch.ts 见 部署文档 第1列 第2列 回滚',
    '单行压平的近期对话摘录应去掉 ###、**、句中任务清单框、反引号、链接/尾截断半截链接与表格竖线',
  );
  assert.equal(turnItems[1].sub, '档 命中 未闭合熔断 状态 值 阈值 30s py', '开头半截链接、句中任务清单框、截断粗体、表格分隔线、反引号与三波浪围栏一并洗净');

  // 高亮匹配不受清洗影响
  const terms = searchTerms('熔断 quickSwitch.ts 回滚');
  const marked = markParts(turnItems[0].sub, terms);
  assert.deepEqual(
    marked.filter(([, hit]) => hit).map(([part]) => part),
    ['熔断', 'quickSwitch.ts', '回滚'],
  );

  // 非对话正文副标题（应用说明、专项目标）保持原样，不被误伤
  const appItem = secs.find((s) => s.key === 'apps')?.items.find((i) => i.id === 'app:app_path');
  assert.equal(appItem?.sub, '路径 /srv/covey/app | **原样说明**');
  const projItem = secs.find((s) => s.key === 'projects')?.items.find((i) => i.id === 'j:p_md');
  assert.equal(projItem?.sub, '- 保持原样 | 路径 /srv/a/b');
});

test('统一侧栏与 ⌘K 索引：多词、完整 topic_gist、仓库/提交号/产物/交付状态与容错匹配三处一致', () => {
  const richProjects = [
    { key: 'p_eng', title: '统一检索重构', goal: '全库模糊查询与筛选', status: '在做', updated_at: 200, counts: { topics: 3, waiting: 1, running: 1 } },
  ];
  const richTopics = [
    topic('eng_1', 2892, '统一检索引擎落地', {
      project_key: 'p_eng',
      state: '在做',
      updated_at: 1000 * 86400 - 300,
      repos: [{ name: 'covey', branch: 'topic/T2892' }, { name: 'covey-web' }],
      workspace: 'covey-worktree',
      search_commits: ['a1b2c3d4e5f6'],
      search_artifacts: ['search-delivery-report.md'],
      delivery_state: { label: '已验证', commits: ['99887766aabb'] },
      gist: {
        essence: '合并侧栏、快切与搜索页拆词排序',
        goal: '零扩展兼容 PGlite 与 Postgres',
        involves: ['web_history_search.py', 'workbench.search.ts'],
        changed: ['searchIndex.ts'],
        related: ['T2881'],
      },
      desk_state: 'open',
    }),
    topic('eng_2', 2893, '老版本账单核对', {
      project_key: null,
      state: '出错',
      tone: 'stopped',
      updated_at: 1000 * 86400 - 15 * 86400,
      repos: [{ name: 'billing-core' }],
      desk_state: 'closed',
    }),
    { ...topic('butler', null, '管家'), kind: 'butler', updated_at: 1000 * 86400 - 60, state: '等你' },
  ];
  const idx = getSearchIndex(richTopics, richProjects);

  // 1. 侧栏与 ⌘K 共用索引：支持多词 + topic_gist 全字段 + 仓库 + 提交号 + 产物 + 交付状态 + 容错
  for (const q of [
    '统一 零扩展',
    'covey-web a1b2c3d',
    '99887766',
    'search-delivery-report',
    'webhistorysearch',
    'searchIndex 已验证',
    'workbenhc.search',
  ]) {
    const terms = searchTerms(q);
    assert.ok(matchSidebarTopicTier(idx, richTopics[0], terms) >= 0, `侧栏应命中: ${q}`);
    assert.deepEqual(searchTopicsIndexed(idx, terms, 10).map((t) => t.key), ['eng_1'], `⌘K 应命中: ${q}`);
  }
  assert.equal(matchSidebarProject(richProjects[0], searchTerms('检索 模糊')), true, '侧栏专项同步支持多词命中目标');

  // 2. 结构化筛选：层级 / 状态 / 时间范围 / 预留 desk_state
  const now = 1000 * 86400;
  assert.deepEqual(
    searchTopicsIndexed(idx, [], 10, { layer: 'project_topic', now }).map((t) => t.key),
    ['eng_1'],
  );
  assert.deepEqual(
    searchTopicsIndexed(idx, [], 10, { layer: 'topic', now }).map((t) => t.key),
    ['eng_2'],
  );
  assert.deepEqual(
    searchTopicsIndexed(idx, [], 10, { status: 'stopped', now }).map((t) => t.key),
    ['eng_2'],
  );
  assert.deepEqual(
    searchTopicsIndexed(idx, [], 10, { time: '7d', now }).map((t) => t.key),
    ['eng_1'],
  );
  assert.deepEqual(
    searchTopicsIndexed(idx, [], 10, { desk: 'closed', now }).map((t) => t.key),
    ['eng_2'],
  );

  // 3. quickSections 携带结构化筛选时透传给「全部结果」链接，且 layer='butler' 展示管家入口
  const butlerOnly = quickSections({
    topics: richTopics,
    projects: richProjects,
    hasButler: true,
    memory: [],
    server: null,
    now,
    q: '管家',
    filters: { layer: 'butler', status: 'waiting', time: '7d' },
  });
  const allItem = butlerOnly.find((s) => s.key === 'all')?.items[0];
  assert.ok(allItem);
  assert.equal(allItem.to, buildSearchPageUrl('管家', { scope: 'all', layer: 'butler', status: 'waiting', time: '7d' }));
  assert.match(allItem.to, /layer=butler/u);
  assert.match(allItem.to, /status=waiting/u);
  assert.match(allItem.to, /time=7d/u);

  // 4. 侧栏组件源码确认已接入统一索引而非字面 includes，且保留作用域、只看活跃隐藏更早与单遍打分
  const side = src('Sidebar.tsx');
  assert.match(side, /getSearchIndex\(/u);
  assert.match(side, /matchSidebarTopicTier\(/u);
  assert.match(side, /matchSidebarProject\(/u);
  assert.match(side, /buildSearchPageUrl\(q,\s*scopeMeta/u);
  assert.match(side, /filtering && !activeOnly && catalogRows\.length > 0/u);
  assert.match(side, /filterAndSortKids/u);

  // 5. 二轮回归：exactOlderItems 尊重 layer 筛选，topicHit 覆盖 search_repos，allowsOlderCatalog 在任意 status != all 时拒绝
  assert.equal(topicHit({ ...richTopics[0], repos: undefined, workspace: undefined, search_repos: ['solo-repo'] }, searchTerms('solo-repo'), ''), true);
  for (const st of ['waiting', 'running', 'result', 'stopped']) {
    assert.equal(allowsOlderCatalog({ status: st }), false, `status=${st} 不得混入无状态的 catalog 更早话题`);
  }
  const exactArchived = quickSections({
    topics: [],
    projects: richProjects,
    hasButler: true,
    memory: [],
    server: {
      terms: ['t777'],
      groups: [],
      projects: [],
      archived: [
        { key: 'arch_proj', number: 777, title: '专项老话题', project: '统一检索', essence: '要点', at: now - 3600, chat: '', project_key: 'p_search' },
      ],
      more: false,
    },
    now,
    q: 'T777',
    filters: { layer: 'topic' },
  });
  const topicSec = exactArchived.find((s) => s.key === 'topics');
  assert.equal(topicSec?.items.length ?? 0, 0, 'layer=topic 时 exactOlderItems 不得放行带 project_key 的专项老话题');

  // 6. 轻分组（v112 mode='group'）前端索引与 quickSections 对齐
  const groupProj = { key: 'grp_read', title: '读书轻分组', goal: '', status: '在做', mode: 'group', updated_at: now - 5 };
  const groupTopic = { ...richTopics[1], key: 'grp_t1', number: 888, title: '轻分组笔记', project_key: 'grp_read', tone: 'done' };
  const gIdx = getSearchIndex([...richTopics, groupTopic], [...richProjects, groupProj]);
  assert.deepEqual(searchTopicsIndexed(gIdx, searchTerms('轻分组笔记'), 10, { scope: 'grp_read', now }).map((t) => t.key), ['grp_t1']);
  assert.deepEqual(searchTopicsIndexed(gIdx, searchTerms('轻分组笔记'), 10, { scope: 'butler', now }).map((t) => t.key), []);
  assert.deepEqual(searchTopicsIndexed(gIdx, searchTerms('轻分组笔记'), 10, { layer: 'topic', now }).map((t) => t.key), ['grp_t1']);
  assert.deepEqual(searchTopicsIndexed(gIdx, searchTerms('轻分组笔记'), 10, { layer: 'project_topic', now }).map((t) => t.key), []);
  const grpProjLayer = quickSections({
    topics: [...richTopics, groupTopic],
    projects: [...richProjects, groupProj],
    hasButler: true,
    memory: [],
    server: null,
    now,
    q: '读书轻分组',
    filters: { layer: 'project' },
  });
  assert.equal(grpProjLayer.find((s) => s.key === 'projects')?.items.length ?? 0, 0, 'layer=project 不把轻分组当专项');
});
