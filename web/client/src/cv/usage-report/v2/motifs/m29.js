// m29 气象火力年鉴：晴朗蓝白年鉴卡 + 实测火力折线与 0–24 点完整刻度（周日未完结虚线区分）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '晴朗蓝橙', paper: '#F4F7FB', card: '#FFFFFF', ink: '#14233C', muted: '#4E607A', band: '#1B56C4', band_ink: '#FFFFFF', accent: '#C45312', sun: '#F27B29', area: '#DCE8FA', rule: '#D5E0F0'},
    {name: '暖杏松绿', paper: '#F7F5EE', card: '#FFFFFF', ink: '#172E28', muted: '#4D615B', band: '#176653', band_ink: '#FFFFFF', accent: '#BD4B19', sun: '#E68A32', area: '#DCEEE8', rule: '#D1DFDA'},
  ];

  function weatherEmblem(cx, cy, isNightHeavy, c) {
    if (isNightHeavy) {
      return `<g transform="translate(${cx},${cy})">`
        + `<circle cx="0" cy="0" r="30" fill="${c.band}"/>`
        + `<circle cx="12" cy="-8" r="24" fill="${c.paper}"/>`
        + `<polygon points="22,-22 25,-14 33,-11 25,-8 22,0 19,-8 11,-11 19,-14" fill="${c.sun}"/>`
        + `<circle cx="30" cy="14" r="3.5" fill="${c.sun}"/>`
        + '</g>';
    }
    const rays = [[0, -40, 0, -32], [0, 32, 0, 40], [-40, 0, -32, 0], [32, 0, 40, 0],
      [-28, -28, -22, -22], [22, 22, 28, 28], [28, -28, 22, -22], [-22, 22, -28, 28]];
    return `<g transform="translate(${cx},${cy})">`
      + `<circle cx="0" cy="0" r="25" fill="${c.sun}"/>`
      + rays.map(([x1, y1, x2, y2]) => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${c.sun}" stroke-width="4" stroke-linecap="round"/>`).join('')
      + '</g>';
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const lx = 38, rx = 562, span = rx - lx;
    const isNightHeavy = k.has(view, 'night_hours') && m.hours > 0 && (m.night_hours / m.hours) >= 0.3;
    const cards = k.cards(view).slice(0, 3);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);

    // 实测折线点集（不插值未到来时段，周日未完结用虚线段）
    const chX = lx, chY = 310, chW = span, chH = 240;
    const plotL = 24, plotR = chW - 24, baseY = 196, topH = 120;
    const raw = isDaily ? (view.series.hourly || new Array(24).fill(0)) : (view.series.days || []).map(d => d.hours);
    const maxV = Math.max(...raw, 0);
    const yCap = Math.max(maxV, 0.001);
    const pkIdx = raw.reduce((best, cur, i) => (cur > raw[best] ? i : best), 0);
    const xOf = i => (raw.length <= 1 ? (plotL + plotR) / 2 : plotL + (i / (raw.length - 1)) * (plotR - plotL));
    const yOf = v => baseY - (v / yCap) * topH;

    const solidPts = [];
    let partialPair = null;
    raw.forEach((v, i) => {
      const future = Boolean(isDaily && view.partial && i >= Math.ceil(cut) && cut < 24);
      if (future) return;
      const pt = [xOf(i), yOf(v)];
      if (!isDaily && view.partial && i === raw.length - 1 && solidPts.length) {
        partialPair = [solidPts[solidPts.length - 1], pt];
      } else {
        solidPts.push(pt);
      }
    });
    const lineD = solidPts.length >= 2 ? solidPts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ') : '';
    const areaD = solidPts.length >= 2
      ? `${lineD} L ${solidPts[solidPts.length - 1][0].toFixed(1)} ${baseY} L ${solidPts[0][0].toFixed(1)} ${baseY} Z`
      : '';
    const pkPt = [xOf(pkIdx), yOf(raw[pkIdx] || 0)];
    const pkLabel = isDaily
      ? `${k.pad2(pkIdx)}–${k.pad2(pkIdx + 1)} 点峰顶 ${k.one(raw[pkIdx] || 0)} 小时`
      : `${(view.series.days[pkIdx] || {weekday: '当日'}).weekday}峰顶 ${k.one(raw[pkIdx] || 0)} 小时`;

    const statusTag = isNightHeavy ? '火力实况 · 凌晨持续在跑' : (isDaily ? '今日火力实况 · 晴朗推进' : `近 ${m.days} 天火力实况`);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m29">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 32, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, rx: 6, maxW: 310, num: true}).svg,
      k.seal(view.owner, 526, 31, 36, c.band),
      view.owner.name ? k.text(view.owner.name, 516, 57, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 150}) : '',
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.band}" stroke-width="2"/>`,

      // 实况主角 + 太阳/新月图标（tspan 同基线紧排）
      k.text(statusTag, lx, 126, {size: 14.5, weight: 700, fill: c.band, width: 390}),
      k.numUnit(k.one(m.hours), '小时', lx - 2, 224, {
        size: 86, unitSize: 28, weight: 800, unitWeight: 700, fill: c.ink, width: 410, track: -3, dx: 10,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日 · ${k.headline(view)}`, lx, 268, {size: 19, weight: 700, fill: c.accent, width: span}),
      weatherEmblem(508, 174, isNightHeavy, c),

      // 白色曲线年鉴卡
      `<g transform="translate(${chX},${chY})">`,
      `<rect width="${chW}" height="${chH}" rx="14" fill="${c.card}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(isDaily ? '24 小时出力实测折线' : `近 ${m.days} 天每日出力折线`, 20, 32, {size: 13.5, weight: 700, fill: c.muted, width: 230}),
      k.text(pkLabel, chW - 20, 32, {size: 13.5, weight: 700, fill: c.accent, anchor: 'end', width: 255, num: true}),
      `<line x1="${plotL}" y1="${baseY}" x2="${plotR}" y2="${baseY}" stroke="${c.rule}" stroke-width="1.2"/>`,
      areaD ? `<path d="${areaD}" fill="${c.area}"/>` : '',
      lineD ? `<path d="${lineD}" fill="none" stroke="${c.band}" stroke-width="3" stroke-linejoin="round"/>` : '',
      partialPair
        ? `<line x1="${partialPair[0][0].toFixed(1)}" y1="${partialPair[0][1].toFixed(1)}" x2="${partialPair[1][0].toFixed(1)}" y2="${partialPair[1][1].toFixed(1)}" stroke="${c.band}" stroke-width="2.4" stroke-dasharray="5 4"/>`
          + `<circle cx="${partialPair[1][0].toFixed(1)}" cy="${partialPair[1][1].toFixed(1)}" r="5" fill="${c.card}" stroke="${c.band}" stroke-width="2.2"/>`
        : '',
      maxV > 0 ? `<circle cx="${pkPt[0].toFixed(1)}" cy="${pkPt[1].toFixed(1)}" r="6.5" fill="${c.sun}" stroke="${c.card}" stroke-width="2.5"/>` : '',
    ];
    if (isDaily) {
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? plotL : anc === 'end' ? plotR : xOf(hr);
        out.push(k.text(lbl, tx.toFixed(1), chH - 14, {size: 12.5, weight: 600, fill: c.muted, anchor: anc, mono: true}));
      });
    } else {
      (view.series.days || []).forEach((d, idx) => {
        const tx = xOf(idx);
        const lbl = view.partial && idx === raw.length - 1 ? `${d.weekday}*` : d.weekday;
        out.push(k.text(lbl, tx.toFixed(1), chH - 14, {size: 13, weight: idx === pkIdx ? 700 : 600, fill: idx === pkIdx ? c.accent : c.muted, anchor: 'middle'}));
      });
    }
    out.push('</g>');

    // 三栏气象指标
    out.push(
      `<line x1="${lx}" y1="584" x2="${rx}" y2="584" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="706" x2="${rx}" y2="706" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 618, {size: 13.5, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 656, {size: 26, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 682, {size: 13, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚（放宽右侧截止时间槽宽防截断）
    out.push(
      k.lines(`“${k.subline(view)}”`, lx, 744, 20, {size: 13.5, weight: 600, fill: c.muted, width: 325, maxLines: 2}),
      k.text(cutTxt || 'COVEY ALMANAC', rx, 756, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 185, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m29', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
