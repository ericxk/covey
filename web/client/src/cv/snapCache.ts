/**
 * 首屏本地快照（T992，学 Collie 的 SWR 快照）：冷启动时先用上一次存下的快照把看板、侧栏和大厅最近的一段画出来，
 * 同一时刻请求线上的数据，到了原地替换（按 key 对齐，没变的行不重画，不跳）。没有它，打开网页要等 /api/snapshot 回来才有内容
 * （现网实测约 5 到 6 秒，大厅再等 /api/room 约 1 秒多，见 docs/web.md「首屏快照」）。
 *
 * 存什么：只存首屏要的两份——快照（话题、专项、等你回答的问题、asks）和大厅最近的一段（轮次、发件、协作）。
 * 其他页（话题页、设置、记忆）照旧现取。快照里话题按“要你处理、在做、停住、没看过、管家和负责人”优先，其余按最近动过的，
 * 取不全没关系：第一次取一定是整份（没有游标，cv/snapshotMerge.ts planSnapshot），整份回来就整个换掉。
 *
 * 规矩：
 * - 键 = 站点 + 登录身份的哈希（covey.snap.<哈希>）。站点是页面的源加妙搭的 /app/<应用> 前缀，身份是 /api/me 的 id 和名字；
 *   另有 covey.snap.who 记最近一次验过的身份哈希，冷启动靠它找到键（身份要等 /api/me 回来才知道）。
 *   /api/me 回来的身份和它不一样就丢掉、不再画；退出登录、会话失效（401、403）整份清掉。
 * - 上限 200 KB（UTF-8 字节）：话题、专项、问题、轮次、发件、协作都有条数上限，装不下就按档位往下缩；写入配额满（QuotaExceededError）也缩小再试，缩到底还不行就不存。
 * - 写入去抖 350 ms；页面切到后台时马上写一次。
 * - 30 天过期；版本（SNAP_VERSION）、站点、身份对不上就丢。
 * - 存的是网页自己读到的数据（话题、轮次、问题……），不含会话 cookie、CSRF、开放接口密钥或任何登录令牌；
 *   问题的 token 是问题的编号（QuestionView.token，“key 即问题 token”），不是凭据。
 *
 * 纯函数加一点 localStorage 存取，不碰 React：use-workbench.ts 和 Shell.tsx 把它接进查询缓存。防回归：scripts/snap-cache.test.mjs。
 */
import type { QuestionView, RoomResponse, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';

export const SNAP_VERSION = 1;
export const SNAP_MAX_BYTES = 200 * 1024;
export const SNAP_TTL_MS = 30 * 86400 * 1000;
export const SNAP_DEBOUNCE_MS = 350;
export const SNAP_PREFIX = 'covey.snap.';
/** 最近一次验过的身份哈希（冷启动找键用） */
export const SNAP_WHO = 'covey.snap.who';

/** 一档的条数上限；装不下就换下一档（越往后越小） */
export interface Limits {
  topics: number;
  projects: number;
  questions: number;
  roomTurns: number;
  outbox: number;
  collabs: number;
}
export const LADDER: readonly Limits[] = [
  { topics: 150, projects: 40, questions: 40, roomTurns: 60, outbox: 10, collabs: 10 },
  { topics: 100, projects: 30, questions: 30, roomTurns: 40, outbox: 8, collabs: 5 },
  { topics: 60, projects: 20, questions: 20, roomTurns: 24, outbox: 5, collabs: 0 },
  { topics: 30, projects: 12, questions: 12, roomTurns: 12, outbox: 3, collabs: 0 },
  { topics: 15, projects: 8, questions: 8, roomTurns: 6, outbox: 0, collabs: 0 },
];

export interface Entry {
  v: number;
  site: string;
  who: string;
  /** 快照上一次从线上取到的时刻（毫秒） */
  at: number;
  /** 大厅那一份上一次从线上取到的时刻（毫秒）；没有大厅数据是 0 */
  roomAt: number;
  snapshot: SnapshotResponse;
  room: RoomResponse | null;
}

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>;

/** 一个短哈希（cyrb53，不是密码学哈希；只为键里不出现身份原文） */
export function hash(s: string): string {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < s.length; i += 1) {
    const c: number = s.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 2654435761);
    h2 = Math.imul(h2 ^ c, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

/** 站点：页面的源，加妙搭的 /app/<应用> 前缀（自托管没有前缀） */
export function siteOf(loc: { origin: string; pathname: string }): string {
  const m: RegExpMatchArray | null = /^\/app\/[^/]+/u.exec(loc.pathname);
  return `${loc.origin}${m ? m[0] : ''}`;
}

/** 登录身份的哈希：/api/me 的 id 和名字（自托管只有一位主人，id 是常量，名字是空） */
export const whoOf = (me: { id?: string | null; name?: string | null }): string => hash(`${me.id ?? ''}\u0000${me.name ?? ''}`);

export const keyOf = (site: string, who: string): string => `${SNAP_PREFIX}${hash(`${site}\u0000${who}`)}`;

const bytesOf = (s: string): number => new TextEncoder().encode(s).length;

/* -- 取舍 ------------------------------------------------------------------------------------------ */

const HOT = new Set<string>(['等你', '在做', '停住']);

/** 话题留哪些：管家和负责人、要你处理（等你、在做、停住、没看过）一律先留，剩下的按原来的顺序（最近动过的在前）补满。顺序不变 */
export function pickTopics(topics: readonly SnapshotTopic[], max: number): SnapshotTopic[] {
  if (topics.length <= max) return [...topics];
  const must: boolean[] = topics.map((t: SnapshotTopic) => t.kind !== 'topic' || HOT.has(t.state) || t.unseen || t.tone === 'running' || t.tone === 'stuck');
  let room: number = max - must.filter(Boolean).length;
  const keep: boolean[] = must.map((m: boolean) => {
    if (m) return true;
    if (room > 0) {
      room -= 1;
      return true;
    }
    return false;
  });
  const out: SnapshotTopic[] = topics.filter((_t: SnapshotTopic, i: number) => keep[i]);
  return out.length > max ? out.slice(0, max) : out;
}

/** 快照缩到这一档：去掉游标和增量的记号（存下的是不完整的，下次一定取整份） */
export function trimSnapshot(s: SnapshotResponse, l: Limits): SnapshotResponse {
  const { cursor: _cursor, partial: _partial, keys: _keys, ...rest } = s;
  const topics: SnapshotTopic[] = pickTopics(s.topics, l.topics);
  return {
    ...rest,
    topics,
    projects: s.projects.slice(0, l.projects) as SnapshotProject[],
    questions: s.questions.slice(0, l.questions) as QuestionView[],
  };
}

/** 大厅最近的一段：时间最近的几轮（按这一轮的时刻，同 cv/room.ts turnAt），去掉游标（下次一定取整份） */
export function trimRoom(r: RoomResponse, l: Limits): RoomResponse {
  const at = (t: TurnView): number => t.relayed_at || (t.role === 'owner' ? t.started_at ?? t.ended_at ?? 0 : t.ended_at || t.started_at || 0);
  const turns: TurnView[] = [...r.turns].sort((a: TurnView, b: TurnView) => at(b) - at(a)).slice(0, l.roomTurns).sort((a: TurnView, b: TurnView) => at(a) - at(b));
  const { cursor: _cursor, collabs, ...rest } = r;
  return {
    ...rest,
    turns,
    outbox: r.outbox.slice(0, l.outbox),
    ...(collabs && l.collabs ? { collabs: collabs.slice(0, l.collabs) } : {}),
  } as RoomResponse;
}

export interface Built {
  json: string;
  stage: number;
}

/** 从第 from 档起，找第一档装得进上限的；都装不下是 null */
export function fit(
  site: string, who: string, snapshot: SnapshotResponse, room: RoomResponse | null, at: number, roomAt: number,
  from = 0, max: number = SNAP_MAX_BYTES,
): Built | null {
  for (let stage: number = from; stage < LADDER.length; stage += 1) {
    const l: Limits = LADDER[stage];
    const e: Entry = { v: SNAP_VERSION, site, who, at, roomAt: room ? roomAt : 0, snapshot: trimSnapshot(snapshot, l), room: room ? trimRoom(room, l) : null };
    const json: string = JSON.stringify(e);
    if (bytesOf(json) <= max) return { json, stage };
  }
  return null;
}

/* -- 存取 ------------------------------------------------------------------------------------------ */

const browserStore = (): Store | null => {
  try {
    return typeof window === 'undefined' ? null : window.localStorage;
  } catch {
    return null;
  }
};

/** 删掉所有快照键（和身份指针）；keep 是要留的键 */
export function clearAll(store: Store | null = browserStore(), keep = ''): void {
  if (!store) return;
  try {
    const gone: string[] = [];
    for (let i = 0; i < store.length; i += 1) {
      const k: string | null = store.key(i);
      if (k && k.startsWith(SNAP_PREFIX) && k !== keep && !(keep && k === SNAP_WHO)) gone.push(k);
    }
    gone.forEach((k: string) => store.removeItem(k));
  } catch {
    /* 隐私模式 */
  }
}

/** 写一份：装不下上限就往下缩；setItem 配额满也缩小再试；都不行就不存（返回 false）。写成功时别的键（别的身份、别的站点留下的）一并删掉 */
export function save(
  store: Store | null, site: string, who: string, snapshot: SnapshotResponse, room: RoomResponse | null, at: number, roomAt: number,
): boolean {
  if (!store) return false;
  const key: string = keyOf(site, who);
  let from = 0;
  for (;;) {
    const built: Built | null = fit(site, who, snapshot, room, at, roomAt, from);
    if (!built) {
      try {
        store.removeItem(key);
      } catch {
        /* 隐私模式 */
      }
      return false;
    }
    try {
      store.setItem(key, built.json);
      store.setItem(SNAP_WHO, who);
      clearAll(store, key);
      return true;
    } catch {
      from = built.stage + 1;
    }
  }
}

const isArr = (v: unknown): boolean => Array.isArray(v);

/** 读一份：版本、站点、身份、过期、形状都对才给；不对的当场删掉 */
export function load(store: Store | null, site: string, who: string, now: number): Entry | null {
  if (!store) return null;
  const key: string = keyOf(site, who);
  try {
    const raw: string | null = store.getItem(key);
    if (!raw) return null;
    const e = JSON.parse(raw) as Partial<Entry> | null;
    const ok: boolean = !!e && e.v === SNAP_VERSION && e.site === site && e.who === who && typeof e.at === 'number'
      && e.at <= now + 60000 && now - e.at <= SNAP_TTL_MS
      && !!e.snapshot && isArr(e.snapshot.topics) && isArr(e.snapshot.projects) && isArr(e.snapshot.questions);
    if (!ok) {
      store.removeItem(key);
      return null;
    }
    const entry = e as Entry;
    const roomOk: boolean = !!entry.room && isArr(entry.room.turns) && isArr(entry.room.outbox) && typeof entry.roomAt === 'number'
      && entry.roomAt <= now + 60000 && now - entry.roomAt <= SNAP_TTL_MS;
    return { ...entry, room: roomOk ? entry.room : null, roomAt: roomOk ? entry.roomAt : 0 };
  } catch {
    try {
      store.removeItem(key);
    } catch {
      /* 隐私模式 */
    }
    return null;
  }
}

/** 冷启动：用最近一次验过的身份找键读一份（身份还没和 /api/me 对过） */
export function loadBoot(store: Store | null, site: string, now: number): Entry | null {
  try {
    const who: string | null = store?.getItem(SNAP_WHO) ?? null;
    return who ? load(store, site, who, now) : null;
  } catch {
    return null;
  }
}

/** /api/me 回来了：身份和冷启动时用的不一样（换了人，或第一次验）就把别的整份清掉。返回 true 是“不一样，已经画出来的快照要撤掉” */
export function settle(store: Store | null, who: string, booted: string | null): boolean {
  if (!store) return false;
  let before: string | null = null;
  try {
    before = store.getItem(SNAP_WHO);
  } catch {
    /* 隐私模式 */
  }
  if (before === who) return false;
  clearAll(store);
  try {
    store.setItem(SNAP_WHO, who);
  } catch {
    /* 隐私模式 */
  }
  return booted !== null && booted !== who;
}

/* -- 进程内：冷启动读到的那一份（读一次） ---------------------------------------------------------------- */

let boot: Entry | null | undefined;
/** 冷启动读到的快照；没有、过期、对不上都是 null。整个页面生命里只读一次 */
export function bootEntry(): Entry | null {
  if (boot === undefined) {
    const store: Store | null = browserStore();
    boot = typeof window === 'undefined' ? null : loadBoot(store, siteOf(window.location), Date.now());
  }
  return boot;
}
/** 撤掉冷启动读到的（身份不对、退出登录） */
export function dropBoot(): void {
  boot = null;
}
export const clearStored = (): void => clearAll(browserStore());
export const hasBoot = (): boolean => bootEntry() !== null;
export const bootWho = (): string | null => bootEntry()?.who ?? null;
export const storeNow = (): Store | null => browserStore();
