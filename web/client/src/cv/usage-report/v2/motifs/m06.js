// m06 极简 24 小时时钟环：深石墨建筑感底 + 24 小时辐射时钟环（夜班暖橙 / 日间薄荷青）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '深石墨青橙', paper: '#14171B', ink: '#F4F2EC', muted: '#9CA6B2', band: '#1B2026', band_ink: '#F4F2EC', day: '#38C6A8', night: '#F08C4B', rule: '#2A3038'},
    {name: '午夜靛青金', paper: '#111826', ink: '#F2EFE6', muted: '#98A6BA', band: '#192336', band_ink: '#F2EFE6', day: '#52C4D4', night: '#E8B24B', rule: '#26334A'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 300, cy = 330, innerR = 98, maxLen = 64;
    const hourly = view.series.hourly || new Array(24).fill(0);
    const maxV = Math.max(...hourly, 0.001);
    const cards = k.cards(view).slice(0, 3);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m06">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
    ];

    // 顶栏
    out.push(k.seal(view.owner, 40, 34, 38, c.day));
    const nameStr = view.owner.name || 'Covey 战报';
    const subTag = k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : (view.period === 'daily' ? '24 小时干活时钟' : `近 ${m.days} 天分时密度`);
    out.push(
      k.text(nameStr, 90, 54, {size: 22, weight: 700, fill: c.ink, width: 220}),
      k.text(subTag, 90, 74, {size: 12.5, fill: c.muted, width: 220}),
      k.badge(view.label, 560, 36, {h: 32, px: 14, size: 14, weight: 700, bg: c.paper, fg: c.day, stroke: c.day, strokeWidth: 1.5, rx: 16, align: 'right', maxW: 240, num: true}).svg,
    );

    // 中心 24 小时辐射时钟环
    out.push(
      `<circle cx="${cx}" cy="${cy}" r="${innerR - 10}" fill="${c.band}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${innerR + maxLen}" fill="none" stroke="${c.rule}" stroke-width="1" stroke-dasharray="3 5"/>`,
    );
    hourly.forEach((val, hr) => {
      const ang = (-90 + hr * 15) * Math.PI / 180;
      const len = val > 0 ? 12 + (val / maxV) * maxLen : 6;
      const x1 = cx + innerR * Math.cos(ang), y1 = cy + innerR * Math.sin(ang);
      const x2 = cx + (innerR + len) * Math.cos(ang), y2 = cy + (innerR + len) * Math.sin(ang);
      const stroke = hr < 7 ? c.night : c.day;
      out.push(`<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${stroke}" stroke-width="10" stroke-linecap="round" stroke-opacity="${val > 0 ? 1 : 0.25}"/>`);
    });
    // 四个方位刻度
    [[cx, cy - innerR - maxLen - 18, '00:00'], [cx + innerR + maxLen + 32, cy + 4, '06:00'], [cx, cy + innerR + maxLen + 24, '12:00'], [cx - innerR - maxLen - 32, cy + 4, '18:00']].forEach(([tx, ty, lbl]) => {
      out.push(k.text(lbl, tx, ty, {size: 12, weight: 700, fill: c.muted, anchor: 'middle', mono: true}));
    });
    // 盘心大数字
    out.push(
      k.text(view.period === 'daily' ? '全天 AI 干活' : `近 ${m.days} 天累计`, cx, cy - 26, {size: 12.5, weight: 600, fill: c.muted, anchor: 'middle'}),
      k.text(k.one(m.hours), cx, cy + 20, {size: 48, weight: 800, fill: c.ink, anchor: 'middle', width: 156, track: -2, num: true}),
      k.text(`小时 · 约 ${k.one(m.workdays)} 天`, cx, cy + 45, {size: 13, weight: 700, fill: c.day, anchor: 'middle', width: 156, num: true}),
    );

    // 昼夜图例
    const dayH = Math.max(0, m.hours - m.night_hours);
    const legY = 556;
    if (k.has(view, 'night_hours')) {
      out.push(
        `<circle cx="118" cy="${legY - 4}" r="4.5" fill="${c.night}"/>`,
        k.text(`凌晨 00–07 点（${k.one(m.night_hours)} 小时）`, 130, legY, {size: 12.5, fill: c.muted, width: 185}),
        `<circle cx="332" cy="${legY - 4}" r="4.5" fill="${c.day}"/>`,
        k.text(`日间 07–24 点（${k.one(dayH)} 小时）`, 344, legY, {size: 12.5, fill: c.muted, width: 185}),
      );
    } else {
      out.push(k.text(k.headline(view), W / 2, legY, {size: 15, weight: 700, fill: c.ink, anchor: 'middle', width: 520}));
    }

    // 三栏指标
    out.push(`<line x1="40" y1="582" x2="560" y2="582" stroke="${c.rule}" stroke-width="1.2"/>`);
    const accents = [c.night, c.ink, c.day];
    const colW = 520 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const mx = 40 + idx * colW;
      out.push(
        k.text(item.label, mx, 616, {size: 12.5, fill: c.muted, width: colW - 12}),
        k.text(item.value, mx, 654, {size: 29, weight: 800, fill: accents[idx % 3], width: colW - 12, num: true}),
        k.text(item.sub, mx, 678, {size: 12, fill: c.muted, width: colW - 12}),
      );
    });
    out.push(`<line x1="40" y1="704" x2="560" y2="704" stroke="${c.rule}" stroke-width="1.2"/>`);

    // 底部金句与备注
    out.push(
      k.lines(k.subline(view), 40, 744, 24, {size: 15, weight: 600, fill: c.ink, width: 410, maxLines: 2}),
      k.text(view.footnote || 'Covey', 560, 756, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 120, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m06', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
