/* 一级页与多窗格保活池：常来回切的一级页与工作标签挂上一次以后，切走或切分屏时不卸载，只藏起来或原地挪进 Grid 槽位。
 *
 * - 藏起来通过 display:none + inert 彻底移出布局流与无障碍命中树，避免隐藏壳位移或被误命中；
 * - 冻结挡板（FreezeGate）：藏着时外面怎么重画都不往里传；里面的取数和计时看 usePaneActive() / usePaneTier()，藏着时停，非聚焦可见时降频；
 * - 两帧解冻：露出来那一帧只换 class，下一帧（rAF + startTransition）才放开数据；
 * - 多窗格模式（visibleSlots）：所有可见静态/动态槽位保持为同一平铺容器的直接子节点，单/双/三/四开与临时最大化切换零卸载、不丢滚动位与草稿。 */
import React, { createContext, startTransition, useContext, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { UNSAFE_LocationContext, type Location, type NavigateOptions, type NavigationType, type To } from 'react-router-dom';
import { PaneContext, type PaneContextValue } from '@client/src/cv/PaneContext';
import type { PaneCorner, PaneTarget } from '@client/src/cv/splitLayout';

/** 窗格三级活跃度：聚焦全速、可见非聚焦降频静默、隐藏冻结停轮询 */
export type PaneTier = 'focused' | 'visible' | 'hidden';

const PaneActiveContext = createContext<boolean>(true);
const PaneTierContext = createContext<PaneTier>('focused');

/** 这一页的数据现在是不是放开着（保活池里藏着、或刚露出来还没解冻的是 false）：取数、计时据它停 */
export const usePaneActive = (): boolean => useContext(PaneActiveContext);

/** 窗格三级活跃状态（focused / visible / hidden）：用于分屏轮询控量与静默策略 */
export const usePaneTier = (): PaneTier => useContext(PaneTierContext);

export interface KeepSpec {
  /** 池里的名字（路径） */
  path: string;
  /** 这个路径是不是这一页 */
  match: (pathname: string) => boolean;
  render: () => React.ReactNode;
}

export interface VisiblePaneSlot {
  /** 对应静态 path（如 '/' / '/butler'）或动态槽位（'dyn:topic:<key>' / 'dyn:project:<key>'） */
  slotKey: string;
  paneId: string;
  paneIndex: number;
  inSplit: boolean;
  focused: boolean;
  corner: PaneCorner;
  flashSeq?: number;
  location: Location;
  how: NavigationType;
  style?: React.CSSProperties;
  header?: React.ReactNode;
  overlay?: React.ReactNode;
  onFocus?: () => void;
  navigateInPane?: (to: To | number, options?: NavigateOptions) => void;
  openInSplit?: (target: PaneTarget) => void;
}

/** 冻结挡板的比较：没放开（open=false）时一律当没变，父组件重画不往里传（纯函数，单测在 scripts/sensitivity.test.mjs） */
export const frozen = (_prev: { open: boolean }, next: { open: boolean }): boolean => !next.open;

const FreezeGate = React.memo(function FreezeGate({ children }: { open: boolean; children: React.ReactNode }) {
  return <>{children}</>;
}, frozen);

/** 池里的一页：active 时露出来（第 0 帧只换 class），下一帧放开数据；藏起来时马上停 */
const Pane = React.memo(function Pane({
  active,
  focused,
  slot,
  location,
  how,
  render,
}: {
  active: boolean;
  focused: boolean;
  slot?: VisiblePaneSlot;
  location: Location;
  how: NavigationType;
  render: () => React.ReactNode;
}) {
  const [live, setLive] = useState<boolean>(active);
  const paneRootRef = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    if (!active) {
      setLive(false);
      return undefined;
    }
    if (live) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setLive(true)));
    return () => window.cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  const ctx = useMemo(() => ({ location, navigationType: how }), [location, how]);
  const tier: PaneTier = !live ? 'hidden' : focused ? 'focused' : 'visible';
  const paneId: string = slot?.paneId ?? 'main';
  const paneIndex: number = slot?.paneIndex ?? 1;
  const inSplit: boolean = Boolean(slot?.inSplit);
  const corner: PaneCorner = slot?.corner ?? 'bottom-right';
  const navigateInPane = slot?.navigateInPane;
  const openInSplit = slot?.openInSplit;

  const paneCtx = useMemo<PaneContextValue>(
    () => ({
      paneId,
      paneIndex,
      inSplit,
      isFocused: active && focused,
      isVisible: active,
      corner,
      paneRootRef,
      navigateInPane,
      openInSplit,
    }),
    [paneId, paneIndex, inSplit, active, focused, corner, navigateInPane, openInSplit],
  );

  return (
    <div
      ref={paneRootRef}
      className={active ? 'kp' : 'kp kp-off'}
      data-sp={slot?.inSplit ? '1' : undefined}
      data-pane-id={slot?.paneId}
      data-pane-index={slot ? String(slot.paneIndex) : undefined}
      data-corner={slot ? slot.corner : undefined}
      data-pane-focused={slot?.inSplit && slot.focused ? '1' : undefined}
      data-pane-flash={slot?.flashSeq ? String(slot.flashSeq) : undefined}
      style={active ? slot?.style : undefined}
      aria-hidden={active ? undefined : true}
      inert={!active || undefined}
      onPointerDownCapture={slot?.onFocus}
    >
      <PaneContext.Provider value={paneCtx}>
        {active ? (slot?.header ?? null) : null}
        <div className="kp-body">
          <PaneTierContext.Provider value={tier}>
            <PaneActiveContext.Provider value={live}>
              <FreezeGate open={live}>
                <UNSAFE_LocationContext.Provider value={ctx}>{render()}</UNSAFE_LocationContext.Provider>
              </FreezeGate>
            </PaneActiveContext.Provider>
          </PaneTierContext.Provider>
        </div>
        {active ? (slot?.overlay ?? null) : null}
      </PaneContext.Provider>
    </div>
  );
});

export interface KeepDynamicSpec {
  /** 返回要保活的动态槽位 key（如 topic:<key> / project:<key>）；null 表示不进动态保活池 */
  slot: (pathname: string) => string | null;
  /** 最多保活几个动态标签（LRU） */
  max: number;
  /** 仍打开的标签集合（提供时，已关闭的标签立刻释放内存） */
  keepKeys?: ReadonlySet<string>;
  render: (slotKey: string) => React.ReactNode;
}

export interface KeepStageProps {
  className: string;
  style?: React.CSSProperties;
  stageRef?: React.RefObject<HTMLDivElement | null>;
  extras?: React.ReactNode;
  onDragOver?: React.DragEventHandler<HTMLDivElement>;
  onDragLeave?: React.DragEventHandler<HTMLDivElement>;
  onDrop?: React.DragEventHandler<HTMLDivElement>;
}

/**
 * 保活池：
 * - 单路由模式（未传 visibleSlots）：按 location 命中静态池或动态 LRU 槽位，其余藏起冻结；
 * - 多窗格模式（传 visibleSlots）：可同时露出 1..4 个静态/动态槽位，共享平铺容器零卸载切换。
 */
export function KeepAlivePool({
  specs,
  dynamic,
  location,
  how,
  fallback,
  visibleSlots,
  stage,
}: {
  specs: readonly KeepSpec[];
  dynamic?: KeepDynamicSpec;
  location: Location;
  how: NavigationType;
  fallback: React.ReactNode;
  visibleSlots?: readonly VisiblePaneSlot[];
  stage?: KeepStageProps;
}): React.ReactElement {
  // 每一页最后一次露着时的位置：池里有它就是去过。藏着的页拿到的位置对象不变，memo 挡住重画
  const [seen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());
  const [dynSeen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());

  const visMap = new Map<string, VisiblePaneSlot>();
  if (visibleSlots) {
    for (const v of visibleSlots) visMap.set(v.slotKey, v);
  }

  let hasVisibleMatch = false;

  if (visibleSlots) {
    for (const s of specs) {
      const v: VisiblePaneSlot | undefined = visMap.get(s.path);
      if (!v) continue;
      hasVisibleMatch = true;
      const was = seen.get(s.path);
      if (!was || was.location !== v.location || was.how !== v.how) seen.set(s.path, { location: v.location, how: v.how });
    }
    if (dynamic) {
      const activeDynKeys = new Set<string>();
      for (const v of visibleSlots) {
        if (!v.slotKey.startsWith('dyn:')) continue;
        const dynKey: string = v.slotKey.slice(4);
        activeDynKeys.add(dynKey);
        hasVisibleMatch = true;
        const was = dynSeen.get(dynKey);
        if (was) dynSeen.delete(dynKey);
        dynSeen.set(dynKey, was && was.location === v.location && was.how === v.how ? was : { location: v.location, how: v.how });
      }
      if (dynamic.keepKeys) {
        for (const k of [...dynSeen.keys()]) {
          if (!activeDynKeys.has(k) && !dynamic.keepKeys.has(k)) dynSeen.delete(k);
        }
      }
      const limit: number = Math.max(1, dynamic.max, activeDynKeys.size);
      while (dynSeen.size > limit) {
        const oldest: string | undefined = [...dynSeen.keys()].find((k: string) => !activeDynKeys.has(k));
        if (!oldest) break;
        dynSeen.delete(oldest);
      }
    }
  } else {
    const active: KeepSpec | undefined = specs.find((s: KeepSpec) => s.match(location.pathname));
    const activeDyn: string | null = active || !dynamic ? null : dynamic.slot(location.pathname);
    hasVisibleMatch = Boolean(active || activeDyn);
    if (active) {
      const was = seen.get(active.path);
      if (!was || was.location !== location || was.how !== how) seen.set(active.path, { location, how });
      visMap.set(active.path, {
        slotKey: active.path,
        paneId: 'main',
        paneIndex: 1,
        inSplit: false,
        focused: true,
        corner: 'bottom-right',
        location,
        how,
      });
    }
    if (dynamic) {
      if (dynamic.keepKeys) {
        for (const k of [...dynSeen.keys()]) {
          if (k !== activeDyn && !dynamic.keepKeys.has(k)) dynSeen.delete(k);
        }
      }
      if (activeDyn) {
        const was = dynSeen.get(activeDyn);
        if (was) dynSeen.delete(activeDyn);
        dynSeen.set(activeDyn, was && was.location === location && was.how === how ? was : { location, how });
        while (dynSeen.size > Math.max(1, dynamic.max)) {
          const oldest: string | undefined = dynSeen.keys().next().value;
          if (!oldest || oldest === activeDyn) break;
          dynSeen.delete(oldest);
        }
        visMap.set(`dyn:${activeDyn}`, {
          slotKey: `dyn:${activeDyn}`,
          paneId: 'main',
          paneIndex: 1,
          inSplit: false,
          focused: true,
          corner: 'bottom-right',
          location,
          how,
        });
      }
    }
  }

  const content = (
    <>
      {specs.map((s: KeepSpec) => {
        const at = seen.get(s.path);
        if (!at) return null;
        const slot: VisiblePaneSlot | undefined = visMap.get(s.path);
        return (
          <Pane
            key={s.path}
            active={Boolean(slot)}
            focused={slot?.focused ?? false}
            slot={slot}
            location={at.location}
            how={at.how}
            render={s.render}
          />
        );
      })}
      {dynamic
        ? [...dynSeen.entries()].map(([slotKey, at]) => {
            const slot: VisiblePaneSlot | undefined = visMap.get(`dyn:${slotKey}`);
            return (
              <Pane
                key={`dyn:${slotKey}`}
                active={Boolean(slot)}
                focused={slot?.focused ?? false}
                slot={slot}
                location={at.location}
                how={at.how}
                render={() => dynamic.render(slotKey)}
              />
            );
          })
        : null}
      {hasVisibleMatch ? null : fallback}
      {stage?.extras ?? null}
    </>
  );

  if (stage) {
    return (
      <div
        ref={stage.stageRef}
        className={stage.className}
        style={stage.style}
        data-testid="split-stage"
        onDragOver={stage.onDragOver}
        onDragLeave={stage.onDragLeave}
        onDrop={stage.onDrop}
      >
        {content}
      </div>
    );
  }
  return content;
}
