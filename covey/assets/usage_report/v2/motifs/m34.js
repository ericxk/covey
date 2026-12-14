// m34 周六的红圈：按星期对齐的面积比例圆点日历，用唯一朱红圈与星芒标出本期最忙的一天（兼容 7/30/90 天与全部）。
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

  function parseIso(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
    if (!m) return {year: 2026, month: 1, day: 1, dow: 0};
    const year = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
    const dow = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
    return {year, month, day, dow};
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
        day: p.day,
        dow: p.dow,
        hours: Number(d.hours || 0),
        weekend: Boolean(d.weekend || p.dow === 0 || p.dow === 6),
        isPartial: Boolean(view.partial && idx === rawDays.length - 1),
      };
    });

    const maxVal = items.reduce((mx, it) => Math.max(mx, it.hours), 0);
    const peaks = maxVal > 0 ? items.filter(it => Math.abs(it.hours - maxVal) < 0.05) : [];
    const mainPeak = peaks[0] || items[items.length - 1];
    const hasZero = items.some(it => it.hours <= 0);

    // 按出现顺序给月份分配交替双色，保证跨月边界一眼可辨
    const monthOrder = [];
    items.forEach(it => {
      if (!monthOrder.includes(it.month)) monthOrder.push(it.month);
    });
    const monthColor = mo => (monthOrder.indexOf(mo) % 2 === 0
      ? {fill: c.dotA, ink: c.dotA_ink}
      : {fill: c.dotB, ink: c.dotB_ink});

    // 日历网格排布（严格按周日到周六列对齐，自适应 7/30/59/90 天行数）
    const firstDow = items[0].dow;
    const slots = items.map((it, i) => ({
      it,
      col: (firstDow + i) % 7,
      row: Math.floor((firstDow + i) / 7),
    }));
    const numRows = slots.reduce((mx, s) => Math.max(mx, s.row + 1), 1);

    const gridTop = 216, gridH = 408;
    const colW = span / 7;
    const rawRowH = Math.floor(gridH / numRows);
    const rowH = Math.min(88, Math.max(28, rawRowH));
    const usedH = rowH * numRows;
    const startY = gridTop + Math.round((gridH - usedH) / 2);
    const maxR = Math.min(numRows <= 2 ? 34 : 31, Math.max(10, Math.floor(Math.min(colW, rowH) * 0.44)));
    const minR = Math.max(5, Math.round(maxR * 0.28));

    let headTitle = '这阵子的出活日历。';
    if (peaks.length > 1) {
      headTitle = `有 ${peaks.length} 天并列最忙。`;
    } else if (mainPeak && maxVal > 0) {
      headTitle = mainPeak.weekend
        ? `最忙的那天，偏偏是${mainPeak.weekday}。`
        : `最忙的那天，是${mainPeak.weekday}。`;
    }
    const peakSub = peaks.length > 1
      ? `${mainPeak.month} 月 ${mainPeak.day} 日等 ${peaks.length} 天`
      : `${mainPeak.month} 月 ${mainPeak.day} 日 · ${mainPeak.weekday}`;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m34">`,
      `<defs>${k.grainDef('m34-grain', c.ink, 0.028)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m34-grain)"/>`,

      // 顶栏眉
      k.text(view.label, lx, 50, {size: 13.5, weight: 700, fill: c.muted, width: 370, num: true}),
      k.text('按每日工时定圆面积', rx, 50, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end'}),
      `<line x1="${lx}" y1="${64}" x2="${rx}" y2="${64}" stroke="${c.rule}" stroke-width="1.3"/>`,

      // 左标题 + 右峰值单点呼应
      k.text(headTitle, lx, 118, {size: 32, weight: 800, fill: c.ink, family: k.SERIF, width: 336}),
      k.text(peakSub, rx, 98, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 170, num: true}),
      k.numUnit(k.one(maxVal), '小时', rx, 138, {
        size: 34, unitSize: 15, weight: 900, unitWeight: 700, fill: c.accent, anchor: 'end', width: 170, dx: 5,
      }),
    ];

    // 星期表头（日 一 二 三 四 五 六）
    const whY = 186;
    WEEKDAYS.forEach((wd, col) => {
      const cx = lx + col * colW + colW / 2;
      const isWknd = col === 0 || col === 6;
      out.push(k.text(wd, cx.toFixed(1), whY, {
        size: 14, weight: isWknd ? 800 : 700, fill: isWknd ? c.accent : c.muted, anchor: 'middle',
      }));
    });
    out.push(`<line x1="${lx}" y1="${200}" x2="${rx}" y2="${200}" stroke="${c.rule}" stroke-width="1.2"/>`);

    // 面积比例圆点日历主体
    slots.forEach(({it, col, row}) => {
      const cx = lx + col * colW + colW / 2;
      const cy = startY + row * rowH + rowH / 2;
      const isPeak = maxVal > 0 && Math.abs(it.hours - maxVal) < 0.05;
      if (it.hours <= 0) {
        const zr = Math.max(5, Math.round(maxR * 0.3));
        out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${zr}" fill="none" stroke="${c.zero_ring}" stroke-width="1.4"/>`);
        if (zr >= 9) {
          out.push(k.text(String(it.day), cx.toFixed(1), (cy + 3.5).toFixed(1), {
            size: 9.5, minSize: 8, weight: 600, fill: c.muted, anchor: 'middle', mono: true,
          }));
        }
        return;
      }
      const r = isPeak
        ? maxR
        : Math.max(minR, Math.sqrt(it.hours / Math.max(maxVal, 0.001)) * maxR);
      const mc = isPeak ? {fill: c.peak, ink: c.peak_ink} : monthColor(it.month);

      // 最忙日朱红圆外围 8 道克制星芒短线
      if (isPeak) {
        for (let a = 0; a < 8; a += 1) {
          const ang = (a * Math.PI) / 4;
          const r1 = r + 3.5;
          const r2 = r + 8.5;
          out.push(
            `<line x1="${(cx + Math.cos(ang) * r1).toFixed(1)}" y1="${(cy + Math.sin(ang) * r1).toFixed(1)}"`
            + ` x2="${(cx + Math.cos(ang) * r2).toFixed(1)}" y2="${(cy + Math.sin(ang) * r2).toFixed(1)}"`
            + ` stroke="${c.peak}" stroke-width="1.8" stroke-linecap="round"/>`,
          );
        }
      }
      if (it.isPartial) {
        out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(r + 3.2).toFixed(1)}" fill="none" stroke="${mc.fill}" stroke-width="1.3" stroke-dasharray="3 2.5"/>`);
      }
      out.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${mc.fill}"/>`);

      // 圆够大或是最忙日时印日期号，过密时只保最忙日与月初不糊字
      if (isPeak || r >= 10.5 || it.day === 1) {
        const fs = isPeak ? Math.min(16, Math.max(10.5, r * 0.56)) : Math.min(13.5, Math.max(9, r * 0.56));
        const dayTxt = it.isPartial ? `${it.day}*` : String(it.day);
        out.push(k.text(dayTxt, cx.toFixed(1), (cy + fs * 0.36).toFixed(1), {
          size: fs, minSize: 8.5, weight: isPeak ? 900 : 700, fill: mc.ink, anchor: 'middle', mono: true,
        }));
      }
    });

    // 图例条（月份 + 最忙日 + 无记录/未完结按实展示）
    const legY = 646;
    let legX = lx;
    monthOrder.slice(-3).forEach(mo => {
      const mc = monthColor(mo);
      const label = `${mo} 月`;
      out.push(
        `<circle cx="${legX + 5}" cy="${legY - 4}" r="5" fill="${mc.fill}"/>`,
        k.text(label, legX + 15, legY, {size: 12.5, weight: 700, fill: c.muted}),
      );
      legX += Math.ceil(k.measure(label, 12.5)) + 30;
    });
    out.push(
      `<circle cx="${legX + 5}" cy="${legY - 4}" r="5" fill="${c.peak}"/>`,
      k.text('最忙日', legX + 15, legY, {size: 12.5, weight: 700, fill: c.accent}),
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
      out.push(k.text('* 当日未完结', rx, legY, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end'}));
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

  root.CoveyReport.register('m34', render, {palettes: PALETTES, heroFamilies: ['hours']});
})(typeof window !== 'undefined' ? window : globalThis);
