/* 专项页共享的纯函数辅助：耗时文案、复盘摘要、目标全文展开判断、纯文本预览与更早话题搜索。
 * 新版「简报」与单事脉络投影见 briefLines.ts，页面在 ProjectBriefOne.tsx，单测在 scripts/brief-one.test.mjs。 */
import type { ChecklistItem, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import { searchTerms, type SearchTerm } from '@shared/search';
import { matchCatalogTopics, mergeCatalogRows, type ProjectCatalogStatus } from '@client/src/data/catalogData';
import { itemName } from './briefData';
import type { Lane, ReportModel } from './reportData';

/** “2 小时 59 分”“3 天 2 小时”：等了多久，到分钟 */
export function waited(sec: number): string {
  const s: number = Math.max(0, Math.round(sec));
  const d: number = Math.floor(s / 86400);
  const h: number = Math.floor((s % 86400) / 3600);
  const m: number = Math.floor((s % 3600) / 60);
  if (d) return h ? `${d} 天 ${h} 小时` : `${d} 天`;
  if (h) return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  return m ? `${m} 分` : '刚刚';
}

/** 自动那行里的条目编号（c3、c7）换成条目名：页面上不露编号 */
export const named = (text: string, items: readonly ChecklistItem[]): string =>
  text.replace(/\bc(\d+)\b/gu, (m: string) => {
    const it = items.find((x) => x.id === m);
    return it ? `「${itemName(it)}」` : m;
  });

/** 复盘条的数：找你几次（负责人代答几次）、返工几次、等你最久的三次 */
export interface Retro {
  asked: number;
  byLead: number;
  rework: number;
  longest: { sec: number; who: string }[];
}

export function retroOf(model: ReportModel | null): Retro | null {
  if (!model) return null;
  const waits: { sec: number; who: string }[] = model.lanes
    .flatMap((l: Lane) => l.waits.map((w) => ({ sec: w.e - w.s, who: l.lead ? '负责人' : `T${l.label.replace(/^T/u, '')}` })))
    .sort((x, y) => y.sec - x.sec)
    .slice(0, 3);
  return { asked: model.questions.length, byLead: model.leadAnswered, rework: model.reworks.length, longest: waits };
}

/** 去掉目标文案前自带的“目标：”前缀 */
export const cleanGoalText = (goal: string | undefined): string =>
  (goal || '').replace(/^\s*目标\s*[:：]\s*/u, '').trim();

/** 专项更早成员没拿全时补的一句；正常时是 null */
export interface OlderCatalogNote {
  text: string;
  retry: boolean;
}

export function olderCatalogNote(status: ProjectCatalogStatus, moreFailed: boolean): OlderCatalogNote | null {
  if (status === 'loading') return { text: '正在载入更早话题…', retry: false };
  if (status === 'failed') return { text: '更早话题暂时没加载出来', retry: true };
  if (status === 'unavailable') return { text: '更早话题暂时查不到，先列近期的', retry: false };
  if (status === 'stale') return { text: '更早话题没刷新成功，先列上次的', retry: true };
  if (status === 'partial') return { text: '更早话题可能没列全', retry: true };
  if (moreFailed) return { text: '后面的更早话题没加载出来', retry: true };
  return null;
}

/** 专项话题搜索里更早成员最多列几个（多的标出剩余个数） */
export const BRIEF_OLDER_MATCH_MOST = 60;

export interface BriefOlderSearchInput {
  query: string;
  /** 已加载的更早成员（近期快照外的） */
  loaded: readonly TopicCatalogRow[];
  /** 按号直查的结果（useCatalogNumber） */
  byNumber: { rows: readonly TopicCatalogRow[]; settled: boolean };
  projectKey: string;
  /** 近期快照里这个专项的话题：按号直查到的近期话题不重复列，T 号在近期里找到了也算查完 */
  recent: readonly SnapshotTopic[];
  hasMore: boolean;
  status: ProjectCatalogStatus;
  moreFailed: boolean;
}

export interface BriefOlderSearch {
  rows: TopicCatalogRow[];
  /** 匹配到的更早成员超过 BRIEF_OLDER_MATCH_MOST 时，没列出的个数 */
  cut: number;
  /** 这轮搜索是否已经查完这个专项的更早成员 */
  done: boolean;
}

/** 搜本专项的更早成员：合并已加载分页与按号直查结果，严格限定 projectKey */
export function briefOlderSearch(input: BriefOlderSearchInput): BriefOlderSearch {
  const terms: SearchTerm[] = searchTerms(input.query);
  if (!terms.length) return { rows: [], cut: 0, done: true };
  const ours = (r: TopicCatalogRow): boolean => r.project_key === input.projectKey;
  const pool: TopicCatalogRow[] = mergeCatalogRows(input.loaded.filter(ours), input.byNumber.rows.filter(ours));
  const recentKeys = new Set<string>(input.recent.map((t: SnapshotTopic) => t.key));
  const all: TopicCatalogRow[] = matchCatalogTopics(pool, recentKeys, input.query);
  const rows: TopicCatalogRow[] = all.slice(0, BRIEF_OLDER_MATCH_MOST);
  const paged: boolean = input.status === 'ready' && !input.hasMore && !input.moreFailed;
  const code: number | null = terms.length === 1 && terms[0].code ? terms[0].number : null;
  const codeDone: boolean = code !== null
    && (input.byNumber.settled || input.recent.some((t: SnapshotTopic) => t.number === code) || all.some((r: TopicCatalogRow) => r.number === code));
  return { rows, cut: all.length - rows.length, done: paged || codeDone };
}

/** 只输了一个号（12、T12），近期和已加载的更早成员里都没有它：返回要按号直查的号，否则 null */
export function briefLookupNumber(query: string, recent: readonly SnapshotTopic[], loaded: readonly TopicCatalogRow[]): number | null {
  const terms: SearchTerm[] = searchTerms(query);
  const n: number | null = terms.length === 1 ? terms[0].number : null;
  if (n === null) return null;
  if (recent.some((t: SnapshotTopic) => t.number === n)) return null;
  return loaded.some((r: TopicCatalogRow) => r.number === n) ? null : n;
}

/** 简报目标单行截断的展开按钮状态：有背景或实测溢出时提供全文/背景切换 */
export function briefGoalToggle(opts: {
  hasBg: boolean;
  goalOverflow: boolean;
  open: boolean;
}): { show: boolean; label: string } {
  if (opts.hasBg) {
    return { show: true, label: opts.open ? '收起' : '全文与背景' };
  }
  if (opts.goalOverflow || opts.open) {
    return { show: true, label: opts.open ? '收起' : '全文' };
  }
  return { show: false, label: '' };
}

/** 话题列表与预览的纯文本摘要：去掉 Markdown 记号，不动路径与提交号里的连字符 */
export function plainPreview(text: string): string {
  return (text || '')
    .replace(/```[\s\S]*?```/gu, ' ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/gu, '$1')
    .replace(/\*\*(?=\S)([\s\S]+?)(?<=\S)\*\*/gu, '$1')
    .replace(/`([^`\n]+)`/gu, '$1')
    .replace(/^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)/gmu, '')
    .replace(/[*`]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
}
