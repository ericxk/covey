import React, { useEffect, useMemo } from 'react';
import { createPortal } from 'react-dom';
import type { Editor } from '@tiptap/react';
import type { MemoryIndex } from '@shared/api.interface';
import type { Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { findItem, type Found } from './canvasKeys';
import { itemFrom } from './canvasBase';
import type { Menu } from './useCanvasDrag';


/** 记忆画布的「挪到…」菜单（从 MemoryCanvas.tsx 搬出来，T1171）：点一条的把手浮出，挂在 .cv 上 */
export const CanvasMoveMenu: React.FC<{
  menu: Menu | null;
  setMenu: (m: Menu | null) => void;
  editor: Editor | null;
  groups: V.CanvasGroup[];
  index: MemoryIndex;
  projects?: { key: string; title: string }[];
  pool: Pool;
  scope: V.CanvasScope;
  moveTo: (id: string, dest: V.Dest) => void;
}> = ({ menu, setMenu, editor, groups, index, projects, pool, scope, moveTo }) => {
  /* ---------- 挪到… ---------- */
  const menuItem: V.CanvasItem | null = useMemo(() => {
    if (!menu || !editor) return null;
    const f: Found | null = findItem(editor.state.doc, menu.id);
    return f ? itemFrom(f.node) : null;
  }, [menu, editor]);
  const scopes = useMemo(() => [...index.scopes, ...(projects ?? []).map((p) => ({ key: `p:${p.key}`, title: p.title }))], [index.scopes, projects]);
  const dests: V.Dest[] = useMemo(() => V.destinations(groups, scopes, pool, { scope, kind: menuItem?.kind }), [groups, scopes, pool, scope, menuItem?.kind]);
  const top: V.Dest[] = dests.filter((d) => !d.sub);
  const subs: V.Dest[] = dests.filter((d) => d.sub);
  useEffect(() => {
    if (!menu) return;
    const close = (e: Event): void => {
      if (e instanceof KeyboardEvent && e.key !== 'Escape') return;
      if ((e.type === 'mousedown' || e.type === 'scroll') && (e.target as HTMLElement).closest?.('.mcv-menu')) return;
      setMenu(null);
    };
    window.addEventListener('mousedown', close);
    window.addEventListener('keydown', close);
    window.addEventListener('scroll', close, true);
    return () => {
      window.removeEventListener('mousedown', close);
      window.removeEventListener('keydown', close);
      window.removeEventListener('scroll', close, true);
    };
  }, [menu]);
  const here: string = menuItem ? V.sectionOf({ scope: menuItem.place.scope, project_key: menuItem.place.project_key, kind: menuItem.kind, said: menuItem.said }) : '';
  if (!menu || !menuItem) return null;
  return createPortal(
    <div className="mcv-menu" role="menu" style={{ left: Math.max(8, Math.min(menu.x, window.innerWidth - 300)), top: Math.min(menu.y, window.innerHeight - 320) }} data-testid="memory-move-menu">
      {menu.sub ? (
        <>
          <button type="button" className="mcv-menu-back" onClick={() => setMenu({ ...menu, sub: false })} data-testid="memory-move-back">‹ {V.subWord(scope)}</button>
          {subs.length ? null : <div className="mcv-menu-h">还没有别的专项</div>}
        </>
      ) : <div className="mcv-menu-h">挪到…</div>}
      {(menu.sub ? subs : top).map((d: V.Dest) => {
        const on: boolean = d.section === here && (!d.place || V.placeKey(d.place) === V.placeKey(menuItem.place));
        return (
          <button key={`${d.section}:${V.placeKey(d.place)}`} type="button" role="menuitem" className={on ? 'on' : ''} disabled={on}
            onClick={() => {
              setMenu(null);
              moveTo(menu.id, d);
            }}>
            {d.label}
          </button>
        );
      })}
      {!menu.sub && subs.length ? (
        <button type="button" role="menuitem" className="mcv-menu-sub" onClick={() => setMenu({ ...menu, sub: true })} data-testid="memory-move-sub">
          {V.subWord(scope)}<span aria-hidden="true">›</span>
        </button>
      ) : null}
    </div>,
    document.querySelector('.cv') ?? document.body,
  );
};
