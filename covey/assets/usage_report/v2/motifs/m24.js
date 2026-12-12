// m24 东方朱印信笺：淡朱丝栏棉纸 + 居中专属几何大朱印 + 宋黑混排短句。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '朱丝宣纸', paper: '#FAF6EE', ink: '#26221F', muted: '#63574D', band: '#B52F21', band_ink: '#FAF6EE', grid: '#C63727'},
    {name: '松烟淡笺', paper: '#F4F5F0', ink: '#1E2824', muted: '#4E5B55', band: '#235947', band_ink: '#F4F5F0', grid: '#2B6B56'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const lx = 44, rx = 556, span = rx - lx;
    const cards = k.cards(view).slice(0, 3);
    const items = k.buckets(view, 12);
    const maxV = Math.max(...items.map(x => x.value), 0.001);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m24">`,
      `<defs><pattern id="m24-cols" width="64" height="64" patternUnits="userSpaceOnUse"><line x1="0" y1="0" x2="0" y2="64" stroke="${c.grid}" stroke-opacity="0.1" stroke-width="1"/></pattern></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m24-cols)"/>`,
      // 顶栏
      k.badge(view.label, lx, 36, {h: 32, px: 14, size: 14.5, weight: 700, fg: c.band, stroke: c.band, strokeWidth: 1.5, maxW: 300, num: true}).svg,
      view.owner.name ? k.text(view.owner.name, rx, 61, {size: 27, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'end', width: 190, track: 3}) : k.text('朱丝笺', rx, 61, {size: 22, weight: 700, fill: c.muted, family: k.SERIF, anchor: 'end', track: 3}),
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.band}" stroke-width="1.5"/>`,
    ];

    // 居中专属大朱印
    const sealSize = 104;
    out.push(
      k.seal(view.owner, W / 2 - sealSize / 2, 126, sealSize, c.band),
      k.text('个人专属几何朱印', W / 2, 254, {size: 12, weight: 700, fill: c.band, anchor: 'middle', track: 2.5}),
    );

    // 居中主角工时与宋黑混排短句
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 80, 290);
    const hw = k.measure(hStr, hSize), uw = k.measure('小时', 25);
    const startX = W / 2 - (hw + 8 + uw) / 2;
    out.push(
      k.text(hStr, startX.toFixed(1), 356, {size: hSize, weight: 800, fill: c.ink, width: 290, track: -2, num: true}),
      k.text('小时', (startX + hw + 8).toFixed(1), 354, {size: 25, weight: 700, fill: c.ink}),
      k.text(k.headline(view), W / 2, 404, {size: 24, weight: 700, fill: c.band, family: k.SERIF, anchor: 'middle', width: span, track: 1}),
      k.lines(k.subline(view), W / 2, 444, 28, {size: 16.5, fill: c.muted, family: k.SERIF, anchor: 'middle', width: 444, maxLines: 2}),
    );

    // 纤细朱墨节奏圆点带
    const dotSpan = 380, dotX0 = W / 2 - dotSpan / 2;
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    items.forEach((it, idx) => {
      const dx = items.length === 1 ? W / 2 : dotX0 + (idx / (items.length - 1)) * dotSpan;
      const r = it.value > 0 ? 2.8 + (it.value / maxV) * 5.2 : 2;
      out.push(`<circle cx="${dx.toFixed(1)}" cy="528" r="${r.toFixed(1)}" fill="${idx === pk ? c.band : c.ink}" fill-opacity="${it.value > 0 ? 0.85 : 0.2}"/>`);
    });

    // 居中三栏指标
    out.push(
      `<line x1="${lx}" y1="572" x2="${rx}" y2="572" stroke="${c.band}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="696" x2="${rx}" y2="696" stroke="${c.band}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = lx + (idx + 0.5) * colW;
      out.push(
        k.text(item.label, cx.toFixed(1), 608, {size: 13, fill: c.muted, anchor: 'middle', width: colW - 10}),
        k.text(item.value, cx.toFixed(1), 648, {size: 25, weight: 700, fill: c.ink, anchor: 'middle', width: colW - 10, num: true}),
        k.text(item.sub, cx.toFixed(1), 674, {size: 11.5, fill: c.muted, anchor: 'middle', width: colW - 10}),
      );
    });

    // 信笺底款
    const footRight = view.footnote || (view.since === view.until ? view.until.replace(/-/g, '.') : `${view.since.replace(/-/g, '.')} – ${k.shortDate(view.until)}`);
    out.push(
      k.text('Covey 朱丝笺 · 个人实录', lx, 756, {size: 13, weight: 600, fill: c.muted, family: k.SERIF}),
      k.text(footRight, rx, 756, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end', width: 220, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m24', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
