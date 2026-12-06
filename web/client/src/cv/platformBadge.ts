/** 平台浮标在不在：托管平台在页面右下角悬浮的那颗胶囊（平台工具包画的，挂在 #root 下、不在 .cv 里）。
 *  用户在它的菜单里点“不再展示”以后，它从页面上整个卸掉，本机浏览器一直记着；换设备、换浏览器才会再出来。
 *
 *  只读：不碰平台自己的存储，也不为它抬高任何东西（以前量它的高度把输入框整块抬高 52px、把底栏往左挤 116px，用户点掉它之前一直白占着）。
 *  它在的时候 Shell 给 .cv 挂 has-plat-badge，贴在右下角的按钮在自己那一行里往左让开；点掉它，类就摘了，当场回到满宽。 */
import { useEffect, useState } from 'react';

/** 平台浮标的根节点：电脑上是 …-watermark，手机视口是 …-watermark-mobile */
export const BADGE_SELECTOR = '[data-custom-element$="-watermark"], [data-custom-element$="-watermark-mobile"]';

/** #root 下现在有没有平台浮标 */
export function badgeIn(root: ParentNode | null): boolean {
  return !!root?.querySelector(BADGE_SELECTOR);
}

/** 平台浮标在不在：它是页面载入、问过平台以后才挂上的，用户点掉又会拿掉，所以盯着 #root 的直接子节点 */
export function useBadgeOn(): boolean {
  const [on, setOn] = useState<boolean>(false);
  useEffect(() => {
    const root: HTMLElement | null = document.getElementById('root');
    if (!root) return undefined;
    const look = (): void => setOn(badgeIn(root));
    look();
    const mo = new MutationObserver(look);
    mo.observe(root, { childList: true });
    return () => mo.disconnect();
  }, []);
  return on;
}
