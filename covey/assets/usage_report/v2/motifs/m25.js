// m25 等高线地形图：暖米户外地形图 + 森林绿等高线峰顶标记（完整 3 小时区间，无次峰不造假山）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖米森绿', paper: '#F2EDE3', mapBg: '#EAE3D5', ink: '#1A332A', muted: '#4B6359', band: '#1E4D3B', band_ink: '#F2EDE3', ring2: '#3B6E5B', accent: '#B54B22', accentInk: '#F2EDE3'},
    {name: '山岩灰蓝', paper: '#EDF0F2', mapBg: '#E2E7EB', ink: '#192E40', muted: '#495E70', band: '#1E3D58', band_ink: '#EDF0F2', ring2: '#466985', accent: '#B34320', accentInk: '#EDF0F2'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const ranked = items.map((it, idx) => ({it, idx})).sort((a, b) => b.it.value - a.it.value);
    const top1 = ranked[0] || {it: {label: '主峰', spanLabel: '00–03 点', value: m.hours}, idx: 5};
    const top2 = ranked[1] || {it: {label: '次峰', spanLabel: '03–06 点', value: 0}, idx: 2};
    const hasTop2 = top2.it.value > 0;
    const cards = k.cards(view).slice(0, 3);
    const lx = 38, rx = 562, span = rx - lx;
    const cutTxt = k.cutoffText(view);

    // 两个山峰位置根据数据略有变化但恒稳落在画框安全区内
    const mw = span, mh = 308, mx = lx, my = 104;
    const p1x = !hasTop2 ? 262 : (top1.idx >= top2.idx ? 364 : 158);
    const p1y = 148;
    const p2x = top1.idx >= top2.idx ? 148 : 368;
    const p2y = 182;

    const rings = [];
    for (let i = 1; i <= 8; i += 1) {
      rings.push(`<ellipse cx="${p1x}" cy="${p1y}" rx="${20 + i * 24}" ry="${15 + i * 17}" transform="rotate(-12 ${p1x} ${p1y})" fill="none" stroke="${c.band}" stroke-width="${i % 2 === 0 ? 1.6 : 0.9}" stroke-opacity="${(0.92 - i * 0.07).toFixed(2)}"/>`);
    }
    if (hasTop2) {
      for (let i = 1; i <= 6; i += 1) {
        rings.push(`<ellipse cx="${p2x}" cy="${p2y}" rx="${16 + i * 21}" ry="${13 + i * 14}" transform="rotate(14 ${p2x} ${p2y})" fill="none" stroke="${c.ring2}" stroke-width="${i % 2 === 0 ? 1.4 : 0.8}" stroke-opacity="${(0.8 - i * 0.08).toFixed(2)}"/>`);
      }
    }
    const lbl1 = `${isDaily ? top1.it.spanLabel : top1.it.label}峰顶 ${k.one(top1.it.value)} 小时`;
    const lbl2 = hasTop2 ? `${isDaily ? top2.it.spanLabel : top2.it.label} ${k.one(top2.it.value)} 小时` : '';

    // 底部按时间顺序的小剖面线
    const profBase = mh - 24, profH = 38;
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const profPts = items.map((it, i) => [
      items.length === 1 ? mw / 2 : 24 + (i / (items.length - 1)) * (mw - 48),
      profBase - (it.value / maxV) * profH,
    ]);
    const profLine = profPts.length >= 2 ? profPts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ') : '';

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m25">`,
      `<defs><clipPath id="m25-map"><rect x="${mx}" y="${my}" width="${mw}" height="${mh}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 32, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 310, num: true}).svg,
      k.seal(view.owner, 526, 31, 36, c.band),
      view.owner.name ? k.text(view.owner.name, 516, 57, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 150}) : '',
      `<line x1="${lx}" y1="82" x2="${rx}" y2="82" stroke="${c.band}" stroke-width="2"/>`,
    ];

    // 等高线地图画框
    out.push(
      `<g clip-path="url(#m25-map)"><g transform="translate(${mx},${my})">`,
      `<rect width="${mw}" height="${mh}" fill="${c.mapBg}"/>`,
      rings.join(''),
      `<polygon points="${p1x},${p1y - 13} ${p1x + 9},${p1y + 5} ${p1x - 9},${p1y + 5}" fill="${c.accent}"/>`,
      k.badge(lbl1, p1x, p1y - 52, {h: 30, px: 12, size: 13.5, weight: 700, bg: c.accent, fg: c.accentInk, rx: 4, align: 'center', maxW: 235, num: true}).svg,
      hasTop2 ? `<polygon points="${p2x},${p2y - 10} ${p2x + 7},${p2y + 4} ${p2x - 7},${p2y + 4}" fill="${c.band}"/>` : '',
      lbl2 ? k.text(lbl2, p2x, p2y - 20, {size: 13, weight: 700, fill: c.band, anchor: 'middle', halo: c.mapBg, haloWidth: 4, num: true}) : '',
      profLine ? `<path d="${profLine}" fill="none" stroke="${c.accent}" stroke-width="2.2" stroke-opacity="0.88"/>` : '',
      k.text(isDaily ? 'TOPO MAP · 0–24 点地形剖面' : `TOPO MAP · 近 ${m.days} 天地形剖面`, 16, 26, {size: 13, weight: 700, fill: c.band}),
      k.text(`N ↑ ${view.date_key}`, mw - 16, 26, {size: 12.5, fill: c.muted, anchor: 'end', mono: true}),
      `</g></g><rect x="${mx}" y="${my}" width="${mw}" height="${mh}" fill="none" stroke="${c.band}" stroke-width="2"/>`,
    );

    // 主角数字区（tspan 同基线紧排 + 平衡换行）
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx - 2, 504, {
        size: 78, unitSize: 26, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -2, dx: 10,
      }),
      k.text(k.headline(view), lx, 544, {size: 21, weight: 700, fill: c.accent, width: span}),
      k.lines(k.subline(view), lx, 574, 21, {size: 15, fill: c.muted, width: span, maxLines: 2}),
    );

    // 三栏实绩
    out.push(
      `<line x1="${lx}" y1="612" x2="${rx}" y2="612" stroke="${c.band}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="724" x2="${rx}" y2="724" stroke="${c.band}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 642, {size: 13.5, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 680, {size: 26, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 706, {size: 13, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚
    out.push(
      k.text('Covey 等高线地形战报', lx, 768, {size: 13.5, weight: 700, fill: c.muted}),
      k.text(cutTxt || (k.has(view, 'pass_rate') ? `${k.pct(m.pass_rate)} 一次跑通` : `折合 ${k.one(m.workdays)} 天`), rx, 768, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 220, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m25', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
