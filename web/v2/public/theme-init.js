/* Covey v2 首屏外观与密度同步预绘脚本（同源外部文件，兼容 Hub default-src 'self' CSP） */
(function () {
  try {
    var saved = localStorage.getItem('covey.v2.theme');
    var dark =
      saved === 'dark' ||
      (saved === 'system' &&
        typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-color-scheme: dark)').matches);
    var theme = dark ? 'dark' : 'light';
    var savedDensity = localStorage.getItem('covey.v2.density');
    var density = savedDensity === 'compact' ? 'compact' : 'comfortable';
    var bg = dark ? '#111214' : '#F7F7F5';
    var doc = document.documentElement;
    doc.dataset.theme = theme;
    doc.dataset.density = density;
    doc.style.colorScheme = theme;
    doc.style.backgroundColor = bg;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', bg);
  } catch (_e) {
    /* ignore storage access errors */
  }
})();
