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
