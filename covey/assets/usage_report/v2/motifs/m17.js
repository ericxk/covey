// m17 包豪斯几何构成：红黄蓝黑四原色几何块按工具占比与每日/分时数据比例构图。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '包豪斯原色', paper: '#FAF6ED', ink: '#141414', muted: '#524F48', band: '#1B499B', band_ink: '#FAF6ED', red: '#C42E20', yellow: '#EBB129'},
    {name: '陶红墨青黄', paper: '#F7F3EA', ink: '#162022', muted: '#4D5759', band: '#185952', band_ink: '#F7F3EA', red: '#B83923', yellow: '#E6A832'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 7);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '峰值', value: m.hours};
    const tools = (m.tools || []).filter(t => t && t.share > 0);
    const ratio1 = tools.length >= 2 ? Math.min(0.76, Math.max(0.28, tools[0].share)) : (m.hours > 0 ? Math.min(0.76, Math.max(0.28, (m.hours - m.night_hours) / m.hours)) : 0.52);
    const aw = 524, ah = 314, ax = 38, ay = 104;
    const splitW = Math.round(aw * ratio1);
    const cards = k.cards(view).slice(0, 3);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m17">`,
      `<defs><clipPath id="m17-art"><rect x="${ax}" y="${ay}" width="${aw}" height="${ah}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶栏
      k.badge(view.label, 38, 32, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 300, num: true}).svg,
      k.seal(view.owner, 526, 31, 36, c.ink),
      view.owner.name ? k.text(view.owner.name, 516, 57, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 155}) : '',
      `<rect x="38" y="82" width="524" height="3" fill="${c.ink}"/>`,
    ];

    // 包豪斯几何构成画布
    out.push(
      `<g clip-path="url(#m17-art)"><g transform="translate(${ax},${ay})">`,
      `<rect width="${aw}" height="${ah}" fill="${c.paper}"/>`,
      `<rect x="0" y="0" width="${splitW}" height="162" fill="${c.band}"/>`,
      `<rect x="${splitW}" y="0" width="${aw - splitW}" height="162" fill="${c.yellow}"/>`,
      `<circle cx="164" cy="164" r="106" fill="${c.red}"/>`,
      `<polygon points="${splitW},${ah} ${Math.round((splitW + aw) / 2)},162 ${aw},${ah}" fill="${c.ink}"/>`,
      `<circle cx="${Math.round((splitW + aw) / 2)}" cy="86" r="42" fill="${c.paper}"/>`,
      `<circle cx="${Math.round((splitW + aw) / 2)}" cy="86" r="15" fill="${c.ink}"/>`,
      `<rect x="0" y="${ah - 56}" width="${splitW}" height="56" fill="${c.ink}"/>`,
    );
    // 底部黑条上的比例圆点阵列
    const discSpan = splitW - 36;
    items.forEach((it, idx) => {
      const dx = 18 + (items.length === 1 ? discSpan / 2 : (idx / (items.length - 1)) * discSpan);
      const r = 4.5 + (it.value / maxV) * 10.5;
      const fill = idx === pk ? c.red : (idx === 1 ? c.yellow : c.paper);
      out.push(`<circle cx="${dx.toFixed(1)}" cy="${ah - 28}" r="${r.toFixed(1)}" fill="${fill}"/>`);
    });
    const peakTag = isDaily ? `${pkItem.short} 时冲顶` : `${pkItem.label}冲顶`;
    out.push(
      k.text(peakTag, 164, 152, {size: 14, weight: 700, fill: c.paper, anchor: 'middle', width: 160}),
      k.text(`${k.one(pkItem.value)} 小时`, 164, 184, {size: 26, weight: 800, fill: c.paper, anchor: 'middle', width: 170, num: true}),
      `</g></g><rect x="${ax}" y="${ay}" width="${aw}" height="${ah}" fill="none" stroke="${c.ink}" stroke-width="3"/>`,
    );

    // 主角数字区
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 82, 270);
    out.push(
      k.text(hStr, 36, 520, {size: hSize, weight: 800, fill: c.ink, width: 270, track: -3, num: true}),
      k.text('小时', (44 + k.measure(hStr, hSize)).toFixed(1), 518, {size: 26, weight: 700, fill: c.ink}),
      k.text(`${k.one(m.workdays)} 工作日`, 562, 496, {size: 23, weight: 700, fill: c.ink, anchor: 'end', width: 170, num: true}),
      k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `共 ${m.days} 天`, 562, 522, {size: 13, fill: c.muted, anchor: 'end', width: 170}),
      k.text(k.headline(view), 38, 560, {size: 25, weight: 800, fill: c.red, width: 524}),
      k.text(k.subline(view), 38, 588, {size: 14.5, fill: c.muted, width: 524}),
    );

    // 三栏实绩条
    out.push(`<rect x="38" y="614" width="524" height="3" fill="${c.ink}"/>`);
    const colW = 524 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = 38 + idx * colW;
      out.push(
        k.text(item.label, cx, 648, {size: 13, weight: 700, fill: c.muted, width: colW - 10}),
        k.text(item.value, cx, 686, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, cx, 710, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });

    // 页脚
    const tl = k.toolsLine(view);
    out.push(
      `<line x1="38" y1="748" x2="562" y2="748" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(tl ? `Covey 包豪斯构成 · ${tl}` : 'Covey 包豪斯几何构成', 38, 782, {size: 12.5, weight: 700, fill: c.ink, width: 380}),
      k.text(view.footnote || `1919–${view.date_key.slice(0, 4)}`, 562, 782, {size: 12.5, weight: 700, fill: c.ink, anchor: 'end', width: 135, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m17', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
