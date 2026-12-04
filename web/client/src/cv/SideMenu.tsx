/** 侧栏话题行的右键菜单（T1173，用户要的：在列表里右键改）：改名（就在这一行改）、置顶／取消置顶，再补上浏览器原来右键里的
 *  在新标签页打开、复制链接（右键被接管了，不能让它们丢了）。只在电脑上（手机没有右键），只对普通话题，Bridge 认改名或置顶时才接管右键。
 *  菜单在侧栏这一层只画一个（行会做挪位动画，画在行里位置会跟着偏），行只说“在这里给这个话题开菜单”“这一行在改名”。 */
import React, { useEffect, useRef, useSyncExternalStore } from 'react';
import { ExternalLink, Link2, Pen, Pin } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotTopic } from '@shared/api.interface';
import { isPinned } from '@client/src/data/topicPins';
import { useCanPin, usePinTopic } from './PinBits';
import { useCanRename } from './TitleEdit';
import './projectmenu.css';

interface Menu {
  t: SnapshotTopic;
  x: number;
  y: number;
  /** 行（a-tpw）和它的链接：置顶时留在鼠标底下、新标签页和复制链接用链接的地址 */
  row: Element | null;
  href: string;
  /** 右键的是哪一行（TopicRow 的 useId）：同一话题在置顶区和最近话题里各一行，改名只改点的那一行 */
  rid: string;
}

const SETTLE_MS = 300;
let menu: Menu | null = null;
let renaming = '';
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openMenu(m: Menu): void {
  menu = m;
  emit();
}
export function closeMenu(): void {
  if (!menu) return;
  menu = null;
  emit();
}
export function startRename(rid: string): void {
  menu = null;
  renaming = rid;
  emit();
}
export function stopRename(): void {
  renaming = '';
  emit();
}
/** 这一行（rid）是不是在改名 */
export const useRenaming = (rid: string): boolean => useSyncExternalStore(subscribe, () => renaming === rid);

/** 侧栏要不要接管右键：电脑上、能改名或能置顶 */
export function useSideMenuOn(): boolean {
  const rename: boolean = useCanRename();
  const pin: boolean = useCanPin();
  return rename || pin;
}

/** 行上的右键：开菜单（mini 侧栏、不是普通话题的不接管，照浏览器原来的） */
export function onRowMenu(t: SnapshotTopic, e: React.MouseEvent, rid: string): void {
  if (t.kind !== 'topic') return;
  e.preventDefault();
  const row: Element | null = (e.currentTarget as Element).closest('.a-tpw') ?? (e.currentTarget as Element);
  const a: HTMLAnchorElement | null = row?.querySelector('a.a-tp') ?? null;
  openMenu({ t, x: e.clientX, y: e.clientY, row, href: a?.href ?? '', rid });
}

/** 菜单本身：固定在鼠标处（贴边时往里收），点别处、Esc、滚动、换页都收起 */
export const SideMenu: React.FC = () => {
  const m: Menu | null = useSyncExternalStore(subscribe, () => menu);
  const canPin: boolean = useCanPin();
  const canRename: boolean = useCanRename();
  const pin = usePinTopic();
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!m) return undefined;
    const away = (e: Event): void => {
      if (box.current && e.target instanceof Node && box.current.contains(e.target)) return;
      closeMenu();
    };
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') closeMenu();
    };
    // 打开前那一下的滚动（右键前把行滚进视野）事件会晚一帧才到：刚打开的 SETTLE_MS 里不因滚动收起；滚轮随时收起
    const opened: number = performance.now();
    const scrolled = (): void => {
      if (performance.now() - opened > SETTLE_MS) closeMenu();
    };
    document.addEventListener('mousedown', away, true);
    document.addEventListener('scroll', scrolled, true);
    document.addEventListener('wheel', closeMenu, { capture: true, passive: true });
    window.addEventListener('blur', closeMenu);
    window.addEventListener('resize', closeMenu);
    document.addEventListener('keydown', key);
    box.current?.querySelector('button')?.focus();
    return () => {
      document.removeEventListener('mousedown', away, true);
      document.removeEventListener('scroll', scrolled, true);
      document.removeEventListener('wheel', closeMenu, true);
      window.removeEventListener('blur', closeMenu);
      window.removeEventListener('resize', closeMenu);
      document.removeEventListener('keydown', key);
    };
  }, [m]);
  if (!m) return null;
  const pinned: boolean = isPinned(m.t);
  const W = 200;
  const H = 180;
  const left: number = Math.max(8, Math.min(m.x, window.innerWidth - W - 8));
  const top: number = Math.max(8, Math.min(m.y, window.innerHeight - H - 8));
  const act = (f: () => void) => (): void => {
    closeMenu();
    f();
  };
  return (
    <div ref={box} className="pj-pop tp-ctx" role="menu" aria-label={`T${m.t.number ?? ''} 的菜单`} style={{ left, top, width: W }}>
      {canRename ? (
        <button type="button" role="menuitem" className="pj-mi" onClick={act(() => { renaming = m.rid; emit(); })}>
          <b><Pen aria-hidden="true" />改名</b>
        </button>
      ) : null}
      {canPin ? (
        <button type="button" role="menuitem" className="pj-mi" onClick={act(() => pin(m.t, !pinned, m.row))}>
          <b><Pin aria-hidden="true" className={pinned ? 'pin-on' : undefined} />{pinned ? '取消置顶' : '置顶'}</b>
        </button>
      ) : null}
      {m.href ? (
        <>
          <button type="button" role="menuitem" className="pj-mi" onClick={act(() => window.open(m.href, '_blank', 'noopener,noreferrer'))}>
            <b><ExternalLink aria-hidden="true" />在新标签页打开</b>
          </button>
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            onClick={act(() => {
              void navigator.clipboard?.writeText(m.href).then(() => toast.message('已复制链接'), () => toast.error('没复制成'));
            })}
          >
            <b><Link2 aria-hidden="true" />复制链接</b>
          </button>
        </>
      ) : null}
    </div>
  );
};
