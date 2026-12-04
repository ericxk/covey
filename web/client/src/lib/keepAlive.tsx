/* 一级页保活（T1081；二期重做）：常来回切的一级页挂上一次以后，切走时不卸载，只藏起来，再点回来是瞬切。
 *
 * 一期用 React 19 的 Activity 组件：藏起来是 display:none（浏览器拆掉这一页的排版树），切回来整页重新排版，里面的 layout effect
 * 也全部重挂（读 scrollHeight、getBoundingClientRect 连着几次强制同步回流），T1087 实测手机二次进大厅 456 毫秒。现在：
 * - 藏起来只是看不见、不占位、点不到（snappy.css 的 .kp-off：content-visibility:hidden + 绝对定位 + contain:strict，aria-hidden；
 *   不用 inert：它往下传，切页那一下整页几千个节点都要重算样式），
 *   排版树、滚动位置都留着，切回来第 0 帧只换这个 class；
 * - 冻结挡板（FreezeGate）：藏着时外面怎么重画都不往里传；里面的取数和计时看 usePaneActive()，藏着时不订阅、不轮询、不跑；
 * - 两帧解冻：露出来那一帧只换 class，下一帧（rAF + startTransition）才放开数据，把离开期间的变化补进来。
 * 藏起来的那一页看到的是它离开时的路由位置（冻住）。不想保活：把 Shell.tsx 的 KEEP_* 清空，就退回普通的 <Outlet />。 */
import React, { createContext, startTransition, useContext, useLayoutEffect, useMemo, useState } from 'react';
import { UNSAFE_LocationContext, type Location, type NavigationType } from 'react-router-dom';

const PaneActiveContext = createContext<boolean>(true);

/** 这一页的数据现在是不是放开着（保活池里藏着、或刚露出来还没解冻的是 false）：取数、计时据它停 */
export const usePaneActive = (): boolean => useContext(PaneActiveContext);

export interface KeepSpec {
  /** 池里的名字（路径） */
  path: string;
  /** 这个路径是不是这一页 */
  match: (pathname: string) => boolean;
  render: () => React.ReactNode;
}

/** 冻结挡板的比较：没放开（open=false）时一律当没变，父组件重画不往里传（纯函数，单测在 scripts/sensitivity.test.mjs） */
export const frozen = (_prev: { open: boolean }, next: { open: boolean }): boolean => !next.open;

const FreezeGate = React.memo(function FreezeGate({ children }: { open: boolean; children: React.ReactNode }) {
  return <>{children}</>;
}, frozen);

/** 池里的一页：active 时露出来（第 0 帧只换 class），下一帧放开数据；藏起来时马上停 */
const Pane = React.memo(function Pane({ active, location, how, render }: { active: boolean; location: Location; how: NavigationType; render: () => React.ReactNode }) {
  const [live, setLive] = useState<boolean>(active);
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
  return (
    <div className={active ? 'kp' : 'kp kp-off'} aria-hidden={active ? undefined : true}>
      <PaneActiveContext.Provider value={live}>
        <FreezeGate open={live}>
          <UNSAFE_LocationContext.Provider value={ctx}>{render()}</UNSAFE_LocationContext.Provider>
        </FreezeGate>
      </PaneActiveContext.Provider>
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

/**
 * 保活池：现在的路径是静态池或动态工作标签池（LRU）里的一页时画池（那页露着、去过的其余藏着，藏着时暂停订阅与轮询），
 * 不是时画 fallback（普通的 <Outlet />）加上藏着的那几页。第一次去某一页时才挂上它（不预先挂）。
 */
export function KeepAlivePool({
  specs,
  dynamic,
  location,
  how,
  fallback,
}: {
  specs: readonly KeepSpec[];
  dynamic?: KeepDynamicSpec;
  location: Location;
  how: NavigationType;
  fallback: React.ReactNode;
}): React.ReactElement {
  const active: KeepSpec | undefined = specs.find((s: KeepSpec) => s.match(location.pathname));
  const activeDyn: string | null = active || !dynamic ? null : dynamic.slot(location.pathname);
  // 每一页最后一次露着时的位置：池里有它就是去过。藏着的页拿到的位置对象不变，memo 挡住重画
  const [seen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());
  const [dynSeen] = useState<Map<string, { location: Location; how: NavigationType }>>(() => new Map());
  if (active) {
    const was = seen.get(active.path);
    if (!was || was.location !== location || was.how !== how) seen.set(active.path, { location, how });
  }
  if (dynamic) {
    // 若传入了当前打开的标签集合，及时清理已关闭且非当前激活的槽位
    if (dynamic.keepKeys) {
      for (const k of [...dynSeen.keys()]) {
        if (k !== activeDyn && !dynamic.keepKeys.has(k)) dynSeen.delete(k);
      }
    }
    if (activeDyn) {
      const was = dynSeen.get(activeDyn);
      // 刷新 LRU 顺序（删后重插，最新访问排在末尾）
      if (was) dynSeen.delete(activeDyn);
      dynSeen.set(activeDyn, was && was.location === location && was.how === how ? was : { location, how });
      while (dynSeen.size > Math.max(1, dynamic.max)) {
        const oldest: string | undefined = dynSeen.keys().next().value;
        if (!oldest || oldest === activeDyn) break;
        dynSeen.delete(oldest);
      }
    }
  }
  return (
    <>
      {specs.map((s: KeepSpec) => {
        const at = seen.get(s.path);
        if (!at) return null;
        return <Pane key={s.path} active={s === active} location={at.location} how={at.how} render={s.render} />;
      })}
      {dynamic
        ? [...dynSeen.entries()].map(([slotKey, at]) => (
            <Pane key={`dyn:${slotKey}`} active={slotKey === activeDyn} location={at.location} how={at.how} render={() => dynamic.render(slotKey)} />
          ))
        : null}
      {active || activeDyn ? null : fallback}
    </>
  );
}
