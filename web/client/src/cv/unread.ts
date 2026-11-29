/**
 * 大厅的未读位置（T992，学 Collie）：已读位置只记在这台浏览器里（localStorage 的 covey.room.read），不告诉 Covey。
 *
 * 规则：
 * - 已读位置是最后读到的那一条（key 加它在时间线上的时刻）。页面开着、在看、滚到底，就把它推到最新一条（滚到底就算读完）。
 *   你自己滚上去看历史时，新来的不推它、不拉你、不改已读位置，只在底部浮动按钮上写一共有几条没读。
 * - 回到大厅、或切回这个标签页时，第一条未读前画一条分界线；它留到你离开这一页，期间读过了也不撤。
 * - 底部的浮动按钮分两段：分界线还在可视区下面时写“↓ N 条未读”，点了滚到第一条未读（不标已读）；
 *   分界线已经在可视区里或上面时是“回到最新”，点了跳到最新并把已读位置推到最新。
 * - 数的是别人说的：管家和负责人的回答、发到私聊的话题结论、等你回答的问题；你自己说的话、协作往返、专项进出、事件行不数。
 * - 从没来过（没有已读位置）当全读过：第一次进来先把已读位置记到最新，不画分界线。
 *
 * 为什么不复用服务端的“看过”：话题的 `unseen` 只是“做完的结论你没看过”一个布尔，管家和负责人恒为 false，
 * 也没有“读到哪一条”，画不出分界线，也算不出条数。
 *
 * 纯函数，不碰 DOM：Conversation.tsx 把时间线和滚动位置喂进来。防回归：scripts/unread.test.mjs。
 */

export interface ReadMark {
  key: string;
  /** 这一条在时间线上的时刻（秒，RoomTurn.room_at）；key 找不到（那一条已经滚出大厅的窗口）时按它找位置 */
  at: number;
}

/** 时间线上的一条里这里用到的字段 */
export interface Row {
  key: string;
  role: string;
  synth?: string;
  room_at: number;
}

export interface Unread {
  /** 第一条未读在 rows 里的下标；没有未读是 -1 */
  first: number;
  /** 未读几条（只数别人说的） */
  n: number;
}

/** 数不数：管家、负责人和话题的回答，等你回答的问题。你自己说的、事件行、协作往返和回执、专项进出不数 */
export const counts = (r: Row): boolean => {
  if (r.synth) return r.synth === 'question';
  return r.role !== 'owner' && r.role !== 'event';
};

/** 已读位置在 rows 里是第几条（这一条及之前都读过）；-1 是整个窗口都比它新 */
export function boundary(rows: readonly Row[], mark: ReadMark): number {
  const at: number = rows.findIndex((r: Row) => r.key === mark.key);
  if (at >= 0) return at;
  let last = -1;
  rows.forEach((r: Row, i: number) => {
    if (r.room_at <= mark.at) last = i;
  });
  return last;
}

/** 没有已读位置当全读过（第一次来）；有就数它之后别人说的 */
export function unreadOf(rows: readonly Row[], mark: ReadMark | null): Unread {
  if (!mark) return { first: -1, n: 0 };
  let first = -1;
  let n = 0;
  for (let i: number = boundary(rows, mark) + 1; i < rows.length; i += 1) {
    if (!counts(rows[i])) continue;
    if (first < 0) first = i;
    n += 1;
  }
  return { first, n };
}

/** 读到最新：时间线上最后一条（不论谁说的）。空的是 null */
export const latestMark = (rows: readonly Row[]): ReadMark | null => {
  const r: Row | undefined = rows[rows.length - 1];
  return r ? { key: r.key, at: r.room_at } : null;
};

/** 两个已读位置是不是同一处 */
export const sameMark = (a: ReadMark | null, b: ReadMark | null): boolean => (a === null || b === null ? a === b : a.key === b.key && a.at === b.at);

/** 已读位置往前推才算数：新的比旧的早（时间线重排、窗口缩了）时不退回去 */
export const advance = (cur: ReadMark | null, next: ReadMark | null): ReadMark | null => {
  if (!next) return cur;
  if (!cur) return next;
  return next.at >= cur.at ? next : cur;
};

/** 分界线画在哪一条前面：从上次的已读位置起算的第一条未读；它是时间线的第一条（前面没有任何东西）时不画 */
export const lineBefore = (rows: readonly Row[], anchor: ReadMark | null): number => {
  const u: Unread = unreadOf(rows, anchor);
  return u.first > 0 ? u.first : -1;
};

/** 浮动按钮：none 不画；unread “↓ N 条未读”；latest 回到最新 */
export type Stage = 'none' | 'unread' | 'latest';

/**
 * @param away 不在底部（没在跟随、下面还有东西），照 scrollFollow.showLatest
 * @param n 已读位置之后别人说的有几条
 * @param lineBelow 分界线（第一条未读）还在可视区下面
 */
export function stageOf(away: boolean, n: number, lineBelow: boolean): Stage {
  if (!away) return 'none';
  return n > 0 && lineBelow ? 'unread' : 'latest';
}

/** 按钮上的字：99 条以上写 99+ */
export const unreadWords = (n: number): string => `${n > 99 ? '99+' : n} 条未读`;

/* -- 存取（localStorage，隐私模式或配额满了就当没有） -------------------------------------------------- */

export const READ_PREF = 'room.read';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export function parseMark(raw: string | null | undefined): ReadMark | null {
  if (!raw) return null;
  try {
    const v = JSON.parse(raw) as { key?: unknown; at?: unknown };
    return typeof v.key === 'string' && v.key && typeof v.at === 'number' && Number.isFinite(v.at) ? { key: v.key, at: v.at } : null;
  } catch {
    return null;
  }
}

const browserStore = (): Store | null => {
  try {
    return typeof window === 'undefined' ? null : window.localStorage;
  } catch {
    return null;
  }
};

export function loadMark(store: Store | null = browserStore()): ReadMark | null {
  try {
    return parseMark(store?.getItem(`covey.${READ_PREF}`));
  } catch {
    return null;
  }
}

export function saveMark(mark: ReadMark, store: Store | null = browserStore()): void {
  try {
    store?.setItem(`covey.${READ_PREF}`, JSON.stringify(mark));
  } catch {
    /* 存不下就只在这一页里记 */
  }
}
