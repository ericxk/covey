/**
 * 全部话题索引（/api/catalog）的纯函数整理：行合并去重、抽取近期快照外的更早话题、本地过滤匹配、全站与专项总数口径。
 * 无 React/DOM 依赖，可直接单测。
 */
import type { SnapshotTopic, TopicCatalogRow, TopicLedger } from '@shared/api.interface';
import { searchTerms, type SearchTerm } from '@shared/search';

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
  limit?: number;
}

function rowMatchesTerm(r: TopicCatalogRow, term: SearchTerm, projectTitle: string): boolean {
  if (term.code) return r.number !== null && r.number === term.number;
  if (term.number !== null && r.number !== null && r.number === term.number) return true;
  const hay: string = `${r.title} ${projectTitle} ${r.essence}`.toLowerCase();
  return hay.includes(term.text);
}

/** 在更早话题索引中按空格分词匹配（每词必中 T 号、标题、专项名或要点），T 号精确命中置顶，其余按最后活动新的在前 */
export function matchCatalogTopics(
  catalogRows: readonly TopicCatalogRow[],
  excludeKeys: ReadonlySet<string>,
  rawQuery: string,
  opts: CatalogMatchOpts = {},
): TopicCatalogRow[] {
  const terms: SearchTerm[] = searchTerms(rawQuery);
  if (terms.length === 0) return [];
  const exactNums = new Set<number>(terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : [])));
  const hits: TopicCatalogRow[] = [];
  for (const r of catalogRows) {
    if (excludeKeys.has(r.key)) continue;
    if (opts.excludeGroups && r.chat) continue;
    if (opts.chat && r.chat !== opts.chat) continue;
    if (opts.projectKey === '__loose__') {
      if (r.project_key) continue;
    } else if (opts.projectKey) {
      if (r.project_key !== opts.projectKey) continue;
    }
    const pTitle: string = r.project_key ? (opts.projectTitles?.get(r.project_key) ?? '') : '';
    if (terms.every((t: SearchTerm) => rowMatchesTerm(r, t, pTitle))) hits.push(r);
  }
  hits.sort((a: TopicCatalogRow, b: TopicCatalogRow) => {
    const ae: number = a.number !== null && exactNums.has(a.number) ? 1 : 0;
    const be: number = b.number !== null && exactNums.has(b.number) ? 1 : 0;
    if (ae !== be) return be - ae;
    return cmpCatalogDesc(a, b);
  });
  return opts.limit && opts.limit > 0 ? hits.slice(0, opts.limit) : hits;
}

export interface AllTopicsTotalInput {
  catalogReady: boolean;
  catalogTotal: number | null;
  catalogComplete: boolean;
  catalogByKey: ReadonlyMap<string, TopicCatalogRow>;
  snapTopicKeys: readonly string[];
  ledger: TopicLedger | null;
}

/** 全部话题统一总数口径（看板右上角与全部话题页头共用）：
 *  1. 索引已就绪且全部拉齐时，取「索引行数 + 快照里尚未进索引的新话题数」；
 *  2. 索引就绪但尚未拉全时，取 max(catalogTotal, 快照话题数)；
 *  3. 索引未就绪时，退回总账（看板 + 历史 + 编号前）与快照话题数的较大值。 */
export function computeAllTopicsTotal(input: AllTopicsTotalInput): number {
  const snapCount: number = input.snapTopicKeys.length;
  if (input.catalogReady && input.catalogTotal !== null) {
    if (input.catalogComplete) {
      let extra = 0;
      for (const k of input.snapTopicKeys) if (!input.catalogByKey.has(k)) extra += 1;
      return Math.max(input.catalogTotal, input.catalogByKey.size + extra);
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
  /** 更早成员总数（含未翻到的后续页） */
  olderTotal: number;
  /** 全部成员总数（近期成员 + 更早成员，不重复计数也不漏未跑过任务的新话题） */
  allTotal: number;
}

/** 计算某个专项的近期成员、更早成员与全部成员数 */
export function computeProjectTopicCounts(
  recentTopics: readonly SnapshotTopic[],
  catalogRows: readonly TopicCatalogRow[],
  catalogTotal: number | null,
  catalogReady: boolean,
  hasMore: boolean,
): ProjectTopicCounts {
  const snapKeys = new Set<string>(recentTopics.map((t: SnapshotTopic) => t.key));
  const olderRows: TopicCatalogRow[] = olderCatalogRows(catalogRows, snapKeys);
  if (!catalogReady || catalogTotal === null) {
    return { olderRows, olderTotal: olderRows.length, allTotal: recentTopics.length + olderRows.length };
  }
  const unloadedOlder: number = hasMore ? Math.max(0, catalogTotal - catalogRows.length) : 0;
  const olderTotal: number = olderRows.length + unloadedOlder;
  return {
    olderRows,
    olderTotal,
    allTotal: recentTopics.length + olderTotal,
  };
}
