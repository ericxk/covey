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
  ],
}
