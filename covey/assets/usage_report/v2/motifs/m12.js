// m12 拍立得天光相纸：经典白边/炭边拍立得 + 24 小时昼夜天空色带与出活白柱。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '白边天光', backdrop: '#DEDAD2', shadow: '#BFB9AE', paper: '#FFFFFF', ink: '#1E2A3A', muted: '#4F5864', band: '#1E2A3A', band_ink: '#FFFDF8', tagBg: '#F4EFE6', tagFg: '#8A401D', rule: '#E8E4DC'},
    {name: '炭边暮色', backdrop: '#D4D1CA', shadow: '#B2AEA5', paper: '#1D2026', ink: '#F5F2EB', muted: '#A9B0BA', band: '#F5F2EB', band_ink: '#1D2026', tagBg: '#2B303A', tagFg: '#F3B467', rule: '#343A46'},
  ];
  const SKY = [
    '#1E2A3A', '#1E2A3A', '#223144', '#283B52', '#354E6B', '#626E8A',
    '#C7836B', '#EB9858', '#F4B85B', '#F2CE6E', '#87B6C9', '#69A1BC',
    '#5D98B6', '#6EA7BE', '#8CBAD0', '#D9A978', '#E38B5A', '#C26952',
    '#6B5B73', '#3E4A63', '#29384D', '#223042', '#1E2A3A', '#1E2A3A',
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const fx = 40, fy = 30, fw = 520, fh = 760;
    const px = fx + 26, py = fy + 26, ps = 468;
    const isDaily = view.period === 'daily';
    const cards = k.cards(view).slice(0, 3);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m12">`,
      `<defs><clipPath id="m12-photo"><rect x="${px}" y="${py}" width="${ps}" height="${ps}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${fx + 6}" y="${fy + 10}" width="${fw}" height="${fh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="${c.paper}"/>`,
    ];

    // 方形相纸天光色带
    out.push(`<g clip-path="url(#m12-photo)">`);
    const rw = ps / 24;
    for (let i = 0; i < 24; i += 1) {
      out.push(`<rect x="${(px + i * rw).toFixed(2)}" y="${py}" width="${(rw + 0.8).toFixed(2)}" height="${ps}" fill="${SKY[i]}"/>`);
    }
    // 顶部暗底遮罩带保证白字永远高对比清晰
    out.push(`<rect x="${px}" y="${py}" width="${ps}" height="216" fill="#141E2C" fill-opacity="0.46"/>`);
    out.push(`<rect x="${px}" y="${py + ps - 34}" width="${ps}" height="34" fill="#141E2C" fill-opacity="0.42"/>`);

    // 底部白色出活柱
    if (isDaily) {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001);
      hourly.forEach((v, i) => {
        if (v > 0) {
          const bh = Math.max(8, (v / top) * 164);
          out.push(`<rect x="${(px + i * rw + 3).toFixed(1)}" y="${(py + ps - bh - 34).toFixed(1)}" width="${(rw - 6).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="#FFFDF8" fill-opacity="0.93"/>`);
        }
      });
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '23:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? px + 14 : anc === 'end' ? px + ps - 14 : px + (hr + 0.5) * rw;
        out.push(k.text(lbl, tx.toFixed(1), py + ps - 12, {size: 11, weight: 700, fill: '#FFFDF8', anchor: anc, mono: true}));
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const step = (ps - 36) / Math.max(1, days.length), bw = Math.min(44, step * 0.62);
      days.forEach((d, i) => {
        const bx = px + 18 + i * step + (step - bw) / 2;
        if (d.hours > 0) {
          const bh = Math.max(12, (d.hours / top) * 164);
          out.push(`<rect x="${bx.toFixed(1)}" y="${(py + ps - bh - 34).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="#FFFDF8" fill-opacity="0.93"/>`);
        }
        out.push(k.text(d.weekday, (bx + bw / 2).toFixed(1), py + ps - 12, {size: 11.5, weight: 700, fill: '#FFFDF8', anchor: 'middle'}));
      });
    }

    // 照片内左上周期卡与大数字
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 78, 300);
    out.push(
      k.badge(view.label, px + 18, py + 18, {h: 30, px: 14, size: 13.5, weight: 700, bg: '#FFFDF8', fg: '#1E2A3A', maxW: 260, num: true}).svg,
      k.text(hStr, px + 20, py + 148, {size: hSize, weight: 800, fill: '#FFFDF8', width: 300, track: -2, num: true}),
      k.text('小时', (px + 28 + k.measure(hStr, hSize)).toFixed(1), py + 146, {size: 26, weight: 700, fill: '#FFFDF8'}),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, px + 22, py + 184, {size: 19, weight: 700, fill: '#FFFDF8', width: 420}),
      '</g>',
    );

    // 拍立得底部白边 / 炭边留白区
    const cy = py + ps + 22;
    out.push(k.seal(view.owner, px, cy, 34, c.ink));
    out.push(k.text(view.owner.name || 'Covey 相纸', px + 44, cy + 25, {size: 23, weight: 700, fill: c.ink, family: k.SERIF, width: 200}));
    const tagTxt = k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : (view.footnote || `共 ${m.days} 天`);
    out.push(k.badge(tagTxt, px + ps, cy + 3, {h: 28, px: 12, size: 12.5, weight: 700, bg: c.tagBg, fg: c.tagFg, align: 'right', maxW: 195}).svg);

    out.push(
      k.text(k.headline(view), px, cy + 78, {size: 20, weight: 700, fill: c.ink, family: k.SERIF, width: ps}),
      k.text(k.subline(view), px, cy + 106, {size: 14, fill: c.muted, width: ps}),
      `<line x1="${px}" y1="${cy + 132}" x2="${px + ps}" y2="${cy + 132}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    const colW = ps / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const sx = px + idx * colW;
      out.push(
        k.text(item.label, sx, cy + 160, {size: 12, fill: c.muted, width: colW - 8}),
        k.text(item.value, sx, cy + 184, {size: 17.5, weight: 700, fill: c.ink, width: colW - 8, num: true}),
      );
    });
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m12', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
