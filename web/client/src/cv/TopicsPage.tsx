import React, { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Search, Sparkles, X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { prefetchTurns, useSnapshot, useTidy } from '@client/src/hooks/use-workbench';
import { Head } from './Shell';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Dot, useTick } from './ui';
import { pref, setPref, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { listTone } from './topicText';
import { asks } from './projectData';
import { sinceWords } from './statusGroups';
import { FILTERS, topicsView, type ListRow, type ListSection, type TopicFilter } from './topicsList';

/** 行首状态点只画要你处理、告诉你一声和在做的（同侧栏话题行）：做完、空闲、排队、已停止的灰点不带信息 */
const LOUD: ReadonlySet<string> = new Set<string>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 一页先画多少行，滚到底再接着画（话题能有几百个，快照每秒一刷） */
const PAGE = 60;

const Row: React.FC<{ r: ListRow; now: number }> = React.memo(function Row({ r, now }) {
  const qc = useQueryClient();
  const warm = r.kind === 'topic' ? () => prefetchTurns(qc, r.key) : undefined;
  const tone = r.tone as ToneKey;
  return (
    <Link to={r.to} className={`tl-row${r.unseen ? ' unseen' : ''}`} onTouchStart={warm} onMouseEnter={warm}>
      {r.kind === 'topic' ? (
        <span className="a-tlogo tl-logo">
          <span className="tl-in">
            <TopicBadge number={r.number} />
            {LOUD.has(tone) ? <Dot tone={tone} /> : null}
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
        <span className="tl-s">{r.sub}</span>
      </span>
      <span className="tl-m">
        {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
        {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
      </span>
    </Link>
  );
});

/** 一组：组名一行，下面一行一个；行多时先画 PAGE 行，滚到附近再画（IntersectionObserver） */
const Section: React.FC<{ s: ListSection; now: number; root: React.RefObject<HTMLDivElement> }> = ({ s, now, root }) => {
  const [shown, setShown] = useState<number>(PAGE);
  const more = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el: HTMLDivElement | null = more.current;
    if (!el || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver((es: IntersectionObserverEntry[]) => {
      if (es.some((e: IntersectionObserverEntry) => e.isIntersecting)) setShown((n: number) => n + PAGE);
    }, { root: root.current, rootMargin: '0px 0px 400px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [root, shown, s.rows.length]);
  return (
    <section className="tl-sec" aria-label={s.label}>
      <div className="tl-h">
        <span>{s.label}</span>
        <b>{s.rows.length}</b>
      </div>
      {s.rows.length ? (
        <div className="tl-list">
          {s.rows.slice(0, shown).map((r: ListRow) => <Row key={r.key} r={r} now={now} />)}
        </div>
      ) : (
        <p className="tl-empty">{s.key === 'act' ? '没有要你处理的' : s.key === 'running' ? '现在没有在做的' : s.key === 'found' ? '标题和 T 号里没找到' : '没有'}</p>
      )}
      {s.rows.length > shown ? (
        <div ref={more} className="tl-more">
          <button type="button" onClick={() => setShown(shown + PAGE)}>还有 {s.rows.length - shown} 个</button>
        </div>
      ) : null}
    </section>
  );
};

/** 话题页（/topics，T1022）：手机底部标签「话题」的一整页。顶上搜索和筛选，下面按组列全部话题 */
const TopicsPage: React.FC = () => {
  const { data } = useSnapshot();
  const { data: tidy } = useTidy();
  const now: number = useTick(60000);
  const nav = useNavigate();
  const scroller = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState<string>('');
  const [filter, setFilterState] = useState<TopicFilter>(() => {
    const saved: string = pref('topics.filter', 'all');
    return FILTERS.some((f) => f.key === saved) ? (saved as TopicFilter) : 'all';
  });
  const setFilter = (f: TopicFilter): void => {
    setPref('topics.filter', f);
    setFilterState(f);
    scroller.current?.scrollTo({ top: 0 });
  };
  if (!data) return null;
  const a = asks(data, now, tidy);
  const running: SnapshotTopic[] = data.topics.filter((t: SnapshotTopic) => t.kind === 'topic' && toneOf(t) === 'running');
  const view = topicsView(data, a, running, filter, query, listTone, (t: SnapshotTopic) => toneWord(listTone(t)));
  const q: string = query.trim();
  const submit = (e: React.FormEvent): void => {
    e.preventDefault();
    if (!q) return;
    const n: number | null = topicNumberOf(q);
    const t: SnapshotTopic | undefined = n === null ? undefined : data.topics.find((x: SnapshotTopic) => x.kind === 'topic' && x.number === n);
    nav(t ? `/topics/${encodeURIComponent(t.key)}` : `/search?q=${encodeURIComponent(q)}`);
  };
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="话题" sub={`${view.counts.all} 个`} />
      <div className="tl-page" ref={scroller}>
        <div className="tl-top">
          <form className="tl-search" role="search" onSubmit={submit}>
            <Search aria-hidden="true" />
            <input
              type="search"
              enterKeyHint="search"
              value={query}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              placeholder="搜索话题、对话或 T 号"
              aria-label="搜索话题"
            />
            {query ? (
              <button type="button" className="tl-clear" aria-label="清空" onClick={() => setQuery('')}>
                <X />
              </button>
            ) : null}
          </form>
          {q ? null : (
            <div className="tl-filters" role="tablist" aria-label="筛选">
              {FILTERS.map((f) => (
                <button key={f.key} type="button" role="tab" aria-selected={filter === f.key} className={filter === f.key ? 'on' : ''} onClick={() => setFilter(f.key)}>
                  {f.label}
                  {f.key !== 'all' && view.counts[f.key] ? <em className={f.key === 'act' ? 'wait' : ''}>{view.counts[f.key]}</em> : null}
                </button>
              ))}
            </div>
          )}
        </div>
        {view.sections.map((s: ListSection) => <Section key={`${filter}-${s.key}`} s={s} now={now} root={scroller} />)}
        {q ? (
          <Link className="tl-deep" to={`/search?q=${encodeURIComponent(q)}`}>
            <Search aria-hidden="true" />在对话里搜「{q}」
          </Link>
        ) : null}
      </div>
    </div>
  );
};
export default TopicsPage;
