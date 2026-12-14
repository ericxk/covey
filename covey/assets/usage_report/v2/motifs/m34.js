// m34 最忙那天的红圈：面积比例圆点日历，用唯一朱红圈与星芒标出本期最忙的一天（超过网格容量自动切按周聚合，兼容 7/30/90/365 天）。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '象牙朱圈',
      paper: '#FBF7EE',
      ink: '#171C19',
      muted: '#4C564F',
      dotA: '#244A39',
      dotA_ink: '#FBF7EE',
      dotB: '#3E6E52',
      dotB_ink: '#FBF7EE',
      peak: '#C43822',
      peak_ink: '#FFFFFF',
      zero_ring: '#B6B0A2',
      rule: '#D8D1C2',
      band: '#171C19',
      band_ink: '#FBF7EE',
      accent: '#B3321E',
    },
    {
      name: '青灰丹印',
      paper: '#F2F5F4',
      ink: '#152028',
      muted: '#495863',
      dotA: '#264663',
      dotA_ink: '#F2F5F4',
      dotB: '#3B6A8C',
      dotB_ink: '#F2F5F4',
      peak: '#C23926',
      peak_ink: '#FFFFFF',
      zero_ring: '#B2BEC4',
      rule: '#CDD6DA',
      band: '#152028',
      band_ink: '#F2F5F4',
      accent: '#AD3120',
    },
  ];
  const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
  const MAX_DAY_ROWS = 14; // 约 92–98 天以内按日对齐星期，超过则按周聚合防越界压表头/图例

  function parseIso(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
    if (!m) return {year: 2026, month: 1, day: 1, dow: 0};
    const year = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
    const dow = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
    return {year, month, day, dow};
  }

  // 超长周期（如全部 180/365 天）按自然周聚合圆点；若超过 60 周再按等步长合周，保证圆点与星芒永不出画幅
  function buildWeeklyCircles(view, dayItems) {
    const rawWeeks = Array.isArray(view.series && view.series.weeks) && view.series.weeks.length
      ? view.series.weeks.map((w, idx, arr) => {
          const p = parseIso(w.since);
          return {
            since: w.since,
            until: w.until,
            month: p.month,
            monthKey: `${p.year}-${String(p.month).padStart(2, '0')}`,
            hours: Number(w.hours || 0),
            isPartial: Boolean(view.partial && idx === arr.length - 1),
          };
        })
      : (() => {
          const out = [];
          for (let i = 0; i < dayItems.length; i += 7) {
            const seg = dayItems.slice(i, i + 7);
            const first = seg[0], last = seg[seg.length - 1];
            out.push({
              since: first.date,
              until: last.date,
              month: first.month,
              monthKey: first.monthKey,
              hours: seg.reduce((acc, d) => acc + d.hours, 0),
              isPartial: Boolean(last.isPartial),
            });
          }
          return out;
        })();

    const maxCells = 60;
    if (rawWeeks.length <= maxCells) return {cells: rawWeeks, stepWeeks: 1};
    const step = Math.ceil(rawWeeks.length / maxCells);
    const merged = [];
    for (let i = 0; i < rawWeeks.length; i += step) {
      const seg = rawWeeks.slice(i, i + step);
      const first = seg[0], last = seg[seg.length - 1];
      merged.push({
        since: first.since,
        until: last.until,
        month: first.month,
        monthKey: first.monthKey,
        hours: seg.reduce((acc, w) => acc + w.hours, 0),
        isPartial: Boolean(last.isPartial),
      });
    }
    return {cells: merged, stepWeeks: step};
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 44, rx = W - 44, span = rx - lx;

    const rawDays = Array.isArray(view.series && view.series.days) && view.series.days.length
      ? view.series.days
      : [{date: view.until, weekday: (m.best_day && m.best_day.weekday) || '当日', hours: Number(m.hours || 0), weekend: false}];

    const items = rawDays.map((d, idx) => {
      const p = parseIso(d.date);
      return {
        idx,
        date: d.date,
        weekday: d.weekday || `周${WEEKDAYS[p.dow]}`,
        month: p.month,
        monthKey: `${p.year}-${String(p.month).padStart(2, '0')}`,
        day: p.day,
        dow: p.dow,
        hours: Number(d.hours || 0),
        weekend: Boolean(d.weekend || p.dow === 0 || p.dow === 6),
        isPartial: Boolean(view.partial && idx === rawDays.length - 1),
      };
    });

    const firstDow = items[0].dow;
    const rawNumRows = Math.floor((firstDow + items.length - 1) / 7) + 1;
    const useWeekly = rawNumRows > MAX_DAY_ROWS;

    // 统一画幅网格边界（绝不越过 y=206 表头线与 y=628 图例上界）
    const gridTop = 216, gridH = 404;

    let slots = [];
    let numCols = 7;
    let numRows = rawNumRows;
    let monthOrder = [];
    let maxVal = 0;
    let peaks = [];
    let mainPeak = null;
    let hasZero = false;
    let headTitle = '这阵子的出活日历。';
    let peakSub = '';
    let topRightNote = '按每日工时定圆面积';
    let peakLegend = '最忙日';
    let partialLegend = '* 当日未完结';
    let weeklyTotalCount = 0;
    let stepWeeks = 1;

    if (!useWeekly) {
      maxVal = items.reduce((mx, it) => Math.max(mx, it.hours), 0);
      peaks = maxVal > 0 ? items.filter(it => Math.abs(it.hours - maxVal) < 0.05) : [];
      mainPeak = peaks[0] || items[items.length - 1];
      hasZero = items.some(it => it.hours <= 0);
      items.forEach(it => { if (!monthOrder.includes(it.monthKey)) monthOrder.push(it.monthKey); });
      slots = items.map((it, i) => ({
        col: (firstDow + i) % 7,
        row: Math.floor((firstDow + i) / 7),
        month: it.month,
        monthKey: it.monthKey,
        hours: it.hours,
        isPartial: it.isPartial,
        isPeak: maxVal > 0 && Math.abs(it.hours - maxVal) < 0.05,
        label: String(it.day),
        forceLabel: it.day === 1,
      }));
      numCols = 7;
      numRows = Math.max(1, rawNumRows);
      if (peaks.length > 1) {
        headTitle = `有 ${peaks.length} 天并列最忙。`;
      } else if (mainPeak && maxVal > 0) {
        headTitle = mainPeak.weekend
          ? `最忙的那天，偏偏是${mainPeak.weekday}。`
          : `最忙的那天，是${mainPeak.weekday}。`;
      }
      peakSub = peaks.length > 1
        ? `${mainPeak.month} 月 ${mainPeak.day} 日等 ${peaks.length} 天`
        : `${mainPeak.month} 月 ${mainPeak.day} 日 · ${mainPeak.weekday}`;
    } else {
      const built = buildWeeklyCircles(view, items);
      const cells = built.cells;
      stepWeeks = built.stepWeeks;
      weeklyTotalCount = cells.length;
      maxVal = cells.reduce((mx, it) => Math.max(mx, it.hours), 0);
      peaks = maxVal > 0 ? cells.filter(it => Math.abs(it.hours - maxVal) < 0.05) : [];
      mainPeak = peaks[0] || cells[cells.length - 1];
      hasZero = cells.some(it => it.hours <= 0);
      cells.forEach(it => { if (!monthOrder.includes(it.monthKey)) monthOrder.push(it.monthKey); });
      numCols = cells.length <= 24 ? 6 : (cells.length <= 42 ? 8 : 10);
      numRows = Math.max(1, Math.ceil(cells.length / numCols));
      slots = cells.map((it, i) => {
        const isMonthStart = i === 0 || cells[i - 1].monthKey !== it.monthKey;
        return {
          col: i % numCols,
          row: Math.floor(i / numCols),
          month: it.month,
          monthKey: it.monthKey,
          hours: it.hours,
          isPartial: it.isPartial,
          isPeak: maxVal > 0 && Math.abs(it.hours - maxVal) < 0.05,
          label: isMonthStart ? `${it.month}月` : '',
          forceLabel: isMonthStart,
        };
      });
      topRightNote = stepWeeks > 1 ? `按每 ${stepWeeks} 周工时定圆面积` : '按每周工时定圆面积';
      peakLegend = stepWeeks > 1 ? '最忙段' : '最忙周';
      partialLegend = stepWeeks > 1 ? '* 末段未完结' : '* 末周未完结';
      if (peaks.length > 1) {
        headTitle = stepWeeks > 1 ? `有 ${peaks.length} 段并列最忙。` : `有 ${peaks.length} 周并列最忙。`;
      } else if (mainPeak && maxVal > 0) {
        headTitle = stepWeeks > 1
          ? `最忙的一段，在 ${mainPeak.month} 月。`
          : `最忙的一周，在 ${mainPeak.month} 月。`;
      }
      peakSub = mainPeak ? k.dateRange(mainPeak.since, mainPeak.until) : k.dateRange(view.since, view.until);
    }

    const monthNumOf = mk => Number(String(mk).slice(5, 7)) || Number(mk) || 1;
    const monthColor = mk => (monthNumOf(mk) % 2 === 1
      ? {fill: c.dotA, ink: c.dotA_ink}
      : {fill: c.dotB, ink: c.dotB_ink});
    const crossYear = monthOrder.length > 1
      && String(monthOrder[0]).slice(0, 4) !== String(monthOrder[monthOrder.length - 1]).slice(0, 4);
    const spanYm = crossYear
      ? `${String(view.since || '').slice(0, 7).replace('-', '.')}–${String(view.until || '').slice(0, 7).replace('-', '.')}`
      : k.dateRange(view.since, view.until);

    const colW = span / numCols;
    // 严格按网格实际高度算行高，绝不把 rowH 钳成大于 gridH/numRows 导致溢出
    const rowH = Math.min(88, gridH / numRows);
    const usedH = rowH * numRows;
    const startY = gridTop + (gridH - usedH) / 2;
    const maxR = Math.min(
      numRows <= 2 ? 34 : 31,
      Math.max(6, Math.min(colW, rowH) * 0.42 - 1),
    );
    const minR = Math.max(3.5, maxR * 0.28);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m34">`,
      `<defs>${k.grainDef('m34-grain', c.ink, 0.028)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m34-grain)"/>`,

      // 顶栏眉
      k.text(view.label, lx, 50, {size: 13.5, weight: 700, fill: c.muted, width: 350, num: true}),
      k.text(topRightNote, rx, 50, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end', width: 155}),
      `<line x1="${lx}" y1="${64}" x2="${rx}" y2="${64}" stroke="${c.rule}" stroke-width="1.3"/>`,

      // 左标题 + 右峰值单点呼应
      k.text(headTitle, lx, 118, {size: 32, weight: 800, fill: c.ink, family: k.SERIF, width: 336}),
      k.text(peakSub, rx, 98, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 170, num: true}),
      k.numUnit(k.one(maxVal), '小时', rx, 138, {
        size: 34, unitSize: 15, weight: 900, unitWeight: 700, fill: c.accent, anchor: 'end', width: 170, dx: 5,
      }),
    ];

    // 表头：日历模式印日一二三四五六，超长周期按周聚合模式印周数与跨度说明
    const whY = 186;
    if (!useWeekly) {
      WEEKDAYS.forEach((wd, col) => {
        const cx = lx + col * colW + colW / 2;
        const isWknd = col === 0 || col === 6;
        out.push(k.text(wd, cx.toFixed(1), whY, {
          size: 14, weight: isWknd ? 800 : 700, fill: isWknd ? c.accent : c.muted, anchor: 'middle',
        }));
      });
    } else {
      const unitTxt = stepWeeks > 1 ? `按每 ${stepWeeks} 周合并 · 共 ${weeklyTotalCount} 格` : `按 7 天一格 · 共 ${weeklyTotalCount} 格`;
      out.push(
        k.text(unitTxt, lx, whY, {size: 13.5, weight: 700, fill: c.muted, width: 300, num: true}),
        k.text(spanYm, rx, whY, {size: 13, weight: 600, fill: c.muted, anchor: 'end', mono: true, width: 180}),
      );
    }
    out.push(`<line x1="${lx}" y1="${200}" x2="${rx}" y2="${200}" stroke="${c.rule}" stroke-width="1.2"/>`);

    // 面积比例圆点主体
    slots.forEach(s => {
      const cx = lx + s.col * colW + colW / 2;
      const cy = startY + s.row * rowH + rowH / 2;
      if (s.hours <= 0) {
        const zr = Math.max(4, maxR * 0.3);
        out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${zr.toFixed(1)}" fill="none" stroke="${c.zero_ring}" stroke-width="1.4"/>`);
        if (!useWeekly && zr >= 9) {
          out.push(k.text(s.label, cx.toFixed(1), (cy + 3.5).toFixed(1), {
            size: 9.5, minSize: 8, weight: 600, fill: c.muted, anchor: 'middle', mono: true,
          }));
        }
        return;
      }
      const r = s.isPeak
        ? maxR
        : Math.max(minR, Math.sqrt(s.hours / Math.max(maxVal, 0.001)) * maxR);
      const mc = s.isPeak ? {fill: c.peak, ink: c.peak_ink} : monthColor(s.monthKey);

      // 最忙圆外围 8 道克制星芒短线（外径随行距收敛，绝不碰上下界）
      if (s.isPeak) {
        const rayGap = Math.min(3.5, Math.max(1.8, r * 0.16));
        const rayLen = Math.min(5, Math.max(2.5, (rowH / 2 - r - rayGap) * 0.85));
        if (rayLen >= 2) {
          for (let a = 0; a < 8; a += 1) {
            const ang = (a * Math.PI) / 4;
            const r1 = r + rayGap;
            const r2 = r + rayGap + rayLen;
            out.push(
              `<line x1="${(cx + Math.cos(ang) * r1).toFixed(1)}" y1="${(cy + Math.sin(ang) * r1).toFixed(1)}"`
              + ` x2="${(cx + Math.cos(ang) * r2).toFixed(1)}" y2="${(cy + Math.sin(ang) * r2).toFixed(1)}"`
              + ` stroke="${c.peak}" stroke-width="1.6" stroke-linecap="round"/>`,
            );
          }
        }
      }
      if (s.isPartial) {
        out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(r + 2.8).toFixed(1)}" fill="none" stroke="${mc.fill}" stroke-width="1.3" stroke-dasharray="3 2.5"/>`);
      }
      out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${mc.fill}"/>`);

      if (!useWeekly) {
        if (s.isPeak || r >= 10.5 || s.forceLabel) {
          const fs = s.isPeak ? Math.min(16, Math.max(10.5, r * 0.56)) : Math.min(13.5, Math.max(9, r * 0.56));
          const dayTxt = s.isPartial ? `${s.label}*` : s.label;
          out.push(k.text(dayTxt, cx.toFixed(1), (cy + fs * 0.36).toFixed(1), {
            size: fs, minSize: 8.5, weight: s.isPeak ? 900 : 700, fill: mc.ink, anchor: 'middle', mono: true,
          }));
        }
      } else if (s.label && r >= 10) {
        const fs = Math.min(11.5, Math.max(8, r * 0.52));
        out.push(k.text(s.label, cx.toFixed(1), (cy + fs * 0.36).toFixed(1), {
          size: fs, minSize: 8, weight: s.isPeak ? 900 : 700, fill: mc.ink, anchor: 'middle', width: r * 1.75,
        }));
      }
    });

    // 图例条（超过 3 个月或跨年用两色「单月 / 双月」+ 起止年月；3 个月内直标月份）
    const legY = 646;
    let legX = lx;
    if (crossYear || monthOrder.length > 3) {
      for (const [col, label] of [[c.dotA, '单月'], [c.dotB, '双月']]) {
        out.push(
          `<circle cx="${legX + 5}" cy="${legY - 4}" r="5" fill="${col}"/>`,
          k.text(label, legX + 15, legY, {size: 12.5, weight: 700, fill: c.muted}),
        );
        legX += Math.ceil(k.measure(label, 12.5)) + 26;
      }
      if (!useWeekly && crossYear) {
        out.push(k.text(spanYm, legX, legY, {size: 12, weight: 600, fill: c.muted, mono: true}));
        legX += Math.ceil(k.measure(spanYm, 12)) + 16;
      }
    } else {
      monthOrder.forEach(mk => {
        const mc = monthColor(mk);
        const label = `${monthNumOf(mk)} 月`;
        out.push(
          `<circle cx="${legX + 5}" cy="${legY - 4}" r="5" fill="${mc.fill}"/>`,
          k.text(label, legX + 15, legY, {size: 12.5, weight: 700, fill: c.muted}),
        );
        legX += Math.ceil(k.measure(label, 12.5)) + 30;
      });
    }
    out.push(
      `<circle cx="${legX + 5}" cy="${legY - 4}" r="5" fill="${c.peak}"/>`,
      k.text(peakLegend, legX + 15, legY, {size: 12.5, weight: 700, fill: c.accent}),
    );
    legX += 72;
    if (hasZero && legX < rx - 70) {
      out.push(
        `<circle cx="${legX + 5}" cy="${legY - 4}" r="4.5" fill="none" stroke="${c.zero_ring}" stroke-width="1.4"/>`,
        k.text('无记录', legX + 15, legY, {size: 12.5, weight: 600, fill: c.muted}),
      );
      legX += 70;
    }
    if (view.partial) {
      out.push(k.text(partialLegend, rx, legY, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end'}));
    }

    // 底部非工时家族辅证与署名
    const comp = k.dedupCopy(view, ['hours']);
    const attendLine = m.active_days === m.days
      ? `${m.days} 天，天天都有活`
      : `${m.days} 天里 ${m.active_days} 天有活`;
    const subLine = comp.sub || (k.has(view, 'streak') ? `${attendLine} · 连跑第 ${m.streak} 天` : attendLine);
    out.push(
      `<line x1="${lx}" y1="${668}" x2="${rx}" y2="${668}" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.text(comp.title, lx, 702, {size: 19, weight: 800, fill: c.ink, family: k.SERIF, width: span}),
      k.text(k.spaced(subLine), lx, 728, {size: 13.5, weight: 600, fill: c.muted, width: span, num: true}),
      `<line x1="${lx}" y1="${744}" x2="${rx}" y2="${744}" stroke="${c.rule}" stroke-width="1"/>`,
      k.text(cutTxt || k.dateRange(view.since, view.until), lx, 778, {size: 13, weight: 600, fill: c.muted, width: 250, mono: !cutTxt}),
      k.text(hidden ? '匿名记录' : view.owner.name, rx - 52, 778, {size: 16.5, weight: 800, fill: c.ink, anchor: 'end', width: 185}),
      k.seal(view.owner, rx - 40, 752, 40, c.accent),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m34', render, {palettes: PALETTES, heroFamilies: ['hours'], requires: ['multi_day'], minDays: 2, series: 'data'});
})(typeof window !== 'undefined' ? window : globalThis);
