/**
 * 全部话题索引（/api/catalog）的纯函数整理：行合并去重、一轮翻页怎么跟缓存对齐（翻完、回过的行不少于总数才拿掉旧行）、
 * 抽取近期快照外的更早话题、本地过滤匹配、全站与专项总数口径。无 React/DOM 依赖，可直接单测。
 */
import type { SnapshotTopic, TopicCatalogPage, TopicCatalogRow, TopicLedger } from '@shared/api.interface';
import { searchTerms, termsHitTopic, type SearchLayer, type SearchTerm } from '@shared/search';

const cmpCatalogDesc = (a: TopicCatalogRow, b: TopicCatalogRow): number =>
  (b.at - a.at) || (a.key < b.key ? 1 : a.key > b.key ? -1 : 0);

/** 合并新到的一页索引行：按 key 去重（新页覆盖旧页），按最后活动时间降序、同时间按 key 降序排列 */
export function mergeCatalogRows(
  existing: readonly TopicCatalogRow[],
  incoming: readonly TopicCatalogRow[],
): TopicCatalogRow[] {
  if (incoming.length === 0) return existing.slice();
  const byKey = new Map<string, TopicCatalogRow>();
  for (const r of existing) byKey.set(r.key, r);
  for (const r of incoming) if (r.key) byKey.set(r.key, r);
  return [...byKey.values()].sort(cmpCatalogDesc);
}

/**
 * 从首页起往后翻的一轮走到哪。rows 是要显示的行：这一轮没翻完时，上一轮留下的旧行先留着，免得列表突然变短；
 * seen 是这一轮服务端回过的行，total 是这一轮首页说的总数，翻到最后一页时按它们对齐。seen 为 null 表示这一轮已经翻完。
 */
export interface CatalogRound {
  rows: TopicCatalogRow[];
  next: string | null;
  /** 翻完了，而且服务端回过的行不少于首页说的总数 */
  complete: boolean;
  /** 翻完了但服务端回过的行比首页说的总数少（翻页途中有话题离开更早，或服务端分页漏了行）：这一轮不拿掉旧行、不算拉齐，调用方有限次重翻。
   *  多出来的不算（翻页途中有话题掉进更早，行都在） */
  short: boolean;
  seen: ReadonlySet<string> | null;
  total: number | null;
  /** 这次对齐拿掉的旧行（服务端已经没有了）：调用方据此清 T 号小表 */
  removed: TopicCatalogRow[];
}

const NO_KEYS: ReadonlySet<string> = new Set<string>();

/** 一轮翻完：回过的行不少于总数时，这一轮没见过的旧行拿掉（keep 里的除外）；少了只记 short，旧行都留着 */
function settleRound(rows: TopicCatalogRow[], seen: ReadonlySet<string>, total: number | null, keep: ReadonlySet<string>): CatalogRound {
  if (total !== null && seen.size < total) return { rows, next: null, complete: false, short: true, seen: null, total, removed: [] };
  const removed: TopicCatalogRow[] = rows.filter((r: TopicCatalogRow) => !seen.has(r.key) && !keep.has(r.key));
  if (!removed.length) return { rows, next: null, complete: true, short: false, seen: null, total, removed };
  const gone = new Set<string>(removed.map((r: TopicCatalogRow) => r.key));
  return { rows: rows.filter((r: TopicCatalogRow) => !gone.has(r.key)), next: null, complete: true, short: false, seen: null, total, removed };
}

/**
 * 首页到了（第一次或刷新，服务端 ready）。首页没有下一页时它就是这个范围的全部，照它替换缓存：成员移出专项、索引清空都在这里生效。
 * 有下一页时一律按这次首页的游标重新分页，旧行先留着显示，等这一轮翻完再对齐：首页和总数都没变也可能是末页换了人、改了归属，
 * 服务端没有覆盖整个范围的版本号，不翻完认不出来。keep 里的行（刚掉出近期、还在核实的）这次不拿掉。
 */
export function catalogHead(
  cached: { rows: readonly TopicCatalogRow[] },
  page: Pick<TopicCatalogPage, 'rows' | 'next' | 'total'>,
  keep: ReadonlySet<string> = NO_KEYS,
): CatalogRound {
  const rows: TopicCatalogRow[] = mergeCatalogRows(cached.rows, page.rows);
  const fresh = new Set<string>(page.rows.map((r: TopicCatalogRow) => r.key));
  if (page.next === null) return settleRound(rows, fresh, page.total, keep);
  return { rows, next: page.next, complete: false, short: false, seen: fresh, total: page.total, removed: [] };
}

/** 续页到了：并进来、记进这一轮见过的；翻到最后一页就按这一轮对齐。这一轮已经翻完（seen 为 null）时是迟到的旧续页，返回 null 不并 */
export function catalogMore(
  cached: { rows: readonly TopicCatalogRow[]; seen: ReadonlySet<string> | null; total: number | null },
  page: Pick<TopicCatalogPage, 'rows' | 'next'>,
  keep: ReadonlySet<string> = NO_KEYS,
): CatalogRound | null {
  if (!cached.seen) return null;
  const rows: TopicCatalogRow[] = mergeCatalogRows(cached.rows, page.rows);
  const seen = new Set<string>([...cached.seen, ...page.rows.map((r: TopicCatalogRow) => r.key)]);
  if (page.next !== null) return { rows, next: page.next, complete: false, short: false, seen, total: cached.total, removed: [] };
  return settleRound(rows, seen, cached.total, keep);
}

/** 专项更早成员首屏的状态：loading 第一次在拉；ready 拿到了（可能确实为空）；unavailable 服务端还没有索引（老服务端或表没建）；
 *  failed 第一次没拉成；stale 这次刷新没成功（请求失败或临时降级），先显示上次的；partial 翻完了但回过的行比总数少，可能没列全。
 *  后三种都可以重拉首页 */
export type ProjectCatalogStatus = 'loading' | 'ready' | 'unavailable' | 'failed' | 'stale' | 'partial';

/** 抽出不在当前快照里的更早话题行，保持原倒序 */
export function olderCatalogRows(
  catalogRows: readonly TopicCatalogRow[],
  snapTopicKeys: ReadonlySet<string>,
): TopicCatalogRow[] {
  return catalogRows.filter((r: TopicCatalogRow) => !snapTopicKeys.has(r.key));
}

export interface CatalogMatchOpts {
  /** 仅匹配某专项（null 表示不限；'__loose__' 表示未归专项的独立话题） */
  projectKey?: string | null;
  /** 仅匹配某群聊 key */
  chat?: string | null;
  /** 排除群聊话题（例如仅看管家私聊范围） */
  excludeGroups?: boolean;
  /** 专项名查找表，便于关键词同时命中专项标题 */
  projectTitles?: ReadonlyMap<string, string>;
  /** 按层级过滤（topic / project_topic；butler / project 不含普通话题目录行） */
  layer?: SearchLayer;
  /** 轻分组 key 集合（mode='group'）：归入普通话题层，其余非空 project_key（含历史专项）归入专项的话题层 */
  groupProjectIds?: ReadonlySet<string>;
  /** 时间下界（Unix 秒，0 表示不限） */
  after?: number;
  limit?: number;
}

/** 在更早话题索引中按统一拆词与容错匹配（每词必中 T 号、标题、专项名或要点），T 号精确命中置顶，其余按最后活动新的在前 */
export function matchCatalogTopics(
  catalogRows: readonly TopicCatalogRow[],
  excludeKeys: ReadonlySet<string>,
  rawQuery: string,
  opts: CatalogMatchOpts = {},
): TopicCatalogRow[] {
  const terms: SearchTerm[] = searchTerms(rawQuery);
  if (terms.length === 0) return [];
  if (opts.layer === 'butler' || opts.layer === 'project') return [];
  const exactNums = new Set<number>(terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : [])));
  const after: number = opts.after ?? 0;
  const hits: TopicCatalogRow[] = [];
  for (const r of catalogRows) {
    if (excludeKeys.has(r.key)) continue;
    if (after > 0 && r.at < after) continue;
    if (opts.excludeGroups && r.chat) continue;
    if (opts.chat && r.chat !== opts.chat) continue;
    if (opts.projectKey === '__loose__') {
      if (r.project_key) continue;
    } else if (opts.projectKey) {
      if (r.project_key !== opts.projectKey) continue;
    }
    const inManagedProject: boolean = Boolean(
      r.project_key && !(opts.groupProjectIds && opts.groupProjectIds.has(r.project_key)),
    );
    if (opts.layer === 'topic' && inManagedProject) continue;
    if (opts.layer === 'project_topic' && !inManagedProject) continue;
    const pTitle: string = r.project_key ? (opts.projectTitles?.get(r.project_key) ?? '') : '';
    const hay: string = `${r.title} ${pTitle} ${r.essence}`.toLowerCase();
    if (termsHitTopic(terms, r.number, hay)) hits.push(r);
  }
  hits.sort((a: TopicCatalogRow, b: TopicCatalogRow) => {
    const ae: number = a.number !== null && exactNums.has(a.number) ? 1 : 0;
    const be: number = b.number !== null && exactNums.has(b.number) ? 1 : 0;
    if (ae !== be) return be - ae;
    return cmpCatalogDesc(a, b);
  });
  return opts.limit && opts.limit > 0 ? hits.slice(0, opts.limit) : hits;
}

/**
 * 更早话题有几个。olderTotal 是服务端按 older=1 数的准确更早数（不在近期话题里的索引行），老服务端不给时是 null；
 * loaded 是已加载的索引行，snapKeys 是近期快照里的话题：已加载行里其实在近期快照的（同步时差）从准确数里扣掉，
 * 拉齐了就只数已加载的更早行；不知道准确数时也只数已加载的，不把没翻到的行当成更早
 */
export function countOlder(
  loaded: readonly TopicCatalogRow[],
  snapKeys: ReadonlySet<string>,
  olderTotal: number | null,
  complete: boolean,
): number {
  const older: number = olderCatalogRows(loaded, snapKeys).length;
  if (complete || olderTotal === null) return older;
  return Math.max(older, olderTotal - (loaded.length - older));
}

export interface AllTopicsTotalInput {
  catalogReady: boolean;
  /** 准确的更早话题数（older=1 第一页的 total）；老服务端不给时是 null */
  olderTotal: number | null;
  /** 索引一共几行（catalog_total）；不知道是 null */
  catalogTotal: number | null;
  catalogComplete: boolean;
  /** 已加载的更早索引行 */
  catalogRows: readonly TopicCatalogRow[];
  snapTopicKeys: readonly string[];
  ledger: TopicLedger | null;
}

/** 全部话题统一总数口径（看板右上角与全部话题页头共用）：
 *  1. 索引就绪且知道准确更早数时，取「近期快照话题数 + 更早话题数」（第一页就准，不随翻页变）；
 *  2. 老服务端（不给更早数）时，拉齐后取「索引行数 + 快照里尚未进索引的新话题数」，没拉齐取 max(索引行数, 快照话题数)；
 *  3. 索引未就绪时，退回总账（看板 + 历史 + 编号前）与快照话题数的较大值。 */
export function computeAllTopicsTotal(input: AllTopicsTotalInput): number {
  const snapCount: number = input.snapTopicKeys.length;
  if (input.catalogReady && input.olderTotal !== null) {
    const snapKeys = new Set<string>(input.snapTopicKeys);
    const older: number = countOlder(input.catalogRows, snapKeys, input.olderTotal, input.catalogComplete);
    return Math.max(input.catalogTotal ?? 0, snapCount + older);
  }
  if (input.catalogReady && input.catalogTotal !== null) {
    if (input.catalogComplete) {
      const keys = new Set<string>(input.catalogRows.map((r: TopicCatalogRow) => r.key));
      let extra = 0;
      for (const k of input.snapTopicKeys) if (!keys.has(k)) extra += 1;
      return Math.max(input.catalogTotal, keys.size + extra);
    }
    return Math.max(input.catalogTotal, snapCount);
  }
  if (input.ledger) {
    const ledgerTopics: number = input.ledger.rows.board + input.ledger.rows.archive + input.ledger.old_on_board;
    if (ledgerTopics > 0) return Math.max(ledgerTopics, snapCount);
  }
  return snapCount;
}

export interface ProjectTopicCounts {
  /** 近期快照外的更早成员（当前已加载页） */
  olderRows: TopicCatalogRow[];
  /** 更早成员总数：服务端给的准确数（含未翻到的后续页）；不知道时只数已加载的 */
  olderTotal: number;
  /** 全部成员总数（近期成员 + 更早成员，不重复计数也不漏未跑过任务的新话题） */
  allTotal: number;
}

/** 计算某个专项的近期成员、更早成员与全部成员数；catalogRows 是这个专项 older=1 拉到的索引行，olderTotal 是它第一页的准确更早数 */
export function computeProjectTopicCounts(
  recentTopics: readonly SnapshotTopic[],
  catalogRows: readonly TopicCatalogRow[],
  olderTotal: number | null,
  hasMore: boolean,
): ProjectTopicCounts {
  const snapKeys = new Set<string>(recentTopics.map((t: SnapshotTopic) => t.key));
  const olderRows: TopicCatalogRow[] = olderCatalogRows(catalogRows, snapKeys);
  const older: number = countOlder(catalogRows, snapKeys, olderTotal, !hasMore);
  return { olderRows, olderTotal: older, allTotal: recentTopics.length + older };
}
