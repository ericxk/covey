// m21 现代建筑蓝图：工程晒图深蓝网格 + 真实量程尺寸线 + 立面剖面柱图（补 3 小时区间与未完结斜纹）。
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
    const maxV = Math.max(...items.map(x => x.value), 0);
    const yCap = k.niceCeil(maxV, isDaily ? 2 : 10);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const cards = k.cards(view).slice(0, 2);
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m21">`,
      `<defs>`,
      `<pattern id="m21-grid" width="24" height="24" patternUnits="userSpaceOnUse"><path d="M 24 0 L 0 0 0 24" fill="none" stroke="${c.grid}" stroke-opacity="0.08" stroke-width="1"/></pattern>`,
      k.hatchDef('m21-hatch', c.ink, 0.5, 6),
      `</defs>`,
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

    // 真实量程尺寸标注线 + 大数字（tspan 同基线紧排）
    const dimText = `图幅量程 0–${k.one(yCap)} 小时 · 折合 ${k.one(m.workdays)} 工作日`;
    const dimW = k.measure(dimText, 13);
    const midL = Math.max(lx + 16, W / 2 - dimW / 2 - 12);
    const midR = Math.min(rx - 16, W / 2 + dimW / 2 + 12);
    out.push(
      `<line x1="${lx}" y1="118" x2="${lx}" y2="132" stroke="${c.muted}" stroke-width="1.2"/>`,
      `<line x1="${lx}" y1="125" x2="${midL.toFixed(1)}" y2="125" stroke="${c.muted}" stroke-width="1"/>`,
      k.text(dimText, W / 2, 130, {size: 13, weight: 600, fill: c.muted, anchor: 'middle', width: span - 40}),
      `<line x1="${midR.toFixed(1)}" y1="125" x2="${rx}" y2="125" stroke="${c.muted}" stroke-width="1"/>`,
      `<line x1="${rx}" y1="118" x2="${rx}" y2="132" stroke="${c.muted}" stroke-width="1.2"/>`,
      k.numUnit(k.one(m.hours), '小时', lx - 2, 216, {
        size: 78, unitSize: 26, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -2, dx: 10,
      }),
      k.text(k.headline(view), lx, 256, {size: 21, weight: 700, fill: c.accent, width: span}),
    );

    // 立面剖面柱图（标清中间参考线数值、3 小时完整区间与未完结斜纹）
    const ex = lx, ey = 282, ew = span, eh = 272;
    const baseY = ey + 224, barMaxH = 148;
    out.push(
      `<rect x="${ex}" y="${ey}" width="${ew}" height="${eh}" fill="${c.band}" fill-opacity="0.45" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1.2"/>`,
      k.text(isDaily ? '立面剖面图 · 0–24 点每 3 小时（小时）' : `立面剖面图 · 近 ${m.days} 天每日工时（小时）`, ex + 14, ey + 26, {size: 13, weight: 600, fill: c.muted, width: 270}),
      k.text(`${isDaily ? pkItem.spanLabel : pkItem.label}最高 ${k.one(pkItem.value)} 小时`, ex + ew - 14, ey + 26, {size: 13, weight: 700, fill: c.accent, anchor: 'end', width: 205}),
      `<line x1="${ex + 16}" y1="${baseY}" x2="${ex + ew - 16}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${ex + 16}" y1="${baseY - barMaxH / 2}" x2="${ex + ew - 16}" y2="${baseY - barMaxH / 2}" stroke="${c.ink}" stroke-opacity="0.3" stroke-dasharray="4 4"/>`,
      k.text(`${k.one(yCap / 2)} h`, ex + ew - 18, baseY - barMaxH / 2 - 5, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
    );
    const step = (ew - 36) / Math.max(1, items.length);
    const bw = Math.min(42, step * 0.64);
    items.forEach((it, idx) => {
      const bx = ex + 18 + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      const stroke = hi ? c.accent : c.ink;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 16}" width="${bw.toFixed(1)}" height="16" fill="url(#m21-hatch)" stroke="${c.muted}" stroke-width="1" stroke-dasharray="3 2"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(8, (it.value / yCap) * barMaxH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m21-hatch)" stroke="${stroke}" stroke-width="1.8" stroke-dasharray="4 3"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${stroke}" fill-opacity="${hi ? 0.28 : 0.14}" stroke="${stroke}" stroke-width="1.8"/>`);
        }
        const vLbl = k.one(it.value) + (it.isPartial ? '*' : '');
        out.push(k.text(vLbl, (bx + bw / 2).toFixed(1), (by - 8).toFixed(1), {size: 12.5, weight: 700, fill: stroke, anchor: 'middle', mono: true}));
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), baseY + 24, {size: isDaily ? 11.5 : 13, weight: 700, fill: c.muted, anchor: 'middle', mono: isDaily}));
    });

    // 底部工程图签栏（三格）
    const ty = 580, th = 124;
    const c1 = lx + 194, c2 = lx + 346;
    out.push(
      `<rect x="${lx}" y="${ty}" width="${span}" height="${th}" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${c1}" y1="${ty}" x2="${c1}" y2="${ty + th}" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1"/>`,
      `<line x1="${c2}" y1="${ty}" x2="${c2}" y2="${ty + th}" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1"/>`,
      // 格 1：项目主人与私章
      k.text('项目主人', lx + 14, ty + 28, {size: 13, fill: c.muted}),
      k.text(view.owner.name || '匿名工程图', lx + 14, ty + 64, {size: 21, weight: 700, fill: c.ink, width: 120}),
      k.seal(view.owner, c1 - 48, ty + 40, 36, c.ink),
      k.text(k.has(view, 'streak') ? `连跑 ${m.streak} 天` : `共 ${m.days} 天`, lx + 14, ty + 104, {size: 13, fill: c.muted}),
    );
    cards.forEach((item, idx) => {
      const gx = idx === 0 ? c1 + 14 : c2 + 14;
      const gw = idx === 0 ? (c2 - c1 - 24) : (rx - c2 - 24);
      out.push(
        k.text(item.label, gx, ty + 28, {size: 13, fill: c.muted, width: gw}),
        k.text(item.value, gx, ty + 68, {size: 23, weight: 800, fill: idx === 0 ? c.accent : c.ink, width: gw, num: true}),
        k.text(item.sub, gx, ty + 104, {size: 12.5, fill: c.muted, width: gw}),
      );
    });

    // 图纸底边比例尺备注（左 316 + 留白 12 + 右 168 = 496，消除重叠）
    out.push(
      k.lines(k.subline(view), lx, 742, 19, {size: 13, fill: c.muted, width: 316, maxLines: 2}),
      k.text(cutTxt || `SCALE 1:1 · ${view.date_key.slice(0, 4)}`, rx, 756, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 168, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m21', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
