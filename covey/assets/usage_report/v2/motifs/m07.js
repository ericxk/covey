// m07 杂志封面特刊：暖亚麻纸面 + 宋体头版 + 山脊波浪画框（太阳随峰走，标清 3 小时区间）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖亚麻森绿', paper: '#F3EEE4', ink: '#1A3A2F', muted: '#4A5E55', band: '#1A3A2F', band_ink: '#F3EEE4', accent: '#B53E2A', sun: '#DDA448', sky: '#E8DFCF', r1: '#8AA896', r2: '#3E6B59', r3: '#1A3A2F'},
    {name: '宣白赭红', paper: '#F7F4EE', ink: '#2A1D1B', muted: '#5D4D49', band: '#2A1D1B', band_ink: '#F7F4EE', accent: '#A93624', sun: '#D89A3C', sky: '#ECE4D8', r1: '#B89B8C', r2: '#7A4C41', r3: '#3B2320'},
  ];

  function ridgePath(pts, w, h) {
    const ext = [[0, pts[0][1] + 8], ...pts, [w, pts[pts.length - 1][1] + 10]];
    let d = `M 0 ${h} L ${ext[0][0].toFixed(1)} ${ext[0][1].toFixed(1)}`;
    for (let i = 0; i < ext.length - 1; i += 1) {
      const p0 = ext[Math.max(0, i - 1)], p1 = ext[i], p2 = ext[i + 1], p3 = ext[Math.min(ext.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6, c1y = p1[1] + (p2[1] - p0[1]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6, c2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
    }
    return d + ` L ${w} ${h} Z`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = [{label: isDaily ? '全天累计干活' : `近 ${m.days} 天累计`, value: `${k.one(m.hours)} 小时`, sub: `折合 ${k.one(m.workdays)} 个工作日`}, ...k.cards(view).slice(0, 2)];
    const fw = 516, fh = 266, fx = 42, fy = 152;
    const xs = items.map((_, i) => (items.length === 1 ? fw / 2 : 34 + (i / (items.length - 1)) * (fw - 68)));
    const ptsBack = items.map((it, i) => [xs[i], 188 - (it.value / maxV) * 98]);
    const ptsMid = items.map((it, i) => [xs[i], 206 - (it.value / maxV) * 88]);
    const ptsFront = items.map((it, i) => [xs[i], 232 - (it.value / maxV) * 56]);
    const sunX = xs[pk] != null ? Math.max(58, Math.min(fw - 58, xs[pk])) : 420;
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m07">`,
      `<defs><clipPath id="m07-art"><rect x="${fx}" y="${fy}" width="${fw}" height="${fh}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 杂志刊头
      `<rect x="42" y="30" width="516" height="3" fill="${c.ink}"/>`,
      k.text(isDaily ? 'COVEY 特刊' : 'COVEY 周刊', 42, 74, {size: 30, weight: 700, fill: c.ink, family: k.SERIF, track: 2}),
      k.badge(view.label, 558, 46, {h: 32, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 260, num: true}).svg,
      `<line x1="42" y1="90" x2="558" y2="90" stroke="${c.ink}" stroke-width="1.5"/>`,
      // 人物栏
      k.seal(view.owner, 42, 102, 34, c.ink),
      k.text(view.owner.name ? `本期人物 · ${view.owner.name}` : '本期人物 · 匿名特刊', 86, 125, {size: 19, weight: 700, fill: c.ink, width: 250}),
      k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `约等于 ${k.one(m.workdays)} 工作日`, 558, 125, {size: 14, weight: 700, fill: c.accent, anchor: 'end', width: 200}),
    ];

    // 山脊波浪画框（红日随峰值位置走，周报未完结节点空心区分）
    out.push(`<g clip-path="url(#m07-art)"><g transform="translate(${fx},${fy})">`);
    out.push(
      `<rect width="${fw}" height="${fh}" fill="${c.sky}"/>`,
      `<circle cx="${sunX.toFixed(1)}" cy="66" r="32" fill="${c.accent}" fill-opacity="0.88"/>`,
      `<circle cx="${Math.max(30, sunX - 42).toFixed(1)}" cy="82" r="14" fill="${c.sun}" fill-opacity="0.9"/>`,
    );
    if (items.length >= 2) {
      out.push(
        `<path d="${ridgePath(ptsBack, fw, fh)}" fill="${c.r1}"/>`,
        `<path d="${ridgePath(ptsMid, fw, fh)}" fill="${c.r2}"/>`,
        `<path d="${ridgePath(ptsFront, fw, fh)}" fill="${c.r3}"/>`,
      );
    } else {
      out.push(`<rect x="0" y="160" width="${fw}" height="${fh - 160}" fill="${c.r3}"/>`);
    }
    items.forEach((it, i) => {
      const [px, py] = ptsMid[i];
      const hi = i === pk && it.value > 0;
      const dotFill = it.isPartial ? c.sky : (hi ? c.accent : c.paper);
      const dash = it.isPartial ? ' stroke-dasharray="2 2"' : '';
      out.push(`<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${hi ? 6.5 : 4.2}" fill="${dotFill}" stroke="${c.ink}" stroke-width="2"${dash}/>`);
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, px.toFixed(1), fh - 12, {size: isDaily ? 12 : 13, weight: 700, fill: c.paper, anchor: 'middle', mono: isDaily}));
    });
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const artCap = isDaily
      ? `0–24 点山脊线 · ${pkItem.spanLabel}累计 ${k.one(pkItem.value)} 小时`
      : `近 ${m.days} 天山脊线 · ${pkItem.label}最忙 ${k.one(pkItem.value)} 小时`;
    out.push(k.text(artCap, 16, 26, {size: 13.5, weight: 700, fill: c.ink, width: 484, halo: c.sky, haloWidth: 3}));
    out.push(`</g></g><rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`);

    // 封面大标题与导语
    out.push(
      k.text(k.headline(view), 42, 480, {size: 40, weight: 700, fill: c.ink, family: k.SERIF, width: 516}),
      k.lines(k.subline(view), 42, 520, 26, {size: 17, weight: 500, fill: c.muted, width: 516, maxLines: 2}),
    );

    // 三栏索引
    out.push(`<line x1="42" y1="590" x2="558" y2="590" stroke="${c.ink}" stroke-width="1.5"/>`);
    const colW = 516 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const ix = 42 + idx * colW;
      out.push(
        k.text(item.label, ix, 622, {size: 14, weight: 600, fill: c.muted, width: colW - 12}),
        k.text(item.value, ix, 660, {size: 27, weight: 700, fill: idx === 0 ? c.accent : c.ink, width: colW - 12, num: true}),
        k.text(item.sub, ix, 688, {size: 13.5, fill: c.muted, width: colW - 12}),
      );
    });
    out.push(`<line x1="42" y1="718" x2="558" y2="718" stroke="${c.ink}" stroke-width="1.5"/>`);

    // 杂志页脚
    const footRight = cutTxt || `${view.since.replace(/-/g, '.')}–${k.shortDate(view.until)}`;
    out.push(
      k.text('Covey 个人战报 · 独立特刊', 42, 764, {size: 13.5, weight: 600, fill: c.muted, width: 280}),
      k.text(footRight, 558, 764, {size: 13.5, weight: 600, fill: c.muted, anchor: 'end', width: 220, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m07', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
