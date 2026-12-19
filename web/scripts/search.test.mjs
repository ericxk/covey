// 搜索（数据约定 v68）：拆词、话题级算中、高亮切分，和服务端按会话聚合的搜索在真库（进程内 PGlite，同自托管）上的结果。
// 跑：npm run test:search
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { markParts, searchTerms, termsHitTopic, SEARCH_TERMS_MOST } from '../shared/search.ts';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { SearchReads } from '../server/modules/workbench/workbench.search.ts';
import { snippetText } from '../client/src/cv/searchIndex.ts';

test('命中片段只留读者看到的字：链接和图片留方括号里的字，截断的半截链接去掉网址，去掉记号和豆腐块', () => {
  assert.equal(
    snippetText('部署按 [部署文档](https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rollback) 回退。'),
    '部署按 部署文档 走，出事按 回滚手册 回退。',
  );
  assert.equal(snippetText('档](https://example.com/docs/deploy) 走，出事按'), '档 走，出事按', '片段从链接中间截起');
  assert.equal(snippetText('出事按 [回滚手册](https://example.com/docs/rol'), '出事按 回滚手册', '片段截在网址中间');
  assert.equal(snippetText('看图 ![架构图](https://x.test/a.png "图") 和 [T1426](https://x.test/t/1426)'), '看图 架构图 和 T1426');
  assert.equal(snippetText('## 结论 **已上线** `abc1234` > 引用'), '结论 已上线 abc1234 引用');
  assert.equal(snippetText('前▯后�​，全角，标点：保留'), '前后，全角，标点：保留', '豆腐块、零宽和私用区去掉，全角标点不动');
  assert.equal(snippetText('[a](b) [c](d)'), 'a c');
  assert.equal(snippetText('https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rollback) 回退。'), '走，出事按 回滚手册 回退。', '片段从网址中间截起');
  assert.equal(snippetText('回退。| 第1列 | 第2列 |\n|---|:---:|'), '回退。 第1列 第2列', '表格的竖线和分隔线');
  assert.equal(snippetText('步骤 1) 先停服务'), '步骤 1) 先停服务', '不带 / 的不当网址');
  assert.equal(snippetText('数组 a[0] 和 b[1] 不是链接'), '数组 a[0] 和 b[1] 不是链接');
  assert.equal(
    snippetText('### 二、排查结论 - **核心原因**：`quickSwitch.ts` 漏调 * [x] ~~旧方案~~ 已替换 - [ ] 待补单测'),
    '二、排查结论 - 核心原因：quickSwitch.ts 漏调 旧方案 已替换 待补单测',
    '生产单行压平后：句中任务清单框清理干净，句中单个 - 破折号保持原样',
  );
  assert.equal(
    snippetText('…前文说到 熔断 - [ ] 待补熔断单测 - [x] 已开熔断器…'),
    '…前文说到 熔断 待补熔断单测 已开熔断器…',
    '更早对话单行片段里的连续句中任务清单框全部清掉',
  );
  assert.equal(
    snippetText('~~~python 熔断 ~~~ 耗时 ~100ms'),
    'python 熔断 耗时 ~100ms',
    '三波浪代码块围栏不留单个 ~，单波浪近似值保留',
  );
  assert.equal(
    snippetText('### 二、排查结论\n- **核心原因**：`quickSwitch.ts` 漏调\n  * [x] ~~旧方案~~ 已替换\n- [ ] 待补单测'),
    '二、排查结论 核心原因：quickSwitch.ts 漏调 旧方案 已替换 待补单测',
    '直接传入多行原文时行首无序列表、任务清单、删除线、标题、反引号与多行空白也能洗净',
  );
  assert.equal(
    snippetText('…- **截断粗体 和 `code` 残留…'),
    '…截断粗体 和 code 残留…',
    '更早对话前导 … 后紧跟列表符与未闭合粗体',
  );
  assert.equal(
    snippetText('…https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rol…'),
    '…走，出事按 回滚手册…',
    '前导/尾随 … 下的截断半截链接保留省略号',
  );
  assert.equal(
    snippetText('看图 ![架构图](https://x.test/a.png "说明…'),
    '看图 架构图…',
    '截断在链接标题引号里也能洗掉网址',
  );
  assert.equal(
    snippetText('…| 模块 | 状态 |\n| :-- | --: |\n| 熔断器 | **已开启** |…'),
    '…模块 状态 熔断器 已开启…',
    '表格竖线、两横线对齐分隔线与省略号紧邻空格',
  );
  assert.equal(
    snippetText('服务 llm-queue-gateway --write -100 ~100ms 方案 A - 方案 B __init__'),
    '服务 llm-queue-gateway --write -100 ~100ms 方案 A - 方案 B __init__',
    '正文连字符、命令选项、负号、单波浪号与双下划线标识符不受误伤',
  );
  assert.deepEqual(
    markParts(
      snippetText('### 二、**熔断器** 在 `quickSwitch.ts` | [回滚手册](https://example.com/docs/rol…'),
      searchTerms('熔断器 quickSwitch.ts 回滚手册'),
    ),
    [
      ['二、', false],
      ['熔断器', true],
      [' 在 ', false],
      ['quickSwitch.ts', true],
      [' ', false],
      ['回滚手册', true],
      ['…', false],
    ],
    '清洗后关键词高亮切分保持完整准确',
  );
});

const words = (q) => searchTerms(q).map((t) => [t.text, t.number, t.code]);

test('拆词：空格分开、小写、全角变半角、去重；T 号和纯数字认成号', () => {
  assert.deepEqual(words('T514 报错'), [['t514', 514, true], ['报错', null, false]]);
  assert.deepEqual(words('514'), [['514', 514, false]]);
  assert.deepEqual(words('t 514  Covey'), [['t514', 514, true], ['covey', null, false]]);
  assert.deepEqual(words('#88'), [['t88', 88, true]]);
  assert.deepEqual(words('ＣＯＶＥＹ　５１４'), [['covey', null, false], ['514', 514, false]]);
  assert.deepEqual(words('部署 部署 妙搭'), [['部署', null, false], ['妙搭', null, false]]);
  assert.deepEqual(words('0'), [['0', null, false]], '0 不是话题号');
  assert.deepEqual(words('   '), []);
  assert.equal(searchTerms('a b c d e f g h').length, SEARCH_TERMS_MOST);
  assert.deepEqual(words('t5143x'), [['t5143x', null, false]], '后面跟着字的不是 T 号');
});

test('话题级算中：每个词都要中，T 号只认号，纯数字号和字面都认', () => {
  const t = searchTerms('T514');
  assert.equal(termsHitTopic(t, 514, '随便'), true);
  assert.equal(termsHitTopic(t, 515, '标题里写着 t514'), false);
  const n = searchTerms('514 部署');
  assert.equal(termsHitTopic(n, 514, '妙搭部署'), true);
  assert.equal(termsHitTopic(n, 9, '第 514 次部署'), true);
  assert.equal(termsHitTopic(n, 9, '第 514 次'), false, '少一个词不算');
  assert.equal(termsHitTopic([], 514, 'x'), false);
});

test('高亮切分：几个词都标出来，重叠的并起来，大小写不分', () => {
  assert.deepEqual(markParts('Covey 部署到妙搭', searchTerms('covey 妙搭')), [['Covey', true], [' 部署到', false], ['妙搭', true]]);
  assert.deepEqual(markParts('abcabc', searchTerms('bc ab')), [['abcabc', true]]);
  assert.deepEqual(markParts('没有', searchTerms('x')), [['没有', false]]);
});

/* ---- 服务端：真库上跑 ---- */

async function db() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  const ex = {
    execute: (q) => {
      const { sql, params } = dialect.sqlToQuery(q);
      return pg.query(sql, params);
    },
  };
  const put = async (text, params) => pg.query(text, params);
  return { pg, ex, put };
}

const NOW = 1_796_400_000;

async function seed(put) {
  await put(`insert into projects(key, title, status, data, updated_at) values ($1, $2, '在做', $3, $4)`,
    ['p1', '产品打磨与 CUA 全面优化 Covey', JSON.stringify({ goal: '网页工作台推倒重来、搜索与快切' }), NOW]);
  const topic = (key, number, title, project, data, at) =>
    put(`insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, $5, $6)`,
      [key, number, title, project, JSON.stringify(data), at]);
  await topic('k514', 514, '妙搭发布流程', null, { kind: 'topic', gist: { essence: '网页发布到妙搭', goal: '一键发布' } }, NOW - 100);
  await topic('k9', 9, '日志里一堆报错', null, { kind: 'topic' }, NOW - 50);
  await topic('k77', 77, '搜索弹窗', 'p1', { kind: 'topic' }, NOW - 10);
  await topic('lead1', null, '负责人', 'p1', { kind: 'lead' }, NOW - 5);
  await topic('k800', 800, '别的话题', null, { kind: 'topic', chat: { name: '算法组' } }, NOW - 500);
  const turn = (key, topicKey, seq, role, body, data) =>
    put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, $3, $4, $5, $6)`, [key, topicKey, seq, role, body, JSON.stringify(data)]);
  await turn('a1', 'k514', 1, 'owner', '帮我把网页发到妙搭', { started_at: NOW - 400, ended_at: NOW - 400 });
  await turn('a2', 'k514', 2, 'agent', '发布时报错：构建超时，已重试', { started_at: NOW - 300, ended_at: NOW - 290 });
  await turn('a3', 'k514', 3, 'owner', '原文', { started_at: NOW - 200, ended_at: NOW - 200, display: '改过的话：再试一次部署' });
  for (let i = 1; i <= 5; i += 1) await turn(`b${i}`, 'k9', i, 'agent', `第 ${i} 次报错，T514 那边也看看`, { ended_at: NOW - 100 + i });
  await turn('c1', 'k77', 1, 'agent', 'Covey 的搜索要按会话聚合', { ended_at: NOW - 20 });
  await turn('l1', 'lead1', 1, 'agent', '调度记录：派了 T77 做搜索', { ended_at: NOW - 6 });
  // Agent 那一轮的 data 里就算有 display 也不读（只读 body）
  await turn('d1', 'k800', 1, 'agent', '正文没有那个词', { ended_at: NOW - 600, display: '藏在 display 里的报错' });
  // merged=true 的合并轮次页面没有 DOM 锚点，搜索 SQL 必须排除
  await turn('m1', 'k800', 2, 'agent', '合并隐藏词不要被搜出来', { ended_at: NOW - 590, merged: true });
  await put(`insert into sync_state(name, value) values ('topic_archive', $1)`, [JSON.stringify({
    rev: 'r1',
    data: {
      topics: [
        { key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '远程开发机', at: NOW - 40 * 86400 },
        { key: 'old312', number: 312, title: 'frontier llm 相关的词', project: '产品打磨与 CUA 全面优化 Covey', essence: '', at: NOW - 35 * 86400 },
        { key: 'k514', number: 514, title: '目录推得慢一拍，网页上其实还在', project: '', essence: '', at: NOW - 31 * 86400 },
      ],
      cut: 0,
    },
  })]);
}

test('服务端搜索：按会话聚合、纯数字、T 号加词、多词、专项、历史目录、旧页面的平铺结果', async () => {
  const { pg, ex, put } = await db();
  try {
    await seed(put);
    const s = new SearchReads(ex);

    // 纯数字：号对上的话题排第一（话题级），正文里写着 514 的会话也在
    const n = await s.search('514');
    assert.equal(n.groups[0].topic_key, 'k514');
    assert.deepEqual(n.groups[0].fields, ['number']);
    assert.ok(n.groups.some((g) => g.topic_key === 'k9' && g.count === 5), '正文提到 T514 的 5 轮聚成一组');
    const k9 = n.groups.find((g) => g.topic_key === 'k9');
    assert.equal(k9.hits.length, 3, '一组只给最新 3 轮');
    assert.deepEqual(k9.hits.map((h) => h.seq), [5, 4, 3]);
    assert.match(k9.hits[0].snippet, /T514/);

    // T 号加词：号对上 514、正文有“报错”的那一轮；别的话题里的“报错”不算（它们正文里写的是 t514，字面也中，但“报错”+“t514”都在正文里）
    const t = await s.search('T514 报错');
    const keys = t.groups.map((g) => g.topic_key);
    assert.equal(keys[0], 'k514');
    assert.equal(t.groups[0].count, 1);
    assert.equal(t.groups[0].hits[0].seq, 2);
    assert.ok(!keys.includes('k800'), 'display 不是用户那一轮的不读');

    // merged=true 合并轮次不得出现在搜索结果中
    const mergedHit = await s.search('合并隐藏词');
    assert.equal(mergedHit.groups.length, 0);

    // 多词：每个词都要中，大小写不分；用户那一轮读改过的 display
    const m = await s.search('再试一次 部署');
    assert.deepEqual(m.groups.map((g) => g.topic_key), ['k514']);
    assert.equal(m.groups[0].hits[0].seq, 3);
    assert.equal((await s.search('covey 聚合')).groups[0].topic_key, 'k77');
    assert.equal((await s.search('COVEY 聚合')).groups[0].topic_key, 'k77');
    assert.deepEqual((await s.search('covey 没有这个词')).groups, []);

    // 专项：名字、目标；只中专项名的话题不一个个列（搜“covey”只出专项和正文写了 Covey 的会话）
    const p = await s.search('covey');
    assert.deepEqual(p.projects.map((x) => [x.key, x.fields]), [['p1', ['title']]]);
    assert.deepEqual(p.groups.map((g) => g.topic_key), ['k77']);
    assert.deepEqual((await s.search('快切')).projects.map((x) => [x.key, x.fields]), [['p1', ['goal']]]);
    // 专项名加正文：负责人的会话（标题是“负责人”）靠专项名对上
    const lead = await s.search('cua 调度记录');
    assert.deepEqual(lead.groups.map((g) => [g.topic_key, g.kind]), [['lead1', 'lead']]);
    // 要点、群名也算话题级
    assert.deepEqual((await s.search('一键发布')).groups.map((g) => [g.topic_key, g.fields]), [['k514', ['gist']]]);
    assert.deepEqual((await s.search('算法组')).groups.map((g) => [g.topic_key, g.fields]), [['k800', ['chat']]]);

    // 历史目录：超过 30 天的 T 号能搜到；网页上还在的不重复列
    const old = await s.search('T178');
    assert.deepEqual(old.archived.map((r) => r.key), ['old178']);
    assert.deepEqual((await s.search('514')).archived, []);
    assert.deepEqual((await s.search('frontier')).archived.map((r) => r.number), [312]);
    assert.deepEqual((await s.search('T178')).projects, [], 'T 号不找专项');

    // 空词、只有空白
    assert.deepEqual((await s.search('   ')).groups, []);

    // 旧页面：平铺，话题级在前（seq 为 null），轮次在后、新的在前
    const flat = await s.legacy('514', 30);
    assert.equal(flat[0].topic_key, 'k514');
    assert.equal(flat[0].seq, null);
    assert.ok(flat.slice(1).every((h) => h.seq !== null));
    assert.deepEqual(flat.slice(1, 3).map((h) => h.seq), [5, 4]);
    assert.equal((await s.legacy('514', 2)).length, 2);
  } finally {
    await pg.close();
  }
});

test('服务端搜索：会话多于 40 个时只给最新的 40 个、写明还有', async () => {
  const { pg, ex, put } = await db();
  try {
    for (let i = 0; i < 45; i += 1) {
      await put(`insert into topics(key, number, title, data, updated_at) values ($1, $2, $3, '{}', $4)`, [`t${i}`, 1000 + i, `话题 ${i}`, NOW]);
      await put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, 1, 'agent', '都提到了词根', $3)`,
        [`u${i}`, `t${i}`, JSON.stringify({ ended_at: NOW + i })]);
    }
    const r = await new SearchReads(ex).search('词根');
    assert.equal(r.groups.length, 40);
    assert.equal(r.more, true);
    assert.equal(r.groups[0].topic_key, 't44');
  } finally {
    await pg.close();
  }
});

test('服务端搜索：轮次 data 不是对象（JSON 的 null、数组、数字、字符串）也不报错，时刻退回写库时刻；merged 照样排除', async () => {
  const { pg, ex, put } = await db();
  try {
    for (const k of ['k1', 'k2']) await put(`insert into topics(key, number, title, data, updated_at) values ($1, null, $2, '{}', $3)`, [k, `话题 ${k}`, NOW]);
    const turn = (key, topicKey, seq, data) =>
      put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, $3, 'agent', '怪数据', $4::jsonb)`, [key, topicKey, seq, data]);
    await turn('n1', 'k1', 1, 'null');
    await turn('n2', 'k1', 2, '[1, 2]');
    await turn('n3', 'k1', 3, '7');
    await turn('n4', 'k1', 4, '"x"');
    await turn('n5', 'k1', 5, JSON.stringify({ ended_at: NOW + 5, merged: true }));
    await turn('o1', 'k2', 1, JSON.stringify({ ended_at: NOW + 1 }));
    const groups = Object.fromEntries((await new SearchReads(ex).search('怪数据')).groups.map((g) => [g.topic_key, g]));
    assert.equal(groups.k1.count, 4, '四条非对象的照常搜到，merged 的照样排除');
    assert.ok(groups.k1.hits.every((h) => Number.isFinite(h.at) && h.at > NOW), '非对象的时刻退回写库时刻');
    assert.deepEqual(groups.k2.hits.map((h) => h.at), [NOW + 1], '对象 data 照旧取结束时刻');
  } finally {
    await pg.close();
  }
});

test('服务端搜索 + snippetText 真实单行链路：多行任务清单与波浪围栏经服务端压平后仍清洗干净且不误伤句中破折号', async () => {
  const { pg, ex, put } = await db();
  try {
    await put(`insert into topics(key, number, title, data, updated_at) values ($1, $2, $3, '{}', $4)`,
      ['k_md_task', 2394, '摘录清洗实测', NOW]);
    await put(`insert into topics(key, number, title, data, updated_at) values ($1, $2, $3, '{}', $4)`,
      ['k_dash', 2395, '破折号保护', NOW - 10]);
    const taskBody = [
      '### 二、熔断核对清单',
      '- **核心原因**：`quickSwitch.ts` 漏洗',
      '- [ ] 待补熔断单测',
      '* [x] ~~旧方案~~ 已开熔断器',
      '~~~python',
      'check_circuit()',
      '~~~',
    ].join('\n');
    await put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, 1, 'agent', $3, $4)`,
      ['t_md_1', 'k_md_task', taskBody, JSON.stringify({ ended_at: NOW })]);
    await put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, 1, 'agent', $3, $4)`,
      ['t_dash_1', 'k_dash', '方案 A - 方案 B 熔断阈值 ~100ms', JSON.stringify({ ended_at: NOW - 10 })]);

    const res = await new SearchReads(ex).search('熔断');
    const gTask = res.groups.find((g) => g.topic_key === 'k_md_task');
    assert.ok(gTask && gTask.hits.length === 1);
    const rawSnip = gTask.hits[0].snippet;
    assert.ok(!rawSnip.includes('\n'), '服务端返回的 snippet 确实已压成单行');
    const cleaned = snippetText(rawSnip);
    assert.doesNotMatch(cleaned, /\[[ xX]\]|###|\*\*|`|~/u, `真实单行摘录清洗后不应残留任务框或 Markdown 符号: ${cleaned}`);
    assert.match(cleaned, /待补熔断单测/u);
    assert.match(cleaned, /已开熔断器/u);
    assert.match(cleaned, /python check_circuit\(\)/u);
    assert.deepEqual(
      markParts(cleaned, searchTerms('熔断')).filter(([, hit]) => hit).map(([p]) => p),
      ['熔断', '熔断', '熔断'],
    );

    const gDash = res.groups.find((g) => g.topic_key === 'k_dash');
    assert.ok(gDash && gDash.hits.length === 1);
    assert.equal(snippetText(gDash.hits[0].snippet), '方案 A - 方案 B 熔断阈值 ~100ms', '句中破折号与单波浪号保持原样');
  } finally {
    await pg.close();
  }
});

test('负责人调度（v68）：服务端把轮次的 wake 原样交给页面，形状不对的丢掉', async () => {
  const { wakeOf } = await import('../server/modules/workbench/workbench.shapes.ts');
  assert.deepEqual(wakeOf({ why: '收件箱有新回执', text: '核验 T9', extra: 1 }), { why: '收件箱有新回执', text: '核验 T9' });
  assert.deepEqual(wakeOf({ why: 3 }), { why: '', text: '' });
  assert.equal(wakeOf(['x']), undefined);
  assert.equal(wakeOf(undefined), undefined);
});

test('统一引擎（PGlite 零扩展）：工程字段、多词容错模糊、结构化筛选、预留 desk_state 与翻页', async () => {
  const { pg, ex, put } = await db();
  try {
    await put(`insert into projects(key, title, status, data, updated_at) values ($1, $2, '在做', $3, $4)`,
      ['p_eng', 'Covey 检索架构升级', JSON.stringify({ goal: '统一三处检索并支持容错匹配' }), NOW]);
    const addTopic = (key, number, title, projectKey, data, at) =>
      put(`insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, $5, $6)`,
        [key, number, title, projectKey, JSON.stringify(data), at]);
    const addTurn = (key, topicKey, seq, role, body, data) =>
      put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, $3, $4, $5, $6)`,
        [key, topicKey, seq, role, body, JSON.stringify(data)]);

    await addTopic('t_eng', 2892, '统一检索引擎落地', 'p_eng', {
      kind: 'topic',
      state: '在做',
      tone: 'running',
      repos: [{ name: 'covey-core', branch: 'topic/T2892' }],
      workspace: 'covey-wt',
      search_commits: ['deadbeef1234'],
      search_artifacts: ['unified-search-report.md'],
      delivery_state: { label: '已验证', commits: ['cafe00112233'] },
      gist: {
        essence: '补齐高频工程字段索引',
        goal: 'PGlite 与托管库零扩展兼容',
        involves: ['web_history_search.py', 'workbench.search.ts'],
        changed: ['searchIndex.ts'],
        related: ['T2881'],
      },
      desk_state: 'open',
    }, NOW - 120);

    await addTopic('t_dm', 2893, '私聊账单排查', null, {
      kind: 'topic',
      state: '出错',
      tone: 'stopped',
      repos: [{ name: 'billing-svc' }],
      desk_state: 'closed',
    }, NOW - 12 * 86400);

    await addTopic('t_grp', 2894, '群聊账单讨论', null, {
      kind: 'topic',
      state: '等你',
      tone: 'waiting',
      chat: { key: 'oc_grp1', name: '项目群' },
      desk_state: 'open',
    }, NOW - 300);

    await addTopic('t_butler', null, '管家', null, {
      kind: 'butler',
      state: '做完',
      tone: 'done',
    }, NOW - 60);

    await addTopic('t_lead', null, '负责人', 'p_eng', {
      kind: 'lead',
      state: '在做',
      tone: 'running',
    }, NOW - 90);

    await addTurn('u_eng_1', 't_eng', 1, 'agent', '已完成 web_history_search 与 PGlite 搜索验证', {
      ended_at: NOW - 100,
      artifacts: [{ name: 'perf-benchmark-v2.json', path: 'misc/perf-benchmark-v2.json' }],
      delivery: { commit: 'f00dbabe9999', deployed: 'local-selfhost', verified: '19/19 通过' },
    });
    await addTurn('u_butler_1', 't_butler', 1, 'agent', '管家提醒：核对账单和上线窗口', {
      ended_at: NOW - 50,
    });
    await addTurn('u_dm_1', 't_dm', 1, 'agent', '账单任务因网络超时停住', {
      ended_at: NOW - 12 * 86400,
    });
    await addTurn('u_grp_1', 't_grp', 1, 'agent', '群里也在讨论账单核对', {
      ended_at: NOW - 290,
    });
    await addTurn('u_lead_1', 't_lead', 1, 'agent', '负责人安排了统一检索复审', {
      ended_at: NOW - 80,
    });

    const s = new SearchReads(ex);

    // 1. 高频工程字段：仓库、提交号（短前缀互配）、话题产物、轮次产物、轮次交付、完整 topic_gist
    const byRepo = await s.search('covey-core');
    assert.deepEqual(byRepo.groups.map((g) => [g.topic_key, g.fields]), [['t_eng', ['repo']]]);
    const byCommitShort = await s.search('deadbeef');
    assert.deepEqual(byCommitShort.groups.map((g) => [g.topic_key, g.fields]), [['t_eng', ['commit']]]);
    const byTurnCommit = await s.search('f00dbabe');
    assert.equal(byTurnCommit.groups[0].topic_key, 't_eng');
    assert.ok(byTurnCommit.groups[0].fields.includes('commit'));
    assert.match(byTurnCommit.groups[0].hits[0].snippet, /f00dbabe/i);
    const byTurnArtifact = await s.search('perf-benchmark-v2');
    assert.equal(byTurnArtifact.groups[0].topic_key, 't_eng');
    assert.ok(byTurnArtifact.groups[0].fields.includes('artifact'));
    assert.match(byTurnArtifact.groups[0].hits[0].snippet, /perf-benchmark-v2/i);
    const byDelivery = await s.search('local-selfhost');
    assert.equal(byDelivery.groups[0].topic_key, 't_eng');
    assert.ok(byDelivery.groups[0].fields.includes('delivery'));
    const byGistInvolves = await s.search('web_history_search.py searchIndex');
    assert.equal(byGistInvolves.groups[0].topic_key, 't_eng');
    const byCodeAndGist = await s.search('T2892 searchIndex');
    assert.equal(byCodeAndGist.groups[0].topic_key, 't_eng');

    // 2. 零扩展容错模糊匹配：分隔符归一、ASCII 1 编辑距离错字、中文隔字与邻字互换
    const bySep = await s.search('web-history-search');
    assert.equal(bySep.groups[0].topic_key, 't_eng');
    const byTypo = await s.search('workbenhc.search');
    assert.equal(byTypo.groups[0].topic_key, 't_eng');
    const byCjkFuzzy = await s.search('统检引擎');
    assert.equal(byCjkFuzzy.groups[0].topic_key, 't_eng');

    // 3. 结构化筛选：scope=butler 放开并含管家对话、排除群聊与活跃专项
    const noAbort = () => false;
    const butlerScope = await s.search('账单', noAbort, { scope: 'butler' });
    assert.deepEqual(
      butlerScope.groups.map((g) => g.topic_key).sort(),
      ['t_butler', 't_dm'],
      'scope=butler 应包含管家本身和私聊散话题，排除群聊 t_grp',
    );
    const onlyButlerLayer = await s.search('账单', noAbort, { layer: 'butler' });
    assert.deepEqual(onlyButlerLayer.groups.map((g) => g.topic_key), ['t_butler']);
    const onlyProjectLayer = await s.search('复审', noAbort, { layer: 'project' });
    assert.deepEqual(onlyProjectLayer.groups.map((g) => g.topic_key), ['t_lead']);
    const onlySubtopic = await s.search('统一', noAbort, { layer: 'project_topic' });
    assert.deepEqual(onlySubtopic.groups.map((g) => g.topic_key), ['t_eng']);
    const onlyStopped = await s.search('账单', noAbort, { status: 'stopped' });
    assert.deepEqual(onlyStopped.groups.map((g) => g.topic_key), ['t_dm']);
    const onlyRecent7d = await s.search('账单', noAbort, { after: NOW - 7 * 86400 });
    assert.ok(!onlyRecent7d.groups.some((g) => g.topic_key === 't_dm'), '12 天前的 t_dm 应被近 7 天筛选排除');
    assert.ok(onlyRecent7d.groups.some((g) => g.topic_key === 't_butler'));

    // 4. 预留 desk_state 筛选口
    const closedOnly = await s.search('账单', noAbort, { desk: 'closed' });
    assert.deepEqual(closedOnly.groups.map((g) => g.topic_key), ['t_dm']);
    const openOnly = await s.search('账单', noAbort, { desk: 'open' });
    assert.ok(openOnly.groups.every((g) => g.topic_key !== 't_dm'));

    // 5. 翻页（offset / limit / total_groups / next_offset）
    for (let i = 0; i < 6; i += 1) {
      await addTopic(`pg_${i}`, 4000 + i, `分页专项任务 ${i}`, null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 500 + i * 10);
      await addTurn(`pg_u_${i}`, `pg_${i}`, 1, 'agent', `统一分页标记项 ${i}`, { ended_at: NOW - 500 + i * 10 });
    }
    const page1 = await s.search('统一分页标记项', noAbort, { limit: 2, offset: 0 });
    assert.equal(page1.groups.length, 2);
    assert.equal(page1.total_groups, 6);
    assert.equal(page1.more, true);
    assert.equal(page1.next_offset, 2);
    const page2 = await s.search('统一分页标记项', noAbort, { limit: 2, offset: page1.next_offset });
    assert.equal(page2.groups.length, 2);
    assert.equal(page2.next_offset, 4);
    const page3 = await s.search('统一分页标记项', noAbort, { limit: 2, offset: page2.next_offset });
    assert.equal(page3.groups.length, 2);
    assert.equal(page3.more, false);
    assert.equal(page3.next_offset, null);
    const allIds = [...page1.groups, ...page2.groups, ...page3.groups].map((g) => g.topic_key);
    assert.equal(new Set(allIds).size, 6, '三页合并不应有重复或漏项');
  } finally {
    await pg.close();
  }
});

test('二轮回归：跨分隔符正文召回与摘要居中、JSONB 键名零误报、30 会话跨页零重复与精确 T 号置顶、两阶段边界一致', async () => {
  const { pg, ex, put } = await db();
  try {
    const addTopic = (key, number, title, projectKey, data, at) =>
      put(`insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, $5, $6)`,
        [key, number, title, projectKey, JSON.stringify(data), at]);
    const addTurn = (key, topicKey, seq, role, body, data) =>
      put(`insert into turns(key, topic_key, seq, role, body, data) values ($1, $2, $3, $4, $5, $6)`,
        [key, topicKey, seq, role, body, JSON.stringify(data)]);
    const s = new SearchReads(ex);
    const noAbort = () => false;

    // 1) S2 & S3: webhistorysearch 跨分隔符命中正文 web_history_search，且首阶段长正文摘要居中带回命中词
    const longPrefix = '前置铺垫背景说明'.repeat(55);
    await addTopic('t_sep', 910, '普通标题', null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 50);
    await addTurn('u_sep', 't_sep', 1, 'agent', `${longPrefix} 关键模块 web_history_search 与提交 ab12cd3 已落地。`, { ended_at: NOW - 50 });
    const noSep = await s.search('webhistorysearch', noAbort);
    assert.deepEqual(noSep.groups.map((g) => g.topic_key), ['t_sep']);
    const hyphenRes = await s.search('web-history-search', noAbort);
    assert.deepEqual(hyphenRes.groups.map((g) => g.topic_key), ['t_sep']);
    assert.match(hyphenRes.groups[0].hits[0].snippet, /web_history_search/u);

    // 2) S4: JSONB 键名（worktree_tail / commits）绝不误报，同时 gist.related 正常可搜
    await addTopic('t_jsonb', 911, '常规排查', null, {
      kind: 'topic',
      state: '做完',
      tone: 'done',
      repos: [{ name: 'alpha', worktree_tail: '' }],
      delivery_state: { layer: 'ready', label: '已就绪', commits: ['cc11dd22'] },
      gist: { essence: '常规说明', related: ['REF8842', 'T8842'] },
    }, NOW - 40);
    assert.equal((await s.search('worktree_tail', noAbort)).groups.length, 0);
    assert.equal((await s.search('commits', noAbort)).groups.length, 0);
    assert.deepEqual((await s.search('REF8842', noAbort)).groups.map((g) => g.topic_key), ['t_jsonb']);
    assert.deepEqual((await s.search('8842', noAbort)).groups.map((g) => g.topic_key), ['t_jsonb']);

    // 3) S5 & S6: 30 个同词会话跨 3 页零重复、total_groups 恒定 30、精确 T999 号第 1 页置顶、触顶偏移自动停页
    for (let i = 1; i <= 29; i += 1) {
      await addTopic(`t_p_${i}`, 2000 + i, `分页验收主题 ${i}`, null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 500 + i);
      await addTurn(`u_p_${i}`, `t_p_${i}`, 1, 'agent', `分页验收锚点词 999 轮次 ${i}`, { ended_at: NOW - 500 + i });
    }
    await addTopic('t_exact_999', 999, '最老但编号精确匹配 999', null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 99999);
    await addTurn('u_exact_999', 't_exact_999', 1, 'agent', '分页验收锚点词', { ended_at: NOW - 99999 });
    const p1 = await s.search('分页验收锚点词 999', noAbort, { limit: 10, offset: 0 });
    const p2 = await s.search('分页验收锚点词 999', noAbort, { limit: 10, offset: 10 });
    const p3 = await s.search('分页验收锚点词 999', noAbort, { limit: 10, offset: 20 });
    assert.equal(p1.total_groups, 30);
    assert.equal(p2.total_groups, 30);
    assert.equal(p3.total_groups, 30);
    assert.equal(p1.groups[0].topic_key, 't_exact_999', '编号精确命中应排在第 1 页首位');
    const all30 = [...p1.groups, ...p2.groups, ...p3.groups].map((g) => g.topic_key);
    assert.equal(all30.length, 30);
    assert.equal(new Set(all30).size, 30, '跨 3 页零重复零漏项');
    const atCap = await s.search('分页验收锚点词', noAbort, { limit: 10, offset: 2000 });
    assert.equal(atCap.more, false);
    assert.equal(atCap.next_offset, null);

    // 4) S7: 精确命中数恰好等于 limit=5 且后有容错命中时，第 1 页 more=true、total_groups=6、第 2 页返回容错项
    for (let i = 1; i <= 5; i += 1) {
      await addTopic(`t_ex_${i}`, 3000 + i, `精确边界 ${i}`, null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 200 + i);
      await addTurn(`u_ex_${i}`, `t_ex_${i}`, 1, 'agent', 'exact_bound_token', { ended_at: NOW - 200 + i });
    }
    await addTopic('t_fz_1', 3099, '容错边界 1', null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 300);
    await addTurn('u_fz_1', 't_fz_1', 1, 'agent', 'exact_bound_tokne', { ended_at: NOW - 300 });
    const b1 = await s.search('exact_bound_token', noAbort, { limit: 5, offset: 0 });
    assert.equal(b1.more, true);
    assert.equal(b1.total_groups, 6);
    const b2 = await s.search('exact_bound_token', noAbort, { limit: 5, offset: 5 });
    assert.deepEqual(b2.groups.map((g) => g.topic_key), ['t_fz_1']);

    // 5) 轻分组（v112 mode='group'）在 scope / layer 筛选中的归属对齐
    await put(`insert into projects(key, title, status, data, updated_at) values ($1, $2, '在做', $3, $4)`,
      ['grp111aa', '读书分组', JSON.stringify({ mode: 'group', goal: '' }), NOW - 10]);
    await addTopic('t_grp_member', 4010, '轻分组读书笔记', 'grp111aa', { kind: 'topic', state: '做完', tone: 'done' }, NOW - 10);
    await addTopic('t_grp_sealed_lead', null, '封存负责人', 'grp111aa', { kind: 'lead', state: '做完', tone: 'done' }, NOW - 9);
    await addTurn('u_grp_m', 't_grp_member', 1, 'agent', '分组对齐词 读书计划', { ended_at: NOW - 10 });
    await addTurn('u_grp_l', 't_grp_sealed_lead', 1, 'agent', '分组对齐词 旧负责人记录', { ended_at: NOW - 9 });
    assert.deepEqual((await s.search('分组对齐词', noAbort, { scope: 'grp111aa' })).groups.map((g) => g.topic_key), ['t_grp_member']);
    assert.deepEqual((await s.search('分组对齐词', noAbort, { scope: 'butler' })).groups.map((g) => g.topic_key), []);
    assert.deepEqual((await s.search('分组对齐词', noAbort, { layer: 'topic' })).groups.map((g) => g.topic_key), ['t_grp_member']);
    assert.deepEqual((await s.search('分组对齐词', noAbort, { layer: 'project_topic' })).groups.map((g) => g.topic_key), []);
    assert.deepEqual((await s.search('分组对齐词', noAbort, { layer: 'project' })).groups.map((g) => g.topic_key), []);
    assert.equal((await s.search('读书分组', noAbort, { layer: 'project' })).projects.length, 0, 'layer=project 不列出无负责人轻分组');
    assert.equal((await s.search('读书分组', noAbort, { layer: 'all' })).projects.length, 1, 'layer=all 仍可按名字搜到轻分组');
  } finally {
    await pg.close();
  }
});

test('三轮回归：反引号/等号/file:///产物路径全脱敏、单字按范围先收窄并透出 truncated、>200 组分页总数恒定零跳变', async () => {
  const { pg, ex, put } = await db();
  const s = new SearchReads(ex);
  const noAbort = () => false;
  const addTopic = (key, number, title, projectKey, data, updatedAt) => put(
    `insert into topics(key, number, title, project_key, state, updated_at, data) values ($1, $2, $3, $4, $5, $6, $7)`,
    [key, number, title, projectKey, data.state ?? '做完', updatedAt, JSON.stringify(data)],
  );
  const addTurn = (key, topicKey, seq, role, body, data, updatedAt = null) => put(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values ($1, $2, $3, $4, 'done', $5, $6, coalesce(to_timestamp($7), now()))`,
    [key, topicKey, seq, role, body, JSON.stringify(data), updatedAt],
  );
  const NOW = Math.floor(Date.now() / 1000);
  try {
    // 1) P0-1: 反引号、path=、file://、中文标点、~/、Windows 路径及 artifactNamesFrom / artifacts_text 全部脱敏为短名
    await addTopic('t_r3_path', 5001, '路径脱敏边界', null, {
      kind: 'topic',
      state: '做完',
      tone: 'done',
      search_artifacts: ['/srv/work/team-a/secret-deliverable.md', 'file:///srv/work/team-b/second.pdf'],
    }, NOW - 10);
    await addTurn(
      'u_r3_path_1',
      't_r3_path',
      1,
      'agent',
      '脱敏哨兵 查看 `/srv/work/team-a/secret-backtick.md` 和 path=/srv/work/team-a/a.py 以及 file:///srv/work/team-a/b.py，/workspace/foo/c.ts。另外 ~/work/demo/d.md 与 C:\\Work\\demo\\e.txt 及 https://example.com/a/b/c.html 与 ./install',
      {
        ended_at: NOW - 10,
        artifacts: [{ name: '/srv/work/team-a/turn-art.md' }],
      },
      NOW - 10,
    );
    const resPath = await s.search('脱敏哨兵', noAbort);
    assert.equal(resPath.groups.length, 1);
    const snipPath = resPath.groups[0].hits[0].snippet;
    assert.ok(!snipPath.includes('/srv/work/'), `摘要不应泄露 /srv/work/: ${snipPath}`);
    assert.ok(!snipPath.includes('/workspace/'), `摘要不应泄露 /workspace/: ${snipPath}`);
    assert.ok(!snipPath.includes('file://'), `摘要不应泄露 file://: ${snipPath}`);
    assert.ok(!snipPath.includes('~/work/'), `摘要不应泄露 ~/work/: ${snipPath}`);
    assert.ok(!snipPath.includes('C:\\Work\\'), `摘要不应泄露 Windows 目录: ${snipPath}`);
    assert.ok(snipPath.includes('secret-backtick.md') && snipPath.includes('a.py') && snipPath.includes('b.py') && snipPath.includes('c.ts'));
    const resArt = await s.search('secret-deliverable.md', noAbort);
    assert.equal(resArt.groups.length, 1);
    assert.deepEqual(resArt.groups[0].artifacts, ['secret-deliverable.md', 'second.pdf']);
    const resTurnArt = await s.search('turn-art.md', noAbort);
    assert.equal(resTurnArt.groups.length, 1);
    assert.ok(!resTurnArt.groups[0].hits[0].snippet.includes('/srv/work/'), resTurnArt.groups[0].hits[0].snippet);

    // 2) P1-5 (S11): >200 精确话题（200 较新纯正文 + 10 较旧标题+正文双命中 = 210 唯一）+ 1 容错，第 1 页和第 6 页 total_groups 恒定 210，不双计、不跳变
    for (let i = 1; i <= 200; i += 1) {
      await addTopic(`t_w_new_${i}`, 6000 + i, `常规记录 ${i}`, null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 500 + i);
      await addTurn(`u_w_new_${i}`, `t_w_new_${i}`, 1, 'agent', `窗口基线词 正文编号 ${i}`, { ended_at: NOW - 500 + i }, NOW - 500 + i);
    }
    for (let i = 1; i <= 10; i += 1) {
      await addTopic(`t_w_old_${i}`, 6300 + i, `窗口基线词 双命中标题 ${i}`, null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 900 + i);
      await addTurn(`u_w_old_${i}`, `t_w_old_${i}`, 1, 'agent', `窗口基线词 双命中正文 ${i}`, { ended_at: NOW - 900 + i }, NOW - 900 + i);
    }
    await addTopic('t_w_fuzzy', 6499, '近似噪音', null, { kind: 'topic', state: '做完', tone: 'done' }, NOW - 950);
    await addTurn('u_w_fuzzy', 't_w_fuzzy', 1, 'agent', '窗口基错词 容错候选', { ended_at: NOW - 950 }, NOW - 950);
    const w1 = await s.search('窗口基线词', noAbort, { limit: 40, offset: 0 });
    const w6 = await s.search('窗口基线词', noAbort, { limit: 40, offset: 200 });
    assert.equal(w1.total_groups, 210, '第 1 页应按精确并集去重计数为 210，不双计 10 个重叠话题');
    assert.equal(w6.total_groups, 210, '第 6 页不应在扩窗后触发容错造成总数跳变');
    assert.ok(!w6.groups.some((g) => g.topic_key === 't_w_fuzzy'), '精确命中 >=40 时翻页不应突现容错噪音');

    // 3) P1-2 (S12): 单字查询先按 scope/layer 收窄话题再套 8,000 行扫描上限，低频专项不漏命中，超上限透出 truncated=true
    await put(`insert into projects(key, title, status, data, updated_at) values
      ('p_quiet_r3', '安静专项', '在做', '{"mode":"project"}', $1),
      ('p_busy_r3', '繁忙专项', '在做', '{"mode":"project"}', $1)`, [NOW]);
    await addTopic('t_quiet_r3', 7001, '低频专项旧讨论', 'p_quiet_r3', { kind: 'topic', state: '做完', tone: 'done' }, NOW - 50000);
    await addTurn('u_quiet_r3', 't_quiet_r3', 1, 'agent', '安静专项里的 检 字记录', { ended_at: NOW - 50000 }, NOW - 50000);
    await addTopic('t_busy_r3', 7002, '高频刷屏话题', 'p_busy_r3', { kind: 'topic', state: '做完', tone: 'done' }, NOW);
    await put(`insert into turns(key, topic_key, seq, role, status, body, data, _updated_at)
      select 'u_busy_r3_' || g, 't_busy_r3', g, 'agent', 'done', '日常记录无关键字 ' || g,
        jsonb_build_object('ended_at', $1 - 8060 + g), to_timestamp($1 - 8060 + g)
      from generate_series(1, 8050) g`, [NOW]);
    const quietRes = await s.search('检', noAbort, { scope: 'p_quiet_r3' });
    assert.deepEqual(quietRes.groups.map((g) => g.topic_key), ['t_quiet_r3'], '低频专项搜单字不应被其他专项 8,050 条无关轮次挤掉');
    assert.equal(quietRes.truncated, undefined);
    const busyRes = await s.search('罕', noAbort, { scope: 'p_busy_r3' });
    assert.equal(busyRes.groups.length, 0);
    assert.equal(busyRes.truncated, true, '限定范围内超过 8,000 条轮次触发预算截断时应透出 truncated=true');
  } finally {
    await pg.close();
  }
});
