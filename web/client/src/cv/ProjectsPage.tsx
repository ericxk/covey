import React, { useCallback, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronDown, ChevronRight, MessageSquare, Plus, Search, Settings, Sparkles, X } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useSettings, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { openPhoneAction } from './actions';
import { Head } from './Shell';
import { MobileOfflineSlot } from './OfflineBar';
import { resolveMobileProjectsEmptyState, type MobileProjectsEmptyKind } from './mobileLobby';
import { TidyButton } from './Tidy';
import { Dot, Pill, useTick } from './ui';
import { STATES, TONE_KEYS } from './look.gen';
import { pref, setPref, TONE_RANK, type ToneKey } from './lib';
import { fmtDur, shortWhen } from './format';
import { asks, isHalted, leadOf, projectNote, projectPill, stoppedSet, toneCounts } from './projectData';
import { ACT_CLS, ACT_WORD, briefOf, type ActionView, type ActState, type Brief } from './briefData';
import { cut } from './progressData';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { countScopeLive, GROUP_EXPAND_STEP, nextExtraOnRevealCalm, selectGroupTopics } from './sideGroupTopics';
import {
  compareTopicsByRecent,
  compareTopicsByViewStatus,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRoleActivity,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import { matches } from './topicsList';
import './projects.css';
import './brief.css';
import './m/project-brief.css';
import { StateIcon } from './StateIcon';

/** 动作的状态胶囊（简报卡每个动作一行用）：图标加字，颜色同简报 */
const ActPill: React.FC<{ state: ActState }> = ({ state }) => (
  <span className={`pb-pl short pb-s-${ACT_CLS[state]}`}><b aria-hidden="true"><StateIcon k={state} size={11} /></b>{ACT_WORD[state]}</span>
);

/** 专项一览（/projects）：桌面与手机共用的专项总览页，支持「全部 / 只看活跃 / 历史专项」三档切换。
 *  管家卡与各活跃专项卡完全对称，共用 selectGroupTopics；历史专项支持顶部一键直达与全量浏览。 */

type ProjectsTab = 'all' | 'active' | 'history';

const QUIET_DAYS = 3;

const HistoryProjectRow: React.FC<{ x: View; now: number }> = ({ x, now }) => {
  const st = selectProjectStatus(x.p);
  const statusTone: ToneKey = st.finished ? 'done' : st.cancelled || st.ownerStopped ? 'cancelled' : 'idle';
  const statusText: string = st.closed || st.ownerStopped ? (st.haltText || STATES.idle.word) : STATES.idle.word;
  const note: string = projectNote(x.p);
  return (
    <Link to={`/projects/${encodeURIComponent(x.p.key)}`} className="pl-orow" data-testid={`projects-history-row-${x.p.key}`}>
      <div className="pl-orow-top">
        <span className="pl-bav"><RoleAvatar name={x.p.avatar} size={20} /></span>
        <span className="pl-tt">{x.p.title}</span>
        <Pill tone={statusTone} text={statusText} />
      </div>
      {note ? <div className="pl-goal">{note}</div> : null}
      <div className="pl-om">
        <span>{x.topics.length ? `${x.topics.length} 个话题` : '还没有话题'}</span>
        <span className="pl-when short">{shortWhen(x.last, now)}</span>
      </div>
    </Link>
  );
};

/** 一条细色条：按状态分段，段长是这个状态的话题数，要紧的在左（话题多时也不会挤出去） */
const ToneBar: React.FC<{ tones: ToneKey[] }> = ({ tones }) => {
  const parts: [ToneKey, number][] = [...TONE_KEYS]
    .sort((a: ToneKey, b: ToneKey) => TONE_RANK[a] - TONE_RANK[b])
    .map((k: ToneKey): [ToneKey, number] => [k, tones.filter((v: ToneKey) => v === k).length])
    .filter(([, n]) => n > 0);
  if (!parts.length) return null;
  return (
    <span className="pl-bar" aria-hidden="true">
      {parts.map(([k, n]) => <i key={k} className={`tone-${k}`} style={{ flexGrow: n }} />)}
    </span>
  );
};

interface View {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  views: Map<string, SelectedTopicView>;
  hot: SnapshotTopic[];
  ordered: SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  lead: SnapshotTopic | undefined;
  leadWait: boolean;
  leadLive: boolean;
  hasUnreadResult: boolean;
  last: number;
  steady: number;
  rank: number;
}

/** 简报卡（v41）：背景一句、每个动作一行（状态和负责人那句话）、话题数和检查表数；点了进专项的「简报」。
 * 负责人还没写简报的专项只写检查表数（有检查表时），目标在上面的 .pl-goal 里 */
const BriefBlock: React.FC<{ b: Brief; base: string }> = ({ b, base }) => {
  const foot: string = `${b.members.length} 个话题（${b.liveN} 在做）${b.total ? ` · 检查表 ${b.met}/${b.total} 项` : ''}`;
  if (!b.has) {
    return b.total ? <Link to={base} className="pb-oc"><div className="pb-ocf">检查表 {b.met}/{b.total} 项 · 还没有简报</div></Link> : null;
  }
  return (
    <Link to={`${base}/brief`} className="pb-oc">
      {b.background ? <div className="pb-ocl" title={b.background}><b>背景：</b>{cut(b.background, 80)}</div> : null}
      {b.actions.map((v: ActionView) => (
        <div key={v.action.id} className="pb-orow">
          <span className="pb-on">{v.n}</span>
          <span className="pb-otx" title={v.action.title}>{v.action.title}</span>
          <ActPill state={v.state} />
          {v.state !== 'done' && v.action.note ? <span className="pb-onote" title={v.action.note}>{cut(v.action.note, 24)}</span> : null}
        </div>
      ))}
      <div className="pb-ocf">{b.actions.length} 个动作 · {foot}<span className="pb-ogo short">查看简报 ›</span></div>
    </Link>
  );
};

const MOBILE_SUBTOPIC_CAP = 3;
const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;

/** 轻高亮搜索命中片段 */
function renderHighlighted(text: string, query: string): React.ReactNode {
  const q: string = query.trim();
  if (!q) return text;
  const lower: string = text.toLowerCase();
  const idx: number = lower.indexOf(q.toLowerCase());
  if (idx < 0) return text;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="m-hl">{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}

/** 手机端长按 500ms 打开话题快捷操作抽屉 */
function useTopicLongPress(topic: SnapshotTopic) {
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
      const t = e.touches[0];
      if (!t) return;
      fired.current = false;
      start.current = { x: t.clientX, y: t.clientY };
      timer.current = window.setTimeout(() => {
        timer.current = 0;
        fired.current = true;
        openPhoneAction({ kind: 'topic', topic });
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

const MobileSubTopicRow: React.FC<{
  t: SnapshotTopic;
  v: SelectedTopicView;
  calm: boolean;
  now: number;
  query: string;
}> = ({ t, v, calm, now, query }) => {
  const press = useTopicLongPress(t);
  const k: ToneKey = v.tone;
  const sec: number | null = (v.doing || v.stuck) && t.running?.started_at ? Math.max(0, now - t.running.started_at) : null;
  return (
    <Link
      to={`/topics/${encodeURIComponent(t.key)}`}
      className={`m-pj-trow${calm ? ' is-calm' : ''}`}
      data-testid={`projects-subtopic-${t.number ? `T${t.number}` : t.key}`}
      {...press}
    >
      <span className="m-pj-tdot" aria-hidden="true">
        {v.live || v.unreadResult ? <Dot tone={k} /> : null}
      </span>
      <TopicBadge number={t.number} />
      <span className="m-pj-tt">{renderHighlighted(t.title, query)}</span>
      <span className={`m-pj-tst short tone-${k}`}>
        {sec ? fmtDur(sec, false) : calm ? shortWhen(t.updated_at, now) : v.word}
      </span>
    </Link>
  );
};

/** 手机端「管家 · 独立话题」单行 52px 默认折叠条：绝不霸屏，点左侧头像直达 /butler，点右侧展开独立话题 */
const MobileButlerBar: React.FC<{
  ordered: SnapshotTopic[];
  matched: SnapshotTopic[];
  views: ReadonlyMap<string, SelectedTopicView>;
  hotKeys: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
  query: string;
  open: boolean;
  onToggle: () => void;
}> = ({ ordered, matched, views, hotKeys, qKeys, liveOnline, now, query, open, onToggle }) => {
  const allTones: ToneKey[] = ordered.map((t: SnapshotTopic) => (views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })).tone);
  const counts: [ToneKey, number][] = toneCounts(allTones).filter(([k]) => k !== 'done');
  const shown: SnapshotTopic[] = query ? matched : ordered;
  const expanded: boolean = Boolean(query) || open;
  const summaryBase: string = counts.slice(0, 2).map(([k, n]) => `${n} ${STATES[k].word}`).join(' · ');
  const summaryCounts: string = counts.length > 2 ? `${summaryBase} · +${counts.length - 2} 项` : summaryBase;
  return (
    <section className="m-butler-bar" data-testid="projects-butler-card" aria-label="管家独立话题">
      <div className="m-butler-bar-top">
        <Link to="/butler" className="m-butler-av" aria-label="和管家对话" data-testid="projects-butler-chat-link">
          <RoleAvatar name="butler" size={28} lazy />
        </Link>
        <button
          type="button"
          className="m-butler-toggle"
          aria-expanded={expanded}
          data-testid="projects-butler-toggle"
          onClick={onToggle}
        >
          <span className="m-butler-sum">
            <b>管家 · 独立话题</b>
            <span className="m-butler-meta">
              {ordered.length > 0 ? `共 ${ordered.length} 个` : '还没有独立话题'}
              {summaryCounts ? `（${summaryCounts}）` : ''}
            </span>
          </span>
          {expanded ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        </button>
      </div>
      {expanded ? (
        <div className="m-butler-body" data-testid="projects-butler-list">
          {shown.length > 0 ? (
            <div className="m-pj-tlist">
              {shown.map((t: SnapshotTopic) => (
                <MobileSubTopicRow
                  key={t.key}
                  t={t}
                  v={views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })}
                  calm={!hotKeys.has(t.key)}
                  now={now}
                  query={query}
                />
              ))}
            </div>
          ) : (
            <p className="m-butler-empty">还没有独立话题</p>
          )}
          <div className="m-pj-foot">
            <Link to="/butler" className="m-pj-foot-link">
              <span>和管家对话</span>
              <ChevronRight aria-hidden="true" />
            </Link>
          </div>
        </div>
      ) : null}
    </section>
  );
};

/** 手机端专项卡：卡头进 /projects/:key/topics，右侧 44×44 负责人/+ 快捷钮，原地直出前 3 条关键子话题，去掉简报动作墙 */
const MobileProjectCard: React.FC<{
  x: View;
  matchedTopics: SnapshotTopic[];
  now: number;
  canNew: boolean;
  leadUnread: number;
  query: string;
  expanded: boolean;
  onToggleExpand: (key: string) => void;
  rowProps: RowProps | null;
}> = ({ x, matchedTopics, now, canNew, leadUnread, query, expanded, onToggleExpand, rowProps }) => {
  const { p, lead } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const tones: ToneKey[] = x.topics.map((t: SnapshotTopic) => (x.views.get(t.key) ?? selectTopicView(t)).tone);
  const pill = projectPill(p, tones, lead);
  const counts: [ToneKey, number][] = toneCounts(tones).filter(([k]) => k !== 'done');
  const canNewHere: boolean = canNew && selectProjectStatus(p).canCreateTopic;
  const olderCount: number = p.older_topic_count ?? 0;
  const displayTotal: number = x.topics.length + olderCount;
  const listSource: SnapshotTopic[] = query ? (matchedTopics.length > 0 ? matchedTopics : x.ordered.slice(0, MOBILE_SUBTOPIC_CAP)) : x.ordered;
  const shownTopics: SnapshotTopic[] = query || expanded ? listSource : listSource.slice(0, MOBILE_SUBTOPIC_CAP);
  const restRecent: number = Math.max(0, x.ordered.length - MOBILE_SUBTOPIC_CAP);
  const hasFooter: boolean = (!query && restRecent > 0) || displayTotal > 0;

  return (
    <section
      ref={rowProps?.ref}
      data-index={rowProps?.['data-index']}
      className="m-pj-card"
      data-testid={`mobile-project-card-${p.key}`}
    >
      <div className="m-pj-top">
        <Link to={`${base}/topics`} className="m-pj-head" data-testid={`projects-card-head-${p.key}`}>
          <span className="m-pj-av"><RoleAvatar name={p.avatar} size={32} lazy /></span>
          <span className="m-pj-hmain">
            <span className="m-pj-h1">
              <b className="m-pj-title">{renderHighlighted(p.title, query)}</b>
            </span>
            <span className="m-pj-meta">
              <Pill tone={pill.tone} text={pill.text} />
              <ToneBar tones={tones} />
              <span className="m-pj-counts">
                {displayTotal > 0 ? `共 ${displayTotal} 个话题` : '还没有话题'}
                {olderCount > 0 ? `（含更早 ${olderCount}）` : ''}
                {counts.slice(0, 2).map(([k, n]) => (
                  <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>
                ))}
                {counts.length > 2 ? <span className="pl-n"> · +{counts.length - 2} 项</span> : null}
              </span>
              <span className="pl-when short">{shortWhen(x.last, now)}</span>
            </span>
          </span>
        </Link>
        <div className="m-pj-acts">
          <Link
            to={base}
            className="m-pj-act-btn"
            aria-label={`和「${p.title}」负责人对话`}
            data-testid={`projects-card-lead-btn-${p.key}`}
          >
            <MessageSquare aria-hidden="true" />
            {leadUnread > 0 ? <span className="m-pj-act-dot" aria-label={`${leadUnread} 条未读`} /> : null}
          </Link>
          {canNewHere ? (
            <Link
              to={`/new?project=${encodeURIComponent(p.key)}`}
              className="m-pj-act-btn"
              aria-label={`在专项 ${p.title} 下开新话题`}
              data-testid="projects-card-new-btn"
            >
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
        </div>
      </div>

      {x.leadWait && lead || shownTopics.length > 0 ? (
        <div className="m-pj-tlist">
          {x.leadWait && lead ? (
            <Link to={base} className="m-pj-trow">
              <span className="m-pj-tdot" aria-hidden="true"><Sparkles className="pl-lead" /></span>
              <span className="m-pj-tt">负责人等你回复</span>
              <span className="m-pj-tst short tone-waiting">{STATES.waiting.word}</span>
            </Link>
          ) : null}
          {shownTopics.map((t: SnapshotTopic) => (
            <MobileSubTopicRow
              key={t.key}
              t={t}
              v={x.views.get(t.key) ?? selectTopicView(t)}
              calm={!x.hotKeys.has(t.key)}
              now={now}
              query={query}
            />
          ))}
        </div>
      ) : null}

      {hasFooter ? (
        <div className="m-pj-foot">
          {!query && restRecent > 0 ? (
            <button
              type="button"
              className="m-pj-foot-btn"
              aria-expanded={expanded}
              data-testid={expanded ? 'projects-card-collapse' : 'projects-card-more'}
              onClick={() => onToggleExpand(p.key)}
            >
              {expanded ? '收起' : `展开其余 ${restRecent} 个`}
            </button>
          ) : <span />}
          <Link to={`${base}/topics`} className="m-pj-foot-link" data-testid={`projects-card-all-topics-${p.key}`}>
            <span>全部 {displayTotal} 个话题</span>
            <ChevronRight aria-hidden="true" />
          </Link>
        </div>
      ) : null}
    </section>
  );
};

const MobileHistoryCard: React.FC<{ x: View; now: number; query: string; rowProps: RowProps | null }> = ({ x, now, query, rowProps }) => {
  const st = selectProjectStatus(x.p);
  const statusTone: ToneKey = st.finished ? 'done' : st.cancelled || st.ownerStopped ? 'cancelled' : 'idle';
  const statusText: string = st.closed || st.ownerStopped ? (st.haltText || STATES.idle.word) : STATES.idle.word;
  const note: string = projectNote(x.p);
  const olderCount: number = x.p.older_topic_count ?? 0;
  const displayTotal: number = x.topics.length + olderCount;
  const base: string = `/projects/${encodeURIComponent(x.p.key)}`;
  return (
    <div ref={rowProps?.ref} data-index={rowProps?.['data-index']} className="m-pj-card is-hist" data-testid={`projects-history-row-${x.p.key}`}>
      <div className="m-pj-top">
        <Link to={`${base}/topics`} className="m-pj-head">
          <span className="m-pj-av"><RoleAvatar name={x.p.avatar} size={32} lazy /></span>
          <span className="m-pj-hmain">
            <span className="m-pj-h1">
              <b className="m-pj-title">{renderHighlighted(x.p.title, query)}</b>
              <Pill tone={statusTone} text={statusText} />
            </span>
            {note ? <span className="m-pj-hnote">{note}</span> : null}
            <span className="m-pj-meta">
              <span className="m-pj-counts">
                {displayTotal > 0 ? `共 ${displayTotal} 个话题` : '还没有话题'}
                {olderCount > 0 ? `（含更早 ${olderCount}）` : ''}
              </span>
              <span className="pl-when short">{shortWhen(x.last, now)}</span>
            </span>
          </span>
        </Link>
        <div className="m-pj-acts">
          <Link to={base} className="m-pj-act-btn" aria-label={`查看「${x.p.title}」负责人对话`}>
            <MessageSquare aria-hidden="true" />
          </Link>
        </div>
      </div>
    </div>
  );
};

/** 管家卡与专项卡共用的话题行列表与原地展开页脚（默认露 max(3, 动态数) 条，只看活跃点「展开更早」统一按默认再多一步展开） */
const CardTopicList: React.FC<{
  ordered: readonly SnapshotTopic[];
  views: ReadonlyMap<string, SelectedTopicView>;
  hotKeys: ReadonlySet<string>;
  now: number;
  activeOnly: boolean;
  leadWaitRow?: React.ReactNode;
}> = ({ ordered, views, hotKeys, now, activeOnly, leadWaitRow }) => {
  const [extraShown, setExtraShown] = useState<number>(0);
  const [revealCalm, setRevealCalm] = useState<boolean>(false);
  const [wasActiveOnly, setWasActiveOnly] = useState<boolean>(activeOnly);
  if (wasActiveOnly !== activeOnly) {
    setWasActiveOnly(activeOnly);
    if (revealCalm) setRevealCalm(false);
  }
  const sel = useMemo(
    () => selectGroupTopics({ ordered, hotKeys, extraShown, activeOnly: activeOnly && !revealCalm }),
    [ordered, hotKeys, extraShown, activeOnly, revealCalm],
  );
  const hasCalm: boolean = ordered.some((t: SnapshotTopic) => !hotKeys.has(t.key));
  const hasFooter: boolean = (activeOnly && !revealCalm && sel.hiddenCalmCount > 0)
    || sel.hiddenCount > 0
    || sel.isExpanded
    || (activeOnly && revealCalm && hasCalm);
  if (!leadWaitRow && !sel.shown.length && !hasFooter) return null;
  return (
    <div className="pl-hot">
      {leadWaitRow}
      {sel.shown.map((t: SnapshotTopic) => {
        const v: SelectedTopicView = views.get(t.key) ?? selectTopicView(t);
        const k: ToneKey = v.tone;
        const sec: number | null = (v.doing || v.stuck) && t.running?.started_at ? now - t.running.started_at : null;
        const calm: boolean = !hotKeys.has(t.key);
        return (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`pl-row${calm ? ' is-calm' : ''}`}>
            {v.live ? <Dot tone={k} /> : null}
            <TopicBadge number={t.number} />
            <span className="pl-tt">{t.title}</span>
            <span className={`pl-st short tone-${k}`}>{sec ? fmtDur(sec, false) : calm ? shortWhen(t.updated_at, now) : v.word}</span>
          </Link>
        );
      })}
      {activeOnly && !revealCalm && sel.hiddenCalmCount > 0 ? (
        <div className="pl-foot" data-testid="projects-card-hidden-calm">
          <span className="pl-foot-note">已隐藏 {sel.hiddenCalmCount} 个静默话题</span>
          <button
            type="button"
            className="pl-foot-btn"
            onClick={() => {
              const next: number = nextExtraOnRevealCalm({ ordered, hotKeys, extraShown });
              if (next !== extraShown) setExtraShown(next);
              setRevealCalm(true);
            }}
          >
            展开更早
          </button>
        </div>
      ) : sel.hiddenCount > 0 && !sel.isExpanded ? (
        <div className="pl-foot">
          <button
            type="button"
            className="pl-more-btn"
            data-testid="projects-card-more"
            onClick={() => setExtraShown(sel.nextExtra)}
          >
            更早的 {sel.hiddenCount} 个
          </button>
          {activeOnly && revealCalm && hasCalm ? (
            <button type="button" className="pl-foot-btn" onClick={() => { setExtraShown(0); setRevealCalm(false); }}>
              重新隐藏
            </button>
          ) : null}
        </div>
      ) : sel.isExpanded ? (
        <div className="pl-foot" data-testid="projects-card-foot">
          {sel.hiddenCount > 0 ? (
            <button
              type="button"
              className="pl-foot-btn"
              data-testid="projects-card-more"
              onClick={() => setExtraShown(sel.nextExtra)}
            >
              {sel.hiddenCount <= GROUP_EXPAND_STEP + 1
                ? `展开其余 ${sel.hiddenCount} 个`
                : `再展开 ${sel.nextStepCount} 个 · 还有 ${sel.hiddenCount}`}
            </button>
          ) : (
            <span className="pl-foot-note">已全部展开</span>
          )}
          <button
            type="button"
            className="pl-foot-btn"
            data-testid="projects-card-collapse"
            onClick={() => {
              setExtraShown(0);
              if (activeOnly && revealCalm) setRevealCalm(false);
            }}
          >
            {activeOnly && revealCalm ? '重新隐藏' : '收起'}
          </button>
        </div>
      ) : activeOnly && revealCalm && hasCalm ? (
        <div className="pl-foot">
          <span className="pl-foot-note">已显示本组静默话题</span>
          <button type="button" className="pl-foot-btn" onClick={() => { setExtraShown(0); setRevealCalm(false); }}>
            重新隐藏
          </button>
        </div>
      ) : null}
    </div>
  );
};

const ButlerCard: React.FC<{
  butlerTopic: SnapshotTopic | undefined;
  ordered: SnapshotTopic[];
  views: ReadonlyMap<string, SelectedTopicView>;
  hot: SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
  launchOn: boolean;
  activeOnly: boolean;
}> = ({ butlerTopic, ordered, views, hot, hotKeys, qKeys, liveOnline, now, launchOn, activeOnly }) => {
  const allTones: ToneKey[] = ordered.map((t: SnapshotTopic) => (views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })).tone);
  const counts: [ToneKey, number][] = toneCounts(allTones).filter(([k]) => k !== 'done');
  const last: number = Math.max(butlerTopic?.updated_at ?? 0, ...ordered.map((t: SnapshotTopic) => t.updated_at));
  const btRole = selectRoleActivity(butlerTopic, { qKeys, live: liveOnline });
  const hasPressing: boolean = hot.some((t: SnapshotTopic) => (views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })).pressing);
  const pillTone: ToneKey = hasPressing
    ? 'waiting'
    : btRole.waiting
      ? 'waiting'
      : btRole.running
        ? 'running'
        : hot.length
          ? 'running'
          : 'idle';
  return (
    <section className="pl-card pl-butler" data-testid="projects-butler-card">
      <div className="pl-top">
        <Link to="/butler" className="pl-head">
          <div className="pl-l1">
            <span className="pl-bav"><RoleAvatar name="butler" size={22} /></span>
            <b className="pl-name">管家</b>
            <Pill tone={pillTone} />
          </div>
          <div className="pl-goal">独立话题与日常统筹</div>
          <div className="pl-meta">
            <ToneBar tones={allTones} />
            <span className="pl-counts">
              {ordered.length ? `${ordered.length} 个独立话题` : '还没有独立话题'}
              {counts.map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
            </span>
            {last ? <span className="pl-when short">{shortWhen(last, now)}</span> : null}
          </div>
        </Link>
        {launchOn ? (
          <Link to="/new" className="pl-add" aria-label="在管家下开新话题" title="在管家下开新话题" data-testid="projects-butler-new-btn">
            <Plus aria-hidden="true" />
          </Link>
        ) : null}
      </div>
      <CardTopicList
        ordered={ordered}
        views={views}
        hotKeys={hotKeys}
        now={now}
        activeOnly={activeOnly}
      />
    </section>
  );
};

const ProjectCard: React.FC<{ x: View; now: number; snap: SnapshotResponse; canNew: boolean; activeOnly: boolean }> = ({ x, now, snap, canNew, activeOnly }) => {
  const { p, lead } = x;
  const brief: Brief = briefOf(p, snap, now);
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const tones: ToneKey[] = x.topics.map((t: SnapshotTopic) => (x.views.get(t.key) ?? selectTopicView(t)).tone);
  const pill = projectPill(p, tones, lead);
  const counts: [ToneKey, number][] = toneCounts(tones).filter(([k]) => k !== 'done');
  const goal: string = projectNote(p);
  const canNewHere: boolean = canNew && selectProjectStatus(p).canCreateTopic;
  return (
    <section className="pl-card">
      <div className="pl-top">
        <Link to={base} className="pl-head">
          <div className="pl-l1">
            <span className="pl-bav"><RoleAvatar name={p.avatar} size={22} /></span>
            <b className="pl-name">{p.title}</b>
            <Pill tone={pill.tone} text={pill.text} />
          </div>
          {goal ? <div className="pl-goal">{goal}</div> : null}
          <div className="pl-meta">
            <ToneBar tones={tones} />
            <span className="pl-counts">
              {x.topics.length ? `${x.topics.length} 个话题` : '还没有话题'}
              {counts.map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
            </span>
            <span className="pl-when short">{shortWhen(x.last, now)}</span>
          </div>
        </Link>
        {canNewHere ? (
          <Link
            to={`/new?project=${encodeURIComponent(p.key)}`}
            className="pl-add"
            aria-label={`在专项 ${p.title} 下开新话题`}
            title={`在「${p.title}」下开新话题`}
            data-testid="projects-card-new-btn"
          >
            <Plus aria-hidden="true" />
          </Link>
        ) : null}
      </div>
      {activeOnly ? null : <BriefBlock b={brief} base={base} />}
      <CardTopicList
        ordered={x.ordered}
        views={x.views}
        hotKeys={x.hotKeys}
        now={now}
        activeOnly={activeOnly}
        leadWaitRow={x.leadWait && lead ? (
          <Link to={base} className="pl-row">
            <Sparkles className="pl-lead" />
            <span className="pl-tt">负责人问你</span>
            <span className="pl-st short tone-waiting">{STATES.waiting.word}</span>
          </Link>
        ) : undefined}
      />
    </section>
  );
};

const ProjectsPage: React.FC = () => {
  const { data: snap } = useSnapshot();
  const liveOnline: boolean = useSnapshotLive();
  const launchCfg = useSettings().data?.data?.launch;
  const launchOn: boolean = !!launchCfg;
  const canProjectNew: boolean = launchOn && Boolean(launchCfg?.supports_project);
  const tidyData = useTidy().data;
  const tidyOn: boolean = !!tidyData;
  const pend = usePending();
  const upMark: string = useUpgradeMark();
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('projects.old', '1') === '1');
  const [query, setQuery] = useState<string>('');
  const [butlerOpen, setButlerOpen] = useState<boolean>(false);
  const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set<string>());
  const mobileScrollRef = useRef<HTMLDivElement | null>(null);
  const rawTab: string = params.get('tab') ?? 'all';
  const tab: ProjectsTab = rawTab === 'active' || rawTab === 'history' ? rawTab : 'all';
  const setTab = useCallback((next: ProjectsTab): void => {
    if (mobileScrollRef.current) mobileScrollRef.current.scrollTop = 0;
    const sp = new URLSearchParams(params);
    if (next === 'all') sp.delete('tab');
    else sp.set('tab', next);
    setParams(sp, { replace: true });
  }, [params, setParams]);
  const toggleCardExpand = useCallback((key: string): void => {
    setExpandedKeys((prev: ReadonlySet<string>) => {
      const next = new Set<string>(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);
  const activeOnly: boolean = tab === 'active';
  const historyOnly: boolean = tab === 'history';
  const desktop: boolean = useIsDesktop();
  if (!snap) return null;
  const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const qKeys: Set<string> = openQuestionKeys(snap);
  const foundAsks = asks(snap, now, tidyData);
  const stoppedKeys: Set<string> = stoppedSet(foundAsks);
  const projectIds = new Set<string>(snap.projects.map((p: SnapshotProject) => p.key));
  const viewOpts = { qKeys, stoppedKeys, now, live: liveOnline };
  const viewFor = (t: SnapshotTopic): SelectedTopicView => selectTopicView(t, viewOpts);
  const butlerTopic: SnapshotTopic | undefined = snap.butler_key ? snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key) : undefined;
  const butlerRole = selectRoleActivity(butlerTopic, { qKeys, live: liveOnline });
  const looseTopics: SnapshotTopic[] = topics
    .filter((t: SnapshotTopic) => (!t.project_key || !projectIds.has(t.project_key)) && !t.chat)
    .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b, viewOpts));
  const looseViews = new Map<string, SelectedTopicView>(looseTopics.map((t: SnapshotTopic) => [t.key, viewFor(t)]));
  const looseHot: SnapshotTopic[] = looseTopics
    .filter((t: SnapshotTopic) => looseViews.get(t.key)?.live)
    .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByViewStatus(a, b, viewOpts));
  const looseHotKeys = new Set<string>(looseHot.map((t: SnapshotTopic) => t.key));
  const looseOrdered: SnapshotTopic[] = [...looseHot, ...looseTopics.filter((t: SnapshotTopic) => !looseHotKeys.has(t.key))];

  const views: View[] = snap.projects.map((p: SnapshotProject): View => {
    const own: SnapshotTopic[] = topics
      .filter((t: SnapshotTopic) => t.project_key === p.key)
      .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b, viewOpts));
    const ownViews = new Map<string, SelectedTopicView>(own.map((t: SnapshotTopic) => [t.key, viewFor(t)]));
    const vOf = (t: SnapshotTopic): SelectedTopicView => ownViews.get(t.key) as SelectedTopicView;
    const hot: SnapshotTopic[] = own
      .filter((t: SnapshotTopic) => vOf(t).live)
      .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByViewStatus(a, b, viewOpts));
    const hotKeys = new Set<string>(hot.map((t: SnapshotTopic) => t.key));
    const ordered: SnapshotTopic[] = [...hot, ...own.filter((t: SnapshotTopic) => !hotKeys.has(t.key))];
    const lead: SnapshotTopic | undefined = leadOf(snap, p);
    const leadRole = selectRoleActivity(lead, { qKeys, live: liveOnline });
    const leadView: SelectedTopicView | null = lead ? selectTopicView(lead, viewOpts) : null;
    const waitN: number = hot.filter((t: SnapshotTopic) => vOf(t).pressing).length + (leadRole.waiting ? 1 : 0);
    const hasUnreadResult: boolean = own.some((t: SnapshotTopic) => vOf(t).unreadResult) || Boolean(leadView?.unreadResult);
    return {
      p,
      topics: own,
      views: ownViews,
      hot,
      ordered,
      hotKeys,
      lead,
      leadWait: leadRole.waiting,
      leadLive: leadRole.live,
      hasUnreadResult,
      last: Math.max(p.updated_at, lead ? lead.updated_at : 0, ...own.map((t: SnapshotTopic) => t.updated_at)),
      steady: selectProjectSteadyAt(p, lead, own, viewOpts),
      // 护栏停住的专项自己就是一件停住了（要你处理），排最前；保持与桌面基线完全一致的三档口径
      rank: waitN || isHalted(p) ? 0 : hot.length || leadRole.live ? 1 : 2,
    };
  });
  const quiet = (x: View): boolean => {
    const st = selectProjectStatus(x.p);
    return x.rank === 2 && (st.closed || st.ownerStopped || now - x.last > QUIET_DAYS * 86400);
  };
  const live: View[] = views.filter((x: View) => !quiet(x)).sort((a: View, b: View) => a.rank - b.rank || b.steady - a.steady || a.p.key.localeCompare(b.p.key));
  const old: View[] = views.filter(quiet).sort((a: View, b: View) => b.last - a.last || a.p.key.localeCompare(b.p.key));
  const act: number = live.filter((x: View) => x.rank === 0).length;
  const mobileNeedsAttn: View[] = live.filter((x: View) => x.rank === 0 || x.hasUnreadResult);
  const logoChars: number = topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4);

  // 手机端：一级「专项」Tab（真实专项置顶 + 管家单行折叠 + 即时搜索 + 三段筛选 + VirtualRows 虚拟化）
  if (!desktop) {
    const q: string = query.trim();
    const qLower: string = q.toLowerCase();
    const matchedLoose: SnapshotTopic[] = q ? looseOrdered.filter((t: SnapshotTopic) => matches(t, q)) : [];
    const baseList: View[] = historyOnly ? old : activeOnly ? mobileNeedsAttn : live;
    const filteredList: { view: View; matchedTopics: SnapshotTopic[] }[] = [];
    for (const x of baseList) {
      if (!q) {
        filteredList.push({ view: x, matchedTopics: [] });
        continue;
      }
      const matchedTopics: SnapshotTopic[] = x.ordered.filter((t: SnapshotTopic) => matches(t, q));
      const titleHit: boolean = x.p.title.toLowerCase().includes(qLower) || projectNote(x.p).toLowerCase().includes(qLower);
      if (titleHit || matchedTopics.length > 0) {
        filteredList.push({ view: x, matchedTopics });
      }
    }
    const emptyKind: MobileProjectsEmptyKind = resolveMobileProjectsEmptyState({
      shownCount: filteredList.length,
      query: q,
      matchedLooseCount: matchedLoose.length,
      tab,
      totalProjects: views.length,
      historyCount: old.length,
    });
    const showButlerBar: boolean = Boolean(snap.butler_key) && !historyOnly && (!q || matchedLoose.length > 0);
    const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
    const settingsAria: string = hasSettingsDot
      ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
      : '设置';
    const estimateCard = (entry: { view: View; matchedTopics: SnapshotTopic[] }): number => {
      if (historyOnly) return 96;
      const x = entry.view;
      const expanded: boolean = Boolean(q) || expandedKeys.has(x.p.key);
      const count: number = q
        ? (entry.matchedTopics.length || Math.min(x.ordered.length, MOBILE_SUBTOPIC_CAP))
        : expanded
          ? x.ordered.length
          : Math.min(x.ordered.length, MOBILE_SUBTOPIC_CAP);
      const leadRow: number = x.leadWait && x.lead ? 48 : 0;
      const foot: number = ((!q && x.ordered.length > MOBILE_SUBTOPIC_CAP) || x.topics.length + (x.p.older_topic_count ?? 0) > 0) ? 48 : 0;
      return 84 + leadRow + count * 48 + foot;
    };

    return (
      <div
        className="m-lobby-page m-projects-page"
        style={{ '--tw': logoChars } as React.CSSProperties}
        data-screen="mobile-projects"
        data-testid="mobile-projects"
      >
        <header className="m-hdr">
          <div className="m-hdr-left">
            <h1 className="m-hdr-title">专项</h1>
            <span className="m-hdr-sub">
              {live.length} 活跃{old.length > 0 ? ` · ${old.length} 历史` : ''}
            </span>
          </div>
          <div className="m-hdr-right">
            {tidyOn ? <TidyButton compact /> : null}
            {launchOn ? (
              <Link to="/new" className="m-ico-btn" aria-label="新建话题" data-testid="mobile-projects-new">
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

        <MobileOfflineSlot />

        <div ref={mobileScrollRef} className="m-scroll m-scroll-with-tabs m-proj-scroll" data-testid="mobile-projects-scroll">
          <div className="m-proj-ctrl">
            <div className="m-proj-search">
              <Search aria-hidden="true" />
              <input
                type="search"
                value={query}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
                placeholder="搜专项名、话题名或 T 号"
                aria-label="搜索专项或话题"
                data-testid="mobile-projects-search"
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
            <div className="m-proj-segs" role="tablist" aria-label="专项筛选" data-testid="projects-active-toggle">
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'all'}
                className={`m-flt${tab === 'all' ? ' is-on' : ''}`}
                data-testid="projects-filter-all"
                onClick={() => setTab('all')}
              >
                <span>活跃</span>
                {live.length > 0 ? <span className="m-flt-n short">{live.length}</span> : null}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeOnly}
                className={`m-flt${activeOnly ? ' is-on' : ''}${mobileNeedsAttn.length > 0 ? ' is-warn' : ''}`}
                data-testid="projects-filter-active"
                onClick={() => setTab('active')}
              >
                <span>要处理</span>
                {mobileNeedsAttn.length > 0 ? <span className="m-flt-n short">{mobileNeedsAttn.length}</span> : null}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={historyOnly}
                className={`m-flt${historyOnly ? ' is-on' : ''}`}
                data-testid="projects-filter-history"
                onClick={() => setTab('history')}
              >
                <span>历史</span>
                {old.length > 0 ? <span className="m-flt-n short">{old.length}</span> : null}
              </button>
            </div>
          </div>

          <div className="m-proj-body">
            {showButlerBar ? (
              <MobileButlerBar
                ordered={looseOrdered}
                matched={matchedLoose}
                views={looseViews}
                hotKeys={looseHotKeys}
                qKeys={qKeys}
                liveOnline={liveOnline}
                now={now}
                query={q}
                open={butlerOpen}
                onToggle={() => setButlerOpen((v: boolean) => !v)}
              />
            ) : null}

            {filteredList.length > 0 ? (
              <VirtualRows
                items={filteredList}
                scroller={mobileScrollRef}
                estimate={estimateCard}
                keyOf={(entry) => entry.view.p.key}
                gap={12}
                className="m-proj-virt"
                min={12}
                overscan={4}
                row={(entry, _i, p) => (
                  historyOnly ? (
                    <MobileHistoryCard x={entry.view} now={now} query={q} rowProps={p} />
                  ) : (
                    <MobileProjectCard
                      x={entry.view}
                      matchedTopics={entry.matchedTopics}
                      now={now}
                      canNew={canProjectNew}
                      leadUnread={snap.room_unread?.[`lead:${entry.view.p.key}`] ?? 0}
                      query={q}
                      expanded={expandedKeys.has(entry.view.p.key)}
                      onToggleExpand={toggleCardExpand}
                      rowProps={p}
                    />
                  )
                )}
              />
            ) : emptyKind === 'search' ? (
              <div className="m-lobby-empty" data-testid="projects-search-empty">
                <b>没有找到匹配的专项或话题</b>
                <span>换个关键词或 T 号试试。</span>
                <div className="m-empty-acts">
                  <button type="button" className="btn m-empty-cta" onClick={() => setQuery('')}>清空搜索</button>
                </div>
              </div>
            ) : emptyKind === 'history' ? (
              <div className="m-lobby-empty" data-testid="projects-history-empty">
                <b>当前没有历史专项</b>
                <span>已结束或暂停的专项会归类到这里。</span>
                <div className="m-empty-acts">
                  <button type="button" className="btn m-empty-cta" onClick={() => setTab('all')}>查看活跃专项</button>
                </div>
              </div>
            ) : emptyKind === 'attention' ? (
              <div className="m-lobby-empty" data-testid="projects-active-empty">
                <b>现在没有要处理的专项</b>
                <span>有待拍板、停住或新结果的专项会排在这里。</span>
                <div className="m-empty-acts">
                  <button type="button" className="btn m-empty-cta" onClick={() => setTab('all')}>查看活跃专项</button>
                </div>
              </div>
            ) : emptyKind === 'quiet-only' ? (
              <div className="m-lobby-empty" data-testid="projects-quiet-empty">
                <b>近 {QUIET_DAYS} 天没有活跃的专项</b>
                <span>已有 {old.length} 个专项已结束或超过 {QUIET_DAYS} 天未活动，都收在「历史」里。</span>
                <div className="m-empty-acts">
                  <button
                    type="button"
                    className="btn pri m-empty-cta"
                    data-testid="projects-empty-view-history"
                    onClick={() => setTab('history')}
                  >
                    查看历史专项（{old.length}）
                  </button>
                  <Link to="/butler" className="btn m-empty-cta" data-testid="projects-empty-butler">
                    找管家建专项
                  </Link>
                </div>
              </div>
            ) : emptyKind === 'truly-empty' ? (
              <div className="m-lobby-empty" data-testid="projects-empty">
                <b>还没有专项</b>
                <span>向管家交代长期任务，会自动建立专项并配一位负责人。</span>
                <div className="m-empty-acts">
                  <Link to="/butler" className="btn pri m-empty-cta" data-testid="projects-empty-butler">
                    找管家建专项
                  </Link>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    );
  }

  // 桌面端保持原样：与侧栏「只看活跃」同一套计数（含所有活跃普通话题 + 在跑/排队/等你的专项负责人）
  const totalLiveTopics: number = countScopeLive({
    scope: 'all',
    looseLive: looseHot.length,
    allTopicLive: topics.filter((t: SnapshotTopic) => viewFor(t).live).length,
    projects: views.map((x: View) => ({ key: x.p.key, topicLive: x.hot.length, leadLive: x.leadLive })),
  });
  const sub: string = views.length
    ? `${views.length} 个${old.length ? `（含历史 ${old.length}）` : ''}${act ? ` · ${act} 个要你处理` : ''}`
    : '';
  const showButlerCard: boolean = !historyOnly && Boolean(snap.butler_key) && (!activeOnly || looseHot.length > 0 || butlerRole.live);
  const visibleLive: View[] = historyOnly ? [] : (activeOnly ? live.filter((x: View) => x.hot.length > 0 || x.rank < 2) : live);
  const activeEmpty: boolean = activeOnly && !showButlerCard && visibleLive.length === 0;
  const toggleOld = (): void => {
    setPref('projects.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  const segControl: React.ReactNode = (
    <div className="pl-seg" role="group" aria-label="视图切换" data-testid="projects-active-toggle">
      <button
        type="button"
        className={tab === 'all' ? 'on' : ''}
        aria-pressed={tab === 'all'}
        data-testid="projects-filter-all"
        onClick={() => setTab('all')}
      >
        全部
      </button>
      <button
        type="button"
        className={activeOnly ? 'on' : ''}
        aria-pressed={activeOnly}
        data-testid="projects-filter-active"
        onClick={() => setTab(activeOnly ? 'all' : 'active')}
      >
        只看活跃 {totalLiveTopics}
      </button>
      {old.length > 0 || historyOnly ? (
        <button
          type="button"
          className={historyOnly ? 'on' : ''}
          aria-pressed={historyOnly}
          data-testid="projects-filter-history"
          onClick={() => setTab(historyOnly ? 'all' : 'history')}
        >
          历史专项 {old.length}
        </button>
      ) : null}
    </div>
  );
  const headRight: React.ReactNode = (
    <div className="pl-head-acts">
      {segControl}
      {tidyOn ? <TidyButton compact /> : null}
    </div>
  );
  return (
    <>
      <Head title="专项" sub={sub || undefined} right={headRight} />
      <div className="scroll pl-page" style={{ '--tw': logoChars } as React.CSSProperties}>
        <div className="pl-col">
          {historyOnly ? (
            old.length > 0 ? (
              <section className="pl-old open pl-old-solo" aria-label="历史专项" data-testid="projects-history-list">
                {old.map((x: View) => <HistoryProjectRow key={x.p.key} x={x} now={now} />)}
              </section>
            ) : (
              <div className="pl-empty" data-testid="projects-history-empty">
                <p>当前没有历史专项</p>
                <button type="button" className="btn sm" onClick={() => setTab('all')}>查看全部</button>
              </div>
            )
          ) : (
            <>
              {showButlerCard ? (
                <ButlerCard
                  butlerTopic={butlerTopic}
                  ordered={looseOrdered}
                  views={looseViews}
                  hot={looseHot}
                  hotKeys={looseHotKeys}
                  qKeys={qKeys}
                  liveOnline={liveOnline}
                  now={now}
                  launchOn={launchOn}
                  activeOnly={activeOnly}
                />
              ) : null}
              {!views.length && !activeOnly ? (
                <p className="pl-empty">{tidyOn ? '还没有专项。向管家交代长期任务会自动建立专项，也可点击右上角「整理」归类现有话题。' : '还没有专项。向管家交代长期任务会自动建立专项。'}</p>
              ) : null}
              {visibleLive.map((x: View) => <ProjectCard key={x.p.key} x={x} now={now} snap={snap} canNew={canProjectNew} activeOnly={activeOnly} />)}
              {activeEmpty ? (
                <div className="pl-empty" data-testid="projects-active-empty">
                  <p>当前没有活跃话题</p>
                  <button type="button" className="btn sm" onClick={() => setTab('all')}>查看全部</button>
                </div>
              ) : null}
              {!activeOnly && old.length ? (
                <section className={`pl-old${oldOpen || live.length === 0 ? ' open' : ''}`} data-testid="projects-history-section">
                  <div className="pl-old-bar">
                    <button
                      type="button"
                      className="pl-oldh"
                      onClick={toggleOld}
                      aria-expanded={oldOpen || live.length === 0}
                      data-testid="projects-history-toggle"
                    >
                      <ChevronRight aria-hidden="true" />
                      <span>历史专项</span>
                      <em>{old.length}</em>
                    </button>
                    <button
                      type="button"
                      className="pl-old-solo-btn short"
                      data-testid="projects-history-solo-btn"
                      onClick={() => setTab('history')}
                    >
                      只看历史 ›
                    </button>
                  </div>
                  {oldOpen || live.length === 0
                    ? old.map((x: View) => <HistoryProjectRow key={x.p.key} x={x} now={now} />)
                    : null}
                </section>
              ) : null}
            </>
          )}
        </div>
      </div>
    </>
  );
};

export default ProjectsPage;
