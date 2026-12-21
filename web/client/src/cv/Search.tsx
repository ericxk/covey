import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertCircle, ArrowRight, History, Info, Loader2, RefreshCw, RotateCcw, Search as SearchIcon, X } from 'lucide-react';
import type { SearchArchiveHit, SearchGroup, SearchProjectHit, SearchResult, SnapshotProject, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import { HISTORY_SEARCH_LIMIT } from '@shared/api.interface';
import {
  allowsOlderCatalog,
  hasActiveSearchFilters,
  localTodayStartSec,
  normalizeSearchFilters,
  searchTerms,
  timeRangeCutoff,
  type SearchDeskState,
  type SearchFilters,
  type SearchLayer,
  type SearchStatus,
  type SearchTerm,
  type SearchTimeRange,
} from '@shared/search';
import { fetchSearchResult } from '@client/src/api/workbench';
import {
  hoverPrefetch,
  useCatalogNumber,
  useCatalogStore,
  useMemoryIndex,
  useSearchResult,
  useSettings,
  useSnapshot,
  useSnapshotLive,
  useWebOps,
} from '@client/src/hooks/use-workbench';
import { useHistorySearch } from '@client/src/hooks/use-history-search';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { matchCatalogTopics } from '@client/src/data/catalogData';
import { shortWhen } from './format';
import { Head } from './Shell';
import { Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Marked } from './Marked';
import { archivePath, convPath, daysAgo, olderInScope, type OlderFacts } from './quickSwitch';
import {
  checkHistorySearchQuery,
  historySearchSupported,
  historySearchV2Supported,
  isAbortError,
  mergeSearchResults,
  type UnifiedSearchGroup,
  type UnifiedSearchHit,
} from './historySearch';
import { HScroll } from './m/HScroll';
import { rememberTopicHint } from './archiveFetchState';
import { codeHref, hrefIn, KIND_WORD, kindOf, type TitleHit } from './memoryCenter';
import { deviceHref, nodesOf, pathHref, reposOf, searchDevices, searchPaths, type DeviceHit, type PathHit } from './pathsDevices';
import { getSearchIndex, indexedTopicMatchesFilters, searchMemoryIndexed, snippetText } from './searchIndex';
import { isLeadTopic, openQuestionKeys, selectTopicView, type SelectedTopicView } from './topicSelectors';
import { isMacPlatform } from './workTabs';
import './search.css';
import './history-search.css';
import './m/board-settings.css';

/** 近 30 天会话命中少于此阈值时，自动无缝衔接本机更早对话检索 */
const AUTO_HISTORY_THRESHOLD = 5;

const LAYER_OPTIONS: ReadonlyArray<{ key: SearchLayer; label: string }> = [
  { key: 'all', label: '全部层级' },
  { key: 'project', label: '专项' },
  { key: 'topic', label: '普通话题' },
  { key: 'project_topic', label: '专项的话题' },
  { key: 'butler', label: '管家' },
];

const STATUS_OPTIONS: ReadonlyArray<{ key: SearchStatus; label: string }> = [
  { key: 'all', label: '全部状态' },
  { key: 'waiting', label: '待处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '已产出' },
  { key: 'stopped', label: '报错停住' },
];

const TIME_OPTIONS: ReadonlyArray<{ key: SearchTimeRange; label: string }> = [
  { key: 'all', label: '全部时间' },
  { key: 'today', label: '今天' },
  { key: '7d', label: '近 7 天' },
  { key: '30d', label: '近 30 天' },
];

/** 一轮是谁说的：你、负责人或管家替你说的；更早对话按角色和命中位置写短词 */
const hitSpeaker = (h: UnifiedSearchHit): string => {
  if (h.source === 'recent') {
    if (h.role !== 'owner') return '回答';
    return h.by === 'auto' ? '夜间自动推进' : h.by === 'lead' ? '负责人' : h.by === 'butler' ? '管家' : '你';
  }
  if (h.where === '仓库') return '仓库';
  if (h.where === '产物' || h.where === '检查点产物') return '产物';
  if (h.where === '交付' || h.where === '检查点交付') return '交付';
  if (h.where === '标题' || h.where === 'title') return '标题';
  if (h.where === '话题要点' || h.where === '检查点话题要点' || h.where === 'gist') return '要点';
  if (h.role === 'owner') return '你';
  if (h.role === 'agent') return '回答';
  return '对话';
};

const FIELD_WORD: Record<string, string> = {
  number: '号',
  title: '标题',
  gist: '要点',
  project: '专项名',
  chat: '群名',
  repo: '仓库',
  commit: '提交',
  delivery: '交付',
  artifact: '产物',
};

/** 一个会话一张：近期与更早命中合在同一张卡里，按点击去向跳 seq、注第 N 轮或自动载入老话题 */
const UnifiedGroupCard: React.FC<{
  g: UnifiedSearchGroup;
  terms: SearchTerm[];
  historyTerms: SearchTerm[];
  view?: SelectedTopicView;
  project?: SnapshotProject;
  now: number;
}> = React.memo(function UnifiedGroupCard({ g, terms, historyTerms, view, project, now }) {
  const qc = useQueryClient();
  const title: string = isLeadTopic(g)
    ? (project ? `${project.title} · 负责人对话` : (g.title && g.title !== '负责人' ? g.title : '专项 · 负责人对话'))
    : g.kind === 'butler'
      ? '大厅 · 管家'
      : g.title;
  const where: string = g.fields.filter((f) => f !== 'number').map((f) => FIELD_WORD[f] ?? f).join('、');
  const more: number = g.count - g.hits.length;
  const hintProps = (older: boolean) => (older ? {
    state: { topicHint: { number: g.number, title: g.title } },
    'data-topic-number': g.number ? String(g.number) : undefined,
    'data-topic-title': g.title || undefined,
    onClick: () => rememberTopicHint(g.topic_key, { number: g.number, title: g.title }),
  } : {});
  const lastSeq: number | null = [...g.hits].reverse().find((h: UnifiedSearchHit) => h.seq !== null)?.seq ?? null;
  const moreTo: string = g.olderTopic ? archivePath(g.topic_key) : convPath(g.kind, g.topic_key, g.project_key, lastSeq);
  return (
    <section className="sr-g" data-testid="search-group">
      <Link
        to={g.to}
        className="sr-gh"
        {...(!g.olderTopic && g.kind === 'topic' ? hoverPrefetch(qc, g.topic_key) : {})}
        {...hintProps(g.olderTopic)}
      >
        {g.kind === 'topic' ? <TopicBadge number={g.number} /> : null}
        <b><Marked text={title} terms={terms} /></b>
        {g.kind === 'topic' && project ? <span className="sr-tag"><Marked text={project.title} terms={terms} /></span> : null}
        {view ? <span className="sr-st"><Dot tone={view.tone} />{view.word}</span> : null}
        <span className="sr-meta">
          {where ? `${where}命中` : ''}
          {where && g.count ? ' · ' : ''}
          {g.count ? `${g.count} 处` : ''}
          {g.at ? ` · ${shortWhen(g.at, now)}` : ''}
        </span>
      </Link>
      {g.hits.map((h: UnifiedSearchHit) => {
        const hitTerms: SearchTerm[] = h.source === 'history' ? historyTerms : terms;
        return (
          <Link
            key={h.id}
            to={h.to}
            className="sr-hit"
            data-testid="search-hit"
            data-hit-source={h.source}
            {...hintProps(h.older || g.olderTopic)}
          >
            <span className="sr-who">{hitSpeaker(h)}<em>{h.at ? shortWhen(h.at, now) : ''}</em></span>
            <span className="sr-snip">
              {h.roundNote !== null && h.seq === null ? <span className="hs-turn short">第 {h.roundNote} 轮</span> : null}
              <Marked text={snippetText(h.snippet)} terms={hitTerms} />
            </span>
          </Link>
        );
      })}
      {more > 0 ? (
        <Link to={moreTo} className="sr-more" {...hintProps(g.olderTopic)}>
          还有 {more} 处，打开对话往前翻
        </Link>
      ) : null}
    </section>
  );
});

/** 搜索：统一全库检索引擎，覆盖标题/要点/正文/产物/仓库/提交号/交付状态，支持层级、状态、时间筛选、翻页与近 30 天不足自动衔接更早对话。 */
const SearchPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const [params, setParams] = useSearchParams();
  const term: string = (params.get('q') ?? '').trim();
  const rawScope: string = (params.get('scope') ?? '').trim();
  const urlFilters = useMemo(
    () => normalizeSearchFilters({
      scope: rawScope,
      layer: params.get('layer'),
      status: params.get('status'),
      time: params.get('time'),
      desk: params.get('desk'),
    }),
    [rawScope, params],
  );
  const [draft, setDraft] = useState<string>(term);
  const composing = useRef<boolean>(false);
  useEffect(() => setDraft(term), [term]);
  const terms: SearchTerm[] = useMemo(() => searchTerms(term), [term]);
  const { data: snap } = useSnapshot();
  const snapReady: boolean = Boolean(snap);
  const catalogRows: readonly TopicCatalogRow[] = useCatalogStore((s) => s.rows);
  const webOps = useWebOps();
  const canHistory: boolean = historySearchSupported(webOps);
  const canHistoryV2: boolean = historySearchV2Supported(webOps);
  const liveOnline: boolean = useSnapshotLive();
  const now: number = useTick(60000);
  const nav = useNavigate();
  const qc = useQueryClient();
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const searchIndex = useMemo(
    () => getSearchIndex(snap?.topics ?? [], snap?.projects ?? [], qKeys, now),
    [snap?.topics, snap?.projects, qKeys, now],
  );
  const hasButler: boolean = Boolean(snap?.butler_key);
  // 冷启动快照尚未回包前，保留 URL 里的 scope 与 layer='butler'，避免首帧误降级成 'all'
  const scope: string = !snapReady
    ? (rawScope || 'all')
    : rawScope === 'butler' && hasButler
      ? 'butler'
      : rawScope && searchIndex.projectMap.has(rawScope)
        ? rawScope
        : 'all';
  const layer: SearchLayer = snapReady && !hasButler && urlFilters.layer === 'butler' ? 'all' : urlFilters.layer;
  const status: SearchStatus = urlFilters.status;
  const time: SearchTimeRange = urlFilters.time;
  const desk: SearchDeskState = urlFilters.desk;
  const scoped: boolean = scope !== 'all';
  const afterSec: number = useMemo(() => (time === 'today' ? localTodayStartSec() : 0), [time]);
  const activeFilters: SearchFilters = useMemo(
    () => ({ scope, layer, status, time, ...(afterSec > 0 ? { after: afterSec } : {}), desk }),
    [scope, layer, status, time, afterSec, desk],
  );
  const normalizedActiveFilters = useMemo(() => normalizeSearchFilters(activeFilters), [activeFilters]);
  const hasFilters: boolean = hasActiveSearchFilters(activeFilters);
  const cutoff: number = useMemo(() => timeRangeCutoff(time, now, afterSec), [time, now, afterSec]);
  const targetProject: SnapshotProject | undefined = scoped && scope !== 'butler' ? searchIndex.projectMap.get(scope) : undefined;

  const { data, isFetching, isError, isPlaceholderData } = useSearchResult(term, activeFilters);
  // keepPreviousData 占位期或本次请求报错时，不把上一个词/上一组筛选的旧结果串台到当前视图
  const currentData: SearchResult | undefined = isPlaceholderData || isError ? undefined : data;
  const historySearch = useHistorySearch(term, scope, canHistory, activeFilters, canHistoryV2);
  const triggerHistory = historySearch.trigger;
  const historyPhase = historySearch.state.phase;

  const [extraServerGroups, setExtraServerGroups] = useState<SearchGroup[]>([]);
  const [serverNextOffset, setServerNextOffset] = useState<number | null>(null);
  const [loadingMoreServer, setLoadingMoreServer] = useState<boolean>(false);
  const [serverLoadError, setServerLoadError] = useState<string | null>(null);
  const loadMoreCtrlRef = useRef<AbortController | null>(null);
  const autoTriedRef = useRef<string>('');
  const querySig = `${term}|${scope}|${layer}|${status}|${time}|${desk}`;

  useEffect(() => () => {
    loadMoreCtrlRef.current?.abort();
    loadMoreCtrlRef.current = null;
  }, []);

  useEffect(() => {
    loadMoreCtrlRef.current?.abort();
    loadMoreCtrlRef.current = null;
    setExtraServerGroups([]);
    setServerNextOffset(null);
    setLoadingMoreServer(false);
    setServerLoadError(null);
    if (!term) autoTriedRef.current = '';
  }, [querySig, term]);

  const allRecentGroups: SearchGroup[] = useMemo(() => {
    if (!extraServerGroups.length) return currentData?.groups ?? [];
    const seen = new Set<string>((currentData?.groups ?? []).map((g: SearchGroup) => g.topic_key));
    return [...(currentData?.groups ?? []), ...extraServerGroups.filter((g: SearchGroup) => !seen.has(g.topic_key))];
  }, [currentData?.groups, extraServerGroups]);

  const effectiveNextOffset: number | null = serverNextOffset !== null
    ? serverNextOffset
    : (currentData?.more ? (currentData.next_offset ?? (currentData.groups?.length ?? 0)) : null);
  const serverHasMore: boolean = Boolean(currentData && effectiveNextOffset !== null && effectiveNextOffset > 0);

  const loadMoreServer = useCallback((): void => {
    if (!term || !serverHasMore || loadingMoreServer || effectiveNextOffset === null) return;
    loadMoreCtrlRef.current?.abort();
    const ctrl = new AbortController();
    loadMoreCtrlRef.current = ctrl;
    setLoadingMoreServer(true);
    setServerLoadError(null);
    void fetchSearchResult(term, { ...activeFilters, offset: effectiveNextOffset }, ctrl.signal)
      .then((res: SearchResult) => {
        if (ctrl.signal.aborted) return;
        setExtraServerGroups((prev: SearchGroup[]) => {
          const seen = new Set<string>([...(currentData?.groups ?? []).map((g) => g.topic_key), ...prev.map((g) => g.topic_key)]);
          const added = res.groups.filter((g: SearchGroup) => !seen.has(g.topic_key));
          return added.length ? [...prev, ...added] : prev;
        });
        setServerNextOffset(res.more ? (res.next_offset ?? effectiveNextOffset + res.groups.length) : 0);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted || isAbortError(err)) return;
        setServerLoadError('加载更多近期会话没成功，请稍后再试');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoadingMoreServer(false);
      });
  }, [term, serverHasMore, loadingMoreServer, effectiveNextOffset, activeFilters, currentData?.groups]);

  // 近 30 天结果不足时自动无缝衔接本机历史检索（占位期不触发；老 Bridge 在管家层级不发无效请求；同一查询+筛选签名只自动触发一次）
  useEffect(() => {
    if (!term || !canHistory || !currentData || isFetching || isPlaceholderData) return;
    if (!canHistoryV2 && layer === 'butler') return;
    if (historyPhase !== 'idle') return;
    if (autoTriedRef.current === querySig) return;
    const check = checkHistorySearchQuery(term, canHistoryV2);
    if (!check.ok) return;
    const recentCount: number = currentData.groups.length;
    const needAuto: boolean = time === 'all' ? recentCount < AUTO_HISTORY_THRESHOLD : recentCount === 0;
    if (!needAuto) return;
    autoTriedRef.current = querySig;
    triggerHistory({ query: term, scope, filters: activeFilters, silentTCode: true, silentTooShort: true, auto: true });
  }, [term, canHistory, canHistoryV2, layer, currentData, isFetching, isPlaceholderData, historyPhase, triggerHistory, querySig, time, scope, activeFilters]);

  const projectTitles = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of snap?.projects ?? []) m.set(p.key, p.title);
    return m;
  }, [snap?.projects]);
  const snapKeys = useMemo(() => new Set<string>((snap?.topics ?? []).map((t: SnapshotTopic) => t.key)), [snap?.topics]);

  // 只有一个号时直接按号查索引（纯 T 号走按号直查，并遵守当前全部筛选条件）
  const num: number | null = terms.length === 1 ? terms[0].number : null;
  const directEntry = num === null ? undefined : searchIndex.byNumber.get(num);
  const direct: SnapshotTopic | undefined = directEntry
    && indexedTopicMatchesFilters(directEntry, normalizedActiveFilters, searchIndex.projectIds, now, searchIndex.groupProjectIds)
    ? directEntry.topic
    : undefined;
  const lookupNumber: number | null = useMemo(() => {
    if (num === null || direct) return null;
    return catalogRows.some((r: TopicCatalogRow) => r.number === num) ? null : num;
  }, [num, direct, catalogRows]);
  const numberRows: readonly TopicCatalogRow[] = useCatalogNumber(
    lookupNumber,
    scope === 'all' || scope === 'butler' ? null : scope,
  ).rows;
  const allCatalogRows: readonly TopicCatalogRow[] = useMemo(
    () => (numberRows.length ? [...numberRows, ...catalogRows] : catalogRows),
    [numberRows, catalogRows],
  );

  const allowOlderCatalog: boolean = allowsOlderCatalog({ layer, status, desk });

  // 合并服务端更早命中与本地 /api/catalog 索引命中（按 key 去重并遵守当前范围与结构化筛选）
  const olderAll: SearchArchiveHit[] = useMemo(() => {
    if (!term || !allowOlderCatalog) return [];
    const seen = new Set<string>(snapKeys);
    const out: SearchArchiveHit[] = [];
    const localByKey = new Map<string, TopicCatalogRow>();
    for (const r of allCatalogRows) localByKey.set(r.key, r);
    const archived: readonly SearchArchiveHit[] = currentData?.archived ?? [];
    const hitByKey = new Map<string, SearchArchiveHit>(archived.map((r: SearchArchiveHit) => [r.key, r]));
    const sameTitle: boolean = Boolean(
      targetProject && (snap?.projects ?? []).filter((p: SnapshotProject) => p.title === targetProject.title).length > 1,
    );
    const hitInScope = (r: SearchArchiveHit): boolean => {
      if (cutoff > 0 && r.at < cutoff) return false;
      const local: TopicCatalogRow | undefined = localByKey.get(r.key);
      const facts: OlderFacts = {
        chat: r.chat ?? local?.chat,
        project_key: r.project_key !== undefined ? r.project_key : local?.project_key,
      };
      const inManagedProj: boolean = Boolean(facts.project_key && !searchIndex.groupProjectIds.has(facts.project_key));
      if (layer === 'topic' && inManagedProj) return false;
      if (layer === 'project_topic' && !inManagedProj) return false;
      if (!scoped) return true;
      if (scope === 'butler' || facts.project_key !== undefined) return olderInScope(facts, scope, searchIndex.projectIds);
      return Boolean(targetProject && !sameTitle && r.project === targetProject.title);
    };
    const rowInScope = (r: TopicCatalogRow): boolean => {
      if (!scoped) return true;
      const hit: SearchArchiveHit | undefined = hitByKey.get(r.key);
      const facts: OlderFacts = {
        chat: hit?.chat ?? r.chat,
        project_key: hit?.project_key !== undefined ? hit.project_key : r.project_key,
      };
      return olderInScope(facts, scope, searchIndex.projectIds);
    };

    for (const r of archived) {
      if (seen.has(r.key) || !hitInScope(r)) continue;
      seen.add(r.key);
      out.push(r);
    }
    const scopedCatalog: readonly TopicCatalogRow[] = scoped ? allCatalogRows.filter(rowInScope) : allCatalogRows;
    const localOlder: TopicCatalogRow[] = matchCatalogTopics(scopedCatalog, seen, term, {
      projectTitles,
      layer,
      groupProjectIds: searchIndex.groupProjectIds,
      after: cutoff,
      limit: 40,
    });
    for (const r of localOlder) {
      if (seen.has(r.key)) continue;
      seen.add(r.key);
      out.push({
        key: r.key,
        number: r.number,
        title: r.title,
        project: r.project_key ? (projectTitles.get(r.project_key) ?? '') : '',
        essence: r.essence,
        at: r.at,
        chat: r.chat,
        project_key: r.project_key,
      });
    }
    return out;
  }, [term, allowOlderCatalog, currentData?.archived, allCatalogRows, snapKeys, projectTitles, scoped, scope, targetProject, snap?.projects, searchIndex.projectIds, searchIndex.groupProjectIds, layer, cutoff]);

  const directView: SelectedTopicView | null = useMemo(
    () => (direct ? selectTopicView(direct, { qKeys, now, live: liveOnline }) : null),
    [direct, qKeys, now, liveOnline],
  );
  const oldDirect: SearchArchiveHit | undefined = num === null || direct ? undefined : olderAll.find((r: SearchArchiveHit) => r.number === num);
  const exactNumbers = useMemo(
    () => new Set<number>(terms.flatMap((x: SearchTerm) => (x.number !== null ? [x.number] : []))),
    [terms],
  );
  const merged = useMemo(
    () => mergeSearchResults({
      recent: allRecentGroups,
      history: historySearch.state.result,
      scope,
      filters: activeFilters,
      now,
      projectIds: searchIndex.projectIds,
      groupProjectIds: searchIndex.groupProjectIds,
      historyV2: canHistoryV2,
      snapTopics: searchIndex.allTopicsByKey,
      directKey: direct?.key ?? null,
      exactNumbers,
      recentTerms: terms,
    }),
    [allRecentGroups, historySearch.state.result, scope, activeFilters, now, searchIndex.projectIds, searchIndex.groupProjectIds, canHistoryV2, searchIndex.allTopicsByKey, direct?.key, exactNumbers, terms],
  );
  const unifiedGroups: UnifiedSearchGroup[] = merged.groups;
  const groupKeys = useMemo(() => new Set<string>(unifiedGroups.map((g: UnifiedSearchGroup) => g.topic_key)), [unifiedGroups]);
  const olderHits: SearchArchiveHit[] = useMemo(
    () => olderAll.filter((r: SearchArchiveHit) => r !== oldDirect && !groupKeys.has(r.key)),
    [olderAll, oldDirect, groupKeys],
  );
  const projectHits: SearchProjectHit[] = useMemo(
    () => (!scoped && (layer === 'all' || layer === 'project') && status === 'all' ? (currentData?.projects ?? []) : []),
    [scoped, layer, status, currentData?.projects],
  );
  // v43：记忆的标题表走预建小写索引（searchIndex.ts），草稿输入时不重算
  const memIdx = useMemoryIndex().data?.data;
  const memHits: TitleHit[] = useMemo(
    () => (!scoped && !hasFilters && memIdx?.on && term ? searchMemoryIndexed(memIdx.titles, term, 8, searchIndex.projectIds) : []),
    [scoped, hasFilters, memIdx, term, searchIndex.projectIds],
  );
  const settings = useSettings().data?.data;
  const pathHits: PathHit[] = useMemo(() => (!scoped && !hasFilters ? searchPaths(reposOf(settings), term, 8) : []), [scoped, hasFilters, settings, term]);
  const deviceHits: DeviceHit[] = useMemo(() => (!scoped && !hasFilters ? searchDevices(nodesOf(settings), term, 8) : []), [scoped, hasFilters, settings, term]);
  const groupViews: Map<string, SelectedTopicView> = useMemo(() => {
    const out = new Map<string, SelectedTopicView>();
    for (const g of unifiedGroups) {
      const t: SnapshotTopic | undefined = searchIndex.allTopicsByKey.get(g.topic_key);
      if (t) out.set(g.topic_key, selectTopicView(t, { qKeys, now, live: liveOnline }));
    }
    return out;
  }, [unifiedGroups, searchIndex.allTopicsByKey, qKeys, now, liveOnline]);
  const hits: number = merged.totalHits;
  const convCount: number = unifiedGroups.length + olderHits.length;
  const historyCanMore: boolean = historySearch.canLoadMore;
  const hasMoreConv: boolean = Boolean(serverHasMore || historyCanMore);
  const total: number = convCount + projectHits.length + memHits.length + pathHits.length + deviceHits.length + (direct || oldDirect ? 1 : 0);
  const directTo: string | null = direct ? `/topics/${encodeURIComponent(direct.key)}` : oldDirect ? archivePath(oldDirect.key) : null;

  // 页面上（不在输入框里）按回车：打开直达的那个话题
  useEffect(() => {
    if (!directTo) return undefined;
    const on = (e: KeyboardEvent): void => {
      const tag: string = (e.target as HTMLElement | null)?.tagName ?? '';
      if (e.key === 'Enter' && tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT' && tag !== 'A' && tag !== 'BUTTON') {
        if (oldDirect) rememberTopicHint(oldDirect.key, { number: oldDirect.number, title: oldDirect.title });
        nav(directTo);
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [directTo, oldDirect, nav]);

  const updateParams = (patch: {
    q?: string;
    scope?: string;
    layer?: SearchLayer;
    status?: SearchStatus;
    time?: SearchTimeRange;
    desk?: SearchDeskState;
  }, replace = false): void => {
    const nextQ: string = patch.q !== undefined ? patch.q : term;
    const nextScope: string = patch.scope !== undefined ? patch.scope : scope;
    const nextLayer: SearchLayer = patch.layer !== undefined ? patch.layer : layer;
    const nextStatus: SearchStatus = patch.status !== undefined ? patch.status : status;
    const nextTime: SearchTimeRange = patch.time !== undefined ? patch.time : time;
    const nextDesk: SearchDeskState = patch.desk !== undefined ? patch.desk : desk;
    const next: Record<string, string> = {};
    if (nextQ) next.q = nextQ;
    if (nextScope && nextScope !== 'all') next.scope = nextScope;
    if (nextLayer !== 'all') next.layer = nextLayer;
    if (nextStatus !== 'all') next.status = nextStatus;
    if (nextTime !== 'all') next.time = nextTime;
    if (nextDesk !== 'all') next.desk = nextDesk;
    const unchanged: boolean =
      nextQ === term
      && nextScope === scope
      && nextLayer === layer
      && nextStatus === status
      && nextTime === time
      && nextDesk === desk;
    setParams(next, { replace: replace || unchanged });
  };
  const submit = (v: string): void => {
    updateParams({ q: v.trim() });
  };
  const pickScope = (nextScope: string): void => {
    updateParams({ scope: nextScope });
  };
  const resetFilters = (): void => {
    updateParams({ layer: 'all', status: 'all', time: 'all', desk: 'all' });
  };

  const draftCheck = useMemo(() => checkHistorySearchQuery(draft, canHistoryV2), [draft, canHistoryV2]);
  const showHistoryBtn: boolean = canHistory && Boolean(draft.trim()) && draftCheck.reason !== 'tcode_only';
  const onHistoryBtnClick = (): void => {
    if (historySearch.busy) {
      historySearch.cancel();
      return;
    }
    const q: string = draft.trim();
    if (q !== term) submit(q);
    autoTriedRef.current = `${q}|${scope}|${layer}|${status}|${time}|${desk}`;
    historySearch.trigger({ query: q, scope, filters: activeFilters });
  };

  const scopeOptions = useMemo(() => {
    const out: Array<{ key: string; label: string; avatar?: string }> = [{ key: 'all', label: '全部' }];
    if (hasButler) out.push({ key: 'butler', label: '管家', avatar: 'butler' });
    for (const ip of searchIndex.projects) {
      out.push({ key: ip.key, label: ip.project.title, avatar: ip.project.avatar });
    }
    return out;
  }, [hasButler, searchIndex.projects]);

  const sub: string | undefined = term
    ? `“${term}” · ${(isFetching || isPlaceholderData) && !currentData && !historySearch.state.result
        ? '搜索中…'
        : `${convCount}${hasMoreConv ? '+' : ''} 个会话${hits ? `、${hits} 处` : ''}${projectHits.length ? ` · ${projectHits.length} 个专项` : ''}`}`
    : undefined;
  const archiveNotice = historySearch.state.phase === 'done' ? merged.archiveNotice : null;
  const autoSoftFailed: boolean = historySearch.state.phase === 'failed' && historySearch.state.autoTriggered && allRecentGroups.length > 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="搜索" sub={sub} back="/lobby" />
      <div className="scroll">
        <div className="col sr" style={{ paddingTop: 12 }}>
          <div className="sr-bar">
            <label className="sr-in">
              <SearchIcon aria-hidden="true" />
              <input
                enterKeyHint="search"
                value={draft}
                autoFocus={!term}
                placeholder={desktop ? '搜标题、要点、正文、产物名、仓库、提交号或 T 号，空格分开几个词' : '搜标题、正文、仓库或 T 号'}
                aria-label="搜索"
                onCompositionStart={() => { composing.current = true; }}
                onCompositionEnd={() => { composing.current = false; }}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  const val: string = e.target.value;
                  setDraft(val);
                  if (historySearch.busy) historySearch.cancel();
                }}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing && !composing.current && e.keyCode !== 229) {
                    submit(draft.trim());
                  }
                }}
              />
              {draft ? (
                <button
                  type="button"
                  aria-label="清空"
                  onClick={() => {
                    autoTriedRef.current = '';
                    historySearch.cancel();
                    setDraft('');
                    submit('');
                  }}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </label>
            {showHistoryBtn ? (
              <button
                type="button"
                className={`hs-btn${historySearch.busy ? ' is-busy' : ''}`}
                data-testid="history-search-btn"
                onClick={onHistoryBtnClick}
              >
                {historySearch.busy ? <Loader2 className="hs-spin" aria-hidden="true" /> : <History aria-hidden="true" />}
                <span>{historySearch.busy ? '取消' : '搜更早的对话'}</span>
              </button>
            ) : null}
          </div>

          {hasButler || searchIndex.projects.length > 0 ? (
            <div className="sr-scopes-wrap">
              <HScroll className="sr-scopes-hs" label="按范围筛选">
                <div className="sr-scopes" role="group" aria-label="按范围筛选" data-testid="search-scopes">
                  {scopeOptions.map((opt) => {
                    const on: boolean = scope === opt.key;
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        className={`sr-scope-btn${on ? ' on' : ''}`}
                        aria-pressed={on}
                        data-testid={`search-scope-${opt.key === 'all' ? 'all' : opt.key === 'butler' ? 'butler' : opt.key}`}
                        onClick={() => pickScope(opt.key)}
                      >
                        {opt.avatar ? <RoleAvatar name={opt.avatar} size={14} /> : null}
                        <span>{opt.label}</span>
                      </button>
                    );
                  })}
                </div>
              </HScroll>
            </div>
          ) : null}

          <div className="sr-filters" role="group" aria-label="按层级、状态与时间筛选" data-testid="search-filters">
            <div className="sr-filter-group">
              <HScroll className="sr-filter-scroll" label="层级筛选">
                <div className="sr-filter-track" role="group" aria-label="层级筛选">
                  <span className="sr-filter-lbl">层级</span>
                  {LAYER_OPTIONS.filter((opt) => !snapReady || hasButler || opt.key !== 'butler').map((opt) => {
                    const on: boolean = layer === opt.key;
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        className={`sr-filter-btn${on ? ' on' : ''}`}
                        aria-pressed={on}
                        data-testid={`search-layer-${opt.key}`}
                        onClick={() => updateParams({ layer: opt.key })}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </HScroll>
            </div>
            <div className="sr-filter-group">
              <HScroll className="sr-filter-scroll" label="状态筛选">
                <div className="sr-filter-track" role="group" aria-label="状态筛选">
                  <span className="sr-filter-lbl">状态</span>
                  {STATUS_OPTIONS.map((opt) => {
                    const on: boolean = status === opt.key;
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        className={`sr-filter-btn${on ? ' on' : ''}`}
                        aria-pressed={on}
                        data-testid={`search-status-${opt.key}`}
                        onClick={() => updateParams({ status: opt.key })}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </HScroll>
            </div>
            <div className="sr-filter-group">
              <HScroll className="sr-filter-scroll" label="时间范围筛选">
                <div className="sr-filter-track" role="group" aria-label="时间范围筛选">
                  <span className="sr-filter-lbl">时间</span>
                  {TIME_OPTIONS.map((opt) => {
                    const on: boolean = time === opt.key;
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        className={`sr-filter-btn${on ? ' on' : ''}`}
                        aria-pressed={on}
                        data-testid={`search-time-${opt.key}`}
                        onClick={() => updateParams({ time: opt.key })}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </HScroll>
            </div>
            {hasFilters ? (
              <button
                type="button"
                className="sr-filter-reset"
                data-testid="search-filter-reset"
                onClick={resetFilters}
              >
                <RotateCcw aria-hidden="true" size={12} />
                <span>重置筛选</span>
              </button>
            ) : null}
          </div>

          {historySearch.busy ? (
            <div className="hs-bar is-busy" role="status" aria-live="polite" data-testid="history-search-status">
              <span className="hs-bar-ic"><Loader2 className="hs-spin" aria-hidden="true" /></span>
              <span className="hs-bar-tx">{historySearch.phaseText}</span>
              <button type="button" className="hs-act" data-testid="history-search-cancel" onClick={historySearch.cancel}>
                取消
              </button>
            </div>
          ) : historySearch.state.phase === 'hint' ? (
            <div className="hs-bar is-warn" role="status" aria-live="polite" data-testid="history-search-hint">
              <span className="hs-bar-ic"><Info aria-hidden="true" /></span>
              <span className="hs-bar-tx">{historySearch.state.message}</span>
            </div>
          ) : autoSoftFailed ? (
            <div className="hs-bar is-muted" role="status" aria-live="polite" data-testid="history-search-soft-error">
              <span className="hs-bar-ic"><Info aria-hidden="true" /></span>
              <span className="hs-bar-tx">更早对话暂未连上：{historySearch.state.message}</span>
              {!historySearch.state.unsupported ? (
                <button
                  type="button"
                  className="hs-act"
                  data-testid="history-search-retry"
                  onClick={() => historySearch.trigger({ query: term, scope, filters: activeFilters })}
                >
                  <RefreshCw aria-hidden="true" />
                  重试
                </button>
              ) : null}
            </div>
          ) : historySearch.state.phase === 'failed' ? (
            <div className="hs-bar is-error" role="alert" data-testid="history-search-error">
              <span className="hs-bar-ic"><AlertCircle aria-hidden="true" /></span>
              <span className="hs-bar-tx">{historySearch.state.message}</span>
              {!historySearch.state.unsupported ? (
                <button
                  type="button"
                  className="hs-act"
                  data-testid="history-search-retry"
                  onClick={() => historySearch.trigger({ query: term, scope, filters: activeFilters })}
                >
                  <RefreshCw aria-hidden="true" />
                  重试
                </button>
              ) : null}
            </div>
          ) : archiveNotice ? (
            <div
              className={`hs-bar${archiveNotice.kind === 'building' ? ' is-warn' : ''}`}
              role="status"
              aria-live="polite"
              data-testid="history-search-archive-notice"
            >
              <span className="hs-bar-ic"><Info aria-hidden="true" /></span>
              <span className="hs-bar-tx">{archiveNotice.text}</span>
              {archiveNotice.canRetry ? (
                <button
                  type="button"
                  className="hs-act"
                  data-testid="history-search-retry"
                  onClick={() => historySearch.trigger({ query: term, scope, filters: activeFilters })}
                >
                  <RefreshCw aria-hidden="true" />
                  重试
                </button>
              ) : null}
            </div>
          ) : historySearch.truncated && !historyCanMore ? (
            <div className="hs-bar is-muted" role="status" aria-live="polite" data-testid="history-search-truncated">
              <span className="hs-bar-ic"><Info aria-hidden="true" /></span>
              <span className="hs-bar-tx">仅扫描了近期归档记录，可补充更具体的关键词继续缩小范围</span>
            </div>
          ) : currentData?.truncated ? (
            <div className="hs-bar is-muted" role="status" aria-live="polite" data-testid="search-scan-truncated">
              <span className="hs-bar-ic"><Info aria-hidden="true" /></span>
              <span className="hs-bar-tx">单字查询仅扫描了当前范围内最近 8,000 条对话，可加一个词或缩小范围再搜</span>
            </div>
          ) : null}

          {!term ? (
            <p className="t3 sr-tip">
              按会话统一检索标题、要点、正文、产物文件名、仓库名、提交号与交付状态，支持多词容错匹配与按层级、状态、时间筛选。输入 T 号（如 T514）直达{canHistory ? '；近 30 天命中不足时会自动继续查本机更早的对话' : ''}。
            </p>
          ) : null}
          {direct && directView ? (
            <Link to={directTo ?? '/'} className="a-sdirect" {...hoverPrefetch(qc, direct.key)}>
              <span className="a-sdl">打开</span>
              <TopicBadge number={direct.number} />
              <b>{direct.title}</b>
              <span className="a-sst"><Dot tone={directView.tone} />{directView.word}</span>
              <ArrowRight />
              <span className="a-sdk">回车</span>
            </Link>
          ) : oldDirect ? (
            <Link
              to={directTo ?? '/'}
              className="a-sdirect"
              data-testid="search-older-direct"
              state={{ topicHint: { number: oldDirect.number, title: oldDirect.title } }}
              data-topic-number={oldDirect.number ? String(oldDirect.number) : undefined}
              data-topic-title={oldDirect.title || undefined}
              onClick={() => rememberTopicHint(oldDirect.key, { number: oldDirect.number, title: oldDirect.title })}
            >
              <span className="a-sdl">打开</span>
              <TopicBadge number={oldDirect.number} />
              <b>{oldDirect.title}</b>
              <span className="a-sst">{daysAgo(oldDirect.at, now)}</span>
              <ArrowRight />
              <span className="a-sdk">回车</span>
            </Link>
          ) : null}
          {isError && !currentData ? <p className="t3 sr-tip">对话正文没搜到：服务端这会儿没答上来。话题和专项在 {isMacPlatform() ? '⌘K' : 'Ctrl+K'} 里照样能找，过一会儿再搜一次。</p> : null}
          {(currentData || historySearch.state.phase === 'done') && term && !total && !isFetching && !isPlaceholderData && !historySearch.busy ? (
            <p className="t3 sr-tip">
              {hasFilters
                ? '当前筛选条件下没有找到匹配结果，可以放宽层级、状态或时间范围再试。'
                : canHistory && historySearch.state.phase === 'idle' && historySearch.validation.ok
                  ? '近期对话里没有找到。可以点“搜更早的对话”找本机更早的正文，或换个说法再试。'
                  : '没有找到。少写一个词，或换个说法再试。'}
            </p>
          ) : null}
          {convCount > 0 ? <h3 className="a-ssec">会话<em>{convCount}{hasMoreConv ? '+' : ''}</em></h3> : null}
          {unifiedGroups.map((g: UnifiedSearchGroup) => (
            <UnifiedGroupCard
              key={g.topic_key}
              g={g}
              terms={terms}
              historyTerms={merged.historyTerms}
              view={groupViews.get(g.topic_key)}
              project={g.project_key ? searchIndex.projectMap.get(g.project_key) : undefined}
              now={now}
            />
          ))}
          {olderHits.map((r: SearchArchiveHit) => (
            <Link
              key={`a:${r.key}`}
              to={archivePath(r.key)}
              className="old a-shit"
              data-testid="search-older-hit"
              state={{ topicHint: { number: r.number, title: r.title } }}
              data-topic-number={r.number ? String(r.number) : undefined}
              data-topic-title={r.title || undefined}
              onClick={() => rememberTopicHint(r.key, { number: r.number, title: r.title })}
            >
              <div className="tl1">
                <TopicBadge number={r.number} />
                <b><Marked text={r.title} terms={terms} /></b>
                <span>{daysAgo(r.at, now)}</span>
              </div>
              {r.project || r.essence ? <p><Marked text={[r.project, r.essence].filter(Boolean).join(' · ')} terms={terms} /></p> : null}
            </Link>
          ))}
          {serverLoadError || historySearch.state.loadMoreError ? (
            <div className="hs-bar is-error" role="alert" data-testid="search-load-more-error">
              <span className="hs-bar-ic"><AlertCircle aria-hidden="true" /></span>
              <span className="hs-bar-tx">{serverLoadError || historySearch.state.loadMoreError}</span>
            </div>
          ) : null}
          {hasMoreConv ? (
            <div className="sr-pager">
              <button
                type="button"
                className="sr-page-btn"
                data-testid="search-load-more"
                disabled={loadingMoreServer || historySearch.state.loadingMore}
                onClick={() => {
                  if (serverHasMore) loadMoreServer();
                  else historySearch.loadMore();
                }}
              >
                {loadingMoreServer || historySearch.state.loadingMore ? (
                  <>
                    <Loader2 className="hs-spin" aria-hidden="true" size={14} />
                    <span>正在加载更多会话…</span>
                  </>
                ) : (
                  <span>
                    {serverHasMore
                      ? `加载更多近期会话（已显示 ${allRecentGroups.length}${currentData?.total_groups ? ` / ${currentData.total_groups}` : ''} 个）`
                      : `加载更多更早对话（每次 ${HISTORY_SEARCH_LIMIT} 个）`}
                  </span>
                )}
              </button>
            </div>
          ) : null}
          {projectHits.length ? <h3 className="a-ssec">专项<em>{projectHits.length}</em></h3> : null}
          {projectHits.map((p: SearchProjectHit) => (
            <Link key={`p:${p.key}`} to={`/projects/${encodeURIComponent(p.key)}`} className="old a-shit" data-testid="search-project-hit">
              <div className="tl1">
                <span className="a-sst">{p.status}</span>
                <b><Marked text={p.title} terms={terms} /></b>
                <span>{shortWhen(p.at, now)}</span>
              </div>
              {p.goal ? <p><Marked text={p.goal} terms={terms} /></p> : null}
            </Link>
          ))}
          {memHits.length ? <h3 className="a-ssec">记忆<em>{memHits.length}</em></h3> : null}
          {memHits.map((m: TitleHit) => (
            <Link key={`mem:${m.key}`} to={m.scope ? hrefIn(m.scope, m.code) : codeHref(m.code)} className="old a-shit" data-testid="search-memory-hit">
              <div className="tl1">
                <span className="a-sst">{KIND_WORD[kindOf(m)]}</span>
                <b><Marked text={m.title} terms={terms} /></b>
              </div>
            </Link>
          ))}
          {pathHits.length ? <h3 className="a-ssec">常用路径<em>{pathHits.length}</em></h3> : null}
          {pathHits.map((h: PathHit) => (
            <Link key={`path:${h.name}`} to={pathHref(h.name)} className="old a-shit" data-testid="search-path-hit">
              <div className="tl1">
                <span className="a-sst">路径</span>
                <b><Marked text={h.name} terms={terms} /></b>
              </div>
              <p>{h.line}</p>
            </Link>
          ))}
          {deviceHits.length ? <h3 className="a-ssec">设备<em>{deviceHits.length}</em></h3> : null}
          {deviceHits.map((h: DeviceHit) => (
            <Link key={`device:${h.alias}`} to={deviceHref(h.alias)} className="old a-shit" data-testid="search-device-hit">
              <div className="tl1">
                <span className="a-sst">设备</span>
                <b><Marked text={h.title} terms={terms} /></b>
              </div>
              {h.line ? <p>{h.line}</p> : null}
            </Link>
          ))}
        </div>
      </div>
    </div>
  );
};
export default SearchPage;
