// m22 潮牌贴纸拼贴：深炭底 + 三张微倾亮色拼贴纸片与和纸胶带。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '炭黑电黄橘', paper: '#1C1D20', ink: '#FAF8F2', muted: '#A9ADB5', card1: '#FAF8F2', card1Ink: '#161719', card1Muted: '#575A61', band: '#C63D22', band_ink: '#FAF8F2', card3: '#EBF042', card3Ink: '#161719', card3Muted: '#3B3D18'},
    {name: '深海薄荷橘', paper: '#151E28', ink: '#F4F7FA', muted: '#9EAEC0', card1: '#F7F9FB', card1Ink: '#141C24', card1Muted: '#505E6B', band: '#C44720', band_ink: '#F7F9FB', card3: '#7FE3C3', card3Ink: '#11241E', card3Muted: '#244A3E'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cards = k.cards(view).slice(0, 3);
    const items = k.buckets(view, 12);
    const maxV = Math.max(...items.map(x => x.value), 0.001);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m22">`,
      `<defs><pattern id="m22-dots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="${c.ink}" fill-opacity="0.1"/></pattern></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m22-dots)"/>`,
      // 顶栏微倾贴纸周期标 + 人物
      `<g transform="rotate(-1.5 140 52)">`,
      k.badge(view.label, 38, 34, {h: 34, px: 16, size: 15, weight: 800, bg: c.card3, fg: c.card3Ink, maxW: 310, num: true}).svg,
      `</g>`,
      k.seal(view.owner, 526, 33, 36, c.ink),
      view.owner.name ? k.text(view.owner.name, 514, 59, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 155}) : '',
    ];

    // 贴纸 1：浅色大字卡 + 顶部和纸胶带
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 86, 310);
    out.push(
      `<g transform="translate(38,118) rotate(-1 262 112)">`,
      `<rect x="6" y="10" width="524" height="222" fill="#0B0C0E" fill-opacity="0.45"/>`,
      `<rect x="0" y="0" width="524" height="222" fill="${c.card1}"/>`,
      `<g transform="translate(216,-11) rotate(2 46 11)"><rect width="92" height="22" fill="${c.card3}" fill-opacity="0.82"/></g>`,
      k.text(view.period === 'daily' ? '这一天，AI 替我跑完' : `近 ${m.days} 天，AI 替我跑完`, 28, 48, {size: 15, weight: 700, fill: c.card1Muted, width: 468}),
      k.text(hStr, 24, 144, {size: hSize, weight: 900, fill: c.card1Ink, width: 310, track: -3, num: true}),
      k.text('小时', (34 + k.measure(hStr, hSize)).toFixed(1), 142, {size: 28, weight: 700, fill: c.card1Ink}),
      k.text(`顺手省出 ${k.one(m.workdays)} 个工作日 · ${k.headline(view)}`, 28, 192, {size: 19, weight: 800, fill: c.band, width: 468}),
      `</g>`,
    );

    // 贴纸 2：珊瑚橘三栏实绩贴纸
    out.push(
      `<g transform="translate(38,378) rotate(1.1 262 66)">`,
      `<rect x="6" y="10" width="524" height="132" fill="#0B0C0E" fill-opacity="0.42"/>`,
      `<rect x="0" y="0" width="524" height="132" fill="${c.band}"/>`,
    );
    const colW = 472 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = 26 + idx * colW;
      out.push(
        k.text(item.label, gx, 38, {size: 13, weight: 700, fill: c.band_ink, opacity: 0.9, width: colW - 10}),
        k.text(item.value, gx, 78, {size: 28, weight: 800, fill: c.band_ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 104, {size: 12, fill: c.band_ink, opacity: 0.88, width: colW - 10}),
      );
    });
    out.push('</g>');

    // 贴纸 3：亮黄/薄荷拼贴语录 + 紧凑节奏条
    out.push(
      `<g transform="translate(38,548) rotate(-0.8 262 92)">`,
      `<rect x="6" y="10" width="524" height="184" fill="#0B0C0E" fill-opacity="0.42"/>`,
      `<rect x="0" y="0" width="524" height="184" fill="${c.card3}"/>`,
      k.lines(`“${k.subline(view)}”`, 26, 46, 28, {size: 20, weight: 800, fill: c.card3Ink, width: 472, maxLines: 2}),
    );
    const barW = 472, step = barW / Math.max(1, items.length);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(6, (it.value / maxV) * 34) : 3;
      out.push(`<rect x="${(26 + idx * step).toFixed(1)}" y="${(142 - bh).toFixed(1)}" width="${Math.max(8, step - 6).toFixed(1)}" height="${bh.toFixed(1)}" fill="${c.card3Ink}" fill-opacity="${it.value > 0 ? 0.86 : 0.2}"/>`);
    });
    const metaStr = [k.toolsLine(view), k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : ''].filter(Boolean).join(' · ') || `约等于 ${k.one(m.workdays)} 个工作日`;
    out.push(
      k.text(metaStr, 26, 168, {size: 12.5, weight: 700, fill: c.card3Muted, width: 472}),
      `</g>`,
    );

    // 底部落款
    out.push(
      k.text('COVEY CUTOUT ZINE', 38, 784, {size: 12.5, weight: 700, fill: c.muted, mono: true}),
      k.text(view.footnote || `${view.date_key} · EDITION`, 562, 784, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 220, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m22', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
