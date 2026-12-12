// m15 博朗工业铭牌：拉丝铝灰金属面板 + 四角十字螺钉 + 黑色 LED 段码表盘。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '铝灰橙绿', backdrop: '#D5D9DD', paper: '#E8EBEE', ink: '#1A1C1E', muted: '#525A62', band: '#C84214', band_ink: '#FFFFFF', panel: '#1A1C1E', panelInk: '#F4F5F6', ledOk: '#46B87A', ledHi: '#F0632D', ledOff: '#2C3034', border: '#9FA6AD', rule: '#B7BEC5', screwBg: '#B5BBC0', screwLine: '#687077'},
    {name: '炭黑琥珀', backdrop: '#141619', paper: '#24272B', ink: '#F0F2F4', muted: '#A3ACB5', band: '#D98E1F', band_ink: '#17181A', panel: '#121416', panelInk: '#F4F5F6', ledOk: '#5CC997', ledHi: '#F4AE38', ledOff: '#2A2E33', border: '#434952', rule: '#3D434C', screwBg: '#3D434C', screwLine: '#141619'},
  ];

  function screwSvg(cx, cy, c) {
    return `<g><circle cx="${cx}" cy="${cy}" r="6.5" fill="${c.screwBg}" stroke="${c.screwLine}" stroke-width="1.2"/>`
      + `<line x1="${cx - 3.5}" y1="${cy}" x2="${cx + 3.5}" y2="${cy}" stroke="${c.screwLine}" stroke-width="1.5"/></g>`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 28, py = 26, pw = 544, ph = 768, lx = 60, rx = 540, span = rx - lx;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 12);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = k.cards(view).slice(0, 3);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m15">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="12" fill="${c.paper}" stroke="${c.border}" stroke-width="2"/>`,
      screwSvg(px + 18, py + 18, c),
      screwSvg(px + pw - 18, py + 18, c),
      screwSvg(px + 18, py + ph - 18, c),
      screwSvg(px + pw - 18, py + ph - 18, c),
    ];

    // 顶栏铭牌型号
    out.push(
      k.text(isDaily ? 'COVEY · SK-24' : 'COVEY · SK-7D', lx, py + 62, {size: 21, weight: 700, fill: c.ink, mono: true, track: 1.5}),
      k.badge(view.label, rx, py + 38, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, rx: 3, align: 'right', maxW: 250, num: true}).svg,
      `<line x1="${lx}" y1="${py + 82}" x2="${rx}" y2="${py + 82}" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 黑色 LED 段码表盘
    const dx = lx, dy = py + 106, dw = span, dh = 294;
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 64, 210);
    out.push(
      `<rect x="${dx}" y="${dy}" width="${dw}" height="${dh}" rx="8" fill="${c.panel}"/>`,
      k.text(hStr, dx + 24, dy + 82, {size: hSize, weight: 800, fill: c.panelInk, width: 210, track: -2, num: true}),
      k.text('小时', (dx + 30 + k.measure(hStr, hSize)).toFixed(1), dy + 80, {size: 20, weight: 700, fill: '#9AA2A9'}),
      `<circle cx="${dx + dw - 114}" cy="${dy + 40}" r="4.5" fill="${c.ledOk}"/>`,
      k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : '运行正常', dx + dw - 24, dy + 44, {size: 13, weight: 700, fill: c.ledOk, anchor: 'end', width: 96}),
      k.text(`约等于 ${k.one(m.workdays)} 工作日`, dx + dw - 24, dy + 76, {size: 14.5, weight: 700, fill: c.ledHi, anchor: 'end', width: 175, num: true}),
    );

    // LED 段码柱阵
    const segAreaW = dw - 48, step = segAreaW / Math.max(1, items.length);
    const bw = Math.min(38, step * 0.68);
    items.forEach((it, idx) => {
      const lit = it.value > 0 ? Math.max(1, Math.round((it.value / maxV) * 8)) : 0;
      const bx = dx + 24 + idx * step + (step - bw) / 2;
      for (let s = 0; s < 8; s += 1) {
        const sy = dy + 244 - s * 16;
        const fill = s < lit ? ((idx === pk || s >= 6) ? c.ledHi : c.ledOk) : c.ledOff;
        out.push(`<rect x="${bx.toFixed(1)}" y="${sy}" width="${bw.toFixed(1)}" height="10" rx="1.5" fill="${fill}"/>`);
      }
      if (!isDaily || idx % 2 === 0) {
        out.push(k.text(isDaily ? `${it.short} 时` : it.label, (bx + bw / 2).toFixed(1), dy + 276, {size: 11.5, weight: 700, fill: '#9AA2A9', anchor: 'middle'}));
      }
    });

    // 三栏蚀刻规格条
    const sy = py + 432;
    out.push(
      `<line x1="${lx}" y1="${sy}" x2="${rx}" y2="${sy}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="${sy + 114}" x2="${rx}" y2="${sy + 114}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, sy + 30, {size: 12, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, sy + 68, {size: 26, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, sy + 94, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });

    // 面板摘要与底栏操作员
    out.push(
      k.text(k.headline(view), lx, py + 592, {size: 18, weight: 700, fill: c.ink, width: span}),
      k.lines(k.subline(view), lx, py + 622, 22, {size: 14, fill: c.muted, width: span, maxLines: 2}),
      `<line x1="${lx}" y1="${py + 676}" x2="${rx}" y2="${py + 676}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.seal(view.owner, lx, py + 694, 34, c.ink),
      k.text(view.owner.name ? `操作员 · ${view.owner.name}` : 'COVEY 个人面板', lx + 44, py + 718, {size: 19, weight: 700, fill: c.ink, width: 240}),
      k.text(view.footnote || `TYPE ${Math.round(m.hours)} · ${view.date_key.slice(0, 4)}`, rx, py + 718, {size: 12, weight: 700, fill: c.muted, anchor: 'end', width: 200, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m15', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
