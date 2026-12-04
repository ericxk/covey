/* 数据约定 v66：负责人资料、网页新建专项、讨论组。发件 project_create、lead_profile_set、discuss_* 的 payload 形状校验（能不能做、
 * 成员是不是这个讨论组的、专项开满没有由 Covey 定），以及 Covey 推来的设置条目 discussions、discussion:<id> 理成页面要的形状
 * （形状不对当没推过）。纯函数，单测在 scripts/discussions.test.mjs。 */
import {
  DISCUSSION_ID_RE,
  DISCUSSION_LIMITS,
  DISCUSSION_MEMBER_RE,
  DISCUSSION_STATES,
  LEAD_AVATAR_RE,
  LEAD_PROFILE_LIMITS,
  PROJECT_CREATE_LIMITS,
  type DiscussionsData,
  type DiscussionView,
  type LeadProfile,
  type SayFile,
} from '@shared/api.interface';
import { isObj, obj } from './workbench.util';

type Shape = { payload: Record<string, unknown> } | { error: string };

const chars = (s: string): number => Array.from(s).length;
/** 名字、职责、标题这类一行字：空白并成一个空格（同 Covey core/projects.py checked_profile） */
const oneLine = (s: string): string => s.split(/\s+/u).filter(Boolean).join(' ');
const PROFILE_KEYS = ['name', 'avatar', 'persona', 'scope', 'standing'] as const;
const unknownKey = (payload: Record<string, unknown>, known: readonly string[]): string =>
  Object.keys(payload).find((k: string) => !known.includes(k)) ?? '';

/** 负责人资料的几项（都可选）：文字有上限，名字不能有「」和换行，头像是名字或图片 key 的形状，standing 是真假 */
export function profileShape(v: unknown): { profile: Partial<LeadProfile> } | { error: string } {
  if (!isObj(v)) return { error: 'profile 要是对象' };
  const raw: Record<string, unknown> = obj(v);
  const extra: string = unknownKey(raw, PROFILE_KEYS);
  if (extra) return { error: `负责人资料没有 ${extra} 这一项` };
  const out: Partial<LeadProfile> = {};
  for (const key of ['name', 'scope', 'persona'] as const) {
    if (raw[key] === undefined) continue;
    if (typeof raw[key] !== 'string') return { error: `${key} 要是文字` };
    const text: string = key === 'persona' ? (raw[key] as string).trim() : oneLine(raw[key] as string);
    if (chars(text) > LEAD_PROFILE_LIMITS[key]) return { error: `${key} 最多 ${LEAD_PROFILE_LIMITS[key]} 个字` };
    if (key === 'name' && /[「」\n\r\t]/u.test((raw[key] as string).trim())) return { error: '名字里不能有「」或换行' };
    out[key] = text;
  }
  if (raw.avatar !== undefined) {
    if (typeof raw.avatar !== 'string') return { error: 'avatar 要是文字' };
    const avatar: string = raw.avatar.trim();
    if (avatar && !LEAD_AVATAR_RE.test(avatar)) return { error: '头像要是内置头像的名字，或飞书的图片 key' };
    out.avatar = avatar;
  }
  if (raw.standing !== undefined) {
    if (typeof raw.standing !== 'boolean') return { error: 'standing 要是 true 或 false' };
    out.standing = raw.standing;
  }
  return { profile: out };
}

/** 快照里专项条目的 lead_profile（Covey 推来的，core/projects.py lead_profile 的五项）：文字按上限截、standing 是真假；
 *  不是对象（旧 Covey 没推）就是 undefined，页面照旧用专项名和专项的头像 */
export function leadProfileOf(v: unknown): LeadProfile | undefined {
  if (!isObj(v)) return undefined;
  const raw: Record<string, unknown> = obj(v);
  const text = (k: 'name' | 'scope' | 'persona'): string =>
    (typeof raw[k] === 'string' ? Array.from((raw[k] as string).trim()).slice(0, LEAD_PROFILE_LIMITS[k]).join('') : '');
  const avatar: string = typeof raw.avatar === 'string' && LEAD_AVATAR_RE.test(raw.avatar) ? raw.avatar : '';
  return { name: text('name'), avatar, persona: text('persona'), scope: text('scope'), standing: raw.standing === true };
}

/** project_create：不带 topic_key、project_key；name 必填，goal、profile 可选 */
export function projectCreateShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): Shape {
  if (topicKey || projectKey) return { error: 'project_create 不带 topic_key、project_key' };
  const extra: string = unknownKey(payload, ['name', 'goal', 'profile']);
  if (extra) return { error: `project_create 不认识 ${extra}` };
  if (typeof payload.name !== 'string' || !oneLine(payload.name)) return { error: '专项要有名字' };
  const name: string = oneLine(payload.name);
  if (chars(name) > PROJECT_CREATE_LIMITS.name) return { error: `专项名最多 ${PROJECT_CREATE_LIMITS.name} 个字` };
  if (payload.goal !== undefined && typeof payload.goal !== 'string') return { error: 'goal 要是文字' };
  const goal: string = typeof payload.goal === 'string' ? payload.goal.trim() : '';
  if (chars(goal) > PROJECT_CREATE_LIMITS.goal) return { error: `目标最多 ${PROJECT_CREATE_LIMITS.goal} 个字` };
  const out: Record<string, unknown> = { name, ...(goal ? { goal } : {}) };
  if (payload.profile !== undefined) {
    const shaped = profileShape(payload.profile);
    if ('error' in shaped) return shaped;
    out.profile = shaped.profile;
  }
  return { payload: out };
}

/** lead_profile_set：要 project_key、不带 topic_key；payload 只有 profile，至少一项 */
export function leadProfileSetShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): Shape {
  if (!projectKey || topicKey) return { error: 'lead_profile_set 要 project_key、不带 topic_key' };
  const extra: string = unknownKey(payload, ['profile', 'project_key']);
  if (extra) return { error: `lead_profile_set 不认识 ${extra}` };
  const shaped = profileShape(payload.profile);
  if ('error' in shaped) return shaped;
  if (!Object.keys(shaped.profile).length) return { error: '没有要改的负责人资料' };
  return { payload: { profile: shaped.profile } };
}

function membersShape(v: unknown): string[] | string {
  if (!Array.isArray(v) || !v.length || v.length > DISCUSSION_LIMITS.members) return `members 要是 1–${DISCUSSION_LIMITS.members} 位成员的 key`;
  if (!v.every((k: unknown) => typeof k === 'string' && DISCUSSION_MEMBER_RE.test(k))) return 'members 里的 key 要是专项 id 或 butler';
  if (new Set(v).size !== v.length) return 'members 里有重复的成员';
  return v as string[];
}

function titleShape(v: unknown): string | { error: string } {
  if (typeof v !== 'string') return { error: 'title 要是文字' };
  const title: string = oneLine(v);
  return chars(title) > DISCUSSION_LIMITS.title ? { error: `讨论组名最多 ${DISCUSSION_LIMITS.title} 个字` } : title;
}

const discussionId = (payload: Record<string, unknown>): string =>
  typeof payload.discussion === 'string' && DISCUSSION_ID_RE.test(payload.discussion) ? payload.discussion : '';

/** discuss_* 的 payload（都不带 topic_key、project_key）。discuss_say 的 files 由调用方先按 say 的规矩核过（workbench.outbox-check.ts sayFiles）再传进来 */
export function discussionShape(kind: string, payload: Record<string, unknown>, topicKey: string, projectKey: string, files: SayFile[] = []): Shape {
  if (topicKey || projectKey) return { error: `${kind} 不带 topic_key、project_key` };
  if (kind === 'discuss_create') {
    const extra: string = unknownKey(payload, ['title', 'members', 'host']);
    if (extra) return { error: `discuss_create 不认识 ${extra}` };
    const members = membersShape(payload.members);
    if (typeof members === 'string') return { error: members };
    const title = payload.title === undefined ? '' : titleShape(payload.title);
    if (typeof title !== 'string') return title;
    if (payload.host !== undefined && (typeof payload.host !== 'string' || !members.includes(payload.host))) return { error: '牵头人要是成员之一' };
    return { payload: { title, members, ...(payload.host ? { host: payload.host } : {}) } };
  }
  if (kind === 'discuss_stop' && payload.room === true) {
    if (Object.keys(payload).some((k: string) => k !== 'room')) return { error: '停大厅的接力只带 room' };
    return { payload: { room: true } };
  }
  const id: string = discussionId(payload);
  if (!id) return { error: `${kind} 要讨论组 id（discussion）` };
  if (kind === 'discuss_remove' || kind === 'discuss_stop') {
    if (Object.keys(payload).some((k: string) => k !== 'discussion')) return { error: `${kind} 只带 discussion` };
    return { payload: { discussion: id } };
  }
  if (kind === 'discuss_update') {
    const extra: string = unknownKey(payload, ['discussion', 'title', 'members', 'host', 'state']);
    if (extra) return { error: `discuss_update 不认识 ${extra}` };
    const out: Record<string, unknown> = { discussion: id };
    if (payload.title !== undefined) {
      const title = titleShape(payload.title);
      if (typeof title !== 'string') return title;
      out.title = title;
    }
    if (payload.members !== undefined) {
      const members = membersShape(payload.members);
      if (typeof members === 'string') return { error: members };
      out.members = members;
    }
    if (payload.host !== undefined) {
      if (typeof payload.host !== 'string' || !DISCUSSION_MEMBER_RE.test(payload.host)) return { error: 'host 要是成员 key' };
      out.host = payload.host;
    }
    if (payload.state !== undefined) {
      if (!(DISCUSSION_STATES as readonly unknown[]).includes(payload.state)) return { error: 'state 要是 active 或 stopped' };
      out.state = payload.state;
    }
    if (Object.keys(out).length === 1) return { error: '没有要改的' };
    return { payload: out };
  }
  if (kind === 'discuss_reassign') {
    const extra: string = unknownKey(payload, ['discussion', 'message_id', 'member']);
    if (extra) return { error: `discuss_reassign 不认识 ${extra}` };
    if (typeof payload.member !== 'string' || !DISCUSSION_MEMBER_RE.test(payload.member)) return { error: '改派要选一位成员' };
    if (typeof payload.message_id !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/u.test(payload.message_id)) return { error: '改派要说是哪条消息（message_id）' };
    return { payload: { discussion: id, message_id: payload.message_id, member: payload.member } };
  }
  if (kind === 'discuss_say') {
    const extra: string = unknownKey(payload, ['discussion', 'text', 'mentions', 'quote', 'files']);
    if (extra) return { error: `discuss_say 不认识 ${extra}` };
    if (payload.text !== undefined && typeof payload.text !== 'string') return { error: 'text 要是文字' };
    const text: string = typeof payload.text === 'string' ? payload.text : '';
    if (!text.trim() && !files.length) return { error: '话不能为空' };
    if (chars(text) > DISCUSSION_LIMITS.text) return { error: `话太长（超过 ${DISCUSSION_LIMITS.text} 字）` };
    const out: Record<string, unknown> = { discussion: id, text, ...(files.length ? { files } : {}) };
    if (payload.mentions !== undefined) {
      const mentions = payload.mentions === null || (Array.isArray(payload.mentions) && !payload.mentions.length) ? [] : membersShape(payload.mentions);
      if (typeof mentions === 'string') return { error: mentions.replace('members', 'mentions') };
      if (mentions.length) out.mentions = mentions;
    }
    if (payload.quote !== undefined) {
      const quote: Record<string, unknown> = obj(payload.quote);
      if (typeof quote.message_id !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/u.test(quote.message_id)) return { error: 'quote 要带被引用消息的 message_id' };
      out.quote = { message_id: quote.message_id };
    }
    return { payload: out };
  }
  return { error: `不认识的操作：${kind}` };
}

/* ---- 推来的设置条目：Covey 的 app/web/web_discussions.py 写的形状，主干的几项不对就当没推过 ---- */

/** 设置条目 discussions：on、baton 是真假，candidates、items 是数组，room 是对象 */
export function discussionsOf(v: unknown): DiscussionsData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  if (typeof d.on !== 'boolean' || typeof d.baton !== 'boolean' || !Array.isArray(d.candidates) || !Array.isArray(d.items) || !isObj(d.room)) return undefined;
  return d as unknown as DiscussionsData;
}

/** 设置条目 discussion:<id>：discussion 是对象（带 id），timeline、chains 是数组 */
export function discussionOf(v: unknown): DiscussionView | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const head: Record<string, unknown> = obj(d.discussion);
  if (typeof head.id !== 'string' || !DISCUSSION_ID_RE.test(head.id) || !Array.isArray(d.timeline) || !Array.isArray(d.chains)) return undefined;
  return d as unknown as DiscussionView;
}
