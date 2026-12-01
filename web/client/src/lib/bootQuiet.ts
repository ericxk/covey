/* 冷启静默期（T1081 二期）：首份线上快照落地后 600 毫秒内，FLIP 不起动画、页面不起过渡（Shell.tsx 给 .cv 挂 .cv-boot）。
 * 首屏刚换上线上数据时几十个元素一起动，正好撞上第一下点击（T1087 实测桌面冷启点击 INP 1.2–1.7 秒） */
let quiet = true;
export const bootQuiet = (): boolean => quiet;
export const endBootQuiet = (): void => {
  quiet = false;
};
export const BOOT_QUIET_MS = 600;
