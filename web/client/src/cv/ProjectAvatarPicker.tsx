/** 专项负责人头像选择浮层（v66）：按几何同事、经典高饱和与流行热梗分组展示全部候选头像，标注当前选中与其他进行中专项已使用的头像，
 *  通过 Portal + 安全边界定位挂在 .cv 顶层，既可从侧栏右键菜单触发，也可在专项页头放大浮层中一键切换。 */
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import { PROJECT_AVATARS, type ProjectAvatarName, type SnapshotProject } from '@shared/api.interface';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { AVATAR_GROUPS, avatarLabel, type AvatarGroup } from './AvatarLightbox';
import { RoleAvatar } from './RoleAvatar';
import { anchorPop, type AnchorPopBox, type RectBox } from './popPlace';
import { mainBoundsOf, portalRoot } from './useFloatingPop';
import { changeProjectAvatar } from './TitleEdit';

interface PickerState {
  projectKey: string;
  anchor: RectBox;
  inMain: boolean;
}

let state: PickerState | null = null;
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openAvatarPicker(projectKey: string, anchor: RectBox, inMain = false): void {
  state = { projectKey, anchor, inMain };
  emit();
}

export function closeAvatarPicker(): void {
  if (!state) return;
  state = null;
  emit();
}

export const ProjectAvatarPicker: React.FC = () => {
  const cur: PickerState | null = useSyncExternalStore(subscribe, () => state);
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const popRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<AnchorPopBox | null>(null);

  const projects: readonly SnapshotProject[] = snap?.projects ?? [];
  const target: SnapshotProject | undefined = cur ? projects.find((p: SnapshotProject) => p.key === cur.projectKey) : undefined;

  const usedByOthers = useMemo(() => {
    const map = new Map<string, string[]>();
    if (!cur) return map;
    for (const p of projects) {
      if (p.key === cur.projectKey || !p.avatar) continue;
      if (p.status === '做完' || p.status === '收起' || p.status === '已取消') continue;
      const arr: string[] = map.get(p.avatar) ?? [];
      arr.push(p.title);
      map.set(p.avatar, arr);
    }
    return map;
  }, [projects, cur]);

  useLayoutEffect(() => {
    if (!cur) {
      setBox(null);
      return undefined;
    }
    const fit = (): void => {
      const vw: number = window.innerWidth;
      const vh: number = window.innerHeight;
      const measuredH: number = Math.min(popRef.current?.offsetHeight || 400, 440);
      const bounds = cur.inMain
        ? mainBoundsOf(document.querySelector<HTMLElement>('.main'), vw, 8)
        : { left: 8, right: vw - 8 };
      const next: AnchorPopBox = anchorPop({
        trigger: cur.anchor,
        width: 336,
        height: measuredH,
        viewport: { width: vw, height: vh },
        bounds,
        align: 'left',
        prefer: 'below',
        gap: 6,
        edge: 8,
      });
      setBox((prev: AnchorPopBox | null) =>
        prev && prev.left === next.left && prev.width === next.width && prev.top === next.top && prev.bottom === next.bottom ? prev : next,
      );
    };
    fit();
    const raf: number = window.requestAnimationFrame(fit);
    window.addEventListener('resize', fit);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('resize', fit);
    };
  }, [cur]);

  useEffect(() => {
    if (!cur) return undefined;
    const away = (e: PointerEvent): void => {
      if (popRef.current && e.target instanceof Node && popRef.current.contains(e.target)) return;
      closeAvatarPicker();
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') closeAvatarPicker();
    };
    document.addEventListener('pointerdown', away, true);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('pointerdown', away, true);
      document.removeEventListener('keydown', esc);
    };
  }, [cur]);

  if (!cur || !target) return null;

  const style: React.CSSProperties = box
    ? {
        position: 'fixed',
        left: box.left,
        right: 'auto',
        width: box.width,
        ...(box.top !== undefined ? { top: box.top, bottom: 'auto' } : { top: 'auto', bottom: box.bottom }),
        maxHeight: Math.min(box.maxHeight, 440),
        zIndex: 75,
      }
    : { position: 'fixed', left: 8, top: 8, width: 336, zIndex: 75, visibility: 'hidden' };

  return createPortal(
    <div
      ref={popRef}
      className="pj-av-pop"
      role="dialog"
      aria-label={`更换「${target.title}」的负责人头像`}
      data-testid="project-avatar-picker"
      style={style}
    >
      <div className="pj-av-head">
        <b>选择负责人头像</b>
        <span>{PROJECT_AVATARS.length} 个候选</span>
      </div>
      <div className="pj-av-groups" role="listbox" aria-label="负责人候选头像">
        {AVATAR_GROUPS.map((group: AvatarGroup) => (
          <div key={group.key} className="pj-av-sec">
            <div className="pj-av-sec-hd">
              <span>{group.title}</span>
              <i>{group.items.length}</i>
            </div>
            <div className="pj-av-grid">
              {group.items.map((name: ProjectAvatarName) => {
                const active: boolean = target.avatar === name;
                const others: string[] | undefined = usedByOthers.get(name);
                const label: string = avatarLabel(name);
                const hint: string = active
                  ? `${label}（当前使用）`
                  : others?.length
                    ? `${label}（在做的专项「${others.join('、')}」正在用）`
                    : `${label}（空闲）`;
                return (
                  <button
                    key={name}
                    type="button"
                    role="option"
                    aria-selected={active}
                    className={`pj-av-opt${active ? ' on' : ''}${others?.length ? ' used' : ''}`}
                    title={hint}
                    data-avatar={name}
                    onClick={() => {
                      changeProjectAvatar(qc, target, name);
                      closeAvatarPicker();
                    }}
                  >
                    <RoleAvatar name={name} size={32} zoom={false} />
                    {others?.length ? <i className="pj-av-used" aria-hidden="true">在用</i> : null}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </div>,
    portalRoot(),
  );
};
