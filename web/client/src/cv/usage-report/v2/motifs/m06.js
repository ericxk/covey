// m06 极简 24 小时时钟环：深石墨底 + 24 根辐射时针（橙色严格统一指凌晨 0–7 点）+ 最忙钟点引线标数 + 明确周版同钟点相加口径。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '深石墨青橙', paper: '#14171B', ink: '#F4F2EC', muted: '#9CA6B2', band: '#1B2026', band_ink: '#F4F2EC', day: '#38C6A8', night: '#F08C4B', rule: '#2A3038'},
    {name: '午夜靛青金', paper: '#111826', ink: '#F2EFE6', muted: '#98A6BA', band: '#192336', band_ink: '#F2EFE6', day: '#52C4D4', night: '#E8B24B', rule: '#26334A'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 300, cy = 342, innerR = 96, maxLen = 78;
    const hourly = view.series.hourly || new Array(24).fill(0);
    const maxV = Math.max(...hourly, 0.001);
    const cap = k.niceCeil(maxV, 1);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hasNight = k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0;
    const nightH = hasNight ? Number(m.night_hours || 0) : 0;
    const dayH = Math.max(0, Number(m.hours || 0) - nightH);
    const nightRatio = m.hours > 0 ? nightH / Number(m.hours) : 0;

    // 找出最忙单个钟点与实测工时
    let pkHr = 0;
    hourly.forEach((v, i) => { if (Number(v || 0) > Number(hourly[pkHr] || -1)) pkHr = i; });
    const pkVal = Number(hourly[pkHr] || 0);
    const pkIsNight = pkHr < 7;
    const pkSpan = `${k.pad2(pkHr)}–${k.pad2(pkHr + 1)} 点`;

    // v2.2 夜间作息字段（最晚收工 / 睡后交付 / 活跃话题，缺失回退 v2.1）
    const lastWord = k.has(view, 'last_word_at') && typeof m.last_word_at === 'string' && m.last_word_at.trim() ? m.last_word_at.trim() : '';
    const sleep = k.has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0 ? m.sleep : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m06">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
    ];

    // 顶栏（匿名时绝不印人名）
    out.push(k.seal(view.owner, 40, 32, 38, c.day));
    const nameStr = !hidden && view.owner.name ? view.owner.name : 'Covey 昼夜时钟';
    const subTag = isDaily
      ? '当日 24 小时逐时累计工时'
      : `近 ${m.days} 天相同钟点相加${view.partial ? '（含今日未完结）' : ''}`;
    out.push(
      k.text(nameStr, 90, 52, {size: 22, weight: 800, fill: c.ink, width: 220}),
      k.text(subTag, 90, 75, {size: 13.5, weight: 600, fill: c.muted, width: 260}),
      k.badge(view.label, 560, 34, {h: 32, px: 14, size: 14, weight: 700, bg: c.paper, fg: c.day, stroke: c.day, strokeWidth: 1.5, rx: 16, align: 'right', maxW: 215, num: true}).svg,
    );

    // 顶部最忙钟点直读条（一眼给出单小时峰点与颜色归属：凌晨橙、日间青）
    const pkColor = pkIsNight ? c.night : c.day;
    const pkHeadline = pkVal > 0
      ? `最忙钟点 ${pkSpan} · ${isDaily ? '单小时' : `${m.days} 天同钟点累计`} ${k.one(pkVal)} 小时`
      : '本期暂无分时峰值';
    out.push(
      `<line x1="40" y1="98" x2="560" y2="98" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<circle cx="48" cy="122" r="5" fill="${pkColor}"/>`,
      k.text(pkHeadline, 62, 128, {size: 16.5, weight: 800, fill: pkColor, width: 498, num: true}),
    );

    // 中心 24 小时辐射时钟环 + 两圈细参考线（半量程与满量程刻度）
    const midR = innerR + maxLen * 0.5;
    const outerR = innerR + maxLen;
    // 挑选四处对角夹角中最空闲的方位放置参考线刻度字，绝不撞高柱
    const diagSlots = [
      {deg: -45, hrs: [2, 3, 4], anc: 'start', dx: 6, dy: -4},
      {deg: 45, hrs: [8, 9, 10], anc: 'start', dx: 6, dy: 8},
      {deg: 135, hrs: [14, 15, 16], anc: 'end', dx: -6, dy: 8},
      {deg: -135, hrs: [20, 21, 22], anc: 'end', dx: -6, dy: -4},
    ];
    let bestDiag = diagSlots[1];
    let bestLoad = Infinity;
    diagSlots.forEach(s => {
      const load = s.hrs.reduce((acc, h) => acc + Number(hourly[h] || 0), 0);
      if (load < bestLoad) { bestLoad = load; bestDiag = s; }
    });
    const dRad = bestDiag.deg * Math.PI / 180;
    const outLblX = cx + (outerR + 8) * Math.cos(dRad) + bestDiag.dx;
    const outLblY = cy + (outerR + 8) * Math.sin(dRad) + bestDiag.dy;
    const midLblX = cx + (midR + 4) * Math.cos(dRad) + bestDiag.dx * 0.5;
    const midLblY = cy + (midR + 4) * Math.sin(dRad) + bestDiag.dy * 0.5;

    out.push(
      `<circle cx="${cx}" cy="${cy}" r="${innerR - 8}" fill="${c.band}" stroke="${c.rule}" stroke-width="1.6"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${midR.toFixed(1)}" fill="none" stroke="${c.rule}" stroke-width="1" stroke-dasharray="2 4"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${outerR}" fill="none" stroke="${c.rule}" stroke-width="1.2" stroke-dasharray="4 4"/>`,
      k.text(`${k.one(cap)} h`, outLblX.toFixed(1), outLblY.toFixed(1), {size: 11.5, weight: 700, fill: c.muted, anchor: bestDiag.anc, mono: true, halo: c.paper, haloWidth: 3}),
      k.text(`${k.one(cap / 2)} h`, midLblX.toFixed(1), midLblY.toFixed(1), {size: 11, weight: 600, fill: c.muted, opacity: 0.85, anchor: bestDiag.anc, mono: true, halo: c.paper, haloWidth: 3}),
    );

    // 凌晨 00–07 点扇区底弧提示，让昼夜分界更直觉
    const nightArcEnd = (-90 + 7 * 15) * Math.PI / 180;
    const nx1 = cx + (innerR - 4) * Math.cos(-Math.PI / 2), ny1 = cy + (innerR - 4) * Math.sin(-Math.PI / 2);
    const nx2 = cx + (innerR - 4) * Math.cos(nightArcEnd), ny2 = cy + (innerR - 4) * Math.sin(nightArcEnd);
    out.push(`<path d="M ${nx1.toFixed(1)} ${ny1.toFixed(1)} A ${innerR - 4} ${innerR - 4} 0 0 1 ${nx2.toFixed(1)} ${ny2.toFixed(1)}" fill="none" stroke="${c.night}" stroke-width="3" stroke-opacity="0.75"/>`);

    hourly.forEach((rawVal, hr) => {
      const val = Number(rawVal || 0);
      const ang = (-90 + hr * 15) * Math.PI / 180;
      const isFuture = Boolean(isDaily && view.partial && hr >= Math.ceil(cut) && cut < 24);
      const isPeak = hr === pkHr && val > 0;
      const len = isFuture ? 10 : (val > 0 ? 10 + (val / cap) * (maxLen - 10) : 5);
      const x1 = cx + innerR * Math.cos(ang), y1 = cy + innerR * Math.sin(ang);
      const x2 = cx + (innerR + len) * Math.cos(ang), y2 = cy + (innerR + len) * Math.sin(ang);
      const stroke = isFuture ? c.muted : (hr < 7 ? c.night : c.day);
      const dash = isFuture ? ' stroke-dasharray="2 3"' : '';
      const op = isFuture ? 0.32 : (val > 0 ? (isPeak ? 1 : 0.86) : 0.22);
      out.push(`<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${stroke}" stroke-width="${isPeak ? 12 : 9.5}" stroke-linecap="round" stroke-opacity="${op}"${dash}/>`);
      if (isPeak) {
        const dotR = innerR + len + 7;
        const dx = cx + dotR * Math.cos(ang), dy = cy + dotR * Math.sin(ang);
        out.push(`<circle cx="${dx.toFixed(1)}" cy="${dy.toFixed(1)}" r="4.5" fill="${c.ink}" stroke="${stroke}" stroke-width="2.5"/>`);
      }
    });

    // 四个方位刻度（避开外圈圆点）
    [
      [cx, cy - outerR - 18, '00:00'],
      [cx + outerR + 36, cy + 5, '06:00'],
      [cx, cy + outerR + 26, '12:00'],
      [cx - outerR - 36, cy + 5, '18:00'],
    ].forEach(([tx, ty, lbl]) => {
      out.push(k.text(lbl, tx, ty, {size: 13.5, weight: 700, fill: c.muted, anchor: 'middle', mono: true}));
    });

    // 盘心大数字：只写累计小时 + 清晰凌晨占比（不再写省略口径的“约 X 天”）
    out.push(
      k.text(isDaily ? '当日累计' : `近 ${m.days} 天累计`, cx, cy - 34, {size: 14, weight: 700, fill: c.muted, anchor: 'middle'}),
      k.text(k.one(m.hours), cx, cy + 16, {size: 46, weight: 900, fill: c.ink, anchor: 'middle', width: 152, track: -2, num: true}),
      k.text('小时', cx, cy + 40, {size: 14.5, weight: 700, fill: c.muted, anchor: 'middle'}),
      hasNight
        ? k.text(`凌晨占 ${k.pct(nightRatio)}`, cx, cy + 62, {size: 13.5, weight: 800, fill: c.night, anchor: 'middle', width: 148, num: true})
        : k.text(m.done > 0 ? `做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`, cx, cy + 62, {size: 13.5, weight: 700, fill: c.day, anchor: 'middle', width: 148, num: true}),
    );

    // 昼夜分界图例与精准核对行（橙色永远只给凌晨，薄荷青永远只给日间）
    const legY = 576;
    out.push(
      `<line x1="40" y1="${legY - 22}" x2="560" y2="${legY - 22}" stroke="${c.rule}" stroke-width="1.4"/>`,
      `<circle cx="48" cy="${legY + 8}" r="5.5" fill="${c.night}"/>`,
      k.text('凌晨 00–07 点', 62, legY + 13, {size: 15, weight: 700, fill: c.night, width: 175}),
      k.text(hasNight ? `${k.one(nightH)} 小时` : '暂无凌晨工时', 40, legY + 54, {size: 32, weight: 900, fill: hasNight ? c.night : c.muted, width: 245, num: true}),
      k.text(hasNight ? (isDaily ? `占全天 ${k.pct(nightRatio)}` : `${m.night_days} 晚在跑 · 占 ${k.pct(nightRatio)}`) : '全部落在日间时段', 40, legY + 80, {size: 14, weight: 600, fill: c.muted, width: 245}),

      `<line x1="300" y1="${legY - 6}" x2="300" y2="${legY + 90}" stroke="${c.rule}" stroke-width="1.4"/>`,
      `<circle cx="324" cy="${legY + 8}" r="5.5" fill="${c.day}"/>`,
      k.text('日间 07–24 点', 338, legY + 13, {size: 15, weight: 700, fill: c.day, width: 175}),
      k.text(`${k.one(dayH)} 小时`, 316, legY + 54, {size: 32, weight: 900, fill: c.day, width: 244, num: true}),
      k.text(`占本期 ${k.pct(dayH / Math.max(0.01, Number(m.hours || 0)))}`, 316, legY + 80, {size: 14, weight: 600, fill: c.muted, width: 244}),
    );

    // 底部作息附记（优先接 v2.2 最晚收工 / 睡后交付 / 活跃话题，颜色克制不用错色）
    const roundTxt = m.done > 0 ? `累计做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    let footLine = '';
    if (sleep) {
      footLine = `睡后交付 ${sleep.from}–${sleep.to} · AI 跑完 ${k.one(sleep.ai_hours)} 小时`;
    } else if (lastWord) {
      footLine = `最晚收工 ${lastWord} · ${roundTxt}`;
    } else if (topicsActive > 0) {
      footLine = `活跃 ${k.comma(topicsActive)} 个话题 · ${roundTxt}`;
    } else {
      footLine = `${roundTxt} · 折合 ${k.one(m.workdays)} 个工作日`;
    }
    out.push(
      `<line x1="40" y1="686" x2="560" y2="686" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.text(footLine, 40, 728, {size: 17.5, weight: 700, fill: c.ink, width: 520, num: true}),
      k.text(isDaily ? '24 小时单日逐时实测' : `近 ${m.days} 天同钟点累计 · 最忙 ${pkSpan}`, 40, 766, {size: 14, weight: 600, fill: c.muted, width: 330}),
      k.text(cutTxt || `${view.date_key} 收版`, 560, 766, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 185, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m06', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
