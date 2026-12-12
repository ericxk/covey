// m26 天文星象轨道：午夜古籍星图蓝 + 香槟金轨道，行星大小映射每日或分时工时。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '古籍午夜金', paper: '#0F1B2D', core: '#182842', ink: '#F2E9D5', muted: '#9DB0C7', band: '#182842', band_ink: '#E5C57B', gold: '#E5C57B', peak: '#EB724A'},
    {name: '深翠星图银', paper: '#0E1F1E', core: '#16302E', ink: '#EEF3F0', muted: '#99B5AF', band: '#16302E', band_ink: '#E5BC63', gold: '#C8DCD4', peak: '#E5A345'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 7);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = k.cards(view).slice(0, 3);
    const lx = 38, rx = 562, span = rx - lx;
    const cx = 300, cy = 272;
    const angles = [-155, -106, -42, 16, 72, 134, 178, -72];

    const orbits = [];
    const planets = [];
    items.forEach((it, idx) => {
      const r = 60 + idx * 16;
      const op = Math.max(0.14, 0.36 - idx * 0.03).toFixed(2);
      orbits.push(`<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${c.gold}" stroke-opacity="${op}" stroke-width="1"/>`);
      const ang = angles[idx % angles.length] * Math.PI / 180;
      const px = cx + r * Math.cos(ang), py = cy + r * Math.sin(ang);
      const pr = it.value > 0 ? 4.5 + (it.value / maxV) * 7.5 : 3.2;
      const hi = idx === pk && it.value > 0;
      const fill = hi ? c.peak : c.gold;
      planets.push(`<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${pr.toFixed(1)}" fill="${fill}"/>`);
      const lx0 = cx + (r + pr + 15) * Math.cos(ang);
      const ly0 = cy + (r + pr + 15) * Math.sin(ang) + 4;
      planets.push(k.text(isDaily ? `${it.short} 时` : it.label, lx0.toFixed(1), ly0.toFixed(1), {
        size: 11.5, weight: 700, fill, anchor: 'middle', halo: c.paper, haloWidth: 4,
      }));
    });

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m26">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 32, {h: 32, px: 14, size: 14.5, weight: 700, fg: c.gold, stroke: c.gold, strokeWidth: 1.5, maxW: 310, num: true}).svg,
      k.seal(view.owner, 526, 31, 34, c.gold),
      view.owner.name ? k.text(view.owner.name, 516, 56, {size: 22, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'end', width: 150}) : '',
      `<line x1="${lx}" y1="80" x2="${rx}" y2="80" stroke="${c.gold}" stroke-opacity="0.35" stroke-width="1"/>`,
      // 星象轨道图
      `<line x1="${cx}" y1="104" x2="${cx}" y2="440" stroke="${c.gold}" stroke-opacity="0.14" stroke-dasharray="3 5"/>`,
      `<line x1="88" y1="${cy}" x2="512" y2="${cy}" stroke="${c.gold}" stroke-opacity="0.14" stroke-dasharray="3 5"/>`,
      orbits.join(''),
      planets.join(''),
      `<circle cx="${cx}" cy="${cy}" r="38" fill="${c.core}" stroke="${c.gold}" stroke-width="1.6"/>`,
      k.text(isDaily ? '全天轨道' : `${m.days} 日轨道`, cx, cy - 5, {size: 11, weight: 700, fill: c.gold, anchor: 'middle'}),
      k.text(`${k.one(m.workdays)} 天`, cx, cy + 16, {size: 14.5, weight: 700, fill: c.ink, anchor: 'middle', num: true}),
    ];

    // 居中主角工时
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 74, 290);
    const hw = k.measure(hStr, hSize), uw = k.measure('小时', 24);
    const startX = W / 2 - (hw + 8 + uw) / 2;
    out.push(
      k.text(hStr, startX.toFixed(1), 524, {size: hSize, weight: 800, fill: c.ink, width: 290, track: -2, num: true}),
      k.text('小时', (startX + hw + 8).toFixed(1), 522, {size: 24, weight: 700, fill: c.ink}),
      k.text(k.headline(view), W / 2, 562, {size: 19, weight: 700, fill: c.gold, anchor: 'middle', width: span}),
      k.text(k.subline(view), W / 2, 588, {size: 14, fill: c.muted, anchor: 'middle', width: span}),
    );

    // 三栏星图实绩
    out.push(
      `<line x1="${lx}" y1="612" x2="${rx}" y2="612" stroke="${c.gold}" stroke-opacity="0.35" stroke-width="1"/>`,
      `<line x1="${lx}" y1="726" x2="${rx}" y2="726" stroke="${c.gold}" stroke-opacity="0.35" stroke-width="1"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const mx = lx + (idx + 0.5) * colW;
      out.push(
        k.text(item.label, mx.toFixed(1), 644, {size: 12, fill: c.muted, anchor: 'middle', width: colW - 10}),
        k.text(item.value, mx.toFixed(1), 682, {size: 25, weight: 700, fill: c.ink, anchor: 'middle', width: colW - 10, num: true}),
        k.text(item.sub, mx.toFixed(1), 706, {size: 11.5, fill: c.muted, anchor: 'middle', width: colW - 10}),
      );
    });

    // 底栏
    out.push(
      k.text('Covey 星象轨道图 · 星体大小映射工时', lx, 770, {size: 12, weight: 600, fill: c.muted}),
      k.text(view.footnote || `CHART ${view.date_key}`, rx, 770, {size: 12, weight: 600, fill: c.muted, anchor: 'end', width: 200, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m26', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
