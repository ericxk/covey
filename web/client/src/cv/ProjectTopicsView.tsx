import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronLeft, MoreHorizontal, Plus, Search, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import type { ProjectCatalogResult } from '@client/src/hooks/use-catalog';
import { useCatalogNumber } from '@client/src/hooks/use-workbench';
import type { ProjectTopicCounts } from '@client/src/data/catalogData';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { openPhoneAction } from './actions';
import { rememberTopicHint } from './archiveFetchState';
import {
  briefLookupNumber,
  briefOlderSearch,
  olderCatalogNote,
  plainPreview,
  type BriefOlderSearch,
  type OlderCatalogNote,
} from './briefOne';
import { fmtDur, shortWhen } from './format';
import { groupTag } from './groups';
import { type ToneKey } from './lib';
import { TopicBadge } from './RoleAvatar';
import { Dot, useTick } from './ui';
import {
  compareTopicsByRecent,
  compareTopicsByViewStatus,
  selectTopicDelivery,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import { matches } from './topicsList';

type ProjTopicFilter = 'all' | 'act' | 'running' | 'result' | 'done';

const PROJ_TOPIC_FILTERS: readonly { key: ProjTopicFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'act', label: '要处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
  { key: 'done', label: '做完' },
];

const ROW_ESTIMATE = 74;

interface ProjTopicItem {
  topic: SnapshotTopic;
  view: SelectedTopicView;
  preview: string;
}

/** 专项主页「话题」子页（/projects/:key/topics，桌面手机统一）：状态筛选、按号直查、完整近期子话题与按需载入更早话题 */
export const ProjectTopicsView: React.FC<{
  project: SnapshotProject;
  base?: string;
  topics: readonly SnapshotTopic[];
  qKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  live: boolean;
  desktop: boolean;
  canNewHere: boolean;
  newTo: string;
  counts: ProjectTopicCounts;
  displayTopicTotal: number;
  catalog: ProjectCatalogResult;
}> = ({
  project,
  base,
  topics,
  qKeys,
  stoppedKeys,
  live,
  desktop,
  canNewHere,
  newTo,
  counts,
  displayTopicTotal,
  catalog,
}) => {
  const now: number = useTick(30000);
  const paneActive: boolean = usePaneActive();
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const [filter, setFilter] = useState<ProjTopicFilter>('all');
  const [query, setQuery] = useState<string>('');
  const [askedQuery, setAskedQuery] = useState<string>('');

  useEffect(() => {
    if (!paneActive) return undefined;
    const id: number = window.setTimeout(() => setAskedQuery(query), 250);
    return () => window.clearTimeout(id);
  }, [query, paneActive]);

  const lookupNumber: number | null = useMemo(
    () => (paneActive && askedQuery === query ? briefLookupNumber(askedQuery, topics, counts.olderRows) : null),
    [paneActive, askedQuery, query, topics, counts.olderRows],
  );
  const byNumber = useCatalogNumber(lookupNumber, project.key);

  const items: ProjTopicItem[] = useMemo(() => {
    const opts = { qKeys, stoppedKeys, now, live };
    const sorted: SnapshotTopic[] = [...topics].sort((a: SnapshotTopic, b: SnapshotTopic) => (
      compareTopicsByViewStatus(a, b, opts) || compareTopicsByRecent(a, b, opts)
    ));
    return sorted.map((topic: SnapshotTopic): ProjTopicItem => {
      const view: SelectedTopicView = selectTopicView(topic, opts);
      const body: string = plainPreview(topic.latest || '') || topic.progress?.phase || '';
      const gt: string = groupTag(topic);
      const preview: string = [gt, body].filter(Boolean).join(' · ');
      return { topic, view, preview };
    });
  }, [topics, qKeys, stoppedKeys, now, live]);

  const filterCounts = useMemo(() => {
    let act = 0;
    let running = 0;
    let result = 0;
    let done = 0;
    for (const it of items) {
      if (it.view.pressing) act += 1;
      if (it.view.doing || it.view.queued) running += 1;
      if (it.view.unreadResult) result += 1;
      if (it.view.finished || it.view.cancelled) done += 1;
    }
    return { all: displayTopicTotal, act, running, result, done };
  }, [items, displayTopicTotal]);

  const trimmedQuery: string = query.trim();
  const filteredItems: ProjTopicItem[] = useMemo(() => {
    return items.filter((it: ProjTopicItem) => {
      if (trimmedQuery && !matches(it.topic, trimmedQuery)) return false;
      if (filter === 'act') return it.view.pressing;
      if (filter === 'running') return it.view.doing || it.view.queued;
      if (filter === 'result') return it.view.unreadResult;
      if (filter === 'done') return it.view.finished || it.view.cancelled;
      return true;
    });
  }, [items, filter, trimmedQuery]);

  const olderKnownTotal: number = Math.max(counts.olderTotal, project.older_topic_count ?? 0);
  const olderFound: BriefOlderSearch = useMemo(
    () => briefOlderSearch({
      query: trimmedQuery,
      loaded: counts.olderRows,
      byNumber,
      projectKey: project.key,
      recent: topics,
      hasMore: catalog.hasMore,
      status: catalog.status,
      moreFailed: catalog.moreFailed,
    }),
    [trimmedQuery, counts.olderRows, byNumber, project.key, topics, catalog.hasMore, catalog.status, catalog.moreFailed],
  );
  const olderRows: readonly TopicCatalogRow[] = trimmedQuery ? olderFound.rows : counts.olderRows;
  const olderRemaining: number = catalog.countSure ? Math.max(0, olderKnownTotal - counts.olderRows.length) : 0;
  const olderNote: OlderCatalogNote | null = olderCatalogNote(catalog.status, catalog.moreFailed);
  const showOlderBlock: boolean = (filter === 'all' || filter === 'done') && (
    olderKnownTotal > 0
    || counts.olderRows.length > 0
    || catalog.hasMore
    || catalog.status !== 'ready'
  );
  const showSearch: boolean = topics.length > 5 || displayTopicTotal > 5;
  const showInlineNew: boolean = !desktop && canNewHere;
  const briefUrl: string = base ? `${base}/brief` : `/projects/${encodeURIComponent(project.key)}/brief`;
  const logoChars: number = useMemo(() => {
    let most = 4;
    for (const t of topics) {
      if (t.number) most = Math.max(most, String(t.number).length + 1);
    }
    for (const r of olderRows) {
      if (r.number) most = Math.max(most, String(r.number).length + 1);
    }
    return most;
  }, [topics, olderRows]);

  const renderTopicRow = (it: ProjTopicItem, _idx: number, p: RowProps | null): React.ReactNode => {
    const { topic: t, view: v, preview } = it;
    const tone: ToneKey = v.tone;
    const dv = selectTopicDelivery(t, { tone });
    const sec: number | null = (v.doing || v.stuck) && t.running?.started_at ? Math.max(0, now - t.running.started_at) : null;
    const statusText: string = sec ? fmtDur(sec, false) : (v.live || v.unreadResult ? v.word : shortWhen(t.updated_at, now));
    return (
      <div ref={p?.ref} data-index={p?.['data-index']} className="m-pjt-card" data-testid={`project-topic-row-${t.number ? `T${t.number}` : t.key}`}>
        <Link to={`/topics/${encodeURIComponent(t.key)}`} className="m-pjt-row">
          {desktop ? (
            <>
              <span className="m-pjt-lead" aria-hidden="true">
                {v.live || v.unreadResult ? <Dot tone={tone} /> : <span className="m-pjt-dot-sp" />}
                <TopicBadge number={t.number} />
              </span>
              <span className="m-pjt-body">
                <span className="m-pjt-top">
                  <b className="m-pjt-title">{t.title}</b>
                  <span className={`m-pjt-st short tone-${tone}`}>{statusText}</span>
                </span>
                {dv.phase || preview ? (
                  <span className="m-pjt-sub">
                    {dv.phase ? (
                      <span className={`m-del-tag short tone-${dv.phaseTone}${dv.held ? ' is-held' : ''}${dv.measured === false ? ' is-unmeasured' : ''}`}>
                        {dv.phase}
                      </span>
                    ) : null}
                    {preview ? <span className="m-pjt-prev">{preview}</span> : null}
                  </span>
                ) : null}
              </span>
            </>
          ) : (
            <span className="m-pjt-body">
              <span className="m-pjt-top">
                <b className="m-pjt-title">{t.title}</b>
              </span>
              <span className="m-pjt-meta">
                {v.live || v.unreadResult ? <Dot tone={tone} /> : null}
                <TopicBadge number={t.number} />
                <span className={`m-pjt-st short tone-${tone}`}>{statusText}</span>
                {dv.phase ? (
                  <span className={`m-del-tag short tone-${dv.phaseTone}${dv.held ? ' is-held' : ''}${dv.measured === false ? ' is-unmeasured' : ''}`}>
                    {dv.phase}
                  </span>
                ) : null}
              </span>
              {preview ? (
                <span className="m-pjt-sub">
                  <span className="m-pjt-prev">{preview}</span>
                </span>
              ) : null}
            </span>
          )}
        </Link>
        {!desktop ? (
          <button
            type="button"
            className="m-row-more"
            aria-label={`${t.title} 更多操作`}
            onClick={() => openPhoneAction({ kind: 'topic', topic: t })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        ) : null}
      </div>
    );
  };

  return (
    <div
      ref={scrollerRef}
      className={`scroll m-pjt-page${desktop ? ' is-desktop' : ''}`}
      style={{ '--tw': logoChars } as React.CSSProperties}
      data-testid="project-topics-page"
    >
      <div className="m-pjt-inner">
        {desktop ? (
          <div className="m-pjt-dhead" data-testid="project-topics-desktop-head">
            <div className="m-pjt-dtitle">
              <h2>全部话题</h2>
              <span className="m-pjt-dtotal short">{displayTopicTotal}</span>
            </div>
            <Link to={briefUrl} replace className="m-pjt-back short" data-testid="project-topics-back-brief">
              <ChevronLeft aria-hidden="true" />
              <span>返回简报</span>
            </Link>
          </div>
        ) : null}
        <div className="m-pjt-ctrl">
          {showSearch || showInlineNew ? (
            <div className={`m-pjt-toprow${showSearch ? '' : ' is-btn-only'}`}>
              {showSearch ? (
                <div className="m-proj-search m-pjt-search">
                  <Search aria-hidden="true" />
                  <input
                    type="search"
                    value={query}
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
                    placeholder="搜本专项话题或 T 号"
                    aria-label="搜索本专项话题"
                    data-testid="project-topics-search"
                  />
                  {query ? (
                    <button
                      type="button"
                      className="m-proj-search-x"
                      aria-label="清空搜索"
                      onClick={() => setQuery('')}
                    >
                      <X aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              ) : null}
              {showInlineNew ? (
                <Link to={newTo} className="btn pri m-pjt-new" data-testid="project-topics-new-btn">
                  <Plus aria-hidden="true" />
                  <span>新建话题</span>
                </Link>
              ) : null}
            </div>
          ) : null}
        <div className="m-pjt-bar">
          <div className="m-pjt-filters" role="tablist" aria-label="话题状态筛选" data-hscroll="">
            {PROJ_TOPIC_FILTERS.map((f) => {
              const n: number = filterCounts[f.key];
              const on: boolean = filter === f.key;
              return (
                <button
                  key={f.key}
                  type="button"
                  role="tab"
                  aria-selected={on}
                  className={`m-flt${on ? ' is-on' : ''}`}
                  data-testid={`project-topics-filter-${f.key}`}
                  onClick={() => setFilter(f.key)}
                >
                  <span>{f.label}</span>
                  {n > 0 ? <span className="m-flt-n short">{n}</span> : null}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      <section className="m-pjt-list-sec" aria-label="专项子话题">
        {filteredItems.length > 0 ? (
          <VirtualRows
            items={filteredItems}
            scroller={scrollerRef}
            estimate={() => ROW_ESTIMATE}
            keyOf={(it: ProjTopicItem) => it.topic.key}
            gap={8}
            className="m-feed-virt"
            min={24}
            overscan={6}
            row={renderTopicRow}
          />
        ) : !showOlderBlock || (olderKnownTotal === 0 && olderRows.length === 0) ? (
          <div className="m-lobby-empty" data-testid="project-topics-empty">
            <b>{trimmedQuery ? '没有找到匹配的话题' : filter === 'all' ? '这个专项还没有话题' : '当前筛选下没有话题'}</b>
            <span>
              {trimmedQuery
                ? '换个关键词试试，或清空搜索查看全部。'
                : filter === 'all'
                  ? '点下方按钮新建话题，或切到「负责人」直接交代任务。'
                  : '切回「全部」可查看本专项所有话题。'}
            </span>
            <div className="m-empty-acts">
              {trimmedQuery ? (
                <button type="button" className="btn m-empty-cta" onClick={() => setQuery('')}>清空搜索</button>
              ) : filter !== 'all' ? (
                <button type="button" className="btn m-empty-cta" onClick={() => setFilter('all')}>查看全部</button>
              ) : canNewHere ? (
                <Link to={newTo} className="btn pri m-empty-cta">
                  <Plus aria-hidden="true" />
                  <span>新建话题</span>
                </Link>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>

      {showOlderBlock ? (
        <section className="m-pjt-older" aria-label="更早话题" data-testid="project-topics-older">
          <div className="m-home-sech m-home-sech-in">
            <h2>更早话题</h2>
            {olderKnownTotal > 0 ? <em className="m-home-sec-n short">{olderKnownTotal}</em> : null}
          </div>
          {olderRows.length > 0 ? (
            <div className="m-feed-virt">
              {olderRows.map((r: TopicCatalogRow) => {
                const hint = { number: r.number, title: r.title };
                return (
                  <div key={r.key} className="m-pjt-card is-older">
                    <Link
                      to={`/topics/${encodeURIComponent(r.key)}`}
                      className="m-pjt-row"
                      state={{ topicHint: hint }}
                      data-topic-number={r.number ? String(r.number) : undefined}
                      data-topic-title={r.title || undefined}
                      onClick={() => rememberTopicHint(r.key, hint)}
                    >
                      {desktop ? (
                        <>
                          <span className="m-pjt-lead" aria-hidden="true">
                            <span className="m-pjt-dot-sp" />
                            <TopicBadge number={r.number} />
                          </span>
                          <span className="m-pjt-body">
                            <span className="m-pjt-top">
                              <b className="m-pjt-title">{r.title || (r.number ? `T${r.number}` : '话题')}</b>
                              {r.at ? <span className="m-pjt-st short">{shortWhen(r.at, now)}</span> : null}
                            </span>
                            {r.essence ? (
                              <span className="m-pjt-sub">
                                <span className="m-pjt-prev">{r.essence}</span>
                              </span>
                            ) : null}
                          </span>
                        </>
                      ) : (
                        <span className="m-pjt-body">
                          <span className="m-pjt-top">
                            <b className="m-pjt-title">{r.title || (r.number ? `T${r.number}` : '话题')}</b>
                          </span>
                          <span className="m-pjt-meta">
                            <TopicBadge number={r.number} />
                            {r.at ? <span className="m-pjt-st short">{shortWhen(r.at, now)}</span> : null}
                          </span>
                          {r.essence ? (
                            <span className="m-pjt-sub">
                              <span className="m-pjt-prev">{r.essence}</span>
                            </span>
                          ) : null}
                        </span>
                      )}
                    </Link>
                  </div>
                );
              })}
            </div>
          ) : null}
          <div className="m-pjt-older-foot">
            {trimmedQuery && olderFound.cut > 0 ? (
              <span className="m-pjt-older-hint">更早话题里还有 {olderFound.cut} 个匹配未列出，输得再具体一点</span>
            ) : null}
            {catalog.status === 'loading' || catalog.loadingMore ? (
              <span className="m-pjt-older-hint">正在载入更早话题…</span>
            ) : (catalog.status === 'failed' || catalog.moreFailed) && olderNote ? (
              <div className="m-pjt-older-err">
                <span>{olderNote.text}</span>
                <button
                  type="button"
                  className="btn m-pjt-older-btn"
                  data-testid="project-topics-older-retry"
                  onClick={catalog.retry}
                >
                  再试一次
                </button>
              </div>
            ) : catalog.hasMore ? (
              <button
                type="button"
                className="btn m-pjt-older-btn"
                data-testid="project-topics-load-older"
                onClick={catalog.loadMore}
              >
                {trimmedQuery && !olderFound.done
                  ? '继续搜索更早话题'
                  : olderRemaining > 0
                    ? `载入更早话题（还有 ${olderRemaining} 个）`
                    : '载入更多更早话题'}
              </button>
            ) : olderRemaining > 0 && catalog.status === 'unavailable' ? (
              <span className="m-pjt-older-hint">当前服务暂不支持拉取更早话题索引</span>
            ) : null}
          </div>
        </section>
      ) : null}
      </div>
    </div>
  );
};
