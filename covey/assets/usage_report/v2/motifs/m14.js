// m14 精品咖啡风味标：手冲咖啡豆包装标贴 + 真实同量纲百分比进度条（移除夸大假比例）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '烘焙陶红', backdrop: '#D9CBB8', shadow: '#BBA992', paper: '#FFFDF8', ink: '#2B2118', muted: '#5F4E3F', band: '#2B2118', band_ink: '#FFFDF8', accent: '#AD4621', tint: '#F7F1E7', track: '#EFE8DC', rule: '#D9CEBE'},
    {name: '浅焙森绿', backdrop: '#CFD7D0', shadow: '#B0BCB2', paper: '#FFFDF9', ink: '#1D2B24', muted: '#4A5D54', band: '#1D2B24', band_ink: '#FFFDF9', accent: '#1F6349', tint: '#EEF4F0', track: '#E3ECE6', rule: '#CDD8D1'},
  ];

  // 所有进度条均严格按真实 0–100% 分子 ÷ 分母绘制，不再乘系数放大或混拼不同量纲。
  function buildMeters(view, k) {
    const m = view.metrics, list = [];
    if (k.has(view, 'pass_rate') && m.settled > 0) {
      const ratio = Math.max(0, Math.min(1, Number(m.pass_rate || 0)));
      list.push({
        k: '一次跑通占比',
        v: `${k.pct(ratio)}（${k.comma(m.done)} / ${k.comma(m.settled)} 轮）`,
        p: ratio * 100,
      });
    }
    if (k.has(view, 'night_hours') && m.hours > 0) {
      const ratio = Math.max(0, Math.min(1, m.night_hours / m.hours));
      list.push({
        k: '凌晨 0–7 点占比',
        v: `${k.pct(ratio)}（${k.one(m.night_hours)} / ${k.one(m.hours)} 小时）`,
        p: ratio * 100,
      });
    }
    if (k.has(view, 'top_tool') && m.top_tool && m.top_tool.share > 0) {
      const ratio = Math.max(0, Math.min(1, Number(m.top_tool.share || 0)));
      list.push({
        k: `主力工具 · ${m.top_tool.name}`,
        v: `占全期 ${k.pct(ratio)}`,
        p: ratio * 100,
      });
    }
    if (list.length < 3) {
      const ratio = Math.max(0, Math.min(1, m.active_days / Math.max(1, m.days)));
      list.push({
        k: '活跃天数占比',
        v: `${k.pct(ratio)}（${m.active_days} / ${m.days} 天）`,
        p: ratio * 100,
      });
    }
    return list.slice(0, 3);
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const bx = 50, by = 34, bw = 500, bh = 752, lx = 86, rx = 514, span = rx - lx;
    const meters = buildMeters(view, k);
    const cards = k.cards(view).slice(0, 3);
    const roast = k.has(view, 'night_hours') && m.night_hours >= 10 ? '深焙 · 凌晨在跑'
      : (view.no_interrupt || (k.has(view, 'ask_every') && m.ask_every >= 15)) ? '中浅焙 · 少打扰' : '中焙 · 稳定出活';
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m14">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${bx + 6}" y="${by + 10}" width="${bw}" height="${bh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" fill="${c.paper}"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="12" fill="${c.accent}"/>`,
      // 顶栏
      k.text('COVEY 烘焙风味标', lx, by + 56, {size: 18, weight: 700, fill: c.ink, track: 1.5}),
      k.badge(view.label, rx, by + 34, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 225, num: true}).svg,
      `<line x1="${lx}" y1="${by + 82}" x2="${rx}" y2="${by + 82}" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    // 产地与大数字区（tspan 同基线紧排）
    out.push(
      k.seal(view.owner, lx, by + 98, 36, c.ink),
      k.text(view.owner.name || '专属拼配', lx + 46, by + 124, {size: 25, weight: 700, fill: c.ink, family: k.SERIF, width: 175}),
      k.badge(roast, rx, by + 102, {h: 28, px: 12, size: 13, weight: 700, fg: c.accent, stroke: c.accent, strokeWidth: 1.5, rx: 14, align: 'right', maxW: 185}).svg,
    );
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx - 2, by + 212, {
        size: 76, unitSize: 26, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -2, dx: 10,
      }),
      k.text(`约等于 ${k.one(m.workdays)} 个工作日`, lx, by + 248, {size: 19, weight: 700, fill: c.accent, width: span}),
      `<line x1="${lx}" y1="${by + 268}" x2="${rx}" y2="${by + 268}" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 风味笔记卡
    out.push(
      `<rect x="${lx}" y="${by + 286}" width="${span}" height="86" fill="${c.tint}"/>`,
      k.text(`风味笔记 · ${k.headline(view)}`, lx + 16, by + 314, {size: 15.5, weight: 700, fill: c.ink, width: span - 32}),
      k.lines(k.subline(view), lx + 16, by + 340, 21, {size: 14, fill: c.muted, width: span - 32, maxLines: 2}),
    );

    // 真实百分比进度条（0% 到 100% 实测比例）
    meters.forEach((mt, idx) => {
      const my = by + 408 + idx * 56;
      const barW = Math.max(0, Math.min(span, (span * mt.p) / 100));
      out.push(
        k.text(mt.k, lx, my, {size: 14, weight: 600, fill: c.muted, width: 175}),
        k.text(mt.v, rx, my, {size: 14, weight: 700, fill: c.ink, anchor: 'end', width: 245, num: true}),
        `<rect x="${lx}" y="${my + 10}" width="${span}" height="10" fill="${c.track}"/>`,
        barW > 0 ? `<rect x="${lx}" y="${my + 10}" width="${barW.toFixed(1)}" height="10" fill="${idx === 1 ? c.accent : c.ink}"/>` : '',
      );
    });

    // 底部规格三栏
    out.push(`<line x1="${lx}" y1="${by + 586}" x2="${rx}" y2="${by + 586}" stroke="${c.rule}" stroke-width="1.5"/>`);
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, by + 616, {size: 13.5, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, by + 648, {size: 20, weight: 700, fill: c.ink, width: colW - 8, num: true}),
      );
    });

    // 标贴底边
    out.push(
      `<line x1="${lx}" y1="${by + 686}" x2="${rx}" y2="${by + 686}" stroke="${c.ink}" stroke-width="2"/>`,
      k.text(`BATCH ${view.date_key}`, lx, by + 716, {size: 13, weight: 700, fill: c.muted, mono: true}),
      k.text(cutTxt || `NET ${k.one(m.workdays)} WORKDAYS`, rx, by + 716, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 210, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m14', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
