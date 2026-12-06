/** 页面头（从 Shell.tsx 搬出来，T1171；页面照旧从 Shell 导入它）：电脑一行标题，手机是顶栏。 */
import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowLeft, ChevronDown } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { backStep } from './pageMotion';

/** 返回键：站内有上一页就后退（回到你来的那一页、那个滚动位置，像 App 的返回）；从链接直接打开的没有上一页，换成页面给的上一级（pageMotion.ts 的 backStep） */
function goBack(nav: ReturnType<typeof useNavigate>, fallback: string): void {
  const step = backStep((window.history.state as { idx?: unknown } | null)?.idx, fallback);
  if ('delta' in step) nav(step.delta);
  else nav(step.to, { replace: true });
}

/** 页面头：电脑一行标题；手机是单行 46px 的顶栏，三个槽：左边返回键（一级页没有）、中间标题（放不下末尾省略号）、右边操作（badge、right）。
 *  expand：手机上点标题区把副标题（专项的目标）展开成几行，再点收起。样式在 m/primitives.css 的页头一节 */
export const Head: React.FC<{
  title: React.ReactNode;
  sub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
}> = ({ title, sub, badge, right, back, tags, expand }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
  const [full, setFull] = useState<boolean>(false);
  if (desktop) {
    return (
      <div className="hd">
        <div className="ttl">
          <div className="l1">
            {tags}
            <h1>{title}</h1>
            {badge}
          </div>
          {sub ? <div className="goal">{sub}</div> : null}
        </div>
        <span className="sp" />
        {right}
      </div>
    );
  }
  const canExpand: boolean = !!expand && !!sub;
  return (
    <div className={`mtop${canExpand && full ? ' open' : ''}${back ? '' : ' top1'}`}>
      {/* 手机一级页（底部标签栏那几页）顶栏左边不放东西（T1022：导航只在底栏，没有侧栏抽屉）；二级页是返回键 */}
      {back ? (
        <button type="button" className="ib" aria-label="返回" onClick={() => goBack(nav, back)}>
          <ArrowLeft />
        </button>
      ) : null}
      <div
        className={`tt${canExpand ? ' tap' : ''}`}
        role={canExpand ? 'button' : undefined}
        aria-expanded={canExpand ? full : undefined}
        onClick={canExpand ? () => setFull(!full) : undefined}
      >
        <h1>{title}</h1>
        {sub ? (
          <span className="ms">
            <span className="mst">{sub}</span>
            {canExpand ? <ChevronDown className="msc" /> : null}
          </span>
        ) : null}
      </div>
      {badge || right ? (
        <div className="mtop-act">
          {badge}
          {right}
        </div>
      ) : null}
    </div>
  );
};
