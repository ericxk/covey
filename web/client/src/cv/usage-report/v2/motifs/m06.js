// m06 极简 24 小时时钟环：深石墨底 + 24 根辐射时针（橙色严格统一指凌晨 0–7 点）+ 最忙钟点引线标数 + 明确周版同钟点相加口径。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '深石墨青橙', paper: '#14171B', ink: '#F4F2EC', muted: '#9CA6B2', band: '#1B2026', band_ink: '#F4F2EC', day: '#38C6A8', night: '#F08C4B', rule: '#2A3038'},
    {name: '午夜靛青金', paper: '#111826', ink: '#F2EFE6', muted: '#98A6BA', band: '#192336', band_ink: '#F2EFE6', day: '#52C4D4', night: '#E8B24B', rule: '#26334A'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 300, cy = 340, innerR = 96, maxLen = 74;
    const hourly = view.series.hourly || new Array(24).fill(0);
    const maxV = Math.max(...hourly, 0.001);
    const cap = k.niceCeil(maxV, 1);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    // 凌晨 0–7 点工时：必须与盘面 00–06 点橙色时针保持严格一致（即使后端因不满 2 小时放进 hidden，也不能说“暂无凌晨工时”）
    const hourlyNight = hourly.slice(0, 7).reduce((acc, v) => acc + Math.max(0, Number(v || 0)), 0);
    const totalH = Math.max(0, Number(m.hours || 0));
    const nightH = k.has(view, 'night_hours')
      ? Math.max(0, Number(m.night_hours || 0))
      : (hourlyNight > 0 ? hourlyNight : Math.max(0, Number(m.night_hours || 0)));
    const hasNight = nightH > 0;
    const dayH = Math.max(0, totalH - nightH);
    const nightRatio = totalH > 0 ? Math.min(1, nightH / totalH) : 0;
    const nightPctNum = Math.round(nightRatio * 1000) / 10;
    const dayPctNum = Math.max(0, Math.round((100 - nightPctNum) * 10) / 10);
    const nightPctStr = `${Number(nightPctNum.toFixed(1))}%`;
    const dayPctStr = `${Number(dayPctNum.toFixed(1))}%`;
    const ratioScope = isDaily ? '占全天' : '占本期';

    // 找出最忙单个钟点与实测工时
    let pkHr = 0;
    hourly.forEach((v, i) => { if (Number(v || 0) > Number(hourly[pkHr] || -1)) pkHr = i; });
    const pkVal = Number(hourly[pkHr] || 0);
    const pkIsNight = pkHr < 7;
    const pkSpan = `${k.pad2(pkHr)}–${k.pad2(pkHr + 1)} 点`;

    // v2.2 夜间作息字段（最晚收工 / 睡后交付 / 活跃话题，缺失回退 v2.1）
    const lastWord = k.has(view, 'last_word_at') && typeof m.last_word_at === 'string' && m.last_word_at.trim() ? m.last_word_at.trim() : '';
    const sleep = k.has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0 && m.sleep.from && m.sleep.to ? m.sleep : null;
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
      `<line x1="40" y1="94" x2="560" y2="94" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<circle cx="48" cy="116" r="5" fill="${pkColor}"/>`,
      k.text(pkHeadline, 62, 122, {size: 16.5, weight: 800, fill: pkColor, width: 498, num: true}),
    );

    // 中心 24 小时辐射时钟环 + 两圈细参考线（半量程与满量程图例移至外圈外右下角空白区，任何平坦分布均零碰柱）
    const midR = innerR + maxLen * 0.5;
    const outerR = innerR + maxLen;
    const halfCap = cap / 2;
    const halfLbl = Math.abs(halfCap * 10 - Math.round(halfCap * 10)) < 1e-6
      ? k.one(halfCap)
      : String(Number(halfCap.toFixed(2)));

    out.push(
      `<circle cx="${cx}" cy="${cy}" r="${innerR - 8}" fill="${c.band}" stroke="${c.rule}" stroke-width="1.6"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${midR.toFixed(1)}" fill="none" stroke="${c.rule}" stroke-width="1" stroke-dasharray="2 4"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${outerR}" fill="none" stroke="${c.rule}" stroke-width="1.2" stroke-dasharray="4 4"/>`,
      // 盘外右下角比例尺标注（圆心距 > 233 px，远在满柱外缘 176 px 之外）
      `<line x1="454" y1="514" x2="474" y2="514" stroke="${c.muted}" stroke-opacity="0.75" stroke-width="1.3" stroke-dasharray="4 3"/>`,
      k.text(`外圈 ${k.one(cap)} h`, 560, 518, {size: 11.5, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      `<line x1="454" y1="533" x2="474" y2="533" stroke="${c.muted}" stroke-opacity="0.65" stroke-width="1.2" stroke-dasharray="2 3"/>`,
      k.text(`中圈 ${halfLbl} h`, 560, 537, {size: 11.5, weight: 600, fill: c.muted, opacity: 0.88, anchor: 'end', mono: true}),
    );

    // 凌晨 00–06 点（00:00–07:00）7 根橙柱专属底弧，起止 -94° 至 +4°，对称包住凌晨且与 07 点青柱留足空白
    const nightArcStart = -94 * Math.PI / 180;
    const nightArcEnd = 4 * Math.PI / 180;
    const nx1 = cx + (innerR - 4) * Math.cos(nightArcStart), ny1 = cy + (innerR - 4) * Math.sin(nightArcStart);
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

    // 四个方位刻度（与峰值外圈圆点至少留 10 px 净空）
    [
      [cx, cy - outerR - 24, '00:00'],
      [cx + outerR + 40, cy + 5, '06:00'],
      [cx, cy + outerR + 33, '12:00'],
      [cx - outerR - 40, cy + 5, '18:00'],
    ].forEach(([tx, ty, lbl]) => {
      out.push(k.text(lbl, tx, ty, {size: 13.5, weight: 700, fill: c.muted, anchor: 'middle', mono: true}));
    });

    // 盘心大数字：有选定非工时看点时换核为看点主角，否则保持累计小时与凌晨占比
    if (hero) {
      out.push(
        k.text(hero.label, cx, cy - 34, {size: 13.5, weight: 700, fill: c.muted, anchor: 'middle', width: 148}),
        k.text(hero.num, cx, cy + 16, {size: 44, weight: 900, fill: c.ink, anchor: 'middle', width: 152, track: -1.8, num: true}),
        k.text(hero.unit || '本期焦点', cx, cy + 40, {size: 14, weight: 700, fill: c.day, anchor: 'middle', width: 148}),
        k.text(hero.since || k.spaced(`共 ${k.commaHours(m.hours)} h`), cx, cy + 62, {size: 12.5, weight: 700, fill: c.muted, anchor: 'middle', width: 148, num: true}),
      );
    } else {
      out.push(
        k.text(isDaily ? '当日累计' : `近 ${m.days} 天累计`, cx, cy - 34, {size: 14, weight: 700, fill: c.muted, anchor: 'middle'}),
        k.text(k.one(m.hours), cx, cy + 16, {size: 46, weight: 900, fill: c.ink, anchor: 'middle', width: 152, track: -2, num: true}),
        k.text('小时', cx, cy + 40, {size: 14.5, weight: 700, fill: c.muted, anchor: 'middle'}),
        hasNight
          ? k.text(`凌晨占 ${nightPctStr}`, cx, cy + 62, {size: 13.5, weight: 800, fill: c.night, anchor: 'middle', width: 148, num: true})
          : k.text(m.done > 0 ? `做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`, cx, cy + 62, {size: 13.5, weight: 700, fill: c.day, anchor: 'middle', width: 148, num: true}),
      );
    }

    // 昼夜分界图例与精准核对行（橙色永远只给凌晨，薄荷青永远只给日间）
    const legY = 578;
    const nightSub = hasNight
      ? (isDaily ? `${ratioScope} ${nightPctStr}` : (Number(m.night_days || 0) > 0 ? `${m.night_days} 晚在跑 · 占 ${nightPctStr}` : `${ratioScope} ${nightPctStr}`))
      : '全部落在日间时段';
    out.push(
      `<line x1="40" y1="${legY - 22}" x2="560" y2="${legY - 22}" stroke="${c.rule}" stroke-width="1.4"/>`,
      `<circle cx="48" cy="${legY + 8}" r="5.5" fill="${c.night}"/>`,
      k.text('凌晨 00–07 点', 62, legY + 13, {size: 15, weight: 700, fill: c.night, width: 175}),
      k.text(hasNight ? `${k.one(nightH)} 小时` : '暂无凌晨工时', 40, legY + 54, {size: 32, weight: 900, fill: hasNight ? c.night : c.muted, width: 245, num: true}),
      k.text(nightSub, 40, legY + 80, {size: 14, weight: 600, fill: c.muted, width: 245}),

      `<line x1="300" y1="${legY - 6}" x2="300" y2="${legY + 90}" stroke="${c.rule}" stroke-width="1.4"/>`,
      `<circle cx="324" cy="${legY + 8}" r="5.5" fill="${c.day}"/>`,
      k.text('日间 07–24 点', 338, legY + 13, {size: 15, weight: 700, fill: c.day, width: 175}),
      k.text(`${k.one(dayH)} 小时`, 316, legY + 54, {size: 32, weight: 900, fill: c.day, width: 244, num: true}),
      k.text(`${ratioScope} ${dayPctStr}`, 316, legY + 80, {size: 14, weight: 600, fill: c.muted, width: 244}),
    );

    // 底部作息附记（看点换核时优先展示主角副说明，避免与盘心撞车或过头措辞）
    const roundTxt = m.done > 0 ? `累计做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    let footLine = '';
    if (hero) {
      footLine = hero.sub || k.dedupCopy(view, [hero.family, 'hours']).title || roundTxt;
    } else if (sleep) {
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
