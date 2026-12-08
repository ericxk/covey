import React, { useMemo, useRef, useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { ChevronDown, ChevronRight, Pin, Plus, Search, Settings } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { openPhoneAction, useActionCaps } from './actions';
import { shortWhen } from './format';
import { groupTo } from './groups';
import { buildMobileLobby, LOBBY_FILTERS, type LobbyFeedItem, type LobbyFilter, type LobbyPinnedItem } from './mobileLobby';
import { topicColor } from './look.gen';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { Dot, useTick } from './ui';
import { topicPath } from './topicsList';
import './m/lobby-history.css';

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;

/** 长按 500ms 唤起手机公共操作面板（与桌面右键菜单共享 cv/actions.ts） */
function useRowLongPress(onFire: (() => void) | null) {
  const timer = useRef<number>(0);
  const start = useRef<{ x: number; y: number } | null>(null);
  const fired = useRef<boolean>(false);
  const clear = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
    start.current = null;
  };
  return {
    onTouchStart: (e: React.TouchEvent): void => {
      if (!onFire) return;
      const t = e.touches[0];
      if (!t) return;
      fired.current = false;
      start.current = { x: t.clientX, y: t.clientY };
      timer.current = window.setTimeout(() => {
        timer.current = 0;
        fired.current = true;
        onFire();
      }, LONG_PRESS_MS);
    },
    onTouchMove: (e: React.TouchEvent): void => {
      const s = start.current;
      const t = e.touches[0];
      if (!s || !t) return;
      if (Math.abs(t.clientX - s.x) > LONG_PRESS_SLOP || Math.abs(t.clientY - s.y) > LONG_PRESS_SLOP) clear();
    },
    onTouchEnd: clear,
    onTouchCancel: clear,
    onClick: (e: React.MouseEvent): void => {
      if (fired.current) {
        fired.current = false;
        e.preventDefault();
      }
    },
  };
}

const PinnedRow: React.FC<{ item: LobbyPinnedItem }> = ({ item }) => {
  const press = useRowLongPress(() => openPhoneAction({ kind: 'topic', topic: item.topic }));
  return (
    <Link
      to={item.to}
      className="m-pin-row"
      data-testid={`pin-row-${item.number ? `T${item.number}` : item.key}`}
      {...press}
    >
      {item.number ? <TopicBadge number={item.number} /> : null}
      <span className="m-pin-title">{item.title}</span>
      <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span>
    </Link>
  );
};

const FeedRow: React.FC<{ item: LobbyFeedItem; now: number }> = ({ item, now }) => {
  const press = useRowLongPress(
    item.kind === 'butler'
      ? () => openPhoneAction({ kind: 'butler' })
      : item.kind === 'project' && item.project
        ? () => openPhoneAction({ kind: 'project', project: item.project! })
        : item.kind === 'topic' && item.topic
          ? () => openPhoneAction({ kind: 'topic', topic: item.topic! })
          : null,
  );
  const timeText: string = item.at ? shortWhen(item.at, now) : '';
  const tc: string | null = item.kind === 'topic' ? topicColor(item.number) : null;
  return (
    <Link
      to={item.to}
      className="m-feed-row"
      data-testid={`lobby-row-${item.kind === 'topic' && item.number ? `T${item.number}` : item.key}`}
      {...press}
    >
      {item.avatar ? (
        <span className="m-av-wrap">
          <RoleAvatar name={item.avatar} size={40} zoomLabel={item.name} />
        </span>
      ) : (
        <span
          className={`m-av-topic-mark${tc ? ' has-tc' : ''}`}
          style={tc ? ({ '--tc': tc } as React.CSSProperties) : undefined}
          aria-hidden="true"
        >
          <Dot tone={item.tone} />
          {item.number ? <span className="m-av-topic-code">T{item.number}</span> : null}
        </span>
      )}
      <div className="m-row-body">
        <div className="m-row-top">
          <div className="m-row-title">{item.name}</div>
          {timeText ? <span className="m-row-time short">{timeText}</span> : null}
        </div>
        <div className="m-row-sub">
          <span className="m-row-preview">{item.preview}</span>
          <span className="m-row-tail">
            <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span>
            {item.unread > 0 ? (
              <span className="m-unread short" aria-label={`${item.unread} 条待看`}>
                {item.unread > 99 ? '99+' : item.unread}
              </span>
            ) : null}
          </span>
        </div>
      </div>
    </Link>
  );
};

/** 手机一级「消息」大厅（暖石纸感通底 + 发丝细分割线）：顶部状态与新建/搜索/设置、5 档筛选（含专项直达）、去看板轻条、置顶去重区与全量会话流 */
const MobileLobbyPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const { data: settings } = useSettings();
  const caps = useActionCaps();
  const pend = usePending();
  const upMark: string = useUpgradeMark();
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();
  const [earlierOpen, setEarlierOpen] = useState<boolean>(false);
  const [groupsOpen, setGroupsOpen] = useState<boolean>(false);

  const rawFilter: string = params.get('f') ?? 'all';
  const filter: LobbyFilter = LOBBY_FILTERS.some((f) => f.key === rawFilter) ? (rawFilter as LobbyFilter) : 'all';
  const setFilter = (next: LobbyFilter): void => {
    const sp = new URLSearchParams(params);
    if (next === 'all') sp.delete('f');
    else sp.set('f', next);
    setParams(sp, { replace: true });
  };

  const view = useMemo(
    () => (snap ? buildMobileLobby(snap, now, live, filter, undefined, tidy) : null),
    [snap, now, live, filter, tidy],
  );

  // 桌面访问 /lobby 直接回到主工作台看板
  if (desktop) return <Navigate to="/" replace />;
  if (!view) return null;

  const { counts, filterCounts, pinned, feed, earlierProjects, groups } = view;
  const showNew: boolean = settings?.data ? caps.canLaunch : true;
  const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
  const settingsAria: string = hasSettingsDot
    ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
    : '设置';

  const headerSub: string = counts.actTotal || counts.runningCount
    ? `${counts.actTotal} 要处理 · ${counts.runningCount} 在做`
    : counts.unreadResults
      ? `${counts.unreadResults} 个有结果`
      : '暂无待处理';

  const noticeParts: string[] = [];
  if (counts.waitingCount > 0) noticeParts.push(`${counts.waitingCount} 件事等你拍板`);
  if (counts.stoppedAndStuckCount > 0) noticeParts.push(`${counts.stoppedAndStuckCount} 件停住或可能卡住`);

  const filterCount = (k: LobbyFilter): number => {
    if (k === 'projects') return filterCounts.projects;
    if (k === 'waiting') return filterCounts.waiting;
    if (k === 'running') return filterCounts.running;
    if (k === 'result') return filterCounts.result;
    return 0;
  };
  const headFeed: LobbyFeedItem[] = filter === 'all' ? feed.filter((item: LobbyFeedItem) => item.kind !== 'topic') : [];
  const topicFeed: LobbyFeedItem[] = filter === 'all' ? feed.filter((item: LobbyFeedItem) => item.kind === 'topic') : [];

  return (
    <div className="m-lobby-page" data-screen="mobile-lobby" data-testid="mobile-lobby">
      <header className="m-hdr">
        <div className="m-hdr-left">
          <h1 className="m-hdr-title">消息</h1>
          <span className="m-hdr-sub">{headerSub}</span>
        </div>
        <div className="m-hdr-right">
          <Link to="/search" className="m-ico-btn" aria-label="搜索" data-testid="mobile-lobby-search">
            <Search aria-hidden="true" />
          </Link>
          {showNew ? (
            <Link to="/new" className="m-ico-btn" aria-label="新建话题" data-testid="mobile-new-topic">
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
          <Link to="/settings" className="m-ico-btn m-settings-btn" aria-label={settingsAria} data-testid="mobile-settings-btn">
            <Settings aria-hidden="true" />
            {hasSettingsDot ? (
              <span className="m-settings-dot" data-testid="mobile-settings-dot" aria-hidden="true">
                {pend.total > 0 ? (pend.total > 99 ? '99+' : pend.total) : ''}
              </span>
            ) : null}
          </Link>
        </div>
      </header>

      <div className="m-filter-row" role="tablist" aria-label="消息筛选">
        {LOBBY_FILTERS.map((f) => {
          const n: number = filterCount(f.key);
          const on: boolean = filter === f.key;
          return (
            <button
              key={f.key}
              type="button"
              role="tab"
              aria-selected={on}
              className={`m-flt${on ? ' is-on' : ''}`}
              data-lobby-filter={f.key}
              onClick={() => setFilter(f.key)}
            >
              <span>{f.label}</span>
              {f.key !== 'all' && n > 0 ? <span className="m-flt-n short">{n}</span> : null}
            </button>
          );
        })}
      </div>

      <div className="m-scroll m-scroll-with-tabs" data-testid="mobile-lobby-scroll">
        {filter === 'all' && counts.actTotal > 0 ? (
          <Link to="/" className="m-lobby-notice" data-testid="lobby-go-board">
            <span className="m-lobby-notice-txt">{noticeParts.join(' · ')}</span>
            <span className="m-lobby-notice-go short">
              去看板
              <ChevronRight aria-hidden="true" />
            </span>
          </Link>
        ) : null}

        {filter === 'all' && pinned.length > 0 ? (
          <>
            <section className="m-pinned-stack" aria-label="置顶" data-testid="lobby-pinned">
              <div className="m-sec-hd">
                <Pin aria-hidden="true" />
                <span>置顶</span>
                <span>{pinned.length}</span>
              </div>
              {pinned.map((p: LobbyPinnedItem) => (
                <PinnedRow key={p.key} item={p} />
              ))}
            </section>
            <div className="m-band-sep" aria-hidden="true" />
          </>
        ) : null}

        {filter === 'projects' ? (
          <>
            <div className="m-proj-tab-head" data-testid="lobby-projects-head">
              <span className="m-proj-tab-sum">
                {feed.length > 0 ? `活跃 ${feed.length} 个` : '当前没有活跃专项'}
                {earlierProjects.length > 0 ? ` · 历史 ${earlierProjects.length} 个` : ''}
              </span>
              <Link to="/projects" className="m-proj-all-link short" data-testid="lobby-all-projects-link">
                专项一览
                <ChevronRight aria-hidden="true" />
              </Link>
            </div>
            <section className="m-feed" aria-label="专项列表" data-testid="lobby-feed">
              {feed.length > 0 ? (
                <>
                  <div className="m-sec-hd">
                    <span>活跃专项</span>
                    <span>{feed.length}</span>
                  </div>
                  {feed.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)}
                </>
              ) : null}
              {earlierProjects.length > 0 ? (
                <section className="m-proj-hist m-proj-hist-open" aria-label="历史专项" data-testid="lobby-earlier-projects">
                  <div className="m-sec-hd">
                    <span>历史专项</span>
                    <span>{earlierProjects.length}</span>
                  </div>
                  {earlierProjects.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)}
                </section>
              ) : null}
              {feed.length === 0 && earlierProjects.length === 0 ? (
                <div className="m-lobby-empty">
                  <b>还没有专项</b>
                  <span>向管家交代长期任务会自动建立专项，也可去专项一览整理现有话题。</span>
                </div>
              ) : null}
            </section>
          </>
        ) : filter === 'all' ? (
          <section className="m-feed" aria-label="会话列表" data-testid="lobby-feed">
            {headFeed.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)}
            {earlierProjects.length > 0 ? (
              <div className="m-proj-hist" data-testid="lobby-earlier-projects">
                <div className="m-proj-hist-bar">
                  <button
                    type="button"
                    className="m-proj-hist-btn"
                    aria-expanded={earlierOpen}
                    data-testid="lobby-toggle-earlier"
                    onClick={() => setEarlierOpen((v: boolean) => !v)}
                  >
                    {earlierOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                    <span>历史专项</span>
                    <span className="m-proj-hist-n short">{earlierProjects.length}</span>
                  </button>
                  <Link to="/projects" className="m-proj-all-link short" data-testid="lobby-all-projects-link">
                    全部专项
                    <ChevronRight aria-hidden="true" />
                  </Link>
                </div>
                {earlierOpen ? (
                  <div className="m-proj-hist-list">
                    {earlierProjects.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)}
                  </div>
                ) : null}
              </div>
            ) : null}
            {topicFeed.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)}
            {feed.length === 0 && earlierProjects.length === 0 ? (
              <div className="m-lobby-empty">
                <b>还没有会话</b>
                <span>点右上角「+」新建话题，或在飞书里给 Covey 发一句话。</span>
              </div>
            ) : null}
          </section>
        ) : (
          <section className="m-feed" aria-label="会话列表" data-testid="lobby-feed">
            {feed.length > 0 ? (
              feed.map((item: LobbyFeedItem) => <FeedRow key={item.key} item={item} now={now} />)
            ) : (
              <div className="m-lobby-empty">
                <b>当前筛选下没有会话</b>
                <span>切回「全部」可查看所有会话。</span>
              </div>
            )}
          </section>
        )}

        {filter === 'all' && groups.length > 0 ? (
          <section className="m-fold-sec" aria-label="群聊" data-testid="lobby-groups">
            <button
              type="button"
              className="m-fold-hd"
              aria-expanded={groupsOpen}
              data-testid="lobby-toggle-groups"
              onClick={() => setGroupsOpen((v: boolean) => !v)}
            >
              <span>群聊（{groups.length}）</span>
              {groupsOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            </button>
            {groupsOpen ? (
              <div className="m-feed">
                {groups.map((g) => (
                  <Link key={g.key} to={groupTo(g.key)} className="m-pin-row">
                    <span className="m-tcode short">#</span>
                    <span className="m-pin-title">{g.name}</span>
                    <span className="m-row-time short">{g.topics.length} 个话题</span>
                  </Link>
                ))}
              </div>
            ) : null}
          </section>
        ) : null}

        {filter === 'result' && counts.unreadResults > 0 ? (
          <div className="m-lobby-foot-link">
            <Link to={topicPath(counts.unread[0])} className="m-foot-go">打开最新有结果话题 ›</Link>
          </div>
        ) : null}
      </div>
    </div>
  );
};

export default MobileLobbyPage;
