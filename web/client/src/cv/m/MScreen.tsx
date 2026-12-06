/** 手机页面的骨架（手机端重构第 2 批，cv/m/ 原语之一）：页头、唯一一个竖着滚的内容区、可选的贴底区。
 *
 * - 内容区横向不滚（overflow-x 收住，里面哪一行没收住宽度也不会让整页被左右拖），滚到头不把手势传给外层；
 *   要横着滑的东西放进 HScroll。web_shots.py --stability 的手机矩阵照样量它的 scrollWidth，越界照样报。
 * - 贴底区（输入框、主按钮这类）只让出 Home 条（--sa-b），不为右下角的平台浮标抬高。
 * - 没有贴底区时内容区底部留一点呼吸空白，加上底部标签栏和 Home 条的高度，最后一行能滚到看得见的地方。
 * 样式在 primitives.css 的 MScreen 一节；还没换成它的旧页面，滚动区按同一份约定兜底（同一节的名单）。 */
import React from 'react';

export const MScreen: React.FC<{
  /** 页头（一般是 <Head …/>） */
  head?: React.ReactNode;
  /** 贴底区：输入框、主按钮 */
  foot?: React.ReactNode;
  className?: string;
  /** 内容区自己的类（各页的排版） */
  bodyClass?: string;
  bodyRef?: React.Ref<HTMLDivElement>;
  children: React.ReactNode;
}> = ({ head, foot, className, bodyClass, bodyRef, children }) => (
  <div className={`m-screen${foot ? ' has-foot' : ''}${className ? ` ${className}` : ''}`}>
    {head}
    <div className={`m-body${bodyClass ? ` ${bodyClass}` : ''}`} data-mscroll="" ref={bodyRef}>
      {children}
    </div>
    {foot ? <div className="m-foot">{foot}</div> : null}
  </div>
);
