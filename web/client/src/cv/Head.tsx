/** 页面头（电脑一行标题；手机是 46px 单层三槽顶栏：左返回键 / 中通栏弹性标题按钮点唤 SwitcherSheet / 右操作槽）。 */
import React from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowLeft, ChevronDown } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { backStep } from './pageMotion';
import { openSwitcher, useSwitcherOpen } from './m/switcherStore';

/** 返回键：站内有上一页就后退（回到你来的那一页、那个滚动位置）；从链接直接打开的没有上一页，换成页面给的上一级 */
function goBack(nav: ReturnType<typeof useNavigate>, fallback: string): void {
  const step = backStep((window.history.state as { idx?: unknown } | null)?.idx, fallback);
  if ('delta' in step) nav(step.delta);
  else nav(step.to, { replace: true });
}

export const Head: React.FC<{
  title: React.ReactNode;
  sub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
  /** 手机端处于就地改名输入框态时为 true：暂不包成切换面板按钮，避免点输入框误唤面板 */
  editing?: boolean;
  /** 手机端中槽是否可点标题唤起 SwitcherSheet（默认 true） */
  switcher?: boolean;
}> = ({ title, sub, badge, right, back, tags, editing = false, switcher = true }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
  const switcherOpen: boolean = useSwitcherOpen();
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
  const interactive: boolean = switcher && !editing;
  return (
    <div className={`mtop${back ? '' : ' top1'}`}>
      {back ? (
        <button type="button" className="ib" aria-label="返回" onClick={() => goBack(nav, back)}>
          <ArrowLeft />
        </button>
      ) : null}
      {interactive ? (
        <button
          type="button"
          className="mtop-pick"
          aria-haspopup="dialog"
          aria-expanded={switcherOpen}
          data-testid="mtop-switcher-btn"
          onClick={() => openSwitcher()}
        >
          <h1 className="mtop-h1">{title}</h1>
          <ChevronDown className="mtop-chev" aria-hidden="true" />
        </button>
      ) : (
        <div className="tt">
          <h1 className="mtop-h1">{title}</h1>
        </div>
      )}
      {badge || right ? (
        <div className="mtop-act">
          {badge}
          {right}
        </div>
      ) : null}
    </div>
  );
};
