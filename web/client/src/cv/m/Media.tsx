/** 图片、图表、头像的盒子（手机端重构第 2 批，cv/m/ 原语之一）：里面的图最宽到盒子宽、按比例缩；说明文字排在图下面，
 * 不绝对定位盖在图上（时间轴的标注、图表的字以前叠在图上，窄屏一缩就压住）。样式在 primitives.css 的 Media 一节。 */
import React from 'react';

export const Media: React.FC<{
  /** 宽高比（如 '16 / 9'）：图还没载入时先占好位置，不跳 */
  ratio?: string;
  /** 图下面的说明 */
  caption?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}> = ({ ratio, caption, className, children }) => (
  <figure className={`m-media${className ? ` ${className}` : ''}`}>
    <div className="m-media-box" style={ratio ? { aspectRatio: ratio } : undefined}>
      {children}
    </div>
    {caption ? <figcaption className="m-media-cap">{caption}</figcaption> : null}
  </figure>
);
