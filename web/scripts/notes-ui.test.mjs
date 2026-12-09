import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  artifactDocKey,
  artifactDocPath,
  docRoutePath,
  isDocKeyValid,
  noteDocKey,
  noteDocPath,
  parseDocKey,
  parseDocRoute,
  resolveDocDisplayMeta,
} from '../client/src/cv/docRoute.ts';
import {
  NOTE_DOC_LRU_MAX,
  clearNoteDocCache,
  getCachedNoteDoc,
  getNoteDocCacheSize,
  markNoteDocViewStale,
  setCachedNoteDocComments,
  setCachedNoteDocScroll,
  setCachedNoteDocView,
  setNoteDocCacheScope,
} from '../client/src/cv/docCache.ts';
import {
  isWorkPathValid,
  parseStoredTabs,
  parseWorkRoute,
  pruneTabs,
  tabPath,
} from '../client/src/cv/workTabs.ts';
import {
  paneMoreCapabilities,
  paneSlotKey,
  paneTargetPathname,
  parsePaneTarget,
  parseTargetObj,
  pruneSplitPanesPure,
  targetToWorkTab,
  workTabToTarget,
} from '../client/src/cv/splitLayout.ts';
import {
  GLOBAL_NOTE_WIDTH_DEFAULT,
  GLOBAL_NOTE_WIDTH_WIDE,
  NOTES_FROM,
  appendToDraftMarkdown,
  buildAiEditPrompt,
  buildCommentsFeedbackPrompt,
  buildFeishuExcerptMarkdown,
  buildNoteContextSnippet,
  buildSendTargetOptions,
  clampSelectionCoords,
  computeGlobalNoteRailLayout,
  extractMarkdownHeadings,
  isNotesSupported,
  isProjectNoteEnded,
  isSafariBrowser,
  resolveDefaultNoteView,
  tableRowsToMarkdown,
  validateFeishuDocUrl,
} from '../client/src/cv/noteModel.ts';
import {
  appendExcerptToNote,
  bindFeishuNoteDoc,
  buildNoteOutboxRequest,
  configureNoteRuntimeForTest,
  createFeishuNoteDoc,
  dispatchNoteComposerInsert,
  fetchFeishuDocComments,
  fetchFeishuDocView,
  fetchNote,
  removeStashedExcerpt,
  resetNoteStoreForTest,
  selectNoteEntry,
  setGlobalNoteRailOpen,
  setNoteFollowMode,
  setNoteScopeForTopic,
  setNoteWidthPreset,
  toggleGlobalNoteRail,
  toggleNoteFollowMode,
  unbindFeishuNoteDoc,
  useNoteStore,
} from '../client/src/cv/noteStore.ts';
import { extractTurnContextFromElement } from '../client/src/cv/noteExcerptCtx.ts';
import { pullPlan } from '../client/src/cv/opTrack.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const CV = path.join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

const TOPIC_KEY = '0123456789abcdef0123456789abcdef';
const PROJECT_KEY = 'proj2026a';

test('统一 WorkTabKind=doc 路由、存储白名单与分屏修剪契约', () => {
  const nKey = noteDocKey('topic', TOPIC_KEY);
  assert.equal(nKey, `note/topic/${TOPIC_KEY}`);
  assert.equal(noteDocPath('topic', TOPIC_KEY), `/docs/note/topic/${TOPIC_KEY}`);
  assert.deepEqual(parseDocRoute(`/docs/note/topic/${TOPIC_KEY}`), { docKind: 'note', scope: 'topic', targetKey: TOPIC_KEY, key: nKey });
  assert.deepEqual(parseDocRoute(`/docs/note/project/${PROJECT_KEY}`), { docKind: 'note', scope: 'project', targetKey: PROJECT_KEY, key: `note/project/${PROJECT_KEY}` });

  const aKey = artifactDocKey(TOPIC_KEY, 'job-1', 'report.md');
  assert.equal(artifactDocPath(TOPIC_KEY, 'job-1', 'report.md'), `/docs/artifact/${TOPIC_KEY}/job-1/report.md`);
  assert.deepEqual(parseDocRoute(`/docs/artifact/${TOPIC_KEY}/job-1/report.md`), {
    docKind: 'artifact',
    topicKey: TOPIC_KEY,
    jobId: 'job-1',
    artifactKey: 'report.md',
    key: aKey,
  });
  assert.equal(docRoutePath(parseDocKey(aKey)), `/docs/artifact/${TOPIC_KEY}/job-1/report.md`);
  assert.equal(parseDocRoute('/docs/unknown/foo'), null);

  // workTabs 白名单
  const noteTab = parseWorkRoute(`/docs/note/project/${PROJECT_KEY}`);
  assert.deepEqual(noteTab, { type: 'doc', key: `note/project/${PROJECT_KEY}` });
  assert.equal(tabPath(noteTab), `/docs/note/project/${PROJECT_KEY}`);
  assert.equal(isWorkPathValid(`/docs/note/topic/${TOPIC_KEY}`, new Set([TOPIC_KEY]), new Set([PROJECT_KEY])), true);
  assert.equal(isWorkPathValid(`/docs/artifact/${TOPIC_KEY}/j1/a.md`, new Set([TOPIC_KEY]), new Set([PROJECT_KEY])), true);
  assert.equal(isWorkPathValid('/docs/note/topic/missing', new Set([TOPIC_KEY]), new Set([PROJECT_KEY])), false);

  const stored = parseStoredTabs(JSON.stringify([
    { type: 'doc', key: nKey },
    { type: 'doc', key: 'invalid-key' },
    { type: 'topic', key: TOPIC_KEY },
  ]));
  assert.deepEqual(stored.map((t) => `${t.type}:${t.key}`), [`doc:${nKey}`, `topic:${TOPIC_KEY}`]);

  const kept = pruneTabs(
    [
      { type: 'doc', key: nKey },
      { type: 'doc', key: noteDocKey('project', PROJECT_KEY) },
      { type: 'doc', key: noteDocKey('topic', 'deleted-topic') },
      { type: 'doc', key: artifactDocKey(TOPIC_KEY, 'j1', 'r.md') },
    ],
    new Set([TOPIC_KEY]),
    new Set([PROJECT_KEY]),
    new Set(),
    true,
  );
  assert.deepEqual(kept.map((t) => t.key), [nKey, noteDocKey('project', PROJECT_KEY), artifactDocKey(TOPIC_KEY, 'j1', 'r.md')]);

  // splitLayout 映射与修剪
  const target = parsePaneTarget(`/docs/note/topic/${TOPIC_KEY}`);
  assert.deepEqual(target, { kind: 'doc', key: nKey });
  assert.equal(paneTargetPathname(target), `/docs/note/topic/${TOPIC_KEY}`);
  assert.equal(paneSlotKey(target), `dyn:doc:${nKey}`);
  assert.deepEqual(parseTargetObj({ kind: 'doc', key: nKey }), target);
  assert.equal(parseTargetObj({ kind: 'doc', key: 'bad' }), null);
  assert.deepEqual(workTabToTarget(targetToWorkTab(target)), target);

  const prunedSplit = pruneSplitPanesPure(
    {
      mode: 'split-2',
      split2Dir: 'row',
      ratios: { col: 0.5, row: 0.5, rowR: 0.5, cols3: [0.33, 0.33] },
      panes: [
        { id: 'p1', target },
        { id: 'p2', target: { kind: 'doc', key: noteDocKey('project', 'deleted-proj') } },
      ],
      focusedPaneId: 'p1',
      maximizedPaneId: null,
      flashPaneId: null,
      flashSeq: 0,
    },
    new Set([TOPIC_KEY]),
    new Set([PROJECT_KEY]),
    new Set(),
    true,
  );
  assert.equal(prunedSplit.panes.length, 1);
  assert.equal(prunedSplit.panes[0].target.kind, 'doc');

  // paneMoreCapabilities：doc 与 project 能力
  const docCaps = paneMoreCapabilities({ kind: 'doc', hasTarget: true, hasFeishuUrl: true, canCopyLink: true });
  assert.equal(docCaps.showButton, true);
  assert.deepEqual(docCaps.items, ['openFeishu', 'copyLink']);
  const projCaps = paneMoreCapabilities({ kind: 'project', hasTarget: true, hasNote: true, canCopyLink: true });
  assert.ok(projCaps.items.includes('note'));

  // 显示元信息解析
  const snap = {
    topics: [{ key: TOPIC_KEY, number: 42, title: '架构蓝图', note_meta: { feishu: { doc_title: '自定义飞书标题' } } }],
    projects: [{ key: PROJECT_KEY, title: '体验优化' }],
  };
  assert.equal(resolveDocDisplayMeta(nKey, snap).title, '自定义飞书标题');
  assert.equal(resolveDocDisplayMeta(noteDocKey('project', PROJECT_KEY), snap).title, '体验优化 · 总记');
  assert.equal(isDocKeyValid(nKey, new Set([TOPIC_KEY]), new Set([PROJECT_KEY])), true);
});

test('外部 12 篇 LRU 文档缓存：超限淘汰最久未用、访问提升 MRU、失效与作用域隔离', () => {
  clearNoteDocCache();
  setNoteDocCacheScope('siteA:user1');
  assert.equal(NOTE_DOC_LRU_MAX, 12);

  for (let i = 1; i <= 15; i += 1) {
    setCachedNoteDocView('topic', `t-${i}`, `tok-${i}`, {
      markdown: `# 第 ${i} 篇`,
      title: `文档 ${i}`,
      revision_id: i,
    });
  }
  assert.equal(getNoteDocCacheSize(), 12);
  assert.equal(getCachedNoteDoc('topic', 't-1', 'tok-1'), undefined, '最早的 t-1 应被淘汰');
  assert.equal(getCachedNoteDoc('topic', 't-3', 'tok-3'), undefined, 't-3 应被淘汰');
  assert.equal(getCachedNoteDoc('topic', 't-4', 'tok-4')?.view?.title, '文档 4', '访问 t-4 提升为 MRU');

  // 再插入一篇时，刚访问过的 t-4 保留，t-5 被淘汰
  setCachedNoteDocView('topic', 't-16', 'tok-16', { markdown: '# 16', title: '文档 16' });
  assert.ok(getCachedNoteDoc('topic', 't-4', 'tok-4'), '刚命中的 t-4 不得被淘汰');
  assert.equal(getCachedNoteDoc('topic', 't-5', 'tok-5'), undefined, 't-5 成为最旧项被淘汰');

  // 评论与滚动位置共存；markNoteDocViewStale 只标脏正文不丢评论和滚动位置
  setCachedNoteDocComments('topic', 't-16', 'tok-16', { unresolved: [], resolved: [] });
  setCachedNoteDocScroll('topic', 't-16', 'tok-16', 420);
  markNoteDocViewStale('topic', 't-16', 'tok-16');
  const entry = getCachedNoteDoc('topic', 't-16', 'tok-16');
  assert.equal(entry?.viewStale, true);
  assert.equal(entry?.scrollTop, 420);
  assert.ok(entry?.comments);

  // 切换身份作用域清空隔离
  setNoteDocCacheScope('siteA:user2');
  assert.equal(getNoteDocCacheSize(), 0);
  clearNoteDocCache();
});

test('工作区级全局宽笔记栏三档像素自适应（守住 MIN_PANE_W=360px）与默认视图策略', () => {
  // 1. 单格态：520 / 640px 停靠，不折侧栏，按 Esc 不关
  const single1440 = computeGlobalNoteRailLayout({ viewportWidth: 1440, visiblePaneCount: 1, widthPreset: 'default' });
  assert.deepEqual(single1440, {
    mode: 'docked',
    widthPx: GLOBAL_NOTE_WIDTH_DEFAULT,
    autoCollapseSide: false,
    defaultCompactRead: false,
    closeOnEscape: false,
  });
  const singleWide = computeGlobalNoteRailLayout({ viewportWidth: 1440, visiblePaneCount: 1, widthPreset: 'wide' });
  assert.equal(singleWide.mode, 'docked');
  assert.equal(singleWide.widthPx, GLOBAL_NOTE_WIDTH_WIDE);
  assert.equal(singleWide.autoCollapseSide, false);

  // 2. 双开 >= 1504px（1728px / 1504px）：520px 直接三方并排不折侧栏
  const dual1728 = computeGlobalNoteRailLayout({ viewportWidth: 1728, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'default' });
  assert.equal(dual1728.mode, 'docked');
  assert.equal(dual1728.widthPx, 520);
  assert.equal(dual1728.autoCollapseSide, false);
  assert.equal(dual1728.closeOnEscape, false);

  const dual1728Wide = computeGlobalNoteRailLayout({ viewportWidth: 1728, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'wide' });
  assert.equal(dual1728Wide.mode, 'docked');
  assert.equal(dual1728Wide.widthPx, 640);
  assert.equal(dual1728Wide.autoCollapseSide, false);

  const dual1504 = computeGlobalNoteRailLayout({ viewportWidth: 1504, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'default' });
  assert.equal(dual1504.mode, 'docked');
  assert.equal(dual1504.autoCollapseSide, false);

  // 3. 双开 1308–1503px（主流 1440px）：自动暂收左侧栏至 52px，双格各留 >=426px（切 640px 各留 >=366px）
  const dual1440 = computeGlobalNoteRailLayout({ viewportWidth: 1440, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'default' });
  assert.equal(dual1440.mode, 'docked');
  assert.equal(dual1440.widthPx, 520);
  assert.equal(dual1440.autoCollapseSide, true);
  assert.equal(dual1440.closeOnEscape, false);
  assert.ok((1440 - 52 - 16 - dual1440.widthPx) / 2 >= 426, '1440px 双开 520px 笔记两格均 >=426px');

  const dual1440Wide = computeGlobalNoteRailLayout({ viewportWidth: 1440, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'wide' });
  assert.equal(dual1440Wide.mode, 'docked');
  assert.equal(dual1440Wide.widthPx, 640);
  assert.equal(dual1440Wide.autoCollapseSide, true);
  assert.ok((1440 - 52 - 16 - dual1440Wide.widthPx) / 2 >= 366, '1440px 双开 640px 笔记两格均 >=366px');

  // 用户本身已手动收起侧栏时不标记 autoCollapseSide
  const dual1440Manual = computeGlobalNoteRailLayout({ viewportWidth: 1440, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'default', userSideCollapsed: true });
  assert.equal(dual1440Manual.autoCollapseSide, false);

  // 4. 双开 < 1308px（1307px / 1240px）或三四分屏：走工作区浮层抽屉，按 Esc 逐层关
  const dual1240 = computeGlobalNoteRailLayout({ viewportWidth: 1240, visiblePaneCount: 2, split2Dir: 'row', widthPreset: 'default' });
  assert.equal(dual1240.mode, 'overlay');
  assert.equal(dual1240.autoCollapseSide, false);
  assert.equal(dual1240.closeOnEscape, true);

  const tri1728 = computeGlobalNoteRailLayout({ viewportWidth: 1728, visiblePaneCount: 3, widthPreset: 'default' });
  assert.equal(tri1728.mode, 'overlay');
  assert.equal(tri1728.closeOnEscape, true);

  // 5. 默认视图：手机 / <440px / Safari 默认精读，其余桌面宽屏默认编辑
  assert.equal(resolveDefaultNoteView({ mobile: true, containerWidth: 390 }), 'read');
  assert.equal(resolveDefaultNoteView({ mobile: false, containerWidth: 420, userAgent: 'Chrome/124.0' }), 'read');
  assert.equal(resolveDefaultNoteView({ mobile: false, containerWidth: 520, userAgent: 'Mozilla/5.0 AppleWebKit/605.1.15 Version/17.4 Safari/605.1.15' }), 'read');
  assert.equal(resolveDefaultNoteView({ mobile: false, containerWidth: 520, userAgent: 'Mozilla/5.0 Chrome/124.0 Safari/537.36' }), 'edit');
  assert.equal(isSafariBrowser('Mozilla/5.0 Lark/7.0 Safari/605.1.15'), false);
});

test('领域模型：目录大纲、飞书链接校验、摘录/反哺文案与去重发送目标（遵守已结束专项只读）', () => {
  assert.equal(NOTES_FROM, 82);
  assert.equal(isNotesSupported(82, ['note_op']), true);
  assert.equal(isNotesSupported(81, ['note_op']), false);

  // 目录大纲提取（忽略代码块内 #）
  const md = [
    '# 文档总标题',
    '## 背景与目标',
    '```bash',
    '# 这行是注释不是标题',
    '```',
    '### 细节与 **加粗** 标题',
    '#### 第四级',
  ].join('\n');
  const headings = extractMarkdownHeadings(md);
  assert.deepEqual(
    headings.map((h) => [h.level, h.text]),
    [[1, '文档总标题'], [2, '背景与目标'], [3, '细节与 加粗 标题'], [4, '第四级']],
  );

  // 飞书链接校验
  assert.equal(validateFeishuDocUrl('https://example.feishu.cn/docx/AbCdEfGh123456').ok, true);
  assert.equal(validateFeishuDocUrl('https://example.feishu.cn/wiki/WkToken98765432?from=note').ok, true);
  assert.equal(validateFeishuDocUrl('http://example.feishu.cn/docx/AbCdEfGh1234').ok, false);
  assert.equal(validateFeishuDocUrl('https://example.feishu.cn/drive/folder/AbCdEfGh1234').ok, false);

  // 摘录、表格、上下文与 AI 改写文案
  const excerpt = buildFeishuExcerptMarkdown({ heading: '核心结论', text: '第一行\n第二行', kind: 'selection' });
  assert.equal(excerpt, '**§ 核心结论**\n> 第一行\n> 第二行');
  const tbl = tableRowsToMarkdown([['列1', '列2'], ['A', 'B | C']]);
  assert.match(tbl, /B \\\| C/u);
  assert.equal(appendToDraftMarkdown('已有草稿', '> 新内容'), '已有草稿\n\n> 新内容');

  const ctx = buildNoteContextSnippet({ docTitle: '设计评审', docUrl: 'https://example.feishu.cn/docx/AbCd12345678', text: '这一段重点' });
  assert.match(ctx, /参考笔记「\[设计评审\]/u);
  const aiPrompt = buildAiEditPrompt({ docTitle: '设计评审', docUrl: 'https://example.feishu.cn/docx/AbCd12345678', docToken: 'AbCd12345678', selectedText: '原段落', instruction: '精简成两条' });
  assert.match(aiPrompt, /lark-cli docs \+update/u);
  assert.match(aiPrompt, /修改要求：精简成两条/u);
  const cmtPrompt = buildCommentsFeedbackPrompt({
    docTitle: '设计评审',
    comments: [{ comment_id: 'c1', quote: '原文', text: '这里补一组数据', replies: [{ reply_id: 'r1', text: '收到', created_at: 10 }], created_at: 1, updated_at: 10, whole: false }],
  });
  assert.match(cmtPrompt, /划词原文：「原文」/u);
  assert.match(cmtPrompt, /回复：收到/u);

  // 发送目标去重：在负责人房间（topicKey === lead_topic_key）只出现一次「专项负责人」，不重复出现「当前话题」
  const leadKey = 'aaaa1111bbbb2222aaaa1111bbbb2222';
  const leadRoomTargets = buildSendTargetOptions({
    topic: { key: leadKey, number: 0 },
    topicKey: leadKey,
    topicReadOnly: false,
    project: { key: PROJECT_KEY, title: '体验优化', lead_topic_key: leadKey, status: '在做' },
    snap: { butler_key: 'cccc3333dddd4444cccc3333dddd4444' },
    launchData: { models: [], preselect: { model: 'm', effort: 'high' } },
  });
  assert.deepEqual(leadRoomTargets.map((t) => t.kind), ['project_lead', 'butler', 'new_topic']);

  // 已结束专项只读：做完 / 已取消不可发给专项负责人；停住专项仍允许
  assert.equal(isProjectNoteEnded({ status: '做完' }), true);
  assert.equal(isProjectNoteEnded({ status: '已取消' }), true);
  assert.equal(isProjectNoteEnded({ status: '停住', status_reason: '主人停止' }), false);
  const endedTargets = buildSendTargetOptions({
    topic: { key: leadKey, number: 0 },
    topicKey: leadKey,
    topicReadOnly: true,
    project: { key: PROJECT_KEY, title: '已完成专项', lead_topic_key: leadKey, status: '做完' },
    snap: { butler_key: 'cccc3333dddd4444cccc3333dddd4444' },
  });
  assert.deepEqual(endedTargets.map((t) => t.kind), ['butler']);
});

test('noteStore 飞书直连状态机：未绑暂存自动带入、四新动作、12 篇缓存命中与解绑隔离', async () => {
  resetNoteStoreForTest();
  const calls = [];
  let boundDoc = null;
  let viewFetches = 0;
  let commentFetches = 0;

  configureNoteRuntimeForTest({
    site: 'https://test.local',
    who: 'tester',
    runner: async (req) => {
      const p = req.payload;
      calls.push({ req, payload: p });
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: p.scope,
            markdown: '# 旧本地笔记',
            feishu_ready: true,
            ...(boundDoc ? { meta: { rev: '11112222', updated_at: 10, item_count: 1, unsent_count: 0, feishu: boundDoc } } : {}),
          },
        };
      }
      if (p.action === 'doc_create') {
        boundDoc = { doc_token: 'NewDocTok123', doc_url: 'https://example.feishu.cn/docx/NewDocTok123', doc_type: 'docx', doc_title: p.title || '新建笔记' };
        return {
          phase: 'done',
          message: '已创建并关联飞书文档',
          data: {
            action: 'doc_create',
            scope: p.scope,
            feishu_ready: true,
            doc: { url: boundDoc.doc_url, token: boundDoc.doc_token, title: boundDoc.doc_title },
            meta: { rev: '11112222', updated_at: 11, item_count: 1, unsent_count: 0, feishu: boundDoc },
          },
        };
      }
      if (p.action === 'doc_bind') {
        boundDoc = { doc_token: 'BindTok456', doc_url: String(p.doc_url), doc_type: 'wiki', doc_title: '关联知识库' };
        return {
          phase: 'done',
          message: '已关联飞书文档',
          data: {
            action: 'doc_bind',
            scope: p.scope,
            feishu_ready: true,
            meta: { rev: '11112222', updated_at: 12, item_count: 1, unsent_count: 0, feishu: boundDoc },
          },
        };
      }
      if (p.action === 'doc_append_excerpt') {
        return {
          phase: 'done',
          message: '已追加摘录',
          data: { action: 'doc_append_excerpt', scope: p.scope, doc: { url: boundDoc.doc_url, token: boundDoc.doc_token, title: boundDoc.doc_title } },
        };
      }
      if (p.action === 'doc_fetch_view') {
        viewFetches += 1;
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'doc_fetch_view',
            scope: p.scope,
            view: { markdown: `# 精读第 ${viewFetches} 版\n\n正文内容`, title: boundDoc.doc_title, revision_id: viewFetches, fetched_at: 100 + viewFetches },
          },
        };
      }
      if (p.action === 'doc_comments') {
        commentFetches += 1;
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'doc_comments',
            scope: p.scope,
            comments: {
              unresolved: [{ comment_id: 'c1', quote: '原文', text: '评论一', replies: [], created_at: 1, updated_at: 2, whole: false }],
              resolved: [],
              truncated: false,
            },
          },
        };
      }
      if (p.action === 'doc_unbind') {
        assert.equal(p.doc_token, boundDoc.doc_token, 'doc_unbind 须带上当前 doc_token 防误解绑');
        boundDoc = null;
        return {
          phase: 'done',
          message: '已解除关联',
          data: { action: 'doc_unbind', scope: p.scope, meta: { rev: '11112222', updated_at: 20, item_count: 0, unsent_count: 0 } },
        };
      }
      return { phase: 'failed', message: 'unexpected' };
    },
  });

  // 稳定空条目引用守卫
  const s0 = useNoteStore.getState();
  assert.strictEqual(selectNoteEntry(s0, 'topic', TOPIC_KEY), selectNoteEntry(s0, 'topic', TOPIC_KEY));

  // 未绑定时划词「记入笔记」：绝不静默创建，而是暂存并打开全局笔记栏
  const stashedRes = await appendExcerptToNote(
    'project',
    PROJECT_KEY,
    {
      excerpt: '> 负责人房间里的原话题摘录',
      sourceTopicKey: TOPIC_KEY,
      sourceSeq: 7,
      openRailTarget: { scope: 'project', key: PROJECT_KEY, projectKey: PROJECT_KEY },
    },
    null,
  );
  assert.equal(stashedRes.mode, 'stashed');
  assert.equal(useNoteStore.getState().globalOpen, true);
  assert.equal((useNoteStore.getState().stashedById[`project:${PROJECT_KEY}`] ?? []).length, 1);
  assert.equal(calls.some((c) => c.payload.action === 'doc_create'), false, '未绑定摘录绝不得静默触发 doc_create');

  // 显式点击「创建飞书文档」后：自动将暂存摘录带入 doc_append_excerpt（保留原始 source_topic_key 与 source_seq）
  const created = await createFeishuNoteDoc('project', PROJECT_KEY, null, { title: '专项总记' });
  assert.equal(created.ok, true);
  assert.equal(created.stashedSent, 1);
  assert.equal((useNoteStore.getState().stashedById[`project:${PROJECT_KEY}`] ?? []).length, 0);
  const appendCall = calls.find((c) => c.payload.action === 'doc_append_excerpt');
  assert.ok(appendCall);
  assert.equal(appendCall.req.project_key, PROJECT_KEY);
  assert.equal(appendCall.payload.source_topic_key, TOPIC_KEY);
  assert.equal(appendCall.payload.source_seq, 7);

  // 拉取精读视图与评论 -> 第二次命中 LRU 缓存零网络请求
  const v1 = await fetchFeishuDocView('project', PROJECT_KEY, null);
  assert.equal(v1.ok, true);
  assert.equal(viewFetches, 1);
  const v2 = await fetchFeishuDocView('project', PROJECT_KEY, null);
  assert.equal(v2.fromCache, true);
  assert.equal(viewFetches, 1);

  const c1 = await fetchFeishuDocComments('project', PROJECT_KEY, null);
  assert.equal(c1.comments?.unresolved.length, 1);
  assert.equal(commentFetches, 1);
  const c2 = await fetchFeishuDocComments('project', PROJECT_KEY, null);
  assert.equal(c2.fromCache, true);
  assert.equal(commentFetches, 1);

  // 已绑定后继续摘录 -> 直调 doc_append_excerpt 并自动标脏精读缓存
  const direct = await appendExcerptToNote('project', PROJECT_KEY, { excerpt: '> 第二条摘录', sourceTopicKey: TOPIC_KEY, sourceSeq: 9 }, null);
  assert.equal(direct.mode, 'feishu');
  const v3 = await fetchFeishuDocView('project', PROJECT_KEY, null);
  assert.equal(viewFetches, 2, '追加摘录后精读视图缓存应标脏并重新拉取');
  assert.match(v3.view?.markdown ?? '', /第 2 版/u);

  // 换绑与解绑
  const rebound = await bindFeishuNoteDoc('project', PROJECT_KEY, 'https://example.feishu.cn/wiki/BindTok456', null);
  assert.equal(rebound.ok, true);
  const unbound = await unbindFeishuNoteDoc('project', PROJECT_KEY, null);
  assert.equal(unbound.ok, true);
  assert.equal(useNoteStore.getState().entries[`project:${PROJECT_KEY}`].meta?.feishu, undefined);

  // 全局笔记栏开关/锁定/宽度/暂存删除/跨格输入框信号
  setGlobalNoteRailOpen(false);
  assert.equal(toggleGlobalNoteRail({ scope: 'topic', key: TOPIC_KEY }), true);
  assert.equal(toggleGlobalNoteRail({ scope: 'topic', key: TOPIC_KEY }), false);
  setNoteFollowMode('pinned');
  assert.equal(toggleNoteFollowMode(null), 'auto');
  setNoteWidthPreset('wide', false);
  assert.equal(useNoteStore.getState().widthPreset, 'wide');
  setNoteScopeForTopic(TOPIC_KEY, 'project');
  assert.equal(useNoteStore.getState().scopeByTopic[TOPIC_KEY], 'project');
  removeStashedExcerpt('project', PROJECT_KEY, 'missing');
  assert.equal(dispatchNoteComposerInsert(TOPIC_KEY, '> 上下文'), true);
  assert.equal(dispatchNoteComposerInsert(TOPIC_KEY, '   '), false);

  // buildNoteOutboxRequest & opTrack.pullPlan
  const projReq = buildNoteOutboxRequest('op-1', 'project', PROJECT_KEY, { action: 'doc_fetch_view', scope: 'project' });
  assert.equal(projReq.project_key, PROJECT_KEY);
  assert.equal(projReq.topic_key, undefined);
  for (const silentAct of ['fetch', 'doc_fetch_view', 'doc_comments', 'doc_append_excerpt']) {
    assert.deepEqual(
      pullPlan({ kind: 'note_op', topic_key: TOPIC_KEY, payload: { action: silentAct, scope: 'topic' } }),
      { all: [], follow: [] },
      `${silentAct} 不得触发额外全量快照拉取`,
    );
  }
  assert.deepEqual(
    pullPlan({ kind: 'note_op', topic_key: TOPIC_KEY, payload: { action: 'doc_unbind', scope: 'topic' } }),
    { all: [{ t: 'snapshot' }], follow: [] },
  );

  // extractTurnContextFromElement 优先读 data-orig-seq 保留负责人房间原始轮次号
  const fakeEl = {
    tagName: 'P',
    closest: (sel) => {
      if (sel === '[data-seq]') {
        return {
          getAttribute: (attr) => (attr === 'data-seq' ? '12' : attr === 'data-orig-seq' ? '4' : attr === 'data-topic-key' ? TOPIC_KEY : null),
        };
      }
      return null;
    },
  };
  assert.deepEqual(extractTurnContextFromElement(fakeEl), { seq: 12, origSeq: 4, topicKey: TOPIC_KEY });

  // 划词夹紧
  const phoneEdge = clampSelectionCoords({ left: 8, width: 30, top: 20, bottom: 44 }, { width: 390, height: 844 });
  assert.ok(phoneEdge.x >= 120 && phoneEdge.x <= 270);
  assert.ok(phoneEdge.y >= 48);

  resetNoteStoreForTest();
});

test('架构与边界源码守卫：四处 else 补齐、TipTap 彻底退役、ProjectPage 拉齐与 CSS 规约', () => {
  const appSrc = fs.readFileSync(path.join(WEB, 'client', 'src', 'app.tsx'), 'utf8');
  assert.match(appSrc, /docs\/note\/:scope\/:targetKey/u, 'app.tsx 须注册 /docs/note/:scope/:targetKey');
  assert.match(appSrc, /docs\/artifact\/:topicKey\/:jobId\/:artifactKey/u, 'app.tsx 须预留 /docs/artifact 路由');

  // 1. 四处 else 分支显式处理 doc
  const wtSrc = readCv('WorkTabBar.tsx');
  assert.match(wtSrc, /tb\.type === 'doc'/u, 'WorkTabBar 须显式处理 doc 标签');
  const shellSrc = readCv('Shell.tsx');
  assert.match(shellSrc, /slotKey\.startsWith\('doc:'\)\s*\?\s*<DocTabPage/u, 'Shell dynamicKeep 须显式分流 doc:');
  assert.match(shellSrc, /<GlobalNoteRail/u, 'Shell 须在 .ws-body 内挂载 GlobalNoteRail');
  const spSrc = readCv('SplitChrome.tsx');
  assert.match(spSrc, /target\.kind === 'doc'/u, 'SplitChrome paneMetaOf 须显式处理 doc');
  assert.match(spSrc, /pane\.target\.kind === 'doc'/u, 'SplitPaneHeader 图标须显式处理 doc');
  const swSrc = readCv('m/SwitcherSheet.tsx');
  assert.match(swSrc, /tab\.type === 'doc'/u, 'SwitcherSheet 最近打开须显式处理 doc');

  // 2. Sidebar 自动收起与复原接线
  const sideSrc = readCv('Sidebar.tsx');
  assert.match(sideSrc, /computeGlobalNoteRailLayout/u, 'Sidebar 须接入全局宽笔记栏自动收起计算');
  assert.match(sideSrc, /data-note-auto-mini/u, 'Sidebar 须透出 data-note-auto-mini 标记');

  // 3. 本地 TipTap 彻底退役
  assert.equal(fs.existsSync(path.join(CV, 'NoteEditor.tsx')), false, 'NoteEditor.tsx 须已删除');
  assert.equal(fs.existsSync(path.join(CV, 'noteExtensions.ts')), false, 'noteExtensions.ts 须已删除');
  assert.equal(fs.existsSync(path.join(CV, 'NoteRail.tsx')), false, '旧 NoteRail.tsx 须已删除');
  const bodySrc = readCv('NoteBody.tsx');
  assert.doesNotMatch(bodySrc, /@tiptap|NoteEditor/u, 'NoteBody 不得再引用 TipTap 或 NoteEditor');
  assert.match(bodySrc, /NoteExcerptCtx\.Provider value=\{null\}/u, '精读正文与旧笔记预览须屏蔽对话摘录按钮');

  // 4. ProjectPage 全端拉齐（桌面顶栏 / 手机顶栏 + ProjectSheet + NoteSheet / 负责人房间摘录）
  const projSrc = readCv('ProjectPage.tsx');
  assert.match(projSrc, /data-testid="project-note-open"/u, 'ProjectPage 桌面顶栏须提供「笔记」入口');
  assert.match(projSrc, /data-testid="project-mobile-note-btn"/u, 'ProjectPage 手机顶栏须提供「笔记」入口');
  assert.match(projSrc, /testid="project-sheet-note"/u, 'ProjectSheet 须提供「专项总记」入口');
  assert.match(projSrc, /<NoteSheet[\s\S]*fixedScope="project"/u, 'ProjectPage 手机端须挂 NoteSheet(fixedScope="project")');
  assert.match(projSrc, /onNoteExcerpt=\{!noteSupported \|\| isEnded \? undefined : onProjectNoteExcerpt\}/u, '已结束专项须禁止摘录写入');

  // 5. 负责人房间原始轮次号透传守卫
  assert.match(readCv('chatTurn.tsx'), /data-orig-seq=/u, 'chatTurn 须输出 data-orig-seq');
  assert.match(readCv('ActRow.tsx'), /data-orig-seq=/u, 'ActRow 须输出 data-orig-seq');

  // 6. Conversation / NoteSheet / CSS 守卫
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /o\.kind !== 'note_op'/u, 'Conversation recentOps 必须排除 note_op');
  assert.match(convSrc, /<SelectionToolbar/u, 'Conversation 必须挂载通用 SelectionToolbar');
  const sheetSrc = readCv('NoteSheet.tsx');
  assert.match(sheetSrc, /import \{ Sheet \} from '\.\/m\/Sheet'/u, 'NoteSheet 必须复用 m/Sheet.tsx');
  const cssSrc = readCv('notes.css');
  const convCssSrc = readCv('conversation-c.css');
  assert.match(cssSrc, /height:\s*65dvh;/u, '手机端 NoteSheet 默认 65dvh 半屏高度');
  assert.match(cssSrc, /min-height:\s*var\(--hit\);/u, '手机端触控热区不小于 44px');
  assert.match(cssSrc, /@keyframes note-jump-flash/u, '必须定义锚点回跳闪环动画');
  assert.match(convCssSrc, /\.cv \.sel-bar\b/u, '划词浮条 .sel-bar 须位于首屏对话样式 conversation-c.css');
  assert.doesNotMatch(cssSrc, /\.cv \.sel-bar\b/u, 'notes.css 不得重复定义 .sel-bar');
  assert.doesNotMatch(cssSrc, /#[0-9a-fA-F]{3,8}\b/u, 'notes.css 零裸十六进制色值');
});
