// m31 琥珀点阵打孔卡：深炭灰底 + 7×24 琥珀亮暗点阵，一眼看清昼夜密度。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '炭灰琥珀', paper: '#191B18', box: '#20231F', ink: '#EAE8E0', muted: '#999C94', band: '#F6B543', band_ink: '#191B18', rule: '#343832', dot0: '#2D302C', dot1: '#7A5B2A', dot2: '#D48B28', dot3: '#F6B543'},
    {name: '深蓝薄荷', paper: '#121A24', box: '#182230', ink: '#EBF0F5', muted: '#94A3B5', band: '#57D6B8', band_ink: '#121A24', rule: '#2A3747', dot0: '#243142', dot1: '#2A6B62', dot2: '#3BA38E', dot3: '#57D6B8'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const lx = 38, rx = 562, span = rx - lx;
    const cards = k.cards(view).slice(0, 3);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m31">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 32, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 310, num: true}).svg,
      k.seal(view.owner, 526, 31, 36, c.band),
      view.owner.name ? k.text(view.owner.name, 516, 57, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 150}) : '',
      `<line x1="${lx}" y1="82" x2="${rx}" y2="82" stroke="${c.rule}" stroke-width="1.5"/>`,
    ];

    // 主角数字区
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 78, 290);
    const subTag = isDaily ? '24 小时琥珀点阵打孔板' : `近 ${m.days} 天 × 24 小时点阵打孔板`;
    out.push(
      k.text(subTag, lx, 120, {size: 13, weight: 700, fill: c.muted}),
      k.text(hStr, lx - 2, 206, {size: hSize, weight: 800, fill: c.band, width: 290, track: -2, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), 204, {size: 26, weight: 700, fill: c.ink}),
      k.text(k.headline(view), lx, 244, {size: 20, weight: 700, fill: c.ink, width: span}),
    );

    // 点阵打孔板框
    const bx = lx, by = 276, bw = span, bh = 276;
    out.push(`<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="10" fill="${c.box}" stroke="${c.rule}" stroke-width="1.5"/>`);
    const dots = [];
    if (!isDaily && view.series.matrix && view.series.matrix.length) {
      const mat = view.series.matrix;
      const days = view.series.days || [];
      let topCell = 0.001;
      mat.forEach(row => row.forEach(v => { if (v > topCell) topCell = v; }));
      const rowPitch = Math.min(31, 210 / Math.max(1, mat.length));
      const y0 = by + 32 + Math.max(0, (210 - rowPitch * mat.length) / 2);
      mat.forEach((row, r) => {
        const ry = y0 + r * rowPitch;
        const wk = days[r] ? days[r].weekday : `D${r + 1}`;
        dots.push(k.text(wk, bx + 16, ry + 4, {size: 11.5, weight: 700, fill: c.muted}));
        for (let col = 0; col < 24; col += 1) {
          const val = Number(row[col] || 0);
          const ratio = val / topCell;
          const cx = bx + 58 + col * 19.4;
          let fill = c.dot0, rad = 4.2;
          if (ratio > 0.68) { fill = c.dot3; rad = 6.6; }
          else if (ratio > 0.34) { fill = c.dot2; rad = 5.8; }
          else if (ratio > 0.04) { fill = c.dot1; rad = 5.0; }
          dots.push(`<circle cx="${cx.toFixed(1)}" cy="${ry.toFixed(1)}" r="${rad}" fill="${fill}"/>`);
        }
      });
    } else {
      // 日报：24 列 × 6 级亮暗点阵均衡打孔板
      const hourly = view.series.hourly || new Array(24).fill(0);
      const topH = Math.max(...hourly, 0.001);
      for (let col = 0; col < 24; col += 1) {
        const val = Number(hourly[col] || 0);
        const lit = val > 0 ? Math.max(1, Math.round((val / topH) * 6)) : 0;
        const cx = bx + 36 + col * 19.6;
        for (let row = 0; row < 6; row += 1) {
          const cy = by + 206 - row * 30;
          let fill = c.dot0, rad = 4.6;
          if (row < lit) {
            fill = row >= 4 ? c.dot3 : row >= 2 ? c.dot2 : c.dot1;
            rad = row >= 4 ? 6.8 : 5.8;
          }
          dots.push(`<circle cx="${cx.toFixed(1)}" cy="${cy}" r="${rad}" fill="${fill}"/>`);
        }
      }
      dots.push(k.text('凌晨 0–7 点', bx + 36, by + 26, {size: 11, fill: c.band, weight: 700}));
      dots.push(k.text('日间 07–24 点', bx + 174, by + 26, {size: 11, fill: c.muted}));
    }
    const axisX0 = isDaily ? bx + 36 : bx + 58;
    const axisStep = isDaily ? 19.6 : 19.4;
    out.push(
      dots.join(''),
      k.text('00 时', axisX0.toFixed(1), by + bh - 14, {size: 11, fill: c.muted, mono: true}),
      k.text('07 时', (axisX0 + 7 * axisStep).toFixed(1), by + bh - 14, {size: 11, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('14 时', (axisX0 + 14 * axisStep).toFixed(1), by + bh - 14, {size: 11, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('23 时', (axisX0 + 23 * axisStep).toFixed(1), by + bh - 14, {size: 11, fill: c.muted, anchor: 'end', mono: true}),
    );

    // 三栏实绩
    out.push(
      `<line x1="${lx}" y1="584" x2="${rx}" y2="584" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="712" x2="${rx}" y2="712" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 620, {size: 12.5, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 660, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 686, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚
    const rightFoot = view.footnote || (k.has(view, 'pass_rate') ? `${k.pct(m.pass_rate)} PASS` : `COVEY · ${m.days}D`);
    out.push(
      k.text('Covey 点阵打孔卡 · 亮度越强出活越密', lx, 764, {size: 12, weight: 600, fill: c.muted}),
      k.text(rightFoot, rx, 764, {size: 12, weight: 700, fill: c.muted, anchor: 'end', width: 170, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m31', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
