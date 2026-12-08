import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import StarterKit from '@tiptap/starter-kit';
import { Editor } from '@tiptap/core';
import { Markdown, MarkdownManager } from '@tiptap/markdown';
import { TaskItem, TaskList } from '@tiptap/extension-list';

import {
  NOTES_FROM,
  NOTE_CONVO_MIN_PX,
  NOTE_WIDTH_BASE_MAX,
  NOTE_WIDTH_MAX,
  NOTE_WIDTH_MIN,
  appendNoteBlock,
  appendToDraftMarkdown,
  applySummaryArchive,
  applySummaryArchiveToLatest,
  buildExcerptMarkdown,
  buildSendTargetOptions,
  clampNoteWidth,
  clampSelectionCoords,
  computeNoteRailLayout,
  escapeExcerptLine,
  extractUnsentEntries,
  formatAnchorComment,
  formatArchiveDivider,
  formatRichBlockNames,
  isArchiveDividerLine,
  isNotesSupported,
  maxNoteRailWidth,
  mergeLocalAndRemoteMarkdown,
  parseAnchorComment,
  parseSentMarker,
  scanNoteBlocks,
  shouldSyncRichEditor,
  tableRowsToMarkdown,
  tidyNoteMarkdown,
  validateFeishuDocUrl,
} from '../client/src/cv/noteModel.ts';
import {
  EMPTY_NOTE_REV,
  FEISHU_OP_WAIT_MS,
  appendExcerptToNote,
  bindFeishuNoteDoc,
  buildNoteOutboxRequest,
  clearNoteDraftScope,
  configureNoteRuntimeForTest,
  createFeishuNoteDoc,
  fetchNote,
  flushDirtyNotesOnHide,
  flushNoteSave,
  noteDraftKeyOf,
  pendingExcerptCountOf,
  resetNoteStoreForTest,
  resolveLocalNoteConflict,
  selectNoteEntry,
  setNoteDraftScope,
  setNoteRailWidth,
  setNoteScopeForTopic,
  syncFeishuNoteDoc,
  updateNoteMarkdown,
  useNoteStore,
} from '../client/src/cv/noteStore.ts';
import { extractSelectionText } from '../client/src/cv/noteExcerptCtx.ts';
import { NOTE_STARTER_OPTIONS, NoteAnchor, NoteArchive, NoteRichStarterKit, NoteSentMark } from '../client/src/cv/noteExtensions.ts';
import { matchSnippetIndex } from '../client/src/cv/noteAnchorJump.ts';
import { pullPlan } from '../client/src/cv/opTrack.ts';
import { tidyMarkdown } from '../client/src/cv/markdownCjk.ts';
import crypto from 'node:crypto';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const CV = path.join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

const TOPIC_KEY = '0123456789abcdef0123456789abcdef';
const PROJECT_KEY = 'proj2026a';

function makeMemStorage() {
  const map = new Map();
  return {
    map,
    storage: {
      get: async (k) => map.get(k),
      set: async (k, v) => { map.set(k, v); },
      del: async (k) => { map.delete(k); },
    },
  };
}

test('领域模型：锚点编解码、摘录构造与后端计数口径严格一致', () => {
  const excerpt = buildExcerptMarkdown({
    seq: 4,
    topicKey: TOPIC_KEY,
    heading: '核心结论与风险',
    text: '第一行关键依据\n第二行补充细节',
    kind: 'selection',
  });
  const lines = excerpt.split('\n');
  const parsed = parseAnchorComment(lines[0]);
  assert.ok(parsed);
  assert.equal(parsed.seq, 4);
  assert.equal(parsed.topicKey, TOPIC_KEY);
  assert.match(parsed.label, /^第 4 轮 · §核心结论与风险$/u);
  assert.equal(lines[1], '> 第一行关键依据  ');
  assert.equal(lines[2], '> 第二行补充细节');

  // TipTap 序列化若在锚点与引用之间插入空行，tidyNoteMarkdown 自动贴合，保证计数为 1 条
  const spaced = `${lines[0]}\n\n> 第一行关键依据\n> 第二行补充细节`;
  const tidied = tidyNoteMarkdown(spaced);
  assert.equal(scanNoteBlocks(tidied).itemCount, 1);
  assert.equal(scanNoteBlocks(tidied).unsentCount, 1);

  // 代码块中的 --- 不会被误判为归档线
  const withCode = '```md\n---\n上次汇总已发给 T12\n```\n\n第二条正文';
  assert.deepEqual(scanNoteBlocks(withCode), { itemCount: 2, unsentCount: 2 });

  // 表格转 Markdown 摘录
  const tblMd = tableRowsToMarkdown([
    ['指标', '改动前', '改动后'],
    ['首屏', '1.8s', '0.6s | 达标'],
  ]);
  assert.match(tblMd, /^\| 指标 \| 改动前 \| 改动后 \|/u);
  assert.match(tblMd, /0\.6s \\\| 达标/u);
  const tblExcerpt = buildExcerptMarkdown({ seq: 2, topicKey: TOPIC_KEY, text: tblMd, kind: 'table' });
  assert.equal(scanNoteBlocks(tblExcerpt).itemCount, 1);
});

test('领域模型：汇总发送保留历史、插入归档线，并支持仅发送勾选子集', () => {
  const e1 = buildExcerptMarkdown({ seq: 1, text: '第一条摘录结论', kind: 'selection' });
  const e2 = buildExcerptMarkdown({ seq: 2, text: '第二条留待下次发', kind: 'selection' });
  const e3 = '自己补的一段精读批注';
  const full = appendNoteBlock(appendNoteBlock(e1, e2), e3);

  const { entries } = extractUnsentEntries(full);
  assert.equal(entries.length, 3);
  assert.equal(entries[0].anchor?.seq, 1);
  assert.ok(!entries[0].cleanMarkdown.includes('<!-- anchor'), '发出的正文应清理内部锚点注释');

  // 只勾选第 1 条和第 3 条汇总发送
  const picked = new Set([entries[0].id, entries[2].id]);
  const res = applySummaryArchive(full, 'T18', picked, new Date('2026-12-08T14:32:00+08:00'));
  assert.equal(res.sentCount, 2);
  assert.equal(res.remainingUnsent, 1);
  assert.match(res.sentMarkdown, /第一条摘录结论/u);
  assert.match(res.sentMarkdown, /自己补的一段精读批注/u);
  assert.ok(!res.sentMarkdown.includes('第二条留待下次发'));

  // 归档线之后只剩未勾选的第 2 条
  assert.match(res.nextMarkdown, /--- 上次汇总已发给 T18 · 14:32（2 条） ---/u);
  assert.equal(scanNoteBlocks(res.nextMarkdown).unsentCount, 1);
  assert.equal(scanNoteBlocks(res.nextMarkdown).itemCount, 3);
  assert.equal(extractUnsentEntries(res.nextMarkdown).entries.length, 1);
  assert.match(extractUnsentEntries(res.nextMarkdown).entries[0].rawMarkdown, /第二条留待下次发/u);

  // 再次全部发送后，未发归零但历史全部保留
  const res2 = applySummaryArchive(res.nextMarkdown, '专项负责人', undefined, new Date('2026-12-08T15:05:00+08:00'));
  assert.equal(res2.sentCount, 1);
  assert.equal(res2.remainingUnsent, 0);
  assert.equal(scanNoteBlocks(res2.nextMarkdown).unsentCount, 0);
  assert.equal(scanNoteBlocks(res2.nextMarkdown).itemCount, 3);
  assert.match(formatArchiveDivider('管家', 2, new Date('2026-12-08T09:08:00+08:00')), /09:08（2 条）/u);
});

test('领域模型：桌面宽屏动态放宽上限（最小 320px、大屏约 65% 且对话列保底 360px）与分屏窄窗（<780px）轻滑层退化', () => {
  assert.equal(NOTE_WIDTH_MIN, 320);
  assert.equal(NOTE_CONVO_MIN_PX, 360);
  assert.equal(NOTE_WIDTH_BASE_MAX, 480);
  assert.equal(clampNoteWidth(200), NOTE_WIDTH_MIN);
  assert.equal(clampNoteWidth(760), 760, '持久化和宽屏宽度不能被 480px 死上限截断');
  assert.equal(clampNoteWidth(9999), NOTE_WIDTH_MAX);

  // 动态上限公式：Math.max(480, Math.min(Math.floor(containerWidth * 0.65), containerWidth - 360))
  assert.equal(maxNoteRailWidth(1440), 936);
  assert.equal(maxNoteRailWidth(1200), 780);
  assert.equal(maxNoteRailWidth(920), 560);
  assert.equal(maxNoteRailWidth(800), 480);

  // 桌面宽屏 1440px：可顺畅拉宽到 760px / 936px
  assert.deepEqual(computeNoteRailLayout(1440, 760), { mode: 'docked', width: 760, minWidth: 320, maxWidth: 936 });
  assert.deepEqual(computeNoteRailLayout(1440, 1200), { mode: 'docked', width: 936, minWidth: 320, maxWidth: 936 });

  // 920px 窗格：上限 560px，守住 360px 对话底线
  assert.deepEqual(computeNoteRailLayout(920, 760), { mode: 'docked', width: 560, minWidth: 320, maxWidth: 560 });

  // setNoteRailWidth 存大屏宽度时不被 480px 死上限截断
  resetNoteStoreForTest();
  setNoteRailWidth(760, false);
  assert.equal(useNoteStore.getState().railWidth, 760);
  setNoteRailWidth(260, false);
  assert.equal(useNoteStore.getState().railWidth, 320);

  // 分屏窄窗 740px (< 780px)：退化为右侧轻滑层
  const narrow = computeNoteRailLayout(740, 760);
  assert.equal(narrow.mode, 'overlay');
  assert.ok(narrow.width <= 420 && narrow.width >= 280);
});

test('领域模型：飞书链接校验（example.feishu.cn）、富块翻译与草稿拼接合并', () => {
  const okDocx = validateFeishuDocUrl('https://example.feishu.cn/docx/AbCdEfGh123456');
  assert.equal(okDocx.ok, true);
  if (okDocx.ok) assert.equal(okDocx.docType, 'docx');

  const okWiki = validateFeishuDocUrl('https://example.feishu.cn/wiki/WkToken98765432?from=note');
  assert.equal(okWiki.ok, true);
  if (okWiki.ok) assert.equal(okWiki.docType, 'wiki');

  assert.equal(validateFeishuDocUrl('http://example.feishu.cn/docx/AbCdEfGh1234').ok, false);
  assert.equal(validateFeishuDocUrl('https://example.feishu.cn/drive/folder/AbCdEfGh1234').ok, false);
  assert.equal(formatRichBlockNames(['whiteboard', 'callout', 'bitable', 'whiteboard']), '画板、高亮块、多维表格');
  assert.equal(appendToDraftMarkdown('已有提问', '> 摘录'), '已有提问\n\n> 摘录');
  assert.match(mergeLocalAndRemoteMarkdown('本地补充', '远端补充'), /### 远端版本补充/u);
});

test('TipTap 扩展：NoteAnchor 与 NoteArchive 双向无损序列化', () => {
  const mgr = new MarkdownManager({ extensions: [StarterKit, NoteAnchor, NoteArchive] });
  const src = [
    formatAnchorComment({ seq: 7, topicKey: TOPIC_KEY, label: '第 7 轮 · §架构方案', snippet: '架构方案对比' }),
    '> 方案 A 并排展开，不遮挡原文',
    '',
    '--- 上次汇总已发给 T12 · 14:32（1 条） ---',
    '',
    '继续记录下一步。',
  ].join('\n');

  const doc = mgr.parse(src);
  const types = (doc.content ?? []).map((n) => n.type);
  assert.deepEqual(types, ['noteAnchor', 'blockquote', 'noteArchive', 'paragraph']);

  const roundTripped = tidyNoteMarkdown(mgr.serialize(doc));
  assert.equal(roundTripped, tidyNoteMarkdown(src));
});

test('noteStore 状态机：0ms 本地秒存、防抖合并保存、断网恢复与 base_rev 冲突三选一', async () => {
  resetNoteStoreForTest();
  const mem = makeMemStorage();
  const calls = [];
  let remoteMd = '';
  let remoteRev = '';

  configureNoteRuntimeForTest({
    storage: mem.storage,
    debounceMs: 25,
    runner: async (req) => {
      calls.push(req);
      const p = req.payload;
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: '已读取笔记',
          data: {
            action: 'fetch',
            scope: p.scope,
            markdown: remoteMd,
            feishu_ready: true,
            ...(remoteRev ? { meta: { rev: remoteRev, updated_at: 100, item_count: 1, unsent_count: 1 } } : {}),
          },
        };
      }
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: { action: 'fetch', scope: 'topic', markdown: '', feishu_ready: true },
        };
      }
      if (p.action === 'save') {
        if (!p.force && p.base_rev !== remoteRev) {
          return {
            phase: 'done',
            message: '这份笔记在别处已更新',
            data: {
              action: 'save',
              scope: p.scope,
              markdown: remoteMd,
              conflict: {
                kind: 'local_rev_mismatch',
                remote_rev: remoteRev,
                message: '这份笔记在别处已更新，请先确认保留哪一版或合并',
              },
            },
          };
        }
        remoteMd = String(p.markdown ?? '');
        remoteRev = remoteMd ? 'abcdef0123456789' : EMPTY_NOTE_REV;
        return {
          phase: 'done',
          message: '已保存笔记',
          data: {
            action: 'save',
            scope: p.scope,
            ...(remoteMd ? { meta: { rev: remoteRev, updated_at: 200, item_count: 1, unsent_count: Number(p.unsent_count ?? 1) } } : {}),
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });

  // 0. 稳定引用回归守卫：未加载条目连续读取返回同一对象，避免 Zustand v5 触发 React #185
  const s0 = useNoteStore.getState();
  assert.strictEqual(
    selectNoteEntry(s0, 'topic', TOPIC_KEY),
    selectNoteEntry(s0, 'topic', TOPIC_KEY),
    '缺失条目的 selector 必须返回稳定引用',
  );

  // 1. 载入空基线后连续两次快速编辑：0ms 立即写入作用域化存储，防抖合并为 1 次 save
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, '第一句', null);
  assert.equal(mem.map.get(noteDraftKeyOf('topic', TOPIC_KEY))?.markdown, '第一句');
  updateNoteMarkdown('topic', TOPIC_KEY, '第一句\n\n第二句', null);
  assert.equal(mem.map.get(noteDraftKeyOf('topic', TOPIC_KEY))?.markdown, '第一句\n\n第二句');

  await new Promise((r) => setTimeout(r, 60));
  const saves = calls.filter((c) => c.payload.action === 'save');
  assert.equal(saves.length, 1);
  assert.equal(saves[0].topic_key, TOPIC_KEY);
  assert.equal(saves[0].project_key, undefined);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].syncStatus, 'saved');
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].serverRev, 'abcdef0123456789');

  // 2. 模拟远端被另一端修改，再触发本地保存 -> 进入冲突态，不覆盖
  remoteMd = '远端改过的新版本';
  remoteRev = '9999888877776666';
  updateNoteMarkdown('topic', TOPIC_KEY, '本地继续编辑的草稿', null);
  const okConflict = await flushNoteSave('topic', TOPIC_KEY, null);
  assert.equal(okConflict, false);
  const conflicted = useNoteStore.getState().entries[`topic:${TOPIC_KEY}`];
  assert.equal(conflicted.syncStatus, 'conflict');
  assert.equal(conflicted.localConflict?.remoteRev, '9999888877776666');

  // 3. 选择「合并两版」：以 remoteRev 提交并成功落盘
  const mergedOk = await resolveLocalNoteConflict('topic', TOPIC_KEY, 'merge', null);
  assert.equal(mergedOk, true);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].syncStatus, 'saved');
  assert.match(remoteMd, /本地继续编辑的草稿/u);
  assert.match(remoteMd, /远端改过的新版本/u);

  // 4. 专项话题默认 topic，一键切「专项总记」按 project:<key> 隔离，不混带 topic_key
  assert.equal(useNoteStore.getState().scopeByTopic[TOPIC_KEY] ?? 'topic', 'topic');
  setNoteScopeForTopic(TOPIC_KEY, 'project');
  assert.equal(useNoteStore.getState().scopeByTopic[TOPIC_KEY], 'project');
  const projReq = buildNoteOutboxRequest('op-1', 'project', PROJECT_KEY, { action: 'fetch', scope: 'project' });
  assert.equal(projReq.project_key, PROJECT_KEY);
  assert.equal(projReq.topic_key, undefined);

  // 5. 摘录追加自动打开边栏，未载入时先等 fetchNote 完成再写入草稿
  appendExcerptToNote('project', PROJECT_KEY, '> 专项级结论', null, { paneId: 'p1' });
  assert.equal(useNoteStore.getState().openByPane.p1, true);
  await fetchNote('project', PROJECT_KEY, null);
  assert.match(useNoteStore.getState().entries[`project:${PROJECT_KEY}`].markdown, /专项级结论/u);

  // 6. 刷新恢复：存在本地未同步草稿且 base_rev 与远端一致 -> 保留本地不丢字
  resetNoteStoreForTest();
  const mem2 = makeMemStorage();
  mem2.map.set(noteDraftKeyOf('topic', TOPIC_KEY), {
    markdown: '刷新前未发完的草稿',
    baseRev: '1111222233334444',
    updatedAt: Date.now(),
    dirty: true,
  });
  let syncedAfterReload = false;
  configureNoteRuntimeForTest({
    storage: mem2.storage,
    debounceMs: 15,
    runner: async (req) => {
      if (req.payload.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '旧远端正文',
            feishu_ready: false,
            feishu_hint: 'lark-cli auth login --domain docs,drive,wiki',
            meta: { rev: '1111222233334444', updated_at: 100, item_count: 1, unsent_count: 1 },
          },
        };
      }
      syncedAfterReload = true;
      return {
        phase: 'done',
        message: '已保存笔记',
        data: {
          action: 'save',
          scope: 'topic',
          meta: { rev: '5555666677778888', updated_at: 200, item_count: 1, unsent_count: 1 },
        },
      };
    },
  });
  const loaded = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(loaded.markdown, '刷新前未发完的草稿');
  assert.equal(loaded.feishuReady, false);
  await new Promise((r) => setTimeout(r, 45));
  assert.equal(syncedAfterReload, true);
  resetNoteStoreForTest();
});

test('noteStore 飞书联动：创建/绑定/安全追加、覆盖冲突拦截与强制覆盖确认（example.feishu.cn）', async () => {
  resetNoteStoreForTest();
  const mem = makeMemStorage();
  const actions = [];

  configureNoteRuntimeForTest({
    storage: mem.storage,
    debounceMs: 5000,
    runner: async (req) => {
      const p = req.payload;
      actions.push(`${p.action}:${p.sync_mode ?? ''}`);
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: { action: 'fetch', scope: 'topic', markdown: '', feishu_ready: true },
        };
      }
      if (p.action === 'save') {
        return {
          phase: 'done',
          message: '已保存',
          data: { action: 'save', scope: 'topic', meta: { rev: 'aaaa1111bbbb2222', updated_at: 100, item_count: 1, unsent_count: 1 } },
        };
      }
      if (p.action === 'doc_create') {
        return {
          phase: 'done',
          message: '已创建并关联飞书文档：精读测试',
          data: {
            action: 'doc_create',
            scope: 'topic',
            feishu_ready: true,
            doc: { url: 'https://example.feishu.cn/docx/MockDoc12345678', token: 'MockDoc12345678', title: '精读测试', revision_id: 1, mode: 'user' },
            meta: {
              rev: 'aaaa1111bbbb2222',
              updated_at: 101,
              item_count: 1,
              unsent_count: 1,
              feishu: { doc_token: 'MockDoc12345678', doc_url: 'https://example.feishu.cn/docx/MockDoc12345678', doc_type: 'docx', doc_title: '精读测试', last_revision_id: 1, synced_at: 101 },
            },
          },
        };
      }
      if (p.action === 'doc_bind') {
        return {
          phase: 'done',
          message: '已关联飞书文档：知识库说明',
          data: {
            action: 'doc_bind',
            scope: 'topic',
            feishu_ready: true,
            meta: {
              rev: 'aaaa1111bbbb2222',
              updated_at: 102,
              item_count: 1,
              unsent_count: 1,
              feishu: { doc_token: 'WikiDoc98765432', doc_url: String(p.doc_url), doc_type: 'wiki', doc_title: '知识库说明', last_revision_id: 3, synced_at: 102 },
            },
          },
        };
      }
      if (p.action === 'doc_sync' && p.sync_mode === 'overwrite_check') {
        return {
          phase: 'done',
          message: '检测到远端存在未解决评论与画板，已拦截覆盖',
          data: {
            action: 'doc_sync',
            scope: 'topic',
            conflict: {
              kind: 'feishu_has_comments_or_rich',
              remote_rev: 5,
              comment_count: 2,
              rich_blocks: ['whiteboard', 'callout'],
              message: '远端有 2 条未解决评论与画板，建议改用安全追加',
            },
          },
        };
      }
      if (p.action === 'doc_sync' && (p.sync_mode === 'append' || p.sync_mode === 'overwrite_force')) {
        return {
          phase: 'done',
          message: p.sync_mode === 'append' ? '已安全追加新笔记到飞书文档' : '已强制覆盖同步到飞书文档',
          data: {
            action: 'doc_sync',
            scope: 'topic',
            meta: {
              rev: 'aaaa1111bbbb2222',
              updated_at: 105,
              item_count: 1,
              unsent_count: 1,
              feishu: { doc_token: 'WikiDoc98765432', doc_url: 'https://example.feishu.cn/wiki/WikiDoc98765432', doc_type: 'wiki', doc_title: '知识库说明', last_revision_id: 6, synced_at: 105 },
            },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });

  // 有未保存脏草稿时点创建文档，应先自动 flush 保存再调 doc_create
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, '先记一条精读结论', null);
  const created = await createFeishuNoteDoc('topic', TOPIC_KEY, null, { title: '精读测试' });
  assert.equal(created.ok, true);
  assert.deepEqual(actions.slice(0, 3), ['fetch:', 'save:', 'doc_create:']);

  const bound = await bindFeishuNoteDoc('topic', TOPIC_KEY, 'https://example.feishu.cn/wiki/WikiDoc98765432', null);
  assert.equal(bound.ok, true);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].meta?.feishu?.doc_type, 'wiki');

  // 覆盖前体检命中评论/富媒体块 -> 返回结构化 conflict 驱动三选一
  const checked = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_check', null);
  assert.equal(checked.ok, false);
  assert.equal(checked.conflict?.kind, 'feishu_has_comments_or_rich');
  assert.equal(checked.conflict?.comment_count, 2);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuConflict?.remote_rev, 5);

  // 改用安全追加后清除冲突并更新 revision_id
  const appended = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'append', null);
  assert.equal(appended.ok, true);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuConflict, null);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].meta?.feishu?.last_revision_id, 6);
  resetNoteStoreForTest();
});

test('划词坐标夹紧、锚点原文匹配、发送目标表与 opTrack/Conversation 过滤守卫', () => {
  // 手机 390px 边缘选区不溢出
  const phoneEdge = clampSelectionCoords({ left: 8, width: 30, top: 20, bottom: 44 }, { width: 390, height: 844 });
  assert.ok(phoneEdge.x >= 120 && phoneEdge.x <= 270);
  assert.ok(phoneEdge.y >= 48);

  // 桌面居中选区保留在选区上方
  const deskMid = clampSelectionCoords({ left: 500, width: 120, top: 240, bottom: 262 }, { width: 1440, height: 900 });
  assert.equal(deskMid.x, 560);
  assert.equal(deskMid.y, 232);

  // 段落锚点匹配：精确命中与前缀截断命中
  const blocks = ['背景与问题定义', '我们采用方案 A 并排展开边栏，并在窄窗自动退化为轻滑层。', '下一步测试计划'];
  assert.equal(matchSnippetIndex(blocks, '方案 A 并排展开边栏'), 1);
  assert.equal(matchSnippetIndex(blocks, '我们采用方案 A 并排展开边栏，并在窄窗…'), 1);

  // 汇总发送目标：完整 4 项 + 只读话题自动隐藏当前话题
  const fullTargets = buildSendTargetOptions({
    topic: { key: TOPIC_KEY, number: 12 },
    topicKey: TOPIC_KEY,
    topicReadOnly: false,
    project: { key: PROJECT_KEY, title: '体验优化', lead_topic_key: 'aaaa1111bbbb2222aaaa1111bbbb2222' },
    snap: { butler_key: 'cccc3333dddd4444cccc3333dddd4444' },
    launchData: { models: [], preselect: { model: 'm', effort: 'high' } },
  });
  assert.deepEqual(fullTargets.map((t) => t.kind), ['current_topic', 'project_lead', 'butler', 'new_topic']);

  const roTargets = buildSendTargetOptions({
    topic: { key: TOPIC_KEY, number: 12 },
    topicKey: TOPIC_KEY,
    topicReadOnly: true,
    snap: { butler_key: 'cccc3333dddd4444cccc3333dddd4444' },
  });
  assert.deepEqual(roTargets.map((t) => t.kind), ['butler']);

  // opTrack.pullPlan：fetch 零拉取，写操作只刷一次 snapshot
  assert.deepEqual(pullPlan({ kind: 'note_op', topic_key: TOPIC_KEY, payload: { action: 'fetch', scope: 'topic' } }), { all: [], follow: [] });
  assert.deepEqual(pullPlan({ kind: 'note_op', topic_key: TOPIC_KEY, payload: { action: 'save', scope: 'topic' } }), { all: [{ t: 'snapshot' }], follow: [] });

  // 源码结构守卫
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /o\.kind !== 'note_op'/u, 'Conversation recentOps 必须排除 note_op');
  assert.match(convSrc, /<SelectionToolbar/u, 'Conversation 必须挂载通用 SelectionToolbar');

  const sheetSrc = readCv('NoteSheet.tsx');
  assert.match(sheetSrc, /import \{ Sheet \} from '\.\/m\/Sheet'/u, 'NoteSheet 必须复用 m/Sheet.tsx');

  const cssSrc = readCv('notes.css');
  const convCssSrc = readCv('conversation-c.css');
  assert.match(cssSrc, /height:\s*65dvh;/u, '手机端 NoteSheet 默认 65dvh 半屏高度');
  assert.match(cssSrc, /min-height:\s*var\(--hit\);/u, '手机端触控热区不小于 44px');
  assert.match(cssSrc, /@keyframes note-jump-flash/u, '必须定义 1.2s 锚点回跳闪环动画');
  assert.match(convCssSrc, /\.cv \.sel-bar\b/u, '划词浮条 .sel-bar 须位于首屏对话样式 conversation-c.css');
  assert.doesNotMatch(cssSrc, /\.cv \.sel-bar\b/u, 'notes.css 不再重复定义 .sel-bar');
  assert.match(convCssSrc, /\.cv\.m \.sel-bar-btn\b/u, '手机端 .sel-bar-btn 须随首屏对话样式一起加载');
});

const revOf = (md) => crypto.createHash('sha256').update(md, 'utf8').digest('hex').slice(0, 16);
const waitMs = (ms) => new Promise((r) => setTimeout(r, ms));

function makeStrictBackend({ initial = null, latency = 0, timeoutOnce = false, dropDataOn = null } = {}) {
  const st = {
    exists: initial !== null,
    md: initial ?? '',
    log: [],
    timeoutUsed: false,
    dropUsed: 0,
  };
  const metaOf = () => (st.md.trim() ? { rev: revOf(st.md), updated_at: 100, item_count: 1, unsent_count: 1 } : undefined);
  const runner = async (req, _qc, wait) => {
    const p = req.payload;
    st.log.push({ action: p.action, base_rev: p.base_rev, force: p.force, md: p.markdown, waitMs: wait });
    if (latency) await waitMs(latency);
    if (p.action === 'fetch') {
      if (dropDataOn === 'fetch_always') return { phase: 'done', message: '已读取笔记' };
      if (dropDataOn === 'fetch_once' && st.dropUsed === 0) {
        st.dropUsed += 1;
        return { phase: 'done', message: '已读取笔记' };
      }
      return {
        phase: 'done',
        message: 'ok',
        data: { action: 'fetch', scope: p.scope, markdown: st.md, feishu_ready: true, ...(metaOf() ? { meta: metaOf() } : {}) },
      };
    }
    if (p.action === 'save') {
      const expected = st.exists ? revOf(st.md) : '';
      if (p.base_rev !== undefined && p.base_rev !== expected && !p.force) {
        return {
          phase: 'done',
          message: 'conflict',
          data: {
            action: 'save',
            scope: p.scope,
            markdown: st.md,
            conflict: { kind: 'local_rev_mismatch', remote_rev: revOf(st.md), message: '这份笔记在别处已更新' },
            ...(metaOf() ? { meta: metaOf() } : {}),
          },
        };
      }
      st.exists = true;
      st.md = p.markdown;
      if (timeoutOnce && !st.timeoutUsed) {
        st.timeoutUsed = true;
        return { phase: 'timeout', message: '' };
      }
      if (dropDataOn === 'save_once' && st.dropUsed === 0) {
        st.dropUsed += 1;
        return { phase: 'done', message: '已保存笔记' };
      }
      return { phase: 'done', message: '已保存笔记', data: { action: 'save', scope: p.scope, ...(metaOf() ? { meta: metaOf() } : {}) } };
    }
    if (p.action === 'doc_create' || p.action === 'doc_sync') {
      if (timeoutOnce && !st.timeoutUsed) {
        st.timeoutUsed = true;
        return { phase: 'timeout', message: '' };
      }
      return {
        phase: 'done',
        message: 'ok',
        data: {
          action: p.action,
          scope: p.scope,
          doc: { url: 'https://example.feishu.cn/docx/MockDoc12345678', token: 'MockDoc12345678', title: '测试' },
          ...(metaOf() ? { meta: metaOf() } : {}),
        },
      };
    }
    return { phase: 'failed', message: 'unknown' };
  };
  return { st, runner };
}

test('阻断 Z2：未载入前拒绝覆盖写稿、首条摘录先等 fetchNote 再追加且不覆盖上一轮未同步草稿', async () => {
  const OLD = '<!-- anchor seq=1 label=%E7%AC%AC%201%20%E8%BD%AE snippet=old -->\n> 旧摘录一\n\n我写的旧批注';

  // P1：刷新后 store 为空直接记入笔记 -> 先拉远端 OLD 再追加新摘录，零冲突
  resetNoteStoreForTest();
  const mem1 = makeMemStorage();
  const be1 = makeStrictBackend({ initial: OLD, latency: 15 });
  configureNoteRuntimeForTest({ storage: mem1.storage, runner: be1.runner, debounceMs: 20 });
  const excerpt = buildExcerptMarkdown({ seq: 5, topicKey: TOPIC_KEY, text: '新选中的一段', kind: 'selection' });
  appendExcerptToNote('topic', TOPIC_KEY, excerpt, null, { paneId: 'p1' });
  const loaded1 = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(loaded1.localConflict, null, '首条摘录不得弹假冲突');
  assert.ok(loaded1.markdown.includes('旧摘录一') && loaded1.markdown.includes('新选中的一段'), '须同时保留旧笔记与新摘录');
  await flushNoteSave('topic', TOPIC_KEY, null);
  assert.equal(be1.st.md, loaded1.markdown, '服务端应无损保存合并后的完整笔记');

  // P1b：上一轮 IDB 里有未同步批注，直接点「记入笔记」不覆盖旧 IDB 键，三段全部保留
  resetNoteStoreForTest();
  const mem2 = makeMemStorage();
  const be2 = makeStrictBackend({ initial: OLD, latency: 15 });
  configureNoteRuntimeForTest({ storage: mem2.storage, runner: be2.runner, debounceMs: 20 });
  const key2 = noteDraftKeyOf('topic', TOPIC_KEY);
  await mem2.storage.set(key2, {
    markdown: `${OLD}\n\n上一轮关页前没同步出去的批注`,
    baseRev: revOf(OLD),
    updatedAt: 1,
    dirty: true,
  });
  appendExcerptToNote('topic', TOPIC_KEY, '> 本轮第一条摘录', null, { paneId: 'p1' });
  const loaded2 = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(loaded2.localConflict, null);
  assert.ok(loaded2.markdown.includes('旧摘录一'));
  assert.ok(loaded2.markdown.includes('上一轮关页前没同步出去的批注'), '不得覆盖上一轮未同步草稿');
  assert.ok(loaded2.markdown.includes('本轮第一条摘录'));

  // P9：fetchNote 在途（未载入）时强行调用 updateNoteMarkdown 被挡住，不写 IDB 也不触发冲突
  resetNoteStoreForTest();
  const mem3 = makeMemStorage();
  const be3 = makeStrictBackend({ initial: '远端已有', latency: 30 });
  configureNoteRuntimeForTest({ storage: mem3.storage, runner: be3.runner, debounceMs: 20 });
  const f3 = fetchNote('topic', TOPIC_KEY, null);
  await waitMs(5);
  updateNoteMarkdown('topic', TOPIC_KEY, '载入前乱敲的内容', null);
  assert.equal(mem3.map.size, 0, '未载入前绝不写本地草稿');
  const loaded3 = await f3;
  assert.equal(loaded3.localConflict, null);
  assert.equal(loaded3.markdown, '远端已有');
  resetNoteStoreForTest();
});

test('重要 2：单通道串行保存队列、远端一致免冲突、超时先重拉对齐、缺 data 回执不清空正文', async () => {
  // P2：并发 flushNoteSave 严格串行，绝不发同 base_rev 的两条 save，零误报冲突
  resetNoteStoreForTest();
  const mem1 = makeMemStorage();
  const be1 = makeStrictBackend({ initial: 'A', latency: 40 });
  configureNoteRuntimeForTest({ storage: mem1.storage, runner: be1.runner, debounceMs: 10_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, 'A1', null);
  const p1 = flushNoteSave('topic', TOPIC_KEY, null);
  await waitMs(5);
  updateNoteMarkdown('topic', TOPIC_KEY, 'A12', null);
  const p2 = flushNoteSave('topic', TOPIC_KEY, null);
  const p3 = flushNoteSave('topic', TOPIC_KEY, null);
  await Promise.all([p1, p2, p3]);
  const saves1 = be1.st.log.filter((x) => x.action === 'save');
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].localConflict, null, '并发刷存不得误报冲突');
  assert.equal(be1.st.md, 'A12');
  const baseRevs = saves1.map((x) => x.base_rev);
  assert.equal(new Set(baseRevs).size, baseRevs.length, `每次串行保存 base_rev 必须推进，实际：${JSON.stringify(baseRevs)}`);

  // P3：保存超时但服务端其实已写入 -> 下次保存前自动重拉对齐，推进 serverRev 后保存成功、零冲突
  resetNoteStoreForTest();
  const mem2 = makeMemStorage();
  const be2 = makeStrictBackend({ initial: 'A', timeoutOnce: true });
  configureNoteRuntimeForTest({ storage: mem2.storage, runner: be2.runner, debounceMs: 10_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, 'AB', null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), false);
  assert.match(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].syncError, /超时/u);
  updateNoteMarkdown('topic', TOPIC_KEY, 'ABC', null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true, '超时后先重拉对齐并无缝保存成功');
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].localConflict, null);
  assert.equal(be2.st.md, 'ABC');

  // 远端内容与所发一致即使回包 conflict 也按成功推进
  resetNoteStoreForTest();
  const memSame = makeMemStorage();
  configureNoteRuntimeForTest({
    storage: memSame.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      if (req.payload.action === 'fetch') {
        return { phase: 'done', message: 'ok', data: { action: 'fetch', scope: 'topic', markdown: 'A', meta: { rev: 'rev-a', updated_at: 1, item_count: 1, unsent_count: 1 } } };
      }
      return {
        phase: 'done',
        message: 'conflict',
        data: {
          action: 'save',
          scope: 'topic',
          markdown: 'A-same',
          conflict: { kind: 'local_rev_mismatch', remote_rev: 'rev-same', message: '已更新' },
          meta: { rev: 'rev-same', updated_at: 2, item_count: 1, unsent_count: 1 },
        },
      };
    },
  });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, 'A-same', null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true, '远端内容与所发一致时按成功处理');
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].serverRev, 'rev-same');
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].localConflict, null);

  // 补发回执缺 data（fetch）：首次缺 data 自动重拉恢复；始终缺 data 时不清空正文也不标 saved
  resetNoteStoreForTest();
  const mem3 = makeMemStorage();
  const be3 = makeStrictBackend({ initial: '有内容的笔记', dropDataOn: 'fetch_once' });
  configureNoteRuntimeForTest({ storage: mem3.storage, runner: be3.runner, debounceMs: 10_000 });
  const r3 = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(r3.markdown, '有内容的笔记', 'fetch 首次缺 data 自动重拉恢复正文');
  assert.equal(r3.syncStatus, 'saved');

  resetNoteStoreForTest();
  const mem4 = makeMemStorage();
  const be4 = makeStrictBackend({ initial: '远端有内容', dropDataOn: 'fetch_always' });
  configureNoteRuntimeForTest({ storage: mem4.storage, runner: be4.runner, debounceMs: 10_000 });
  const r4 = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(r4.syncStatus, 'error', '持续缺 data 不得伪装成已保存空笔记');
  assert.equal(r4.loaded, false);
  assert.equal(mem4.map.size, 0, '缺 data 时不得写入空草稿覆盖 IDB');

  // 补发回执缺 data（save）：自动重拉对齐新 serverRev，下一次保存不再撞旧版本冲突
  resetNoteStoreForTest();
  const mem5 = makeMemStorage();
  const be5 = makeStrictBackend({ initial: '- a', dropDataOn: 'save_once' });
  configureNoteRuntimeForTest({ storage: mem5.storage, runner: be5.runner, debounceMs: 10_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, '- a\n- b', null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].serverRev, revOf('- a\n- b'));
  updateNoteMarkdown('topic', TOPIC_KEY, '- a\n- b\n- c', null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true);
  assert.equal(be5.st.md, '- a\n- b\n- c');
  resetNoteStoreForTest();
});

test('IDB 键区分站点和身份 + 切后台/关页同步刷存', async () => {
  resetNoteStoreForTest();
  setNoteDraftScope('https://site-a.example/app/app1', 'user-1');
  const kA1 = noteDraftKeyOf('topic', TOPIC_KEY);
  setNoteDraftScope('https://site-b.example/app/app2', 'user-1');
  const kB1 = noteDraftKeyOf('topic', TOPIC_KEY);
  setNoteDraftScope('https://site-a.example/app/app1', 'user-2');
  const kA2 = noteDraftKeyOf('topic', TOPIC_KEY);
  assert.notEqual(kA1, kB1, '不同站点的 IDB 键必须隔离');
  assert.notEqual(kA1, kA2, '不同登录身份的 IDB 键必须隔离');

  const syncWrites = [];
  const mem = makeMemStorage();
  mem.storage.setSync = (k, v) => syncWrites.push({ k, v });
  const be = makeStrictBackend({ initial: '底稿' });
  configureNoteRuntimeForTest({ storage: mem.storage, runner: be.runner, debounceMs: 60_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, '底稿\n\n关页前刚敲的新批注', null);
  const flushedCount = flushDirtyNotesOnHide(null);
  assert.equal(flushedCount, 1);
  assert.equal(syncWrites.length, 1, '切后台/关页必须触发同步副本落盘');
  assert.equal(syncWrites[0].v.markdown, '底稿\n\n关页前刚敲的新批注');
  await waitMs(20);
  assert.equal(be.st.md, '底稿\n\n关页前刚敲的新批注', '切后台/关页应主动触发挂起草稿的远端保存');
  clearNoteDraftScope();
  assert.equal(Object.keys(useNoteStore.getState().entries).length, 0, '退出登录清理作用域须清空内存笔记');
  resetNoteStoreForTest();
});

test('重要 1、3、4、8、9、10、11、12、13 与 NOTES_FROM：最新正文归档、归档线识别、飞书防重与超时、源码保尾、划词过滤与转义、切话题清空、旧后端校验', async () => {
  // 重要 1：等待回执期间新加的摘录在归档时保留在归档线下方
  const sentRaw = ['> 条目一', '> 条目二'];
  const latestWithNew = '> 条目一\n\n> 条目二\n\n> 发送期间新摘录';
  const archived = applySummaryArchiveToLatest(latestWithNew, sentRaw, 'T9', new Date('2026-12-08T14:46:00+08:00'));
  assert.equal(archived.archivedCount, 2);
  assert.equal(archived.remainingUnsent, 1);
  assert.ok(archived.nextMarkdown.includes('发送期间新摘录'), '等待期间新增内容绝不得被覆盖');
  assert.equal(extractUnsentEntries(archived.nextMarkdown).entries.length, 1);
  assert.match(extractUnsentEntries(archived.nextMarkdown).entries[0].rawMarkdown, /发送期间新摘录/u);

  // 重要 12：普通 --- / *** / ___ 及普通文字都不被误认作归档线；只有带标记的两种写法算归档线
  assert.equal(isArchiveDividerLine('---'), false);
  assert.equal(isArchiveDividerLine('***'), false);
  assert.equal(isArchiveDividerLine('___'), false);
  assert.equal(isArchiveDividerLine('正文里提到上次汇总已发给同事'), false);
  assert.equal(isArchiveDividerLine('--- 上次汇总已发给 T9 · 14:46（2 条） ---'), true);
  assert.equal(isArchiveDividerLine('<!-- archive at=1700000000 -->'), true);
  assert.equal(isArchiveDividerLine('<!-- sent target=T9 -->'), true);
  const withPlainRule = '> 条目一\n\n> 条目二\n\n---\n\n> 条目三';
  assert.equal(extractUnsentEntries(withPlainRule).entries.length, 4, '普通 --- 不得吞掉上方未发条目');

  // 重要 3：飞书点击即置忙（flush 期间 feishuBusy 已为 true，并发双击仅发 1 次 doc_create）+ 超时 >= 95s 且提示去飞书确认
  assert.ok(FEISHU_OP_WAIT_MS >= 95_000, `飞书超时须 >= 95s，当前 ${FEISHU_OP_WAIT_MS}`);
  resetNoteStoreForTest();
  const memF = makeMemStorage();
  const beF = makeStrictBackend({ initial: 'A', latency: 40 });
  configureNoteRuntimeForTest({ storage: memF.storage, runner: beF.runner, debounceMs: 10_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, 'AB', null);
  const c1 = createFeishuNoteDoc('topic', TOPIC_KEY, null, { title: 't' });
  const busyImmediately = useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuBusy;
  const c2 = createFeishuNoteDoc('topic', TOPIC_KEY, null, { title: 't' });
  const [r1, r2] = await Promise.all([c1, c2]);
  assert.equal(busyImmediately, true, '点击飞书按钮后 flush 期间必须已置忙');
  assert.equal(r1.ok, true);
  assert.equal(r2.ok, false, '在途连点第二次必须被防重拦住');
  const creates = beF.st.log.filter((x) => x.action === 'doc_create');
  assert.equal(creates.length, 1);
  assert.ok(creates[0].waitMs >= 95_000);

  // 飞书追加超时提示去飞书确认
  resetNoteStoreForTest();
  const memFt = makeMemStorage();
  const beFt = makeStrictBackend({ initial: 'A', timeoutOnce: true });
  configureNoteRuntimeForTest({ storage: memFt.storage, runner: beFt.runner, debounceMs: 10_000 });
  await fetchNote('topic', TOPIC_KEY, null);
  const syncTimeoutRes = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'append', null);
  assert.equal(syncTimeoutRes.ok, false);
  assert.equal(syncTimeoutRes.timeout, true);
  assert.match(syncTimeoutRes.message, /飞书/u, '飞书操作超时须引导去飞书文档确认');

  // 重要 8：源码模式 preserveTrailing 不吞文末空格和换行
  assert.equal(tidyNoteMarkdown('hello ', { preserveTrailing: true }), 'hello ');
  assert.equal(tidyNoteMarkdown('hello\n', { preserveTrailing: true }), 'hello\n');
  assert.equal(tidyNoteMarkdown('a\n\n\n', { preserveTrailing: true }), 'a\n\n\n');
  updateNoteMarkdown('topic', TOPIC_KEY, 'hello ', null, { preserveTrailing: true });
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].markdown, 'hello ');
  updateNoteMarkdown('topic', TOPIC_KEY, 'hello\n', null, { preserveTrailing: true });
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].markdown, 'hello\n');
  resetNoteStoreForTest();

  // 重要 13：划词原始摘录转义 HTML / Markdown 且在真实 TipTap MarkdownManager 往返中不丢标签不并成一行
  assert.match(escapeExcerptLine('<div>hello</div>'), /&lt;div&gt;hello&lt;\/div&gt;/u);
  const rawRisky = '<img src=x onerror="x=1">\n<div>hello</div>\n1. 不是列表\n# 不是标题\n2*3*4';
  const safeExcerpt = buildExcerptMarkdown({ seq: 3, topicKey: TOPIC_KEY, text: rawRisky, kind: 'selection' });
  const mgr = new MarkdownManager({ extensions: [StarterKit, NoteAnchor, NoteArchive] });
  const parsedDoc = mgr.parse(safeExcerpt);
  const quoteNode = parsedDoc.content.find((n) => n.type === 'blockquote');
  assert.ok(quoteNode);
  const para = quoteNode.content[0];
  assert.equal(para.type, 'paragraph', '转义后整段摘录保持为纯文本段落，不误解析为列表或标题');
  const texts = (para.content ?? []).filter((c) => c.type === 'text').map((c) => c.text);
  const hardBreaks = (para.content ?? []).filter((c) => c.type === 'hardBreak');
  assert.ok(texts.includes('<div>hello</div>'), 'HTML 标签原文必须完整显示不被剥离');
  assert.ok(texts.includes('<img src=x onerror="x=1">'));
  assert.ok(texts.includes('2*3*4'));
  assert.equal(hardBreaks.length, 4, '5 行摘录之间须保留 4 个硬换行，编辑后不并成一行');
  const serialized = tidyNoteMarkdown(tidyMarkdown(mgr.serialize(parsedDoc)));
  assert.ok(serialized.includes('&lt;div&gt;hello&lt;/div&gt;'), '编辑序列化后 HTML 标签仍保持转义不丢失');

  // 重要 9：extractSelectionText 从克隆选区片段中过滤 data-note-ui="1" 按钮文字并保留跨段换行
  const makeFakeEl = (tag, attrs, children) => ({
    nodeType: 1,
    tagName: tag,
    getAttribute: (k) => attrs[k] ?? null,
    childNodes: children,
    remove() { this._removed = true; },
  });
  const makeFakeText = (v) => ({ nodeType: 3, nodeValue: v, childNodes: [] });
  const fakeBtn = makeFakeEl('BUTTON', { 'data-note-ui': '1' }, [makeFakeText('摘录')]);
  const fakeFrag = {
    querySelectorAll: (sel) => (sel === '[data-note-ui="1"]' ? [fakeBtn] : []),
    childNodes: [
      makeFakeEl('P', {}, [makeFakeText('第一段正文'), fakeBtn]),
      makeFakeEl('P', {}, [makeFakeText('第二段正文')]),
    ],
  };
  const extracted = extractSelectionText({
    isCollapsed: false,
    rangeCount: 1,
    getRangeAt: () => ({ cloneContents: () => fakeFrag }),
    toString: () => '第一段正文摘录第二段正文',
  });
  assert.equal(extracted, '第一段正文\n第二段正文', '跨段选区提取必须剔除 data-note-ui 按钮文字并保留换行');

  // NOTES_FROM 旧后端契约校验
  assert.equal(NOTES_FROM, 82);
  assert.equal(isNotesSupported(81, ['say']), false);
  assert.equal(isNotesSupported(81, ['say', 'note_op']), false);
  assert.equal(isNotesSupported(undefined, ['say']), false);
  assert.equal(isNotesSupported(undefined, undefined), false);
  assert.equal(isNotesSupported(82, ['say']), false);
  assert.equal(isNotesSupported(82, ['say', 'note_op']), true);
  assert.equal(isNotesSupported(83, undefined), true);

  // 源码守卫：覆盖文案照实写、超时提示已提交待确认、未载入编辑器只读、Md 按钮文字离 DOM 流、切话题清空信号
  const feishuMenuSrc = readCv('NoteFeishuMenu.tsx');
  assert.doesNotMatch(feishuMenuSrc, /仍要覆盖（已自动备份）/u, '飞书覆盖按钮禁止出现不实的“已自动备份”文案');
  assert.match(feishuMenuSrc, /仍要覆盖飞书文档/u);
  const noteBodySrc = readCv('NoteBody.tsx');
  assert.match(noteBodySrc, /已提交待确认/u, '汇总发送超时须提示已提交待确认');
  assert.match(noteBodySrc, /applySummaryArchiveToLatest/u, '汇总发送回执后须对最新正文插归档线');
  assert.match(noteBodySrc, /!entry\.loaded/u, '未载入前编辑器须置只读');
  const mdSrc = readCv('Md.tsx');
  assert.match(mdSrc, /data-label="摘录"/u, '段落/标题摘录按钮文案须脱离正文文本流');
  assert.match(mdSrc, /said\s*\?\s*<NoteExcerptCtx\.Provider value=\{null\}>/u, '用户蓝色气泡 <Md said> 必须置空 NoteExcerptCtx 不渲染摘录按钮');
  const noteRailSrc = readCv('NoteRail.tsx');
  assert.match(noteRailSrc, /aria-valuemax=\{layout\.maxWidth\}/u, 'NoteRail 拖拽分割线须暴露动态上限');
  assert.match(noteRailSrc, /onDoubleClick=/u, 'NoteRail 拖拽分割线支持双击恢复默认宽度');
  const topicPageSrc = readCv('TopicPage.tsx');
  assert.match(topicPageSrc, /isNotesSupported\(/u, 'TopicPage 须按 NOTES_FROM 校验旧后端');
  assert.match(topicPageSrc, /setComposerAppendSignal\(null\)/u, '切话题时须清空填入输入框信号');
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /composerAppendSignal\.topicKey !== topicKey/u, 'Conversation 须校验填入信号所属 topicKey');
});

test('旁栏笔记飞书三项契约：overwrite_force 透传 confirm_token（缺省省略兼容旧后端）、feishu.diverged 分叉警示与 meta.encoding_error 修复流程', async () => {
  // 1. confirm_token 透传（新后端）与缺省省略（旧后端兼容），以及本地保存失败时保留令牌不丢失
  resetNoteStoreForTest();
  const mem = makeMemStorage();
  const dispatched = [];
  let failSaveOnce = false;
  let forceShouldFail = false;

  configureNoteRuntimeForTest({
    storage: mem.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      const p = req.payload;
      dispatched.push(p);
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '> 已同步条目一\n\n新改写的内容',
            feishu_ready: true,
            meta: {
              rev: 'rev-div-1',
              updated_at: 100,
              item_count: 2,
              unsent_count: 2,
              feishu: {
                doc_token: 'DocTokenDiv123',
                doc_url: 'https://example.feishu.cn/docx/DocTokenDiv123',
                doc_type: 'docx',
                doc_title: '分叉测试文档',
                last_revision_id: 4,
                synced_at: 90,
                diverged: true,
              },
            },
          },
        };
      }
      if (p.action === 'save') {
        if (failSaveOnce) {
          failSaveOnce = false;
          return { phase: 'failed', message: '网络暂时断开' };
        }
        return {
          phase: 'done',
          message: '已保存',
          data: {
            action: 'save',
            scope: 'topic',
            meta: {
              rev: 'rev-div-2',
              updated_at: 101,
              item_count: 2,
              unsent_count: 2,
              feishu: {
                doc_token: 'DocTokenDiv123',
                doc_url: 'https://example.feishu.cn/docx/DocTokenDiv123',
                doc_type: 'docx',
                doc_title: '分叉测试文档',
                last_revision_id: 4,
                synced_at: 90,
                diverged: true,
              },
            },
          },
        };
      }
      if (p.action === 'doc_sync' && p.sync_mode === 'overwrite_check') {
        return {
          phase: 'done',
          message: '检测到远端存在未解决评论',
          data: {
            action: 'doc_sync',
            scope: 'topic',
            conflict: {
              kind: 'feishu_has_comments_or_rich',
              remote_rev: 7,
              comment_count: 1,
              message: '远端有 1 条未解决评论，请确认是否覆盖',
              confirm_token: 'tok-once-9f8e7d6c5b4a',
            },
          },
        };
      }
      if (p.action === 'doc_sync' && p.sync_mode === 'overwrite_force') {
        if (forceShouldFail) {
          forceShouldFail = false;
          return { phase: 'failed', message: '确认令牌已过期，请重新发起覆盖校验' };
        }
        return {
          phase: 'done',
          message: '已全量覆盖同步到飞书文档',
          data: {
            action: 'doc_sync',
            scope: 'topic',
            meta: {
              rev: 'rev-div-2',
              updated_at: 105,
              item_count: 2,
              unsent_count: 2,
              feishu: {
                doc_token: 'DocTokenDiv123',
                doc_url: 'https://example.feishu.cn/docx/DocTokenDiv123',
                doc_type: 'docx',
                doc_title: '分叉测试文档',
                last_revision_id: 8,
                synced_at: 105,
              },
            },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });

  const fetched = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(fetched.meta?.feishu?.diverged, true, 'fetchNote 须保留 feishu.diverged 状态');

  const checkRes = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_check', null);
  assert.equal(checkRes.ok, false);
  assert.equal(checkRes.conflict?.confirm_token, 'tok-once-9f8e7d6c5b4a');

  // 若强制覆盖前本地保存失败，未发送 doc_sync，feishuConflict 及其 confirm_token 须原样保留
  updateNoteMarkdown('topic', TOPIC_KEY, '> 已同步条目一\n\n覆盖前临时补一句', null);
  failSaveOnce = true;
  const saveFailRes = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_force', null);
  assert.equal(saveFailRes.ok, false);
  assert.equal(
    useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuConflict?.confirm_token,
    'tok-once-9f8e7d6c5b4a',
    '本地保存失败未发覆盖请求时不得丢失 confirm_token',
  );

  // 再次点强制覆盖：本地保存成功后透传 confirm_token，覆盖成功后清除分叉态与冲突
  const forceOk = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_force', null);
  assert.equal(forceOk.ok, true);
  const forceCalls = dispatched.filter((p) => p.action === 'doc_sync' && p.sync_mode === 'overwrite_force');
  assert.equal(forceCalls.length, 1);
  assert.equal(forceCalls[0].confirm_token, 'tok-once-9f8e7d6c5b4a', 'overwrite_force 必须透传 conflict.confirm_token');
  const afterForce = useNoteStore.getState().entries[`topic:${TOPIC_KEY}`];
  assert.equal(afterForce.feishuConflict, null);
  assert.equal(afterForce.meta?.feishu?.diverged, undefined, '全量覆盖成功后应清除分叉状态');

  // 若 overwrite_force 后端返回失败（如令牌过期），须清除旧 feishuConflict 并保留错误文案，引导用户重新校验
  await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_check', null);
  forceShouldFail = true;
  const expiredRes = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_force', null);
  assert.equal(expiredRes.ok, false);
  assert.equal(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuConflict, null);
  assert.match(useNoteStore.getState().entries[`topic:${TOPIC_KEY}`].feishuError, /过期/u);

  // 2. 兼容旧后端：conflict 无 confirm_token 时 payload 中完全省略 confirm_token 键
  resetNoteStoreForTest();
  const legacyDispatched = [];
  configureNoteRuntimeForTest({
    storage: makeMemStorage().storage,
    debounceMs: 10_000,
    runner: async (req) => {
      legacyDispatched.push(req.payload);
      if (req.payload.action === 'fetch') {
        return { phase: 'done', message: 'ok', data: { action: 'fetch', scope: 'topic', markdown: '旧笔记', feishu_ready: true } };
      }
      if (req.payload.action === 'doc_sync' && req.payload.sync_mode === 'overwrite_check') {
        return {
          phase: 'done',
          message: '远端版本已变化',
          data: {
            action: 'doc_sync',
            scope: 'topic',
            conflict: { kind: 'feishu_rev_changed', remote_rev: 9, message: '远端版本已变化' },
          },
        };
      }
      return { phase: 'done', message: '已覆盖', data: { action: 'doc_sync', scope: 'topic' } };
    },
  });
  await fetchNote('topic', TOPIC_KEY, null);
  await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_check', null);
  const legacyForce = await syncFeishuNoteDoc('topic', TOPIC_KEY, 'overwrite_force', null);
  assert.equal(legacyForce.ok, true);
  const legacyForcePayload = legacyDispatched.find((p) => p.action === 'doc_sync' && p.sync_mode === 'overwrite_force');
  assert.ok(legacyForcePayload);
  assert.equal('confirm_token' in legacyForcePayload, false, '旧后端无 confirm_token 时必须省略该键保持向后兼容');

  // 3. meta.encoding_error：非 force 保存被拦截防止无备份覆盖，force=true 修复后即使正文为空也清除 encoding_error
  resetNoteStoreForTest();
  const encDispatched = [];
  configureNoteRuntimeForTest({
    storage: makeMemStorage().storage,
    debounceMs: 10_000,
    runner: async (req) => {
      encDispatched.push(req.payload);
      if (req.payload.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '',
            feishu_ready: true,
            meta: { rev: 'badenc1234567890', updated_at: 200, item_count: 0, unsent_count: 0, encoding_error: true },
          },
        };
      }
      if (req.payload.action === 'save') {
        return { phase: 'done', message: '已备份原文件并重置', data: { action: 'save', scope: 'topic' } };
      }
      return { phase: 'done', message: 'ok' };
    },
  });
  const encEntry = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(encEntry.meta?.encoding_error, true);
  const blockedSave = await flushNoteSave('topic', TOPIC_KEY, null);
  assert.equal(blockedSave, false, '编码异常状态下普通非 force 保存不得直接覆盖原文件');
  assert.equal(encDispatched.filter((p) => p.action === 'save').length, 0);

  const repaired = await flushNoteSave('topic', TOPIC_KEY, null, { force: true });
  assert.equal(repaired, true, 'force=true 应触发后端备份原字节并修复为 UTF-8');
  const repairSave = encDispatched.find((p) => p.action === 'save');
  assert.equal(repairSave?.force, true);
  assert.equal(repairSave?.base_rev, 'badenc1234567890');
  const afterRepair = useNoteStore.getState().entries[`topic:${TOPIC_KEY}`];
  assert.equal(afterRepair.meta?.encoding_error, undefined, '修复重置成功后即使正文为空也必须清除旧 encoding_error 标记');
  assert.equal(afterRepair.syncStatus, 'saved');
  resetNoteStoreForTest();

  // 4. 组件源码与文案守卫：分叉警示胶囊、禁用安全追加、真实备份说明与非 UTF-8 编码提示
  const feishuMenuSrc = readCv('NoteFeishuMenu.tsx');
  assert.match(feishuMenuSrc, /飞书 · 已分叉/u, '分叉态胶囊须显示「飞书 · 已分叉」');
  assert.match(feishuMenuSrc, /data-testid="note-feishu-diverged"/u, '分叉态面板须渲染分叉提示区');
  assert.match(feishuMenuSrc, /conflict \|\| diverged\s*\?\s*'warn'/u, '分叉态胶囊须切为 warn 警示色');
  assert.match(feishuMenuSrc, /备份飞书远端正文快照与本地笔记，但飞书文档原有的评论与富媒体块不会保留/u, '覆盖说明须如实告知后端已备份远端正文与本地笔记，仅评论与富块不保留');
  assert.match(feishuMenuSrc, /syncFeishuNoteDoc\(scope,\s*targetKey,\s*'overwrite_force',\s*qc,\s*undefined,\s*conflict\?\.confirm_token\)/u, 'NoteFeishuMenu 须向 overwrite_force 透传 conflict?.confirm_token');

  const noteBodySrc = readCv('NoteBody.tsx');
  assert.match(noteBodySrc, /entry\.meta\?\.encoding_error/u, 'NoteBody 须识别 meta.encoding_error');
  assert.match(noteBodySrc, /data-testid="note-encoding-error"/u, 'NoteBody 须渲染非 UTF-8 编码修复提示');
  assert.match(noteBodySrc, /data-testid="note-encoding-reload"/u, 'NoteBody 须提供重新加载按钮');
  assert.match(noteBodySrc, /data-testid="note-encoding-repair"/u, 'NoteBody 须提供备份原文件并重置按钮');
  assert.match(noteBodySrc, /encodingError/u);
});

test('终审回归（重要 8、10）：TipTap 载入→序列化→再载入三轮零漂移 + 部分勾选原位留档不重排 + RTT 二次序列化兜底识别', () => {
  // 1. 重要 8：真实 NoteRichStarterKit 往返不动点，覆盖 _ & < > HTML 属性 URL、行首 1./#/-/+/---/=== 与嵌套 >
  const mgr = new MarkdownManager({
    extensions: [NoteRichStarterKit, TaskList, TaskItem.configure({ nested: true }), NoteAnchor, NoteSentMark, NoteArchive],
  });
  const riskySamples = [
    'snake_case_name & A < B > C',
    '_leading_ and trailing_ and foo_bar_123',
    '<div>hello</div>\n<img src=x onerror="x=1">\n<a href="https://example.com/a">link</a>',
    '1. 不是有序列表\n2) 也不是列表\n# 不是标题\n## 不是二级标题\n- 不是无序列表\n+ 也不是列表\n---\n===',
    '> 嵌套引用\n  > 缩进嵌套\n>abc 紧贴引用',
    '2*3*4 **bold** ~~strike~~ `inline_code` [link](https://example.com) C:\\path\\file',
    '字面实体 &lt; &amp; &gt; 与第一段\n\n第二段',
  ];
  for (const text of riskySamples) {
    const initial = buildExcerptMarkdown({ seq: 5, topicKey: TOPIC_KEY, text, kind: 'selection' });
    const pass1 = tidyNoteMarkdown(tidyMarkdown(mgr.serialize(mgr.parse(initial))));
    const pass2 = tidyNoteMarkdown(tidyMarkdown(mgr.serialize(mgr.parse(pass1))));
    const pass3 = tidyNoteMarkdown(tidyMarkdown(mgr.serialize(mgr.parse(pass2))));
    assert.equal(pass1, initial, `首轮 TipTap 往返不得改写摘录：${text}`);
    assert.equal(pass2, pass1, `二轮 TipTap 往返不得漂移：${text}`);
    assert.equal(pass3, pass2, `三轮 TipTap 往返不得漂移：${text}`);
  }

  // 2. 重要 10：部分跳跃勾选不重排条目顺序，NoteSentMark 往返无损，补发剩余条目后自动收敛为统一归档分隔线
  const e0 = buildExcerptMarkdown({ seq: 1, topicKey: TOPIC_KEY, text: '条目零_先发', kind: 'selection' });
  const e1 = buildExcerptMarkdown({ seq: 2, topicKey: TOPIC_KEY, text: '条目一_暂留', kind: 'selection' });
  const e2 = '针对条目一补写的精读批注';
  const note3 = appendNoteBlock(appendNoteBlock(e0, e1), e2);

  // 只勾选第 3 条（条目零、条目一不勾）：顺序必须保持 [e0, e1, e2]，仅在 e2 前打原位 covey-sent 标记
  const entries0 = extractUnsentEntries(note3).entries;
  const onlyLast = applySummaryArchive(note3, 'T20', new Set([entries0[2].id]), new Date('2026-12-08T16:10:00+08:00'));
  assert.equal(onlyLast.sentCount, 1);
  assert.equal(onlyLast.remainingUnsent, 2);
  assert.ok(onlyLast.nextMarkdown.indexOf('条目零_先发') < onlyLast.nextMarkdown.indexOf('条目一_暂留'));
  assert.ok(onlyLast.nextMarkdown.indexOf('条目一_暂留') < onlyLast.nextMarkdown.indexOf('针对条目一补写的精读批注'));
  assert.ok(onlyLast.nextMarkdown.includes('<!-- covey-sent '), '跳过前序未勾条目时应原位打 covey-sent 标记而非挪动条目');
  assert.deepEqual(scanNoteBlocks(onlyLast.nextMarkdown), { itemCount: 3, unsentCount: 2 });
  const sentMarkLine = onlyLast.nextMarkdown.split('\n').find((l) => l.startsWith('<!-- covey-sent '));
  assert.deepEqual(parseSentMarker(sentMarkLine ?? ''), { target: 'T20', time: '16:10' });

  // 经过 TipTap 完整往返后 covey-sent 标记与条目顺序 100% 保持
  const rtPartial = tidyNoteMarkdown(tidyMarkdown(mgr.serialize(mgr.parse(onlyLast.nextMarkdown))));
  assert.equal(rtPartial, onlyLast.nextMarkdown, '含 NoteSentMark 的笔记经过 TipTap 往返不得漂移');

  // 后续把剩下的 [e0, e1] 发完后，3 条全部连续已发，冗余 covey-sent 标记收敛到统一归档分隔线之上
  const afterAll = applySummaryArchive(rtPartial, 'T20', undefined, new Date('2026-12-08T16:20:00+08:00'));
  assert.equal(afterAll.sentCount, 2);
  assert.equal(afterAll.remainingUnsent, 0);
  assert.equal(afterAll.nextMarkdown.includes('<!-- covey-sent '), false, '连续已发收敛到归档分隔线后须清理冗余原位标记');
  assert.ok(afterAll.nextMarkdown.indexOf('条目零_先发') < afterAll.nextMarkdown.indexOf('条目一_暂留'));
  assert.ok(afterAll.nextMarkdown.indexOf('条目一_暂留') < afterAll.nextMarkdown.indexOf('针对条目一补写的精读批注'));

  // 3. 发送 RTT 期间若旧格式摘录被编辑器二次序列化（如 foo\_bar -> foo_bar），applySummaryArchiveToLatest 仍能兜底识别归档
  const oldEscaped = '<!-- anchor seq=1 label=%E6%91%98%E5%BD%95 -->\n> foo\\_bar &amp; baz';
  const latestNormalized = '<!-- anchor seq=1 label=%E6%91%98%E5%BD%95 -->\n> foo_bar & baz\n\n> 发送期间新增一条';
  const archivedLatest = applySummaryArchiveToLatest(latestNormalized, [oldEscaped], 'T20', new Date('2026-12-08T16:25:00+08:00'));
  assert.equal(archivedLatest.archivedCount, 1, '编辑器二次序列化后的旧摘录须经语义归一化兜底识别并归档');
  assert.equal(archivedLatest.remainingUnsent, 1);
  assert.match(extractUnsentEntries(archivedLatest.nextMarkdown).entries[0].rawMarkdown, /发送期间新增一条/u);
});

test('终审回归（重要 11、12、13 前端、14）：拉取失败持久化排队摘录、识别在途/超时保存不弹假冲突、编码异常不锁死按钮、源码切富文本必重灌', async () => {
  // 1. 重要 11：首次摘录遇 fetchNote 失败，排队摘录持久化到存储，模拟刷新后再次 fetchNote 自动顺序合入且不弹假冲突
  resetNoteStoreForTest();
  const mem11 = makeMemStorage();
  const sync11 = [];
  mem11.storage.setSync = (k, v) => {
    sync11.push({ k, v });
    mem11.map.set(k, structuredClone(v));
  };
  let failFetch = true;
  const savedMds = [];
  configureNoteRuntimeForTest({
    storage: mem11.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      if (req.payload.action === 'fetch') {
        if (failFetch) return { phase: 'failed', message: '网络暂时断开' };
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '> 远端原有第一条',
            meta: { rev: 'rev-remote-1', updated_at: 10, item_count: 1, unsent_count: 1 },
          },
        };
      }
      if (req.payload.action === 'save') {
        savedMds.push(req.payload.markdown);
        return {
          phase: 'done',
          message: '已保存',
          data: {
            action: 'save',
            scope: 'topic',
            meta: { rev: 'rev-remote-2', updated_at: 20, item_count: 2, unsent_count: 2 },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });

  appendExcerptToNote('topic', TOPIC_KEY, '> 离线期间点的摘录', null, { paneId: 'p1' });
  await waitMs(25);
  const failedState = selectNoteEntry(useNoteStore.getState(), 'topic', TOPIC_KEY);
  assert.equal(failedState.loaded, false);
  assert.equal(failedState.syncStatus, 'error');
  assert.ok(failedState.markdown.includes('离线期间点的摘录'), '拉取失败后界面应展示已暂存的摘录预览');
  assert.equal(pendingExcerptCountOf('topic', TOPIC_KEY), 1);
  assert.ok(sync11.some((x) => x.v.pendingExcerpts?.some((p) => p.excerpt === '> 离线期间点的摘录')), '排队摘录必须同步持久化到本机存储');
  const persistedRecord = [...mem11.map.values()][0];
  assert.equal(persistedRecord.dirty, false, '原无本地脏稿时不得把草稿伪标 dirty，防止重连触发假冲突');

  // 模拟页面刷新（清内存但保留同一份持久化存储），网络恢复后重新拉取自动把暂存摘录合入远端正文
  resetNoteStoreForTest();
  failFetch = false;
  configureNoteRuntimeForTest({
    storage: mem11.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      if (req.payload.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '> 远端原有第一条',
            meta: { rev: 'rev-remote-1', updated_at: 10, item_count: 1, unsent_count: 1 },
          },
        };
      }
      if (req.payload.action === 'save') {
        savedMds.push(req.payload.markdown);
        return {
          phase: 'done',
          message: '已保存',
          data: {
            action: 'save',
            scope: 'topic',
            meta: { rev: 'rev-remote-2', updated_at: 20, item_count: 2, unsent_count: 2 },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });
  const recovered = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(recovered.loaded, true);
  assert.equal(recovered.localConflict, null, '恢复暂存摘录合入远端权威正文时绝不误弹本地冲突');
  assert.equal(recovered.markdown, '> 远端原有第一条\n\n> 离线期间点的摘录');
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true);
  assert.equal(savedMds[0], '> 远端原有第一条\n\n> 离线期间点的摘录');

  // 2. 重要 12：在途 save 尚未回执但远端已落盘期间触发 fetchNote，用户本地又继续改了新字 → 认出是自己刚发的保存，推进 serverRev 不弹假冲突
  resetNoteStoreForTest();
  const mem12 = makeMemStorage();
  let releaseSave;
  let remoteDoc = '初始';
  let remoteRev = 'rev-0';
  configureNoteRuntimeForTest({
    storage: mem12.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      const p = req.payload;
      if (p.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: remoteDoc,
            meta: { rev: remoteRev, updated_at: 10, item_count: 1, unsent_count: 1 },
          },
        };
      }
      if (p.action === 'save') {
        // 服务端已写入新版本，但回执尚在网络途中
        remoteDoc = p.markdown;
        remoteRev = 'rev-1';
        await new Promise((r) => { releaseSave = r; });
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'save',
            scope: 'topic',
            meta: { rev: remoteRev, updated_at: 20, item_count: 1, unsent_count: 1 },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });
  await fetchNote('topic', TOPIC_KEY, null);
  updateNoteMarkdown('topic', TOPIC_KEY, '初始\n\n第一次编辑', null);
  const savePromise = flushNoteSave('topic', TOPIC_KEY, null);
  await waitMs(10);
  // 保存仍在途时用户继续敲字，同时触发了 fetchNote（读到远端已是“第一次编辑” rev-1）
  updateNoteMarkdown('topic', TOPIC_KEY, '初始\n\n第一次编辑\n\n继续敲字', null);
  const midFetch = await fetchNote('topic', TOPIC_KEY, null, { force: true });
  assert.equal(midFetch.localConflict, null, 'fetchNote 必须认出远端正是本机在途保存的内容，绝不弹假冲突');
  assert.equal(midFetch.serverRev, 'rev-1', '认出自己刚落盘的在途保存后应推进 serverRev 基线');
  assert.equal(midFetch.markdown, '初始\n\n第一次编辑\n\n继续敲字', '本地继续敲的新字必须完整保留');
  releaseSave?.();
  await savePromise;

  // 3. 重要 13（前端）：meta.encoding_error 时不进入 saving 锁死，摘录/编辑均被安全拦截，按钮禁用条件解绑 syncStatus === 'saving'
  resetNoteStoreForTest();
  const mem13 = makeMemStorage();
  const encDraftKey = noteDraftKeyOf('topic', TOPIC_KEY);
  await mem13.storage.set(encDraftKey, { markdown: '旧草稿', baseRev: 'badenc-rev', updatedAt: Date.now(), dirty: true });
  configureNoteRuntimeForTest({
    storage: mem13.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      if (req.payload.action === 'fetch') {
        return {
          phase: 'done',
          message: 'ok',
          data: {
            action: 'fetch',
            scope: 'topic',
            markdown: '',
            meta: { rev: 'badenc-rev', updated_at: 10, item_count: 0, unsent_count: 0, encoding_error: true },
          },
        };
      }
      return { phase: 'done', message: 'ok' };
    },
  });
  const encWithDraft = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(encWithDraft.meta?.encoding_error, true);
  assert.notEqual(encWithDraft.syncStatus, 'saving', '编码异常即使带着旧草稿也不得自动进入 saving 态');
  const blockedAppend = appendExcerptToNote('topic', TOPIC_KEY, '> 编码异常期间摘录', null);
  assert.equal(blockedAppend.markdown, '旧草稿', '编码异常状态下摘录不得追加正文');
  assert.notEqual(blockedAppend.syncStatus, 'saving');
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), false);
  assert.notEqual(selectNoteEntry(useNoteStore.getState(), 'topic', TOPIC_KEY).syncStatus, 'saving');

  const noteBodySrc = readCv('NoteBody.tsx');
  assert.doesNotMatch(noteBodySrc, /disabled=\{entry\.loading \|\| entry\.syncStatus === 'saving'\}/u, '编码修复与重载按钮不得再受 syncStatus === saving 锁死');
  const notesCss = readCv('notes.css');
  assert.match(notesCss, /\.cv:not\(\.m\)\.has-plat-badge\s+\.nr-rail\s+\.nr-foot\s*\{[^}]*padding-bottom:\s*52px/u, '桌面托管态笔记底栏须避让右下角妙搭水印');
  const topicPageSrc = readCv('TopicPage.tsx');
  assert.match(topicPageSrc, /摘录已暂存本机/u, 'TopicPage 拉取失败时须据实提示暂存本机而非误报已记入');

  // 4. 重要 14：源码模式切回富文本必须同步最新内容进 TipTap，且点进点出不无端触发序列化
  assert.equal(
    shouldSyncRichEditor({
      value: '源码模式下改过的新正文',
      externalRev: 1,
      editorSyncedMd: '切进源码前的旧正文',
      lastExtRev: 1,
      returningFromSource: true,
    }),
    true,
    '源码模式编辑后切回富文本（即使 externalRev 没变）必须强制重灌 TipTap',
  );
  assert.equal(
    shouldSyncRichEditor({
      value: '相同内容',
      externalRev: 2,
      editorSyncedMd: '相同内容',
      lastExtRev: 2,
      returningFromSource: false,
    }),
    false,
  );
  const editorSrc = readCv('NoteEditor.tsx');
  assert.match(editorSrc, /const editorSyncedMd = useRef<string>\(value\)/u, 'NoteEditor 须用独立 editorSyncedMd 区分源码草稿与富文本实例内容');
  assert.match(editorSrc, /if \(timer\.current \|\| dirtyEdRef\.current\)\s*\{\s*serializeNow\(edRef\.current\);/u, '富文本失焦仅在有未序列化改动时才序列化，点进点出不改写笔记');
  resetNoteStoreForTest();
});

// NoteEditor 同款的笔记扩展（RichText.tsx 里的中文强调补丁、表格和输入规则不影响链接，单测里换成原版 Markdown 扩展）
const noteEditorExts = () => [
  NoteRichStarterKit.configure(NOTE_STARTER_OPTIONS),
  TaskList,
  TaskItem.configure({ nested: true }),
  NoteAnchor,
  NoteSentMark,
  NoteArchive,
  Markdown.configure({ indentation: { style: 'space', size: 2 } }),
];
// 按 NoteEditor 挂载 Markdown 正文，再按 serializeNow 的管线写回
const editorRoundTrip = (md) => {
  const ed = new Editor({ element: null, extensions: noteEditorExts(), content: md, contentType: 'markdown' });
  const out = ed.isEmpty ? '' : tidyNoteMarkdown(tidyMarkdown(ed.getMarkdown()));
  ed.destroy();
  return out;
};
const backslashes = (s) => (s.match(/\\/gu) ?? []).length;

test('裸链接经编辑器反复载入再序列化，反斜杠不再越滚越多：摘录原样不动，手写源码一轮后稳定', () => {
  const excerptTexts = [
    '见 https://en.wikipedia.org/wiki/Python_(programming_language) 一节',
    '主页 https://example.com/~alice/notes',
    'https://docs.python.org/3/reference/datamodel.html#object.__init__',
    'https://example.com/foo_ 后面',
    'https://example.com/?q[0]=1',
    'www.example.com/~bob',
    'https://example.com/a*b 与 https://e.com/a\\b',
    '链接 https://example.com/a_b?x=1&y=2_(z) 结尾',
    'mail first_last_@example.com',
  ];
  for (const text of excerptTexts) {
    const r0 = tidyNoteMarkdown(buildExcerptMarkdown({ seq: 5, topicKey: TOPIC_KEY, text, kind: 'selection' }));
    const r1 = editorRoundTrip(r0);
    const r2 = editorRoundTrip(r1);
    const r3 = editorRoundTrip(r2);
    assert.equal(r1, r0, `摘录里的裸链接载入一次就被改写：${text}`);
    assert.equal(r2, r1, `摘录里的裸链接第二轮漂移：${text}`);
    assert.equal(r3, r2, `摘录里的裸链接第三轮漂移：${text}`);
  }
  const sources = [
    '见 https://en.wikipedia.org/wiki/Python_(programming_language) 一节',
    '主页 https://example.com/~alice/notes',
    '链接 https://example.com/a_b?x=1&y=2_(z) 结尾',
    'https://e.com/a\\\\b 两个反斜杠是转义过的一个',
    '[维基](https://en.wikipedia.org/wiki/Python_(programming_language))',
  ];
  for (const md of sources) {
    const r1 = editorRoundTrip(md);
    const r2 = editorRoundTrip(r1);
    const r3 = editorRoundTrip(r2);
    assert.equal(r2, r1, `手写裸链接第二轮漂移：${md}`);
    assert.equal(r3, r2, `手写裸链接第三轮漂移：${md}`);
    assert.ok(backslashes(r1) <= backslashes(md) + 2, `手写裸链接首轮只该补一处转义：${md} → ${r1}`);
  }
  // 改前已经多出反斜杠的笔记不再继续翻倍
  const polluted = '> 见 https://en.wikipedia.org/wiki/Python\\\\\\_(programming_language) 一节';
  assert.equal(editorRoundTrip(polluted), polluted);
});

test('笔记编辑器只是聚焦或切换可编辑时发的更新不改文档，NoteEditor 据此不整篇序列化', () => {
  const value = tidyNoteMarkdown(`我的批注\n\n${buildExcerptMarkdown({ seq: 3, topicKey: TOPIC_KEY, text: '普通一句摘录', kind: 'selection' })}`);
  const changed = [];
  const ed = new Editor({
    element: null,
    extensions: noteEditorExts(),
    content: value,
    contentType: 'markdown',
    onUpdate: ({ transaction }) => { changed.push(transaction.docChanged); },
  });
  // 拉取完成后只读切可编辑：TipTap 照样发一次 update
  ed.setEditable(false);
  ed.setEditable(true);
  // 文末是引用块时只聚焦：补空段落的插件追加一笔改文档的事务，触发 update，但用户这一笔没改文档
  ed.view.dispatch(ed.state.tr.setMeta('focus', { event: {} }).setMeta('addToHistory', false));
  assert.ok(changed.length >= 2, `预期聚焦与切换可编辑都会发 update，实际 ${changed.length} 次`);
  assert.ok(changed.every((c) => c === false), `这些 update 的事务都不该改文档：${JSON.stringify(changed)}`);
  ed.view.dispatch(ed.state.tr.insertText('新', 1));
  assert.equal(changed.at(-1), true, '真打字的 update 事务要改文档');
  ed.destroy();
  const editorSrc = readCv('NoteEditor.tsx');
  assert.match(
    editorSrc,
    /onUpdate: \(\{ transaction \}[^)]*\) => \{\s*if \(cb\.current\.readOnly \|\| !transaction\.docChanged\) return;/u,
    'NoteEditor 的 onUpdate 要跳过没改文档的事务',
  );
});

function failingThenOkRunner(state, saved, remote = '> 远端原有第一条') {
  return async (req) => {
    if (req.payload.action === 'fetch') {
      if (!state.fetchOk) return { phase: 'failed', message: '网络暂时断开' };
      return {
        phase: 'done',
        message: 'ok',
        data: { action: 'fetch', scope: 'topic', markdown: remote, meta: { rev: 'rev-1', updated_at: 10, item_count: 1, unsent_count: 1 } },
      };
    }
    if (req.payload.action === 'save') {
      saved.push(req.payload.markdown);
      return {
        phase: 'done',
        message: '已保存',
        data: { action: 'save', scope: 'topic', meta: { rev: `rev-${saved.length + 1}`, updated_at: 20, item_count: 2, unsent_count: 2 } },
      };
    }
    return { phase: 'done', message: 'ok' };
  };
}

test('暂存摘录：首次拉取失败后在同一页点重试加载只合入一份；关页写回原草稿而不是拼了摘录的预览', async () => {
  // 1. 同一页面：失败、再失败、点重试加载成功
  resetNoteStoreForTest();
  const mem = makeMemStorage();
  mem.storage.setSync = (k, v) => { mem.map.set(k, structuredClone(v)); };
  const net = { fetchOk: false };
  const saved = [];
  configureNoteRuntimeForTest({ storage: mem.storage, debounceMs: 10_000, runner: failingThenOkRunner(net, saved) });
  appendExcerptToNote('topic', TOPIC_KEY, '> 断网时点的摘录', null, { paneId: 'p1' });
  await waitMs(25);
  await fetchNote('topic', TOPIC_KEY, null, { force: true });
  assert.equal(pendingExcerptCountOf('topic', TOPIC_KEY), 1, '失败两次后内存里仍只排着一条');
  net.fetchOk = true;
  const retried = await fetchNote('topic', TOPIC_KEY, null, { force: true });
  assert.equal(retried.markdown, '> 远端原有第一条\n\n> 断网时点的摘录');
  assert.equal(pendingExcerptCountOf('topic', TOPIC_KEY), 0);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), true);
  assert.deepEqual(saved, ['> 远端原有第一条\n\n> 断网时点的摘录']);
  const draftKey = noteDraftKeyOf('topic', TOPIC_KEY);
  assert.equal(mem.map.get(draftKey).pendingExcerpts, undefined, '合入后本机不再留暂存摘录');

  // 2. 本机有没同步的草稿时拉取失败，再切后台或关页：写回的是原草稿，刷新后摘录只合入一次
  resetNoteStoreForTest();
  const mem2 = makeMemStorage();
  mem2.storage.setSync = (k, v) => { mem2.map.set(k, structuredClone(v)); };
  const net2 = { fetchOk: false };
  const saved2 = [];
  configureNoteRuntimeForTest({ storage: mem2.storage, debounceMs: 10_000, runner: failingThenOkRunner(net2, saved2) });
  const draftKey2 = noteDraftKeyOf('topic', TOPIC_KEY);
  mem2.map.set(draftKey2, { markdown: '> 远端原有第一条\n\n本机没同步的批注', baseRev: 'rev-1', updatedAt: 1, dirty: true });
  appendExcerptToNote('topic', TOPIC_KEY, '> 断网时点的摘录', null, { paneId: 'p1' });
  await waitMs(25);
  const preview = selectNoteEntry(useNoteStore.getState(), 'topic', TOPIC_KEY);
  assert.equal(preview.loaded, false);
  assert.equal(preview.markdown, '> 远端原有第一条\n\n本机没同步的批注\n\n> 断网时点的摘录', '拉取失败时界面预览带上暂存摘录');
  flushDirtyNotesOnHide(null);
  const onHide = mem2.map.get(draftKey2);
  assert.equal(onHide.markdown, '> 远端原有第一条\n\n本机没同步的批注', '关页写回的是原草稿，不是拼了摘录的预览');
  assert.equal(onHide.dirty, true);
  assert.equal(onHide.baseRev, 'rev-1');
  assert.equal(onHide.pendingExcerpts.length, 1);

  resetNoteStoreForTest();
  net2.fetchOk = true;
  configureNoteRuntimeForTest({ storage: mem2.storage, debounceMs: 10_000, runner: failingThenOkRunner(net2, saved2) });
  const reopened = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(reopened.markdown, '> 远端原有第一条\n\n本机没同步的批注\n\n> 断网时点的摘录');
  assert.equal(reopened.localConflict, null);

  // 3. 旧版页面按纯文本存下的暂存摘录照样认，只合入一次
  resetNoteStoreForTest();
  const mem3 = makeMemStorage();
  const saved3 = [];
  configureNoteRuntimeForTest({ storage: mem3.storage, debounceMs: 10_000, runner: failingThenOkRunner({ fetchOk: true }, saved3) });
  mem3.map.set(noteDraftKeyOf('topic', TOPIC_KEY), {
    markdown: '',
    baseRev: '',
    updatedAt: 1,
    dirty: false,
    pendingExcerpts: ['> 旧版页面暂存的摘录'],
  });
  const legacy = await fetchNote('topic', TOPIC_KEY, null);
  assert.equal(legacy.markdown, '> 远端原有第一条\n\n> 旧版页面暂存的摘录');
  resetNoteStoreForTest();
});

test('页面开着时笔记文件变成非 UTF-8：保存被拒只亮编码提示，正文和本机草稿都留着，没有“采用远端最新”可点', async () => {
  resetNoteStoreForTest();
  const mem = makeMemStorage();
  const disk = { corrupt: false };
  const badMeta = { rev: 'rev-bad', updated_at: 30, item_count: 0, unsent_count: 0, encoding_error: true };
  configureNoteRuntimeForTest({
    storage: mem.storage,
    debounceMs: 10_000,
    runner: async (req) => {
      const p = req.payload;
      if (p.action === 'fetch') {
        return disk.corrupt
          ? { phase: 'done', message: 'ok', data: { action: 'fetch', scope: 'topic', markdown: '', meta: badMeta } }
          : { phase: 'done', message: 'ok', data: { action: 'fetch', scope: 'topic', markdown: '原有正文', meta: { rev: 'rev-1', updated_at: 10, item_count: 1, unsent_count: 1 } } };
      }
      if (p.action === 'save' && disk.corrupt) {
        // 后端拒写坏编码文件时回的冲突回执：正文读不出来是空的，meta 带 encoding_error
        const message = '笔记文件编码异常，普通保存不会覆盖它；请先备份原文件并重置';
        return {
          phase: 'done',
          message,
          data: { action: 'save', scope: 'topic', markdown: '', conflict: { kind: 'local_rev_mismatch', remote_rev: 'rev-bad', message }, meta: badMeta },
        };
      }
      return { phase: 'done', message: 'ok', data: { action: 'save', scope: 'topic', meta: { rev: 'rev-2', updated_at: 20, item_count: 1, unsent_count: 1 } } };
    },
  });
  await fetchNote('topic', TOPIC_KEY, null);
  disk.corrupt = true;
  const mine = '原有正文\n\n页面开着时新写的一段';
  updateNoteMarkdown('topic', TOPIC_KEY, mine, null);
  assert.equal(await flushNoteSave('topic', TOPIC_KEY, null), false);
  const blocked = selectNoteEntry(useNoteStore.getState(), 'topic', TOPIC_KEY);
  assert.equal(blocked.localConflict, null, '编码损坏不能当成“别处已更新”的冲突');
  assert.equal(blocked.meta?.encoding_error, true);
  assert.equal(blocked.syncStatus, 'error');
  assert.equal(blocked.markdown, mine);
  assert.equal(blocked.dirty, true);
  const draft = mem.map.get(noteDraftKeyOf('topic', TOPIC_KEY));
  assert.equal(draft.markdown, mine);
  assert.equal(draft.dirty, true);

  // 编码面板的“重新载入”读到的还是坏文件：照样不弹冲突、不清正文
  const reloaded = await fetchNote('topic', TOPIC_KEY, null, { force: true });
  assert.equal(reloaded.localConflict, null);
  assert.equal(reloaded.meta?.encoding_error, true);
  assert.equal(reloaded.markdown, mine);
  assert.equal(await resolveLocalNoteConflict('topic', TOPIC_KEY, 'use_remote', null), true);
  assert.equal(selectNoteEntry(useNoteStore.getState(), 'topic', TOPIC_KEY).markdown, mine);
  assert.equal(mem.map.get(noteDraftKeyOf('topic', TOPIC_KEY)).markdown, mine);
  resetNoteStoreForTest();
});
