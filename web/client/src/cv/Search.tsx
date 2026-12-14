import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertCircle, ArrowRight, History, Info, Loader2, RefreshCw, Search as SearchIcon, X } from 'lucide-react';
import type { SearchArchiveHit, SearchProjectHit, SnapshotProject, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import { HISTORY_SEARCH_LIMIT, HISTORY_SEARCH_LIMIT_MOST, SEARCH_GROUPS_MOST } from '@shared/api.interface';
import { searchTerms, type SearchTerm } from '@shared/search';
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
import { matchCatalogTopics } from '@client/src/data/catalogData';
import { shortWhen } from './format';
import { Head } from './Shell';
import { Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Marked } from './Marked';
import { archivePath, convPath, daysAgo, olderInScope, topicInScope, type OlderFacts } from './quickSwitch';
import {
  checkHistorySearchQuery,
  historySearchSupported,
  mergeSearchResults,
  type UnifiedSearchGroup,
  type UnifiedSearchHit,
} from './historySearch';
import { rememberTopicHint } from './archiveFetchState';
import { codeHref, hrefIn, KIND_WORD, kindOf, type TitleHit } from './memoryCenter';
import { deviceHref, nodesOf, pathHref, reposOf, searchDevices, searchPaths, type DeviceHit, type PathHit } from './pathsDevices';
import { getSearchIndex, searchMemoryIndexed, snippetText } from './searchIndex';
import { isLeadTopic, openQuestionKeys, selectTopicView, type SelectedTopicView } from './topicSelectors';
import { isMacPlatform } from './workTabs';
import './search.css';
import './history-search.css';
import './m/board-settings.css';

/** 一轮是谁说的：你、负责人或管家替你说的；更早对话按角色和命中位置写短词 */
const hitSpeaker = (h: UnifiedSearchHit): string => {
  if (h.source === 'recent') {
    if (h.role !== 'owner') return '回答';
    return h.by === 'auto' ? '夜间自动推进' : h.by === 'lead' ? '负责人' : h.by === 'butler' ? '管家' : '你';
  }
  if (h.role === 'owner') return '你';
  if (h.role === 'agent') return '回答';
  if (h.where === 'title') return '标题';
  if (h.where === 'gist') return '要点';
  return '对话';
};

const FIELD_WORD: Record<string, string> = { number: '号', title: '标题', gist: '要点', project: '专项名', chat: '群名' };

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
  const where: string = g.fields.filter((f) => f !== 'number').map((f) => FIELD_WORD[f]).join('、');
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

/** 搜索：按会话聚合，统一覆盖全部话题（近期与更早同列，不单列历史分组）、专项、记忆、常用路径与设备。 */
const SearchPage: React.FC = () => {
  const [params, setParams] = useSearchParams();
  const term: string = (params.get('q') ?? '').trim();
  const rawScope: string = (params.get('scope') ?? '').trim();
  const [draft, setDraft] = useState<string>(term);
  const composing = useRef<boolean>(false);
  useEffect(() => setDraft(term), [term]);
  const terms: SearchTerm[] = useMemo(() => searchTerms(term), [term]);
  const { data, isFetching, isError } = useSearchResult(term);
  const { data: snap } = useSnapshot();
  const catalogRows: readonly TopicCatalogRow[] = useCatalogStore((s) => s.rows);
  const webOps = useWebOps();
  const canHistory: boolean = historySearchSupported(webOps);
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
  const scope: string = rawScope === 'butler' && hasButler
    ? 'butler'
    : rawScope && searchIndex.projectMap.has(rawScope)
      ? rawScope
      : 'all';
  const scoped: boolean = scope !== 'all';
  const targetProject: SnapshotProject | undefined = scoped && scope !== 'butler' ? searchIndex.projectMap.get(scope) : undefined;
  const historySearch = useHistorySearch(term, scope, canHistory);

  const projectTitles = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of snap?.projects ?? []) m.set(p.key, p.title);
    return m;
  }, [snap?.projects]);
  const snapKeys = useMemo(() => new Set<string>((snap?.topics ?? []).map((t: SnapshotTopic) => t.key)), [snap?.topics]);

  // 只有一个号时直接按号查索引（纯 T 号走按号直查，不发 history_search）
  const num: number | null = terms.length === 1 ? terms[0].number : null;
  const directCand: SnapshotTopic | undefined = num === null ? undefined : searchIndex.byNumber.get(num)?.topic;
  const direct: SnapshotTopic | undefined = directCand && topicInScope(directCand, scope, searchIndex.projectIds) ? directCand : undefined;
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

  // 合并服务端更早命中与本地 /api/catalog 索引命中（按 key 去重并遵守当前范围）
  const olderAll: SearchArchiveHit[] = useMemo(() => {
    if (!term) return [];
    const seen = new Set<string>(snapKeys);
    const out: SearchArchiveHit[] = [];
    const localByKey = new Map<string, TopicCatalogRow>();
    for (const r of allCatalogRows) localByKey.set(r.key, r);
    const archived: readonly SearchArchiveHit[] = data?.archived ?? [];
    const hitByKey = new Map<string, SearchArchiveHit>(archived.map((r: SearchArchiveHit) => [r.key, r]));
    const sameTitle: boolean = Boolean(
      targetProject && (snap?.projects ?? []).filter((p: SnapshotProject) => p.title === targetProject.title).length > 1,
    );
    const hitInScope = (r: SearchArchiveHit): boolean => {
      if (!scoped) return true;
      const local: TopicCatalogRow | undefined = localByKey.get(r.key);
      const facts: OlderFacts = {
        chat: r.chat ?? local?.chat,
        project_key: r.project_key !== undefined ? r.project_key : local?.project_key,
      };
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
    const localOlder: TopicCatalogRow[] = matchCatalogTopics(scopedCatalog, seen, term, { projectTitles, limit: 40 });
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
  }, [term, data?.archived, allCatalogRows, snapKeys, projectTitles, scoped, scope, targetProject, snap?.projects, searchIndex.projectIds]);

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
      recent: data?.groups ?? [],
      history: historySearch.state.result,
      scope,
      projectIds: searchIndex.projectIds,
      snapTopics: searchIndex.allTopicsByKey,
      directKey: direct?.key ?? null,
      exactNumbers,
      recentTerms: terms,
    }),
    [data?.groups, historySearch.state.result, scope, searchIndex.projectIds, searchIndex.allTopicsByKey, direct?.key, exactNumbers, terms],
  );
  const unifiedGroups: UnifiedSearchGroup[] = merged.groups;
  const groupKeys = useMemo(() => new Set<string>(unifiedGroups.map((g: UnifiedSearchGroup) => g.topic_key)), [unifiedGroups]);
  const olderHits: SearchArchiveHit[] = useMemo(
    () => olderAll.filter((r: SearchArchiveHit) => r !== oldDirect && !groupKeys.has(r.key)),
    [olderAll, oldDirect, groupKeys],
  );
  const projectHits: SearchProjectHit[] = useMemo(() => (scoped ? [] : (data?.projects ?? [])), [scoped, data?.projects]);
  // v43：记忆的标题表走预建小写索引（searchIndex.ts），草稿输入时不重算
  const memIdx = useMemoryIndex().data?.data;
  const memHits: TitleHit[] = useMemo(
    () => (!scoped && memIdx?.on && term ? searchMemoryIndexed(memIdx.titles, term, 8, searchIndex.projectIds) : []),
    [scoped, memIdx, term, searchIndex.projectIds],
  );
  const settings = useSettings().data?.data;
  const pathHits: PathHit[] = useMemo(() => (scoped ? [] : searchPaths(reposOf(settings), term, 8)), [scoped, settings, term]);
  const deviceHits: DeviceHit[] = useMemo(() => (scoped ? [] : searchDevices(nodesOf(settings), term, 8)), [scoped, settings, term]);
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
  const hasMoreConv: boolean = Boolean(data?.more || merged.more);
  const total: number = convCount + projectHits.length + memHits.length + pathHits.length + deviceHits.length + (direct || oldDirect ? 1 : 0);
  const directTo: string | null = direct ? `/topics/${encodeURIComponent(direct.key)}` : oldDirect ? archivePath(oldDirect.key) : null;

  // 页面上（不在输入框里）按回车：打开直达的那个话题
  useEffect(() => {
    if (!directTo) return undefined;
    const on = (e: KeyboardEvent): void => {
      const tag: string = (e.target as HTMLElement | null)?.tagName ?? '';
      if (e.key === 'Enter' && tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'A' && tag !== 'BUTTON') {
        if (oldDirect) rememberTopicHint(oldDirect.key, { number: oldDirect.number, title: oldDirect.title });
        nav(directTo);
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [directTo, oldDirect, nav]);

  const updateParams = (nextQ: string, nextScope: string): void => {
    const next: Record<string, string> = {};
    if (nextQ) next.q = nextQ;
    if (nextScope && nextScope !== 'all') next.scope = nextScope;
    setParams(next, { replace: true });
  };
  const submit = (v: string): void => {
    updateParams(v.trim(), scope);
  };
  const pickScope = (nextScope: string): void => {
    updateParams(term, nextScope);
  };

  const draftCheck = useMemo(() => checkHistorySearchQuery(draft), [draft]);
  const showHistoryBtn: boolean = canHistory && Boolean(draft.trim()) && draftCheck.reason !== 'tcode_only';
  const onHistoryBtnClick = (): void => {
    if (historySearch.busy) {
      historySearch.cancel();
      return;
    }
    const q: string = draft.trim();
    if (q !== term) submit(q);
    historySearch.trigger({ query: q, scope });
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
    ? `“${term}” · ${isFetching && !data && !historySearch.state.result
        ? '搜索中…'
        : `${convCount}${hasMoreConv ? '+' : ''} 个会话${hits ? `、${hits} 处` : ''}${projectHits.length ? ` · ${projectHits.length} 个专项` : ''}`}`
    : undefined;
  const archiveNotice = historySearch.state.phase === 'done' ? merged.archiveNotice : null;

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
                placeholder="搜全部话题、专项、T 号或对话里的话，空格分开几个词"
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
                    submit(draft);
                    if (canHistory && draft.trim()) {
                      historySearch.trigger({ query: draft, scope, silentTCode: true, silentTooShort: true });
                    }
                  }
                }}
              />
              {draft ? (
                <button
                  type="button"
                  aria-label="清空"
                  onClick={() => {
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
          ) : null}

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
          ) : historySearch.state.phase === 'failed' ? (
            <div className="hs-bar is-error" role="alert" data-testid="history-search-error">
              <span className="hs-bar-ic"><AlertCircle aria-hidden="true" /></span>
              <span className="hs-bar-tx">{historySearch.state.message}</span>
              {!historySearch.state.unsupported ? (
                <button
                  type="button"
                  className="hs-act"
                  data-testid="history-search-retry"
                  onClick={() => historySearch.trigger({ query: term, scope })}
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
                  onClick={() => historySearch.trigger({ query: term, scope })}
                >
                  <RefreshCw aria-hidden="true" />
                  重试
                </button>
              ) : null}
            </div>
          ) : null}

          {!term ? (
            <p className="t3 sr-tip">
              按会话列出：全部话题、负责人和管家的对话里说过的话，专项名和目标，记忆、常用路径与设备。输入 T 号（如 T514）直达；几个词用空格分开，要都中{canHistory ? '；按回车或点“搜更早的对话”可一并查本机更早的对话正文' : ''}。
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
          {isError && !data ? <p className="t3 sr-tip">对话正文没搜到：服务端这会儿没答上来。话题和专项在 {isMacPlatform() ? '⌘K' : 'Ctrl+K'} 里照样能找，过一会儿再搜一次。</p> : null}
          {(data || historySearch.state.phase === 'done') && term && !total && !isFetching && !historySearch.busy ? (
            <p className="t3 sr-tip">
              {canHistory && historySearch.state.phase === 'idle' && historySearch.validation.ok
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
          {hasMoreConv ? (
            <p className="t3 sr-tip">
              {data?.more && merged.more
                ? '近期和更早的命中会话都超过了单次展示上限，多写一个词能找得更准。'
                : merged.more
                  ? `更早的对话还有更多命中话题（本次最多列 ${scope === 'butler' ? HISTORY_SEARCH_LIMIT_MOST : HISTORY_SEARCH_LIMIT} 个），多写一个词能找得更准。`
                  : `只列了最近的 ${SEARCH_GROUPS_MOST} 个会话，多写一个词能找得更准。`}
            </p>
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
