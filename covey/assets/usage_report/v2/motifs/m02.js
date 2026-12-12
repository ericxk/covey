// m02 复古工作台小票：热敏锯齿小票 + 点线清单 + 个人种子条形码。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '热敏暖纸', backdrop: '#DFD7C8', shadow: '#C2B7A4', paper: '#FCFBF6', ink: '#1E1D1B', muted: '#57524A', rule: '#8B8477', dot: '#B4AC9E', band: '#1E1D1B', band_ink: '#FCFBF6'},
    {name: '淡绿票纸', backdrop: '#CED7D0', shadow: '#B1BDB4', paper: '#F6FBF7', ink: '#18261E', muted: '#45594D', rule: '#7D9587', dot: '#A4B8AC', band: '#18261E', band_ink: '#F6FBF7'},
  ];

  function zigzag(x, y, w, h, teeth, flip) {
    const step = w / teeth;
    const pts = [flip ? `${x},${y}` : `${x},${y + h}`];
    for (let i = 0; i < teeth; i += 1) {
      pts.push(`${(x + i * step + step / 2).toFixed(1)},${flip ? y + h : y}`);
      pts.push(`${(x + (i + 1) * step).toFixed(1)},${flip ? y : y + h}`);
    }
    return pts.join(' ');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 62, pw = 476, lx = 96, rx = 504, span = rx - lx;
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m02">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 票身硬投影与热敏纸主体
      `<rect x="${px + 8}" y="44" width="${pw}" height="744" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<polygon points="${zigzag(px, 26, pw, 12, 34, false)}" fill="${c.paper}"/>`,
      `<rect x="${px}" y="38" width="${pw}" height="744" fill="${c.paper}"/>`,
      `<polygon points="${zigzag(px, 782, pw, 12, 34, true)}" fill="${c.paper}"/>`,
    ];

    // 抬头
    out.push(k.text('COVEY 个人工作小票', W / 2, 78, {size: 22, weight: 700, fill: c.ink, anchor: 'middle', track: 2}));
    const badge = k.badge(view.label, W / 2, 92, {h: 28, px: 14, size: 13, weight: 700, bg: c.band, fg: c.band_ink, align: 'center', maxW: 360, num: true});
    out.push(badge.svg);
    out.push(`<line x1="${lx}" y1="134" x2="${rx}" y2="134" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`);

    // 持票人与连跑信息
    out.push(k.seal(view.owner, lx, 145, 32, c.ink));
    const holder = view.owner.name ? `持票人：${view.owner.name}` : '匿名个人小票';
    out.push(k.text(holder, lx + 42, 167, {size: 16, weight: 700, fill: c.ink, width: 220}));
    const rightMeta = k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : (view.footnote || `共 ${m.days} 天`);
    out.push(k.text(rightMeta, rx, 166, {size: 13, weight: 600, fill: c.muted, anchor: 'end', width: 150, mono: !view.footnote}));
    out.push(`<line x1="${lx}" y1="188" x2="${rx}" y2="188" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`);

    // 点线清单明细
    const rows = [{label: 'AI 累计干活时长', value: `${k.one(m.hours)} 小时`}, ...k.facts(view).slice(0, 5)];
    const rowGap = rows.length >= 6 ? 33 : 37;
    rows.forEach((r, idx) => {
      const ry = 220 + idx * rowGap;
      const valStr = r.value;
      const lw = k.measure(r.label, 14.5);
      const vw = k.measure(valStr, k.fit(valStr, 15.5, 210));
      const d1 = lx + Math.min(180, lw) + 10;
      const d2 = rx - Math.min(210, vw) - 10;
      out.push(k.text(r.label, lx, ry, {size: 14.5, weight: 500, fill: c.ink, width: 185}));
      if (d2 > d1 + 12) {
        out.push(`<line x1="${d1.toFixed(1)}" y1="${ry - 3}" x2="${d2.toFixed(1)}" y2="${ry - 3}" stroke="${c.dot}" stroke-width="1.5" stroke-dasharray="2 5"/>`);
      }
      out.push(k.text(valStr, rx, ry, {size: 15.5, weight: 700, fill: c.ink, anchor: 'end', width: 215, num: true}));
    });
    const listEnd = 220 + rows.length * rowGap - 6;
    out.push(`<line x1="${lx}" y1="${listEnd}" x2="${rx}" y2="${listEnd}" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`);

    // 合计折算大数字
    const totY = listEnd + 46;
    out.push(
      k.text('合计折算', lx, totY - 12, {size: 15, weight: 700, fill: c.ink}),
      k.text('按每天 8 小时算', lx, totY + 10, {size: 12, fill: c.muted}),
      k.text(`${k.one(m.workdays)} 个工作日`, rx, totY + 6, {size: 32, weight: 800, fill: c.ink, anchor: 'end', width: 250, num: true}),
      `<line x1="${lx}" y1="${totY + 24}" x2="${rx}" y2="${totY + 24}" stroke="${c.ink}" stroke-width="2.2"/>`,
    );

    // 迷你出活节奏条
    const chY = totY + 46;
    const chLbl = view.period === 'daily' ? '全天 24 小时出活曲线' : `近 ${m.days} 天每日出活柱`;
    const spanTxt = k.activeSpan(view);
    out.push(
      k.text(chLbl, lx, chY, {size: 12, fill: c.muted, width: 250}),
      k.text(`${spanTxt.from} - ${spanTxt.to}`, rx, chY, {size: 11.5, fill: c.muted, anchor: 'end', width: 150, mono: true}),
    );
    const barY = chY + 10, barH = 38;
    if (view.period === 'daily') {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001), bw = 12, step = (span - bw) / 23;
      hourly.forEach((v, i) => {
        const bh = v > 0 ? Math.max(3, (v / top) * barH) : 2;
        const op = v >= top * 0.65 ? 1 : v > 0 ? 0.52 : 0.16;
        out.push(`<rect x="${(lx + i * step).toFixed(1)}" y="${(barY + barH - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${c.ink}" fill-opacity="${op}"/>`);
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const step = span / Math.max(1, days.length), bw = Math.min(40, step * 0.65);
      const pk = k.peakInfo(view).index;
      days.forEach((d, i) => {
        const bh = d.hours > 0 ? Math.max(4, (d.hours / top) * barH) : 2;
        const bx = lx + i * step + (step - bw) / 2;
        out.push(`<rect x="${bx.toFixed(1)}" y="${(barY + barH - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${c.ink}" fill-opacity="${i === pk ? 1 : 0.48}"/>`);
      });
    }
    const qRuleY = barY + barH + 14;
    out.push(`<line x1="${lx}" y1="${qRuleY}" x2="${rx}" y2="${qRuleY}" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`);

    // 底部金句与条形码
    const quote = `“${k.headline(view)}”`;
    out.push(k.text(quote, W / 2, qRuleY + 34, {size: 16, weight: 700, fill: c.ink, anchor: 'middle', width: span}));
    out.push(k.lines(k.subline(view), W / 2, qRuleY + 58, 20, {size: 13, fill: c.muted, anchor: 'middle', width: span, maxLines: 1}));

    const bcY = 690;
    const seedKey = `${view.owner.seed}-${view.date_key}-${view.period}`;
    out.push(k.barcode(seedKey, lx, bcY, span, 44, c.ink));
    const serial = `COVEY-${String(view.date_key || '').replace(/-/g, '')}-${String(view.owner.seed || '0000').slice(0, 4).toUpperCase()}-${k.one(m.hours)}H`;
    out.push(k.text(view.footnote ? `${serial} · ${view.footnote}` : serial, W / 2, bcY + 62, {size: 11.5, fill: c.muted, anchor: 'middle', width: span, mono: true, track: 1}));
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m02', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
