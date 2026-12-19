// 统一全库检索引擎原语（docs/web.md）：侧栏筛选框、⌘K 快切、搜索页与服务端 /api/search 共用同一套拆词、规范化、
// 容错匹配、结构化筛选与分档排序，不依赖数据库外部扩展（同时兼容 PGlite 与托管 Postgres）。
// 纯函数，单测在 scripts/search.test.mjs。

/** 一次最多认几个词、一个词最多几个字、整句最多几个字（多的不认，页面上照说） */
export const SEARCH_TERMS_MOST = 6;
export const SEARCH_TERM_CHARS = 64;
export const SEARCH_QUERY_CHARS = 200;

export const SEARCH_LAYERS = ['all', 'project', 'topic', 'project_topic', 'butler'] as const;
export type SearchLayer = (typeof SEARCH_LAYERS)[number];

export const SEARCH_STATUSES = ['all', 'waiting', 'running', 'result', 'stopped'] as const;
export type SearchStatus = (typeof SEARCH_STATUSES)[number];

export const SEARCH_TIME_RANGES = ['all', 'today', '7d', '30d'] as const;
export type SearchTimeRange = (typeof SEARCH_TIME_RANGES)[number];

/** 预留：后端落盘 desk_state 后可直接接入在手/已结案筛选，不推倒重做 */
export const SEARCH_DESK_STATES = ['all', 'open', 'closed'] as const;
export type SearchDeskState = (typeof SEARCH_DESK_STATES)[number];

export interface SearchFilters {
  scope?: string;
  layer?: SearchLayer;
  status?: SearchStatus;
  time?: SearchTimeRange;
  /** 可选 Unix 秒时间下界（例如浏览器按本地零点算出的“今天”） */
  after?: number;
  /** 预留：在手/已结案筛选 */
  desk?: SearchDeskState;
}

export interface NormalizedSearchFilters {
  scope: string;
  layer: SearchLayer;
  status: SearchStatus;
  time: SearchTimeRange;
  after: number;
  desk: SearchDeskState;
}

export interface SearchTerm {
  /** 小写后的字（T514、#514 都是 t514） */
  text: string;
  /** 能当话题号时的号：T514、#514、纯数字 514 都是 514；别的是 null */
  number: number | null;
  /** 写成 T 号（T514、#514）：话题级只认号，不按标题字面算 */
  code: boolean;
}

export type TopicMatchField =
  | 'number'
  | 'title'
  | 'gist'
  | 'project'
  | 'chat'
  | 'repo'
  | 'commit'
  | 'delivery'
  | 'artifact';

export interface TopicSearchFields {
  titleLower: string;
  gistLower?: string;
  projectLower?: string;
  chatLower?: string;
  repoLower?: string;
  commitsLower?: string;
  deliveryLower?: string;
  artifactLower?: string;
  ownLower?: string;
  ownCompact?: string;
  projectCompact?: string;
}

export interface TopicMatchOutcome {
  matched: boolean;
  ownMatched: boolean;
  /** 最佳整体匹配质量：0 精确子串，1 去分隔符/提交号短长前缀，2 容错模糊 */
  quality: 0 | 1 | 2;
  exactNumber: boolean;
  titlePrefix: boolean;
  titleHit: boolean;
  fields: TopicMatchField[];
  /** 统一分档：0 号精确，1 标题打头精确，2 标题命中精确，3 其余字段精确，4 规范化/提交号前缀，5 容错模糊 */
  tier: number;
}

const CODE_RE = /^[t#](\d{1,6})$/u;
const DIGITS_RE = /^\d{1,6}$/u;
const COMPACT_SEP_RE = /[-_./:\s]+/gu;
const COMPACT_SEP_CHAR_RE = /^[-_./:\s]$/u;
const COMMIT_RE = /^[0-9a-f]{6,40}$/u;
const COMMIT_TOKEN_RE = /[0-9a-f]{6,40}/gu;
const ASCII_WORD_RE = /^[a-z][a-z0-9]{3,}$/u;
const ASCII_TOKEN_RE = /[a-z0-9]+/gu;
const ASCII_IDENT_RE = /[a-z0-9]+(?:[-_./:][a-z0-9]+)*/gu;
const CJK_RE = /[\u4e00-\u9fff]/u;
const MAX_AFTER_SEC = 4_102_444_800;

/** 拆一句搜索词：NFKC（全角数字、字母变半角）、小写、按空白分开、去重；“T 514”这样号和 T 分开写的并成 t514 */
export function searchTerms(q: string): SearchTerm[] {
  const line: string = Array.from(String(q ?? '').normalize('NFKC').toLowerCase()).slice(0, SEARCH_QUERY_CHARS).join('');
  const words: string[] = line.replace(/(^|\s)([t#])\s+(\d{1,6})(?=\s|$)/gu, '$1$2$3').split(/\s+/u).filter(Boolean);
  const out: SearchTerm[] = [];
  const seen = new Set<string>();
  for (const raw of words) {
    const word: string = Array.from(raw).slice(0, SEARCH_TERM_CHARS).join('');
    const code: RegExpExecArray | null = CODE_RE.exec(word);
    const text: string = code ? `t${code[1]}` : word;
    if (seen.has(text)) continue;
    seen.add(text);
    const n: number | null = code ? Number(code[1]) : DIGITS_RE.test(word) ? Number(word) : null;
    out.push({ text, number: n !== null && n > 0 ? n : null, code: !!code });
    if (out.length >= SEARCH_TERMS_MOST) break;
  }
  return out;
}

/** 去分隔符紧缩串：让 web_history_search、web-history-search、web history search 与中英空格差异互通 */
export function compactSearchText(s: string): string {
  return s.toLowerCase().replace(COMPACT_SEP_RE, '');
}

/** O(L) Damerau-Levenshtein 编辑距离 <= 1（允许单字替换、插入、删除或相邻两字换位） */
export function editDistanceAtMostOne(a: string, b: string): boolean {
  const la: number = a.length;
  const lb: number = b.length;
  if (Math.abs(la - lb) > 1) return false;
  let i = 0;
  const lim: number = Math.min(la, lb);
  while (i < lim && a[i] === b[i]) i += 1;
  if (i === lim) return true;
  if (la === lb) {
    if (a.slice(i + 1) === b.slice(i + 1)) return true;
    return i + 1 < la && a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2);
  }
  if (la + 1 === lb) return a.slice(i) === b.slice(i + 1);
  return a.slice(i + 1) === b.slice(i);
}

/** 单词匹配并给出质量等级与命中位置：0 精确子串、1 去分隔符或长短提交号前缀、2 拼写/中文跨字容错、-1 未命中 */
export function termMatchPosition(
  termText: string,
  low: string,
  compact?: string,
  termCompact?: string,
): { quality: 0 | 1 | 2 | -1; pos: number; span: number } {
  if (!termText || !low) return { quality: -1, pos: -1, span: 0 };
  const exactPos: number = low.indexOf(termText);
  if (exactPos >= 0) return { quality: 0, pos: exactPos, span: termText.length };
  if (COMMIT_RE.test(termText)) {
    COMMIT_TOKEN_RE.lastIndex = 0;
    let m: RegExpExecArray | null = COMMIT_TOKEN_RE.exec(low);
    while (m !== null) {
      const tok: string = m[0];
      if (tok.startsWith(termText) || termText.startsWith(tok)) {
        return { quality: 1, pos: m.index, span: tok.length };
      }
      m = COMMIT_TOKEN_RE.exec(low);
    }
  }
  const tc: string = termCompact ?? compactSearchText(termText);
  const hc: string = tc.length >= 2 ? (compact ?? compactSearchText(low)) : '';
  if (tc.length >= 2 && hc.includes(tc)) {
    // 精确把紧缩命中映射回原文偏移与跨度，保证摘要截断与高亮精准框住带分隔符原词
    const first: string = tc[0];
    let pos = -1;
    let span = Math.min(termText.length, low.length);
    for (let s = low.indexOf(first); s >= 0; s = low.indexOf(first, s + 1)) {
      let li: number = s;
      let ti = 0;
      while (li < low.length && ti < tc.length) {
        const ch: string = low[li];
        if (ch === tc[ti]) {
          ti += 1;
          li += 1;
        } else if (COMPACT_SEP_CHAR_RE.test(ch)) {
          li += 1;
        } else {
          break;
        }
      }
      if (ti === tc.length) {
        pos = s;
        span = li - s;
        break;
      }
    }
    return { quality: 1, pos: pos >= 0 ? pos : 0, span };
  }
  if (tc.length >= 4 && ASCII_WORD_RE.test(tc) && !COMMIT_RE.test(termText)) {
    const isPlain: boolean = termText === tc;
    const tlen: number = tc.length;
    const hay: string = isPlain ? low : hc;
    // 鸽巢快速剪枝：1 次编辑/相邻换位绝不同时破坏首 2 字与尾 2 字（4 字词至少保留首字或尾字），直接跳过 99% 无关文本
    const mayHit: boolean = tlen >= 5
      ? (hay.includes(tc.slice(0, 2)) || hay.includes(tc.slice(-2)))
      : (hay.includes(tc[0]) || hay.includes(tc[tlen - 1]));
    if (mayHit) {
      const re: RegExp = isPlain ? ASCII_TOKEN_RE : ASCII_IDENT_RE;
      re.lastIndex = 0;
      let m: RegExpExecArray | null = re.exec(low);
      while (m !== null) {
        const rawTok: string = m[0];
        const candidates: Array<{ text: string; offset: number }> = [{ text: rawTok, offset: m.index }];
        if (!isPlain && rawTok.includes('/')) {
          let segOff = m.index;
          for (const seg of rawTok.split('/')) {
            if (seg.length >= 3) candidates.push({ text: seg, offset: segOff });
            segOff += seg.length + 1;
          }
        }
        for (const cand of candidates) {
          const tok: string = isPlain ? cand.text : cand.text.replace(COMPACT_SEP_RE, '');
          if (Math.abs(tok.length - tlen) <= 1 && editDistanceAtMostOne(tc, tok)) {
            return { quality: 2, pos: cand.offset, span: cand.text.length };
          }
          if (tlen >= 5 && tok.length > tlen + 1 && editDistanceAtMostOne(tc, tok.slice(0, tlen))) {
            return { quality: 2, pos: cand.offset, span: Math.min(cand.text.length, termText.length) };
          }
        }
        m = re.exec(low);
      }
    }
  }
  if (termText.length >= 3 && CJK_RE.test(termText)) {
    const chars: string[] = Array.from(termText);
    const first: string = chars[0];
    const maxSpan: number = chars.length + 2;
    let start: number = low.indexOf(first);
    while (start >= 0) {
      const endLim: number = Math.min(low.length, start + maxSpan);
      let cursor: number = start + first.length;
      let ok = true;
      for (let idx = 1; idx < chars.length; idx += 1) {
        const nxt: number = low.indexOf(chars[idx], cursor);
        if (nxt < 0 || nxt >= endLim) {
          ok = false;
          break;
        }
        cursor = nxt + chars[idx].length;
      }
      if (ok) return { quality: 2, pos: start, span: cursor - start };
      start = low.indexOf(first, start + 1);
    }
    for (let idx = 0; idx < chars.length - 1; idx += 1) {
      if (chars[idx] === chars[idx + 1]) continue;
      const swapped: string = `${chars.slice(0, idx).join('')}${chars[idx + 1]}${chars[idx]}${chars.slice(idx + 2).join('')}`;
      const spos: number = low.indexOf(swapped);
      if (spos >= 0) return { quality: 2, pos: spos, span: swapped.length };
    }
  }
  return { quality: -1, pos: -1, span: 0 };
}

export function termMatchQuality(
  termText: string,
  low: string,
  compact?: string,
  termCompact?: string,
): 0 | 1 | 2 | -1 {
  return termMatchPosition(termText, low, compact, termCompact).quality;
}

/** 零扩展容错召回切片（鸽巢原理 + 无分隔符锚点）：供 PGlite / Postgres / SQLite 召回候选后再精确校验 */
export function fuzzyRecallNeedles(terms: readonly SearchTerm[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const add = (s: string): void => {
    if (s.length >= 2 && !seen.has(s)) {
      seen.add(s);
      out.push(s);
    }
  };
  for (const term of terms) {
    if (term.code || term.number !== null) continue;
    const parts: string[] = term.text.split(COMPACT_SEP_RE).filter((p: string) => p.length >= 2);
    if (parts.length > 1) {
      for (const p of parts) add(p);
    }
    const chars: string[] = Array.from(term.text);
    if (chars.length >= 4) {
      const mid: number = Math.floor(chars.length / 2);
      add(chars.slice(0, mid).join(''));
      add(chars.slice(mid).join(''));
      // 无分隔符长英文连写词（如 webhistorysearch 查 web_history_search）：补首 3 / 尾 3 字锚点确保跨下划线召回
      if (parts.length === 1 && chars.length >= 6 && ASCII_WORD_RE.test(term.text)) {
        add(term.text.slice(0, 3));
        add(term.text.slice(-3));
      }
    } else if (chars.length === 3 && CJK_RE.test(term.text)) {
      add(chars.slice(0, 2).join(''));
      add(chars.slice(1).join(''));
    }
    if (COMMIT_RE.test(term.text) && term.text.length > 7) {
      add(term.text.slice(0, 7));
    }
  }
  return out;
}

/** 快速判断一组搜索词是否能在纯精确/紧缩下命中某条话题（零 Set/正则分配，专供 1,000+ 话题热循环） */
export function fastTopicTier(
  terms: readonly SearchTerm[],
  termCompacts: readonly string[],
  number: number | null,
  titleLower: string,
  ownLower: string,
  ownCompact: string,
  projectLower: string,
  projectCompact: string,
): number {
  let ownMatched = false;
  let exactNumber = false;
  let titlePrefix = false;
  let titleHit = false;
  let worstQ = 0;
  for (let i = 0; i < terms.length; i += 1) {
    const t: SearchTerm = terms[i];
    const numHit: boolean = t.number !== null && number === t.number;
    if (t.code) {
      if (!numHit) return -1;
      ownMatched = true;
      exactNumber = true;
      continue;
    }
    if (numHit) {
      ownMatched = true;
      exactNumber = true;
    }
    if (ownLower.includes(t.text)) {
      ownMatched = true;
      if (titleLower.includes(t.text)) {
        titleHit = true;
        if (titleLower.startsWith(t.text)) titlePrefix = true;
      }
      continue;
    }
    const tc: string = termCompacts[i];
    if (tc.length >= 2 && ownCompact.includes(tc)) {
      ownMatched = true;
      if (worstQ < 1) worstQ = 1;
      continue;
    }
    if (projectLower && projectLower.includes(t.text)) {
      continue;
    }
    if (numHit) continue;
    if (tc.length >= 2 && projectCompact && projectCompact.includes(tc)) {
      if (worstQ < 1) worstQ = 1;
      continue;
    }
    return -1;
  }
  if (!ownMatched) return -1;
  if (exactNumber) return 0;
  if (worstQ === 0) return titlePrefix ? 1 : titleHit ? 2 : 3;
  return 4;
}
export function termsHitTopic(terms: readonly SearchTerm[], number: number | null, hay: string): boolean {
  if (!terms.length) return false;
  const compact: string = compactSearchText(hay);
  return terms.every((t: SearchTerm) => {
    if (t.number !== null && number === t.number) return true;
    if (t.code) return false;
    return termMatchQuality(t.text, hay, compact) >= 0;
  });
}

/** 统一话题多字段匹配与打分（侧栏、⌘K、搜索页服务端共用同一套口径，要求至少一词命中话题自身字段或编号） */
export function topicFieldMatch(
  terms: readonly SearchTerm[],
  number: number | null,
  f: TopicSearchFields,
): TopicMatchOutcome {
  const miss: TopicMatchOutcome = {
    matched: false,
    ownMatched: false,
    quality: 0,
    exactNumber: false,
    titlePrefix: false,
    titleHit: false,
    fields: [],
    tier: 9,
  };
  if (!terms.length) return miss;
  const gist: string = f.gistLower ?? '';
  const chat: string = f.chatLower ?? '';
  const repo: string = f.repoLower ?? '';
  const commits: string = f.commitsLower ?? '';
  const delivery: string = f.deliveryLower ?? '';
  const artifact: string = f.artifactLower ?? '';
  const project: string = f.projectLower ?? '';
  const ownLower: string = f.ownLower ?? `${f.titleLower} ${gist} ${chat} ${repo} ${commits} ${delivery} ${artifact}`;
  const ownCompact: string = f.ownCompact ?? compactSearchText(ownLower);
  const projectCompact: string = f.projectCompact ?? (project ? compactSearchText(project) : '');

  let ownMatched = false;
  let exactNumber = false;
  let titlePrefix = false;
  let titleHit = false;
  let worstQuality: 0 | 1 | 2 = 0;
  const fieldSet = new Set<TopicMatchField>();

  for (let i = 0; i < terms.length; i += 1) {
    const t: SearchTerm = terms[i];
    const numHit: boolean = t.number !== null && number === t.number;
    if (t.code) {
      if (!numHit) return miss;
      ownMatched = true;
      exactNumber = true;
      fieldSet.add('number');
      continue;
    }
    if (numHit) {
      ownMatched = true;
      exactNumber = true;
      fieldSet.add('number');
    }
    const tc: string = compactSearchText(t.text);
    const ownQ: 0 | 1 | 2 | -1 = termMatchQuality(t.text, ownLower, ownCompact, tc);
    const projQ: 0 | 1 | 2 | -1 = project ? termMatchQuality(t.text, project, projectCompact, tc) : -1;
    if (!numHit && ownQ < 0 && projQ < 0) return miss;

    let bestTermQ: 0 | 1 | 2 = numHit ? 0 : 2;
    if (ownQ !== -1) {
      ownMatched = true;
      if (ownQ < bestTermQ) bestTermQ = ownQ;
      const tq: 0 | 1 | 2 | -1 = termMatchQuality(t.text, f.titleLower, undefined, tc);
      if (tq >= 0) {
        fieldSet.add('title');
        if (tq === 0) {
          titleHit = true;
          if (f.titleLower.startsWith(t.text)) titlePrefix = true;
        }
      }
      if (gist && termMatchQuality(t.text, gist, undefined, tc) >= 0) fieldSet.add('gist');
      if (chat && termMatchQuality(t.text, chat, undefined, tc) >= 0) fieldSet.add('chat');
      if (repo && termMatchQuality(t.text, repo, undefined, tc) >= 0) fieldSet.add('repo');
      if (commits && termMatchQuality(t.text, commits, undefined, tc) >= 0) fieldSet.add('commit');
      if (delivery && termMatchQuality(t.text, delivery, undefined, tc) >= 0) fieldSet.add('delivery');
      if (artifact && termMatchQuality(t.text, artifact, undefined, tc) >= 0) fieldSet.add('artifact');
    }
    if (projQ !== -1) {
      fieldSet.add('project');
      if (projQ < bestTermQ) bestTermQ = projQ;
    }
    if (bestTermQ > worstQuality) worstQuality = bestTermQ;
  }

  if (!ownMatched) return miss;
  const tier: number = exactNumber
    ? 0
    : worstQuality === 0
      ? (titlePrefix ? 1 : titleHit ? 2 : 3)
      : worstQuality === 1
        ? 4
        : 5;
  return {
    matched: true,
    ownMatched,
    quality: worstQuality,
    exactNumber,
    titlePrefix,
    titleHit,
    fields: [...fieldSet],
    tier,
  };
}

/** 归一化结构化筛选参数（入口一次校验，内部直接信任结果） */
export function normalizeSearchFilters(raw?: Partial<Record<keyof SearchFilters, unknown>> | null): NormalizedSearchFilters {
  const scopeRaw: string = typeof raw?.scope === 'string' ? raw.scope.trim() : '';
  const layerRaw: unknown = typeof raw?.layer === 'string' ? raw.layer.trim() : 'all';
  const statusRaw: unknown = typeof raw?.status === 'string' ? raw.status.trim() : 'all';
  const timeRaw: unknown = typeof raw?.time === 'string' ? raw.time.trim() : 'all';
  const deskRaw: unknown = typeof raw?.desk === 'string' ? raw.desk.trim() : 'all';
  const afterNum: number = typeof raw?.after === 'number'
    ? raw.after
    : typeof raw?.after === 'string' && /^\d{1,11}$/u.test(raw.after.trim())
      ? Number(raw.after.trim())
      : 0;
  return {
    scope: scopeRaw || 'all',
    layer: (SEARCH_LAYERS as readonly unknown[]).includes(layerRaw) ? (layerRaw as SearchLayer) : 'all',
    status: (SEARCH_STATUSES as readonly unknown[]).includes(statusRaw) ? (statusRaw as SearchStatus) : 'all',
    time: (SEARCH_TIME_RANGES as readonly unknown[]).includes(timeRaw) ? (timeRaw as SearchTimeRange) : 'all',
    after: Number.isInteger(afterNum) && afterNum > 0 && afterNum <= MAX_AFTER_SEC ? afterNum : 0,
    desk: (SEARCH_DESK_STATES as readonly unknown[]).includes(deskRaw) ? (deskRaw as SearchDeskState) : 'all',
  };
}

export function hasActiveSearchFilters(f: SearchFilters | NormalizedSearchFilters | null | undefined): boolean {
  if (!f) return false;
  return Boolean(
    (f.layer && f.layer !== 'all')
    || (f.status && f.status !== 'all')
    || (f.time && f.time !== 'all')
    || (typeof f.after === 'number' && f.after > 0)
    || (f.desk && f.desk !== 'all'),
  );
}

/** 浏览器本地时区今日 00:00 的 Unix 秒 */
export function localTodayStartSec(nowMs: number = Date.now()): number {
  const d = new Date(nowMs);
  d.setHours(0, 0, 0, 0);
  return Math.floor(d.getTime() / 1000);
}

/** 时间范围筛选 Unix 秒下界（0 表示不限） */
export function timeRangeCutoff(time: SearchTimeRange, nowSec: number = Math.floor(Date.now() / 1000), explicitAfter = 0): number {
  if (explicitAfter > 0) return explicitAfter;
  if (time === 'today') return Math.max(0, nowSec - 86400);
  if (time === '7d') return Math.max(0, nowSec - 7 * 86400);
  if (time === '30d') return Math.max(0, nowSec - 30 * 86400);
  return 0;
}

/** 按会话层级筛选：专项(lead)、普通话题(独立topic 或轻分组内 topic)、专项的话题(非轻分组有 projectKey 的 topic)、管家(butler) */
export function matchesSearchLayer(
  kind: string,
  projectKey: string | null | undefined,
  layer: SearchLayer,
  groupProjectIds?: ReadonlySet<string>,
): boolean {
  if (layer === 'all') return true;
  if (layer === 'butler') return kind === 'butler';
  if (layer === 'project') return kind === 'lead';
  const inManagedProject: boolean = Boolean(projectKey && !(groupProjectIds && groupProjectIds.has(projectKey)));
  if (layer === 'project_topic') return kind === 'topic' && inManagedProject;
  if (layer === 'topic') return kind === 'topic' && !inManagedProject;
  return true;
}

/** 按话题状态筛选：waiting 待处理(等你)、running 在做(在做/排队)、result 已产出(有结果/做完)、stopped 报错停住(停住了/可能卡住) */
export function matchesSearchStatus(tone: string | null | undefined, status: SearchStatus): boolean {
  if (status === 'all') return true;
  const t: string = (tone ?? '').toLowerCase();
  if (status === 'waiting') return t === 'waiting';
  if (status === 'running') return t === 'running' || t === 'queued';
  if (status === 'result') return t === 'result' || t === 'done';
  if (status === 'stopped') return t === 'stopped' || t === 'stuck';
  return true;
}

export function matchesSearchTime(at: number, cutoff: number): boolean {
  return cutoff <= 0 || at >= cutoff;
}

/** 预留 desk_state 筛选判断：后端一期落盘 desk_state 后直接生效，未落盘的话题默认按 open 处理 */
export function matchesDeskState(deskState: string | null | undefined, desk: SearchDeskState): boolean {
  if (desk === 'all') return true;
  const cur: string = deskState === 'closed' || deskState === 'ephemeral' ? deskState : 'open';
  return cur === desk;
}

/** 更早话题索引（topic_catalog）在当前结构化筛选下是否适用（无状态列，任意状态筛选下均不混入未知状态老话题） */
export function allowsOlderCatalog(filters: Pick<NormalizedSearchFilters, 'layer' | 'status' | 'desk'>): boolean {
  if (filters.layer === 'butler' || filters.layer === 'project') return false;
  if (filters.status !== 'all') return false;
  if (filters.desk === 'open') return false;
  return true;
}

/** 一段字里每个词命中的位置，拆成 [字, 是否命中]：页面高亮用，几个词各自都标出来，重叠的并起来；支持精确优先与容错回退 */
export function markParts(text: string, terms: readonly SearchTerm[]): Array<[string, boolean]> {
  const low: string = text.toLowerCase();
  const on: boolean[] = new Array<boolean>(text.length).fill(false);
  for (const t of terms) {
    if (!t.text) continue;
    let foundExact = false;
    for (let i = low.indexOf(t.text); i >= 0; i = low.indexOf(t.text, i + t.text.length)) {
      foundExact = true;
      on.fill(true, i, i + t.text.length);
    }
    if (!foundExact && !t.code) {
      const m = termMatchPosition(t.text, low);
      if (m.quality > 0 && m.pos >= 0 && m.span > 0) {
        on.fill(true, m.pos, Math.min(text.length, m.pos + m.span));
      }
    }
  }
  const out: Array<[string, boolean]> = [];
  let start = 0;
  for (let i = 1; i <= text.length; i += 1) {
    if (i === text.length || on[i] !== on[start]) {
      out.push([text.slice(start, i), on[start] ?? false]);
      start = i;
    }
  }
  return out.filter(([s]) => s.length > 0);
}
