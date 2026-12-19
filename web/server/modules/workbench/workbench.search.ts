/**
 * 统一全库检索服务端（GET /api/search?v=2）：共用 shared/search.ts 的拆词、规范化、容错匹配与结构化筛选，
 * 覆盖标题、topic_gist、正文、产物文件名、仓库名、提交号与交付状态，兼容本地 PGlite 18.7 与托管 Postgres 17.5（零外部扩展）。
 *
 * - 话题级：SQL 只做结构化筛选（scope/layer/status/time/desk）后拉轻量列，在 Node 侧用 shared/search.ts topicFieldMatch 统一匹配打分，
 *   保证侧栏、⌘K 与搜索页的字段覆盖、容错与排序口径一致。
 * - 轮次级：保留 || '' 防 PG 17.5 TOAST 22021、jsonb_path_query_first 保护非对象 JSONB、offset 0 lateral 栅栏；一次解出 artifacts 与 delivery，
 *   优先走精确/去分隔符/长短提交号 SQL 召回，命中不足时按鸽巢半段做有上限的零扩展容错补召回并由 Node 侧精确校验与截片段。
 * - 分页与扩展口：支持 offset / limit 分页，返回 total_groups / next_offset / more；预留 desk_state 筛选口。
 */
import { sql, type SQL } from 'drizzle-orm';
import {
  SEARCH_ARCHIVE_MOST,
  SEARCH_GROUPS_MOST,
  SEARCH_PROJECTS_MOST,
  SEARCH_TURNS_SHOWN,
  type SearchArchiveHit,
  type SearchField,
  type SearchGroup,
  type SearchHit,
  type SearchProjectHit,
  type SearchResult,
  type SearchTurnHit,
  type TopicArchiveRow,
  type TopicKind,
} from '@shared/api.interface';
import {
  allowsOlderCatalog,
  compactSearchText,
  fuzzyRecallNeedles,
  normalizeSearchFilters,
  searchTerms,
  termMatchPosition,
  termMatchQuality,
  termsHitTopic,
  timeRangeCutoff,
  topicFieldMatch,
  type NormalizedSearchFilters,
  type SearchFilters,
  type SearchTerm,
  type TopicMatchOutcome,
} from '@shared/search';
import { CatalogReads } from './workbench.catalog';
import type { Executes } from './workbench.guard';
import { arr, asRows, num, obj, safeJson, str } from './workbench.util';

/** 一轮给人看的正文：用户那一轮是改过的 display（没有就是 body），别的轮次就是 body。先 || '' 防 PG 17.5 TOAST 22021 */
const BODY = sql.raw(`(case when u.role = 'owner' then coalesce(nullif(u.data->>'display', ''), u.body) else u.body end || '')`);
/** 一轮的时刻：结束、开始，都没有就是写进库的时刻 */
const TURN_AT = sql.raw(`coalesce(case when jsonb_typeof(d.ended_at) = 'number' then (d.ended_at)::float8 end,
  case when jsonb_typeof(d.started_at) = 'number' then (d.started_at)::float8 end, extract(epoch from u._updated_at))`);
/** 一次从 u.data 取出轮次搜索所需字段，并用 jsonpath 防非对象 JSONB 让 jsonb_to_record 报错 */
const TURN_FIELDS = sql.raw(`cross join lateral (select r.ended_at, r.started_at, r.merged, r.artifacts, r.delivery
          from jsonb_to_record(coalesce(jsonb_path_query_first(u.data, 'strict $ ? (@.type() == "object")'), '{}'::jsonb))
            as r(ended_at jsonb, started_at jsonb, merged text, artifacts jsonb, delivery jsonb) offset 0) d`);
const KIND = sql.raw(`coalesce(nullif(t.data->>'kind', ''), 'topic')`);
const CHAT = sql.raw(`coalesce(t.data->'chat'->>'key', '')`);
const TONE = sql.raw(`coalesce(nullif(t.data->'view'->>'tone', ''), nullif(t.data->>'tone', ''), '')`);
const DESK = sql.raw(`coalesce(nullif(t.data->>'desk_state', ''), 'open')`);
const SNIP_BEFORE = 40;
const SNIP_CHARS = 120;
const PAGE_LIMIT_MAX = 100;
const PAGE_OFFSET_MAX = 2000;
/** 固定轮次聚合召回窗口：在 200 组内全量并入 merge 排序，保证翻页零重复、总数零跳变且精确 T 号置顶不漏 */
const TURN_GROUP_WINDOW = 200;
/** 单字高频查询的轮次扫描预算（先按话题筛选收窄，再按最近更新时间倒序截断），防大表全扫拖慢 */
const SINGLE_CHAR_TURN_SCAN = 8000;
/** 二阶段容错补召回的固定精确会话阈值（独立于 offset，避免翻页途中突然注入容错导致总数跳变，也避免 >=40 精确命中时白扫全表） */
const FUZZY_TRIGGER_MAX = SEARCH_GROUPS_MOST;
const FUZZY_TURN_CAND_LIMIT = 240;
const COMMIT_LONG_RE = /^[0-9a-f]{8,40}$/u;
const FILE_URI_PATH_RE = /file:\/\/(?:localhost)?\/+(?:[a-zA-Z]:[/\\])?[^\s"'`<>()[\]{},，、。；;：:]+/giu;
const LOCAL_ABS_PATH_RE =
  /(^|[\s"'`=(\[（:：,，、。；;])(?:~\/[^\s"'`<>()[\]{},，、。；;：:]+|[a-zA-Z]:[/\\][^\s"'`<>()[\]{},，、。；;：:]+|\/(?:mnt|home|Users|var|tmp|opt|srv|etc|root|data|Volumes|workspace|work|private|usr|lib)(?:\/[^\s"'`<>()[\]{},，、。；;：:]+)+|\/(?!api\/|openapi\/|topics\/|projects\/|settings\/|apps\/|docs\/|browser\/)[^\s"'`<>()[\]{},，、。；;：:/]+(?:\/[^\s"'`<>()[\]{},，、。；;：:/]+){2,})/gu;

export interface SearchQueryOptions extends SearchFilters {
  limit?: number;
  offset?: number;
}

interface TurnRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  seq: number;
  role: string;
  by: string | null;
  snippet: string | null;
  body_text?: string | null;
  artifacts_text: string | null;
  delivery_text: string | null;
  commit_text?: string | null;
  body_hit: boolean;
  at: number;
  n: number;
  last: number;
  total_g?: number;
  scan_truncated?: boolean;
  all_g_keys?: unknown;
  chat: string | null;
  tone: string | null;
  quality?: number;
  fields?: SearchField[];
}

interface TurnRowsOutcome {
  rows: TurnRow[];
  allTurnTopicKeys: string[];
  scanTruncated: boolean;
}

interface FuzzyTurnCand {
  key: string;
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  chat: string | null;
  tone: string | null;
  seq: number;
  role: string;
  by: string | null;
  at: number;
  body_text: string | null;
  artifacts_text: string | null;
  delivery_text: string | null;
  commit_text?: string | null;
  topic_text: string | null;
}

interface TopicDbRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  chat: string | null;
  at: number;
  tone: string | null;
  gist_essence: string | null;
  gist_goal: string | null;
  gist_involves: string | null;
  gist_changed: string | null;
  gist_related: unknown;
  project_title: string | null;
  chat_name: string | null;
  workspace: string | null;
  repos_json: unknown;
  delivery_state_json: unknown;
  search_commits_json: unknown;
  search_artifacts_json: unknown;
}

interface MatchedTopicRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  chat: string;
  tone: string;
  at: number;
  repos: string[];
  commits: string[];
  artifacts: string[];
  delivery_label: string;
  outcome: TopicMatchOutcome;
}

interface ProjectRow {
  key: string;
  title: string;
  status: string;
  goal: string | null;
  at: number;
}

const kindOf = (v: string): TopicKind => (v === 'butler' ? 'butler' : v === 'lead' ? 'lead' : 'topic');
const oneLine = (s: string | null): string => str(s).replace(/\s+/gu, ' ').trim();
const any = (parts: SQL[]): SQL => sql`(${sql.join(parts, sql` or `)})`;
const all = (parts: SQL[]): SQL => sql`(${sql.join(parts, sql` and `)})`;

function parseJsonValue(v: unknown): unknown {
  return typeof v === 'string' ? safeJson(v) : v;
}

/** 路径短名清洗：workspace/仓库/产物名如误带绝对路径，只保留末尾目录/文件名，根路径清空，不泄露本机目录结构 */
function cleanShortName(raw: string): string {
  let s: string = raw.trim();
  if (!s) return '';
  if (/^file:\/\//iu.test(s)) {
    s = s.replace(/^file:\/\/(?:localhost)?/iu, '');
  }
  if (s.startsWith('/') || s.startsWith('~') || /^[a-zA-Z]:[/\\]?/u.test(s) || s.includes('/') || s.includes('\\')) {
    const tail: string = s.replace(/[/\\]+$/u, '');
    const parts: string[] = tail.split(/[/\\]/u).filter(Boolean);
    if (!parts.length || (parts.length === 1 && (parts[0] === '~' || /^[a-zA-Z]:$/u.test(parts[0])))) return '';
    s = parts[parts.length - 1] ?? '';
  }
  return s;
}

/** 文本脱敏：将摘要中出现的本机绝对路径（含反引号、等号、中文标点前导及 file:///、~/、Windows 盘符）压为末尾文件名，避开 http(s):// 与相对路径 */
function scrubPaths(text: string): string {
  let out: string = text;
  if (/file:\/\//iu.test(out)) {
    out = out.replace(FILE_URI_PATH_RE, (full: string) => cleanShortName(full));
  }
  return out.replace(LOCAL_ABS_PATH_RE, (full: string, lead: string) => {
    const pathPart: string = full.slice(lead.length);
    const short: string = cleanShortName(pathPart);
    return short ? `${lead}${short}` : lead;
  });
}

function repoNamesFrom(reposJson: unknown, workspace: string | null): { names: string[]; searchText: string } {
  const names: string[] = [];
  const parts: string[] = [];
  const seen = new Set<string>();
  const addName = (raw: string): void => {
    const clean: string = cleanShortName(raw);
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      names.push(clean);
      parts.push(clean);
    }
  };
  for (const item of arr<unknown>(parseJsonValue(reposJson))) {
    const o: Record<string, unknown> = obj(item);
    addName(str(o.name));
    const branch: string = str(o.branch).trim();
    const tail: string = str(o.worktree_tail).trim();
    if (branch) parts.push(branch);
    if (tail) parts.push(tail);
  }
  addName(str(workspace));
  return { names: names.slice(0, 8), searchText: parts.join(' ').toLowerCase() };
}

function deliveryInfoFrom(
  dsJson: unknown,
  commitsJson: unknown,
): { commits: string[]; commitsLower: string; deliveryLabel: string; deliveryLower: string } {
  const ds: Record<string, unknown> = obj(parseJsonValue(dsJson));
  const commits: string[] = [];
  const seen = new Set<string>();
  const pushCommit = (raw: unknown): void => {
    const s: string = str(raw).trim().toLowerCase();
    if (s.length >= 6 && !seen.has(s)) {
      seen.add(s);
      commits.push(s);
    }
  };
  for (const c of arr<unknown>(ds.commits)) pushCommit(c);
  for (const c of arr<unknown>(parseJsonValue(commitsJson))) pushCommit(c);
  const label: string = str(ds.label).trim();
  const deliveryParts: string[] = [label, str(ds.layer), str(ds.stage), str(ds.phase), str(ds.detail)].filter(Boolean);
  return {
    commits: commits.slice(0, 8),
    commitsLower: commits.join(' '),
    deliveryLabel: label,
    deliveryLower: deliveryParts.join(' ').toLowerCase(),
  };
}

function artifactNamesFrom(artJson: unknown): { names: string[]; lower: string } {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const item of arr<unknown>(parseJsonValue(artJson))) {
    const s: string = cleanShortName(str(item));
    if (s && !seen.has(s)) {
      seen.add(s);
      names.push(s);
    }
  }
  return { names: names.slice(0, 8), lower: names.join(' ').toLowerCase() };
}

function cutSnippetAt(text: string, pos: number): string {
  const safeText: string = scrubPaths(text);
  const clampedPos: number = Math.min(Math.max(0, pos), safeText.length);
  const left: number = Math.max(0, clampedPos - SNIP_BEFORE);
  const right: number = Math.min(safeText.length, left + SNIP_CHARS);
  return `${left > 0 ? '…' : ''}${oneLine(safeText.slice(left, right))}${right < safeText.length ? '…' : ''}`;
}

/** 先脱敏本机路径再定位首个命中偏移截取摘要，避免截断时露出半截路径或命中偏离窗口 */
function snippetForBody(rawBody: string, terms: readonly SearchTerm[]): { snippet: string; bodyHit: boolean; bestQuality: number } {
  const clean: string = scrubPaths(rawBody);
  const low: string = clean.toLowerCase();
  const comp: string = compactSearchText(low);
  let bestPos = -1;
  let bestQ = 9;
  for (const t of terms) {
    if (t.code) continue;
    const m = termMatchPosition(t.text, low, comp, compactSearchText(t.text));
    if (m.quality >= 0) {
      if (m.quality < bestQ) bestQ = m.quality;
      if (bestPos < 0 || m.pos < bestPos) bestPos = m.pos;
    }
  }
  if (bestPos >= 0) {
    return { snippet: cutSnippetAt(clean, bestPos), bodyHit: true, bestQuality: bestQ };
  }
  return { snippet: cutSnippetAt(clean, 0), bodyHit: false, bestQuality: 9 };
}

function topicFilterConditions(filters: NormalizedSearchFilters, includeTime: boolean, cutoff: number): SQL[] {
  const conds: SQL[] = [];
  // 轻分组（v112 mode='group'）是纯归类容器、无在职负责人：scope=<group_key> 聚焦该分组话题，layer='topic' 归入普通话题，layer='project'/'project_topic' 仅留带负责人的专项
  const isGroupProject: SQL = sql`exists (select 1 from projects gp where gp.key = t.project_key and coalesce(gp.data->>'mode', 'project') = 'group')`;
  conds.push(sql`not (${KIND} = 'lead' and ${isGroupProject})`);
  if (filters.scope === 'butler') {
    conds.push(sql`(${KIND} = 'butler' or (${KIND} = 'topic' and ${CHAT} = '' and (t.project_key is null or t.project_key = '')))`);
  } else if (filters.scope && filters.scope !== 'all') {
    conds.push(sql`t.project_key = ${filters.scope}`);
  }
  if (filters.layer === 'butler') conds.push(sql`${KIND} = 'butler'`);
  else if (filters.layer === 'project') conds.push(sql`${KIND} = 'lead'`);
  else if (filters.layer === 'topic') conds.push(sql`${KIND} = 'topic' and (t.project_key is null or t.project_key = '' or ${isGroupProject})`);
  else if (filters.layer === 'project_topic') conds.push(sql`${KIND} = 'topic' and t.project_key is not null and t.project_key <> '' and not ${isGroupProject}`);

  if (filters.status === 'waiting') conds.push(sql`${TONE} = 'waiting'`);
  else if (filters.status === 'running') conds.push(sql`${TONE} in ('running', 'queued')`);
  else if (filters.status === 'result') conds.push(sql`${TONE} in ('result', 'done')`);
  else if (filters.status === 'stopped') conds.push(sql`${TONE} in ('stopped', 'stuck')`);

  if (filters.desk === 'open') conds.push(sql`${DESK} = 'open'`);
  else if (filters.desk === 'closed') conds.push(sql`${DESK} = 'closed'`);

  if (includeTime && cutoff > 0) conds.push(sql`t.updated_at >= ${cutoff}`);
  return conds;
}

/** 构造单词在轮次/话题文本中的零扩展精确 SQL 匹配（不含全表 regexp_replace，去分隔符与拼写容错交由有上限二阶段补召回） */
function sqlTextHit(t: SearchTerm, target: SQL): SQL {
  const parts: SQL[] = [sql`position(${t.text} in ${target}) > 0`];
  if (COMMIT_LONG_RE.test(t.text)) {
    parts.push(sql`position(${t.text.slice(0, 7)} in ${target}) > 0`);
  }
  return parts.length === 1 ? parts[0] : any(parts);
}

/** 这个词在话题这一级（标题、要点、仓库、提交号、交付、产物、专项名、群名，号）算不算中：从 t_scoped CTE 一次算好的 ts.tlow 读 */
function topicSide(t: SearchTerm): SQL {
  if (t.code) return sql`ts.number = ${t.number}`;
  const text: SQL = sqlTextHit(t, sql.raw('ts.tlow'));
  return t.number !== null ? sql`(ts.number = ${t.number} or ${text})` : text;
}

/** 历史话题目录里的一行；形状不对的丢掉 */
function archiveRow(v: unknown): TopicArchiveRow | null {
  const o: Record<string, unknown> = obj(v);
  const key: string = str(o.key);
  if (!key) return null;
  const n: number = num(o.number);
  return { key, number: n > 0 ? n : null, title: str(o.title), project: str(o.project), essence: str(o.essence), at: num(o.at) };
}

export class SearchReads {
  /** 历史话题目录按 rev 留在内存里：rev 没变不再整行取 */
  private archive: { rev: string; rows: TopicArchiveRow[] } = { rev: '', rows: [] };
  private readonly db: Executes;
  /** 话题索引（v103）：搜索里的老话题从它查；全部话题的分页列表也用它（workbench.query.service.ts） */
  readonly catalog: CatalogReads;

  constructor(db: Executes) {
    this.db = db;
    this.catalog = new CatalogReads(db);
  }

  /** 按会话聚合的统一全库搜索：支持结构化筛选、工程字段全覆盖、零扩展容错与翻页；aborted 为真时早退 */
  async search(
    q: string,
    aborted: () => boolean = () => false,
    opts?: SearchQueryOptions,
  ): Promise<SearchResult> {
    const terms: SearchTerm[] = searchTerms(q);
    const filters: NormalizedSearchFilters = normalizeSearchFilters(opts);
    const limit: number = opts?.limit !== undefined && Number.isInteger(opts.limit)
      ? Math.min(Math.max(opts.limit, 1), PAGE_LIMIT_MAX)
      : SEARCH_GROUPS_MOST;
    const offset: number = opts?.offset !== undefined && Number.isInteger(opts.offset)
      ? Math.min(Math.max(opts.offset, 0), PAGE_OFFSET_MAX)
      : 0;
    const empty: SearchResult = {
      terms: terms.map((t: SearchTerm) => t.text),
      groups: [],
      projects: [],
      archived: [],
      more: false,
      total_groups: 0,
      offset,
      limit,
      next_offset: null,
    };
    if (!terms.length) return empty;
    const nowSec: number = Math.floor(Date.now() / 1000);
    const cutoff: number = timeRangeCutoff(filters.time, nowSec, filters.after);
    const needGroups: number = offset + limit;
    const wantProjects: boolean = !terms.some((t: SearchTerm) => t.code)
      && filters.scope === 'all'
      && (filters.layer === 'all' || filters.layer === 'project')
      && filters.status === 'all';

    // 轮次那条最重，单独一条连接；话题、专项、目录排在另一条：一次搜索最多占两条库连接
    const recallWindow: number = Math.max(needGroups + 1, TURN_GROUP_WINDOW);
    const [turnRes, side] = await Promise.all([
      this.turnRows(terms, filters, cutoff, recallWindow),
      (async () => {
        const topics: MatchedTopicRow[] = await this.topicRows(terms, filters, cutoff);
        if (aborted()) return { topics, projects: [] as SearchProjectHit[], archived: [] as SearchArchiveHit[] };
        const projects: SearchProjectHit[] = offset === 0 && wantProjects ? await this.projectRows(terms, cutoff, filters.layer === 'project') : [];
        const archived: SearchArchiveHit[] = offset === 0 ? await this.oldTopics(terms, filters, cutoff) : [];
        return { topics, projects, archived };
      })(),
    ]);
    const allGroups: SearchGroup[] = this.merge(terms, turnRes.rows, side.topics);
    const pageGroups: SearchGroup[] = allGroups.slice(offset, offset + limit);
    // 精确并集计数：用一阶段 g0 全集 key 与 topicRows / 二阶段容错去重求并，彻底消除 >200 组时的重叠双计与跨页总数跳变
    const unionKeys = new Set<string>(turnRes.allTurnTopicKeys);
    for (const r of turnRes.rows) unionKeys.add(r.topic_key);
    for (const t of side.topics) unionKeys.add(t.topic_key);
    const totalGroups: number = Math.max(allGroups.length, unionKeys.size);
    const nextOff: number = offset + pageGroups.length;
    const more: boolean = totalGroups > nextOff && nextOff < PAGE_OFFSET_MAX;
    return {
      terms: empty.terms,
      groups: pageGroups,
      more,
      total_groups: totalGroups,
      offset,
      limit,
      next_offset: more ? nextOff : null,
      projects: side.projects,
      archived: side.archived,
      ...(turnRes.scanTruncated ? { truncated: true } : {}),
    };
  }

  /** 网页上没有对话的老话题里中的：先查话题索引（v103）；表没建或还没有行时退回历史话题目录（旧 Covey） */
  private async oldTopics(terms: SearchTerm[], filters: NormalizedSearchFilters, cutoff: number): Promise<SearchArchiveHit[]> {
    const found: SearchArchiveHit[] | null = await this.catalog.search(terms, SEARCH_ARCHIVE_MOST, filters);
    if (found) return found;
    if (!allowsOlderCatalog(filters)) return [];
    let scopeProjectTitle: string | null = null;
    if (filters.scope && filters.scope !== 'all' && filters.scope !== 'butler') {
      const pr = asRows<{ title: string }>(await this.db.execute(sql`select title from projects where key = ${filters.scope} limit 1`))[0];
      scopeProjectTitle = pr ? str(pr.title).trim() : '';
      if (!scopeProjectTitle) return [];
    }
    let groupTitles: Set<string> | null = null;
    if (filters.layer === 'topic' || filters.layer === 'project_topic') {
      const grpRows = asRows<{ title: string }>(
        await this.db.execute(sql`select title from projects where coalesce(data->>'mode', 'project') = 'group'`),
      );
      groupTitles = new Set<string>(grpRows.map((g) => str(g.title).trim()).filter(Boolean));
    }
    const rows: TopicArchiveRow[] = await this.archiveRows(terms, cutoff);
    const live: Set<string> = await this.liveKeys(rows.map((r: TopicArchiveRow) => r.key));
    return rows
      .filter((r: TopicArchiveRow) => {
        if (live.has(r.key)) return false;
        const projName: string = r.project.trim();
        const inManagedProj: boolean = Boolean(projName && !(groupTitles && groupTitles.has(projName)));
        if (filters.scope === 'butler' && projName) return false;
        if (scopeProjectTitle !== null && projName !== scopeProjectTitle) return false;
        if (filters.layer === 'topic' && inManagedProj) return false;
        if (filters.layer === 'project_topic' && !inManagedProj) return false;
        return true;
      })
      .slice(0, SEARCH_ARCHIVE_MOST)
      .map((r: TopicArchiveRow): SearchArchiveHit => ({ ...r }));
  }

  /** 旧页面（不带 v=2）：平铺成以前的 SearchHit[]，号对上的、话题级命中的在前（seq 为 null），再是命中的轮次，各自新的在前 */
  async legacy(q: string, limit: number): Promise<SearchHit[]> {
    const n: number = Math.min(Math.max(Math.floor(limit) || 30, 1), 100);
    const found: SearchResult = await this.search(q);
    const head = (g: SearchGroup): SearchHit => ({
      topic_key: g.topic_key, number: g.number, title: g.title, kind: g.kind, project_key: g.project_key,
      seq: null, role: null, by: null, snippet: g.title, at: g.at,
    });
    const titles: SearchHit[] = found.groups.filter((g: SearchGroup) => g.fields.length).map(head);
    const turns: SearchHit[] = found.groups
      .flatMap((g: SearchGroup) =>
        g.hits.map((h: SearchTurnHit): SearchHit => ({
          topic_key: g.topic_key, number: g.number, title: g.title, kind: g.kind, project_key: g.project_key,
          seq: h.seq, role: h.role, by: h.by, snippet: h.snippet, at: h.at,
        })),
      )
      .sort((a: SearchHit, b: SearchHit) => b.at - a.at);
    return [...titles, ...turns].slice(0, n);
  }

  /** 命中的轮次：先按话题条件收窄并一次性算出 topicSideExpr（单词跳过），单字在收窄后的话题内截断扫描并透出 truncated；精确不足固定阈值时做二阶段补召回 */
  private async turnRows(
    terms: SearchTerm[],
    filters: NormalizedSearchFilters,
    cutoff: number,
    recallWindow: number,
  ): Promise<TurnRowsOutcome> {
    const fullTurn = sql.raw(`(x.low || ' ' || x.alow || ' ' || x.dlow)`);
    const inTurn: SQL[] = terms.map((t: SearchTerm) => sqlTextHit(t, fullTurn));
    const needTopicSide: boolean = terms.length > 1;
    const each: SQL[] = terms.map((t: SearchTerm, i: number) => (needTopicSide ? sql`(${inTurn[i]} or ${topicSide(t)})` : inTurn[i]));
    const topicConds: SQL[] = topicFilterConditions(filters, false, 0);
    const timeCond: SQL[] = cutoff > 0 ? [sql`${TURN_AT} >= ${cutoff}`] : [];
    const baseWhere: SQL[] = [any(inTurn), all(each), sql`d.merged is distinct from 'true'`, ...timeCond];
    // 严格只抽 JSONB 值，禁止对对象数组直接 ::text 导致 branch/stage/worktree_tail/commits 等键名假阳性；提到 t_scoped CTE 每个话题只算一次
    const topicSideExpr = sql.raw(`lower(
      t.title || ' ' || coalesce(p.title, '') || ' ' || coalesce(t.data->'chat'->>'name', '')
      || ' ' || coalesce(t.data->'gist'->>'essence', '') || ' ' || coalesce(t.data->'gist'->>'goal', '')
      || ' ' || coalesce(case when jsonb_typeof(t.data->'gist'->'involves') = 'array' then (select string_agg(v, ' ') from jsonb_array_elements_text(t.data->'gist'->'involves') v) else t.data->'gist'->>'involves' end, '')
      || ' ' || coalesce(case when jsonb_typeof(t.data->'gist'->'changed') = 'array' then (select string_agg(v, ' ') from jsonb_array_elements_text(t.data->'gist'->'changed') v) else t.data->'gist'->>'changed' end, '')
      || ' ' || coalesce(case when jsonb_typeof(t.data->'gist'->'related') = 'array' then (select string_agg(v, ' ') from jsonb_array_elements_text(t.data->'gist'->'related') v) else t.data->'gist'->>'related' end, '')
      || ' ' || coalesce(t.data->>'workspace', '')
      || ' ' || coalesce((select string_agg(coalesce(r->>'name', '') || ' ' || coalesce(r->>'branch', '') || ' ' || coalesce(r->>'worktree_tail', ''), ' ')
          from jsonb_array_elements(case when jsonb_typeof(t.data->'repos') = 'array' then t.data->'repos' else '[]'::jsonb end) r), '')
      || ' ' || coalesce(case when jsonb_typeof(t.data->'delivery_state') = 'object' then
          coalesce(t.data->'delivery_state'->>'label', '') || ' ' || coalesce(t.data->'delivery_state'->>'layer', '') || ' '
          || coalesce(t.data->'delivery_state'->>'stage', '') || ' ' || coalesce(t.data->'delivery_state'->>'phase', '') || ' '
          || coalesce(t.data->'delivery_state'->>'detail', '') || ' '
          || coalesce((select string_agg(c, ' ') from jsonb_array_elements_text(case when jsonb_typeof(t.data->'delivery_state'->'commits') = 'array' then t.data->'delivery_state'->'commits' else '[]'::jsonb end) c), '')
        else '' end, '')
      || ' ' || coalesce((select string_agg(c, ' ') from jsonb_array_elements_text(case when jsonb_typeof(t.data->'search_commits') = 'array' then t.data->'search_commits' else '[]'::jsonb end) c), '')
      || ' ' || coalesce((select string_agg(a, ' ') from jsonb_array_elements_text(case when jsonb_typeof(t.data->'search_artifacts') = 'array' then t.data->'search_artifacts' else '[]'::jsonb end) a), '')
    )`);
    const artifactsExpr = sql.raw(`lower(coalesce((
      select string_agg(coalesce(a->>'name', ''), ' ')
      from jsonb_array_elements(case when jsonb_typeof(d.artifacts) = 'array' then d.artifacts else '[]'::jsonb end) a
    ), ''))`);
    const deliveryExpr = sql.raw(`lower(case when jsonb_typeof(d.delivery) = 'object'
      then coalesce(d.delivery->>'commit', '') || ' ' || coalesce(d.delivery->>'deployed', '') || ' ' || coalesce(d.delivery->>'verified', '')
      else '' end)`);
    const commitExpr = sql.raw(`lower(case when jsonb_typeof(d.delivery) = 'object' then coalesce(d.delivery->>'commit', '') else '' end)`);

    // 精确号词（T999 / 999）与完整提交号在分组截断前优先置顶，避免 >200 组翻页时低优结果挤占靠前页
    const exactNums: number[] = terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : []));
    const exactNumOrder: SQL = exactNums.length
      ? sql`coalesce(t_num in (${sql.join(exactNums.map((n: number) => sql`${n}`), sql`, `)}), false) desc, `
      : sql``;
    const longCommitTerms: SearchTerm[] = terms.filter((t: SearchTerm) => !t.code && COMMIT_LONG_RE.test(t.text));
    const exactQualityExpr: SQL = longCommitTerms.length
      ? all(longCommitTerms.map((t: SearchTerm) => sql`position(${t.text} in ${fullTurn}) > 0`))
      : sql`true`;
    // 单字高频查询：先用 t_scoped 收窄符合 scope/layer/status/desk 的话题，再在该话题池内按最近更新时间倒序扫描最多 SINGLE_CHAR_TURN_SCAN 条
    const isSingleCharOnly: boolean = terms.every((t: SearchTerm) => !t.code && Array.from(t.text).length === 1);
    const scopedWhere: SQL = topicConds.length ? sql`where ${all(topicConds)}` : sql``;

    const res = await this.db.execute(sql`with t_scoped as (
        select t.key, t.number, t.title, ${KIND} as kind, t.project_key, ${CHAT} as chat, ${TONE} as tone,
          ${needTopicSide ? topicSideExpr : sql.raw(`''`)} as tlow
        from topics t left join projects p on p.key = t.project_key
        ${scopedWhere}
      ),
      ${isSingleCharOnly
        ? sql`u_raw as (
            select u.* from turns u
            where u.topic_key in (select key from t_scoped)
            order by u._updated_at desc
            limit ${SINGLE_CHAR_TURN_SCAN + 1}
          ),
          u_meta as (
            select (count(*) > ${SINGLE_CHAR_TURN_SCAN}) as scan_truncated from u_raw
          ),
          u_pool as (
            select * from u_raw limit ${SINGLE_CHAR_TURN_SCAN}
          ),`
        : sql`u_meta as (select false as scan_truncated),`}
      m as (
        select u.key, u.topic_key, ts.number as t_num, u.seq, ${TURN_AT} as at, x.alow, x.dlow, x.clow,
          (${exactQualityExpr}) as is_full_exact
        from ${isSingleCharOnly ? sql`u_pool` : sql`turns`} u join t_scoped ts on ts.key = u.topic_key
        ${TURN_FIELDS}
        cross join lateral (select lower(${BODY}) as low, ${artifactsExpr} as alow, ${deliveryExpr} as dlow, ${commitExpr} as clow offset 0) x
        where ${all(baseWhere)}
      ), g0 as (
        select topic_key, max(t_num) as t_num, bool_or(is_full_exact) as has_exact, count(*)::int as n, max(at) as last from m group by topic_key
      ), g as (
        select topic_key, n, last, count(*) over()::int as total_g from g0 order by ${exactNumOrder}has_exact desc, last desc, topic_key asc limit ${recallWindow}
      ), r as (
        select m.key, m.topic_key, m.at, m.alow, m.dlow, m.clow,
          row_number() over (partition by m.topic_key order by m.at desc, m.seq desc) as rk
        from m join g on g.topic_key = m.topic_key
      )
      select r.topic_key, ts.number, ts.title, ts.kind, ts.project_key, ts.chat, ts.tone,
        u.seq, u.role, u.data->>'by' as by, r.at, g.n, g.last, g.total_g, r.alow as artifacts_text, r.dlow as delivery_text, r.clow as commit_text,
        ${BODY} as body_text,
        (select scan_truncated from u_meta) as scan_truncated,
        case when row_number() over () = 1 then (select jsonb_agg(topic_key) from g0) end as all_g_keys
      from r join g on g.topic_key = r.topic_key join turns u on u.key = r.key join t_scoped ts on ts.key = r.topic_key
      where r.rk <= ${SEARCH_TURNS_SHOWN}
      order by g.last desc, r.topic_key, r.rk`);
    const rawTurnRows: TurnRow[] = asRows<TurnRow>(res);
    let scanTruncated: boolean = Boolean(rawTurnRows[0]?.scan_truncated);
    if (isSingleCharOnly && rawTurnRows.length === 0) {
      const truncRes = await this.db.execute(sql`select exists (
          select 1 from turns u
          where u.topic_key in (
            select t.key from topics t left join projects p on p.key = t.project_key
            ${scopedWhere}
          )
          offset ${SINGLE_CHAR_TURN_SCAN} limit 1
        ) as trunc`);
      scanTruncated = Boolean(asRows<{ trunc: boolean }>(truncRes)[0]?.trunc);
    }
    const allTurnTopicKeys: string[] = [];
    for (const rawKey of arr<unknown>(parseJsonValue(rawTurnRows[0]?.all_g_keys))) {
      const k: string = str(rawKey);
      if (k) allTurnTopicKeys.push(k);
    }
    const exactRows: TurnRow[] = rawTurnRows.map((r: TurnRow) => {
      const bodyRaw: string = str(r.body_text);
      const bodyMatch = snippetForBody(bodyRaw, terms);
      let snip: string = bodyMatch.snippet;
      const art: string = oneLine(scrubPaths(str(r.artifacts_text)));
      const deliv: string = oneLine(scrubPaths(str(r.delivery_text)));
      const comm: string = oneLine(r.commit_text ?? '');
      const hitFields: SearchField[] = [];
      let worstMatchedQ = -1;
      let artHit = false;
      let commHit = false;
      let delivHit = false;
      const bodyCleanLow: string = scrubPaths(bodyRaw).toLowerCase();
      const bodyCleanComp: string = compactSearchText(bodyCleanLow);
      for (const t of terms) {
        if (t.code) continue;
        const tc: string = compactSearchText(t.text);
        const bq: number = termMatchQuality(t.text, bodyCleanLow, bodyCleanComp, tc);
        const aq: number = art ? termMatchQuality(t.text, art, undefined, tc) : -1;
        const cq: number = comm ? termMatchQuality(t.text, comm, undefined, tc) : -1;
        const dq: number = deliv ? termMatchQuality(t.text, deliv, undefined, tc) : -1;
        if (aq >= 0) artHit = true;
        if (cq >= 0) commHit = true;
        if (dq >= 0) delivHit = true;
        const bestTermQ: number = Math.min(
          bq >= 0 ? bq : 9,
          aq >= 0 ? aq : 9,
          cq >= 0 ? cq : 9,
          dq >= 0 ? dq : 9,
        );
        if (bestTermQ < 9) worstMatchedQ = Math.max(worstMatchedQ, bestTermQ);
      }
      if (artHit) hitFields.push('artifact');
      if (commHit) hitFields.push('commit');
      else if (delivHit) hitFields.push('delivery');
      if (!bodyMatch.bodyHit) {
        if (artHit) snip = `产物：${art.slice(0, SNIP_CHARS)}`;
        else if (delivHit) snip = `交付：${deliv.slice(0, SNIP_CHARS)}`;
      }
      return { ...r, snippet: snip, body_hit: bodyMatch.bodyHit, quality: worstMatchedQ >= 0 ? worstMatchedQ : 0, fields: hitFields };
    });

    const exactTopics = new Set<string>(allTurnTopicKeys.length ? allTurnTopicKeys : exactRows.map((r: TurnRow) => r.topic_key));
    // 固定阈值判断二阶段容错：仅当精确匹配会话总数少于 FUZZY_TRIGGER_MAX 时触发，不随 offset 漂移且大库高频词不白扫全表
    if (exactTopics.size >= FUZZY_TRIGGER_MAX) {
      return { rows: exactRows, allTurnTopicKeys, scanTruncated };
    }

    const pieces: string[] = fuzzyRecallNeedles(terms);
    if (!pieces.length) return { rows: exactRows, allTurnTopicKeys, scanTruncated };

    const recallConds: SQL[] = pieces.map((pc: string) => sql`position(${pc} in ${fullTurn}) > 0`);
    const codeConds: SQL[] = terms
      .filter((t: SearchTerm) => t.code && t.number !== null)
      .map((t: SearchTerm) => sql`t.number = ${t.number}`);
    // 排除一阶段已精确命中的话题，并用 partition by u.topic_key 限制单话题最多占 3 槽，防单高频话题饿死容错槽位
    const excludeExactTopics: SQL[] = exactTopics.size
      ? [sql`t.key not in (${sql.join([...exactTopics].map((k: string) => sql`${k}`), sql`, `)})`]
      : [];
    const fuzzyTopicConds: SQL[] = [...topicConds, ...excludeExactTopics, ...codeConds];
    const candWhere: SQL[] = [any(recallConds), sql`d.merged is distinct from 'true'`, ...timeCond];
    const candRes = await this.db.execute(sql`with t_scoped as (
        select t.key, t.number, t.title, ${KIND} as kind, t.project_key, ${CHAT} as chat, ${TONE} as tone,
          ${needTopicSide ? topicSideExpr : sql.raw(`''`)} as tlow
        from topics t left join projects p on p.key = t.project_key
        ${fuzzyTopicConds.length ? sql`where ${all(fuzzyTopicConds)}` : sql``}
      ), raw_c as (
        select u.key, u.topic_key, ts.number, ts.title, ts.kind,
          ts.project_key, ts.chat, ts.tone, u.seq, u.role, u.data->>'by' as by, ${TURN_AT} as at,
          ${BODY} as body_text, x.alow as artifacts_text, x.dlow as delivery_text, x.clow as commit_text, ts.tlow as topic_text,
          row_number() over (partition by u.topic_key order by ${TURN_AT} desc, u.seq desc) as trk
        from turns u join t_scoped ts on ts.key = u.topic_key
        ${TURN_FIELDS}
        cross join lateral (select lower(${BODY}) as low, ${artifactsExpr} as alow, ${deliveryExpr} as dlow, ${commitExpr} as clow offset 0) x
        where ${all(candWhere)}
      )
      select key, topic_key, number, title, kind, project_key, chat, tone, seq, role, by, at,
        body_text, artifacts_text, delivery_text, commit_text, topic_text
      from raw_c where trk <= ${SEARCH_TURNS_SHOWN}
      order by at desc, seq desc limit ${FUZZY_TURN_CAND_LIMIT}`);

    const fuzzyByTopic = new Map<string, Array<{ cand: FuzzyTurnCand; snippet: string; quality: number; fields: SearchField[] }>>();
    for (const c of asRows<FuzzyTurnCand>(candRes)) {
      const bodyRaw: string = scrubPaths(str(c.body_text));
      const bodyLow: string = bodyRaw.toLowerCase();
      const bodyComp: string = compactSearchText(bodyLow);
      const artLow: string = scrubPaths(str(c.artifacts_text)).toLowerCase();
      const delivLow: string = scrubPaths(str(c.delivery_text));
      const commLow: string = str(c.commit_text);
      const turnLow: string = `${bodyLow} ${artLow} ${delivLow}`;
      const turnComp: string = compactSearchText(turnLow);
      const topicLow: string = str(c.topic_text);
      const topicComp: string = compactSearchText(topicLow);

      let ok = true;
      let hitTurn = false;
      let worstQ = 0;
      let bestPos = -1;
      let matchedArt = false;
      let matchedCommit = false;
      let matchedDeliv = false;
      for (const term of terms) {
        if (term.code) {
          if (c.number !== term.number) {
            ok = false;
            break;
          }
          continue;
        }
        const tc: string = compactSearchText(term.text);
        const bm = termMatchPosition(term.text, bodyLow, bodyComp, tc);
        const am = artLow ? termMatchPosition(term.text, artLow, undefined, tc) : { quality: -1 as const, pos: -1, span: 0 };
        const dm = delivLow ? termMatchPosition(term.text, delivLow, undefined, tc) : { quality: -1 as const, pos: -1, span: 0 };
        const turnQ: number = Math.min(
          bm.quality >= 0 ? bm.quality : 9,
          am.quality >= 0 ? am.quality : 9,
          dm.quality >= 0 ? dm.quality : 9,
        );
        if (turnQ < 9) {
          hitTurn = true;
          worstQ = Math.max(worstQ, turnQ);
          if (bm.quality >= 0 && (bestPos < 0 || bm.pos < bestPos)) bestPos = bm.pos;
          if (am.quality >= 0) matchedArt = true;
          if (dm.quality >= 0) {
            if (commLow && termMatchQuality(term.text, commLow, undefined, tc) >= 0) matchedCommit = true;
            else matchedDeliv = true;
          }
          continue;
        }
        const compactQ: number = termMatchQuality(term.text, turnLow, turnComp, tc);
        if (compactQ >= 0) {
          hitTurn = true;
          worstQ = Math.max(worstQ, compactQ);
          continue;
        }
        const numHit: boolean = term.number !== null && c.number === term.number;
        const topicQ: number = numHit ? 0 : termMatchQuality(term.text, topicLow, topicComp, tc);
        if (topicQ < 0) {
          ok = false;
          break;
        }
        worstQ = Math.max(worstQ, topicQ);
      }
      if (!ok || !hitTurn) continue;
      let snip: string;
      if (bestPos >= 0) snip = cutSnippetAt(bodyRaw, bestPos);
      else if (matchedArt && artLow) snip = `产物：${oneLine(artLow).slice(0, SNIP_CHARS)}`;
      else if ((matchedCommit || matchedDeliv) && delivLow) snip = `交付：${oneLine(delivLow).slice(0, SNIP_CHARS)}`;
      else snip = cutSnippetAt(bodyRaw, 0);
      const hitFields: SearchField[] = [];
      if (matchedArt) hitFields.push('artifact');
      if (matchedCommit) hitFields.push('commit');
      else if (matchedDeliv) hitFields.push('delivery');
      const list = fuzzyByTopic.get(c.topic_key) ?? [];
      list.push({ cand: c, snippet: snip, quality: worstQ, fields: hitFields });
      fuzzyByTopic.set(c.topic_key, list);
    }

    const fuzzyRows: TurnRow[] = [];
    for (const [topicKey, list] of fuzzyByTopic.entries()) {
      list.sort((a, b) => a.quality - b.quality || num(b.cand.at) - num(a.cand.at) || num(b.cand.seq) - num(a.cand.seq));
      const last: number = Math.max(...list.map((x) => num(x.cand.at)));
      for (const item of list.slice(0, SEARCH_TURNS_SHOWN)) {
        fuzzyRows.push({
          topic_key: topicKey,
          number: item.cand.number,
          title: item.cand.title,
          kind: item.cand.kind,
          project_key: item.cand.project_key,
          chat: item.cand.chat,
          tone: item.cand.tone,
          seq: num(item.cand.seq),
          role: str(item.cand.role),
          by: item.cand.by ?? null,
          snippet: item.snippet,
          artifacts_text: item.cand.artifacts_text,
          delivery_text: item.cand.delivery_text,
          body_hit: true,
          at: num(item.cand.at),
          n: list.length,
          last,
          quality: item.quality,
          fields: item.fields,
        });
      }
    }
    return { rows: [...exactRows, ...fuzzyRows], allTurnTopicKeys, scanTruncated };
  }

  /**
   * 话题级候选：SQL 先套结构化筛选拉轻量列，再用 shared/search.ts topicFieldMatch 统一覆盖标题、topic_gist 全字段、
   * 仓库名、提交号、交付状态、产物文件名、专项名与群名，零扩展兼容 PGlite 与托管 Postgres。
   */
  private async topicRows(
    terms: SearchTerm[],
    filters: NormalizedSearchFilters,
    cutoff: number,
  ): Promise<MatchedTopicRow[]> {
    const conds: SQL[] = topicFilterConditions(filters, true, cutoff);
    const whereSql: SQL = conds.length ? sql`where ${all(conds)}` : sql``;
    const res = await this.db.execute(sql`select t.key as topic_key, t.number, t.title, ${KIND} as kind,
        t.project_key, ${CHAT} as chat, t.updated_at as at, ${TONE} as tone,
        coalesce(t.data->'gist'->>'essence', '') as gist_essence,
        coalesce(t.data->'gist'->>'goal', '') as gist_goal,
        coalesce(t.data->'gist'->>'involves', '') as gist_involves,
        coalesce(t.data->'gist'->>'changed', '') as gist_changed,
        t.data->'gist'->'related' as gist_related,
        coalesce(p.title, '') as project_title,
        coalesce(t.data->'chat'->>'name', '') as chat_name,
        coalesce(t.data->>'workspace', '') as workspace,
        t.data->'repos' as repos_json,
        t.data->'delivery_state' as delivery_state_json,
        t.data->'search_commits' as search_commits_json,
        t.data->'search_artifacts' as search_artifacts_json
      from topics t left join projects p on p.key = t.project_key
      ${whereSql}
      order by t.updated_at desc`);

    const flattenGistField = (raw: unknown): string => {
      const parsed: unknown = parseJsonValue(raw);
      if (Array.isArray(parsed)) return parsed.map((x) => str(x).trim()).filter(Boolean).join(' ');
      return str(raw).trim();
    };
    const matched: MatchedTopicRow[] = [];
    for (const r of asRows<TopicDbRow>(res)) {
      const gistLower: string = [
        r.gist_essence,
        r.gist_goal,
        flattenGistField(r.gist_involves),
        flattenGistField(r.gist_changed),
        flattenGistField(r.gist_related),
      ]
        .map((s) => str(s).trim())
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      const repoInfo = repoNamesFrom(r.repos_json, r.workspace);
      const delivInfo = deliveryInfoFrom(r.delivery_state_json, r.search_commits_json);
      const artInfo = artifactNamesFrom(r.search_artifacts_json);
      const outcome: TopicMatchOutcome = topicFieldMatch(terms, r.number, {
        titleLower: str(r.title).toLowerCase(),
        gistLower,
        projectLower: str(r.project_title).toLowerCase(),
        chatLower: str(r.chat_name).toLowerCase(),
        repoLower: repoInfo.searchText,
        commitsLower: delivInfo.commitsLower,
        deliveryLower: delivInfo.deliveryLower,
        artifactLower: artInfo.lower,
      });
      if (!outcome.matched) continue;
      matched.push({
        topic_key: r.topic_key,
        number: r.number,
        title: r.title,
        kind: kindOf(r.kind),
        project_key: r.project_key || null,
        chat: str(r.chat),
        tone: str(r.tone),
        at: num(r.at),
        repos: repoInfo.names,
        commits: delivInfo.commits,
        artifacts: artInfo.names,
        delivery_label: delivInfo.deliveryLabel,
        outcome,
      });
    }
    return matched;
  }

  private async projectRows(terms: SearchTerm[], cutoff: number, excludeGroups = false): Promise<SearchProjectHit[]> {
    const conds: SQL[] = [];
    if (cutoff > 0) conds.push(sql`p.updated_at >= ${cutoff}`);
    if (excludeGroups) conds.push(sql`coalesce(p.data->>'mode', 'project') <> 'group'`);
    const whereSql: SQL = conds.length ? sql`where ${sql.join(conds, sql` and `)}` : sql``;
    const res = await this.db.execute(sql`select p.key, p.title, p.status, p.data->>'goal' as goal, p.updated_at as at
      from projects p ${whereSql} order by p.updated_at desc`);
    const scored: Array<{ hit: SearchProjectHit; quality: number }> = [];
    for (const p of asRows<ProjectRow>(res)) {
      const titleLow: string = str(p.title).toLowerCase();
      const goalLow: string = str(p.goal).toLowerCase();
      const hayLow: string = `${titleLow} ${goalLow}`;
      const hayComp: string = compactSearchText(hayLow);
      let ok = true;
      let worstQ = 0;
      let titleHit = false;
      let goalHit = false;
      for (const t of terms) {
        const tc: string = compactSearchText(t.text);
        const q: number = termMatchQuality(t.text, hayLow, hayComp, tc);
        if (q < 0) {
          ok = false;
          break;
        }
        worstQ = Math.max(worstQ, q);
        if (termMatchQuality(t.text, titleLow, undefined, tc) >= 0) titleHit = true;
        if (goalLow && termMatchQuality(t.text, goalLow, undefined, tc) >= 0) goalHit = true;
      }
      if (!ok) continue;
      scored.push({
        quality: worstQ,
        hit: {
          key: p.key,
          title: p.title,
          goal: oneLine(p.goal),
          status: p.status,
          fields: [...(titleHit ? (['title'] as const) : []), ...(goalHit ? (['goal'] as const) : [])],
          at: num(p.at),
        },
      });
    }
    scored.sort((a, b) => a.quality - b.quality || b.hit.at - a.hit.at);
    return scored.slice(0, SEARCH_PROJECTS_MOST).map((x) => x.hit);
  }

  /** 历史话题目录里中的（号对上的在前，其余新的在前）；Covey 没推过目录（旧 Covey）就没有 */
  private async archiveRows(terms: SearchTerm[], cutoff: number): Promise<TopicArchiveRow[]> {
    const head = asRows<{ rev: string | null }>(await this.db.execute(sql`select value->>'rev' as rev from sync_state where name = 'topic_archive'`))[0];
    if (!head) return [];
    const rev: string = str(head.rev);
    if (rev !== this.archive.rev || !rev) {
      const row = asRows<{ value: unknown }>(await this.db.execute(sql`select value from sync_state where name = 'topic_archive'`))[0];
      const value: Record<string, unknown> = obj(typeof row?.value === 'string' ? safeJson(row.value) : row?.value);
      const rows: TopicArchiveRow[] = arr<unknown>(obj(value.data).topics).map(archiveRow).filter((r): r is TopicArchiveRow => r !== null);
      this.archive = { rev, rows };
    }
    const exact = (r: TopicArchiveRow): boolean => terms.some((t: SearchTerm) => t.number !== null && t.number === r.number);
    return this.archive.rows
      .filter((r: TopicArchiveRow) => (cutoff <= 0 || r.at >= cutoff) && termsHitTopic(terms, r.number, `${r.title} ${r.project} ${r.essence}`.toLowerCase()))
      .sort((a: TopicArchiveRow, b: TopicArchiveRow) => Number(exact(b)) - Number(exact(a)) || b.at - a.at)
      .slice(0, SEARCH_ARCHIVE_MOST * 2);
  }

  /** 这些话题里网页上还在的（目录推得比话题删得慢一拍时，不重复列） */
  private async liveKeys(keys: string[]): Promise<Set<string>> {
    if (!keys.length) return new Set<string>();
    const res = await this.db.execute(sql`select key from topics where key in (${sql.join(keys.map((k: string) => sql`${k}`), sql`, `)})`);
    return new Set<string>(asRows<{ key: string }>(res).map((r: { key: string }) => r.key));
  }

  /** 并成一会话一组：按精确 T 号 → 话题级精确 → 轮次精确 → 紧缩/提交号前缀 → 容错模糊排序，同档按最新时刻倒序 */
  private merge(terms: SearchTerm[], turnRows: TurnRow[], topicRows: MatchedTopicRow[]): SearchGroup[] {
    const groups = new Map<string, { group: SearchGroup; tier: number }>();
    for (const r of topicRows) {
      const group: SearchGroup = {
        topic_key: r.topic_key,
        number: r.number,
        title: r.title,
        kind: r.kind,
        project_key: r.project_key,
        fields: r.outcome.fields as SearchField[],
        count: 0,
        hits: [],
        at: r.at,
        chat: r.chat,
        ...(r.tone ? { tone: r.tone } : {}),
        ...(r.repos.length ? { repos: r.repos } : {}),
        ...(r.commits.length ? { commits: r.commits } : {}),
        ...(r.artifacts.length ? { artifacts: r.artifacts } : {}),
        ...(r.delivery_label ? { delivery_label: r.delivery_label } : {}),
      };
      // 话题级排序分档与轮次统一：0=号精确，1=话题字段精确，3=话题规范化，5=话题容错
      const tier: number = r.outcome.exactNumber && r.kind === 'topic'
        ? 0
        : r.outcome.quality === 0
          ? 1
          : r.outcome.quality === 1
            ? 3
            : 5;
      groups.set(r.topic_key, { group, tier });
    }
    const exactNumSet = new Set<number>(terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : [])));
    for (const r of turnRows) {
      const turnQ: number = r.quality ?? 0;
      const turnTier: number = r.kind === 'topic' && r.number !== null && exactNumSet.has(r.number)
        ? 0
        : turnQ === 0
          ? 2
          : turnQ === 1
            ? 4
            : 6;
      const existing = groups.get(r.topic_key);
      const entry = existing ?? {
        group: {
          topic_key: r.topic_key,
          number: r.number,
          title: r.title,
          kind: kindOf(r.kind),
          project_key: r.project_key || null,
          fields: [],
          count: 0,
          hits: [],
          at: 0,
          chat: str(r.chat),
          ...(str(r.tone) ? { tone: str(r.tone) } : {}),
        },
        tier: turnTier,
      };
      entry.tier = Math.min(entry.tier, turnTier);
      entry.group.count = Math.max(entry.group.count, num(r.n));
      entry.group.at = Math.max(entry.group.at, num(r.last));
      for (const f of r.fields ?? []) {
        if (!entry.group.fields.includes(f)) entry.group.fields.push(f);
      }
      if (!entry.group.hits.some((h: SearchTurnHit) => h.seq === num(r.seq)) && entry.group.hits.length < SEARCH_TURNS_SHOWN) {
        entry.group.hits.push({ seq: num(r.seq), role: str(r.role), by: r.by ?? null, snippet: oneLine(r.snippet), at: num(r.at) });
      }
      groups.set(r.topic_key, entry);
    }
    return [...groups.values()]
      .sort((a, b) => a.tier - b.tier || b.group.at - a.group.at || a.group.topic_key.localeCompare(b.group.topic_key))
      .map((x) => x.group);
  }
}
