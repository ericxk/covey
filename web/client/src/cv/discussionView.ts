/** 讨论组（数据约定 v66，docs/web.md）在网页上怎么画、怎么发：入口开不开、状态词、认领标签、接力进度、@ 成员的顺序和几个操作的 payload。
 *  纯函数，单测在 scripts/discussion-view.test.mjs。讨论组是用户拉几位负责人（可以再加管家）一起聊的会话（docs/glossary.md 讨论组），
 *  和侧栏「群聊」（飞书群里 @ 机器人开的话题）不是一回事。 */
import type {
  BatonChain,
  DiscussionClaim,
  DiscussionLine,
  DiscussionMember,
  DiscussionSayPayload,
  DiscussionSummary,
  DiscussionSwitches,
  DiscussionUpdatePayload,
  DiscussionView,
  QuestionView,
  SnapshotResponse,
  SnapshotTopic,
} from '@shared/api.interface';
import { DISCUSSION_ID_RE, DISCUSSION_LIMITS } from '@shared/api.interface';
import { BATON_MAX } from '@shared/collab';
import { canDo } from './webOps';

export const discussionTo = (id: string): string => `/discussions/${id}`;

/** 侧栏的讨论组一节、「新建讨论组」画不画：讨论组开着（设置快照 discussions.on），Covey 也认 discuss_create */
export const discussionsOn = (sw: DiscussionSwitches | undefined, ops: readonly string[] | undefined): boolean =>
  !!sw?.on && canDo(ops, 'discuss_create');

/** 接力还在走（在跑、排着） */
export const chainLive = (c: BatonChain | null | undefined): boolean => !!c && (c.state === 'running' || c.state === 'waiting');

/** 一个讨论组的状态：tone 是侧栏状态点的颜色（同 ToneKey），word 是顶栏和侧栏写的词 */
export interface DiscussionState {
  tone: 'running' | 'waiting' | 'cancelled' | 'idle';
  word: string;
}

/** 暂停（用户点的）＞ 接力在走 ＞ 这一轮到上限停在那里（你回一句接着来）＞ 开着 */
export function stateOf(d: Pick<DiscussionSummary, 'state' | 'baton' | 'round'>): DiscussionState {
  if (d.state === 'stopped') return { tone: 'cancelled', word: '已暂停' };
  if (chainLive(d.baton)) return { tone: 'running', word: '接力中' };
  if (d.round.state === 'paused' || d.baton?.state === 'paused') return { tone: 'waiting', word: '到上限，等你回' };
  return { tone: 'idle', word: '开着' };
}

/** 成员 key → 名字（不在讨论组里的退回 key：改名、移出后旧消息照样画得出来） */
export function namer(members: readonly DiscussionMember[]): (key: string) => string {
  const m = new Map<string, string>(members.map((x: DiscussionMember) => [x.key, x.name]));
  return (key: string): string => m.get(key) ?? (key === 'butler' ? '管家' : key);
}

/** 侧栏一行的第二行：最后一句（谁：说了什么），没人说过话时写成员 */
export function previewOf(d: DiscussionSummary): string {
  if (d.last?.text) return `${d.last.name ? `${d.last.name}：` : ''}${d.last.text.replace(/\s+/gu, ' ')}`;
  return d.members.map((m: DiscussionMember) => m.name).join('、');
}

/* ---- 认领 ---- */

const LAYER: Record<DiscussionClaim['by'], string> = { rule: '规则', router: '认领路由', fallback: '牵头人兜底', reassigned: '已改派' };

/** 把握：0~1 写成百分数；没问模型是空串 */
export const sureWords = (c: number | null | undefined): string => (typeof c === 'number' && Number.isFinite(c) ? `把握 ${Math.round(c * 100)}%` : '');

export interface ClaimTag {
  by: DiscussionClaim['by'];
  /** 规则、认领路由、牵头人兜底、已改派 */
  layer: string;
  /** 接的人，按顺序：“A → B”；空是谁都不用回 */
  to: string;
  /** 把握 82%（只有认领路由有） */
  sure: string;
  /** 一句原因（Covey 给的原话） */
  reason: string;
  /** 改派过几次（展开看之前的决定） */
  before: number;
}

export function claimTag(c: DiscussionClaim, name: (key: string) => string): ClaimTag {
  return {
    by: c.by,
    layer: LAYER[c.by] ?? c.by,
    to: c.members.length ? c.members.map(name).join(' → ') : '谁都不用回',
    sure: c.by === 'router' ? sureWords(c.confidence) : '',
    // 改派时 Covey 记的原因是“owner 改派”这样的内部写法：界面上写成人话
    reason: c.by === 'reassigned' && /^[a-z_]+ 改派$/u.test(c.reason) ? '你改派的' : c.reason,
    before: c.previous.length,
  };
}

/** 改派之前的几次决定，最早的在前，一条一行：“认领路由 · A · 把握 55% · 原因” */
export function previousLines(c: DiscussionClaim, name: (key: string) => string): string[] {
  return c.previous.map((p) => {
    const layer: string = LAYER[p.by as DiscussionClaim['by']] ?? p.by;
    const to: string = p.members.length ? p.members.map(name).join(' → ') : '谁都不用回';
    return [layer, to, sureWords(p.confidence), p.reason].filter(Boolean).join(' · ');
  });
}

/** 能改派给谁：讨论组里现在接它的那几位以外的成员（只剩一位时也可以改派给它自己以外的） */
export const reassignChoices = (c: DiscussionClaim, members: readonly DiscussionMember[]): DiscussionMember[] =>
  members.filter((m: DiscussionMember) => !(c.members.length === 1 && c.members[0] === m.key));

/* ---- 接力 ---- */

export interface ChainProgress {
  /** 已经接完（回了、没接上、跳过）的段数 */
  done: number;
  /** 一共几位（按点的顺序，转交多出来的也算） */
  total: number;
  /** 现在轮到谁（成员 key），没有是空串 */
  now: string;
  /** 后面还排着谁 */
  next: string[];
}

export function chainProgress(c: BatonChain): ChainProgress {
  const total: number = Math.max(c.order.length, c.legs.length);
  const done: number = c.legs.filter((l) => l.state !== 'queued').length;
  const cur = c.legs.find((l) => l.state === 'queued');
  const now: string = chainLive(c) ? cur?.member ?? c.order[done] ?? '' : '';
  const reached = new Set<string>(c.legs.map((l) => l.member));
  return { done, total, now, next: c.order.filter((k: string) => !reached.has(k)) };
}

/** 每条接力一共几位（chain id → 位数），成员回复上的接力提示用 */
export const chainSizes = (chains: readonly BatonChain[]): Map<string, number> =>
  new Map<string, number>(chains.map((c: BatonChain) => [c.id, Math.max(c.order.length, c.legs.length)]));

/** 讨论组页现在在走的那条接力（最新的一条在跑或排着的），没有是 null */
export const liveChain = (v: Pick<DiscussionView, 'chains'>): BatonChain | null =>
  [...v.chains].reverse().find(chainLive) ?? null;

/** 大厅在走的接力（discussions.room.chains） */
export const roomLive = (chains: readonly BatonChain[] | undefined): BatonChain[] => (chains ?? []).filter(chainLive);

/** 轮次停住的那一句：hops、member_limit、round_limit 照 Covey 的说法写；stopped 写谁停的 */
export function roundWords(v: Pick<DiscussionView, 'round'>, name: (key: string) => string): string {
  const r = v.round;
  if (r.state === 'paused') {
    if (r.reason === 'hops') return `负责人之间这一轮已经接了 ${r.hops} 次，先停在这里：你回一句就接着来`;
    if (r.reason === 'member_limit') {
      const most = [...r.speaks].sort((a, b) => b.times - a.times)[0];
      return `${most ? `${name(most.member)} ` : '有一位'}这一轮已经说了 ${most?.times ?? r.limits.per_member} 次，先停在这里：你回一句就接着来`;
    }
    return `这一轮负责人们已经说了 ${r.total} 次，先停在这里：你回一句就接着来`;
  }
  return '';
}

/* ---- 时间线 ---- */

/** 一行成员回复上的接力提示：“接力第 2 位”，转交的加“转交”，没接上、超时的也写上。total 是那条接力一共几位：
 *  只有一位接的不写（每条消息都走接力，一位时写出来是噪音）；那条接力已经不在 chains 里（太旧）时照写 */
export function legWords(l: DiscussionLine['leg'], total?: number): string {
  if (!l || (total !== undefined && total <= 1)) return '';
  return `接力第 ${l.index + 1} 位${l.hop ? ' · 转交' : ''}${l.state === 'failed' ? ' · 没接上' : l.state === 'expired' ? ' · 超时' : ''}`;
}

/** 引用一条消息时输入框上写的：“引用 A：前 60 个字” */
export const quoteWords = (l: Pick<DiscussionLine, 'name' | 'text'>): string =>
  `${l.name || '这条'}：${l.text.replace(/\s+/gu, ' ').slice(0, 60)}${Array.from(l.text).length > 60 ? '…' : ''}`;

/* ---- @ 成员 ---- */

/** @ 最多几位（同大厅依次接手的上限） */
export const MENTION_MAX = BATON_MAX;

/** 正文里点到的成员（按第一次插入的先后），只认这个讨论组的成员 */
export const memberPicks = (picks: readonly string[], members: readonly DiscussionMember[]): string[] =>
  picks.filter((k: string, i: number) => picks.indexOf(k) === i && members.some((m: DiscussionMember) => m.key === k));

/** @ 候选：按打的字找名字、专项名、职责 */
export function searchMembers(members: readonly DiscussionMember[], q: string, except: readonly string[] = []): DiscussionMember[] {
  const s: string = q.trim().toLowerCase();
  return members.filter((m: DiscussionMember) => !except.includes(m.key)
    && (!s || m.name.toLowerCase().includes(s) || m.project.toLowerCase().includes(s) || m.scope.toLowerCase().includes(s)));
}

/** 发出前就拦下的原因：点了超过 4 位；放行是空串 */
export const mentionBlocked = (picks: readonly string[]): string =>
  picks.length > MENTION_MAX ? `一次最多点 ${MENTION_MAX} 位依次接手，这次点了 ${picks.length} 位：先少点几位` : '';

/** discuss_say 的 payload：mentions 按点的顺序（没点就不带，走认领），引用了才带 quote，有附件才带 files */
export function sayPayload(id: string, text: string, picks: readonly string[], quote: string | null, files: DiscussionSayPayload['files'] = []): DiscussionSayPayload {
  return {
    discussion: id,
    text: text.trim(),
    ...(picks.length ? { mentions: [...picks] } : {}),
    ...(quote ? { quote: { message_id: quote } } : {}),
    ...(files && files.length ? { files } : {}),
  };
}

/* ---- 建组、管理 ---- */

export interface GroupForm {
  title: string;
  members: string[];
  host: string;
}

/** 表单的问题：没选人、超过上限、组名太长、牵头人不在成员里；没有是空串 */
export function groupError(f: GroupForm, max: number = DISCUSSION_LIMITS.members, titleMax: number = DISCUSSION_LIMITS.title): string {
  if (!f.members.length) return '至少选一位成员';
  if (f.members.length > max) return `成员最多 ${max} 位`;
  if (Array.from(f.title.trim()).length > titleMax) return `组名最多 ${titleMax} 个字`;
  if (f.host && !f.members.includes(f.host)) return '牵头人要在成员里';
  return '';
}

/** 勾选、取消一位成员：取消的是牵头人时牵头人退回第一位负责人（服务端不给 host 时也这么定） */
export function toggleMember(f: GroupForm, key: string, members: readonly DiscussionMember[]): GroupForm {
  const has: boolean = f.members.includes(key);
  const next: string[] = has ? f.members.filter((k: string) => k !== key) : [...f.members, key];
  const host: string = next.includes(f.host) ? f.host : defaultHost(next, members);
  return { ...f, members: next, host };
}

/** 默认牵头人：第一位负责人，没有负责人是第一位 */
export function defaultHost(keys: readonly string[], members: readonly DiscussionMember[]): string {
  const kind = (k: string): string => members.find((m: DiscussionMember) => m.key === k)?.kind ?? (k === 'butler' ? 'butler' : 'lead');
  return keys.find((k: string) => kind(k) === 'lead') ?? keys[0] ?? '';
}

/** 没起组名时用成员名拼一个（服务端也会拼；页面先拼好显示） */
export const titleOf = (f: GroupForm, name: (key: string) => string): string => f.title.trim() || f.members.slice(0, 3).map(name).join('、');

/** discuss_update 的 payload：只带改了的几项；什么都没改是 null */
export function updatePayload(d: Pick<DiscussionSummary, 'id' | 'title' | 'host' | 'members'>, f: GroupForm): DiscussionUpdatePayload | null {
  const out: DiscussionUpdatePayload = { discussion: d.id };
  const title: string = f.title.trim();
  if (title && title !== d.title) out.title = title;
  const before: string[] = d.members.map((m: DiscussionMember) => m.key);
  if (before.length !== f.members.length || before.some((k: string, i: number) => k !== f.members[i])) out.members = [...f.members];
  if (f.host && f.host !== d.host) out.host = f.host;
  return Object.keys(out).length > 1 ? out : null;
}

/** 讨论组页的地址里的 id 对不对 */
export const isDiscussionId = (id: string): boolean => DISCUSSION_ID_RE.test(id);

/** 刚建好的讨论组：建之前没有、名字对得上的里面最新的一个（回执里没有 id） */
export function createdOne(items: readonly DiscussionSummary[], before: ReadonlySet<string>, title: string): DiscussionSummary | null {
  const fresh: DiscussionSummary[] = items.filter((d: DiscussionSummary) => !before.has(d.id)).sort((a, b) => b.created_at - a.created_at);
  return fresh.find((d: DiscussionSummary) => !title || d.title === title) ?? fresh[0] ?? null;
}

/* ---- 成员专项有事等你 ---- */

export interface MemberAsk {
  member: DiscussionMember;
  /** 专项 id（跳专项页） */
  project: string;
  /** 等你回答的题数 */
  n: number;
}

/** 成员的专项里有题等你回答：讨论组顶上提一句、点了去专项页。管家不算（它的题在大厅） */
export function memberAsks(members: readonly DiscussionMember[], snap: SnapshotResponse | undefined): MemberAsk[] {
  if (!snap) return [];
  const topicProject = new Map<string, string>(snap.topics.map((t: SnapshotTopic) => [t.key, t.project_key ?? '']));
  const count = new Map<string, number>();
  for (const q of snap.questions as QuestionView[]) {
    if (q.state !== 'open') continue;
    const p: string = topicProject.get(q.topic_key) ?? '';
    if (p) count.set(p, (count.get(p) ?? 0) + 1);
  }
  return members
    .filter((m: DiscussionMember) => m.kind === 'lead' && (count.get(m.key) ?? 0) > 0)
    .map((m: DiscussionMember) => ({ member: m, project: m.key, n: count.get(m.key) ?? 0 }));
}
