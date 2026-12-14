// m25 折叠登山地形图：折痕与测绘网格底图 + 真实前两完整峰旗（仅一项只留一旗）+ 按时间顺序的共尺度海拔剖面。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖米森绿', paper: '#F2EDE2', mapBg: '#E9E2D3', ink: '#193229', muted: '#4A6158', band: '#1D4C3A', band_ink: '#F2EDE2', ring2: '#467461', accent: '#B54820', accentInk: '#FFFDF8', grid: '#5E7268', crease: '#CEC5B3', rule: '#C8BFA9'},
    {name: '山岩灰蓝', paper: '#ECEFF2', mapBg: '#E1E6EB', ink: '#182D3F', muted: '#485D6F', band: '#1D3C57', band_ink: '#ECEFF2', ring2: '#4B6F8C', accent: '#B34320', accentInk: '#FFFDF8', grid: '#5E7284', crease: '#C4CDD6', rule: '#BFC9D3'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const lx = 36, rx = 564, span = rx - lx;

    // 严格比较完整日/完整时段：周报比完整日，日报比完整 3 小时段（若全为未完结再退回所有非零项）
    const completePool = items
      .map((it, idx) => ({it, idx}))
      .filter(x => !x.it.isFuture && !x.it.isPartial && x.it.value > 0);
    const fallbackPool = items
      .map((it, idx) => ({it, idx}))
      .filter(x => !x.it.isFuture && x.it.value > 0);
    const usedComplete = completePool.length > 0;
    const ranked = (usedComplete ? completePool : fallbackPool)
      .sort((a, b) => b.it.value - a.it.value);
    const top1 = ranked[0] || null;
    const top2 = ranked.length >= 2 ? ranked[1] : null;

    // 剖面共尺度上限（中线 yCap / 2 精确到最多两位小数）
    const maxV = Math.max(...items.filter(x => !x.isFuture).map(x => x.value), 0);
    const yCap = k.niceCeil(maxV, isDaily ? 2 : 10);
    const yMidTxt = Number((yCap / 2).toFixed(2)).toString();

    // 地形图底纹：等高线仅作纸面底图，两峰分居左右绝不互穿，无假虚线行程
    const mx = lx, my = 96, mw = span, mh = 236;
    const p1x = !top2 ? 264 : (top1.idx >= top2.idx ? 380 : 148);
    const p1y = 136;
    const p2x = top2 ? (top1.idx >= top2.idx ? 146 : 382) : 0;
    const p2y = 156;

    const rings = [];
    if (top1) {
      for (let i = 1; i <= 5; i += 1) {
        rings.push(`<ellipse cx="${p1x}" cy="${p1y}" rx="${18 + i * 20}" ry="${13 + i * 14}" transform="rotate(-10 ${p1x} ${p1y})" fill="none" stroke="${c.band}" stroke-width="${i % 2 === 0 ? 1.3 : 0.8}" stroke-opacity="${(0.55 - i * 0.08).toFixed(2)}"/>`);
      }
    }
    if (top2) {
      for (let i = 1; i <= 4; i += 1) {
        rings.push(`<ellipse cx="${p2x}" cy="${p2y}" rx="${16 + i * 18}" ry="${12 + i * 13}" transform="rotate(12 ${p2x} ${p2y})" fill="none" stroke="${c.ring2}" stroke-width="${i % 2 === 0 ? 1.2 : 0.7}" stroke-opacity="${(0.48 - i * 0.08).toFixed(2)}"/>`);
      }
    }

    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const flagTitle = entry => isDaily || isSeg
      ? `${entry.it.spanLabel} · ${fmtVal(entry.it.value)} ${unitWord}`
      : `${entry.it.label} ${entry.it.date} · ${fmtVal(entry.it.value)} ${unitWord}`;

    // v2.2 测绘图例项
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    const legendRows = [];
    if (recs && (!hero || hero.key !== 'records')) {
      const rName = REC_NAME[recs[0].key] || '单期';
      legendRows.push({k: '刷新纪录', v: recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `${rName}创新高`, hi: true});
    } else if (nearRecs && (!hero || hero.key !== 'near_records')) {
      legendRows.push({k: '逼近纪录', v: `${REC_NAME[nearRecs[0].key] || '主力项'}逼近历史最高`, hi: true});
    } else if (wow && (!hero || hero.key !== 'wow')) {
      const prevLbl = k.prevPeriodLabel(view);
      const delta = k.wowDelta(wow.hours.change);
      legendRows.push({k: `较${prevLbl}`, v: `${delta}（${prevLbl} ${k.one(wow.hours.last)} 小时）`, hi: true});
    } else {
      legendRows.push({k: '折合工作日', v: `${k.one(m.workdays)} 天（8 小时/天）`, hi: false});
    }
    const showDel = del && (!hero || hero.key !== 'delegation');
    if (topics) {
      legendRows.push({k: '活跃话题', v: `${k.comma(topics)} 个${showDel ? ` · 派活占工时 ${k.pct(del.lead_share)}` : ''}`, hi: false});
    } else if (showDel) {
      legendRows.push({k: '负责人派活', v: `占总工时 ${k.pct(del.lead_share)}（${k.comma(del.dispatches)} 次）`, hi: false});
    } else {
      legendRows.push({k: m.done > 0 ? '完成轮次' : '新开轮次', v: `${k.comma(m.done > 0 ? m.done : m.created)} 轮`, hi: false});
    }
    legendRows.push({
      k: k.has(view, 'peak') ? '同时峰值' : (isDaily ? '有活钟点' : '活跃天数'),
      v: k.has(view, 'peak')
        ? `${m.peak} 个 AI（${m.peak_at || '同期'}）`
        : (isDaily
          ? (view.partial ? `截至目前 ${k.activeHours(view)} 个钟点` : `${k.activeHours(view)} / 24 个钟点`)
          : `${m.active_days} / ${m.days} 天`),
      hi: false,
    });

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m25">`,
      `<defs>`,
      `<pattern id="m25-grid" width="32" height="32" patternUnits="userSpaceOnUse"><path d="M 32 0 L 0 0 0 32" fill="none" stroke="${c.grid}" stroke-opacity="0.14" stroke-width="0.8"/></pattern>`,
      `<clipPath id="m25-map"><rect x="${mx}" y="${my}" width="${mw}" height="${mh}"/></clipPath>`,
      k.grainDef('m25-grain', c.ink, 0.03),
      k.hatchDef('m25-hatch', c.band, 0.35, 6),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m25-grain)"/>`,
      // 折叠登山纸图纵横折痕
      `<line x1="300" y1="0" x2="300" y2="${H}" stroke="${c.crease}" stroke-opacity="0.7" stroke-width="1.8"/>`,
      `<line x1="301.5" y1="0" x2="301.5" y2="${H}" stroke="#FFFFFF" stroke-opacity="0.55" stroke-width="1"/>`,
      `<line x1="0" y1="348" x2="${W}" y2="348" stroke="${c.crease}" stroke-opacity="0.65" stroke-width="1.8"/>`,
      `<line x1="0" y1="350" x2="${W}" y2="350" stroke="#FFFFFF" stroke-opacity="0.55" stroke-width="1"/>`,
      // 顶栏
      k.badge(view.label, lx, 30, {h: 32, px: 14, size: 14.5, weight: 700, bg: c.band, fg: c.band_ink, maxW: 310, num: true}).svg,
      k.seal(view.owner, rx - 36, 28, 36, c.band),
      !hidden ? k.text(view.owner.name, rx - 46, 54, {size: 20, weight: 700, fill: c.ink, anchor: 'end', width: 148}) : '',
      `<line x1="${lx}" y1="78" x2="${rx}" y2="78" stroke="${c.band}" stroke-width="2"/>`,
    ];

    // 上图：等高线测绘纸面底图 + 真实前两峰旗（无次峰只画一旗）
    out.push(
      `<g clip-path="url(#m25-map)"><g transform="translate(${mx},${my})">`,
      `<rect width="${mw}" height="${mh}" fill="${c.mapBg}"/>`,
      `<rect width="${mw}" height="${mh}" fill="url(#m25-grid)"/>`,
      rings.join(''),
      k.text(
        usedComplete
          ? (isDaily ? '等高线底图 · 完整 3 小时主峰对比' : (bKind === 'weekly' ? '等高线底图 · 按周主峰对比' : (bKind === 'segment' ? '等高线底图 · 分段主峰对比' : '等高线底图 · 完整单日主峰对比')))
          : '等高线底图 · 截至目前最忙时段',
        14, 24, {size: 13, weight: 700, fill: c.band, width: 320},
      ),
      k.text(`N ↑ ${view.date_key}`, mw - 14, 24, {size: 12.5, fill: c.muted, anchor: 'end', mono: true}),
    );
    if (top1) {
      out.push(
        `<line x1="${p1x}" y1="${p1y}" x2="${p1x}" y2="${p1y - 34}" stroke="${c.accent}" stroke-width="2.2"/>`,
        `<polygon points="${p1x},${p1y - 34} ${p1x + 18},${p1y - 26} ${p1x},${p1y - 18}" fill="${c.accent}"/>`,
        `<circle cx="${p1x}" cy="${p1y}" r="4.5" fill="${c.accent}"/>`,
        k.badge(`主峰 ${flagTitle(top1)}`, p1x, p1y - 72, {h: 28, px: 11, size: 13, weight: 800, bg: c.accent, fg: c.accentInk, rx: 3, align: 'center', maxW: 235, num: true}).svg,
      );
    }
    if (top2) {
      out.push(
        `<line x1="${p2x}" y1="${p2y}" x2="${p2x}" y2="${p2y - 28}" stroke="${c.band}" stroke-width="2"/>`,
        `<polygon points="${p2x},${p2y - 28} ${p2x + 15},${p2y - 21} ${p2x},${p2y - 14}" fill="${c.band}"/>`,
        `<circle cx="${p2x}" cy="${p2y}" r="4" fill="${c.band}"/>`,
        k.badge(`次峰 ${flagTitle(top2)}`, p2x, p2y + 12, {h: 26, px: 10, size: 12.5, weight: 700, bg: c.paper, fg: c.band, stroke: c.band, strokeWidth: 1.2, rx: 3, align: 'center', maxW: 225, num: true}).svg,
      );
    }
    out.push(`</g></g><rect x="${mx}" y="${my}" width="${mw}" height="${mh}" fill="none" stroke="${c.band}" stroke-width="1.8"/>`);

    // 中图：按时间顺序的共尺度海拔剖面线（明确 0 / 中线 / 上限刻度，不补全未来）
    const px = lx, py = 356, pw = span, ph = 186;
    const plotL = 56, plotR = pw - 22, plotT = 42, plotB = ph - 34;
    const plotW = plotR - plotL, plotH = plotB - plotT;
    const xOf = i => (items.length <= 1 ? plotL + plotW / 2 : plotL + (i / (items.length - 1)) * plotW);
    const yOf = v => plotB - (Math.max(0, v) / yCap) * plotH;

    const solidPts = [];
    let partialPair = null;
    items.forEach((it, idx) => {
      if (it.isFuture) return;
      const pt = [xOf(idx), yOf(it.value), idx, it];
      if (it.isPartial && solidPts.length) {
        partialPair = [solidPts[solidPts.length - 1], pt];
      } else {
        solidPts.push(pt);
      }
    });
    const pLine = solidPts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const pArea = solidPts.length >= 2
      ? `${pLine} L ${solidPts[solidPts.length - 1][0].toFixed(1)} ${plotB} L ${solidPts[0][0].toFixed(1)} ${plotB} Z`
      : '';

    out.push(
      `<g transform="translate(${px},${py})">`,
      `<rect width="${pw}" height="${ph}" fill="${c.paper}" stroke="${c.band}" stroke-width="1.5"/>`,
      k.text(ser.metric !== 'hours' ? `按时间顺序的${ser.title.replace(/^各段/, '')}剖面（${unitWord}）` : (isDaily ? '按时间顺序的工时剖面 · 0–24 点（小时）' : `按时间顺序的工时剖面 · 近 ${m.days} 天（小时）`), 14, 24, {size: 13.5, weight: 800, fill: c.ink, width: 320}),
      k.text(`量程 0–${fmtVal(yCap)} ${unitWord}`, pw - 14, 24, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      `<line x1="${plotL}" y1="${plotB}" x2="${plotR}" y2="${plotB}" stroke="${c.band}" stroke-width="1.4"/>`,
      `<line x1="${plotL}" y1="${(plotT + plotB) / 2}" x2="${plotR}" y2="${(plotT + plotB) / 2}" stroke="${c.rule}" stroke-dasharray="3 3"/>`,
      `<line x1="${plotL}" y1="${plotT}" x2="${plotR}" y2="${plotT}" stroke="${c.rule}" stroke-dasharray="3 3"/>`,
      k.text(fmtVal(yCap), plotL - 8, plotT + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
      k.text(ser.metric !== 'hours' ? fmtVal(yCap / 2) : yMidTxt, plotL - 8, (plotT + plotB) / 2 + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
      k.text('0', plotL - 8, plotB + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
      pArea ? `<path d="${pArea}" fill="${c.band}" fill-opacity="0.14"/>` : '',
      pLine ? `<path d="${pLine}" fill="none" stroke="${c.band}" stroke-width="2.6" stroke-linejoin="round"/>` : '',
      partialPair
        ? `<line x1="${partialPair[0][0].toFixed(1)}" y1="${partialPair[0][1].toFixed(1)}" x2="${partialPair[1][0].toFixed(1)}" y2="${partialPair[1][1].toFixed(1)}" stroke="${c.band}" stroke-width="2.2" stroke-dasharray="4 4"/>`
          + `<circle cx="${partialPair[1][0].toFixed(1)}" cy="${partialPair[1][1].toFixed(1)}" r="4.2" fill="${c.paper}" stroke="${c.band}" stroke-width="2"/>`
        : '',
    );
    solidPts.forEach(p => {
      const is1 = top1 && p[2] === top1.idx;
      const is2 = top2 && p[2] === top2.idx;
      out.push(`<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${is1 ? 5.2 : is2 ? 4.4 : 2.8}" fill="${is1 ? c.accent : c.band}"/>`);
    });
    items.forEach((it, idx) => {
      const anc = items.length === 1 ? 'middle' : idx === 0 ? 'start' : idx === items.length - 1 ? 'end' : 'middle';
      const lbl = isDaily ? (it.isPartial ? `${it.date}*` : it.date) : (it.isPartial ? `${it.label}*` : it.label);
      const is1 = top1 && idx === top1.idx;
      out.push(k.text(lbl, xOf(idx).toFixed(1), ph - 12, {size: isDaily ? 11 : 12.5, weight: is1 ? 800 : 600, fill: is1 ? c.accent : c.muted, anchor: anc, mono: isDaily}));
    });
    out.push('</g>');

    // 下部：左侧主焦点数（看点换核时以当前看点为主数，否则保留累计工时）+ 右侧测绘图例明细栏
    const footTop = 564;
    out.push(
      k.text(hero ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label) : (isDaily ? '当日累计工时' : `近 ${m.days} 天累计工时`), lx, footTop + 14, {size: 14, weight: 700, fill: c.muted, width: 256}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx - 2, footTop + 82, {
        size: 56, unitSize: 21, weight: 800, unitWeight: 700, fill: c.ink, width: 256, track: -2, dx: 8,
      }),
      k.lines(hero ? (hero.sub || k.headline(view)) : k.headline(view), lx, footTop + 124, 24, {size: 17.5, weight: 700, fill: c.accent, width: 256, maxLines: 2}),
      // 右侧测绘图例框
      `<rect x="316" y="${footTop}" width="248" height="176" fill="${c.mapBg}" stroke="${c.band}" stroke-width="1.3"/>`,
      k.text('测绘图例 · 本期核对', 330, footTop + 26, {size: 13.5, weight: 800, fill: c.band}),
      `<line x1="330" y1="${footTop + 36}" x2="550" y2="${footTop + 36}" stroke="${c.rule}" stroke-width="1.1"/>`,
    );
    legendRows.forEach((row, idx) => {
      const ry = footTop + 62 + idx * 42;
      out.push(
        k.text(row.k, 330, ry, {size: 12.5, weight: 700, fill: c.muted, width: 220}),
        k.text(row.v, 330, ry + 20, {size: 15, weight: 800, fill: row.hi ? c.accent : c.ink, width: 220, num: true}),
      );
    });

    // 页脚
    out.push(
      `<line x1="${lx}" y1="756" x2="${rx}" y2="756" stroke="${c.band}" stroke-width="1.4"/>`,
      k.text(k.toolsLine(view) || 'Covey 折叠地形测绘图', lx, 782, {size: 13.5, weight: 700, fill: c.muted, width: 300}),
      k.text(cutTxt || `${view.date_key} 收版`, rx, 782, {size: 13.5, weight: 700, fill: c.ink, anchor: 'end', width: 195, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m25', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
