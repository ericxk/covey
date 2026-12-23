/**
 * 电脑话题页头的「⋯」（基于 Base UI Popover）：
 * - 话题主区（.a-center）变窄时容器查询收起部分次要操作，打开时实时列此刻被收起的那几项（headFold.ts）；
 * - 支持内嵌切换到「会话上下文」面板并返回菜单；
 * - 依托 Base UI Popover 统一管定位、焦点、Esc、外部点击、挂 .cv 与保活失活自动关闭。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ChevronRight, CornerUpLeft, ExternalLink, FolderInput, FolderOutput, Link2, MessageSquarePlus, MoreHorizontal, PanelRight, Pin, Search, Share2, Sparkles, Trash2, UserCheck, UserPlus, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { copyActionLink, topicActionFlags, topicHref, useActionCaps, type TopicCustodyFlags } from './actions';
import { moveTopicToProject } from './TitleEdit';
import { branchOriginWord } from './branchContext';
import {
  ScopeAutonomyIcon,
  TopicAutonomyInlinePanel,
  useTopicAutonomySummary,
} from './AutonomyScopeControl';
import { foldedIn, watchFolds, type HeadFold } from './headFold';
import { isLeftGroup } from './groups';
import { pinnedNow, usePinTopic } from './PinBits';
import { useTopicOverlayOps } from './sendOp';
import { SessionPanelBody, SessionRing } from './SessionChip';
import { healthView, type HealthView } from './sessionHealth';
import { nextMenuFocusIndex } from './splitLayout';
import { CUSTODY_WORDS } from './TopicCustody';

type View = 'menu' | 'session' | 'autonomy' | 'move';

const TopicHeadMoveEntry: React.FC<{ t: SnapshotTopic; onOpen: () => void }> = ({ t, onOpen }) => {
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const tFlags = topicActionFlags(t, caps, snap?.projects ?? []);
  if (!tFlags.move || (!tFlags.moveOut && tFlags.moveTargets.length === 0)) return null;
  return (
    <button
      type="button"
      role="menuitem"
      className="wt-mi sp-more-item"
      data-testid="topic-head-more-move"
      onClick={onOpen}
    >
      <FolderInput className="sp-more-ic" aria-hidden="true" />
      <span className="sp-more-tx">更换所属专项</span>
      <ChevronRight className="sp-more-chev" aria-hidden="true" />
    </button>
  );
};

const TopicHeadMovePanel: React.FC<{ t: SnapshotTopic; onBack: () => void; onDone: () => void }> = ({ t, onBack, onDone }) => {
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const [query, setQuery] = useState<string>('');
  const tFlags = topicActionFlags(t, caps, snap?.projects ?? []);
  const q: string = query.trim().toLowerCase();
  const targets: SnapshotProject[] = q
    ? tFlags.moveTargets.filter((p: SnapshotProject) => p.title.toLowerCase().includes(q))
    : tFlags.moveTargets;
  return (
    <div className="sp-more-move" data-testid="topic-head-more-move-box">
      <div className="sp-more-subhead">
        <button type="button" className="sp-more-back" onClick={onBack} aria-label="返回更多操作">
          <ArrowLeft className="sp-more-ic" aria-hidden="true" />
          <span>更换所属专项</span>
        </button>
      </div>
      {tFlags.moveTargets.length >= 8 ? (
        <div className="tp-ctx-search">
          <Search aria-hidden="true" />
          <input
            type="search"
            value={query}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
              if (e.key === 'Escape' && query) {
                e.stopPropagation();
                setQuery('');
              }
            }}
            placeholder="搜目标专项"
            aria-label="搜索目标专项"
            data-testid="topic-head-more-move-search"
          />
          {query ? (
            <button
              type="button"
              className="tp-ctx-search-x"
              aria-label="清空搜索"
              onClick={() => setQuery('')}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </div>
      ) : null}
      <div className="tp-ctx-targets">
        {tFlags.moveOut ? (
          <button
            type="button"
            role="menuitem"
            className="wt-mi sp-more-item"
            data-testid="topic-head-more-move-out"
            onClick={() => {
              moveTopicToProject(qc, t, null);
              onDone();
            }}
          >
            <FolderOutput className="sp-more-ic" aria-hidden="true" />
            <span className="sp-more-tx">移出专项</span>
          </button>
        ) : null}
        {targets.map((p: SnapshotProject) => (
          <button
            key={p.key}
            type="button"
            role="menuitem"
            className="wt-mi sp-more-item"
            data-testid="topic-head-more-move-in"
            onClick={() => {
              moveTopicToProject(qc, t, p.key, p.title);
              onDone();
            }}
          >
            <FolderInput className="sp-more-ic" aria-hidden="true" />
            <span className="sp-more-tx">归入「{p.title}」</span>
          </button>
        ))}
        {q && targets.length === 0 ? (
          <div className="tp-ctx-empty">没有找到匹配的专项</div>
        ) : null}
      </div>
    </div>
  );
};

export const TopicHeadMore: React.FC<{
  t: SnapshotTopic;
  project?: SnapshotProject;
  title: string;
  meta: string;
  drawerCount: string;
  canPin: boolean;
  canCopyLink: boolean;
  onOpenDrawer: () => void;
  onInvite?: () => void;
  onBranchTopic?: () => void;
  onBranchMerge?: () => void;
  branchMergeLabel?: string;
  onBranchDiscard?: () => void;
  custody: TopicCustodyFlags;
  onHandBack: () => void;
  onTakeOver: () => void;
}> = ({ t, project, title, meta, drawerCount, canPin, canCopyLink, onOpenDrawer, onInvite, onBranchTopic, onBranchMerge, branchMergeLabel, onBranchDiscard, custody, onHandBack, onTakeOver }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [view, setView] = useState<View>('menu');
  const [folded, setFolded] = useState<ReadonlySet<HeadFold>>(() => new Set<HeadFold>());
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const pinTopic = usePinTopic();
  const overlayOps = useTopicOverlayOps(t.key);
  const topicAutonomy = useTopicAutonomySummary(t, project);

  const close = useCallback((): void => {
    setOpen(false);
    setView('menu');
  }, []);

  useEffect(() => {
    close();
  }, [t.key, close]);

  useEffect(() => {
    if (!open) return undefined;
    return watchFolds(btn.current?.closest('.a-hmeta'), (next: ReadonlySet<HeadFold>) => {
      setFolded(next);
    });
  }, [open]);

  const onOpenChange = (next: boolean): void => {
    if (next) {
      setFolded(foldedIn(btn.current?.closest('.a-hmeta')));
      setView('menu');
    } else {
      setView('menu');
    }
    setOpen(next);
  };

  const onKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.nativeEvent.isComposing || view !== 'menu') return;
    const items: HTMLElement[] = Array.from(pop.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    const next: number | null = nextMenuFocusIndex(items.indexOf(document.activeElement as HTMLElement), items.length, e.key);
    if (next !== null) {
      e.preventDefault();
      items[next]?.focus();
    }
  };

  const sess: HealthView | null = open && folded.has('sess') ? healthView(t, Date.now()) : null;
  const isPinned: boolean = pinnedNow(t, overlayOps);
  const projKey: string = t.project_key ?? '';
  const chatUrl: string = t.chat?.open_url ?? '';
  const foldItems: React.ReactNode[] = [];
  if (folded.has('drawer')) {
    foldItems.push(
      <button
        key="drawer"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-drawer"
        onClick={() => {
          close();
          onOpenDrawer();
        }}
      >
        <PanelRight className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">进度与产物</span>
        {drawerCount ? <span className="sp-more-cnt short">{drawerCount}</span> : null}
      </button>,
    );
  }
  if (sess) {
    foldItems.push(
      <button key="sess" type="button" role="menuitem" className="wt-mi sp-more-item" data-testid="topic-head-more-session" onClick={() => setView('session')}>
        <SessionRing pct={sess.pct} tone={sess.tone} size={14} />
        <span className="sp-more-tx">会话上下文</span>
        <span className="sp-more-cnt short">{sess.short}</span>
      </button>,
    );
  }
  if (folded.has('autonomy') && topicAutonomy.eligible && topicAutonomy.view) {
    foldItems.push(
      <button
        key="autonomy"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-autonomy"
        onClick={() => setView('autonomy')}
      >
        <ScopeAutonomyIcon tone={topicAutonomy.view.tone} className="sp-more-ic" />
        <span className="sp-more-tx">托管设置</span>
        <span className="sp-more-cnt short">{topicAutonomy.chipLabel}</span>
      </button>,
    );
  }
  if (folded.has('custody') && custody.handBack) {
    foldItems.push(
      <button
        key="custody"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-custody-handback"
        disabled={Boolean(custody.handBackBlocked)}
        title={custody.handBackBlocked || CUSTODY_WORDS.handBackSub}
        onClick={() => {
          close();
          onHandBack();
        }}
      >
        <CornerUpLeft className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">{CUSTODY_WORDS.handBack}</span>
        <span className="sp-more-cnt short">{CUSTODY_WORDS.owner}</span>
      </button>,
    );
  }
  if (folded.has('branch_merge') && onBranchMerge) {
    foldItems.push(
      <button
        key="branch_merge"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-branch-merge-menu"
        onClick={() => {
          close();
          onBranchMerge();
        }}
      >
        <Sparkles className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">{branchMergeLabel?.startsWith('带回') || !t.branched_from ? branchMergeLabel : `提炼并回${branchOriginWord(t.branched_from)}`}</span>
      </button>,
    );
  }
  if (folded.has('branch_discard') && onBranchDiscard) {
    foldItems.push(
      <button
        key="branch_discard"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-branch-discard-menu"
        onClick={() => {
          close();
          onBranchDiscard();
        }}
      >
        <Trash2 className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">舍弃这条支线</span>
      </button>,
    );
  }
  if (folded.has('pin') && canPin) {
    foldItems.push(
      <button
        key="pin"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-pin"
        onClick={() => {
          close();
          pinTopic(t, !isPinned);
        }}
      >
        <Pin className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">{isPinned ? '取消置顶' : '置顶'}</span>
      </button>,
    );
  }
  if (folded.has('proj') && projKey) {
    foldItems.push(
      <Link key="proj" role="menuitem" className="wt-mi sp-more-item" to={`/projects/${encodeURIComponent(projKey)}`} onClick={close}>
        <Share2 className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在专项里看</span>
      </Link>,
    );
  }
  if (folded.has('chat') && chatUrl) {
    foldItems.push(
      <a key="chat" role="menuitem" className="wt-mi sp-more-item" href={chatUrl} target="_blank" rel="noreferrer" onClick={close}>
        <ExternalLink className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在飞书打开</span>
      </a>,
    );
  }
  const hasTail: boolean = canCopyLink || Boolean(onInvite) || Boolean(onBranchTopic);

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <RouteCloseGuard open={open} onClose={close} />
      <PopoverTrigger
        render={
          <button
            ref={btn}
            type="button"
            className={`btn sm a-hmore${open ? ' on' : ''}`}
            aria-label="话题更多操作"
            title="更多操作"
            data-testid="topic-head-more"
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        }
      />
      <PopoverContent
        align="end"
        side="bottom"
        sideOffset={6}
        className={`wt-menu sp-more-pop a-hmore-pop p-1${view === 'session' ? ' is-session w-[376px]' : view === 'autonomy' ? ' w-[308px]' : view === 'move' ? ' w-[268px]' : ' w-[248px]'}`}
        data-testid="topic-head-more-pop"
        aria-label="话题更多操作"
      >
        <div ref={pop} role={view === 'menu' ? 'menu' : 'region'} onKeyDown={onKey}>
          {view === 'session' ? (
            <div className="sp-more-session">
              <div className="sp-more-subhead">
                <button type="button" className="sp-more-back" onClick={() => setView('menu')} aria-label="返回更多操作">
                  <ArrowLeft className="sp-more-ic" aria-hidden="true" />
                  <span>会话上下文</span>
                </button>
              </div>
              <SessionPanelBody topic={t} onClose={close} />
            </div>
          ) : view === 'autonomy' ? (
            <div className="sp-more-session">
              <div className="sp-more-subhead">
                <button type="button" className="sp-more-back" onClick={() => setView('menu')} aria-label="返回更多操作">
                  <ArrowLeft className="sp-more-ic" aria-hidden="true" />
                  <span>话题托管设置</span>
                </button>
              </div>
              <TopicAutonomyInlinePanel topic={t} project={project} onDone={close} onNavigateSettings={close} />
            </div>
          ) : view === 'move' && open ? (
            <TopicHeadMovePanel t={t} onBack={() => setView('menu')} onDone={close} />
          ) : (
            <>
              <div className="a-hmore-head">
                <b>{t.number ? `T${t.number} ${title}` : title}</b>
                {meta ? <span>{meta}</span> : null}
                {isLeftGroup(t) ? <span>已退群，只能看和整理</span> : null}
              </div>
              {custody.takeOver ? (
                <>
                  <div className="wt-msep" role="separator" />
                  <button
                    type="button"
                    role="menuitem"
                    className="wt-mi sp-more-item"
                    data-testid="topic-head-more-custody-takeover"
                    title={CUSTODY_WORDS.takeOverSub}
                    onClick={() => {
                      close();
                      onTakeOver();
                    }}
                  >
                    <UserCheck className="sp-more-ic" aria-hidden="true" />
                    <span className="sp-more-tx">{CUSTODY_WORDS.takeOver}</span>
                    <span className="sp-more-cnt short">{CUSTODY_WORDS.lead}</span>
                  </button>
                </>
              ) : null}
              {foldItems.length ? <div className="wt-msep" role="separator" /> : null}
              {foldItems}
              {open ? <TopicHeadMoveEntry t={t} onOpen={() => setView('move')} /> : null}
              {hasTail ? <div className="wt-msep" role="separator" /> : null}
              {canCopyLink ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="topic-head-more-copy"
                  onClick={() => {
                    copyActionLink(topicHref(t.key));
                    close();
                  }}
                >
                  <Link2 className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">复制链接</span>
                </button>
              ) : null}
              {onBranchTopic ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="topic-head-more-branch"
                  onClick={() => {
                    close();
                    onBranchTopic();
                  }}
                >
                  <MessageSquarePlus className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">带上下文另开话题</span>
                </button>
              ) : null}
              {onInvite ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi sp-more-item"
                  data-testid="topic-head-more-invite"
                  onClick={() => {
                    close();
                    onInvite();
                  }}
                >
                  <UserPlus className="sp-more-ic" aria-hidden="true" />
                  <span className="sp-more-tx">请人一起看</span>
                </button>
              ) : null}
            </>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
};
