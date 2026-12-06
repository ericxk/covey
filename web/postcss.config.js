/**
 * @type {import('postcss-load-config').Config}
 */
module.exports = {
  plugins: [
    require('postcss-import'),
    require('@tailwindcss/postcss'),
    require('autoprefixer'),
    // 悬停样式只给有鼠标的设备（T1002，scripts/hover-only.cjs）：触屏上点过的行不再“粘住”悬停的样子
    require('./scripts/hover-only.cjs'),
    // 旧样式表整个包进 @layer legacy（手机端重构第 1 批，scripts/wrap-legacy-layer.cjs）：新写的 @layer ui/phone 等层才压得过它们。放在最后
    require('./scripts/wrap-legacy-layer.cjs'),
  ],
}
