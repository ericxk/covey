/* 一级页保活（T1081，底栏 Tab Keep-Alive）：看板、大厅、专项一览、话题列表挂上一次以后，切走时不卸载，只藏起来（React 19 的 <Activity>：
 * display:none，里面的 effect 全部停掉——轮询、计时器、订阅都停，切回来再接上）。DOM、滚动位置、展开收起、输入框里的字都留着，
 * 再点回来是瞬切，不再像以前每次进大厅都把几十上百轮重画一遍（手机二次进大厅实测 16.9 秒）。
 * 藏起来的那一页看到的是它离开时的路由位置（冻住，路由变了它不跟着重画）；isActive 由 usePaneActive() 读。
 * 不想保活：把 Shell.tsx 里 KEEP 清空，就退回普通的 <Outlet />。 */
import React, { Activity, createContext, useContext, useLayoutEffect, useRef } from 'react';
import { UNSAFE_LocationContext, type Location, type NavigationType } from 'react-router-dom';

const PaneActiveContext = createContext<boolean>(true);

/** 这一页现在是不是露在外面（保活池里藏着的页是 false） */
export const usePaneActive = (): boolean => useContext(PaneActiveContext);

export interface KeepSpec {
  /** 池里的名字（路径） */
  path: string;
  /** 这个路径是不是这一页 */
  match: (pathname: string) => boolean;
  render: () => React.ReactNode;
}

/** 藏起来时滚动区滚到哪：藏之前一直记着，露出来时放回去（display:none 以后有的浏览器会把滚动位置清零） */
function useKeepScroll(box: React.RefObject<HTMLDivElement | null>, active: boolean): void {
  const tops = useRef<Map<Element, number>>(new Map());
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    const on = (e: Event): void => {
      const t: EventTarget | null = e.target;
      if (t instanceof Element && el.contains(t)) tops.current.set(t, (t as HTMLElement).scrollTop);
    };
    el.addEventListener('scroll', on, { capture: true, passive: true });
    return () => el.removeEventListener('scroll', on, { capture: true } as EventListenerOptions);
  }, [box]);
  useLayoutEffect(() => {
    if (!active) return;
    for (const [t, top] of tops.current) {
      if (!t.isConnected) {
        tops.current.delete(t);
        continue;
      }
      const h = t as HTMLElement;
      if (Math.abs(h.scrollTop - top) > 1) h.scrollTop = top;
    }
  }, [active]);
}

/** 池里的一页：active 时露出来、用真的路由位置；否则藏起来、用它离开时的位置 */
const Pane = React.memo(function Pane({ active, location, how, render }: { active: boolean; location: Location; how: NavigationType; render: () => React.ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  useKeepScroll(box, active);
  const ctx = React.useMemo(() => ({ location, navigationType: how }), [location, how]);
  return (
    <Activity mode={active ? 'visible' : 'hidden'}>
      <div ref={box} className="kp" style={{ display: 'contents' }}>
        <PaneActiveContext.Provider value={active}>
          <UNSAFE_LocationContext.Provider value={ctx}>{render()}</UNSAFE_LocationContext.Provider>
        </PaneActiveContext.Provider>
      </div>
    </Activity>
  );
});

/**
 * 保活池：现在的路径是池里的一页时画池（那页露着、去过的其余藏着），不是时画 fallback（普通的 <Outlet />）加上藏着的那几页。
 * 第一次去某一页时才挂上它（不预先挂）。
 */
export function KeepAlivePool({ specs, location, how, fallback }: { specs: readonly KeepSpec[]; location: Location; how: NavigationType; fallback: React.ReactNode }): React.ReactElement {
  const active: KeepSpec | undefined = specs.find((s: KeepSpec) => s.match(location.pathname));
  // 每一页最后一次露着时的位置：池里有它就是去过。藏着的页拿到的位置对象不变，memo 挡住重画
  const seen = useRef<Map<string, { location: Location; how: NavigationType }>>(new Map());
  if (active) {
    const was = seen.current.get(active.path);
    if (!was || was.location !== location || was.how !== how) seen.current.set(active.path, { location, how });
  }
  return (
    <>
      {specs.map((s: KeepSpec) => {
        const at = seen.current.get(s.path);
        if (!at) return null;
        return <Pane key={s.path} active={s === active} location={at.location} how={at.how} render={s.render} />;
      })}
      {active ? null : fallback}
    </>
  );
}
