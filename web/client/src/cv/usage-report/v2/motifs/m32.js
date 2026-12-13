// m32 极简撕页日历：红色双孔顶条（打孔独占顶行防压字）+ 超大日期/最忙日主字 + 带刻度节奏条。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典朱红', backdrop: '#E2E0D8', shadow: '#C4C1B6', paper: '#FFFFFF', ink: '#171717', muted: '#5D5A52', band: '#C72A1E', band_ink: '#FFFFFF', noteBg: '#F7F5F0', rule: '#E4E2DC'},
    {name: '藏青金墨', backdrop: '#D8DFE6', shadow: '#B7C3CF', paper: '#FFFFFF', ink: '#142033', muted: '#4D5B6E', band: '#183B73', band_ink: '#FFFFFF', noteBg: '#F3F6FA', rule: '#DCE3EC'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 42, py = 28, pw = 516, ph = 764, lx = 76, rx = 524, span = rx - lx;
    const isDaily = view.period === 'daily';
    const focusIso = isDaily ? String(view.until || '2026-01-01') : String((m.best_day && m.best_day.date) || view.until || '2026-01-01');
    const [yr, mo, dy] = focusIso.split('-');
    const daysArr = view.series.days || [];
    const lastWk = daysArr.length ? daysArr[daysArr.length - 1].weekday : '';
    const monthLine = isDaily
      ? `${yr} 年 ${Number(mo)} 月${lastWk ? ` · ${lastWk}` : ''}`
      : `${yr} 年 · ${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    const bigGlyph = String(Number(dy));
    const cards = k.cards(view).slice(0, 3);
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m32">`,
      `<defs><clipPath id="m32-clip"><rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="4"/></clipPath>${k.hatchDef('m32-hatch', c.ink, 0.45, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${px + 6}" y="${py + 10}" width="${pw}" height="${ph}" rx="4" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<g clip-path="url(#m32-clip)">`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="${c.paper}"/>`,
      // 顶部装订条：双圆装订孔独占上行，文字放安全下行，绝不压孔
      `<rect x="${px}" y="${py}" width="${pw}" height="74" fill="${c.band}"/>`,
      `<circle cx="${px + 186}" cy="${py + 19}" r="7" fill="${c.backdrop}"/>`,
      `<circle cx="${px + pw - 186}" cy="${py + 19}" r="7" fill="${c.backdrop}"/>`,
      `<line x1="${lx}" y1="${py + 34}" x2="${rx}" y2="${py + 34}" stroke="${c.band_ink}" stroke-opacity="0.24" stroke-width="1"/>`,
      k.text(isDaily ? 'COVEY 每日一页' : 'COVEY 每周一页', lx, py + 58, {size: 14.5, weight: 700, fill: c.band_ink, width: 170}),
      k.text(view.label, rx, py + 58, {size: 14.5, weight: 700, fill: c.band_ink, anchor: 'end', width: 255, num: true}),
    ];

    // 年月与人物行
    out.push(
      k.text(monthLine, lx, py + 114, {size: 19, weight: 700, fill: c.ink, width: 255}),
      k.seal(view.owner, rx - 34, py + 86, 34, c.band),
      view.owner.name ? k.text(view.owner.name, rx - 44, py + 111, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 145}) : '',
      `<line x1="${lx}" y1="${py + 132}" x2="${rx}" y2="${py + 132}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 左侧超大日期字（周报翻到最忙那一页）+ 右侧工时与折算
    out.push(
      !isDaily ? k.text(`本周最忙日 · ${m.best_day.weekday || ''}`, lx, py + 158, {size: 13.5, weight: 700, fill: c.band, width: 195}) : '',
      k.text(bigGlyph, lx - 6, isDaily ? py + 294 : py + 282, {size: isDaily ? 148 : 122, weight: 900, fill: c.band, track: -5, num: true, width: 195}),
      !isDaily ? k.text(`当日 ${k.one(m.best_day.hours)} 小时`, lx, py + 318, {size: 14, weight: 700, fill: c.muted, width: 195}) : '',
      k.text(isDaily ? '当日 AI 干活' : `近 ${m.days} 天累计`, rx, py + 182, {size: 14, weight: 700, fill: c.muted, anchor: 'end'}),
      k.numUnit(k.one(m.hours), '小时', rx, py + 240, {
        size: 46, unitSize: 20, weight: 800, unitWeight: 700, fill: c.ink, anchor: 'end', width: 245, track: -1.5, dx: 7,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, rx, py + 274, {size: 18, weight: 700, fill: c.band, anchor: 'end', width: 245, num: true}),
      k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `共 ${m.active_days} 天活跃`, rx, py + 302, {size: 14, fill: c.muted, anchor: 'end', width: 245}),
      `<line x1="${lx}" y1="${py + 332}" x2="${rx}" y2="${py + 332}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    // 每日宜忌式实绩摘录卡 + 带刻度节奏条
    const ny = py + 352, nh = 204;
    out.push(
      `<rect x="${lx}" y="${ny}" width="${span}" height="${nh}" fill="${c.noteBg}"/>`,
      `<line x1="${lx}" y1="${ny}" x2="${rx}" y2="${ny}" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="${ny + nh}" x2="${rx}" y2="${ny + nh}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(isDaily ? '今日实绩摘录' : '本期实绩摘录', lx + 20, ny + 30, {size: 13.5, weight: 700, fill: c.muted}),
      k.text(k.headline(view), lx + 20, ny + 64, {size: 21, weight: 700, fill: c.ink, family: k.SERIF, width: span - 40}),
      k.lines(k.subline(view), lx + 20, ny + 94, 22, {size: 14.5, fill: c.muted, width: span - 40, maxLines: 2}),
    );
    const barW = span - 40, step = barW / Math.max(1, items.length), bw = Math.min(40, step - 8);
    const baseY = ny + nh - 26;
    out.push(`<line x1="${lx + 20}" y1="${baseY}" x2="${lx + 20 + barW}" y2="${baseY}" stroke="${c.rule}" stroke-width="1.2"/>`);
    items.forEach((it, idx) => {
      const bx = lx + 20 + idx * step + (step - bw) / 2;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 12}" width="${bw.toFixed(1)}" height="12" fill="url(#m32-hatch)" stroke="${c.muted}" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(5, (it.value / maxV) * 38);
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m32-hatch)" stroke="${c.ink}" stroke-width="1.5"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${idx === pk ? c.band : c.ink}" fill-opacity="${idx === pk ? 1 : 0.82}"/>`);
        }
      }
      const tick = isDaily ? it.short : (it.isPartial ? `${it.short}*` : it.short);
      out.push(k.text(tick, (bx + bw / 2).toFixed(1), baseY + 17, {size: 12.5, weight: 700, fill: c.muted, anchor: 'middle', mono: isDaily}));
    });

    // 底部三栏实绩
    const gy = py + 584;
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, gy + 12, {size: 13.5, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, gy + 46, {size: 24, weight: 800, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, gy + 70, {size: 13, fill: c.muted, width: colW - 8}),
      );
    });

    // 日历页脚
    out.push(
      `<line x1="${lx}" y1="${py + 694}" x2="${rx}" y2="${py + 694}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(k.toolsLine(view) || 'Covey 个人战报 · 撕页日历', lx, py + 728, {size: 13.5, weight: 700, fill: c.muted, width: 265}),
      k.text(cutTxt || view.date_key, rx, py + 728, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 175, mono: !cutTxt}),
      '</g></svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m32', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
