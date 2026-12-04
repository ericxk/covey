/** 方案 1 主区顶部多话题 / 多专项 / 多讨论组工作标签栏：支持常驻挂起活跃标签、状态点显示、点击秒切、关闭与 Alt+1..9 快捷键。 */
import React, { useEffect, useMemo, useRef } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Folder, LayoutDashboard, UsersRound, X } from 'lucide-react';
import type { DiscussionSummary, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useDiscussions, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { intentProps } from '@client/src/lib/navIntent';
import { Dot } from './ui';
import { listTone } from './topicText';
import { groupTag } from './groups';
import { type ToneKey } from './lib';
import { RoleAvatar } from './RoleAvatar';
import { hasOwnName, leadLabel } from './leadProfile';
import { discussionsOn, stateOf } from './discussionView';
import {
  closeOtherWorkTabs,
  closeWorkTab,
  isSettingsPath,
  parseWorkRoute,
  pruneWorkTabs,
  syncRouteToWorkTabs,
  tabId,
  tabPath,
  useWorkTabs,
  type WorkTab,
} from './workTabs';

export const WorkTabBar: React.FC = () => {
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const tabs: readonly WorkTab[] = useWorkTabs();
  const stripRef = useRef<HTMLDivElement>(null);
  // 讨论组标签（v66）：讨论组开着、标签栏里有讨论组时才取列表（侧栏开着讨论组一节时本来就在取，同一份缓存）
  const settings = useSettings().data?.data;
  const groupsOn: boolean = discussionsOn(settings?.discussions, settings?.ops);
  const hasGroupTab: boolean = tabs.some((t: WorkTab) => t.type === 'discussion');
  const groups = useDiscussions(groupsOn && hasGroupTab);

  // 每次路由变化时自动记录非设置工作区地址，并将访问的话题/专项挂进标签栏
  useEffect(() => {
    syncRouteToWorkTabs(loc.pathname, loc.search);
  }, [loc.pathname, loc.search]);

  // 快照就绪后，清理已经不存在的话题或专项标签（至少存在话题数据时才清理，避免骨架期误清）
  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of snap?.topics ?? []) m.set(t.key, t);
    return m;
  }, [snap?.topics]);

  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of snap?.projects ?? []) m.set(p.key, p);
    return m;
  }, [snap?.projects]);

  const groupMap = useMemo(() => {
    const m = new Map<string, DiscussionSummary>();
    for (const d of groups.data?.data.items ?? []) m.set(d.id, d);
    return m;
  }, [groups.data]);
  // 讨论组列表取到了才清讨论组标签；讨论组关了（设置快照到了、开关是关的）就都清掉
  const groupKeys: ReadonlySet<string> | null = groups.data ? new Set(groupMap.keys()) : settings && !groupsOn ? new Set<string>() : null;

  useEffect(() => {
    if (!snap || (!snap.topics.length && !snap.projects.length)) return;
    pruneWorkTabs(new Set(topicMap.keys()), new Set(projectMap.keys()), groupKeys);
  }, [snap, topicMap, projectMap, groupKeys]);

  // Alt+1..9 瞬切第 1–9 个工作标签
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.isComposing) return;
      if (isSettingsPath(loc.pathname)) return;
      const n: number = Number(e.key);
      if (n < 1 || n > 9) return;
      const target: WorkTab | undefined = tabs[n - 1];
      if (!target) return;
      e.preventDefault();
      void nav(tabPath(target));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [tabs, loc.pathname, nav]);

  // 当前激活标签自动滚动进视野
  const active: WorkTab | null = parseWorkRoute(loc.pathname);
  const activeId: string = active ? tabId(active) : '';
  useEffect(() => {
    if (!activeId || !stripRef.current) return;
    const el: HTMLElement | null = stripRef.current.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(activeId)}"]`);
    el?.scrollIntoView({ inline: 'nearest', block: 'nearest' });
  }, [activeId]);

  if (isSettingsPath(loc.pathname) || !tabs.length) return null;

  const onClose = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    const next: string | null = closeWorkTab(tb, loc.pathname);
    if (next) void nav(next);
  };

  const onBoard: boolean = loc.pathname === '/';

  return (
    <div className="wt-bar" role="navigation" aria-label="工作标签页" data-testid="work-tabbar">
      <Link to="/" className={`wt-home${onBoard ? ' on' : ''}`} title="返回看板" {...intentProps('/')}>
        <LayoutDashboard aria-hidden="true" />
        <span>看板</span>
      </Link>
      <div className="wt-strip" ref={stripRef} role="tablist" aria-label="已打开的话题、专项与讨论组">
        {tabs.map((tb: WorkTab, idx: number) => {
          const id: string = tabId(tb);
          const to: string = tabPath(tb);
          const isOn: boolean = id === activeId;
          const shortcut: string = idx < 9 ? `（Alt+${idx + 1}）` : '';
          if (tb.type === 'discussion') {
            const d: DiscussionSummary | undefined = groupMap.get(tb.key);
            const title: string = d?.title ?? '讨论组';
            const st = d ? stateOf(d) : null;
            return (
              <div
                key={id}
                data-tab-id={id}
                role="tab"
                aria-selected={isOn}
                className={`wt-tab${isOn ? ' on' : ''}`}
                onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
              >
                <Link to={to} className="wt-link" title={`讨论组「${title}」${st ? ` · ${st.word}` : ''}${shortcut}`} {...intentProps(to)}>
                  {st && st.tone !== 'idle' ? <Dot tone={st.tone} /> : <UsersRound className="wt-ic" aria-hidden="true" />}
                  <span className="wt-lbl">{title}</span>
                </Link>
                <button type="button" className="wt-x" aria-label={`关闭标签 ${title}`} title="关闭标签" onClick={(e: React.MouseEvent) => onClose(tb, e)}>
                  <X aria-hidden="true" />
                </button>
              </div>
            );
          }
          if (tb.type === 'project') {
            const p: SnapshotProject | undefined = projectMap.get(tb.key);
            // 负责人资料（v66）：起了名字的写名字，头像是负责人的
            const title: string = p ? leadLabel(p) : tb.key;
            const lead: SnapshotTopic | undefined = p?.lead_topic_key ? topicMap.get(p.lead_topic_key) : undefined;
            const leadTone: ToneKey | null = lead ? listTone(lead) : null;
            const showDot: boolean = !!leadTone && (leadTone === 'waiting' || leadTone === 'stopped' || leadTone === 'stuck' || leadTone === 'running' || leadTone === 'result');
            return (
              <div
                key={id}
                data-tab-id={id}
                role="tab"
                aria-selected={isOn}
                className={`wt-tab${isOn ? ' on' : ''}`}
                onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
              >
                <Link to={to} className="wt-link" title={`${p && title !== p.title ? `${title} · 专项「${p.title}」` : `与「${title}」负责人对话`}${shortcut}`} {...intentProps(to)}>
                  {p && (hasOwnName(p) || p.lead_profile?.avatar) ? (
                    <span className="wt-av">
                      <RoleAvatar name={p.avatar} size={16} />
                      {showDot && leadTone ? <Dot tone={leadTone} /> : null}
                    </span>
                  ) : showDot && leadTone ? <Dot tone={leadTone} /> : <Folder className="wt-ic" aria-hidden="true" />}
                  <span className="wt-lbl">{title}</span>
                </Link>
                <button type="button" className="wt-x" aria-label={`关闭标签 ${title}`} title="关闭标签" onClick={(e: React.MouseEvent) => onClose(tb, e)}>
                  <X aria-hidden="true" />
                </button>
              </div>
            );
          }
          const t: SnapshotTopic | undefined = topicMap.get(tb.key);
          const tone: ToneKey = t ? listTone(t) : 'idle';
          const code: string = t?.number ? `T${t.number}` : '';
          const group: string = t?.chat ? groupTag(t) : '';
          const label: string = t ? (group ? `${group} · ${t.title}` : t.title) : tb.key;
          return (
            <div
              key={id}
              data-tab-id={id}
              role="tab"
              aria-selected={isOn}
              className={`wt-tab${isOn ? ' on' : ''}${t?.unseen ? ' unseen' : ''}`}
              onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
            >
              <Link to={to} className="wt-link" title={`${code ? `${code} ` : ''}${label}${shortcut}`} {...intentProps(to)}>
                <Dot tone={tone} />
                {code ? <span className="wt-code">{code}</span> : null}
                <span className="wt-lbl">{label}</span>
              </Link>
              <button type="button" className="wt-x" aria-label={`关闭标签 ${code || label}`} title="关闭标签" onClick={(e: React.MouseEvent) => onClose(tb, e)}>
                <X aria-hidden="true" />
              </button>
            </div>
          );
        })}
      </div>
      {tabs.length > 2 ? (
        <button
          type="button"
          className="wt-clear"
          title="关闭其余标签"
          onClick={() => closeOtherWorkTabs(loc.pathname)}
        >
          清其余
        </button>
      ) : null}
    </div>
  );
};
