// m27 合成器示波器：音频硬件面板 + 深色示波屏画真实实测工时波形（移除假正弦载波，带量程与峰值游标）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '硬件灰橘屏', paper: '#ECEEE9', ink: '#151614', muted: '#525650', band: '#C64116', band_ink: '#FFFFFF', screen: '#141614', scrBorder: '#2C302B', scrGrid: '#262B26', scrMuted: '#A7B1A4', wave: '#F05A28', env: '#53C28B'},
    {name: '冷银绿示波', paper: '#E8ECEC', ink: '#141D1D', muted: '#4A5959', band: '#176653', band_ink: '#FFFFFF', screen: '#111918', scrBorder: '#263634', scrGrid: '#202E2C', scrMuted: '#A0B3AF', wave: '#4CD69B', env: '#F0AE42'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const lx = 36, rx = 564, span = rx - lx;
    const rawSeries = isDaily
      ? (view.series.hourly || new Array(24).fill(0))
      : ((view.series.days || []).length ? view.series.days.map(d => d.hours) : [0]);
    const cut = k.cutoffHour(view).decimal;
    const rawMax = Math.max(...rawSeries, 0);
    const yCap = k.niceCeil(rawMax, isDaily ? 2 : 10);
    let pkIdx = 0;
    rawSeries.forEach((v, i) => { if (v > rawSeries[pkIdx]) pkIdx = i; });
    const pkVal = Number(rawSeries[pkIdx] || 0);
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);

    // 示波屏真实坐标：0 基线在底，纵轴 0 — yCap 小时，绝不画假正弦波
    const sx = lx, sy = 104, sw = span, sh = 290;
    const plotL = 56, plotR = sw - 22, plotT = 56, plotB = sh - 44;
    const plotW = plotR - plotL, plotH = plotB - plotT;
    const nPts = rawSeries.length;
    const xOf = i => (nPts <= 1 ? plotL + plotW / 2 : plotL + (i / (nPts - 1)) * plotW);
    const yOf = v => plotB - (Math.max(0, v) / yCap) * plotH;

    const validPts = [];
    const partialSeg = [];
    rawSeries.forEach((v, i) => {
      const future = Boolean(isDaily && view.partial && i >= Math.ceil(cut) && cut < 24);
      if (future) return;
      const pt = [xOf(i), yOf(v), i, v];
      if (!isDaily && view.partial && i === nPts - 1 && validPts.length) {
        partialSeg.push(validPts[validPts.length - 1], pt);
      } else {
        validPts.push(pt);
      }
    });
    const lineD = validPts.map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const areaD = validPts.length >= 2
      ? `${lineD} L ${validPts[validPts.length - 1][0].toFixed(1)} ${plotB} L ${validPts[0][0].toFixed(1)} ${plotB} Z`
      : '';
    const pkX = xOf(pkIdx), pkY = yOf(pkVal);
    const pkLbl = isDaily
      ? `${k.pad2(pkIdx)}–${k.pad2(pkIdx + 1)} 点 · ${k.one(pkVal)} 小时`
      : `${(view.series.days[pkIdx] || {}).weekday || ''} · ${k.one(pkVal)} 小时`;
    const pkAnc = pkX > sw - 150 ? 'end' : pkX < 140 ? 'start' : 'middle';
    const pkTx = pkAnc === 'end' ? pkX - 8 : pkAnc === 'start' ? pkX + 8 : pkX;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m27">`,
      `<defs>${k.hatchDef('m27-hatch', c.scrMuted, 0.35, 8)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.text(isDaily ? 'COVEY OP-24 示波器' : 'COVEY OP-7D 示波器', lx, 62, {size: 20, weight: 700, fill: c.ink, mono: true, track: 1}),
      k.badge(view.label, rx, 36, {h: 30, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, rx: 4, align: 'right', maxW: 255, num: true}).svg,
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.ink}" stroke-width="2"/>`,

      // 黑色示波窗
      `<g transform="translate(${sx},${sy})">`,
      `<rect width="${sw}" height="${sh}" rx="10" fill="${c.screen}" stroke="${c.scrBorder}" stroke-width="2"/>`,
      k.text(isDaily ? 'CH1 · 24 小时实测工时' : `CH1 · 近 ${m.days} 天每日工时`, 20, 32, {size: 13, weight: 700, fill: c.scrMuted}),
      k.text(`量程 0–${k.one(yCap)} 小时`, sw - 20, 32, {size: 13, weight: 700, fill: c.wave, anchor: 'end', num: true}),
      // 纵轴刻度线与读数（0、中间值、上限）
      `<line x1="${plotL}" y1="${plotB}" x2="${plotR}" y2="${plotB}" stroke="#3E473E" stroke-width="1.4"/>`,
      `<line x1="${plotL}" y1="${(plotT + plotB) / 2}" x2="${plotR}" y2="${(plotT + plotB) / 2}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="${plotL}" y1="${plotT}" x2="${plotR}" y2="${plotT}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      k.text(`${k.one(yCap)}`, plotL - 8, plotT + 4, {size: 12, fill: c.scrMuted, anchor: 'end', mono: true}),
      k.text(`${k.one(yCap / 2)}`, plotL - 8, (plotT + plotB) / 2 + 4, {size: 12, fill: c.scrMuted, anchor: 'end', mono: true}),
      k.text('0', plotL - 8, plotB + 4, {size: 12, fill: c.scrMuted, anchor: 'end', mono: true}),
    ];

    // 未到来时段阴影（日报 live 时）
    if (isDaily && view.partial && cut < 24) {
      const cutX = plotL + (Math.min(23, Math.ceil(cut)) / 23) * plotW;
      out.push(`<rect x="${cutX.toFixed(1)}" y="${plotT}" width="${Math.max(4, plotR - cutX).toFixed(1)}" height="${plotH}" fill="url(#m27-hatch)"/>`);
    }
    if (areaD) out.push(`<path d="${areaD}" fill="${c.wave}" fill-opacity="0.16"/>`);
    if (lineD) out.push(`<path d="${lineD}" fill="none" stroke="${c.wave}" stroke-width="2.8" stroke-linejoin="round" stroke-linecap="round"/>`);
    if (partialSeg.length === 2) {
      out.push(
        `<line x1="${partialSeg[0][0].toFixed(1)}" y1="${partialSeg[0][1].toFixed(1)}" x2="${partialSeg[1][0].toFixed(1)}" y2="${partialSeg[1][1].toFixed(1)}" stroke="${c.wave}" stroke-width="2.4" stroke-dasharray="5 4"/>`,
        `<circle cx="${partialSeg[1][0].toFixed(1)}" cy="${partialSeg[1][1].toFixed(1)}" r="4.2" fill="${c.screen}" stroke="${c.wave}" stroke-width="2"/>`,
      );
    }
    // 采样点与峰值亮游标
    validPts.forEach(p => {
      out.push(`<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${p[2] === pkIdx ? 4.5 : 2.5}" fill="${p[2] === pkIdx ? c.env : c.wave}"/>`);
    });
    if (pkVal > 0) {
      out.push(
        `<line x1="${pkX.toFixed(1)}" y1="${plotT}" x2="${pkX.toFixed(1)}" y2="${plotB}" stroke="${c.env}" stroke-opacity="0.65" stroke-width="1.2" stroke-dasharray="3 3"/>`,
        k.text(pkLbl, pkTx.toFixed(1), Math.max(plotT + 14, pkY - 10).toFixed(1), {size: 12.5, weight: 700, fill: c.env, anchor: pkAnc, halo: c.screen, haloWidth: 4}),
      );
    }
    // 横轴刻度
    if (isDaily) {
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? plotL : anc === 'end' ? plotR : xOf(hr);
        out.push(k.text(lbl, tx.toFixed(1), sh - 16, {size: 12.5, fill: c.scrMuted, anchor: anc, mono: true}));
      });
    } else {
      const days = view.series.days || [];
      days.forEach((d, idx) => {
        const anc = days.length === 1 ? 'middle' : idx === 0 ? 'start' : idx === days.length - 1 ? 'end' : 'middle';
        const lbl = view.partial && idx === days.length - 1 ? `${d.weekday}*` : d.weekday;
        out.push(k.text(lbl, xOf(idx).toFixed(1), sh - 16, {size: 12.5, weight: 600, fill: c.scrMuted, anchor: anc}));
      });
    }
    out.push('</g>');

    // 主角数字区（tspan 同基线紧排）
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx - 2, 488, {
        size: 80, unitSize: 27, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -3, dx: 10,
      }),
      k.text(k.headline(view), lx, 528, {size: 21, weight: 700, fill: c.band, width: span}),
      k.text(k.subline(view), lx, 556, {size: 15, fill: c.muted, width: span}),
    );

    // 三栏旋钮参数
    out.push(
      `<line x1="${lx}" y1="584" x2="${rx}" y2="584" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="700" x2="${rx}" y2="700" stroke="${c.ink}" stroke-width="2"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 616, {size: 13.5, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 654, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 680, {size: 13, fill: c.muted, width: colW - 10}),
      );
    });

    // 底栏人物与状态
    out.push(
      k.seal(view.owner, lx, 730, 36, c.ink),
      k.text(view.owner.name || 'COVEY 音频面板', lx + 46, 756, {size: 21, weight: 700, fill: c.ink, width: 200}),
      k.text(cutTxt || k.toolsLine(view) || `约等于 ${k.one(m.workdays)} 个工作日`, rx, 756, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 270, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m27', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
