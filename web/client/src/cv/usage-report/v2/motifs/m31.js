// m31 琥珀点阵打孔卡：深炭灰底 + 7×24 琥珀亮暗点阵（补 0/6/12/18/24 刻度，未到时段空心斜杠区分）。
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
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m31">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 32, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 310, num: true}).svg,
      k.seal(view.owner, 526, 31, 36, c.band),
      view.owner.name ? k.text(view.owner.name, 516, 57, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 150}) : '',
      `<line x1="${lx}" y1="82" x2="${rx}" y2="82" stroke="${c.rule}" stroke-width="1.5"/>`,
    ];

    // 主角数字区（tspan 同基线紧排）
    const subTag = isDaily ? '24 小时琥珀点阵打孔板' : `近 ${m.days} 天 × 24 小时点阵打孔板`;
    out.push(
      k.text(subTag, lx, 120, {size: 14, weight: 700, fill: c.muted}),
      k.numUnit(k.one(m.hours), '小时', lx - 2, 206, {
        size: 80, unitSize: 27, weight: 800, unitWeight: 700, fill: c.band, unitFill: c.ink, width: span, track: -2, dx: 10,
      }),
      k.text(k.headline(view), lx, 246, {size: 21, weight: 700, fill: c.ink, width: span}),
    );

    // 点阵打孔板框
    const bx = lx, by = 276, bw = span, bh = 278;
    out.push(`<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="10" fill="${c.box}" stroke="${c.rule}" stroke-width="1.5"/>`);
    const dots = [];
    if (!isDaily && view.series.matrix && view.series.matrix.length) {
      const mat = view.series.matrix;
      const days = view.series.days || [];
      let topCell = 0.001;
      mat.forEach(row => row.forEach(v => { if (v > topCell) topCell = v; }));
      const rowPitch = Math.min(31, 206 / Math.max(1, mat.length));
      const y0 = by + 32 + Math.max(0, (206 - rowPitch * mat.length) / 2);
      mat.forEach((row, r) => {
        const ry = y0 + r * rowPitch;
        const isLastPartial = Boolean(view.partial && r === mat.length - 1);
        const wk = (days[r] ? days[r].weekday : `D${r + 1}`) + (isLastPartial ? '*' : '');
        dots.push(k.text(wk, bx + 12, ry + 5, {size: 13, weight: 700, fill: c.muted}));
        for (let col = 0; col < 24; col += 1) {
          const cx = bx + 62 + col * 19.2;
          const future = Boolean(isLastPartial && col >= Math.ceil(cut) && cut < 24);
          if (future) {
            dots.push(`<line x1="${(cx - 3.5).toFixed(1)}" y1="${(ry + 3.5).toFixed(1)}" x2="${(cx + 3.5).toFixed(1)}" y2="${(ry - 3.5).toFixed(1)}" stroke="${c.muted}" stroke-opacity="0.45" stroke-width="1.3"/>`);
            continue;
          }
          const val = Number(row[col] || 0);
          const ratio = val / topCell;
          let fill = c.dot0, rad = 4.2;
          if (ratio > 0.68) { fill = c.dot3; rad = 6.6; }
          else if (ratio > 0.34) { fill = c.dot2; rad = 5.8; }
          else if (ratio > 0.04) { fill = c.dot1; rad = 5.0; }
          dots.push(`<circle cx="${cx.toFixed(1)}" cy="${ry.toFixed(1)}" r="${rad}" fill="${fill}"/>`);
        }
      });
    } else {
      // 日报：24 列 × 6 级亮暗点阵均衡打孔板（顶部标注真实亮度档位，不与颜色打架）
      const hourly = view.series.hourly || new Array(24).fill(0);
      const topH = Math.max(...hourly, 0.001);
      for (let col = 0; col < 24; col += 1) {
        const future = Boolean(view.partial && col >= Math.ceil(cut) && cut < 24);
        const val = Number(hourly[col] || 0);
        const lit = val > 0 ? Math.max(1, Math.round((val / topH) * 6)) : 0;
        const cx = bx + 36 + col * 19.6;
        for (let row = 0; row < 6; row += 1) {
          const cy = by + 206 - row * 28;
          if (future) {
            dots.push(`<circle cx="${cx.toFixed(1)}" cy="${cy}" r="3.4" fill="none" stroke="${c.muted}" stroke-opacity="0.35" stroke-width="1"/>`);
            continue;
          }
          let fill = c.dot0, rad = 4.6;
          if (row < lit) {
            fill = row >= 4 ? c.dot3 : row >= 2 ? c.dot2 : c.dot1;
            rad = row >= 4 ? 6.6 : 5.6;
          }
          dots.push(`<circle cx="${cx.toFixed(1)}" cy="${cy}" r="${rad}" fill="${fill}"/>`);
        }
      }
      dots.push(
        k.text('低', bx + 20, by + 26, {size: 12.5, fill: c.muted}),
        `<circle cx="${bx + 44}" cy="${by + 21}" r="4.2" fill="${c.dot0}"/>`,
        `<circle cx="${bx + 60}" cy="${by + 21}" r="5" fill="${c.dot1}"/>`,
        `<circle cx="${bx + 78}" cy="${by + 21}" r="5.6" fill="${c.dot2}"/>`,
        `<circle cx="${bx + 98}" cy="${by + 21}" r="6.4" fill="${c.dot3}"/>`,
        k.text('高', bx + 112, by + 26, {size: 12.5, fill: c.band, weight: 700}),
        k.text(`顶格 ≈ ${k.one(topH)} 小时`, bx + bw - 20, by + 26, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', num: true}),
      );
    }
    const axisX0 = isDaily ? bx + 36 : bx + 62;
    const axisStep = isDaily ? 19.6 : 19.2;
    out.push(
      dots.join(''),
      k.text('00 点', axisX0.toFixed(1), by + bh - 12, {size: 12.5, fill: c.muted, mono: true}),
      k.text('06 点', (axisX0 + 6 * axisStep).toFixed(1), by + bh - 12, {size: 12.5, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('12 点', (axisX0 + 12 * axisStep).toFixed(1), by + bh - 12, {size: 12.5, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('18 点', (axisX0 + 18 * axisStep).toFixed(1), by + bh - 12, {size: 12.5, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('24 点', (axisX0 + 23 * axisStep).toFixed(1), by + bh - 12, {size: 12.5, fill: c.muted, anchor: 'end', mono: true}),
    );

    // 三栏实绩
    out.push(
      `<line x1="${lx}" y1="586" x2="${rx}" y2="586" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="714" x2="${rx}" y2="714" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 620, {size: 13.5, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 660, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 688, {size: 13, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚
    const rightFoot = cutTxt || (k.has(view, 'pass_rate') ? `跑通占比 ${k.pct(m.pass_rate)}` : `共 ${m.days} 天`);
    out.push(
      k.text('Covey 点阵打孔卡 · 亮度越高出活越密', lx, 764, {size: 13.5, weight: 600, fill: c.muted, width: 310}),
      k.text(rightFoot, rx, 764, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 200, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m31', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
