// m12 拍立得天光相纸：经典白边/炭边拍立得 + 24 小时昼夜天空色带与实测白柱（截止时间永不丢失）。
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
    const fx = 40, fy = 28, fw = 520, fh = 764;
    const px = fx + 26, py = fy + 26, ps = 468;
    const isDaily = view.period === 'daily';
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m12">`,
      `<defs><clipPath id="m12-photo"><rect x="${px}" y="${py}" width="${ps}" height="${ps}"/></clipPath>${k.hatchDef('m12-hatch', '#FFFDF8', 0.55, 7)}</defs>`,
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
    // 顶部暗底遮罩带保证白字高对比清晰
    out.push(`<rect x="${px}" y="${py}" width="${ps}" height="216" fill="#141E2C" fill-opacity="0.48"/>`);
    out.push(`<rect x="${px}" y="${py + ps - 36}" width="${ps}" height="36" fill="#141E2C" fill-opacity="0.48"/>`);

    // 底部白色出活柱（未到来/未完结斜纹区分，零值不画假柱）
    if (isDaily) {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001);
      const cut = k.cutoffHour(view).decimal;
      hourly.forEach((v, i) => {
        const bx = px + i * rw + 3;
        const bw = rw - 6;
        const future = Boolean(view.partial && i >= Math.ceil(cut) && cut < 24);
        if (future) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(py + ps - 54).toFixed(1)}" width="${bw.toFixed(1)}" height="18" rx="2" fill="url(#m12-hatch)" stroke="#FFFDF8" stroke-opacity="0.55" stroke-width="1"/>`);
        } else if (v > 0) {
          const bh = Math.max(8, (v / top) * 164);
          out.push(`<rect x="${bx.toFixed(1)}" y="${(py + ps - bh - 36).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="#FFFDF8" fill-opacity="0.93"/>`);
        }
      });
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? px + 14 : anc === 'end' ? px + ps - 14 : px + (hr + 0.5) * rw;
        out.push(k.text(lbl, tx.toFixed(1), py + ps - 12, {size: 12.5, weight: 700, fill: '#FFFDF8', anchor: anc, mono: true}));
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const step = (ps - 36) / Math.max(1, days.length), bw = Math.min(44, step * 0.62);
      days.forEach((d, i) => {
        const bx = px + 18 + i * step + (step - bw) / 2;
        const isLastPartial = Boolean(view.partial && i === days.length - 1);
        if (d.hours > 0) {
          const bh = Math.max(12, (d.hours / top) * 164);
          if (isLastPartial) {
            out.push(`<rect x="${bx.toFixed(1)}" y="${(py + ps - bh - 36).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="url(#m12-hatch)" stroke="#FFFDF8" stroke-width="2" stroke-dasharray="4 3"/>`);
          } else {
            out.push(`<rect x="${bx.toFixed(1)}" y="${(py + ps - bh - 36).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="#FFFDF8" fill-opacity="0.93"/>`);
          }
        }
        const wkLbl = isLastPartial ? `${d.weekday}*` : d.weekday;
        out.push(k.text(wkLbl, (bx + bw / 2).toFixed(1), py + ps - 12, {size: 13, weight: 700, fill: '#FFFDF8', anchor: 'middle'}));
      });
    }

    // 照片内左上周期卡与右上固定截止时间（永不被连跑标签挤掉）
    out.push(
      k.badge(view.label, px + 18, py + 18, {h: 32, px: 14, size: 14, weight: 700, bg: '#FFFDF8', fg: '#1E2A3A', maxW: 265, num: true}).svg,
      cutTxt ? k.badge(cutTxt, px + ps - 18, py + 18, {h: 32, px: 12, size: 13, weight: 700, bg: '#141E2C', fg: '#FFFDF8', stroke: '#FFFDF8', strokeWidth: 1, align: 'right', maxW: 155, num: true}).svg : '',
      k.numUnit(k.one(m.hours), '小时', px + 20, py + 146, {
        size: 80, unitSize: 28, weight: 800, unitWeight: 700, fill: '#FFFDF8', width: 428, track: -2, dx: 10,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, px + 22, py + 186, {size: 20, weight: 700, fill: '#FFFDF8', width: 424}),
      '</g>',
    );

    // 拍立得底部白边 / 炭边留白区：截止时间固定落位，连跑退为辅助
    const cy = py + ps + 20;
    out.push(k.seal(view.owner, px, cy, 34, c.ink));
    out.push(k.text(view.owner.name || 'Covey 相纸', px + 44, cy + 25, {size: 23, weight: 700, fill: c.ink, family: k.SERIF, width: 195}));
    const tagTxt = cutTxt || (k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `共 ${m.days} 天`);
    out.push(k.badge(tagTxt, px + ps, cy + 3, {h: 28, px: 12, size: 13, weight: 700, bg: c.tagBg, fg: c.tagFg, align: 'right', maxW: 210}).svg);

    out.push(
      k.text(k.headline(view), px, cy + 76, {size: 21, weight: 700, fill: c.ink, family: k.SERIF, width: ps}),
      k.lines(k.subline(view), px, cy + 104, 21, {size: 14.5, fill: c.muted, width: ps, maxLines: 1}),
      `<line x1="${px}" y1="${cy + 126}" x2="${px + ps}" y2="${cy + 126}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    const colW = ps / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const sx = px + idx * colW;
      out.push(
        k.text(item.label, sx, cy + 154, {size: 13.5, fill: c.muted, width: colW - 8}),
        k.text(item.value, sx, cy + 184, {size: 19.5, weight: 700, fill: c.ink, width: colW - 8, num: true}),
      );
    });
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m12', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
