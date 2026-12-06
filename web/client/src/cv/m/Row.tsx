/** 横排、竖排的弹性盒（手机端重构第 2 批，cv/m/ 原语之一）。
 *
 * - 子项默认能缩到 0 宽（min-width:0）：长字在子项自己里面折行或省略，不把整行顶出屏幕。
 * - Row 默认放不下就折到下一行（按钮组折行，不被右边裁掉一截）；nowrap 才一行到底。
 * - 间距默认 --hit-gap（8px）：相邻两个能点的东西之间至少空这么多，热区不叠在一起。
 * 样式在 primitives.css 的 Row、Stack 一节。 */
import React from 'react';

type Gap = 1 | 2 | 3 | 4;

interface BoxProps {
  /** 间距：--sp-1 到 --sp-4（4、8、12、16px）；不给是 8px */
  gap?: Gap;
  className?: string;
  children: React.ReactNode;
}

export const Row: React.FC<BoxProps & {
  /** 一行到底，不折行（里面的长字自己省略） */
  nowrap?: boolean;
  /** 两头对齐（左边一组、右边一组） */
  spread?: boolean;
}> = ({ gap, nowrap, spread, className, children }) => (
  <div className={`m-row${nowrap ? ' nowrap' : ''}${spread ? ' spread' : ''}${className ? ` ${className}` : ''}`} data-gap={gap}>
    {children}
  </div>
);

export const Stack: React.FC<BoxProps> = ({ gap, className, children }) => (
  <div className={`m-stack${className ? ` ${className}` : ''}`} data-gap={gap}>
    {children}
  </div>
);
