// m27 合成器示波器：音频硬件面板 + 黑色波形窗绘制 24 小时 / 近 7 天包络示波。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '硬件灰橘屏', paper: '#ECEEE9', ink: '#151614', muted: '#525650', band: '#C64116', band_ink: '#FFFFFF', screen: '#141614', scrBorder: '#2C302B', scrGrid: '#262B26', scrMuted: '#98A195', wave: '#F05A28', env: '#53C28B'},
    {name: '冷银绿示波', paper: '#E8ECEC', ink: '#141D1D', muted: '#4A5959', band: '#176653', band_ink: '#FFFFFF', screen: '#111918', scrBorder: '#263634', scrGrid: '#202E2C', scrMuted: '#93A6A2', wave: '#4CD69B', env: '#F0AE42'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const lx = 36, rx = 564, span = rx - lx;
    const series = isDaily
      ? (view.series.hourly || new Array(24).fill(0))
      : ((view.series.days || []).length ? view.series.days.map(d => d.hours) : [0]);
    const maxV = Math.max(...series, 0.001);
    const cards = k.cards(view).slice(0, 3);

    // 96 采样点正弦载波 + 上包络平滑线
    const sx = lx, sy = 104, sw = span, sh = 286;
    const midY = 148, nSamples = 96;
    const wavePts = [];
    const envPts = [];
    const maxIdx = Math.max(0, series.length - 1);
    for (let s = 0; s < nSamples; s += 1) {
      const t = s / (nSamples - 1);
      const f = t * maxIdx;
      const i0 = Math.min(Math.floor(f), maxIdx), i1 = Math.min(maxIdx, i0 + 1), frac = f - i0;
      const val = (series[i0] || 0) * (1 - frac) + (series[i1] || 0) * frac;
      const amp = (val / maxV) * 86;
      const px = 22 + t * (sw - 44);
      const py = midY - amp * Math.sin(s * 0.95);
      wavePts.push(`${s === 0 ? 'M' : 'L'} ${px.toFixed(1)} ${py.toFixed(1)}`);
      envPts.push([px, midY - amp * 0.92]);
    }
    const envD = k.catmull(envPts);
    const topRightScr = k.has(view, 'peak') ? `PEAK ${m.peak} CHANNELS` : `${k.one(m.hours)} HOURS`;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m27">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.text(isDaily ? 'COVEY OP-24 示波器' : 'COVEY OP-7D 示波器', lx, 62, {size: 20, weight: 700, fill: c.ink, mono: true, track: 1}),
      k.badge(view.label, rx, 36, {h: 30, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, rx: 4, align: 'right', maxW: 255, num: true}).svg,
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.ink}" stroke-width="2"/>`,

      // 黑色示波窗
      `<g transform="translate(${sx},${sy})">`,
      `<rect width="${sw}" height="${sh}" rx="10" fill="${c.screen}" stroke="${c.scrBorder}" stroke-width="2"/>`,
      k.text(isDaily ? 'CH1 · 24H SIGNAL OUTPUT' : `CH1 · ${m.days}D SIGNAL OUTPUT`, 20, 30, {size: 11, fill: c.scrMuted, mono: true}),
      k.text(topRightScr, sw - 20, 30, {size: 11, weight: 700, fill: c.wave, anchor: 'end', mono: true}),
      `<line x1="20" y1="${midY}" x2="${sw - 20}" y2="${midY}" stroke="#333B33" stroke-width="1"/>`,
      `<line x1="20" y1="${midY - 62}" x2="${sw - 20}" y2="${midY - 62}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="20" y1="${midY + 62}" x2="${sw - 20}" y2="${midY + 62}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="158" y1="48" x2="158" y2="246" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="264" y1="48" x2="264" y2="246" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="370" y1="48" x2="370" y2="246" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<path d="${envD}" fill="none" stroke="${c.env}" stroke-width="1.5" stroke-dasharray="4 3" stroke-opacity="0.85"/>`,
      `<path d="${wavePts.join(' ')}" fill="none" stroke="${c.wave}" stroke-width="2.6" stroke-linejoin="round"/>`,
    ];
    if (isDaily) {
      out.push(
        k.text('00:00', 22, sh - 16, {size: 11, fill: c.scrMuted, mono: true}),
        k.text('07:00', 158, sh - 16, {size: 11, fill: c.scrMuted, anchor: 'middle', mono: true}),
        k.text('13:00', 264, sh - 16, {size: 11, fill: c.scrMuted, anchor: 'middle', mono: true}),
        k.text('23:00', sw - 22, sh - 16, {size: 11, fill: c.scrMuted, anchor: 'end', mono: true}),
      );
    } else {
      const days = view.series.days || [];
      days.forEach((d, idx) => {
        const tx = days.length === 1 ? sw / 2 : 22 + (idx / (days.length - 1)) * (sw - 44);
        const anc = days.length === 1 ? 'middle' : idx === 0 ? 'start' : idx === days.length - 1 ? 'end' : 'middle';
        out.push(k.text(d.weekday, tx.toFixed(1), sh - 16, {size: 11, fill: c.scrMuted, anchor: anc}));
      });
    }
    out.push('</g>');

    // 主角数字区
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 80, 290);
    out.push(
      k.text(hStr, lx - 2, 488, {size: hSize, weight: 800, fill: c.ink, width: 290, track: -3, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), 486, {size: 26, weight: 700, fill: c.ink}),
      k.text(k.headline(view), lx, 526, {size: 20, weight: 700, fill: c.band, width: span}),
      k.text(k.subline(view), lx, 554, {size: 14, fill: c.muted, width: span}),
    );

    // 三栏旋钮参数
    out.push(
      `<line x1="${lx}" y1="582" x2="${rx}" y2="582" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="696" x2="${rx}" y2="696" stroke="${c.ink}" stroke-width="2"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 614, {size: 12, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 652, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 676, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });

    // 底栏人物与状态
    out.push(
      k.seal(view.owner, lx, 730, 36, c.ink),
      k.text(view.owner.name || 'COVEY 音频面板', lx + 46, 756, {size: 21, weight: 700, fill: c.ink, width: 200}),
      k.text(view.footnote || k.toolsLine(view) || `约等于 ${k.one(m.workdays)} 个工作日`, rx, 756, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 270, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m27', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
