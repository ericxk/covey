import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import StarterKit from '@tiptap/starter-kit';
import { MarkdownManager } from '@tiptap/markdown';

import {
  NOTE_WIDTH_MAX,
  NOTE_WIDTH_MIN,
  appendNoteBlock,
  appendToDraftMarkdown,
  applySummaryArchive,
  buildExcerptMarkdown,
  buildSendTargetOptions,
  clampNoteWidth,
  clampSelectionCoords,
  computeNoteRailLayout,
  extractUnsentEntries,
  formatAnchorComment,
  formatArchiveDivider,
  formatRichBlockNames,
  mergeLocalAndRemoteMarkdown,
  parseAnchorComment,
  scanNoteBlocks,
  tableRowsToMarkdown,
  tidyNoteMarkdown,
  validateFeishuDocUrl,
} from '../client/src/cv/noteModel.ts';
import {
  EMPTY_NOTE_REV,
  appendExcerptToNote,
  bindFeishuNoteDoc,
  buildNoteOutboxRequest,
  configureNoteRuntimeForTest,
  createFeishuNoteDoc,
  fetchNote,
  flushNoteSave,
  resetNoteStoreForTest,
  resolveLocalNoteConflict,
  selectNoteEntry,
  setNoteScopeForTopic,
  syncFeishuNoteDoc,
  updateNoteMarkdown,
  useNoteStore,
} from '../client/src/cv/noteStore.ts';
import { NoteAnchor, NoteArchive } from '../client/src/cv/noteExtensions.ts';
import { matchSnippetIndex } from '../client/src/cv/noteAnchorJump.ts';
import { pullPlan } from '../client/src/cv/opTrack.ts';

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
  assert.equal(lines[1], '> 第一行关键依据');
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

test('领域模型：桌面宽屏并排（保底 520px）与分屏窄窗（<780px）轻滑层退化', () => {
  assert.equal(clampNoteWidth(200), NOTE_WIDTH_MIN);
  assert.equal(clampNoteWidth(640), NOTE_WIDTH_MAX);

  // 桌面宽屏 1440px：并排且保持偏好宽度 440px
  const wide = computeNoteRailLayout(1440, 440);
  assert.deepEqual(wide, { mode: 'docked', width: 440 });

  // 920px 窗格：用户偏好 480px 时自动缩至 400px，守住 520px 对话底线
  const tight = computeNoteRailLayout(920, 480);
  assert.deepEqual(tight, { mode: 'docked', width: 400 });

  // 分屏窄窗 740px (< 780px)：退化为右侧轻滑层
  const narrow = computeNoteRailLayout(740, 420);
  assert.equal(narrow.mode, 'overlay');
  assert.ok(narrow.width <= 380 && narrow.width >= 280);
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

  // 1. 连续两次快速编辑：0ms 立即写入存储，防抖合并为 1 次 save
  updateNoteMarkdown('topic', TOPIC_KEY, '第一句', null);
  assert.equal(mem.map.get(`covey.note.v1:topic:${TOPIC_KEY}`)?.markdown, '第一句');
  updateNoteMarkdown('topic', TOPIC_KEY, '第一句\n\n第二句', null);
  assert.equal(mem.map.get(`covey.note.v1:topic:${TOPIC_KEY}`)?.markdown, '第一句\n\n第二句');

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

  // 5. 摘录追加自动打开边栏并写入草稿
  appendExcerptToNote('project', PROJECT_KEY, '> 专项级结论', null, { paneId: 'p1' });
  assert.equal(useNoteStore.getState().openByPane.p1, true);
  assert.match(useNoteStore.getState().entries[`project:${PROJECT_KEY}`].markdown, /专项级结论/u);

  // 6. 刷新恢复：存在本地未同步草稿且 base_rev 与远端一致 -> 保留本地不丢字
  resetNoteStoreForTest();
  const mem2 = makeMemStorage();
  mem2.map.set(`covey.note.v1:topic:${TOPIC_KEY}`, {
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
  updateNoteMarkdown('topic', TOPIC_KEY, '先记一条精读结论', null);
  const created = await createFeishuNoteDoc('topic', TOPIC_KEY, null, { title: '精读测试' });
  assert.equal(created.ok, true);
  assert.deepEqual(actions.slice(0, 2), ['save:', 'doc_create:']);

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
  assert.match(cssSrc, /height:\s*65dvh;/u, '手机端 NoteSheet 默认 65dvh 半屏高度');
  assert.match(cssSrc, /min-height:\s*var\(--hit\);/u, '手机端触控热区不小于 44px');
  assert.match(cssSrc, /@keyframes note-jump-flash/u, '必须定义 1.2s 锚点回跳闪环动画');
});
