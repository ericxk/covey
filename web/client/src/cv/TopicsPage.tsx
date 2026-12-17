import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { MoreHorizontal, Search, Sparkles, X } from 'lucide-react';
import type { SearchArchiveHit, SnapshotProject, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import { ledgerOf } from '@shared/topicLedger';
import {
  hoverPrefetch,
  loadMoreCatalog,
  retryCatalog,
  useCatalogStore,
  useCatalogSummary,
  useLedger,
  useSearchResult,
  useSnapshot,
  useSnapshotLive,
  useTidy,
} from '@client/src/hooks/use-workbench';
import { computeAllTopicsTotal, countOlder, matchCatalogTopics, olderCatalogRows } from '@client/src/data/catalogData';
import { useTopicIndexStore } from '@client/src/lib/topicIndex';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { openPhoneAction } from './actions';
import { rememberTopicHint } from './archiveFetchState';
import { deriveBoardLedgerView, formatCount } from './boardLedger';
import { TopicsLedgerFooter } from './BoardLedger';
import { Head } from './Shell';
import { MobileOfflineSlot } from './OfflineBar';
import { computeMobileBoardCounts } from './mobileLobby';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Dot, useTick } from './ui';
import { pref, setPref, topicNumberOf, type ToneKey } from './lib';
import { asks } from './projectData';
import { openQuestionKeys, selectRunningTopics, selectTopicView } from './topicSelectors';
import { sinceWords } from './statusGroups';
import {
  catalogRowToListRow,
  FILTERS,
  LAYOUTS,
  paginatePhoneTopics,
  PHONE_TOPICS_PAGE_SIZE,
  splitActRows,
  topicsView,
  type ListRow,
  type ListSection,
  type ListShape,
  type PaginatedPhoneTopics,
  type TopicFilter,
  type TopicsLayout,
} from './topicsList';
import { groupName } from './groups';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSideOrder, useSideTopicSort } from './sidePrefs';
import { HScroll } from './m/HScroll';
import './m/board-settings.css';

/** 行首状态点只画要你处理、告诉你一声和在做的（同侧栏话题行）：做完、空闲、排队、已停止的灰点不带信息 */
const LOUD: ReadonlySet<string> = new Set<string>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 一行大约多高（虚拟列表先按它排，画出来再量真的） */
const ROW_H = 61;

const SEARCH_DEBOUNCE_MS = 220;

/** 行尾的操作菜单（置顶、改名、归入专项这类共用动作接上以后传进来）：给了才占一格 */
type RowMenu = (r: ListRow) => React.ReactNode;

const TopicDeliveryTag: React.FC<{ r: ListRow }> = ({ r }) => (
  r.deliveryPhase ? (
    <span
      className={`tl-del-tag short tone-${r.deliveryPhaseTone ?? 'neutral'}${r.deliveryHeld ? ' is-held' : ''}${r.deliveryMeasured === false ? ' is-unmeasured' : ''}`}
      title={r.deliveryTip || undefined}
      aria-label={r.deliveryTip || r.deliveryPhase}
      data-testid="topics-delivery-tag"
      data-held={r.deliveryHeld ? '1' : undefined}
      data-measured={r.deliveryMeasured === false ? '0' : undefined}
    >
      {r.deliveryPhase}
    </span>
  ) : null
);

function olderLinkProps(r: ListRow): {
  state?: { topicHint: { number: number | null; title: string } };
  'data-topic-number'?: string;
  'data-topic-title'?: string;
  onClick?: () => void;
} {
  if (!r.older) return {};
  const hint = { number: r.number ?? null, title: r.title };
  return {
    state: { topicHint: hint },
    ...(r.number ? { 'data-topic-number': String(r.number) } : {}),
    ...(r.title ? { 'data-topic-title': r.title } : {}),
    onClick: () => rememberTopicHint(r.key, hint),
  };
}

/** 手机上的一行：状态点单独一列排在最左（不再压在 T 号头像右下角盖住末位数字），行尾接共用操作槽位（div 外壳避免 a 内嵌 button） */
const PhoneRow: React.FC<{ r: ListRow; now: number; p: RowProps | null; menu?: RowMenu }> = React.memo(function PhoneRow({ r, now, p, menu }) {
  const tone = r.tone as ToneKey;
  const loud: boolean = r.older ? false : (r.kind === 'topic' || r.kind === 'group' ? LOUD.has(tone) : true);
  const moreNode: React.ReactNode = menu && !r.older ? menu(r) : null;
  const extra = olderLinkProps(r);
  if (moreNode) {
    return (
      <div className={`tl-mrow-wrap${r.unseen ? ' unseen' : ''}`} {...(p ?? {})}>
        <Link to={r.to} className={`tl-row tl-mrow tl-mrow-link${r.unseen ? ' unseen' : ''}`} {...extra}>
          <span className="tl-st" aria-hidden={!loud}>{loud ? <Dot tone={tone} /> : null}</span>
          {r.kind === 'group' ? (
            <span className="tl-av"><span className="g-av" aria-hidden="true">#</span></span>
          ) : r.kind === 'topic' ? (
            <span className="a-tlogo tl-logo"><TopicBadge number={r.number} /></span>
          ) : (
            <span className="tl-av">
              {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
            </span>
          )}
          <span className="tl-main">
            <span className="tl-t">{r.title}</span>
            <span className="tl-s-row">
              <TopicDeliveryTag r={r} />
              <span className="tl-s">{r.sub}</span>
            </span>
          </span>
          <span className="tl-m">
            {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
            {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
          </span>
        </Link>
        {moreNode}
      </div>
    );
  }
  return (
    <Link to={r.to} className={`tl-row tl-mrow${r.unseen ? ' unseen' : ''}`} {...extra} {...(p ?? {})}>
      <span className="tl-st" aria-hidden={!loud}>{loud ? <Dot tone={tone} /> : null}</span>
      {r.kind === 'group' ? (
        <span className="tl-av"><span className="g-av" aria-hidden="true">#</span></span>
      ) : r.kind === 'topic' ? (
        <span className="a-tlogo tl-logo"><TopicBadge number={r.number} /></span>
      ) : (
        <span className="tl-av">
          {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
        </span>
      )}
      <span className="tl-main">
        <span className="tl-t">{r.title}</span>
        <span className="tl-s-row">
          <TopicDeliveryTag r={r} />
          <span className="tl-s">{r.sub}</span>
        </span>
      </span>
      <span className="tl-m">
        {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
        {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
      </span>
    </Link>
  );
});

/** 一行。p：虚拟列表要挂在行上的量高度 ref 和序号（组里行少时不虚拟化，是 null）。手机与更早话题不预取 */
const Row: React.FC<{ r: ListRow; now: number; p: RowProps | null }> = React.memo(function Row({ r, now, p }) {
  const qc = useQueryClient();
  const warm = r.kind === 'topic' && !r.older ? hoverPrefetch(qc, r.key) : {};
  const extra = olderLinkProps(r);
  const tone = r.tone as ToneKey;
  return (
    <Link to={r.to} className={`tl-row${r.unseen ? ' unseen' : ''}`} {...warm} {...extra} {...(p ?? {})}>
      {r.kind === 'group' ? (
        // v61：「群聊」一节的一个群：头像位置是“#”，状态点是群里最要紧的那件
        <span className="tl-av">
          <span className="tl-in">
            <span className="g-av" aria-hidden="true">#</span>
            {LOUD.has(tone) ? <Dot tone={tone} /> : null}
          </span>
        </span>
      ) : r.kind === 'topic' ? (
        <span className="a-tlogo tl-logo">
          <span className="tl-in">
            <TopicBadge number={r.number} />
            {!r.older && LOUD.has(tone) ? <Dot tone={tone} /> : null}
          </span>
        </span>
      ) : (
        <span className="tl-av">
          <span className="tl-in">
            {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
            <Dot tone={tone} />
          </span>
        </span>
      )}
      <span className="tl-main">
        <span className="tl-t">{r.title}</span>
        <span className="tl-s-row">
          <TopicDeliveryTag r={r} />
          <span className="tl-s">{r.sub}</span>
        </span>
      </span>
      <span className="tl-m">
        {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
        {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
      </span>
    </Link>
  );
});

/** 一组：组名一行，下面一行一个；行多时只画看得见的那一段（lib/virtual.tsx，整页同一个滚动区） */
const Section: React.FC<{
  s: ListSection & { totalCount?: number };
  now: number;
  root: React.RefObject<HTMLDivElement>;
  phone: boolean;
  menu?: RowMenu;
  emptyText?: string;
}> = ({ s, now, root, phone, menu, emptyText }) => {
  const renderRows = (items: ListRow[]): React.ReactNode => (
    <VirtualRows
      className="tl-list"
      items={items}
      scroller={root}
      estimate={() => ROW_H}
      keyOf={(r: ListRow) => r.key}
      row={(r: ListRow, _i: number, p: RowProps | null) => (phone ? <PhoneRow r={r} now={now} p={p} menu={menu} /> : <Row r={r} now={now} p={p} />)}
    />
  );
  if (s.key === 'act' && s.rows.length > 0) {
    const { decide, error } = splitActRows(s.rows);
    return (
      <section className="tl-sec" aria-label={s.label}>
        {decide.length > 0 ? (
          <div className="tl-subsec tone-decide" data-testid="topics-act-decide">
            <div className="tl-h tl-subh tone-decide">
              <span className="tl-subh-dot" aria-hidden="true" />
              <span>待拍板</span>
              <b>{decide.length}</b>
            </div>
            {renderRows(decide)}
          </div>
        ) : null}
        {error.length > 0 ? (
          <div className="tl-subsec tone-error" data-testid="topics-act-error">
            <div className="tl-h tl-subh tone-error">
              <span className="tl-subh-dot" aria-hidden="true" />
              <span>报错停住</span>
              <b>{error.length}</b>
            </div>
            {renderRows(error)}
          </div>
        ) : null}
      </section>
    );
  }
  const layerTone: string = s.key === 'result_live'
    ? 'tone-live'
    : s.key === 'result_shipping'
      ? 'tone-shipping'
      : s.key === 'result_other'
        ? 'tone-other'
        : '';
  return (
    <section
      className={`tl-sec${layerTone ? ` ${layerTone}` : ''}`}
      aria-label={s.label}
      data-testid={layerTone ? `topics-${s.key}` : undefined}
    >
      <div className={`tl-h${layerTone ? ` tl-subh ${layerTone}` : ''}`}>
        {layerTone ? <span className="tl-subh-dot" aria-hidden="true" /> : null}
        <span>{s.label}</span>
        <b>{s.totalCount ?? s.rows.length}</b>
        {s.heldCount && s.heldCount > 0 ? (
          <span className="tl-del-tag short tone-err is-held" data-testid="topics-held-cnt">
            {s.heldCount} 项停住
          </span>
        ) : null}
      </div>
      {s.rows.length ? renderRows(s.rows) : phone ? (
        <div className="tl-empty-box">
          <p className="tl-empty">
            {emptyText ?? (
              s.key === 'act'
                ? '没有要你处理的'
                : s.key === 'running'
                  ? '现在没有在做的'
                  : s.key === 'found'
                    ? '没有找到匹配的话题'
                    : s.key === 'group'
                      ? '这个群里还没有话题'
                      : '还没有话题。发一句要办的事，或找管家聊一聊'
            )}
          </p>
          {s.key === 'recent' || s.key === 'loose' ? (
            <div className="tl-empty-acts">
              <Link to="/new" className="btn sm pri tl-empty-btn">新建话题</Link>
              <Link to="/butler" className="btn sm tl-empty-btn">和管家说</Link>
            </div>
          ) : null}
        </div>
      ) : (
        <p className="tl-empty">
          {emptyText ?? (
            s.key === 'act'
              ? '没有要你处理的'
              : s.key === 'running'
                ? '现在没有在做的'
                : s.key === 'found'
                  ? '没有找到匹配的话题'
                  : s.key === 'group'
                    ? '这个群里还没有话题'
                    : '还没有话题。在大厅跟管家说一句要做的事，或在飞书里发给 Covey'
          )}
        </p>
      )}
    </section>
  );
};

/** 全部话题页（/topics）：近期来自快照、更早按页接 /api/catalog；搜索覆全部话题，编号去向收在页底小字 */
const TopicsPage: React.FC = () => {
  const { data } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const catalog = useCatalogSummary(Boolean(data));
  const ledgerQuery = useLedger(Boolean(data));
  const now: number = useTick(60000);
  const nav = useNavigate();
  const loc = useLocation();
  const scroller = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState<string>('');
  const [askedQuery, setAskedQuery] = useState<string>('');
  const [phoneLimit, setPhoneLimit] = useState<number>(PHONE_TOPICS_PAGE_SIZE);
  const desktop: boolean = useIsDesktop();
  // 手机上其余话题按专项分组还是平铺（记在这台浏览器上），先后跟侧栏的「话题排序」和专项顺序（电脑上设的手机也认）
  const [layout, setLayoutState] = useState<TopicsLayout>(() => (pref('topics.layout', 'project') === 'flat' ? 'flat' : 'project'));
  const sort = useSideTopicSort();
  const order = useSideOrder();
  const setLayout = (l: TopicsLayout): void => {
    setPref('topics.layout', l);
    setLayoutState(l);
    setPhoneLimit(PHONE_TOPICS_PAGE_SIZE);
  };
  // v61：/topics?group=<群的 key> 只看这个群；旧 /topics?scope=butler 入口收拢回 /butler
  const [params, setParams] = useSearchParams();
  const group: string = params.get('group') ?? '';
  const scope: string = params.get('scope') ?? '';
  // 筛选写进链接（?f=）：刷新、分享、卡片直达都回到同一个筛选；链接里没写时用这台浏览器上次选的
  const [saved, setSaved] = useState<string>(() => pref('topics.filter', 'all'));
  const linked: string = params.get('f') ?? saved;
  const filter: TopicFilter = FILTERS.some((f) => f.key === linked) ? (linked as TopicFilter) : 'all';
  const setFilter = (f: TopicFilter): void => {
    setPref('topics.filter', f);
    setSaved(f);
    setPhoneLimit(PHONE_TOPICS_PAGE_SIZE);
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('f', f);
    setParams(next, { replace: true });
    scroller.current?.scrollTo({ top: 0 });
  };
  useEffect(() => {
    setPhoneLimit(PHONE_TOPICS_PAGE_SIZE);
  }, [group, filter]);
  const q: string = query.trim();
  useEffect(() => {
    if (!q) {
      setAskedQuery('');
      return undefined;
    }
    const t = setTimeout(() => setAskedQuery(q), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [q]);
  const serverSearch = useSearchResult(askedQuery);
  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of data?.topics ?? []) m.set(t.key, t);
    return m;
  }, [data?.topics]);
  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of data?.projects ?? []) m.set(p.key, p);
    return m;
  }, [data?.projects]);
  const projectTitles = useMemo(() => {
    const m = new Map<string, string>();
    for (const p of data?.projects ?? []) m.set(p.key, p.title);
    return m;
  }, [data?.projects]);
  const snapTopicKeys = useMemo(
    () => (data?.topics ?? []).filter((t: SnapshotTopic) => t.kind === 'topic').map((t: SnapshotTopic) => t.key),
    [data?.topics],
  );
  const snapTopicKeySet = useMemo(() => new Set<string>(snapTopicKeys), [snapTopicKeys]);
  const phoneRowMenu: RowMenu | undefined = useMemo(() => {
    if (desktop) return undefined;
    return (r: ListRow): React.ReactNode => {
      if (r.kind === 'topic') {
        const topic = topicMap.get(r.key);
        if (!topic || topic.kind !== 'topic') return null;
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label={`更多操作：${r.title}`}
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'topic', topic })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      if (r.kind === 'project') {
        const project = projectMap.get(r.key);
        if (!project) return null;
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label={`更多操作：${r.title}`}
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'project', project })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      if (r.kind === 'butler') {
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label="管家的更多操作"
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'butler' })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      return null;
    };
  }, [desktop, topicMap, projectMap]);

  const olderBrowseRows: ListRow[] = useMemo(() => {
    const raw: TopicCatalogRow[] = olderCatalogRows(catalog.rows, snapTopicKeySet);
    const filtered: TopicCatalogRow[] = group ? raw.filter((r: TopicCatalogRow) => r.chat === group) : raw;
    return filtered.map((r: TopicCatalogRow) => catalogRowToListRow(r, projectTitles));
  }, [catalog.rows, snapTopicKeySet, group, projectTitles]);

  const olderSearchRows: ListRow[] = useMemo(() => {
    if (!q) return [];
    const out: ListRow[] = [];
    const seen = new Set<string>(snapTopicKeySet);
    const localHits: TopicCatalogRow[] = matchCatalogTopics(catalog.rows, seen, q, {
      chat: group || null,
      projectTitles,
      limit: 60,
    });
    for (const r of localHits) {
      seen.add(r.key);
      out.push(catalogRowToListRow(r, projectTitles));
    }
    if (!group) {
      for (const h of (serverSearch.data?.archived ?? []) as SearchArchiveHit[]) {
        if (seen.has(h.key)) continue;
        seen.add(h.key);
        out.push(
          catalogRowToListRow(
            {
              key: h.key,
              number: h.number,
              title: h.title,
              project_key: null,
              essence: h.essence,
              at: h.at,
              chat: '',
            },
            projectTitles,
            h.project,
          ),
        );
      }
    }
    return out;
  }, [q, catalog.rows, snapTopicKeySet, group, projectTitles, serverSearch.data?.archived]);

  // 滚到「更早」页底时自动继续加载下一页；带着 #ledger 来看页底编号去向时暂停自动续载，避免页底被翻页推远
  const moreRef = useRef<HTMLDivElement>(null);
  const ledgerScrolledRef = useRef<boolean>(false);
  const atLedgerHash: boolean = loc.hash === '#ledger';
  const hasSnapData: boolean = Boolean(data);
  const showOlderBrowse: boolean = !q && ((filter === 'all' && !group) || (Boolean(group) && olderBrowseRows.length > 0));
  useEffect(() => {
    if (!showOlderBrowse || atLedgerHash || !desktop || !catalog.next || catalog.loadingMore || catalog.error) return undefined;
    const el: HTMLDivElement | null = moreRef.current;
    const rootEl: HTMLDivElement | null = scroller.current;
    if (!el || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver(
      (entries: IntersectionObserverEntry[]) => {
        if (entries.some((e: IntersectionObserverEntry) => e.isIntersecting)) {
          void loadMoreCatalog();
        }
      },
      { root: rootEl, rootMargin: '240px 0px' },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [showOlderBrowse, atLedgerHash, desktop, catalog.next, catalog.loadingMore, catalog.error]);

  // 从看板异常提醒跳到 /topics#ledger（或冷启直达）时稳稳落到页底编号去向：
  // - 去掉 data 依赖防止后续快照刷新拽回用户；
  // - 仅真实用户输入（滚轮/触控/按下/键盘）立即放手，不被 @tanstack/react-virtual 内部 scrollTo 误伤；
  // - 当后台预热拉齐（或停止）且 #ledger 已连续稳定落在视口底端 350ms 后自动卸载守护（最长 8 秒兜底）。
  useEffect(() => {
    if (!atLedgerHash) {
      ledgerScrolledRef.current = false;
      return undefined;
    }
    if (!hasSnapData || ledgerScrolledRef.current) return undefined;
    ledgerScrolledRef.current = true;
    const sc: HTMLDivElement | null = scroller.current;
    if (!sc) return undefined;
    let stopped = false;
    let rafId = 0;
    let stableSince = 0;
    const isLedgerAtBottom = (): boolean => {
      const el: HTMLElement | null = document.getElementById('ledger');
      if (!el) return false;
      const scRect: DOMRect = sc.getBoundingClientRect();
      const elRect: DOMRect = el.getBoundingClientRect();
      return elRect.height > 0 && elRect.bottom <= scRect.bottom + 12 && elRect.top < scRect.bottom;
    };
    const isCatalogSettled = (): boolean => {
      const st = useCatalogStore.getState();
      return st.complete || st.warmupStatus === 'abandoned' || (st.fetched && !st.loading && !st.loadingMore && !st.next);
    };
    const pinBottom = (): void => {
      if (stopped) return;
      const el: HTMLElement | null = document.getElementById('ledger');
      sc.scrollTop = sc.scrollHeight;
      if (el) el.scrollIntoView({ behavior: 'auto', block: 'end' });
    };
    const detach = (): void => {
      if (stopped) return;
      stopped = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      window.clearInterval(pollTimer);
      window.clearTimeout(maxTimer);
      mo?.disconnect();
      sc.removeEventListener('wheel', detach);
      sc.removeEventListener('touchstart', detach);
      sc.removeEventListener('pointerdown', detach);
      window.removeEventListener('keydown', onKeyDown);
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key === 'ArrowUp' || e.key === 'PageUp' || e.key === 'Home' || e.key === ' ') detach();
    };
    const checkAndPin = (): void => {
      if (stopped) return;
      if (!isLedgerAtBottom()) {
        stableSince = 0;
        pinBottom();
        return;
      }
      if (isCatalogSettled()) {
        const nowTs: number = Date.now();
        if (!stableSince) stableSince = nowTs;
        else if (nowTs - stableSince >= 350) detach();
      } else {
        stableSince = 0;
      }
    };
    const scheduleCheck = (): void => {
      if (stopped || rafId) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = 0;
        checkAndPin();
      });
    };
    sc.addEventListener('wheel', detach, { passive: true });
    sc.addEventListener('touchstart', detach, { passive: true });
    sc.addEventListener('pointerdown', detach, { passive: true });
    window.addEventListener('keydown', onKeyDown);
    const mo: MutationObserver | null = typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver(scheduleCheck);
    mo?.observe(sc, { childList: true, subtree: true, attributes: true, attributeFilter: ['style'] });
    const pollTimer: number = window.setInterval(checkAndPin, 120);
    const maxTimer: number = window.setTimeout(detach, 8_000);
    pinBottom();
    scheduleCheck();
    return () => {
      detach();
    };
  }, [atLedgerHash, hasSnapData]);

  if (!group && scope === 'butler') return <Navigate to="/butler" replace />;
  if (!data) return null;
  const qKeys: Set<string> = openQuestionKeys(data);
  const mc = desktop ? null : computeMobileBoardCounts(data, now, live, tidy);
  const foundDesktop = desktop ? asks(data, now, tidy) : null;
  const a = mc ? mc.asks : (live ? foundDesktop! : { ...foundDesktop!, stuck: [] });
  const running: SnapshotTopic[] = mc ? mc.running : selectRunningTopics(data, { qKeys, now, live });
  const toneFor = (t: SnapshotTopic): ToneKey => selectTopicView(t, { qKeys, now, live }).tone;
  const wordFor = (t: SnapshotTopic): string => selectTopicView(t, { qKeys, now, live }).word;
  // 电脑上这一页保持原有平铺与口径不变；手机端与首页、底栏共享 computeMobileBoardCounts 口径
  const shape: ListShape = desktop
    ? {}
    : { layout, sort, projectOrder: order.projects, unread: mc!.unread };
  const view = topicsView(data, a, running, filter, query, toneFor, wordFor, group, shape);
  // 搜索态合并近期与更早命中进同一组（近期在前、更早在后，不单列历史分组）
  const sections: ListSection[] = q && view.sections.length === 1 && view.sections[0].key === 'found'
    ? [{ ...view.sections[0], rows: [...view.sections[0].rows, ...olderSearchRows] }]
    : view.sections;
  const chat = group ? data.topics.find((t: SnapshotTopic) => t.chat?.key === group)?.chat : undefined;
  const shaped: boolean = !desktop && !group && !q && filter === 'all';
  const verifiedLedger = ledgerQuery.isError ? null : ledgerOf(ledgerQuery.data);
  const allTotal: number = computeAllTopicsTotal({
    catalogReady: catalog.ready,
    olderTotal: catalog.olderTotal,
    catalogTotal: catalog.allTotal,
    catalogComplete: catalog.complete,
    catalogRows: catalog.rows,
    snapTopicKeys,
    ledger: verifiedLedger,
  });
  const ledgerView = deriveBoardLedgerView({
    ledger: ledgerQuery.data,
    loading: ledgerQuery.isLoading,
    error: ledgerQuery.isError,
    snapshotBoardTotal: view.counts.all,
    allTopicsTotal: allTotal,
  });
  // 「更早 N」：不筛群时用服务端准确的更早数（第一页就准，不随翻页往下掉）；筛群时只数已加载的这个群的。
  // 第一页还没回来（或出错）时不知道有几个，先不写数
  const olderTotalDisplay: number = group
    ? olderBrowseRows.length
    : countOlder(catalog.rows, snapTopicKeySet, catalog.olderTotal, catalog.complete);
  const olderCountKnown: boolean = Boolean(group) || catalog.olderTotal !== null || catalog.complete || olderBrowseRows.length > 0;
  const submit = (e: React.FormEvent): void => {
    e.preventDefault();
    if (!q) return;
    const n: number | null = topicNumberOf(q);
    if (n !== null) {
      const snapHit: SnapshotTopic | undefined = data.topics.find((x: SnapshotTopic) => x.kind === 'topic' && x.number === n);
      if (snapHit) {
        nav(`/topics/${encodeURIComponent(snapHit.key)}`);
        return;
      }
      const indexedKey: string | undefined = useTopicIndexStore.getState().byNumber.get(n);
      if (indexedKey) {
        nav(`/topics/${encodeURIComponent(indexedKey)}`);
        return;
      }
      const olderHit: ListRow | undefined = olderSearchRows.find((r: ListRow) => r.number === n);
      if (olderHit) {
        rememberTopicHint(olderHit.key, { number: olderHit.number ?? null, title: olderHit.title });
        nav(olderHit.to);
        return;
      }
    }
    nav(`/search?q=${encodeURIComponent(q)}`);
  };
  // 页头右边：其余话题按专项分组还是平铺（只在筛选“全部”、没有搜索词时有用）
  const laySwitch: React.ReactNode = shaped ? (
    <span className="tl-lay" role="radiogroup" aria-label="其余话题怎么摆">
      {LAYOUTS.map((l) => (
        <button key={l.key} type="button" role="radio" aria-checked={layout === l.key} className={layout === l.key ? 'on' : ''} onClick={() => setLayout(l.key)}>{l.label}</button>
      ))}
    </span>
  ) : undefined;
  const filters: React.ReactNode = FILTERS.map((f) => (
    <button key={f.key} type="button" role="tab" aria-selected={filter === f.key} className={filter === f.key ? 'on' : ''} onClick={() => setFilter(f.key)}>
      {f.label}
      {f.key !== 'all' && view.counts[f.key] ? <em className={f.key === 'act' ? 'wait' : ''}>{view.counts[f.key]}</em> : null}
    </button>
  ));
  const searchingMore: boolean = Boolean(q) && (q !== askedQuery || serverSearch.isFetching);
  const phonePaged: PaginatedPhoneTopics | null = !desktop && !q
    ? paginatePhoneTopics(
        sections,
        showOlderBrowse ? olderBrowseRows : [],
        showOlderBrowse ? olderTotalDisplay : 0,
        phoneLimit,
      )
    : null;
  const visibleSections: (ListSection & { totalCount?: number })[] = phonePaged ? phonePaged.sections : sections;
  const visibleOlderRows: ListRow[] = phonePaged ? phonePaged.olderRows : olderBrowseRows;
  const showOlderSection: boolean = showOlderBrowse && (
    phonePaged
      ? (visibleOlderRows.length > 0 || (phonePaged.hiddenRecent === 0 && (catalog.loading || catalog.error)))
      : (olderBrowseRows.length > 0 || catalog.loading || catalog.error || Boolean(catalog.next))
  );
  const totalRecentCount: number = sections.reduce((sum: number, s: ListSection) => sum + s.rows.length, 0);
  const handlePhoneLoadMore = (): void => {
    const nextLimit: number = phoneLimit + PHONE_TOPICS_PAGE_SIZE;
    setPhoneLimit(nextLimit);
    if (showOlderBrowse && nextLimit > totalRecentCount + olderBrowseRows.length && catalog.next && !catalog.loadingMore) {
      void loadMoreCatalog();
    }
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {group ? (
        <Head
          title={`# ${groupName(chat)}`}
          sub={`${(view.sections[0]?.rows.length ?? 0) + olderBrowseRows.length} 个话题${chat?.space === 'external' ? ' · 外部群' : chat?.space === 'personal' ? ' · 个人群' : ''}`}
          back={desktop ? undefined : '/'}
          right={chat?.open_url ? <a className="btn sm" href={chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : undefined}
        />
      ) : (
        <Head title="全部话题" sub={`${formatCount(allTotal)} 个`} back={desktop ? undefined : '/'} right={laySwitch} />
      )}
      {!desktop ? <MobileOfflineSlot /> : null}
      <div className="tl-page" ref={scroller}>
        <div className="tl-top">
          <form className="tl-search" role="search" onSubmit={submit}>
            <Search aria-hidden="true" />
            <input
              type="search"
              enterKeyHint="search"
              value={query}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              placeholder="搜索全部话题、对话或 T 号"
              aria-label="搜索全部话题"
            />
            {query ? (
              <button type="button" className="tl-clear" aria-label="清空" onClick={() => setQuery('')}>
                <X />
              </button>
            ) : null}
          </form>
          {q || group ? null : desktop ? (
            <div className="tl-filters" role="tablist" aria-label="筛选">{filters}</div>
          ) : (
            <HScroll className="tl-filters" label="筛选"><div className="tl-fl" role="tablist" aria-label="筛选">{filters}</div></HScroll>
          )}
        </div>
        {visibleSections.map((s) => (
          <Section
            key={`${filter}-${s.key}-${s.group ?? ''}`}
            s={s}
            now={now}
            root={scroller}
            phone={!desktop}
            menu={phoneRowMenu}
            emptyText={s.key === 'found' && searchingMore ? '正在搜索更多话题…' : undefined}
          />
        ))}
        {showOlderSection ? (
          <section className="tl-sec" aria-label="更早" data-testid="topics-older-section">
            <div className="tl-h">
              <span>更早</span>
              {olderCountKnown ? <b>{formatCount(olderTotalDisplay)}</b> : null}
            </div>
            {visibleOlderRows.length > 0 ? (
              <VirtualRows
                className="tl-list"
                items={visibleOlderRows}
                scroller={scroller}
                estimate={() => ROW_H}
                keyOf={(r: ListRow) => r.key}
                row={(r: ListRow, _i: number, p: RowProps | null) => (desktop ? <Row r={r} now={now} p={p} /> : <PhoneRow r={r} now={now} p={p} />)}
              />
            ) : null}
            {desktop ? (
              <div className="tl-older-foot" ref={moreRef}>
                {catalog.error ? (
                  <div className="tl-older-err">
                    <span>更早话题暂时没加载出来</span>
                    <button
                      type="button"
                      className="tl-older-btn short"
                      data-testid="topics-older-retry"
                      onClick={() => void retryCatalog('user')}
                    >
                      再试一次
                    </button>
                  </div>
                ) : catalog.loading || catalog.loadingMore ? (
                  <span className="tl-older-hint">正在载入更早话题…</span>
                ) : catalog.next ? (
                  <button
                    type="button"
                    className="tl-older-btn short"
                    data-testid="topics-older-more"
                    onClick={() => void loadMoreCatalog()}
                  >
                    载入更多
                  </button>
                ) : null}
              </div>
            ) : catalog.error ? (
              <div className="tl-older-foot">
                <div className="tl-older-err">
                  <span>更早话题暂时没加载出来</span>
                  <button
                    type="button"
                    className="tl-older-btn short"
                    data-testid="topics-older-retry"
                    onClick={() => void retryCatalog('user')}
                  >
                    再试一次
                  </button>
                </div>
              </div>
            ) : null}
          </section>
        ) : null}
        {phonePaged && (phonePaged.totalHidden > 0 || phoneLimit > PHONE_TOPICS_PAGE_SIZE || (showOlderBrowse && Boolean(catalog.next))) ? (
          <div className="tl-phone-pager" data-testid="topics-phone-pager">
            {phonePaged.totalHidden > 0 || (showOlderBrowse && Boolean(catalog.next)) ? (
              <button
                type="button"
                className="tl-phone-more"
                data-testid="topics-phone-load-more"
                disabled={catalog.loadingMore}
                onClick={handlePhoneLoadMore}
              >
                {catalog.loadingMore
                  ? '正在载入更多…'
                  : phonePaged.totalHidden > 0
                    ? `加载更多（还有 ${formatCount(phonePaged.totalHidden)} 个）`
                    : '加载更多'}
              </button>
            ) : null}
            {phoneLimit > PHONE_TOPICS_PAGE_SIZE ? (
              <button
                type="button"
                className="tl-phone-collapse short"
                data-testid="topics-phone-collapse"
                onClick={() => {
                  setPhoneLimit(PHONE_TOPICS_PAGE_SIZE);
                  scroller.current?.scrollTo({ top: 0 });
                }}
              >
                收起
              </button>
            ) : null}
          </div>
        ) : null}
        {q ? (
          <Link className="tl-deep" to={`/search?q=${encodeURIComponent(q)}`}>
            <Search aria-hidden="true" />在对话正文里搜「{q}」
          </Link>
        ) : null}
        {!q && !group ? (
          <TopicsLedgerFooter
            view={ledgerView}
            retrying={ledgerQuery.isFetching}
            defaultOpen={loc.hash === '#ledger' || ledgerView.alertCount > 0}
            onRetry={() => void ledgerQuery.refetch()}
          />
        ) : null}
      </div>
    </div>
  );
};
export default TopicsPage;
