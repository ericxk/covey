/**
 * 电脑话题页头的「⋯」：话题主区（.a-center）变窄时，desktop-v3.css 的容器查询按宽度把次要操作一颗颗从页头收起，
 * 打开时只列此刻被收起的那几颗（headFold.ts 的 foldedIn）。
 * 菜单开着时主区变宽变窄，列表跟着页头此刻收起的那几颗刷新（headFold.ts 的 watchFolds）。
 * 菜单顶上总有话题编号、全名和群与引擎那一行（窄的时候标题和群标签让位，在这里看全），末尾是复制链接、请人一起看。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { ArrowLeft, ExternalLink, Link2, MoreHorizontal, PanelRight, Pin, Share2, UserPlus } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { copyActionLink, topicHref } from './actions';
import { foldedIn, watchFolds, type HeadFold } from './headFold';
import { isLeftGroup } from './groups';
import { pinnedNow, usePinTopic } from './PinBits';
import { useTopicOverlayOps } from './sendOp';
import { SessionPanelBody, SessionRing } from './SessionChip';
import { healthView, type HealthView } from './sessionHealth';
import { nextMenuFocusIndex } from './splitLayout';
import { keepTabInside } from './popDismiss';
import { portalRoot, useFloatingPop } from './useFloatingPop';

type View = 'menu' | 'session';

export const TopicHeadMore: React.FC<{
  t: SnapshotTopic;
  title: string;
  meta: string;
  drawerCount: string;
  canPin: boolean;
  canCopyLink: boolean;
  onOpenDrawer: () => void;
  onInvite?: () => void;
}> = ({ t, title, meta, drawerCount, canPin, canCopyLink, onOpenDrawer, onInvite }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [view, setView] = useState<View>('menu');
  const [folded, setFolded] = useState<ReadonlySet<HeadFold>>(() => new Set<HeadFold>());
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const pinTopic = usePinTopic();
  const overlayOps = useTopicOverlayOps(t.key);
  const close = useCallback((restoreFocus?: boolean): void => {
    setOpen(false);
    setView('menu');
    if (restoreFocus) window.requestAnimationFrame(() => btn.current?.focus());
  }, []);
  const onAway = useCallback((): void => close(), [close]);
  const popStyle = useFloatingPop({
    open,
    triggerRef: btn,
    popRef: pop,
    width: view === 'session' ? 376 : 248,
    estHeight: view === 'session' ? 390 : 280,
    align: 'right',
    onClose: onAway,
  });

  useEffect(() => {
    close();
  }, [t.key, close]);

  // 焦点一直留在浮层里：打开或从详情返回时落在第一项（方向键在各项间走），进详情时落在返回钮；
  // 浮层本身也能接焦点（tabIndex -1），点了菜单顶上的字焦点留在浮层里，Esc 照样由浮层收起、焦点回到「⋯」
  useEffect(() => {
    if (!open) return undefined;
    const raf: number = window.requestAnimationFrame(() => {
      pop.current?.querySelector<HTMLElement>(view === 'menu' ? '[role="menuitem"]' : '.sp-more-back')?.focus();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [open, view]);

  // 开着时主区变宽变窄：页头放回或收起几颗，菜单跟着换；焦点所在那一项被拿掉时落回浮层，不掉到页面上
  useEffect(() => {
    if (!open) return undefined;
    return watchFolds(btn.current?.closest('.a-hmeta'), (next: ReadonlySet<HeadFold>) => {
      setFolded(next);
      window.requestAnimationFrame(() => {
        if (pop.current && !pop.current.contains(document.activeElement)) pop.current.focus();
      });
    });
  }, [open]);

  const toggle = (): void => {
    if (open) {
      close(true);
      return;
    }
    setFolded(foldedIn(btn.current?.closest('.a-hmeta')));
    setView('menu');
    setOpen(true);
  };

  const onKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'Escape' || (e.key === 'Tab' && view === 'menu')) {
      e.preventDefault();
      e.stopPropagation();
      close(true);
      return;
    }
    if (view !== 'menu') {
      // 会话上下文里 Tab 在浮层里转圈（现在只有返回钮能聚焦，就留在它上面），不让焦点出去
      if (e.key === 'Tab') {
        e.preventDefault();
        if (!keepTabInside(pop.current, e.shiftKey)) pop.current?.focus();
      }
      return;
    }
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
  if (folded.has('pin') && canPin) {
    foldItems.push(
      <button
        key="pin"
        type="button"
        role="menuitem"
        className="wt-mi sp-more-item"
        data-testid="topic-head-more-pin"
        onClick={() => {
          close(true);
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
      <Link key="proj" role="menuitem" className="wt-mi sp-more-item" to={`/projects/${encodeURIComponent(projKey)}`} onClick={() => close()}>
        <Share2 className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在专项里看</span>
      </Link>,
    );
  }
  if (folded.has('chat') && chatUrl) {
    foldItems.push(
      <a key="chat" role="menuitem" className="wt-mi sp-more-item" href={chatUrl} target="_blank" rel="noreferrer" onClick={() => close()}>
        <ExternalLink className="sp-more-ic" aria-hidden="true" />
        <span className="sp-more-tx">在飞书打开</span>
      </a>,
    );
  }
  const hasTail: boolean = canCopyLink || Boolean(onInvite);

  return (
    <>
      <button
        ref={btn}
        type="button"
        className={`btn sm a-hmore${open ? ' on' : ''}`}
        aria-label="话题更多操作"
        aria-haspopup="menu"
        aria-expanded={open}
        title="更多操作"
        onClick={toggle}
        data-testid="topic-head-more"
      >
        <MoreHorizontal aria-hidden="true" />
      </button>
      {open
        ? createPortal(
            <div
              ref={pop}
              className={`wt-menu sp-more-pop a-hmore-pop${view === 'session' ? ' is-session' : ''}`}
              role={view === 'menu' ? 'menu' : 'dialog'}
              aria-label="话题更多操作"
              tabIndex={-1}
              data-testid="topic-head-more-pop"
              style={popStyle ?? { position: 'fixed', left: 8, top: 8, width: 248, zIndex: 70, visibility: 'hidden' }}
              onKeyDown={onKey}
            >
              {view === 'session' ? (
                <div className="sp-more-session">
                  <div className="sp-more-subhead">
                    <button type="button" className="sp-more-back" onClick={() => setView('menu')} aria-label="返回更多操作">
                      <ArrowLeft className="sp-more-ic" aria-hidden="true" />
                      <span>会话上下文</span>
                    </button>
                  </div>
                  <SessionPanelBody topic={t} onClose={() => close(true)} />
                </div>
              ) : (
                <>
                  <div className="a-hmore-head">
                    <b>{t.number ? `T${t.number} ${title}` : title}</b>
                    {meta ? <span>{meta}</span> : null}
                    {isLeftGroup(t) ? <span>已退群，只能看和整理</span> : null}
                  </div>
                  {foldItems.length ? <div className="wt-msep" role="separator" /> : null}
                  {foldItems}
                  {hasTail ? <div className="wt-msep" role="separator" /> : null}
                  {canCopyLink ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="wt-mi sp-more-item"
                      data-testid="topic-head-more-copy"
                      onClick={() => {
                        copyActionLink(topicHref(t.key));
                        close(true);
                      }}
                    >
                      <Link2 className="sp-more-ic" aria-hidden="true" />
                      <span className="sp-more-tx">复制链接</span>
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
            </div>,
            portalRoot(),
          )
        : null}
    </>
  );
};
