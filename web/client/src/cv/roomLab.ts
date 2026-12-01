/* 大厅实验版「席位台」（T1086，主人在样张里选了 D2：话题挂在派它的人下面、要你定成收件箱、侧栏收成图标栏；docs/ui.md 13 节 U32）。
 * 这里是纯函数和一个很小的开关存储：从快照和大厅的轮次算出席位、收件箱和“上次看到之后”的一行，不碰页面。
 * 页面在 RoomLab.tsx；单测 scripts/room-lab.test.mjs（npm run test:room-lab）。 */
import { useSyncExternalStore } from 'react';
import type { QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { leadName, type RoomTurn } from './room';
import type { ReadMark } from './unread';

/** 开关记在这台浏览器（localStorage 的 covey.room.lab），不告诉 Covey；默认关，关着时大厅和原来一样 */
export const LAB_PREF = 'covey.room.lab';
/** 席位台里选中的是哪一位（covey.room.lab.seat） */
export const SEAT_PREF = 'covey.room.lab.seat';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
const browserStore = (): Store | null => {
  try {
    return typeof window === 'undefined' ? null : window.localStorage;
  } catch {
    return null;
  }
};
const read = (key: string): string => {
  try {
    return browserStore()?.getItem(key) ?? '';
  } catch {
    return '';
  }
};
const write = (key: string, value: string): void => {
  try {
    if (value) browserStore()?.setItem(key, value);
    else browserStore()?.removeItem(key);
  } catch {
    /* 存不下就只在这一页里记 */
  }
};

let lab: boolean = read(LAB_PREF) === '1';
const subs = new Set<() => void>();
const subscribe = (f: () => void): (() => void) => {
  subs.add(f);
  return () => subs.delete(f);
};
/** 实验版开着没有（大厅页头的切换、侧栏收不收都看它） */
export const useRoomLab = (): boolean => useSyncExternalStore(subscribe, () => lab, () => false);
export const setRoomLab = (on: boolean): void => {
  lab = on;
  write(LAB_PREF, on ? '1' : '');
  subs.forEach((f: () => void) => f());
};
export const loadSeat = (): string => read(SEAT_PREF);
export const saveSeat = (key: string): void => write(SEAT_PREF, key);

/** 状态词表的 key（covey core/look.py STATES） */
export type Tone = 'waiting' | 'stopped' | 'stuck' | 'result' | 'running' | 'queued' | 'done' | 'cancelled' | 'idle';

const toneOfTopic = (t: SnapshotTopic): Tone => (t.tone as Tone | undefined) ?? (t.state === 'running' ? 'running' : 'idle');
/** 席位下面一行一个的：要你、停住、可能卡住、在做、排队 */
const ACTIVE = new Set<Tone>(['waiting', 'stopped', 'stuck', 'running', 'queued']);
const ORDER: Record<string, number> = { waiting: 0, stopped: 1, stuck: 2, running: 3, queued: 4, result: 5 };

/** 席位下的一个话题 */
export interface SeatTopic {
  key: string;
  number: number | null;
  title: string;
  tone: Tone;
  /** 一句现况：在跑那一步、最新一句 */
  note: string;
}

/** 一位：管家，或一个没结束的专项的负责人 */
export interface Seat {
  key: string;
  kind: 'butler' | 'lead';
  /** 负责人的专项 id；管家为空 */
  project: string;
  name: string;
  avatar?: string;
  /** 这一位自己的状态：等你（它自己的题）、停住了、在做、安静 */
  tone: Tone;
  /** 收起、停住的专项：一行，不展开 */
  dim: boolean;
  /** 一句现在：负责人（或管家）最新那一轮的第一句；专项停住时是原因 */
  now: string;
  counts: { running: number; waiting: number; stopped: number; result: number };
  /** 要处理和在做的话题，一行一个（先要你、再停住、可能卡住、在做） */
  topics: SeatTopic[];
  /** 有结果还没看的，收成一行 */
  results: SeatTopic[];
  /** 这一位自己在问你的题（第一句、共几题） */
  ask: { text: string; count: number } | null;
}

const firstLine = (s: string | null | undefined): string => (s ?? '').replace(/[*`#>]/g, '').split('\n').map((x: string) => x.trim()).find(Boolean) ?? '';

function seatTopic(t: SnapshotTopic): SeatTopic {
  const run = t.running;
  const note: string = run?.plan_doing || (run?.step_label ?? '') || firstLine(t.latest);
  return { key: t.key, number: t.number ?? null, title: t.title, tone: toneOfTopic(t), note };
}

function openAsk(questions: readonly QuestionView[], key: string): { text: string; count: number } | null {
  const q: QuestionView | undefined = questions.find((x: QuestionView) => x.topic_key === key && x.state === 'open' && x.questions.length > 0);
  if (!q) return null;
  return { text: q.questions[0].question || q.questions[0].header || '', count: q.questions.length };
}

function fill(seat: Omit<Seat, 'topics' | 'results' | 'counts'>, members: SnapshotTopic[]): Seat {
  const rows: SeatTopic[] = members.map(seatTopic);
  const topics: SeatTopic[] = rows.filter((r: SeatTopic) => ACTIVE.has(r.tone)).sort((a: SeatTopic, b: SeatTopic) => ORDER[a.tone] - ORDER[b.tone]);
  const results: SeatTopic[] = rows.filter((r: SeatTopic) => r.tone === 'result');
  const n = (tones: Tone[]): number => rows.filter((r: SeatTopic) => tones.includes(r.tone)).length;
  return { ...seat, topics, results, counts: { running: n(['running', 'queued']), waiting: n(['waiting']), stopped: n(['stopped', 'stuck']), result: results.length } };
}

const LIVE = new Set<string>(['在做', '等你', '停住', '收起']);

/**
 * 席位：管家排第一，后面是没结束的专项的负责人，按专项建好的先后，位置固定、不按状态重排（找人靠位置，要你处理的靠顶上的收件箱）。
 * 话题挂在派它的人下面：专项里的话题挂负责人，不在专项里的挂管家。
 */
export function seatsOf(snap: SnapshotResponse | undefined, butler: string | null): Seat[] {
  if (!snap) return [];
  const topics: SnapshotTopic[] = snap.topics ?? [];
  const byKey = new Map<string, SnapshotTopic>(topics.map((t: SnapshotTopic) => [t.key, t]));
  const questions: QuestionView[] = snap.questions ?? [];
  const out: Seat[] = [];
  if (butler) {
    const me: SnapshotTopic | undefined = byKey.get(butler);
    const ask = openAsk(questions, butler);
    out.push(fill({
      key: butler, kind: 'butler', project: '', name: '管家', tone: ask ? 'waiting' : me && me.state === 'running' ? 'running' : 'idle', dim: false,
      now: firstLine(me?.latest), ask,
    }, topics.filter((t: SnapshotTopic) => t.kind === 'topic' && !t.project_key)));
  }
  const projects: SnapshotProject[] = [...(snap.projects ?? [])].filter((p: SnapshotProject) => !!p.lead_topic_key && LIVE.has(p.status))
    .sort((a: SnapshotProject, b: SnapshotProject) => (a.started_at ?? 0) - (b.started_at ?? 0));
  for (const p of projects) {
    const key = p.lead_topic_key as string;
    const lead: SnapshotTopic | undefined = byKey.get(key);
    const ask = openAsk(questions, key);
    const stopped: boolean = p.status === '停住';
    const tone: Tone = ask || p.status === '等你' ? 'waiting' : stopped ? 'stopped' : p.status === '收起' ? 'idle' : lead && lead.state === 'running' ? 'running' : 'idle';
    out.push(fill({
      key, kind: 'lead', project: p.key, name: p.title, avatar: p.avatar, tone, dim: stopped || p.status === '收起',
      now: stopped && p.status_reason ? p.status_reason : firstLine(lead?.latest) || p.status_reason, ask,
    }, topics.filter((t: SnapshotTopic) => t.kind === 'topic' && t.project_key === p.key)));
  }
  return out;
}

/** 收件箱的一件：谁在问、问的第一句、几题、从什么时候等起 */
export interface InboxItem {
  token: string;
  topic: string;
  /** 负责人、管家写名字；话题写 T 号和标题 */
  who: string;
  number: number | null;
  avatar?: string;
  kind: 'butler' | 'lead' | 'topic';
  text: string;
  count: number;
  since: number;
}

/** 要你定的题，等得最久的排前面（收件箱，学 Gemini Inbox、Antigravity Inbox：一件一句话加一个按钮） */
export function inboxOf(snap: SnapshotResponse | undefined, butler: string | null): InboxItem[] {
  if (!snap) return [];
  const byKey = new Map<string, SnapshotTopic>((snap.topics ?? []).map((t: SnapshotTopic) => [t.key, t]));
  const leads = new Map<string, SnapshotProject>();
  for (const p of snap.projects ?? []) if (p.lead_topic_key) leads.set(p.lead_topic_key, p);
  const out: InboxItem[] = [];
  for (const q of snap.questions ?? []) {
    if (q.state !== 'open' || !q.questions.length) continue;
    const t: SnapshotTopic | undefined = byKey.get(q.topic_key);
    const p: SnapshotProject | undefined = leads.get(q.topic_key);
    if (!t && !p && q.topic_key !== butler) continue;
    const kind: InboxItem['kind'] = q.topic_key === butler ? 'butler' : p ? 'lead' : 'topic';
    out.push({
      token: q.token, topic: q.topic_key, kind, number: t?.number ?? null, avatar: p?.avatar,
      who: kind === 'butler' ? '管家' : p ? leadName(p.title) : t?.title ?? '话题',
      text: q.questions[0].question || q.questions[0].header || '', count: q.questions.length, since: q.asked_at ?? t?.updated_at ?? 0,
    });
  }
  return out.sort((a: InboxItem, b: InboxItem) => a.since - b.since);
}

/** 等了多久，写成“3 分钟”“6 小时”“1 天” */
export function ageWords(seconds: number): string {
  const s: number = Math.max(0, Math.floor(seconds));
  if (s < 60) return '不到 1 分钟';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时`;
  return `${Math.floor(s / 86400)} 天`;
}

/** 上次看到之后，各说了几条：负责人按名字、管家、话题的交付（结论发到私聊的） */
export interface CatchUp {
  since: number;
  parts: string[];
  total: number;
}

export function catchUpOf(rows: readonly RoomTurn[], mark: ReadMark | null, snap: SnapshotResponse | undefined, butler: string | null): CatchUp | null {
  if (!mark) return null;
  const leads = new Map<string, string>();
  for (const p of snap?.projects ?? []) if (p.lead_topic_key) leads.set(p.lead_topic_key, leadName(p.title));
  const per = new Map<string, number>();
  let deliveries = 0;
  let total = 0;
  for (const t of rows) {
    if (t.room_at <= mark.at || t.role === 'owner' || t.synth || t.role === 'event') continue;
    total += 1;
    if (t.topic_key === butler) per.set('管家', (per.get('管家') ?? 0) + 1);
    else if (leads.has(t.topic_key)) per.set(leads.get(t.topic_key) as string, (per.get(leads.get(t.topic_key) as string) ?? 0) + 1);
    else deliveries += 1;
  }
  if (!total) return null;
  const parts: string[] = [...per.entries()].sort((a, b) => b[1] - a[1]).map(([who, n]) => `${who} ${n} 条`);
  if (deliveries) parts.push(`话题结论 ${deliveries} 条`);
  return { since: mark.at, parts, total };
}
