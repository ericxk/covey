/** 页面头：电脑保持 44px 单层页头；手机二级纯净全屏页头采用 52px（键盘态收矮至 44px），左上一步返回消息大厅，中槽支持标题与副文，右槽放操作钮。 */
import React from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronLeft } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { backStep } from './pageMotion';

/** 返回键：站内有上一页就后退（回到你来的那一页、那个滚动位置）；从链接直接打开的没有上一页，换成页面给的上一级 */
function goBack(nav: ReturnType<typeof useNavigate>, fallback: string): void {
  const step = backStep((window.history.state as { idx?: unknown } | null)?.idx, fallback);
  if ('delta' in step) nav(step.delta);
  else nav(step.to, { replace: true });
}

export const Head: React.FC<{
  title: React.ReactNode;
  sub?: React.ReactNode;
  /** 手机二级页头第二行副文（如可点专项名、状态步数、角色状态） */
  mSub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
  editing?: boolean;
  switcher?: boolean;
}> = ({ title, sub, mSub, badge, right, back, tags }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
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
  const hasConvSub: boolean = Boolean(mSub);
  return (
    <div className={`mtop${back ? ' m-hdr-conv' : ' top1'}${hasConvSub ? ' has-sub' : ''}`}>
      {back ? (
        <button
          type="button"
          className="ib m-back-btn"
          aria-label="返回"
          data-testid="back-to-lobby"
          onClick={() => goBack(nav, back)}
        >
          <ChevronLeft strokeWidth={1.6} aria-hidden="true" />
        </button>
      ) : null}
      <div className="m-conv-hd-mid">
        <div className="m-conv-title-line">
          {tags}
          <h1 className="mtop-h1 m-conv-title">{title}</h1>
        </div>
        {mSub ? <div className="m-conv-sub">{mSub}</div> : null}
      </div>
      {badge || right ? (
        <div className="mtop-act m-hdr-right">
          {badge}
          {right}
        </div>
      ) : null}
    </div>
  );
};
