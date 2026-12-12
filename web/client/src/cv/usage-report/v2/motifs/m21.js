// m21 现代建筑蓝图：工程晒图深蓝网格 + 白色尺寸标注线 + 立面剖面柱图。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '晒图深蓝', paper: '#143C7B', ink: '#FFFFFF', muted: '#C4DCFF', band: '#0E2C5C', band_ink: '#FFFFFF', accent: '#F7C948', grid: '#FFFFFF'},
    {name: '墨黑青图', paper: '#112633', ink: '#F4FAFC', muted: '#B2D4E0', band: '#0B1B24', band_ink: '#F4FAFC', accent: '#F2C14E', grid: '#A8DAE8'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const sx = 24, sy = 24, sw = 552, sh = 772, lx = 52, rx = 548, span = rx - lx;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', value: 0};
    const cards = k.cards(view).slice(0, 2);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m21">`,
      `<defs><pattern id="m21-grid" width="24" height="24" patternUnits="userSpaceOnUse"><path d="M 24 0 L 0 0 0 24" fill="none" stroke="${c.grid}" stroke-opacity="0.1" stroke-width="1"/></pattern></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m21-grid)"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="none" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    // 顶栏
    out.push(
      k.text('COVEY 工程晒图 · DWG-21', lx, 72, {size: 18, weight: 700, fill: c.ink, mono: true, track: 1}),
      k.badge(view.label, rx, 48, {h: 30, px: 12, size: 13.5, weight: 700, fg: c.accent, stroke: c.accent, strokeWidth: 1.5, align: 'right', maxW: 245, num: true}).svg,
      `<line x1="${lx}" y1="92" x2="${rx}" y2="92" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1.5"/>`,
    );

    // 尺寸标注线 + 大数字
    const dimText = `SPAN · ${k.one(m.workdays)} WORKDAYS`;
    const dimW = k.measure(dimText, 11.5);
    const midL = W / 2 - dimW / 2 - 12, midR = W / 2 + dimW / 2 + 12;
    out.push(
      `<line x1="${lx}" y1="120" x2="${lx}" y2="132" stroke="${c.muted}" stroke-width="1.2"/>`,
      `<line x1="${lx}" y1="126" x2="${midL.toFixed(1)}" y2="126" stroke="${c.muted}" stroke-width="1"/>`,
      k.text(dimText, W / 2, 130, {size: 11.5, fill: c.muted, anchor: 'middle', mono: true}),
      `<line x1="${midR.toFixed(1)}" y1="126" x2="${rx}" y2="126" stroke="${c.muted}" stroke-width="1"/>`,
      `<line x1="${rx}" y1="120" x2="${rx}" y2="132" stroke="${c.muted}" stroke-width="1.2"/>`,
    );
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 78, 280);
    out.push(
      k.text(hStr, lx - 2, 218, {size: hSize, weight: 800, fill: c.ink, width: 280, track: -2, num: true}),
      k.text('小时', (lx + 8 + k.measure(hStr, hSize)).toFixed(1), 216, {size: 25, weight: 700, fill: c.ink}),
      k.text(k.headline(view), lx, 256, {size: 20, weight: 700, fill: c.accent, width: span}),
    );

    // 立面剖面柱图
    const ex = lx, ey = 282, ew = span, eh = 270;
    const baseY = ey + 224, barMaxH = 152;
    out.push(
      `<rect x="${ex}" y="${ey}" width="${ew}" height="${eh}" fill="${c.band}" fill-opacity="0.45" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1.2"/>`,
      k.text(isDaily ? '立面剖面图 · 全天分时段工时（小时）' : `立面剖面图 · 近 ${m.days} 天每日工时（小时）`, ex + 14, ey + 26, {size: 12, fill: c.muted, width: 310}),
      k.text(`${isDaily ? `${pkItem.short} 时` : pkItem.label}最高 ${k.one(pkItem.value)} 小时`, ex + ew - 14, ey + 26, {size: 12, weight: 700, fill: c.accent, anchor: 'end', width: 170}),
      `<line x1="${ex + 16}" y1="${baseY}" x2="${ex + ew - 16}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${ex + 16}" y1="${baseY - 76}" x2="${ex + ew - 16}" y2="${baseY - 76}" stroke="${c.ink}" stroke-opacity="0.28" stroke-dasharray="4 4"/>`,
    );
    const step = (ew - 36) / Math.max(1, items.length);
    const bw = Math.min(42, step * 0.64);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(8, (it.value / maxV) * barMaxH) : 2;
      const bx = ex + 18 + idx * step + (step - bw) / 2;
      const by = baseY - bh;
      const hi = idx === pk && it.value > 0;
      const stroke = hi ? c.accent : c.ink;
      out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${stroke}" fill-opacity="${hi ? 0.24 : 0.13}" stroke="${stroke}" stroke-width="1.8"/>`);
      if (it.value > 0) {
        out.push(k.text(k.one(it.value), (bx + bw / 2).toFixed(1), (by - 8).toFixed(1), {size: 11.5, fill: stroke, anchor: 'middle', mono: true}));
      }
      out.push(k.text(isDaily ? `${it.short} 时` : it.label, (bx + bw / 2).toFixed(1), baseY + 24, {size: 12, weight: 700, fill: c.muted, anchor: 'middle'}));
    });

    // 底部工程图签栏（三格）
    const ty = 582, th = 124;
    const c1 = lx + 194, c2 = lx + 346;
    out.push(
      `<rect x="${lx}" y="${ty}" width="${span}" height="${th}" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${c1}" y1="${ty}" x2="${c1}" y2="${ty + th}" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1"/>`,
      `<line x1="${c2}" y1="${ty}" x2="${c2}" y2="${ty + th}" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1"/>`,
      // 格 1：项目主人与私章
      k.text('项目主人', lx + 14, ty + 28, {size: 11.5, fill: c.muted}),
      k.text(view.owner.name || '匿名工程图', lx + 14, ty + 64, {size: 21, weight: 700, fill: c.ink, width: 120}),
      k.seal(view.owner, c1 - 48, ty + 40, 36, c.ink),
      k.text(k.has(view, 'streak') ? `连跑 ${m.streak} 天` : `共 ${m.days} 天`, lx + 14, ty + 104, {size: 12, fill: c.muted}),
    );
    cards.forEach((item, idx) => {
      const gx = idx === 0 ? c1 + 14 : c2 + 14;
      const gw = idx === 0 ? (c2 - c1 - 24) : (rx - c2 - 24);
      out.push(
        k.text(item.label, gx, ty + 28, {size: 11.5, fill: c.muted, width: gw}),
        k.text(item.value, gx, ty + 68, {size: 23, weight: 800, fill: idx === 0 ? c.accent : c.ink, width: gw, num: true}),
        k.text(item.sub, gx, ty + 104, {size: 11.5, fill: c.muted, width: gw}),
      );
    });

    // 图纸底边比例尺备注
    out.push(
      k.lines(k.subline(view), lx, 744, 17, {size: 12, fill: c.muted, width: 356, maxLines: 2}),
      k.text(view.footnote || `SCALE 1:1 · ${view.date_key.slice(0, 4)}`, rx, 756, {size: 12, fill: c.muted, anchor: 'end', width: 148, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m21', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
