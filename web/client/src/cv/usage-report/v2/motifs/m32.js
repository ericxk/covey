// m32 极简撕页日历：红色双孔顶条 + 超大日期主字 + 每日宜忌式实绩摘录。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典朱红', backdrop: '#E2E0D8', shadow: '#C4C1B6', paper: '#FFFFFF', ink: '#171717', muted: '#5D5A52', band: '#C72A1E', band_ink: '#FFFFFF', noteBg: '#F7F5F0', rule: '#E4E2DC'},
    {name: '藏青金墨', backdrop: '#D8DFE6', shadow: '#B7C3CF', paper: '#FFFFFF', ink: '#142033', muted: '#4D5B6E', band: '#183B73', band_ink: '#FFFFFF', noteBg: '#F3F6FA', rule: '#DCE3EC'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 42, py = 32, pw = 516, ph = 756, lx = 78, rx = 522, span = rx - lx;
    const isDaily = view.period === 'daily';
    const [yr, mo, dy] = String(view.until || '2026-01-01').split('-');
    const daysArr = view.series.days || [];
    const lastWk = daysArr.length ? daysArr[daysArr.length - 1].weekday : '';
    const monthLine = isDaily
      ? `${yr} 年 ${Number(mo)} 月${lastWk ? ` · ${lastWk}` : ''}`
      : `${yr} 年 · ${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    const bigGlyph = isDaily ? String(Number(dy)) : String(m.days);
    const cards = k.cards(view).slice(0, 3);
    const items = k.buckets(view, 12);
    const maxV = Math.max(...items.map(x => x.value), 0.001);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m32">`,
      `<defs><clipPath id="m32-clip"><rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="4"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${px + 6}" y="${py + 10}" width="${pw}" height="${ph}" rx="4" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<g clip-path="url(#m32-clip)">`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="${c.paper}"/>`,
      // 顶部装订条 + 双圆打孔
      `<rect x="${px}" y="${py}" width="${pw}" height="58" fill="${c.band}"/>`,
      `<circle cx="${px + 206}" cy="${py + 29}" r="7" fill="${c.backdrop}"/>`,
      `<circle cx="${px + pw - 206}" cy="${py + 29}" r="7" fill="${c.backdrop}"/>`,
      k.text(isDaily ? 'COVEY 每日一页' : 'COVEY 每周一页', lx, py + 35, {size: 14.5, weight: 700, fill: c.band_ink, width: 145}),
      k.text(view.label, rx, py + 35, {size: 14, weight: 700, fill: c.band_ink, anchor: 'end', width: 195, num: true}),
    ];

    // 年月与人物行
    out.push(
      k.text(monthLine, lx, py + 104, {size: 19, weight: 700, fill: c.ink, width: 255}),
      k.seal(view.owner, rx - 34, py + 76, 34, c.band),
      view.owner.name ? k.text(view.owner.name, rx - 44, py + 101, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 140}) : '',
      `<line x1="${lx}" y1="${py + 122}" x2="${rx}" y2="${py + 122}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 左侧超大日期字 + 右侧工时与折算
    out.push(
      k.text(bigGlyph, lx - 6, py + 294, {size: 158, weight: 900, fill: c.band, track: -6, num: true, width: 200}),
      !isDaily ? k.text('天汇总', lx + 114, py + 290, {size: 20, weight: 700, fill: c.band}) : '',
      k.text(isDaily ? '当日 AI 干活' : `近 ${m.days} 天 AI 干活`, rx, py + 178, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
      k.text(`${k.one(m.hours)} 小时`, rx, py + 236, {size: 44, weight: 800, fill: c.ink, anchor: 'end', width: 235, track: -1.5, num: true}),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, rx, py + 268, {size: 17.5, weight: 700, fill: c.band, anchor: 'end', width: 235, num: true}),
      k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `共 ${m.active_days} 天活跃`, rx, py + 296, {size: 13, fill: c.muted, anchor: 'end', width: 235}),
      `<line x1="${lx}" y1="${py + 324}" x2="${rx}" y2="${py + 324}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    // 每日宜忌式实绩摘录卡 + 迷你节奏条
    const ny = py + 348, nh = 196;
    out.push(
      `<rect x="${lx}" y="${ny}" width="${span}" height="${nh}" fill="${c.noteBg}"/>`,
      `<line x1="${lx}" y1="${ny}" x2="${rx}" y2="${ny}" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="${ny + nh}" x2="${rx}" y2="${ny + nh}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(isDaily ? '今日宜忌 · 实绩摘录' : '本期宜忌 · 实绩摘录', lx + 20, ny + 32, {size: 13, weight: 700, fill: c.muted}),
      k.text(k.headline(view), lx + 20, ny + 68, {size: 20, weight: 700, fill: c.ink, family: k.SERIF, width: span - 40}),
      k.lines(k.subline(view), lx + 20, ny + 98, 23, {size: 14.5, fill: c.muted, width: span - 40, maxLines: 2}),
    );
    const barW = span - 40, step = barW / Math.max(1, items.length);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(5, (it.value / maxV) * 32) : 2;
      out.push(`<rect x="${(lx + 20 + idx * step).toFixed(1)}" y="${(ny + nh - 18 - bh).toFixed(1)}" width="${Math.max(6, step - 5).toFixed(1)}" height="${bh.toFixed(1)}" fill="${idx === pk ? c.band : c.ink}" fill-opacity="${it.value > 0 ? 0.85 : 0.2}"/>`);
    });

    // 底部三栏实绩
    const gy = py + 576;
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, gy + 12, {size: 12, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, gy + 46, {size: 23, weight: 800, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, gy + 68, {size: 11.5, fill: c.muted, width: colW - 8}),
      );
    });

    // 日历页脚
    out.push(
      `<line x1="${lx}" y1="${py + 688}" x2="${rx}" y2="${py + 688}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(k.toolsLine(view) || 'Covey 个人战报 · 撕页日历', lx, py + 722, {size: 12, weight: 700, fill: c.muted, width: 270}),
      k.text(view.footnote || view.date_key, rx, py + 722, {size: 12, weight: 700, fill: c.muted, anchor: 'end', width: 165, mono: !view.footnote}),
      '</g></svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m32', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
