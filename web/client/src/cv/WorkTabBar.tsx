/** 方案 1 主区顶部多话题 / 多专项工作标签栏：支持常驻挂起活跃标签、状态点显示、点击秒切、关闭与 Alt+1..9 快捷键。 */
import React, { useEffect, useMemo, useRef } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Folder, LayoutDashboard, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { intentProps } from '@client/src/lib/navIntent';
import { Dot } from './ui';
import { listTone } from './topicText';
import { groupTag } from './groups';
import { type ToneKey } from './lib';
import { useProjectRenameIntents, useRenameIntents } from './TitleEdit';
import { RENAME_MS } from '@client/src/data/topicRename';
import {
  closeOtherWorkTabs,
  closeWorkTab,
  isMacPlatform,
  isSettingsPath,
  matchTabShortcut,
  parseWorkRoute,
  pruneWorkTabs,
  syncRouteToWorkTabs,
  tabId,
  tabPath,
  tabShortcutHint,
  useWorkTabs,
  type WorkTab,
} from './workTabs';

export const WorkTabBar: React.FC = () => {
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const topicRenames = useRenameIntents();
  const projectRenames = useProjectRenameIntents();
  const tabs: readonly WorkTab[] = useWorkTabs();
  const stripRef = useRef<HTMLDivElement>(null);

  // 每次路由变化时自动记录非设置工作区地址，并将访问的话题/专项挂进标签栏
  useEffect(() => {
    syncRouteToWorkTabs(loc.pathname, loc.search);
  }, [loc.pathname, loc.search]);

  // 快照就绪后，清理已经不存在的话题或专项标签（至少存在话题数据时才清理，避免骨架期误清）
  const topicMap = useMemo(() => {
    const now: number = Date.now();
    const m = new Map<string, SnapshotTopic>();
    for (const t of snap?.topics ?? []) {
      const it = topicRenames.get(t.key);
      m.set(t.key, it && now - it.t <= RENAME_MS && it.title ? { ...t, title: it.title } : t);
    }
    return m;
  }, [snap?.topics, topicRenames]);

  const projectMap = useMemo(() => {
    const now: number = Date.now();
    const m = new Map<string, SnapshotProject>();
    for (const p of snap?.projects ?? []) {
      const it = projectRenames.get(p.key);
      m.set(p.key, it && now - it.t <= RENAME_MS && it.title ? { ...p, title: it.title } : p);
    }
    return m;
  }, [snap?.projects, projectRenames]);

  useEffect(() => {
    if (!snap || (!snap.topics.length && !snap.projects.length)) return;
    pruneWorkTabs(new Set(topicMap.keys()), new Set(projectMap.keys()));
  }, [snap, topicMap, projectMap]);

  const active: WorkTab | null = parseWorkRoute(loc.pathname);
  const activeId: string = active ? tabId(active) : '';
  const mac: boolean = useMemo(() => isMacPlatform(), []);

  // 类浏览器快捷键：Ctrl+Tab / Ctrl+Shift+Tab、Cmd+1..9（macOS）、Option/Alt+1..9（物理键 e.code）、Option+[ / ]、Option+W
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (isSettingsPath(loc.pathname)) return;
      const act = matchTabShortcut(e, tabs, activeId, mac);
      if (!act) return;
      e.preventDefault();
      if (act.type === 'switch') {
        void nav(tabPath(act.tab));
      } else {
        const next: string | null = closeWorkTab(act.tab, loc.pathname);
        if (next) void nav(next);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [tabs, activeId, loc.pathname, nav, mac]);

  // 当前激活标签自动滚动进视野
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
  const keepClick = (e: React.MouseEvent): void => {
    if (e.button === 0) e.preventDefault();
  };

  return (
    <div
      className="wt-bar"
      role="navigation"
      aria-label="工作标签页"
      data-testid="work-tabbar"
      onDragStart={(e: React.DragEvent) => e.preventDefault()}
    >
      <Link to="/" className={`wt-home${onBoard ? ' on' : ''}`} title="返回看板" draggable={false} onMouseDown={keepClick} {...intentProps('/')}>
        <LayoutDashboard aria-hidden="true" />
        <span>看板</span>
      </Link>
      <div className="wt-strip" ref={stripRef} role="tablist" aria-label="已打开的话题与专项">
        {tabs.map((tb: WorkTab, idx: number) => {
          const id: string = tabId(tb);
          const to: string = tabPath(tb);
          const isOn: boolean = id === activeId;
          const shortcut: string = tabShortcutHint(idx, tabs.length, mac);
          if (tb.type === 'project') {
            const p: SnapshotProject | undefined = projectMap.get(tb.key);
            const title: string = p?.title ?? tb.key;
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
                <Link to={to} className="wt-link" title={`与「${title}」负责人对话${shortcut}`} draggable={false} onMouseDown={keepClick} {...intentProps(to)}>
                  {showDot && leadTone ? <Dot tone={leadTone} /> : <Folder className="wt-ic" aria-hidden="true" />}
                  <span className="wt-lbl">{title}</span>
                </Link>
                <button type="button" className="wt-x" aria-label={`关闭标签 ${title}`} title="关闭标签" onMouseDown={keepClick} onClick={(e: React.MouseEvent) => onClose(tb, e)}>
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
              <Link to={to} className="wt-link" title={`${code ? `${code} ` : ''}${label}${shortcut}`} draggable={false} onMouseDown={keepClick} {...intentProps(to)}>
                <Dot tone={tone} />
                {code ? <span className="wt-code">{code}</span> : null}
                <span className="wt-lbl">{label}</span>
              </Link>
              <button type="button" className="wt-x" aria-label={`关闭标签 ${code || label}`} title="关闭标签" onMouseDown={keepClick} onClick={(e: React.MouseEvent) => onClose(tb, e)}>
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
          onMouseDown={keepClick}
          onClick={() => closeOtherWorkTabs(loc.pathname)}
        >
          清其余
        </button>
      ) : null}
    </div>
  );
};
