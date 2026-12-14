// m42 咖啡集点卡：牛皮/燕麦厚卡纸活跃日集章卡，7-35 天逐日盖章，36-98 天紧凑圆章阵，>98 天自动按周集章防溢格。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '烘豆牛皮',
      paper: '#F3E8D6',
      ink: '#2A1E15',
      muted: '#5D4B3A',
      accent: '#A62D1C',
      band: '#3D291C',
      band_ink: '#F7EFE2',
      stamp1: '#9D7D5C',
      stamp2: '#6B4A2E',
      stamp3: '#3B2415',
      stamp_ink: '#FAF2E5',
      rule: '#C9B59A',
      well: '#EADBC5',
    },
    {
      name: '燕麦松章',
      paper: '#F4F1E8',
      ink: '#1A2620',
      muted: '#4C5C53',
      accent: '#A83220',
      band: '#1F4234',
      band_ink: '#F4F1E8',
      stamp1: '#6D8E7D',
      stamp2: '#356651',
      stamp3: '#1B4232',
      stamp_ink: '#F4F1E8',
      rule: '#C2CEC6',
      well: '#E7E4D8',
    },
  ];

  // >98 天时按 7 天一周聚合，保证 180/365 天最多 53 枚周章，绝不出格不叠字
  function buildStamps(view, k) {
    const days = ((view.series && view.series.days) || []).slice();
    if (days.length <= 98) {
      let bestIdx = -1;
      let maxH = 0;
      days.forEach((d, i) => {
        const h = Number(d.hours || 0);
        if (h > maxH) { maxH = h; bestIdx = i; }
      });
      return {
        mode: days.length <= 7 ? 'week' : (days.length <= 35 ? 'month' : 'compact'),
        weekly: false,
        maxH: Math.max(0.1, maxH),
        items: days.map((d, i) => ({
          hours: Number(d.hours || 0),
          active: Number(d.hours || 0) > 0,
          best: i === bestIdx && maxH > 0,
          tag: days.length <= 7 ? (d.weekday || k.shortDate(d.date)) : String(d.date || '').slice(-2).replace(/^0/, ''),
          sub: days.length <= 7 ? k.shortDate(d.date) : '',
          idx: i + 1,
        })),
      };
    }
    // 对齐后端周切向（从最后一天往前按固定步长切，再按时间正序排），371 天内保持 7 天周章（<=53 枚），更长自动增大步长绝不越界
    const step = Math.max(7, Math.ceil(days.length / 53));
    const slices = [];
    for (let end = days.length; end > 0; end -= step) {
      slices.push(days.slice(Math.max(0, end - step), end));
    }
    slices.reverse();
    const items = [];
    let bestIdx = -1;
    let maxH = 0;
    slices.forEach((slice, wIdx) => {
      const sumH = slice.reduce((acc, d) => acc + Number(d.hours || 0), 0);
      const act = slice.filter(d => Number(d.hours || 0) > 0).length;
      if (sumH > maxH) { maxH = sumH; bestIdx = wIdx; }
      items.push({
        hours: sumH,
        active: act > 0,
        activeCount: act,
        spanLen: slice.length,
        best: false,
        tag: step === 7 ? `W${wIdx + 1}` : `S${wIdx + 1}`,
        sub: k.shortDate(slice[0] && slice[0].date),
        idx: wIdx + 1,
      });
    });
    if (bestIdx >= 0 && maxH > 0) items[bestIdx].best = true;
    const firstLen = slices[0] ? slices[0].length : step;
    return {
      mode: 'weekly_agg',
      weekly: true,
      step,
      firstLen,
      maxH: Math.max(0.1, maxH),
      items,
    };
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const m = view.metrics || {};
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 38, rx = W - 38, span = rx - lx;
    const rnd = k.deco(view, 'm42-stamps');

    const grid = buildStamps(view, k);
    const activeDays = Number(m.active_days || 0);
    const totalDays = Math.max(1, Number(m.days || grid.items.length || 1));
    const fullAttendance = activeDays >= totalDays;

    const headMain = fullAttendance
      ? k.spaced(`${k.comma(totalDays)} 天全勤，格格盖满。`)
      : k.spaced(`集满 ${k.comma(activeDays)} / ${k.comma(totalDays)} 个活跃日。`);
    const headSub = grid.weekly
      ? k.spaced(
        grid.step === 7
          ? (grid.firstLen < 7
            ? `长周期按周集章（共 ${grid.items.length} 枚，首枚 ${grid.firstLen} 天）· 实心越深越忙`
            : `长周期按周集章（共 ${grid.items.length} 枚，每枚 7 天）· 实心越深越忙`)
          : `长周期按 ${grid.step} 天合章（共 ${grid.items.length} 枚）· 实心越深越忙`,
      )
      : '深浅三档墨色对应当日工时 · 朱红双圈标出最忙一天';

    // 集章区域（y: 204 .. 634，高度 430）
    const boxX = lx, boxY = 202, boxW = span, boxH = 426;
    const count = Math.max(1, grid.items.length);
    const cols = grid.mode === 'week' ? count
      : grid.mode === 'month' ? 6
      : grid.mode === 'weekly_agg' ? 9
      : 10;
    const rowsN = Math.max(1, Math.ceil(count / cols));
    const padX = 20, padY = 22;
    const cellW = (boxW - padX * 2) / cols;
    const cellH = (boxH - padY * 2) / rowsN;
    const radius = Math.max(11, Math.min(cellW, cellH) * (grid.mode === 'week' ? 0.38 : 0.39));

    const stampsSvg = [];
    grid.items.forEach((it, i) => {
      const col = i % cols;
      const row = Math.floor(i / cols);
      const cx = boxX + padX + (col + 0.5) * cellW;
      const cy = boxY + padY + (row + 0.5) * cellH - (grid.mode === 'week' ? 14 : 0);
      const angle = ((rnd() - 0.5) * 6).toFixed(1);

      if (!it.active) {
        stampsSvg.push(
          `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${radius.toFixed(1)}" fill="none" stroke="${c.rule}" stroke-width="1.4" stroke-dasharray="4 3"/>`,
        );
        if (grid.mode === 'week' || grid.mode === 'month') {
          stampsSvg.push(
            k.text(it.tag, cx, cy + 4, {size: grid.mode === 'week' ? 13 : 11, weight: 700, fill: c.muted, anchor: 'middle', num: true}),
          );
        }
      } else {
        const ratio = it.hours / grid.maxH;
        const fill = it.best ? c.accent : (ratio >= 0.66 ? c.stamp3 : (ratio >= 0.33 ? c.stamp2 : c.stamp1));
        const innerR = (radius - 3.2).toFixed(1);
        const labelSize = grid.mode === 'week' ? 14 : (grid.mode === 'month' ? 13 : (grid.mode === 'weekly_agg' ? 10.5 : 10));
        stampsSvg.push(
          `<g transform="translate(${cx.toFixed(1)}, ${cy.toFixed(1)}) rotate(${angle})">`
            + `<circle cx="0" cy="0" r="${radius.toFixed(1)}" fill="${fill}"/>`
            + `<circle cx="0" cy="0" r="${innerR}" fill="none" stroke="${c.stamp_ink}" stroke-opacity="${it.best ? '0.92' : '0.45'}" stroke-width="${it.best ? '1.6' : '1'}"/>`
            + (it.best
              ? `<circle cx="0" cy="0" r="${(radius + 3.2).toFixed(1)}" fill="none" stroke="${c.accent}" stroke-width="1.4" stroke-dasharray="3 2"/>`
              : '')
            + k.text(it.tag, 0, labelSize * 0.36, {
              size: labelSize, weight: 800, fill: c.stamp_ink, anchor: 'middle', num: true, minSize: 8.5,
            })
            + '</g>',
        );
      }

      if (grid.mode === 'week') {
        stampsSvg.push(
          k.text(it.sub, cx, cy + radius + 24, {size: 12, weight: 700, fill: c.muted, anchor: 'middle', mono: true}),
          k.text(it.active ? `${k.one(it.hours)}h` : '空', cx, cy + radius + 44, {size: 12.5, weight: 800, fill: it.best ? c.accent : c.ink, anchor: 'middle', num: true}),
        );
      }
    });

    // 底部辅证条：优先展示连续运转天数，其次最忙日
    const streakTxt = k.has(view, 'streak') && Number(m.streak || 0) > 1
      ? k.spaced(`已连跑到第 ${k.comma(m.streak)} 天`)
      : (m.best_day && Number(m.best_day.hours || 0) > 0
        ? k.spaced(`最忙一天 ${k.shortDate(m.best_day.date)} · ${k.commaHours(m.best_day.hours)} 小时`)
        : k.spaced(`本期做完 ${k.comma(m.done)} 轮`));

    const badgeSvg = fullAttendance
      ? k.badge('全勤集满', rx - 14, 658, {bg: c.accent, fg: c.stamp_ink, h: 30, size: 13, align: 'right', rx: 4}).svg
      : '';

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m42">`,
      `<defs>${k.grainDef('m42-grain', c.ink, 0.045)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m42-grain)"/>`,

      // 厚卡纸外框与双打孔
      `<rect x="16" y="16" width="${W - 32}" height="${H - 32}" rx="12" fill="none" stroke="${c.band}" stroke-width="2.4"/>`,
      `<rect x="23" y="23" width="${W - 46}" height="${H - 46}" rx="8" fill="none" stroke="${c.rule}" stroke-width="1"/>`,
      `<circle cx="64" cy="44" r="5" fill="${c.band}" fill-opacity="0.22" stroke="${c.band}" stroke-width="1.2"/>`,
      `<circle cx="${W - 64}" cy="44" r="5" fill="${c.band}" fill-opacity="0.22" stroke="${c.band}" stroke-width="1.2"/>`,

      // 顶栏店招
      `<rect x="92" y="30" width="${W - 184}" height="32" rx="4" fill="${c.band}"/>`,
      k.text(`COVEY 咖啡集点卡 · ${view.label}`, W / 2, 51, {size: 14, weight: 800, fill: c.band_ink, anchor: 'middle', width: W - 208, num: true}),

      // 主标题与图例说明
      k.text(headMain, lx, 122, {size: 34, weight: 900, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headSub, lx, 156, {size: 14, weight: 600, fill: c.muted, width: span}),
      k.text(k.smartDateRange(view.since, view.until), lx, 184, {size: 13, weight: 700, fill: c.band, mono: true, width: 260}),
      k.text(cutTxt || '每有活跃记录即盖一章', rx, 184, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end', width: 250}),

      // 集章格子底托
      `<rect x="${boxX}" y="${boxY}" width="${boxW}" height="${boxH}" rx="8" fill="${c.well}" stroke="${c.rule}" stroke-width="1.4"/>`,
      ...stampsSvg,

      // 底部卡背汇总区
      `<rect x="${lx}" y="644" width="${span}" height="122" rx="6" fill="${c.well}" stroke="${c.band}" stroke-width="1.5"/>`,
      k.numUnit(`${k.comma(activeDays)} / ${k.comma(totalDays)}`, '天', lx + 18, 704, {
        size: 38, unitSize: 16, weight: 900, unitWeight: 700, fill: c.ink, width: 280, track: -0.8, dx: 6,
      }),
      badgeSvg,
      k.text(streakTxt, lx + 18, 738, {size: 14.5, weight: 700, fill: c.muted, width: 310, num: true}),
      k.text(hidden ? '常客卡（匿名）' : `${view.owner.name} 的集点卡`, rx - 66, 738, {size: 15.5, weight: 800, fill: c.ink, anchor: 'end', width: 176}),
      k.seal(view.owner, rx - 54, 704, 42, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m42', render, {
    palettes: PALETTES,
    heroFamilies: ['continuous'],
    requires: ['multi_day'],
    minDays: 7,
    series: 'art',
  });
})(typeof window !== 'undefined' ? window : globalThis);
