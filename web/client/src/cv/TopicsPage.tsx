import React, { useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Plus, Search, Sparkles, X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { hoverPrefetch, useSettings, useSnapshot, useTidy } from '@client/src/hooks/use-workbench';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { Head } from './Shell';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Dot, useTick } from './ui';
import { pref, setPref, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { listTone } from './topicText';
import { asks } from './projectData';
import { sinceWords } from './statusGroups';
import { BUTLER_FILTERS, FILTERS, topicsView, type ListRow, type ListSection, type TopicFilter } from './topicsList';
import { groupName } from './groups';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';

/** 行首状态点只画要你处理、告诉你一声和在做的（同侧栏话题行）：做完、空闲、排队、已停止的灰点不带信息 */
const LOUD: ReadonlySet<string> = new Set<string>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 一行大约多高（虚拟列表先按它排，画出来再量真的） */
const ROW_H = 61;

/** 一行。p：虚拟列表要挂在行上的量高度 ref 和序号（组里行少时不虚拟化，是 null）。手机不预取（滑动列表时手指一按就发请求） */
const Row: React.FC<{ r: ListRow; now: number; p: RowProps | null }> = React.memo(function Row({ r, now, p }) {
  const qc = useQueryClient();
  const warm = r.kind === 'topic' ? hoverPrefetch(qc, r.key) : {};
  const tone = r.tone as ToneKey;
  return (
    <Link to={r.to} className={`tl-row${r.unseen ? ' unseen' : ''}`} {...warm} {...(p ?? {})}>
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

/** 一组：组名一行，下面一行一个；行多时只画看得见的那一段（lib/virtual.tsx，整页同一个滚动区） */
const Section: React.FC<{ s: ListSection; now: number; root: React.RefObject<HTMLDivElement> }> = ({ s, now, root }) => (
  <section className="tl-sec" aria-label={s.label}>
    <div className="tl-h">
      <span>{s.label}</span>
      <b>{s.rows.length}</b>
    </div>
    {s.rows.length ? (
      <VirtualRows
        className="tl-list"
        items={s.rows}
        scroller={root}
        estimate={() => ROW_H}
        keyOf={(r: ListRow) => r.key}
        row={(r: ListRow, _i: number, p: RowProps | null) => <Row r={r} now={now} p={p} />}
      />
    ) : (
      <p className="tl-empty">{s.key === 'act' ? '没有要你处理的' : s.key === 'running' ? '现在没有在做的' : s.key === 'found' ? '标题和 T 号里没找到' : s.key === 'group' ? '这个群里还没有话题' : '还没有话题。在大厅跟管家说一句要做的事，或在飞书里发给 Covey'}</p>
    )}
  </section>
);

/** 话题页（/topics，T1022）：手机底部标签「话题」的一整页。顶上搜索和筛选，下面按组列全部话题 */
const TopicsPage: React.FC = () => {
  const { data } = useSnapshot();
  const { data: tidy } = useTidy();
  const launchOn: boolean = !!useSettings().data?.data?.launch;
  const now: number = useTick(60000);
  const nav = useNavigate();
  const scroller = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState<string>('');
  const desktop: boolean = useIsDesktop();
  // v61：/topics?group=<群的 key> 只看这个群；/topics?scope=butler 看管家全部独立话题（支持虚拟滚动）
  const [params, setParams] = useSearchParams();
  const group: string = params.get('group') ?? '';
  const scope: string = params.get('scope') ?? '';
  const butlerScope: boolean = !group && scope === 'butler';
  const activeFilters = butlerScope ? BUTLER_FILTERS : FILTERS;
  // 筛选写进链接（?f=，T1253）：刷新、分享、卡片直达都回到同一个筛选；链接里没写时用这台浏览器上次选的
  const [saved, setSaved] = useState<string>(() => pref('topics.filter', 'all'));
  const linked: string = params.get('f') ?? saved;
  const filter: TopicFilter = activeFilters.some((f) => f.key === linked) ? (linked as TopicFilter) : 'all';
  const setFilter = (f: TopicFilter): void => {
    setPref('topics.filter', f);
    setSaved(f);
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('f', f);
    setParams(next, { replace: true });
    scroller.current?.scrollTo({ top: 0 });
  };
  if (!data) return null;
  const a = asks(data, now, tidy);
  const running: SnapshotTopic[] = data.topics.filter((t: SnapshotTopic) => t.kind === 'topic' && toneOf(t) === 'running');
  const view = topicsView(data, a, running, filter, query, listTone, (t: SnapshotTopic) => toneWord(listTone(t)), group, butlerScope ? 'butler' : '');
  const chat = group ? data.topics.find((t: SnapshotTopic) => t.chat?.key === group)?.chat : undefined;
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
      {group ? (
        <Head
          title={`# ${groupName(chat)}`}
          sub={`${view.sections[0]?.rows.length ?? 0} 个话题${chat?.space === 'external' ? ' · 外部群' : chat?.space === 'personal' ? ' · 个人群' : ''}`}
          back={desktop ? undefined : '/topics'}
          right={chat?.open_url ? <a className="btn sm" href={chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : undefined}
        />
      ) : butlerScope ? (
        <Head
          title="管家话题"
          sub={`${view.counts.all} 个独立话题`}
          back="/butler"
          right={launchOn ? <Link className="btn sm pri" to="/new" data-testid="topics-butler-new-btn"><Plus aria-hidden="true" /> 新话题</Link> : undefined}
        />
      ) : (
        <Head title="话题" sub={`${view.counts.all} 个`} />
      )}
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
          {q || group ? null : (
            <div className="tl-filters" role="tablist" aria-label="筛选">
              {activeFilters.map((f) => (
                <button key={f.key} type="button" role="tab" aria-selected={filter === f.key} className={filter === f.key ? 'on' : ''} onClick={() => setFilter(f.key)}>
                  {f.label}
                  {f.key !== 'all' && view.counts[f.key] ? <em className={f.key === 'act' ? 'wait' : ''}>{view.counts[f.key]}</em> : null}
                </button>
              ))}
            </div>
          )}
        </div>
        {view.sections.map((s: ListSection) => <Section key={`${filter}-${s.key}-${s.group ?? ''}`} s={s} now={now} root={scroller} />)}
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
