/** 手机端首页与「专项」Tab 共用的树形分组组件（对齐电脑端侧栏层级与 selectGroupTopics 口径）：
 *  - 点击专项头直达 /projects/:key 负责人对话，点击管家头直达 /butler 管家对话，点击任意子话题直达 /topics/:key；
 *  - 右侧 44×44 展开箭头与组尾单入口负责原地展开/收起子话题（每组默认露全部活跃 + 补齐至 3 条近期，绝不铺全量、不并排双按钮）。 */
import React, { useMemo, useRef } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, Hash, Plus, Sparkles } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { openPhoneAction } from './actions';
import { fmtDur, shortWhen } from './format';
import { groupTo, type SideGroup } from './groups';
import { type ToneKey } from './lib';
import { STATES } from './look.gen';
import { haltWords, isHalted } from './projectData';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import {
  GROUP_EXPAND_STEP,
  isLiveTopic,
  markStoppedTopicSeen,
  selectGroupTopics,
  sortHotTopics,
  stoppedFailureSig,
} from './sideGroupTopics';
import { type SideProject } from './sideTree';
import {
  compareTopicsByRecent,
  selectProjectStatus,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import { Dot } from './ui';

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;

/** 轻高亮搜索命中片段 */
export function renderHighlighted(text: string, query: string): React.ReactNode {
  const q: string = query.trim();
  if (!q) return text;
  const idx: number = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return text;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="m-hl">{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}

/** 手机端长按 500ms 唤起公共操作抽屉 */
export function useTouchLongPress(onFire: (() => void) | null) {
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

/** 统一排序组内话题：活跃项置顶（等你 → 停住了 → 卡住 → 有结果 → 在做 → 排队），静默项按最近活动排 */
export function orderGroupTopics(
  topics: readonly SnapshotTopic[],
  opts: {
    qKeys: ReadonlySet<string>;
    stoppedKeys: ReadonlySet<string>;
    retiredStoppedKeys: ReadonlySet<string>;
    now: number;
    live: boolean;
  },
): {
  ordered: SnapshotTopic[];
  hotKeys: Set<string>;
  views: Map<string, SelectedTopicView>;
} {
  const { qKeys, stoppedKeys, retiredStoppedKeys, now, live } = opts;
  const viewOpts = { qKeys, stoppedKeys, now, live };
  const views = new Map<string, SelectedTopicView>();
  const waitingKeys = new Set<string>();
  const hotList: SnapshotTopic[] = [];
  const calmList: SnapshotTopic[] = [];
  for (const t of topics) {
    const v: SelectedTopicView = selectTopicView(t, viewOpts);
    views.set(t.key, v);
    if (v.waiting) waitingKeys.add(t.key);
    if (isLiveTopic(t, stoppedKeys, qKeys, live, retiredStoppedKeys)) {
      hotList.push(t);
    } else {
      calmList.push(t);
    }
  }
  const sortedHot: SnapshotTopic[] = sortHotTopics(hotList, waitingKeys, stoppedKeys);
  const sortedCalm: SnapshotTopic[] = [...calmList].sort((a: SnapshotTopic, b: SnapshotTopic) =>
    compareTopicsByRecent(a, b, viewOpts),
  );
  const hotKeys = new Set<string>(sortedHot.map((t: SnapshotTopic) => t.key));
  return { ordered: [...sortedHot, ...sortedCalm], hotKeys, views };
}

/** 紧凑子话题行（48px 高，左状态点 + T 号胶囊 + 单行标题，右状态词/时长/时间；点整行直进 /topics/:key 对话框） */
export const MobileTopicTreeRow: React.FC<{
  topic: SnapshotTopic;
  view: SelectedTopicView;
  calm: boolean;
  now: number;
  query?: string;
  testIdPrefix?: string;
}> = React.memo(function MobileTopicTreeRow({ topic, view, calm, now, query = '', testIdPrefix = 'mobile-topic-row' }) {
  const press = useTouchLongPress(() => openPhoneAction({ kind: 'topic', topic }));
  const tone: ToneKey = view.tone;
  const sec: number | null = (view.doing || view.stuck) && topic.running?.started_at
    ? Math.max(0, now - topic.running.started_at)
    : null;
  const rightText: string = sec
    ? fmtDur(sec, false)
    : !calm && (view.waiting || view.stopped || view.stuck || view.unreadResult || view.queued)
      ? view.word
      : shortWhen(topic.updated_at, now);
  return (
    <Link
      to={`/topics/${encodeURIComponent(topic.key)}`}
      className={`m-tree-trow${calm ? ' is-calm' : ''}`}
      data-testid={`${testIdPrefix}-${topic.number ? `T${topic.number}` : topic.key}`}
      onTouchStart={press.onTouchStart}
      onTouchMove={press.onTouchMove}
      onTouchEnd={press.onTouchEnd}
      onTouchCancel={press.onTouchCancel}
      onClick={(e: React.MouseEvent) => {
        press.onClick(e);
        if (!e.defaultPrevented && view.stopped) markStoppedTopicSeen(topic.key, stoppedFailureSig(topic));
      }}
    >
      <span className="m-tree-tdot" aria-hidden="true">
        {view.live || view.unreadResult ? <Dot tone={tone} /> : null}
      </span>
      <TopicBadge number={topic.number} />
      <span className="m-tree-tt">{renderHighlighted(topic.title, query)}</span>
      <span className={`m-tree-tst short tone-${calm ? 'idle' : tone}`}>{rightText}</span>
    </Link>
  );
});

/** 专项树卡片：头部主体直达负责人对话 /projects/:key，右侧 44×44 箭头原地展开/收起子话题（复用 selectGroupTopics） */
export const MobileProjectTreeCard: React.FC<{
  group: SideProject;
  qKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
  open: boolean;
  onToggleOpen: (key: string) => void;
  extraShown: number;
  onExpandMore: (key: string) => void;
  onCollapseMore: (key: string) => void;
  leadUnread?: number;
  canNew?: boolean;
  query?: string;
  matchedTopics?: readonly SnapshotTopic[];
  historical?: boolean;
  rowRef?: React.Ref<HTMLDivElement>;
  dataIndex?: number;
}> = ({
  group,
  qKeys,
  stoppedKeys,
  retiredStoppedKeys,
  liveOnline,
  now,
  open,
  onToggleOpen,
  extraShown,
  onExpandMore,
  onCollapseMore,
  leadUnread = 0,
  canNew = false,
  query = '',
  matchedTopics,
  historical = false,
  rowRef,
  dataIndex,
}) => {
  const { p, lead } = group;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const projStatus = selectProjectStatus(p);
  const halted: boolean = isHalted(p);
  const canNewHere: boolean = canNew && projStatus.canCreateTopic;
  const olderCount: number = p.older_topic_count ?? 0;
  const displayTotal: number = group.topics.length + olderCount;
  const trimmedQ: string = query.trim();
  const isOpen: boolean = Boolean(trimmedQ) || open;

  const { ordered, hotKeys, views } = useMemo(
    () => orderGroupTopics(group.topics, { qKeys, stoppedKeys, retiredStoppedKeys, now, live: liveOnline }),
    [group.topics, qKeys, stoppedKeys, retiredStoppedKeys, now, liveOnline],
  );

  const selection = useMemo(
    () => selectGroupTopics({ ordered, hotKeys, extraShown, activeOnly: false }),
    [ordered, hotKeys, extraShown],
  );

  const shownTopics: readonly SnapshotTopic[] = trimmedQ
    ? (matchedTopics && matchedTopics.length > 0 ? matchedTopics : selection.shown)
    : selection.shown;

  const urgentCount: number = group.waiting + group.stopped + group.stuck + (halted ? 1 : 0);
  const urgentTone: 'stopped' | 'waiting' | 'running' | null = urgentCount > 0
    ? (group.stopped > 0 || halted ? 'stopped' : 'waiting')
    : group.running > 0
      ? 'running'
      : null;
  const badgeNumber: number = urgentCount > 0 ? urgentCount : group.running;

  const leadView: SelectedTopicView | null = lead ? selectTopicView(lead, { qKeys, stoppedKeys, now, live: liveOnline }) : null;
  const leadDotTone: ToneKey | null = halted
    ? 'stopped'
    : group.leadWaiting
      ? 'waiting'
      : group.leadRunning
        ? 'running'
        : leadView?.unreadResult || leadUnread > 0
          ? 'result'
          : null;

  const histLabel: string = projStatus.finished
    ? '已做完'
    : projStatus.cancelled
      ? '已取消'
      : projStatus.ownerStopped
        ? '已停止'
        : '近期无新动静';

  const headPress = useTouchLongPress(() => openPhoneAction({ kind: 'project', project: p }));

  return (
    <section
      ref={rowRef}
      data-index={dataIndex}
      className={`m-tree-card${historical ? ' is-hist' : ''}`}
      data-testid={historical ? `projects-history-row-${p.key}` : `mobile-project-card-${p.key}`}
    >
      <div className="m-tree-top">
        <Link
          to={base}
          className="m-tree-head"
          data-testid={`projects-card-head-${p.key}`}
          {...headPress}
        >
          <span className="m-tree-av">
            <RoleAvatar name={p.avatar} size={32} lazy />
            {leadDotTone ? <span className={`m-tree-av-dot tone-${leadDotTone}`} aria-hidden="true" /> : null}
          </span>
          <span className="m-tree-hmain">
            <span className="m-tree-h1">
              <b className="m-tree-title">{renderHighlighted(p.title, trimmedQ)}</b>
            </span>
            <span className="m-tree-meta">
              {halted ? (
                <span className="m-tree-halt">{haltWords(p)}</span>
              ) : (
                <span className="m-tree-meta-tx">
                  {historical ? `${histLabel} · ` : ''}
                  {displayTotal > 0 ? `${displayTotal} 个话题` : '还没有话题'}
                  {' · '}
                  {shortWhen(group.last, now)}
                </span>
              )}
            </span>
          </span>
        </Link>

        <div className="m-tree-acts">
          {urgentTone && badgeNumber > 0 ? (
            <span
              className={`m-tree-num short tone-${urgentTone}`}
              aria-label={urgentCount > 0 ? `${badgeNumber} 项待处理` : `${badgeNumber} 个在做`}
            >
              {badgeNumber}
            </span>
          ) : null}
          {canNewHere && !historical ? (
            <Link
              to={`/new?project=${encodeURIComponent(p.key)}`}
              className="m-tree-ico"
              aria-label={`在专项 ${p.title} 下开新话题`}
              data-testid="projects-card-new-btn"
            >
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
          <button
            type="button"
            className="m-tree-ico"
            aria-expanded={isOpen}
            aria-label={isOpen ? `收起「${p.title}」子话题` : `展开「${p.title}」子话题`}
            data-testid={`project-tree-toggle-${p.key}`}
            onClick={() => onToggleOpen(p.key)}
          >
            {isOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
          </button>
        </div>
      </div>

      {isOpen ? (
        <div className="m-tree-body" data-testid={`project-tree-body-${p.key}`}>
          {group.leadWaiting && lead ? (
            <Link to={base} className="m-tree-trow">
              <span className="m-tree-tdot" aria-hidden="true"><Sparkles className="pl-lead" /></span>
              <span className="m-tree-tt">负责人等你回复</span>
              <span className="m-tree-tst short tone-waiting">{STATES.waiting.word}</span>
            </Link>
          ) : null}
          {shownTopics.map((t: SnapshotTopic) => (
            <MobileTopicTreeRow
              key={t.key}
              topic={t}
              view={views.get(t.key) ?? selectTopicView(t, { qKeys, stoppedKeys, now, live: liveOnline })}
              calm={!hotKeys.has(t.key)}
              now={now}
              query={trimmedQ}
              testIdPrefix="projects-subtopic"
            />
          ))}
          {!trimmedQ && selection.hiddenCount > 0 ? (
            <button
              type="button"
              className="m-tree-more"
              data-testid="projects-card-more"
              onClick={() => onExpandMore(p.key)}
            >
              <span>
                展开更早的 {selection.hiddenCount > GROUP_EXPAND_STEP + 1 ? `${GROUP_EXPAND_STEP} / ${selection.hiddenCount}` : selection.hiddenCount} 个话题
              </span>
              <ChevronDown aria-hidden="true" />
            </button>
          ) : !trimmedQ && extraShown > 0 ? (
            <button
              type="button"
              className="m-tree-more"
              data-testid="projects-card-collapse"
              onClick={() => onCollapseMore(p.key)}
            >
              <span>收起更早话题</span>
            </button>
          ) : !trimmedQ && olderCount > 0 ? (
            <Link
              to={`${base}/topics`}
              className="m-tree-more"
              data-testid={`projects-card-all-topics-${p.key}`}
            >
              <span>查看归档的 {olderCount} 个更早话题</span>
              <ChevronRight aria-hidden="true" />
            </Link>
          ) : shownTopics.length === 0 && !group.leadWaiting ? (
            <div className="m-tree-empty">还没有子话题</div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};

/** 管家与独立话题树卡片：对齐电脑端结构，头部直达 /butler 管家对话，右侧 44×44 箭头展开独立话题（同 selectGroupTopics 上限） */
export const MobileButlerTreeCard: React.FC<{
  topics: readonly SnapshotTopic[];
  qKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
  open: boolean;
  onToggleOpen: () => void;
  extraShown: number;
  onExpandMore: () => void;
  onCollapseMore: () => void;
  butlerUnread?: number;
  urgentCount?: number;
  runningCount?: number;
  query?: string;
  matchedTopics?: readonly SnapshotTopic[];
  canNew?: boolean;
}> = ({
  topics,
  qKeys,
  stoppedKeys,
  retiredStoppedKeys,
  liveOnline,
  now,
  open,
  onToggleOpen,
  extraShown,
  onExpandMore,
  onCollapseMore,
  butlerUnread = 0,
  urgentCount = 0,
  runningCount = 0,
  query = '',
  matchedTopics,
  canNew = false,
}) => {
  const trimmedQ: string = query.trim();
  const isOpen: boolean = Boolean(trimmedQ) || open;

  const { ordered, hotKeys, views } = useMemo(
    () => orderGroupTopics(topics, { qKeys, stoppedKeys, retiredStoppedKeys, now, live: liveOnline }),
    [topics, qKeys, stoppedKeys, retiredStoppedKeys, now, liveOnline],
  );

  const selection = useMemo(
    () => selectGroupTopics({ ordered, hotKeys, extraShown, activeOnly: false }),
    [ordered, hotKeys, extraShown],
  );

  const shownTopics: readonly SnapshotTopic[] = trimmedQ
    ? (matchedTopics ?? [])
    : selection.shown;

  const badgeTone: 'waiting' | 'running' | null = urgentCount > 0
    ? 'waiting'
    : runningCount > 0 || butlerUnread > 0
      ? 'running'
      : null;
  const badgeNum: number = urgentCount > 0 ? urgentCount : runningCount > 0 ? runningCount : butlerUnread;

  const headPress = useTouchLongPress(() => openPhoneAction({ kind: 'butler' }));

  return (
    <section className="m-tree-card" data-testid="projects-butler-card" aria-label="管家与独立话题">
      <div className="m-tree-top">
        <Link
          to="/butler"
          className="m-tree-head"
          data-testid="projects-butler-chat-link"
          {...headPress}
        >
          <span className="m-tree-av">
            <RoleAvatar name="butler" size={32} lazy />
            {butlerUnread > 0 ? <span className="m-tree-av-dot tone-result" aria-hidden="true" /> : null}
          </span>
          <span className="m-tree-hmain">
            <span className="m-tree-h1">
              <b className="m-tree-title">管家</b>
            </span>
            <span className="m-tree-meta">
              <span className="m-tree-meta-tx">
                {ordered.length > 0 ? `独立话题 ${ordered.length} 个` : '一对一交代任务'}
              </span>
            </span>
          </span>
        </Link>

        <div className="m-tree-acts">
          {badgeTone && badgeNum > 0 ? (
            <span className={`m-tree-num short tone-${badgeTone}`}>
              {badgeNum > 99 ? '99+' : badgeNum}
            </span>
          ) : null}
          {canNew ? (
            <Link to="/new" className="m-tree-ico" aria-label="在管家下开新话题" data-testid="projects-butler-new-btn">
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
          <button
            type="button"
            className="m-tree-ico"
            aria-expanded={isOpen}
            aria-label={isOpen ? '收起管家独立话题' : '展开管家独立话题'}
            data-testid="projects-butler-toggle"
            onClick={onToggleOpen}
          >
            {isOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
          </button>
        </div>
      </div>

      {isOpen ? (
        <div className="m-tree-body" data-testid="projects-butler-list">
          {shownTopics.map((t: SnapshotTopic) => (
            <MobileTopicTreeRow
              key={t.key}
              topic={t}
              view={views.get(t.key) ?? selectTopicView(t, { qKeys, stoppedKeys, now, live: liveOnline })}
              calm={!hotKeys.has(t.key)}
              now={now}
              query={trimmedQ}
              testIdPrefix="butler-subtopic"
            />
          ))}
          {!trimmedQ && selection.hiddenCount > 0 ? (
            <button
              type="button"
              className="m-tree-more"
              data-testid="butler-card-more"
              onClick={onExpandMore}
            >
              <span>
                展开更早的 {selection.hiddenCount > GROUP_EXPAND_STEP + 1 ? `${GROUP_EXPAND_STEP} / ${selection.hiddenCount}` : selection.hiddenCount} 个独立话题
              </span>
              <ChevronDown aria-hidden="true" />
            </button>
          ) : !trimmedQ && extraShown > 0 ? (
            <button
              type="button"
              className="m-tree-more"
              data-testid="butler-card-collapse"
              onClick={onCollapseMore}
            >
              <span>收起更早独立话题</span>
            </button>
          ) : shownTopics.length === 0 ? (
            <div className="m-tree-empty">还没有独立话题</div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};

/** 群聊展开列表：每个群展示近期前 3 条直达对话的话题，群名可进入该群全量筛选 */
export const MobileGroupChatList: React.FC<{
  groups: readonly SideGroup[];
  qKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
}> = ({ groups, qKeys, stoppedKeys, retiredStoppedKeys, liveOnline, now }) => (
  <div className="m-chat-groups">
    {groups.map((g: SideGroup) => {
      const { ordered, hotKeys, views } = orderGroupTopics(g.topics, {
        qKeys,
        stoppedKeys,
        retiredStoppedKeys,
        now,
        live: liveOnline,
      });
      const sel = selectGroupTopics({ ordered, hotKeys, extraShown: 0, activeOnly: false });
      return (
        <div key={g.key} className="m-chat-grp">
          <Link to={groupTo(g.key)} className="m-chat-grp-hd">
            <Hash aria-hidden="true" />
            <span className="m-chat-grp-name">{g.name}</span>
            <span className="m-chat-grp-n short">{g.topics.length} 个</span>
            <ChevronRight aria-hidden="true" />
          </Link>
          <div className="m-chat-grp-rows">
            {sel.shown.map((t: SnapshotTopic) => (
              <MobileTopicTreeRow
                key={t.key}
                topic={t}
                view={views.get(t.key) ?? selectTopicView(t, { qKeys, stoppedKeys, now, live: liveOnline })}
                calm={!hotKeys.has(t.key)}
                now={now}
                testIdPrefix="group-subtopic"
              />
            ))}
          </div>
        </div>
      );
    })}
  </div>
);
