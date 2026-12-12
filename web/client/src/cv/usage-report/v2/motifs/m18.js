// m18 蒙德里安网格画：风格派粗黑线非对称矩形切分，彻底打破死板表格。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典三原色', frame: '#111111', paper: '#FAF8F2', ink: '#111111', muted: '#524F49', red: '#C92A1E', redInk: '#FAF8F2', band: '#1B489B', band_ink: '#FAF8F2', yellow: '#F2C12E', yellowInk: '#111111'},
    {name: '暗墨暖金蓝', frame: '#0E1116', paper: '#F6F3EC', ink: '#14171C', muted: '#4E525A', red: '#B33522', redInk: '#F6F3EC', band: '#17406B', band_ink: '#F6F3EC', yellow: '#E6B43C', yellowInk: '#14171C'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cards = k.cards(view);
    const c0 = cards[0] || {label: '折合工作日', value: `${k.one(m.workdays)} 天`, sub: '按每天 8 小时算'};
    const c1 = cards[1] || {label: '活跃天数', value: `${m.active_days} 天`, sub: `共 ${m.days} 天`};
    const c2 = cards[2] || {label: '累计工时', value: `${k.one(m.hours)} 小时`, sub: ''};
    const c3 = cards[3] || {label: '折合工作日', value: `${k.one(m.workdays)} 天`, sub: ''};
    const c4 = cards[4] || {label: '活跃统计', value: `${m.active_days} / ${m.days} 天`, sub: ''};
    const items = k.buckets(view, 12);
    const maxV = Math.max(...items.map(x => x.value), 0.001);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m18">`,
      `<rect width="${W}" height="${H}" fill="${c.frame}"/>`,
      // 行 1：黄格（周期） + 白格（持卡人与私章）
      `<rect x="14" y="14" width="342" height="92" fill="${c.yellow}"/>`,
      k.text(view.label, 34, 58, {size: 21, weight: 800, fill: c.yellowInk, width: 302, num: true}),
      k.text('Covey 风格派战报', 34, 86, {size: 13, weight: 600, fill: c.yellowInk, width: 302}),
      `<rect x="366" y="14" width="220" height="92" fill="${c.paper}"/>`,
      k.text(view.owner.name ? '持卡人' : '匿名战报', 386, 42, {size: 12, fill: c.muted}),
      k.text(view.owner.name || 'Covey', 386, 76, {size: 24, weight: 800, fill: c.ink, width: 130}),
      k.seal(view.owner, 526, 40, 40, c.ink),

      // 行 2：大红主角格 + 白格（核心辅证 1）
      `<rect x="14" y="116" width="370" height="258" fill="${c.red}"/>`,
      k.text(view.period === 'daily' ? '这一天，AI 替你干了' : `近 ${m.days} 天，AI 替你干了`, 34, 154, {size: 16, weight: 700, fill: c.redInk, width: 330}),
      k.text(k.one(m.hours), 32, 294, {size: k.fit(k.one(m.hours), 96, 326), weight: 900, fill: c.redInk, width: 326, track: -3, num: true}),
      k.text(`小时 · 约等于 ${k.one(m.workdays)} 个工作日`, 34, 342, {size: 21, weight: 700, fill: c.redInk, width: 330, num: true}),

      `<rect x="394" y="116" width="192" height="258" fill="${c.paper}"/>`,
      k.text(c0.label, 412, 152, {size: 13, weight: 700, fill: c.muted, width: 156}),
      k.text(c0.value, 412, 268, {size: 40, weight: 800, fill: c.ink, width: 156, num: true}),
      k.lines(c0.sub || `折合 ${k.one(m.workdays)} 天`, 412, 304, 21, {size: 13.5, fill: c.muted, width: 156, maxLines: 2}),

      // 行 3：蓝格（核心辅证 2） + 白格（金句）
      `<rect x="14" y="384" width="228" height="178" fill="${c.band}"/>`,
      k.text(c1.label, 34, 420, {size: 14, weight: 700, fill: c.band_ink, width: 188}),
      k.text(c1.value, 34, 498, {size: 40, weight: 800, fill: c.band_ink, width: 188, num: true}),
      k.text(c1.sub || k.shortDate(view.until), 34, 534, {size: 13.5, fill: c.band_ink, opacity: 0.9, width: 188}),

      `<rect x="252" y="384" width="334" height="178" fill="${c.paper}"/>`,
      k.text('本期一言', 272, 418, {size: 12.5, weight: 700, fill: c.muted}),
      k.lines(`“${k.headline(view)}”`, 272, 464, 29, {size: 21, weight: 800, fill: c.ink, width: 294, maxLines: 2}),
      k.text(k.toolsLine(view) || k.subline(view), 272, 536, {size: 13, fill: c.muted, width: 294}),

      // 行 4：三格实绩条（黄 + 白 + 白）
      `<rect x="14" y="572" width="204" height="142" fill="${c.yellow}"/>`,
      k.text(c2.label, 32, 608, {size: 13, weight: 700, fill: c.yellowInk, width: 168}),
      k.text(c2.value, 32, 676, {size: 32, weight: 800, fill: c.yellowInk, width: 168, num: true}),

      `<rect x="228" y="572" width="174" height="142" fill="${c.paper}"/>`,
      k.text(c3.label, 246, 608, {size: 13, weight: 700, fill: c.muted, width: 138}),
      k.text(c3.value, 246, 676, {size: 28, weight: 800, fill: c.ink, width: 138, num: true}),

      `<rect x="412" y="572" width="174" height="142" fill="${c.paper}"/>`,
      k.text(c4.label, 430, 608, {size: 13, weight: 700, fill: c.muted, width: 138}),
      k.text(c4.value, 430, 676, {size: 26, weight: 800, fill: c.ink, width: 138, num: true}),

      // 行 5：底部白格（迷你节奏条 + 注释） + 蓝格标牌
      `<rect x="14" y="724" width="400" height="82" fill="${c.paper}"/>`,
      `<rect x="424" y="724" width="162" height="82" fill="${c.band}"/>`,
      k.text('DE STIJL', 505, 772, {size: 15, weight: 800, fill: c.band_ink, anchor: 'middle', mono: true, track: 1.5}),
    ];

    // 底部白格内嵌简洁几何节奏条
    const barW = 190, step = barW / Math.max(1, items.length);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(6, (it.value / maxV) * 34) : 3;
      const col = idx % 3 === 0 ? c.red : (idx % 3 === 1 ? c.band : c.ink);
      out.push(`<rect x="${(32 + idx * step).toFixed(1)}" y="${(784 - bh).toFixed(1)}" width="${Math.max(4, step - 4).toFixed(1)}" height="${bh.toFixed(1)}" fill="${col}"/>`);
    });
    out.push(
      k.text('Covey 个人战报', 236, 758, {size: 13.5, weight: 700, fill: c.ink, width: 164}),
      k.text(view.footnote || view.date_key, 236, 782, {size: 11.5, fill: c.muted, width: 164, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m18', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
