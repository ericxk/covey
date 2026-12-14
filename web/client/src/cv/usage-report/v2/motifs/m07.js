// m07 杂志封面特刊：暖亚麻纸面 + 宋体可核对新闻头条 + 单条实测山脊带点（太阳随峰走、补清 3 小时跨度、去重复三栏）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖亚麻森绿', paper: '#F3EEE4', ink: '#1A3A2F', muted: '#4A5E55', band: '#1A3A2F', band_ink: '#F3EEE4', accent: '#B53E2A', sky: '#E8DFCF', ridge: '#244C3E', ridgeLine: '#1A3A2F', rule: '#C8BFA9'},
    {name: '宣白赭红', paper: '#F7F4EE', ink: '#2A1D1B', muted: '#5D4D49', band: '#2A1D1B', band_ink: '#F7F4EE', accent: '#A93624', sky: '#ECE4D8', ridge: '#5A342C', ridgeLine: '#2A1D1B', rule: '#CFC4B5'},
  ];

  function ridgeFillPath(pts, w, h, baseY) {
    if (pts.length < 2) return '';
    let d = `M ${pts[0][0].toFixed(1)} ${baseY} L ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(pts.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6, c1y = Math.min(baseY, Math.max(44, p1[1] + (p2[1] - p0[1]) / 6));
      const c2x = p2[0] - (p3[0] - p1[0]) / 6, c2y = Math.min(baseY, Math.max(44, p2[1] - (p3[1] - p1[1]) / 6));
      d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
    }
    return `${d} L ${pts[pts.length - 1][0].toFixed(1)} ${baseY} Z`;
  }

  function ridgeStrokePath(pts, baseY) {
    if (pts.length < 2) return '';
    let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(pts.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6, c1y = Math.min(baseY, Math.max(44, p1[1] + (p2[1] - p0[1]) / 6));
      const c2x = p2[0] - (p3[0] - p1[0]) / 6, c2y = Math.min(baseY, Math.max(44, p2[1] - (p3[1] - p1[1]) / 6));
      d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
    }
    return d;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxRaw = Math.max(...items.map(x => x.value), 0.001);
    const cap = k.niceCeil(maxRaw, 1);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '当日', spanLabel: '00–03 点', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（纪录 / 负责人派活 / 周对比 / 活跃话题，缺失优雅回退 v2.1）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const tools = k.toolsLine(view);
    const recShortNames = {hours: '工时', created: '新开轮次', done: '做完轮次', topics: '活跃话题', peak: '最高并行'};
    const recBadgeText = recs
      ? (recs.length > 1 ? `特刊 · 刷新 ${recs.length} 项纪录` : `特刊 · 刷新${recShortNames[recs[0].key] || '个人'}纪录`)
      : '';

    // 杂志头版可核对新闻标题与副题（选定非工时看点时以去重短句领衔，避免与下方主大数同数重复）
    let coverTitle = '';
    if (hero) {
      coverTitle = k.dedupCopy(view, [hero.family, 'hours']).title || hero.label;
    } else if (isDaily) {
      coverTitle = pkItem.value > 0
        ? `${pkItem.spanLabel}累计 ${k.one(pkItem.value)} 小时`
        : `当日累计跑了 ${k.one(m.hours)} 小时`;
    } else if (recs && recs[0] && recs[0].key === 'hours') {
      coverTitle = `近 ${m.days} 天跑出 ${k.one(m.hours)} 小时新高`;
    } else {
      coverTitle = pkItem.value > 0
        ? k.spaced(`${pkItem.label} 跑了 ${k.one(pkItem.value)} 小时`)
        : `近 ${m.days} 天累计 ${k.one(m.hours)} 小时`;
    }

    const roundPart = m.done > 0 ? `做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    let deck = '';
    if (hero) {
      deck = hero.sub || `全期累计 ${k.commaHours(m.hours)} 小时，${roundPart}，活跃 ${m.active_days} / ${m.days} 天。`;
    } else if (deleg) {
      const leadHead = deleg.leads > 0 ? `其中 ${deleg.leads} 位负责人派活` : '其中负责人派活';
      deck = `全期累计 ${k.one(m.hours)} 小时，${leadHead} ${k.comma(deleg.dispatches)} 次（占工时 ${k.pct(deleg.lead_share)}）${k.has(view, 'peak') ? `，最高 ${m.peak} 个 AI 并行` : ''}。`;
    } else if (wowH) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      const wowPhrase = pctStr === '0%' ? `与${prevLbl}持平` : `比${prevLbl}${ch > 0 ? '多' : '少'}跑 ${pctStr}`;
      deck = `本期累计 ${k.one(m.hours)} 小时，${wowPhrase}${k.has(view, 'peak') ? `，同时最多 ${m.peak} 个 AI 并行` : ''}。`;
    } else if (k.has(view, 'peak')) {
      deck = `全期累计 ${k.one(m.hours)} 小时，最多 ${m.peak} 个 AI 并行（${m.peak_at || '高并发运转'}），${roundPart}。`;
    } else {
      deck = `全期累计 ${k.one(m.hours)} 小时，${roundPart}，活跃 ${m.active_days} / ${m.days} 天。`;
    }

    const fw = 516, fh = 282, fx = 42, fy = 152;
    const baseY = 236, topY = 82;
    const xGap = items.length > 1 ? (fw - 76) / (items.length - 1) : fw - 76;
    const xs = items.map((_, i) => (items.length === 1 ? fw / 2 : 38 + i * xGap));
    // 只保留实测点（未来时段不连入山脊线）
    const activePts = [];
    const allPts = items.map((it, i) => {
      const py = baseY - (Math.max(0, it.value) / cap) * (baseY - topY);
      const pt = [xs[i], py];
      if (!it.isFuture) activePts.push(pt);
      return pt;
    });
    const peakX = xs[pk] != null ? xs[pk] : fw / 2;
    const peakY = allPts[pk] ? allPts[pk][1] : 140;
    const hasPeakSun = pkItem.value > 0;
    const sunX = peakX;
    const sunY = Math.max(84, peakY + 4);
    const capOnLeft = pk >= items.length / 2;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m07">`,
      `<defs><clipPath id="m07-art"><rect x="${fx}" y="${fy}" width="${fw}" height="${fh}"/></clipPath>${k.grainDef('m07-grain', c.ink, 0.025)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m07-grain)"/>`,
      // 杂志刊头
      `<rect x="42" y="28" width="516" height="3.5" fill="${c.ink}"/>`,
      k.text(isDaily ? 'COVEY 特刊' : (view.period === 'weekly_7d' ? 'COVEY 周刊' : 'COVEY 专刊'), 42, 74, {size: 32, weight: 800, fill: c.ink, family: k.SERIF, track: 2}),
      k.badge(view.label, 558, 44, {h: 32, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 255, num: true}).svg,
      `<line x1="42" y1="90" x2="558" y2="90" stroke="${c.ink}" stroke-width="1.5"/>`,
      // 人物栏（隐藏姓名时用匿名特刊）
      k.seal(view.owner, 42, 102, 34, c.ink),
      k.text(!hidden && view.owner.name ? `本期人物 · ${view.owner.name}` : '本期人物 · 匿名特刊', 86, 125, {size: 19, weight: 700, fill: c.ink, width: 250}),
      k.text(recBadgeText || cutTxt || `实测总计 ${k.one(m.hours)} 小时`, 558, 125, {size: 14.5, weight: 700, fill: c.accent, anchor: 'end', width: 225}),
    ];

    // 画框：单条实测山脊带点 + 红日严格对齐峰值（无峰值时淡出不画）
    out.push(`<g clip-path="url(#m07-art)"><g transform="translate(${fx},${fy})">`);
    out.push(
      `<rect width="${fw}" height="${fh}" fill="${c.sky}"/>`,
      `<line x1="16" y1="${baseY}" x2="${fw - 16}" y2="${baseY}" stroke="${c.ink}" stroke-opacity="0.35" stroke-width="1.2"/>`,
      `<line x1="16" y1="${((baseY + topY) / 2).toFixed(1)}" x2="${fw - 16}" y2="${((baseY + topY) / 2).toFixed(1)}" stroke="${c.ink}" stroke-opacity="0.16" stroke-width="1" stroke-dasharray="4 4"/>`,
      k.text(`${fmtVal(cap)} ${ser.unit}`, capOnLeft ? 18 : fw - 18, topY - 4, {size: 12, weight: 700, fill: c.muted, anchor: capOnLeft ? 'start' : 'end', mono: true}),
    );
    if (hasPeakSun) {
      out.push(`<circle cx="${sunX.toFixed(1)}" cy="${sunY.toFixed(1)}" r="26" fill="${c.accent}" fill-opacity="0.78"/>`);
    }
    if (activePts.length >= 2) {
      out.push(
        `<path d="${ridgeFillPath(activePts, fw, fh, baseY)}" fill="${c.ridge}" fill-opacity="0.86"/>`,
        `<path d="${ridgeStrokePath(activePts, baseY)}" fill="none" stroke="${c.ridgeLine}" stroke-width="2.6"/>`,
      );
    } else if (activePts.length === 1) {
      out.push(`<rect x="${(activePts[0][0] - 24).toFixed(1)}" y="${activePts[0][1].toFixed(1)}" width="48" height="${(baseY - activePts[0][1]).toFixed(1)}" fill="${c.ridge}" fill-opacity="0.86"/>`);
    }
    // 底部深色坐标底座条，保证刻字高对比
    out.push(`<rect x="0" y="${baseY}" width="${fw}" height="${fh - baseY}" fill="${c.ink}"/>`);

    items.forEach((it, i) => {
      const [px, py] = allPts[i];
      const hi = i === pk && it.value > 0;
      if (!it.isFuture) {
        const dotFill = it.isPartial ? c.sky : (hi ? c.accent : c.paper);
        const dash = it.isPartial ? ' stroke-dasharray="2 2"' : '';
        out.push(`<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${hi ? 7 : 4.5}" fill="${dotFill}" stroke="${c.ink}" stroke-width="2.2"${dash}/>`);
        if (hi) {
          const valX = Math.max(56, Math.min(fw - 56, px));
          const valY = Math.max(52, Math.min(py - 18, sunY - 32));
          out.push(k.text(`${fmtVal(it.value)} ${unitWord}`, valX.toFixed(1), valY.toFixed(1), {size: 14, weight: 800, fill: c.ink, anchor: 'middle', num: true, halo: c.sky, haloWidth: 4}));
        }
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, px.toFixed(1), baseY + 28, {size: isDaily ? 12.5 : 13.5, weight: hi ? 800 : 700, fill: hi ? c.paper : c.band_ink, opacity: hi ? 1 : 0.85, anchor: 'middle', mono: isDaily, width: Math.max(24, xGap - 8)}));
    });
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const artCap = ser.metric !== 'hours'
      ? k.spaced(`${ser.title}山脊 · ${isSeg ? pkItem.spanLabel : pkItem.label} 最高`)
      : (isDaily
        ? `0–24 点每 3 小时实测山脊 · ${pkItem.spanLabel}最高`
        : (isSeg
          ? k.spaced(`${bKind === 'weekly' ? '按周累计' : '分段累计'}实测山脊 · ${pkItem.spanLabel} 最高`)
          : k.spaced(`近 ${m.days} 天每日实测山脊 · ${pkItem.label} 最高`)));
    out.push(k.text(artCap, 16, 26, {size: 14, weight: 700, fill: c.ink, width: 410, halo: c.sky, haloWidth: 3}));
    out.push(`</g></g><rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="none" stroke="${c.ink}" stroke-width="1.8"/>`);

    // 头版大字新闻标题与导语（取消重复三栏）
    out.push(
      k.text(coverTitle, 42, 496, {size: 40, weight: 800, fill: c.ink, family: k.SERIF, width: 516}),
      k.lines(deck, 42, 536, 28, {size: 18, weight: 500, fill: c.muted, width: 516, maxLines: 2}),
      `<line x1="42" y1="604" x2="558" y2="604" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 杂志核心实绩条（左大数总计 + 右单栏编者按，简洁克制）
    const rightTitle = topicsActive > 0 ? '活跃话题与引擎' : (tools ? '主力引擎分工' : '本期交付记录');
    const rightMain = topicsActive > 0
      ? `${k.comma(topicsActive)} 个话题`
      : (tools || roundPart);
    const rightSub = topicsActive > 0
      ? (tools || roundPart)
      : (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null
        ? (m.stopped > 0 ? `一次跑通率 ${k.pct(m.pass_rate)} · 停住 ${k.comma(m.stopped)} 轮` : `一次跑通率 ${k.pct(m.pass_rate)} · 共结 ${k.comma(m.settled)} 轮`)
        : `活跃 ${m.active_days} / ${m.days} 天`);
    out.push(
      `<line x1="296" y1="620" x2="296" y2="718" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(hero ? hero.label : (isDaily ? '当日 AI 累计工时' : `近 ${m.days} 天累计工时`), 42, 636, {size: 14.5, weight: 700, fill: c.muted, width: 242}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', 40, 694, {
        size: 52, unitSize: 21, weight: 900, unitWeight: 700, fill: c.accent, width: 242, track: -2, dx: 8,
      }),
      k.text(hero ? (hero.since || k.spaced(`全期 ${k.commaHours(m.hours)} 小时`)) : `折合 ${k.one(m.workdays)} 个工作日`, 42, 720, {size: 14, weight: 600, fill: c.muted, width: 242}),
      k.text(rightTitle, 314, 636, {size: 14.5, weight: 700, fill: c.muted, width: 244}),
      k.text(rightMain, 314, 682, {size: 26, weight: 800, fill: c.ink, width: 244, num: true}),
      k.text(rightSub, 314, 718, {size: 14, weight: 600, fill: c.muted, width: 244}),
      `<line x1="42" y1="742" x2="558" y2="742" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 封底小字：收版日报或 1 天周报只印单日，绝不印 2026.12.12–12.12 重复区间
    const singleDay = isDaily || view.since === view.until;
    const footRight = cutTxt
      || (singleDay
        ? `${String(view.until || view.date_key || '').replace(/-/g, '.')} 收版`
        : `${String(view.since || '').replace(/-/g, '.')}–${k.shortDate(view.until)}`);
    out.push(
      k.text('Covey 个人战报 · 独立特刊', 42, 778, {size: 14, weight: 600, fill: c.muted, width: 280}),
      k.text(footRight, 558, 778, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 225, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m07', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
