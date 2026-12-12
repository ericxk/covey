// m14 精品咖啡风味标：手冲咖啡豆包装标贴 + 三条克制风味进度条。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '烘焙陶红', backdrop: '#D9CBB8', shadow: '#BBA992', paper: '#FFFDF8', ink: '#2B2118', muted: '#5F4E3F', band: '#2B2118', band_ink: '#FFFDF8', accent: '#AD4621', tint: '#F7F1E7', track: '#EFE8DC', rule: '#D9CEBE'},
    {name: '浅焙森绿', backdrop: '#CFD7D0', shadow: '#B0BCB2', paper: '#FFFDF9', ink: '#1D2B24', muted: '#4A5D54', band: '#1D2B24', band_ink: '#FFFDF9', accent: '#1F6349', tint: '#EEF4F0', track: '#E3ECE6', rule: '#CDD8D1'},
  ];

  function buildMeters(view, k) {
    const m = view.metrics, list = [];
    if (view.no_interrupt) {
      list.push({k: '省心放手度', v: '全程没打扰', p: 98});
    } else if (k.has(view, 'ask_every')) {
      list.push({k: '省心放手度', v: `每 ${k.every(m.ask_every)} 轮问 1 次`, p: Math.min(96, Math.max(25, Math.round(m.ask_every * 3)))});
    }
    if (k.has(view, 'pass_rate')) {
      list.push({k: '一次跑通率', v: `${k.pct(m.pass_rate)} 顺利跑通`, p: Math.min(100, Math.max(15, Math.round(m.pass_rate * 100)))});
    }
    if (k.has(view, 'night_hours')) {
      const share = m.hours > 0 ? m.night_hours / m.hours : 0;
      list.push({k: '睡后自转度', v: `凌晨代跑 ${k.one(m.night_hours)} 小时`, p: Math.min(95, Math.max(20, Math.round(share * 140)))});
    }
    if (list.length < 3 && k.has(view, 'peak')) {
      list.push({k: '并行火力', v: `最多 ${m.peak} 个 AI 同跑`, p: Math.min(96, Math.max(22, Math.round((m.peak / 20) * 100)))});
    }
    if (list.length < 3 && k.has(view, 'streak')) {
      list.push({k: '连续不断更', v: `连跑第 ${m.streak} 天`, p: Math.min(95, Math.max(20, Math.round((m.streak / 30) * 100)))});
    }
    if (list.length < 3) {
      list.push({k: '活跃覆盖', v: `${m.active_days} / ${m.days} 天有产出`, p: Math.round((m.active_days / Math.max(1, m.days)) * 100)});
    }
    return list.slice(0, 3);
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const bx = 50, by = 34, bw = 500, bh = 752, lx = 86, rx = 514, span = rx - lx;
    const meters = buildMeters(view, k);
    const cards = k.cards(view).slice(0, 3);
    const roast = k.has(view, 'night_hours') && m.night_hours >= 10 ? '深焙 · 睡后还在跑'
      : (view.no_interrupt || (k.has(view, 'ask_every') && m.ask_every >= 15)) ? '中浅焙 · 省心放手' : '中焙 · 稳定出活';

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m14">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${bx + 6}" y="${by + 10}" width="${bw}" height="${bh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" fill="${c.paper}"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="12" fill="${c.accent}"/>`,
      // 顶栏
      k.text('COVEY 烘焙风味标', lx, by + 56, {size: 17.5, weight: 700, fill: c.ink, track: 1.5}),
      k.badge(view.label, rx, by + 34, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 225, num: true}).svg,
      `<line x1="${lx}" y1="${by + 82}" x2="${rx}" y2="${by + 82}" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    // 产地与大数字区
    out.push(
      k.seal(view.owner, lx, by + 98, 36, c.ink),
      k.text(view.owner.name || '专属拼配', lx + 46, by + 124, {size: 25, weight: 700, fill: c.ink, family: k.SERIF, width: 175}),
      k.badge(roast, rx, by + 102, {h: 26, px: 11, size: 12.5, weight: 700, fg: c.accent, stroke: c.accent, strokeWidth: 1.5, rx: 13, align: 'right', maxW: 185}).svg,
    );
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 74, 260);
    out.push(
      k.text(hStr, lx - 2, by + 212, {size: hSize, weight: 800, fill: c.ink, width: 260, track: -2, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), by + 210, {size: 25, weight: 700, fill: c.ink}),
      k.text(`稳稳省出 ${k.one(m.workdays)} 个工作日`, lx, by + 246, {size: 19, weight: 700, fill: c.accent, width: span}),
      `<line x1="${lx}" y1="${by + 266}" x2="${rx}" y2="${by + 266}" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 风味笔记卡
    out.push(
      `<rect x="${lx}" y="${by + 286}" width="${span}" height="82" fill="${c.tint}"/>`,
      k.text(`风味笔记 · ${k.headline(view)}`, lx + 16, by + 314, {size: 14.5, weight: 700, fill: c.ink, width: span - 32}),
      k.lines(k.subline(view), lx + 16, by + 340, 20, {size: 13.5, fill: c.muted, width: span - 32, maxLines: 2}),
    );

    // 三条风味进度条
    meters.forEach((mt, idx) => {
      const my = by + 408 + idx * 54;
      out.push(
        k.text(mt.k, lx, my, {size: 13.5, fill: c.muted, width: 150}),
        k.text(mt.v, rx, my, {size: 13.5, weight: 700, fill: c.ink, anchor: 'end', width: 250, num: true}),
        `<rect x="${lx}" y="${my + 10}" width="${span}" height="10" fill="${c.track}"/>`,
        `<rect x="${lx}" y="${my + 10}" width="${(span * mt.p / 100).toFixed(1)}" height="10" fill="${c.ink}"/>`,
      );
    });

    // 底部规格三栏
    out.push(`<line x1="${lx}" y1="${by + 586}" x2="${rx}" y2="${by + 586}" stroke="${c.rule}" stroke-width="1.5"/>`);
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, by + 614, {size: 12, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, by + 642, {size: 19, weight: 700, fill: c.ink, width: colW - 8, num: true}),
      );
    });

    // 标贴底边
    out.push(
      `<line x1="${lx}" y1="${by + 686}" x2="${rx}" y2="${by + 686}" stroke="${c.ink}" stroke-width="2"/>`,
      k.text(`BATCH ${view.date_key}`, lx, by + 716, {size: 11.5, weight: 700, fill: c.muted, mono: true}),
      k.text(view.footnote || `NET ${k.one(m.workdays)} WORKDAYS`, rx, by + 716, {size: 11.5, weight: 700, fill: c.muted, anchor: 'end', width: 210, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m14', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
