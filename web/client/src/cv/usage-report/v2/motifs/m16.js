// m16 定制香氛瓶标：极简实验室瓶标双框纸标 + 专属几何方章 + 配方成分表。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '宣白墨黑', backdrop: '#E6E3DC', shadow: '#C8C3B8', paper: '#FAF9F4', ink: '#1C1B19', muted: '#57544D', band: '#1C1B19', band_ink: '#FAF9F4'},
    {name: '暖灰墨绿', backdrop: '#DCE2DD', shadow: '#BCC6BE', paper: '#F7FAF7', ink: '#17322A', muted: '#465F57', band: '#17322A', band_ink: '#F7FAF7'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const bx = 62, by = 36, bw = 476, bh = 748;
    const fx = bx + 22, fy = by + 22, fw = bw - 44, fh = bh - 44;
    const lx = fx + 28, rx = fx + fw - 28, span = rx - lx;
    const formulaNo = Math.max(1, Math.round(m.hours)) % 100;
    const rows = k.facts(view).slice(0, 4);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m16">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${bx + 6}" y="${by + 10}" width="${bw}" height="${bh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" fill="${c.paper}"/>`,
      `<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="none" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    // 顶栏实验室编号与周期黑块
    out.push(
      k.text(`COVEY LAB · NO. ${k.pad2(formulaNo)}`, lx, fy + 44, {size: 14, weight: 700, fill: c.ink, mono: true, track: 1}),
      k.badge(view.label, rx, fy + 24, {h: 26, px: 11, size: 13, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 195, num: true}).svg,
      `<line x1="${lx}" y1="${fy + 64}" x2="${rx}" y2="${fy + 64}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 配方名称与大数字
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 72, 240);
    out.push(
      k.text(k.headline(view), lx, fy + 114, {size: 32, weight: 700, fill: c.ink, family: k.SERIF, width: span}),
      k.text(hStr, lx - 2, fy + 196, {size: hSize, weight: 800, fill: c.ink, width: 240, track: -2, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), fy + 194, {size: 24, weight: 700, fill: c.ink}),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, lx, fy + 230, {size: 17, weight: 600, fill: c.muted, width: span}),
      `<line x1="${lx}" y1="${fy + 252}" x2="${rx}" y2="${fy + 252}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 配方成分表
    rows.forEach((row, idx) => {
      const ry = fy + 288 + idx * 38;
      out.push(
        k.text(row.label, lx, ry, {size: 14.5, fill: c.muted, width: 145}),
        k.text(row.value, rx, ry, {size: 16.5, weight: 700, fill: c.ink, anchor: 'end', width: 225, num: true}),
      );
    });
    out.push(`<line x1="${lx}" y1="${fy + 448}" x2="${rx}" y2="${fy + 448}" stroke="${c.ink}" stroke-width="1.5"/>`);

    // 专属调配签名行 + 大方章
    out.push(
      k.text('专属调配给', lx, fy + 482, {size: 12, fill: c.muted}),
      k.text(view.owner.name || '匿名专属配方', lx, fy + 518, {size: 27, weight: 700, fill: c.ink, family: k.SERIF, width: 290}),
      k.seal(view.owner, rx - 46, fy + 470, 46, c.ink),
      `<line x1="${lx}" y1="${fy + 540}" x2="${rx}" y2="${fy + 540}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 简短配方注记与底栏
    out.push(
      k.lines(`“${k.subline(view)}”`, lx, fy + 578, 24, {size: 15, weight: 500, fill: c.ink, width: span, maxLines: 2}),
      k.text(k.has(view, 'streak') ? `STREAK ${m.streak} DAYS` : `COVEY · ${m.days} DAYS`, lx, fy + fh - 22, {size: 11.5, weight: 700, fill: c.muted, mono: true}),
      k.text(view.footnote || `COMPUTED · ${k.shortDate(view.until)}`, rx, fy + fh - 22, {size: 11.5, weight: 700, fill: c.muted, anchor: 'end', width: 195, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m16', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
