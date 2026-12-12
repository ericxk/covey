// m23 黑白欧普条纹：24 条粗细与波幅随工时变化的黑白红高对比波纹。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典黑白红', paper: '#FFFFFF', ink: '#121212', muted: '#595959', band: '#C92E1B', band_ink: '#FFFFFF'},
    {name: '象牙墨蓝', paper: '#FAF8F2', ink: '#151B26', muted: '#4F5766', band: '#1D46A8', band_ink: '#FAF8F2'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hourly = view.series.hourly || new Array(24).fill(0);
    const maxH = Math.max(...hourly, 0.001);
    const cards = k.cards(view).slice(0, 3);
    const lx = 40, rx = 560, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m23">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, lx, 34, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 310, num: true}).svg,
      k.seal(view.owner, 524, 33, 36, c.ink),
      view.owner.name ? k.text(view.owner.name, 514, 59, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 148}) : '',
      `<rect x="${lx}" y="84" width="${span}" height="2.5" fill="${c.ink}"/>`,
    ];

    // 欧普条纹光学波纹室
    const oy = 110, oh = 292;
    out.push(
      `<line x1="${lx}" y1="${oy}" x2="${rx}" y2="${oy}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="${oy + oh}" x2="${rx}" y2="${oy + oh}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<defs><clipPath id="m23-op"><rect x="${lx}" y="${oy + 2}" width="${span}" height="${oh - 4}"/></clipPath></defs>`,
      `<g clip-path="url(#m23-op)">`,
    );
    if (isDaily) {
      hourly.forEach((v, i) => {
        const y = oy + 14 + i * 11.4;
        const sw = 1.8 + (v / maxH) * 6.8;
        const amp = 3.5 + (v / maxH) * 14.5;
        const col = i < 7 ? c.band : c.ink;
        const d = `M ${lx} ${y.toFixed(1)} Q ${lx + 130} ${(y - amp).toFixed(1)}, ${lx + 260} ${y.toFixed(1)} T ${rx} ${y.toFixed(1)}`;
        out.push(`<path d="${d}" stroke="${col}" stroke-width="${sw.toFixed(2)}" fill="none"/>`);
      });
    } else {
      // 周报：每天 3 条并行波纹，最猛一天全红高亮
      const days = view.series.days || [];
      const topD = Math.max(...days.map(d => d.hours), 0.001);
      const pk = k.peakInfo(view).index;
      const totalLines = Math.max(1, days.length) * 3;
      const gapY = (oh - 28) / Math.max(1, totalLines - 1);
      days.forEach((d, di) => {
        const ratio = d.hours / topD;
        const col = di === pk ? c.band : c.ink;
        for (let sub = 0; sub < 3; sub += 1) {
          const idx = di * 3 + sub;
          const y = oy + 14 + idx * gapY;
          const sw = 1.8 + ratio * (sub === 1 ? 6.6 : 4.2);
          const amp = 3.5 + ratio * (sub === 1 ? 15.0 : 10.5);
          const path = `M ${lx} ${y.toFixed(1)} Q ${lx + 130} ${(y - amp).toFixed(1)}, ${lx + 260} ${y.toFixed(1)} T ${rx} ${y.toFixed(1)}`;
          out.push(`<path d="${path}" stroke="${col}" stroke-width="${sw.toFixed(2)}" fill="none"/>`);
        }
      });
    }
    out.push('</g>');

    // 主角数字 + 右侧波纹图例
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 86, 260);
    const leg1 = isDaily ? '24 条波纹粗细 = 24 小时工时' : `波纹粗细 = 近 ${m.days} 天每日工时`;
    const leg2 = isDaily
      ? (k.has(view, 'night_hours') ? `红线为凌晨 0–7 点（${k.one(m.night_hours)} 小时）` : '深红为凌晨 0–7 点时段')
      : `红线为最猛一天（${k.peakInfo(view).label} ${k.one(k.peakInfo(view).hours)} 小时）`;
    out.push(
      k.text(hStr, lx - 2, 514, {size: hSize, weight: 800, fill: c.ink, width: 260, track: -3, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), 512, {size: 26, weight: 700, fill: c.ink}),
      k.text(leg1, rx, 488, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end', width: 220}),
      k.text(leg2, rx, 510, {size: 12.5, weight: 700, fill: c.band, anchor: 'end', width: 220}),
      k.text(k.headline(view), lx, 558, {size: 22, weight: 800, fill: c.band, width: span}),
      k.text(k.subline(view), lx, 588, {size: 14.5, fill: c.muted, width: span}),
    );

    // 三栏指标
    out.push(`<rect x="${lx}" y="618" width="${span}" height="2.5" fill="${c.ink}"/>`);
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 650, {size: 12, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 686, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 710, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚
    out.push(
      `<line x1="${lx}" y1="748" x2="${rx}" y2="748" stroke="${c.ink}" stroke-width="1.2"/>`,
      k.text('Covey 欧普波形海报', lx, 782, {size: 13, weight: 600, fill: c.muted}),
      k.text(view.footnote || (isDaily ? 'OP-ART · 24H' : `OP-ART · ${m.days}D`), rx, 782, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 210, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m23', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
