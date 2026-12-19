/**
 * 页面发件的形状校验（POST /api/outbox 收下之前，workbench.outbox.ts）：按 kind 核 payload 和 topic_key、project_key，形状不对抛 400。
 * 能不能做由 Covey 定（不行它回 failed），这里只挡形状不对的。纯函数，不碰库；单测在 scripts/recover.test.mjs、v34.test.mjs 等。
 */
import { BadRequestException } from '@nestjs/common';
import {
  SEARCH_DESK_STATES,
  SEARCH_LAYERS,
  SEARCH_STATUSES,
  SEARCH_TIME_RANGES,
  searchTerms,
  type SearchDeskState,
  type SearchLayer,
  type SearchStatus,
  type SearchTimeRange,
} from '@shared/search';
import {
  ARTIFACT_FETCH_MODES,
  ARTIFACT_KEY_RE,
  AUTONOMY_OVERRIDE_MODES,
  BRANCH_DISCARD_REASON_MAX,
  BRANCH_EXCERPT_MAX,
  BRANCH_MERGE_MODES,
  BRANCH_MERGE_TEXT_MAX,
  BRANCH_TOPIC_KEY_RE,
  GROUP_TOPICS_MAX,
  HISTORY_SEARCH_LIMIT,
  HISTORY_SEARCH_LIMIT_MOST,
  HISTORY_SEARCH_OFFSET_MOST,
  HISTORY_SEARCH_WORD_CHARS,
  IM_ASSIST_INTENT_MAX_CHARS,
  IM_ASSIST_MESSAGES_MAX,
  IM_ASSIST_MODES,
  IM_ASSIST_PAYLOAD_MAX_BYTES,
  IM_ASSIST_TEXT_MAX_CHARS,
  LAUNCH_RUN_MODES,
  OWNER_SEND_ACTIONS,
  OWNER_SEND_PICKS_MAX,
  OWNER_SEND_TEXT_MAX,
  PROJECT_AVATARS,
  PROJECT_GOAL_MAX,
  PROJECT_TITLE_MAX,
  PROXY_OPS,
  AUTONOMY_OPS,
  RECOVER_ACTIONS,
  SETTINGS_WHATS,
  SIDEBAR_CLEAR_SCOPES,
  SIDEBAR_KEY_RE,
  SIDEBAR_KEYS_MAX,
  SIDEBAR_OPS,
  SIDEBAR_SORTS,
  TOPIC_CUSTODIES,
  TOPIC_CUSTODY_NOTE_MAX,
  TOPIC_TITLE_MAX,
  UPLOAD_MAX_BYTES,
  UPLOAD_MAX_FILES,
  USAGE_REPORT_PNG_MAX_BYTES,
  type ArtifactFetchMode,
  type HistorySearchPayload,
  type ArtifactFetchPayload,
  type AutonomyOverrideMode,
  type BranchDiscardPayload,
  type BranchDistillPayload,
  type BranchMergeMode,
  type BranchMergePayload,
  type ImAssistMessage,
  type ImAssistMode,
  type ImAssistPayload,
  type OutboxRequest,
  type OwnerSendActPayload,
  type SayFile,
  type TopicCustody,
  type TopicCustodyPayload,
  type TopicDeskPayload,
  type UsageReportDmPayload,
} from '@shared/api.interface';
import {
  checkMemoryEdit, devicesSettingsError, homeSettingsError, launchReposError, reposSettingsError, roleRuleSettingsError,
} from './workbench.memory-edit';
import { browserOpShape } from './workbench.browser';
import { quotaAccountShape, quotaRefreshShape } from './workbench.quota';
import { noteOpShape } from './workbench.notes';
import { PANEL_SAY_EXCLUSIVE, sayPanelOriginShape } from './workbench.panels';
import { pluginOpShape } from './workbench.plugins';
import { scheduleRemoveShape, scheduleSaveShape } from './workbench.schedules';
import { upgradeShape } from './workbench.upgrade';
import { arr, finite, num, obj, str } from './workbench.util';

const UPLOAD_ID = /^[0-9a-f]{32}$/u;
const REUSE_IMAGE_ID = /^[0-9a-f]{16,64}$/iu;
const SHARE_DOC_MAX_BYTES = 200_000;
const PROJECT_ID = /^[0-9a-z]{6,32}$/u;
/** 话题、协作、记忆条目的 key：Covey 给的 id（十六进制哈希、web-<op_id> 之类），不含空白和斜杠 */
const ID = /^[A-Za-z0-9_.:-]{1,128}$/u;
const isId = (v: unknown): v is string => typeof v === 'string' && ID.test(v);
/** v83：say 的显式落位目标房间（纯管家、方向负责人或具体话题） */
const SAY_TARGET_ROOM_RE = /^(butler|lead:[A-Za-z0-9_-]{1,128}|topic:[A-Za-z0-9_.:-]{1,128})$/u;
/** v31：一句话最多点几位（汇总方 + 3 位协助方，再留一位给“在话题里”）；多了由 Covey 按 route 拒，这里只挡离谱的 */
const SAY_TO_MAX = 8;

/** v31：say 的 to、integrator、quote、room。形状不对抛 400；旧网页发的 to（一个 key）、quote（{key, text}，Covey 从来不读）
 * 换成新形状或去掉，免得开着旧页面的人发不出去 */
function sayRouting(payload: Record<string, unknown>, topicKey: string): void {
  if (payload.room !== undefined && typeof payload.room !== 'boolean') throw new BadRequestException('room 要是布尔');
  if (payload.from_activity !== undefined && typeof payload.from_activity !== 'boolean') {
    throw new BadRequestException('from_activity 要是布尔');
  }
  if (payload.target_room !== undefined) {
    if (typeof payload.target_room !== 'string' || payload.target_room.length > 160 || !SAY_TARGET_ROOM_RE.test(payload.target_room)) {
      throw new BadRequestException('target_room 不合法');
    }
  }
  if (typeof payload.to === 'string') payload.to = payload.to ? [payload.to] : undefined;
  if (payload.to !== undefined) {
    const to: unknown = payload.to;
    if (!Array.isArray(to) || !to.length || to.length > SAY_TO_MAX || !to.every(isId)) throw new BadRequestException(`to 要是 1–${SAY_TO_MAX} 个参与者的 key`);
    if (new Set(to).size !== to.length) throw new BadRequestException('to 里有重复的参与者');
  }
  if (payload.integrator !== undefined) {
    const to: string[] = arr<string>(payload.to);
    if (!isId(payload.integrator)) throw new BadRequestException('integrator 要是参与者的 key');
    if (!to.includes(payload.integrator) && payload.integrator !== topicKey) throw new BadRequestException('汇总方要是点到的一位或当前话题');
  }
  if (payload.quote !== undefined) {
    const q: Record<string, unknown> = obj(payload.quote);
    if (!q.topic_key && (q.key !== undefined || q.text !== undefined)) {
      delete payload.quote;
      return;
    }
    if (!isId(q.topic_key)) throw new BadRequestException('quote 要 topic_key');
    if (q.seq !== undefined && !(typeof q.seq === 'number' && Number.isInteger(q.seq) && q.seq >= 0)) throw new BadRequestException('quote 的 seq 要是整数');
    if (q.collab !== undefined && !isId(q.collab)) throw new BadRequestException('quote 的 collab 不合法');
    payload.quote = { topic_key: q.topic_key, ...(q.seq !== undefined ? { seq: q.seq } : {}), ...(q.collab !== undefined ? { collab: q.collab } : {}) };
  }
}

/** v110：say 带 panel_origin（插件面板确认栏发出的写动作）：形状照 workbench.panels.ts 核；要 topic_key、要有字，
 *  不能同时转给别人、拉协作、带附件（Covey 那边同样拒） */
function sayPanelOrigin(payload: Record<string, unknown>, topicKey: string): void {
  const origin = sayPanelOriginShape(payload.panel_origin);
  if ('error' in origin) throw new BadRequestException(origin.error);
  if (!topicKey) throw new BadRequestException('带 panel_origin 的 say 要 topic_key');
  if (!str(payload.text).trim() || str(payload.text).includes('\0')) throw new BadRequestException('带 panel_origin 的 say 要有不含 \\0 的正文');
  const present = (v: unknown): boolean => v !== undefined && v !== null && v !== false && v !== '' && !(Array.isArray(v) && !v.length);
  const mixed: string[] = PANEL_SAY_EXCLUSIVE.filter((k: string) => present(payload[k]));
  if (mixed.length) throw new BadRequestException(`带 panel_origin 的 say 不能同时带 ${mixed.join('、')}`);
  payload.panel_origin = origin;
}

/** v20：say 的 files，形状不对抛 400；没有是 [] */
export function sayFiles(v: unknown): SayFile[] {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v)) throw new BadRequestException('files 要是数组');
  if (v.length > UPLOAD_MAX_FILES) throw new BadRequestException(`一句话最多 ${UPLOAD_MAX_FILES} 个附件`);
  return v.map((x: unknown): SayFile => {
    const d: Record<string, unknown> = obj(x);
    const id: string = str(d.id);
    const name: string = str(d.name);
    const size: number = num(d.size);
    if (!UPLOAD_ID.test(id)) throw new BadRequestException('附件 id 不合法');
    if (!name || Array.from(name).length > 200) throw new BadRequestException('附件名不合法');
    if (size <= 0 || size > UPLOAD_MAX_BYTES) throw new BadRequestException('附件大小不合法');
    return { id, name, mime: str(d.mime).slice(0, 128) || 'application/octet-stream', size };
  });
}

/** v71：say 可选复用历史图片 id 列表（≤9 个十六进制 id） */
export function sayReuseImages(v: unknown): string[] {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v)) throw new BadRequestException('reuse_images 要是数组');
  if (v.length > UPLOAD_MAX_FILES) throw new BadRequestException(`一句话最多复用 ${UPLOAD_MAX_FILES} 张历史图片`);
  const out: string[] = [];
  for (const x of v) {
    const id: string = str(x).trim().toLowerCase();
    if (!REUSE_IMAGE_ID.test(id)) throw new BadRequestException('复用图片 id 不合法');
    if (!out.includes(id)) out.push(id);
  }
  return out;
}

/** 共创支线提炼：要 topic_key（16–128 位十六进制）、不带 project_key，payload 可空或只带 job_id / seq */
export function branchDistillShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): BranchDistillPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'branch_distill 要 topic_key、不带 project_key' };
  if (!BRANCH_TOPIC_KEY_RE.test(topicKey)) return { error: 'branch_distill 的 topic_key 格式不对' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'job_id' && k !== 'seq');
  if (extra.length) return { error: `branch_distill 不认识 ${extra[0]}` };
  const out: BranchDistillPayload = {};
  if (payload.job_id !== undefined && payload.job_id !== '') {
    if (payload.job_id === null || typeof payload.job_id === 'boolean') {
      return { error: 'branch_distill 的 job_id 要是正整数任务号' };
    }
    const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id)
      ? String(payload.job_id)
      : typeof payload.job_id === 'string'
        ? payload.job_id.trim()
        : '';
    if (!/^[1-9]\d{0,11}$/u.test(job)) return { error: 'branch_distill 的 job_id 要是正整数任务号' };
    out.job_id = Number(job);
  }
  if ('seq' in payload && payload.seq !== undefined) {
    if (typeof payload.seq !== 'number' || !Number.isInteger(payload.seq) || payload.seq < 1 || payload.seq > 1_000_000) {
      return { error: 'branch_distill 的 seq 要是正整数' };
    }
    out.seq = payload.seq;
  }
  return out;
}

/** 共创支线并回：要 topic_key、不带 project_key，payload 含 text（≤4000 字）、mode（next_turn | immediate）与可选 reuse_images */
export function branchMergeShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): BranchMergePayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'branch_merge 要 topic_key、不带 project_key' };
  if (!BRANCH_TOPIC_KEY_RE.test(topicKey)) return { error: 'branch_merge 的 topic_key 格式不对' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'text' && k !== 'mode' && k !== 'reuse_images');
  if (extra.length) return { error: `branch_merge 不认识 ${extra[0]}` };
  if (typeof payload.text !== 'string' || payload.text.includes('\0')) return { error: 'branch_merge 的 text 要是纯文字' };
  const text: string = payload.text.trim();
  if (!text) return { error: '并回结论不能为空' };
  if ([...text].length > BRANCH_MERGE_TEXT_MAX) return { error: `并回结论最多 ${BRANCH_MERGE_TEXT_MAX} 字` };
  const mode: string = payload.mode === undefined ? 'next_turn' : str(payload.mode).trim();
  if (!(BRANCH_MERGE_MODES as readonly string[]).includes(mode)) {
    return { error: 'branch_merge 的 mode 只能是 next_turn 或 immediate' };
  }
  let reuse: string[] = [];
  if (payload.reuse_images !== undefined && payload.reuse_images !== null) {
    try {
      reuse = sayReuseImages(payload.reuse_images);
    } catch (err) {
      return { error: err instanceof Error ? err.message : 'reuse_images 不合法' };
    }
  }
  return { text, mode: mode as BranchMergeMode, ...(reuse.length ? { reuse_images: reuse } : {}) };
}

/** 共创支线一键舍弃：要 topic_key、不带 project_key，payload 可空或带可选不采纳原因 reason（≤300 字） */
export function branchDiscardShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): BranchDiscardPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'branch_discard 要 topic_key、不带 project_key' };
  if (!BRANCH_TOPIC_KEY_RE.test(topicKey)) return { error: 'branch_discard 的 topic_key 格式不对' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'reason');
  if (extra.length) return { error: `branch_discard 不认识 ${extra[0]}` };
  if (payload.reason === undefined || payload.reason === null || payload.reason === '') return {};
  if (typeof payload.reason !== 'string' || payload.reason.includes('\0')) return { error: '不采纳原因要是纯文字' };
  const reason: string = payload.reason.trim();
  if ([...reason].length > BRANCH_DISCARD_REASON_MAX) return { error: `不采纳原因最多 ${BRANCH_DISCARD_REASON_MAX} 字` };
  return reason ? { reason } : {};
}

/** v71：导出选中的对话内容为飞书云文档：不带 project_key，payload 含 title 与 markdown（≤200 KB） */
export function shareDocShape(payload: Record<string, unknown>, projectKey: string): { title: string; markdown: string } | { error: string } {
  if (projectKey) return { error: 'share_doc 不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'title' && k !== 'markdown');
  if (extra.length) return { error: `share_doc 不认识 ${extra[0]}` };
  if (typeof payload.markdown !== 'string') return { error: 'share_doc 要 markdown 正文' };
  const markdown: string = payload.markdown.trim();
  if (!markdown) return { error: '分享内容不能为空' };
  if (Buffer.byteLength(markdown, 'utf8') > SHARE_DOC_MAX_BYTES) return { error: '分享内容超过 200 KB，请减少勾选的轮次' };
  const title: string = typeof payload.title === 'string' ? payload.title.split(/\s+/u).filter(Boolean).join(' ').slice(0, 100) : '';
  return { title: title || 'Covey 对话分享', markdown };
}

/** v70：按需拉取某一轮的完整步骤：要 topic_key（≤128 字节）、不带 project_key，payload 只有任务号 job_id */
export function stepsFetchShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { job_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'steps_fetch 要 topic_key、不带 project_key' };
  if (Buffer.byteLength(topicKey, 'utf8') > 128) return { error: 'steps_fetch 的 topic_key 太长（最多 128 字节）' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'job_id');
  if (extra.length) return { error: `steps_fetch 不认识 ${extra[0]}` };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'steps_fetch 要任务号 job_id' };
  return { job_id: job };
}

/** v88：按需打开一轮的某个产物：要 topic_key（≤128 字节）、不带 project_key；payload 是任务号 job_id、产物编号 key（24 位十六进制）
 * 或旧轮次的文件名 name（二选一，200 字内）、打开方式 mode（不带就是 preview） */
export function artifactFetchShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): ArtifactFetchPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'artifact_fetch 要 topic_key、不带 project_key' };
  if (Buffer.byteLength(topicKey, 'utf8') > 128) return { error: 'artifact_fetch 的 topic_key 太长（最多 128 字节）' };
  const extra = Object.keys(payload).filter((k: string) => !['job_id', 'key', 'name', 'mode'].includes(k));
  if (extra.length) return { error: `artifact_fetch 不认识 ${extra[0]}` };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'artifact_fetch 要任务号 job_id' };
  const key: string = str(payload.key).trim();
  const name: string = str(payload.name).trim();
  if (Boolean(key) === Boolean(name)) return { error: 'artifact_fetch 要 key 和 name 其中一个' };
  if (key && !ARTIFACT_KEY_RE.test(key)) return { error: 'artifact_fetch 的 key 不合法' };
  if (name.length > 200) return { error: 'artifact_fetch 的 name 太长（最多 200 字）' };
  const mode: string = payload.mode === undefined ? 'preview' : str(payload.mode);
  if (!(ARTIFACT_FETCH_MODES as readonly string[]).includes(mode)) return { error: 'artifact_fetch 的 mode 不合法' };
  return { job_id: job, ...(key ? { key } : { name }), mode: mode as ArtifactFetchMode };
}

const IM_ASSIST_KEYS: readonly string[] = ['mode', 'messages', 'chat_title', 'chat_kind', 'reply_to_msg_id', 'intent'];
const IM_ASSIST_MESSAGE_KEYS: readonly string[] = ['sender', 'text', 'at', 'msg_id', 'is_self'];
const IM_ASSIST_CHAT_KINDS: readonly string[] = ['dm', 'group', 'topic'];
/** 发件人显示名、会话名最多几个字 */
const IM_ASSIST_SENDER_MAX_CHARS = 80;
const IM_ASSIST_TITLE_MAX_CHARS = 120;
/** 拟草稿点名的那条不在带上的消息里时的提示（Bridge 的 covey/app/web/web_im_assist.py TARGET_MISSING 同一句） */
export const IM_ASSIST_TARGET_MISSING = '要回的那条消息没在带上的聊天记录里（可能已撤回、没有文字，或太早还没加载），重新选一条再拟';

/** im_assist 里的一段文字：去首尾空白，字数按码点数（[...s].length，emoji 算一个字，和 Bridge 用 Python len 数的一致）。
 *  required 的去空白后不能是空的；可选的不带或空串都当没带。不是字符串、带 \0（库里的 jsonb 存不下）的不收 */
function assistText(v: unknown, max: number, label: string, required: boolean): string | undefined | { error: string } {
  if (v === undefined && !required) return undefined;
  if (typeof v !== 'string' || v.includes('\0')) return { error: `im_assist 的 ${label} 要是文字` };
  const clean: string = v.trim();
  if (!clean) return required ? { error: `im_assist 的 ${label} 不能为空` } : undefined;
  if ([...clean].length > max) return { error: `im_assist 的 ${label} 最多 ${max} 字` };
  return clean;
}

/** v93：聊天区的只读 AI 辅助（群或话题摘要、拟回复草稿）：不带 topic_key、project_key；payload 是页面手上已有的几条消息正文，
 *  reply_to_msg_id、intent 只在拟草稿（draft）时带。文字都去掉首尾空白，理过的 payload 按 UTF-8 不超过 IM_ASSIST_PAYLOAD_MAX_BYTES */
export function imAssistShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): ImAssistPayload | { error: string } {
  if (topicKey || projectKey) return { error: 'im_assist 不带 topic_key、project_key' };
  const extra: string | undefined = Object.keys(payload).find((k: string) => !IM_ASSIST_KEYS.includes(k));
  if (extra) return { error: `im_assist 不认识 ${extra}` };
  if (!(IM_ASSIST_MODES as readonly unknown[]).includes(payload.mode)) return { error: 'im_assist 的 mode 只能是 summary 或 draft' };
  const mode = payload.mode as ImAssistMode;
  const raw: unknown = payload.messages;
  if (!Array.isArray(raw) || !raw.length) return { error: 'im_assist 至少要带 1 条消息' };
  if (raw.length > IM_ASSIST_MESSAGES_MAX) return { error: `im_assist 一次最多带 ${IM_ASSIST_MESSAGES_MAX} 条消息` };
  const messages: ImAssistMessage[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const item: unknown = raw[i];
    if (!item || typeof item !== 'object' || Array.isArray(item)) return { error: `im_assist 的 messages[${i}] 要是对象` };
    const m = item as Record<string, unknown>;
    const bad: string | undefined = Object.keys(m).find((k: string) => !IM_ASSIST_MESSAGE_KEYS.includes(k));
    if (bad) return { error: `im_assist 的 messages[${i}] 不认识 ${bad}` };
    const sender = assistText(m.sender, IM_ASSIST_SENDER_MAX_CHARS, `messages[${i}].sender`, true);
    if (typeof sender === 'object') return sender;
    const text = assistText(m.text, IM_ASSIST_TEXT_MAX_CHARS, `messages[${i}].text`, true);
    if (typeof text === 'object') return text;
    const msgId = m.msg_id === undefined ? undefined : assistText(m.msg_id, 128, `messages[${i}].msg_id`, true);
    if (typeof msgId === 'object') return msgId;
    if (m.at !== undefined && !(typeof m.at === 'number' && Number.isFinite(m.at) && m.at >= 0)) {
      return { error: `im_assist 的 messages[${i}].at 要是不小于 0 的秒数` };
    }
    if (m.is_self !== undefined && typeof m.is_self !== 'boolean') return { error: `im_assist 的 messages[${i}].is_self 要是布尔` };
    messages.push({
      sender: sender as string,
      text: text as string,
      ...(m.at !== undefined ? { at: m.at as number } : {}),
      ...(msgId ? { msg_id: msgId } : {}),
      ...(m.is_self !== undefined ? { is_self: m.is_self as boolean } : {}),
    });
  }
  const title = assistText(payload.chat_title, IM_ASSIST_TITLE_MAX_CHARS, 'chat_title', false);
  if (typeof title === 'object') return title;
  if (payload.chat_kind !== undefined && !IM_ASSIST_CHAT_KINDS.includes(str(payload.chat_kind))) {
    return { error: 'im_assist 的 chat_kind 只能是 dm、group 或 topic' };
  }
  if (mode !== 'draft' && (payload.reply_to_msg_id !== undefined || payload.intent !== undefined)) {
    return { error: 'im_assist 只有拟回复草稿（mode 为 draft）时才带 reply_to_msg_id、intent' };
  }
  const replyTo = payload.reply_to_msg_id === undefined ? undefined : assistText(payload.reply_to_msg_id, 128, 'reply_to_msg_id', true);
  if (typeof replyTo === 'object') return replyTo;
  const ids: string[] = messages.map((m: ImAssistMessage) => m.msg_id ?? '').filter(Boolean);
  if (new Set(ids).size !== ids.length) return { error: 'im_assist 的 messages 里 msg_id 有重复' };
  // 点名要回的那条不在带上的消息里（已撤回、没有文字、太早没加载）就直说，不替它拟另一条的回复（covey/app/web/web_im_assist.py 同一句）
  if (replyTo && !ids.includes(replyTo)) return { error: IM_ASSIST_TARGET_MISSING };
  const intent = assistText(payload.intent, IM_ASSIST_INTENT_MAX_CHARS, 'intent', false);
  if (typeof intent === 'object') return intent;
  const out: ImAssistPayload = {
    mode,
    messages,
    ...(title ? { chat_title: title } : {}),
    ...(payload.chat_kind !== undefined ? { chat_kind: payload.chat_kind as ImAssistPayload['chat_kind'] } : {}),
    ...(replyTo ? { reply_to_msg_id: replyTo } : {}),
    ...(intent ? { intent } : {}),
  };
  if (Buffer.byteLength(JSON.stringify(out), 'utf8') > IM_ASSIST_PAYLOAD_MAX_BYTES) {
    return { error: `带的消息太多，超过一次 ${IM_ASSIST_PAYLOAD_MAX_BYTES / 1024} KB 的上限，少选几条再试` };
  }
  return out;
}

/** v33：recover 操作的形状（没成功的一轮上的按钮：检查并继续、现在重试、看原因、拆小再试、停止自动重试、用备用模型接着做）：
 * 要 topic_key、不带 project_key，payload 只有 job_id（任务号，数字或数字串）和 action。能不能做由 Covey 按记录定，这里只挡形状不对的。
 * 对就返回规整后的任务号，不对返回原因（400 的消息） */
export function recoverShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { job_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'recover 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'job_id' && k !== 'action')) return { error: 'recover 只有 job_id 和 action' };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'recover 要任务号 job_id' };
  if (!(RECOVER_ACTIONS as readonly string[]).includes(str(payload.action))) return { error: 'recover 的 action 不合法' };
  return { job_id: job };
}

/** v34：专项的收尾、停止（同飞书专项卡、停住卡上的按钮）：要 project_key、不带 topic_key，payload 是空的 */
export function projectOpShape(kind: string, payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!projectKey || topicKey) return `${kind} 要 project_key、不带 topic_key`;
  if (Object.keys(payload).some((k: string) => k !== 'project_key')) return `${kind} 的 payload 要是空的`;
  return null;
}

/** v34：撤销刚记下的一条记忆（同答案卡上的「不对」）：要 topic_key，payload 是 job_id（任务号）和 entry_id */
export function memoryUndoShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { job_id: string; entry_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'memory_undo 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'job_id' && k !== 'entry_id')) return { error: 'memory_undo 只有 job_id 和 entry_id' };
  const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
  if (!/^\d{1,12}$/u.test(job)) return { error: 'memory_undo 要任务号 job_id' };
  const entry: string = str(payload.entry_id).trim();
  if (!/^[A-Za-z0-9_.:-]{1,64}$/u.test(entry)) return { error: 'memory_undo 要 entry_id' };
  return { job_id: job, entry_id: entry };
}

/** v60：给话题改名：要 topic_key、不带 project_key，payload 只有 title（文字，空字符串是恢复自动标题，最多 TOPIC_TITLE_MAX 个字） */
export function topicRenameShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { title: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_rename 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'title');
  if (extra.length) return { error: `topic_rename 不认识 ${extra[0]}` };
  if (typeof payload.title !== 'string') return { error: 'topic_rename 的 title 要是文字' };
  const title: string = payload.title.split(/\s+/u).filter(Boolean).join(' ');
  if (Array.from(title).length > TOPIC_TITLE_MAX) return { error: `名字太长（最多 ${TOPIC_TITLE_MAX} 个字）` };
  return { title };
}

/** v59：置顶、取消置顶（网页侧栏的「置顶」）：要 topic_key、不带 project_key，payload 是 pinned（真假）和可选的 at（撤销时放回原位，正数秒） */
export function topicPinShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { pinned: boolean; at?: number } | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_pin 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'pinned' && k !== 'at');
  if (extra.length) return { error: `topic_pin 不认识 ${extra[0]}` };
  if (typeof payload.pinned !== 'boolean') return { error: 'topic_pin 的 pinned 要是 true 或 false' };
  if (payload.at === undefined) return { pinned: payload.pinned };
  if (typeof payload.at !== 'number' || !Number.isFinite(payload.at) || payload.at <= 0) return { error: 'topic_pin 的 at 要是正数（秒）' };
  return { pinned: payload.pinned, at: payload.at };
}

/** v66：跨专项移动话题归属（网页侧栏拖放或菜单）：要 topic_key、不带顶层 project_key，payload 只有 project_key（目标专项 id 或 null/空串表示移出专项） */
export function topicMoveShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { project_key: string | null } | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_move 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'project_key');
  if (extra.length) return { error: `topic_move 不认识 ${extra[0]}` };
  const raw: unknown = payload.project_key;
  if (raw === null || raw === '') return { project_key: null };
  if (typeof raw !== 'string' || !PROJECT_ID.test(raw)) return { error: 'topic_move 的 project_key 要是合法专项编号或 null' };
  return { project_key: raw };
}

/** v66：给专项改名：要 project_key、不带 topic_key，payload 只有 title（非空文字，最多 PROJECT_TITLE_MAX 个字） */
export function projectRenameShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { title: string } | { error: string } {
  if (!projectKey || topicKey) return { error: 'project_rename 要 project_key、不带 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'title');
  if (extra.length) return { error: `project_rename 不认识 ${extra[0]}` };
  if (typeof payload.title !== 'string') return { error: 'project_rename 的 title 要是文字' };
  const title: string = payload.title.split(/\s+/u).filter(Boolean).join(' ');
  if (!title) return { error: '专项名字不能为空' };
  if (Array.from(title).length > PROJECT_TITLE_MAX) return { error: `名字太长（最多 ${PROJECT_TITLE_MAX} 个字）` };
  return { title };
}

/** v66：更换专项负责人头像：要 project_key、不带 topic_key，payload 只有 avatar（须在 PROJECT_AVATARS 内） */
export function projectAvatarShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { avatar: string } | { error: string } {
  if (!projectKey || topicKey) return { error: 'project_avatar 要 project_key、不带 topic_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'avatar');
  if (extra.length) return { error: `project_avatar 不认识 ${extra[0]}` };
  if (typeof payload.avatar !== 'string' || !(PROJECT_AVATARS as readonly string[]).includes(payload.avatar)) {
    return { error: 'project_avatar 的 avatar 不在候选头像里' };
  }
  return { avatar: payload.avatar };
}

/** v112：新建分组：不带 topic_key、project_key，payload 是 name（非空，最多 PROJECT_TITLE_MAX 个字）、可选的 topic_keys（最多
 * GROUP_TOPICS_MAX 个话题 key）和 avatar（须在 PROJECT_AVATARS 内）。话题能不能放进去由 Covey 一个个定 */
export function groupCreateShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { name: string; topic_keys: string[]; avatar?: string } | { error: string } {
  if (topicKey || projectKey) return { error: 'group_create 不带 topic_key、project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'name' && k !== 'topic_keys' && k !== 'avatar');
  if (extra.length) return { error: `group_create 不认识 ${extra[0]}` };
  if (typeof payload.name !== 'string') return { error: 'group_create 的 name 要是文字' };
  const name: string = payload.name.split(/\s+/u).filter(Boolean).join(' ');
  if (!name) return { error: '分组名字不能为空' };
  if (Array.from(name).length > PROJECT_TITLE_MAX) return { error: `名字太长（最多 ${PROJECT_TITLE_MAX} 个字）` };
  const keys: unknown = payload.topic_keys ?? [];
  if (!Array.isArray(keys) || keys.length > GROUP_TOPICS_MAX || !keys.every(isId)) {
    return { error: `group_create 的 topic_keys 要是最多 ${GROUP_TOPICS_MAX} 个话题 key` };
  }
  if (payload.avatar === undefined) return { name, topic_keys: keys };
  if (typeof payload.avatar !== 'string' || !(PROJECT_AVATARS as readonly string[]).includes(payload.avatar)) {
    return { error: 'group_create 的 avatar 不在候选头像里' };
  }
  return { name, topic_keys: keys, avatar: payload.avatar };
}

/** v112/v113：给分组开启负责人：要 project_key、不带 topic_key，payload 是可选的 goal（最多 PROJECT_GOAL_MAX 个字）、wake（真假）、
 * delegate_members（真假，默认 false）和 lead（harness 必填，model、effort 可选，都是文字）。Harness 在不在、能不能当负责人由 Covey 定 */
export function groupUpgradeShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!projectKey || topicKey) return 'group_upgrade 要 project_key、不带 topic_key';
  const extra = Object.keys(payload).filter((k: string) => k !== 'goal' && k !== 'wake' && k !== 'lead' && k !== 'delegate_members');
  if (extra.length) return `group_upgrade 不认识 ${extra[0]}`;
  if (payload.goal !== undefined && (typeof payload.goal !== 'string' || Array.from(payload.goal).length > PROJECT_GOAL_MAX)) {
    return `group_upgrade 的 goal 要是最多 ${PROJECT_GOAL_MAX} 字的文字`;
  }
  if (payload.wake !== undefined && typeof payload.wake !== 'boolean') return 'group_upgrade 的 wake 要是 true 或 false';
  if (payload.delegate_members !== undefined && typeof payload.delegate_members !== 'boolean') {
    return 'group_upgrade 的 delegate_members 要是 true 或 false';
  }
  if (payload.lead === undefined || payload.lead === null) return null;
  const lead: Record<string, unknown> = obj(payload.lead);
  const harness: string = typeof lead.harness === 'string' ? lead.harness.trim() : '';
  if (!harness || Array.from(harness).length > 64) return 'group_upgrade 的 lead 要带 harness';
  const leadExtra = Object.keys(lead).filter((k: string) => !['harness', 'model', 'effort'].includes(k));
  if (leadExtra.length) return `group_upgrade 的 lead 不认识 ${leadExtra[0]}`;
  for (const k of ['model', 'effort'] as const) {
    if (lead[k] !== undefined && (typeof lead[k] !== 'string' || Array.from(lead[k] as string).length > 200)) return `group_upgrade 的 lead.${k} 要是文字`;
  }
  return null;
}

/** v113：调整话题在手态（结案收起 / 放回在手话题）：要 topic_key、不带 project_key，payload 只有 state（open | closed） */
export function topicDeskShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): TopicDeskPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_desk 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'state');
  if (extra.length) return { error: `topic_desk 不认识 ${extra[0]}` };
  if (payload.state !== 'open' && payload.state !== 'closed') return { error: 'topic_desk 的 state 只能是 open 或 closed' };
  return { state: payload.state };
}

/** v113：手动把话题或专项负责人标为未读：要 topic_key、不带 project_key，payload 必须严格为空 */
export function markUnseenShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (!topicKey || projectKey) return 'mark_unseen 要 topic_key、不带 project_key';
  if (Object.keys(payload).length) return 'mark_unseen 的 payload 要是空的';
  return null;
}

/** v113：显式切换带负责人专项子话题的托管态：要 topic_key、不带 project_key，payload 是 custody（owner_driven | delegated）与可选 note（仅交回托管时可带，最多 500 字） */
export function topicCustodyShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): TopicCustodyPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'topic_custody 要 topic_key、不带 project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'custody' && k !== 'note');
  if (extra.length) return { error: `topic_custody 不认识 ${extra[0]}` };
  if (typeof payload.custody !== 'string' || !(TOPIC_CUSTODIES as readonly string[]).includes(payload.custody)) {
    return { error: 'topic_custody 的 custody 只能是 owner_driven 或 delegated' };
  }
  const custody = payload.custody as TopicCustody;
  if (payload.note === undefined) return { custody };
  if (custody !== 'delegated') return { error: '只有交回负责人托管（delegated）时才带 note' };
  if (typeof payload.note !== 'string' || payload.note.includes('\0')) return { error: 'topic_custody 的 note 要是文字' };
  const clean = payload.note.trim();
  if (Array.from(clean).length > TOPIC_CUSTODY_NOTE_MAX) {
    return { error: `topic_custody 的 note 最多 ${TOPIC_CUSTODY_NOTE_MAX} 字` };
  }
  return clean ? { custody, note: clean } : { custody };
}

/** v112：侧栏偏好的一次改动（SidebarPrefsPayload）：不带 topic_key、project_key；op 是 SIDEBAR_OPS 之一，各带各的字段，多的不认 */
export function sidebarPrefsShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): string | null {
  if (topicKey || projectKey) return 'sidebar_prefs 不带 topic_key、project_key';
  const op: string = str(payload.op);
  if (!(SIDEBAR_OPS as readonly string[]).includes(op)) return 'sidebar_prefs 的 op 不认识';
  const bucketOk = (v: unknown): boolean => typeof v === 'string' && SIDEBAR_KEY_RE.test(v);
  const fields: string[] = op === 'set_sort' ? ['sort'] : op === 'clear_order' ? ['scope', 'bucket'] : op === 'reorder_bucket' ? ['keys', 'bucket'] : ['keys'];
  const extra = Object.keys(payload).filter((k: string) => k !== 'op' && !fields.includes(k));
  if (extra.length) return `sidebar_prefs 的 ${op} 不认识 ${extra[0]}`;
  if (op === 'set_sort') return (SIDEBAR_SORTS as readonly string[]).includes(str(payload.sort)) ? null : 'sidebar_prefs 的 sort 不认识';
  if (op === 'clear_order') {
    if (!(SIDEBAR_CLEAR_SCOPES as readonly string[]).includes(str(payload.scope))) return 'sidebar_prefs 的 scope 不认识';
    if (payload.scope === 'bucket') return bucketOk(payload.bucket) ? null : 'sidebar_prefs 清一个分组的手排要带 bucket';
    return payload.bucket === undefined ? null : 'sidebar_prefs 只有 scope 是 bucket 才带 bucket';
  }
  const keys: unknown = payload.keys;
  if (!Array.isArray(keys) || !keys.length || keys.length > SIDEBAR_KEYS_MAX || !keys.every(bucketOk)) {
    return `sidebar_prefs 的 keys 要是 1 到 ${SIDEBAR_KEYS_MAX} 个编号`;
  }
  if (op === 'reorder_bucket' && !bucketOk(payload.bucket)) return 'sidebar_prefs 的 reorder_bucket 要带 bucket';
  return null;
}

/** v102：话题或专项单独的托管设置（kind 是 topic_autonomy 要 topic_key、不带 project_key；project_autonomy 反过来）。
 *  payload 是 mode（AUTONOMY_OVERRIDE_MODES）和可选的 confirm（真假；设成 trust 必须带 true）。能不能设由 Covey 按话题和专项的记录定 */
export function autonomyShape(kind: 'topic_autonomy' | 'project_autonomy', payload: Record<string, unknown>, topicKey: string, projectKey: string): { mode: AutonomyOverrideMode; confirm?: boolean } | { error: string } {
  const onTopic: boolean = kind === 'topic_autonomy';
  if (onTopic ? (!topicKey || projectKey) : (!projectKey || topicKey)) {
    return { error: onTopic ? 'topic_autonomy 要 topic_key、不带 project_key' : 'project_autonomy 要 project_key、不带 topic_key' };
  }
  const extra = Object.keys(payload).filter((k: string) => k !== 'mode' && k !== 'confirm');
  if (extra.length) return { error: `${kind} 不认识 ${extra[0]}` };
  if (typeof payload.mode !== 'string' || !(AUTONOMY_OVERRIDE_MODES as readonly string[]).includes(payload.mode)) {
    return { error: `${kind} 的 mode 只能是 ${AUTONOMY_OVERRIDE_MODES.join('、')}` };
  }
  if (payload.confirm !== undefined && typeof payload.confirm !== 'boolean') return { error: `${kind} 的 confirm 要是 true 或 false` };
  if (payload.mode === 'trust' && payload.confirm !== true) return { error: '单独设成信任档要再确认一次（confirm: true）' };
  const mode = payload.mode as AutonomyOverrideMode;
  return typeof payload.confirm === 'boolean' ? { mode, confirm: payload.confirm } : { mode };
}

/** 专项 key 的写法（Covey 的 core/projects.py ID_RE） */
const PROJECT_KEY_RE = /^[0-9a-z]{6,32}$/u;
/** 搜的词里不收的字：控制字符（Tab、换行除外）和不成对的代理码点（库里的 jsonb 存不下，Covey 的老对话全文索引也问不了）。
 *  Covey 的 app/web/web_history_search.py UNFIT 同一套 */
// eslint-disable-next-line no-control-regex
const HISTORY_SEARCH_UNFIT_RE = /[\x00-\x08\x0e-\x1f\x7f-\x9f]|\p{Cs}/u;

const HISTORY_SEARCH_KEYS = new Set<string>([
  'query', 'project_key', 'limit', 'scope', 'layer', 'status', 'time', 'after', 'desk', 'offset',
]);
const HISTORY_SEARCH_MAX_AFTER = 4_102_444_800;

/**
 * v105+：搜更早的对话：不带 topic_key、project_key；payload 支持 query 及可选 project_key、limit、scope、layer、status、time、after、desk、offset。
 * query 照 ⌘K 拆词（shared/search.ts searchTerms），存进发件箱的是拆好的词用空格连起来（等价查询 30 秒内复用）；
 * 放开单字词与仅看管家（scope='butler' / layer='butler'），只写纯 T 号仍走按号直查。
 * Covey 的 app/web/web_history_search.py request 再核一遍，说法相同
 */
export function historySearchShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): HistorySearchPayload | { error: string } {
  if (topicKey || projectKey) return { error: 'history_search 不带 topic_key、project_key（专项写在 payload 的 project_key）' };
  const extra = Object.keys(payload).filter((k: string) => !HISTORY_SEARCH_KEYS.has(k));
  if (extra.length) return { error: `history_search 不认识 ${extra[0]}` };
  if (typeof payload.query === 'string' && HISTORY_SEARCH_UNFIT_RE.test(payload.query)) return { error: '搜的词里有控制字符或不完整的字，删掉再搜' };
  const terms = typeof payload.query === 'string' ? searchTerms(payload.query) : [];
  if (!terms.length) return { error: '搜更早的对话要带要搜的词' };
  const words = terms.filter((t) => !t.code);
  if (!words.length || Math.max(...words.map((t) => Array.from(t.text).length)) < HISTORY_SEARCH_WORD_CHARS) {
    return { error: '搜更早的对话至少要带一个不是 T 号的词（只写 T 号的直接按号找）' };
  }
  const project: unknown = payload.project_key === undefined ? '' : payload.project_key;
  if (project !== '' && !(typeof project === 'string' && PROJECT_KEY_RE.test(project))) return { error: 'history_search 的 project_key 不对' };
  const limit: unknown = payload.limit === undefined ? HISTORY_SEARCH_LIMIT : payload.limit;
  if (typeof limit !== 'number' || !Number.isInteger(limit) || limit < 1 || limit > HISTORY_SEARCH_LIMIT_MOST) {
    return { error: `history_search 的 limit 要是 1 到 ${HISTORY_SEARCH_LIMIT_MOST} 的整数` };
  }
  const scope: unknown = payload.scope === undefined ? '' : payload.scope;
  if (scope !== '' && scope !== 'all' && scope !== 'butler') return { error: 'history_search 的 scope 不对' };
  const layer: unknown = payload.layer === undefined ? '' : payload.layer;
  if (layer !== '' && !(SEARCH_LAYERS as readonly unknown[]).includes(layer)) return { error: 'history_search 的 layer 不对' };
  const status: unknown = payload.status === undefined ? '' : payload.status;
  if (status !== '' && !(SEARCH_STATUSES as readonly unknown[]).includes(status)) return { error: 'history_search 的 status 不对' };
  const time: unknown = payload.time === undefined ? '' : payload.time;
  if (time !== '' && !(SEARCH_TIME_RANGES as readonly unknown[]).includes(time)) return { error: 'history_search 的 time 不对' };
  const after: unknown = payload.after === undefined ? 0 : payload.after;
  if (typeof after !== 'number' || !Number.isInteger(after) || after < 0 || after > HISTORY_SEARCH_MAX_AFTER) {
    return { error: 'history_search 的 after 不对' };
  }
  const desk: unknown = payload.desk === undefined ? '' : payload.desk;
  if (desk !== '' && !(SEARCH_DESK_STATES as readonly unknown[]).includes(desk)) return { error: 'history_search 的 desk 不对' };
  const offset: unknown = payload.offset === undefined ? 0 : payload.offset;
  if (typeof offset !== 'number' || !Number.isInteger(offset) || offset < 0 || offset > HISTORY_SEARCH_OFFSET_MOST) {
    return { error: `history_search 的 offset 要是 0 到 ${HISTORY_SEARCH_OFFSET_MOST} 的整数` };
  }
  return {
    query: terms.map((t) => t.text).join(' '),
    ...(project ? { project_key: project as string } : {}),
    limit,
    ...(scope === 'butler' ? { scope: 'butler' as const } : {}),
    ...(layer && layer !== 'all' ? { layer: layer as SearchLayer } : {}),
    ...(status && status !== 'all' ? { status: status as SearchStatus } : {}),
    ...(time && time !== 'all' ? { time: time as SearchTimeRange } : {}),
    ...(after > 0 ? { after } : {}),
    ...(desk && desk !== 'all' ? { desk: desk as SearchDeskState } : {}),
    ...(offset > 0 ? { offset } : {}),
  };
}

/** v104：战报图一键发到飞书私聊：不带 topic_key、project_key，payload 只有 files，恰好一张 image/png、不超过 USAGE_REPORT_PNG_MAX_BYTES。
 *  传没传完、库里记的类型和大小由 workbench.outbox.ts 落库前查；文件头是不是 PNG、发到哪由 Covey 定（它只发用户和机器人的私聊） */
export function usageReportDmShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): UsageReportDmPayload | { error: string } {
  if (topicKey || projectKey) return { error: 'usage_report_dm 不带 topic_key、project_key' };
  const extra = Object.keys(payload).filter((k: string) => k !== 'files');
  if (extra.length) return { error: `usage_report_dm 不认识 ${extra[0]}` };
  if (!Array.isArray(payload.files) || payload.files.length !== 1) return { error: '一次只发一张战报图' };
  const d: Record<string, unknown> = obj(payload.files[0]);
  const id: string = str(d.id);
  const name: string = str(d.name);
  const size: number = num(d.size);
  if (!UPLOAD_ID.test(id)) return { error: '战报图的附件 id 不合法' };
  if (!name || Array.from(name).length > 200) return { error: '战报图的文件名不合法' };
  if (d.mime !== 'image/png') return { error: '战报图要是 PNG' };
  if (!Number.isInteger(size) || size <= 0 || size > USAGE_REPORT_PNG_MAX_BYTES) {
    return { error: `战报图不能超过 ${USAGE_REPORT_PNG_MAX_BYTES / 1024 / 1024} MB` };
  }
  return { files: [{ id, name, mime: 'image/png', size }] };
}

/** v35：取消一条定时回看：要 topic_key、不带 project_key，payload 只有 set_at（正数秒，Covey 核对是同一条才取消） */
export function revisitCancelShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { set_at: number } | { error: string } {
  if (!topicKey || projectKey) return { error: 'revisit_cancel 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'set_at')) return { error: 'revisit_cancel 只有 set_at' };
  const at: number | undefined = finite(payload.set_at);
  if (at === undefined || at <= 0) return { error: 'revisit_cancel 要预约时刻 set_at' };
  return { set_at: at };
}

const BG_ID_RE = /^bg-[0-9a-f]{6,16}$/u;

/** v77：停掉一条受管本机长命令：要 topic_key、不带 project_key，payload 只有 bg_id */
export function bgStopShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { bg_id: string } | { error: string } {
  if (!topicKey || projectKey) return { error: 'bg_stop 要 topic_key、不带 project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'bg_id')) return { error: 'bg_stop 只有 bg_id' };
  const id: string = str(payload.bg_id).trim();
  if (!BG_ID_RE.test(id)) return { error: 'bg_stop 的 bg_id 不合法' };
  return { bg_id: id };
}

const DRAFT_ID_RE = /^[0-9a-f]{32}$/u;
const DRAFT_DIGEST_RE = /^[0-9a-f]{12}$/u;

/** v79：网页确认代发草稿（发送/改后发送、不发送、选收件人、先问一句）：要 topic_key、不带 project_key */
export function ownerSendActShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): OwnerSendActPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'owner_send_act 要 topic_key、不带 project_key' };
  const draftId: string = str(payload.draft_id).trim();
  if (!DRAFT_ID_RE.test(draftId)) return { error: 'owner_send_act 的 draft_id 不合法' };
  const action: string = str(payload.action).trim();
  if (!(OWNER_SEND_ACTIONS as readonly string[]).includes(action)) {
    return { error: 'owner_send_act 的 action 只能是 send、drop、pick 或 ask' };
  }
  const allowed: readonly string[] = action === 'send'
    ? ['draft_id', 'action', 'text', 'digest']
    : action === 'pick'
      ? ['draft_id', 'action', 'pick']
      : action === 'ask'
        ? ['draft_id', 'action', 'words']
        : ['draft_id', 'action'];
  const extra: string | undefined = Object.keys(payload).find((k: string) => !allowed.includes(k));
  if (extra) return { error: `owner_send_act(${action}) 不认识 ${extra}` };
  if (action === 'drop') return { draft_id: draftId, action: 'drop' };
  if (action === 'pick') {
    const p: unknown = payload.pick;
    if (typeof p !== 'number' || !Number.isInteger(p) || p < 0 || p >= OWNER_SEND_PICKS_MAX) {
      return { error: `owner_send_act 的 pick 要是 0–${OWNER_SEND_PICKS_MAX - 1} 的整数` };
    }
    return { draft_id: draftId, action: 'pick', pick: p };
  }
  if (action === 'ask') {
    if (typeof payload.words !== 'string') return { error: 'owner_send_act(ask) 的 words 要是文字' };
    const words: string = payload.words.trim();
    if (!words) return { error: '先问一句的内容不能为空' };
    if (Array.from(words).length > OWNER_SEND_TEXT_MAX) return { error: `追问内容超过 ${OWNER_SEND_TEXT_MAX} 字` };
    return { draft_id: draftId, action: 'ask', words };
  }
  const digest: string = str(payload.digest).trim();
  if (!DRAFT_DIGEST_RE.test(digest)) return { error: 'owner_send_act(send) 要 12 位正文摘要 digest' };
  if (payload.text !== undefined) {
    if (typeof payload.text !== 'string') return { error: 'owner_send_act(send) 的 text 要是文字' };
    const text: string = payload.text.trim();
    if (!text) return { error: '正文不能为空' };
    if (Array.from(text).length > OWNER_SEND_TEXT_MAX) return { error: `正文超过 ${OWNER_SEND_TEXT_MAX} 字` };
    return { draft_id: draftId, action: 'send', digest, text };
  }
  return { draft_id: draftId, action: 'send', digest };
}

const AUTONOMY_PAYLOAD_MAX = 2000; // 一次托管改动最多一条时段，JSON 远小于这个

/** settings 的 what=autonomy（v101）形状不对时的原因，对了是 null：op 认得、整体不超长、要对象的是对象、开关是布尔 */
export function autonomySettingsError(payload: Record<string, unknown>): string | null {
  const op: string = str(payload.op);
  if (!(AUTONOMY_OPS as readonly string[]).includes(op)) return 'autonomy 的 op 不合法';
  if (JSON.stringify(payload).length > AUTONOMY_PAYLOAD_MAX) return 'autonomy 的内容太长';
  if (op === 'schedule_save' && (typeof payload.schedule !== 'object' || payload.schedule === null || Array.isArray(payload.schedule))) {
    return 'schedule_save 要 schedule';
  }
  if (op === 'schedule_remove' && !str(payload.id)) return 'schedule_remove 要 id';
  for (const key of ['confirm', 'allow_multi_q', 'allow_blocked', 'retroactive_stamp']) {
    if (payload[key] !== undefined && typeof payload[key] !== 'boolean') return `autonomy 的 ${key} 要是布尔`;
  }
  return null;
}

/** settings 发件的 what 和各自的字段；针对单个话题的设置操作（如切回原模型）允许附带 topic_key 以触发后端即时重推 */
export function checkSettings(payload: Record<string, unknown>, topicKey = ''): void {
  const what: string = str(payload.what);
  // 敏感词脱敏已下线（T947）：下线前画的旧页面还会发这两种
  if (what === 'redaction' || what === 'terms') throw new BadRequestException('敏感词脱敏已下线，这次没有改任何设置');
  if (!(SETTINGS_WHATS as readonly string[]).includes(what)) throw new BadRequestException('settings 的 what 不合法');
  if (topicKey) {
    if (!isId(topicKey)) throw new BadRequestException('settings 的 topic_key 不合法');
    if (what === 'row' && str(payload.kind) === 'bridge_worker_backup_restore' && str(payload.option) !== topicKey) {
      throw new BadRequestException('bridge_worker_backup_restore 的 topic_key 要与 option 一致');
    }
  }
  if (what === 'row') {
    if (!str(payload.kind)) throw new BadRequestException('row 要 kind');
    if (typeof payload.option !== 'string') throw new BadRequestException('row 要 option（可为空串）');
    if (payload.confirm !== undefined && typeof payload.confirm !== 'boolean') throw new BadRequestException('row 的 confirm 要是布尔');
  } else if (what === 'untrust') {
    if (!str(payload.key)) throw new BadRequestException('untrust 要 key');
  } else if (what === 'note') {
    if (!str(payload.workspace)) throw new BadRequestException('note 要 workspace');
    if (typeof payload.note !== 'string') throw new BadRequestException('note 要 note');
    if (Array.from(payload.note).length > 100) throw new BadRequestException('用途最多 100 字');
  } else if (what === 'group') {
    if (!str(payload.group)) throw new BadRequestException('group 要 group');
    if (typeof payload.on !== 'boolean') throw new BadRequestException('group 要 on（布尔）');
  } else if (what === 'free') {
    if (!str(payload.group)) throw new BadRequestException('free 要 group');
    if (payload.mode !== '' && payload.mode !== 'owner') throw new BadRequestException('free 的 mode 只能是空串或 owner');
  } else if (what === 'workspace_add') {
    const path: string = str(payload.path).trim();
    if (!path) throw new BadRequestException('workspace_add 要 path');
    if (path.length > 1000) throw new BadRequestException('path 最多 1000 字');
  } else if (what === 'workspace_remove') {
    if (!str(payload.workspace) || str(payload.workspace).length > 200) throw new BadRequestException('workspace_remove 要 workspace');
  } else if (what === 'workspace_prune' || what === 'refresh') {
    return;
  } else if (what === 'repos_set' || what === 'repos_add' || what === 'repos_remove' || what === 'worktrees_prune') {
    // v43：仓库页的操作（形状校验放在 workbench.memory-edit.ts，纯函数）
    const err: string | null = reposSettingsError(what, payload);
    if (err) throw new BadRequestException(err);
  } else if (what === 'device_add' || what === 'device_set' || what === 'device_remove' || what === 'device_check') {
    // v46：设备名单的操作（形状校验放在 workbench.memory-edit.ts，纯函数）
    const err: string | null = devicesSettingsError(what, payload);
    if (err) throw new BadRequestException(err);
  } else if (what === 'home_config' || what === 'home_file_save' || what === 'home_file_restore' || what === 'repo_rules_peek'
    || what === 'home_check' || what === 'home_set' || what === 'home_switch_cancel' || what === 'home_snapshot_peek') {
    // v52：主目录的操作；v54：换主目录；v55：历史里读快照全文（形状校验放在 workbench.memory-edit.ts，纯函数）
    const err: string | null = homeSettingsError(what, payload);
    if (err) throw new BadRequestException(err);
  } else if (what === 'role_rule_save' || what === 'role_rule_reset' || what === 'role_rule_restore') {
    // v57：管家、负责人规则后面的「我的追加」（形状校验放在 workbench.memory-edit.ts，纯函数）
    const err: string | null = roleRuleSettingsError(what, payload);
    if (err) throw new BadRequestException(err);
  } else if (what === 'node_add') {
    if (!/^[a-z][a-z0-9-]{0,23}$/u.test(str(payload.name))) throw new BadRequestException('名字要小写字母开头，只用小写字母、数字和 -，最多 24 个');
    if (payload.title !== undefined && (typeof payload.title !== 'string' || Array.from(payload.title).length > 40)) throw new BadRequestException('显示名最多 40 字');
    const ssh: string = str(payload.ssh).trim();
    if (!ssh) throw new BadRequestException('node_add 要 ssh');
    if (ssh.length > 200) throw new BadRequestException('ssh 最多 200 字');
  } else if (what === 'node_remove') {
    if (!str(payload.alias) || str(payload.alias).length > 24) throw new BadRequestException('node_remove 要 alias');
  } else if (what === 'proxy') {
    const op: string = str(payload.op);
    if (!(PROXY_OPS as readonly string[]).includes(op)) throw new BadRequestException('proxy 的 op 不合法');
    if (op === 'row') {
      if (!str(payload.kind) || str(payload.kind).length > 100) throw new BadRequestException('proxy row 要 kind');
      if (typeof payload.option !== 'string' || payload.option.length > 200) throw new BadRequestException('proxy row 要 option（可为空串）');
    } else if (op === 'pause' || op === 'resume' || op === 'remove') {
      if (!str(payload.contact) || str(payload.contact).length > 200) throw new BadRequestException(`proxy ${op} 要 contact`);
    } else if (op === 'add') {
      const query: string = str(payload.query).trim();
      const email: string = str(payload.email).trim();
      if (payload.group_members !== undefined && typeof payload.group_members !== 'boolean') {
        throw new BadRequestException('proxy add 的 group_members 要是布尔');
      }
      if (query) {
        if (query.length > 200) throw new BadRequestException('proxy add 的 query 最多 200 字');
      } else if (!email || email.length > 200 || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/u.test(email)) {
        throw new BadRequestException('proxy add 要 query 或 email');
      }
    }
  } else if (what === 'autonomy') {
    // v101：托管的 op；字段的取值范围由 Covey 校验（core/night_auto_advance.py edit），这里只核形状和大小
    const err: string | null = autonomySettingsError(payload);
    if (err) throw new BadRequestException(err);
  } else if (what === 'extension') {
    const section: string = str(payload.section).trim();
    const row: string = str(payload.row).trim();
    if (!section || section.length > 60) throw new BadRequestException('extension 要 section');
    if (!row || row.length > 60) throw new BadRequestException('extension 要 row');
    if (typeof payload.value !== 'string' || payload.value.length > 200) {
      throw new BadRequestException('extension 要 value（字符串，最多 200 字）');
    }
  }
}

/** 一条发件按 kind 核形状，不对抛 400；有几种会顺手理一下 payload（schedule_save 换成理过的、project_finish 补 project_key、memory_undo、recover 规整任务号） */
function checkTargetJobId(kind: string, payload: Record<string, unknown>): void {
  if (payload.target_job_id === undefined) return;
  const job: string = typeof payload.target_job_id === 'number' && Number.isInteger(payload.target_job_id)
    ? String(payload.target_job_id)
    : str(payload.target_job_id).trim();
  if (!/^[1-9]\d{0,11}$/u.test(job)) throw new BadRequestException(`${kind} 的 target_job_id 要是任务号`);
  payload.target_job_id = job;
}

export function checkOutbox(kind: string, payload: Record<string, unknown>, req: OutboxRequest): void {
  if (kind === 'settings') {
    checkSettings(payload, str(req.topic_key));
    return;
  }
  if (kind === 'memory_edit') {
    checkMemoryEdit(payload, req);
    return;
  }
  if (kind === 'upgrade') {
    // v39：检查更新、全部更新；能不能升级由 Covey 定（没有更新、正在升级、检出有改动都回 failed）
    const shape = upgradeShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'quota_refresh') {
    // v42：账号与额度的「刷新」；冷却、只有用户能点由 Covey 定
    const shape = quotaRefreshShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'quota_account') {
    // v109：账号与额度的手动切号、停用恢复、锁定只用、回到自动与单号探测；权限、防呆和冷却由 Covey 定
    const shape = quotaAccountShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape.payload);
    return;
  }
  if (kind === 'schedule_save') {
    // v48：建、改、停用、启用一条周期任务；最多几条、话题还在不在、只有用户能改由 Covey 定。存进发件箱的是理过的 payload
    const shape = scheduleSaveShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape.payload);
    return;
  }
  if (kind === 'schedule_remove') {
    // v48：删一条周期任务；已经没有了 Covey 也回 done
    const shape = scheduleRemoveShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'tidy_decide') {
    // v16：对整理专项的一条建议点「照办」或「不用」；不带 topic_key，payload 只有 proposal 和 choice
    if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('tidy_decide 不带 topic_key');
    if (Object.keys(payload).some((k: string) => k !== 'proposal' && k !== 'choice')) throw new BadRequestException('tidy_decide 只有 proposal 和 choice');
    if (!/^[A-Za-z0-9-]{1,64}$/u.test(str(payload.proposal))) throw new BadRequestException('tidy_decide 的 proposal 不合法');
    if (payload.choice !== 'ok' && payload.choice !== 'decline') throw new BadRequestException('tidy_decide 的 choice 只能是 ok 或 decline');
    return;
  }
  if (kind === 'launch') {
    if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('launch 不带 topic_key、project_key');
    const text: string = str(payload.text);
    if (!text.trim()) throw new BadRequestException('话不能为空');
    if (Array.from(text).length > 20000) throw new BadRequestException('话太长（最多 20000 字）');
    for (const k of ['model', 'effort'] as const) {
      const v: unknown = payload[k];
      if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException(`launch 的 ${k} 要是 1–200 字的文字`);
    }
    // v43：workspace、run_mode 可选（新 Covey 用 repos）；带了照旧校验
    if (payload.workspace !== undefined) {
      const v: unknown = payload.workspace;
      if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException('launch 的 workspace 要是 1–200 字的文字');
    }
    if (payload.run_mode !== undefined && !(LAUNCH_RUN_MODES as readonly string[]).includes(str(payload.run_mode))) throw new BadRequestException('launch 的 run_mode 要是 direct 或 worktree');
    const repoErr: string | null = launchReposError(payload.repos);
    if (repoErr) throw new BadRequestException(repoErr);
    // v43：执行设备（可选，只在多设备时网页才带）
    if (payload.device !== undefined && (typeof payload.device !== 'string' || Array.from(payload.device).length > 64)) throw new BadRequestException('device 要是最多 64 字的文字');
    if (payload.project_key !== undefined) {
      if (typeof payload.project_key !== 'string' || !PROJECT_ID.test(payload.project_key)) throw new BadRequestException('launch 的 project_key 格式不对');
    }
    if (payload.from_topic !== undefined) {
      const cleanFrom: string = typeof payload.from_topic === 'string' ? payload.from_topic.trim() : '';
      if (!BRANCH_TOPIC_KEY_RE.test(cleanFrom)) {
        throw new BadRequestException('launch 的 from_topic 格式不对');
      }
      payload.from_topic = cleanFrom;
    }
    if (payload.from_seq !== undefined) {
      if (!payload.from_topic) throw new BadRequestException('launch 带 from_seq 时必须带 from_topic');
      if (typeof payload.from_seq !== 'number' || !Number.isInteger(payload.from_seq) || payload.from_seq < 1 || payload.from_seq > 1_000_000) {
        throw new BadRequestException('launch 的 from_seq 要是正整数');
      }
    }
    if (payload.excerpt !== undefined) {
      if (!payload.from_topic) throw new BadRequestException('launch 带 excerpt 时必须带 from_topic');
      if (typeof payload.excerpt !== 'string' || payload.excerpt.includes('\0')) {
        throw new BadRequestException('launch 的 excerpt 要是纯文字');
      }
      const cleanExcerpt: string = payload.excerpt.trim();
      if (Array.from(cleanExcerpt).length > BRANCH_EXCERPT_MAX) {
        throw new BadRequestException(`launch 的 excerpt 最多 ${BRANCH_EXCERPT_MAX} 字`);
      }
      if (cleanExcerpt) payload.excerpt = cleanExcerpt;
      else delete payload.excerpt;
    }
    if (typeof payload.work_mode !== 'string' || Array.from(payload.work_mode).length > 200) throw new BadRequestException('launch 的 work_mode 要是文字（可为空）');
    return;
  }
  if (kind === 'switch') {
    // v20：话题页换配置，同飞书 🔁 换配置的“确认更换”；校验交给 Covey，这里只挡形状不对的
    if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('switch 要 topic_key、不带 project_key');
    // v112：负责人恢复跟随管家的设置，只带 follow: true；能不能做由 Covey 定（只对负责人）
    if (payload.follow === true) {
      if (Object.keys(payload).some((k: string) => k !== 'follow')) throw new BadRequestException('switch 带 follow: true 时不能再带别的');
      return;
    }
    if (payload.follow !== undefined && payload.follow !== false) throw new BadRequestException('switch 的 follow 只能是 true 或 false');
    {
      const v: unknown = payload.model;
      if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException('switch 的 model 要是 1–200 字的文字');
    }
    // v43：workspace、run_mode 可选；带了照旧校验
    if (payload.workspace !== undefined) {
      const v: unknown = payload.workspace;
      if (typeof v !== 'string' || !v || Array.from(v).length > 200) throw new BadRequestException('switch 的 workspace 要是 1–200 字的文字');
    }
    const repoErr: string | null = launchReposError(payload.repos);
    if (repoErr) throw new BadRequestException(repoErr);
    // v43：执行设备（可选，只在多设备时网页才带）
    if (payload.device !== undefined && (typeof payload.device !== 'string' || Array.from(payload.device).length > 64)) throw new BadRequestException('device 要是最多 64 字的文字');
    for (const k of ['effort', 'work_mode'] as const) {
      const v: unknown = payload[k];
      if (typeof v !== 'string' || Array.from(v).length > 200) throw new BadRequestException(`switch 的 ${k} 要是文字（可为空）`);
    }
    if (payload.run_mode !== undefined && !(LAUNCH_RUN_MODES as readonly string[]).includes(str(payload.run_mode))) throw new BadRequestException('switch 的 run_mode 要是 direct 或 worktree');
    if (payload.force !== undefined && typeof payload.force !== 'boolean') throw new BadRequestException('switch 的 force 要是布尔值');
    return;
  }
  if (kind === 'topic_rename') {
    const shape = topicRenameShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'topic_pin') {
    const shape = topicPinShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'topic_move') {
    const shape = topicMoveShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.project_key = shape.project_key;
    return;
  }
  if (kind === 'project_rename') {
    const shape = projectRenameShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.title = shape.title;
    return;
  }
  if (kind === 'project_avatar') {
    const shape = projectAvatarShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.avatar = shape.avatar;
    return;
  }
  if (kind === 'group_create') {
    const shape = groupCreateShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.name = shape.name;
    payload.topic_keys = shape.topic_keys;
    return;
  }
  if (kind === 'group_upgrade') {
    const bad: string | null = groupUpgradeShape(payload, str(req.topic_key), str(req.project_key));
    if (bad) throw new BadRequestException(bad);
    return;
  }
  if (kind === 'group_downgrade' || kind === 'group_dissolve') {
    // v112：降为分组、解散分组；能不能做由 Covey 按记录定（解散只对分组）
    const bad: string | null = projectOpShape(kind, payload, str(req.topic_key), str(req.project_key));
    if (bad) throw new BadRequestException(bad);
    return;
  }
  if (kind === 'sidebar_prefs') {
    const bad: string | null = sidebarPrefsShape(payload, str(req.topic_key), str(req.project_key));
    if (bad) throw new BadRequestException(bad);
    return;
  }
  if (kind === 'topic_desk') {
    const shape = topicDeskShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.state = shape.state;
    return;
  }
  if (kind === 'mark_unseen') {
    const bad: string | null = markUnseenShape(payload, str(req.topic_key), str(req.project_key));
    if (bad) throw new BadRequestException(bad);
    return;
  }
  if (kind === 'topic_custody') {
    const shape = topicCustodyShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'topic_autonomy' || kind === 'project_autonomy') {
    const shape = autonomyShape(kind, payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    return;
  }
  if (kind === 'usage_report_dm') {
    // v104：存进发件箱的是理过的 files（只留 id、name、mime、size）
    const shape = usageReportDmShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.files = shape.files;
    return;
  }
  if (kind === 'history_search') {
    // v105：存进发件箱的是理过的 payload（拆好的词、默认的 limit），同一句搜索才比得出是同一单
    const shape = historySearchShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'topic_fetch') {
    // v68：把历史话题目录里的老话题取回网页；话题网页上本来就没有，是不是你的由 Covey 核
    if (!str(req.topic_key) || str(req.project_key)) throw new BadRequestException('topic_fetch 要 topic_key、不带 project_key');
    if (Object.keys(payload).length) throw new BadRequestException('topic_fetch 的 payload 要是空的');
    return;
  }
  if (kind === 'steps_fetch') {
    // v70：按需拉取某一轮的完整执行步骤与进展说明（只读）
    const shape = stepsFetchShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.job_id = shape.job_id;
    return;
  }
  if (kind === 'artifact_fetch') {
    // v88：按需打开一轮的某个产物（只读）；文件由 Covey 按任务自己的产物清单反查，这里只挡形状不对的
    const shape = artifactFetchShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'im_assist') {
    // v93：聊天区的只读 AI 辅助；Covey 答一次、经回执 data 返回，不写记录。存进发件箱的是理过的 payload
    const shape = imAssistShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'branch_distill') {
    const shape = branchDistillShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'branch_merge') {
    const shape = branchMergeShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'branch_discard') {
    const shape = branchDiscardShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'share_doc') {
    // v71：把选中对话导出为飞书云文档
    const shape = shareDocShape(payload, str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.title = shape.title;
    payload.markdown = shape.markdown;
    return;
  }
  if (kind === 'dismiss') {
    if (!str(req.topic_key)) throw new BadRequestException('dismiss 要 topic_key');
    if (Object.keys(payload).length) throw new BadRequestException('dismiss 的 payload 要是空的');
    return;
  }
  if (kind === 'tidy') {
    // 整理专项：scope 为空就是整理全部，也可以是专项 id 或一个词
    if (payload.scope !== undefined && typeof payload.scope !== 'string') throw new BadRequestException('tidy 的 scope 要是文字');
    if (str(payload.scope).length > 200) throw new BadRequestException('scope 太长');
    return;
  }
  if (kind === 'forget') {
    if (!str(req.project_key) || !str(payload.entry_id)) throw new BadRequestException('forget 要 project_key 和 entry_id');
    return;
  }
  if (kind === 'reopen') {
    if (!str(req.project_key)) throw new BadRequestException('reopen 要 project_key');
    return;
  }
  if (kind === 'project_finish' || kind === 'project_stop') {
    // v34：专项的收尾、停止，同飞书专项卡、停住卡上的按钮；能不能做由 Covey 按专项记录和守卫定
    const bad: string | null = projectOpShape(kind, payload, str(req.topic_key), str(req.project_key));
    if (bad) throw new BadRequestException(bad);
    payload.project_key = str(req.project_key);
    return;
  }
  if (kind === 'memory_undo') {
    // v34：撤销刚记下的一条记忆，同答案卡上的「不对」
    const shape = memoryUndoShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.job_id = shape.job_id;
    payload.entry_id = shape.entry_id;
    return;
  }
  if (kind === 'revisit_cancel') {
    // v35：取消话题的定时回看；set_at 是约下它的时刻，Covey 只取消同一条
    const shape = revisitCancelShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.set_at = shape.set_at;
    return;
  }
  if (kind === 'bg_stop') {
    // v77：停掉话题的一条受管本机长命令（外部 watch 由 Covey 侧与 can_stop 双重拒绝）
    const shape = bgStopShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.bg_id = shape.bg_id;
    return;
  }
  if (kind === 'owner_send_act') {
    // v79：在网页上确认代发草稿（发送/改后发送、不发送、选收件人、先问一句）
    const shape = ownerSendActShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'plugin_op') {
    // v80：插件中心只读拉取与管理操作（不绑定话题或专项）
    const shape = pluginOpShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'note_op') {
    // v82：旁栏精读笔记读写与飞书云文档同步（按 scope 严格绑定 topic_key 或 project_key）
    const shape = noteOpShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'browser_op') {
    // v94：网页签对话题页面的操作（看进度续约、接管、交还附言、回答确认、点击按键整段发字）
    const shape = browserOpShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    for (const k of Object.keys(payload)) delete payload[k];
    Object.assign(payload, shape);
    return;
  }
  if (kind === 'recover') {
    // v33：没成功的一轮上的按钮（检查并继续、现在重试、看原因、拆小再试、停止自动重试），同任务卡上点同名按钮；能不能做由 Covey 按记录定
    const shape = recoverShape(payload, str(req.topic_key), str(req.project_key));
    if ('error' in shape) throw new BadRequestException(shape.error);
    payload.job_id = shape.job_id;
    return;
  }
  const hasSayTargetRoom: boolean = kind === 'say'
    && payload.target_room !== undefined
    && payload.target_room !== null
    && payload.target_room !== '';
  if (!str(req.topic_key) && !hasSayTargetRoom) throw new BadRequestException(`${kind} 要 topic_key`);
  if (kind === 'seen') return;
  if (kind === 'stop') {
    // v31：带 collab 时只停这次协作排队和在跑的咨询轮；v72：带 job_id 时只撤回未开始的排队任务
    if (payload.collab !== undefined && !isId(payload.collab)) throw new BadRequestException('stop 的 collab 不合法');
    if (payload.job_id !== undefined) {
      const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
      if (!/^[1-9]\d{0,11}$/u.test(job)) throw new BadRequestException('stop 的 job_id 要是任务号');
      payload.job_id = job;
    }
    checkTargetJobId('stop', payload);
    return;
  }
  if (kind === 'queue_edit') {
    const job: string = typeof payload.job_id === 'number' && Number.isInteger(payload.job_id) ? String(payload.job_id) : str(payload.job_id).trim();
    if (!/^[1-9]\d{0,11}$/u.test(job)) throw new BadRequestException('queue_edit 的 job_id 要是任务号');
    if (typeof payload.text !== 'string') throw new BadRequestException('queue_edit 的 text 要是文字');
    if (payload.text.trim().length > 20000) throw new BadRequestException('queue_edit 的内容超过 20000 字上限');
    payload.job_id = job;
    payload.text = payload.text.trim();
    return;
  }
  if (kind === 'say') {
    const files: SayFile[] = sayFiles(payload.files);
    const reuse: string[] = sayReuseImages(payload.reuse_images);
    if (reuse.length) payload.reuse_images = reuse;
    if (!str(payload.text).trim() && !files.length && !reuse.length) throw new BadRequestException('话不能为空');
    if (payload.delivery !== undefined && payload.delivery !== 'steer' && payload.delivery !== 'queue') {
      throw new BadRequestException('say 的 delivery 只能是 steer 或 queue');
    }
    // v106：只对插件会话里开的直答话题有意义（同时发回原会话）；不是布尔就拒，false 和缺省一样，去掉不带给 Covey
    if (payload.reply_external !== undefined && typeof payload.reply_external !== 'boolean') {
      throw new BadRequestException('reply_external 要是布尔');
    }
    if (payload.reply_external === false) delete payload.reply_external;
    checkTargetJobId('say', payload);
    if (payload.panel_origin !== undefined) sayPanelOrigin(payload, str(req.topic_key));
    sayRouting(payload, str(req.topic_key));
    return;
  }
  if (kind !== 'answer') return;
  if (payload.from_project_inline !== undefined && typeof payload.from_project_inline !== 'boolean') {
    throw new BadRequestException('answer 的 from_project_inline 要是 true 或 false');
  }
  // 自动推进了的问题卡上的「停下来」「改选」：只看 token，能不能停、改由 Covey 定
  if ((payload.stop_auto === true || payload.override_auto === true) && str(payload.token)) return;
  if (!str(payload.token)) throw new BadRequestException('answer 要 token');
  // 不处理、撤销不处理和「先等我」暂停夜间自动推进只看 token，不带附件
  if (payload.aside === true || payload.restore === true || payload.hold_auto === true) return;
  // v100：回答可带附件，形状和上限同 say 的；附件存不存在、传没传完由 workbench.outbox.ts 落库前查
  const files: SayFile[] = sayFiles(payload.files);
  const reuse: string[] = sayReuseImages(payload.reuse_images);
  if (reuse.length) payload.reuse_images = reuse;
  const attached: boolean = files.length > 0 || reuse.length > 0;
  // 一键「交给你定」不要求先选答案或写补充说明
  if (payload.delegate === true) return;
  const note: string = str(payload.note).trim();
  // skip：只交补充说明（或只交附件）；ask 是 v29 前的网页发的“先问一句”，Covey 按 skip 处理
  if (payload.skip === true || payload.ask === true) {
    if (!note && !attached) throw new BadRequestException('补充说明是空的：写上你想说的再提交');
    return;
  }
  const answers: unknown = payload.answers;
  if (answers !== undefined && (answers === null || typeof answers !== 'object' || Array.isArray(answers))) {
    throw new BadRequestException('answers 要是“题目 id → 回答”的对象');
  }
  // 提交回答：带了补充说明时没答的题算不回答，answers 可以为空（Covey v29）；只带附件时单题以附件作答（Covey v100，几道题的由 Covey 拒）
  if (!note && !attached && (!answers || !Object.keys(answers as Record<string, unknown>).length)) {
    throw new BadRequestException('先答题，或写上补充说明再提交');
  }
}
