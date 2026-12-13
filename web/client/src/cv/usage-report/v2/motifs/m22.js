// m22 潮牌贴纸拼贴：深炭底 + 三张微搭接亮色拼贴纸片、和纸胶带、tspan 合排与平衡换行。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '炭黑电黄橘', paper: '#1C1D20', ink: '#FAF8F2', muted: '#A9ADB5', card1: '#FAF8F2', card1Ink: '#161719', card1Muted: '#575A61', band: '#C63D22', band_ink: '#FAF8F2', card3: '#EBF042', card3Ink: '#161719', card3Muted: '#3B3D18'},
    {name: '深海薄荷橘', paper: '#151E28', ink: '#F4F7FA', muted: '#9EAEC0', card1: '#F7F9FB', card1Ink: '#141C24', card1Muted: '#505E6B', band: '#C44720', band_ink: '#F7F9FB', card3: '#7FE3C3', card3Ink: '#11241E', card3Muted: '#244A3E'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const cards = k.cards(view).slice(0, 3);
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m22">`,
      `<defs><pattern id="m22-dots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="${c.ink}" fill-opacity="0.1"/></pattern>${k.hatchDef('m22-hatch', c.card3Ink, 0.45, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m22-dots)"/>`,
      // 顶栏微倾贴纸周期标 + 人物
      `<g transform="rotate(-1.5 140 52)">`,
      k.badge(view.label, 38, 34, {h: 34, px: 16, size: 15, weight: 800, bg: c.card3, fg: c.card3Ink, maxW: 310, num: true}).svg,
      `</g>`,
      k.seal(view.owner, 526, 33, 36, c.ink),
      view.owner.name ? k.text(view.owner.name, 514, 59, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 155}) : '',
    ];

    // 贴纸 1：浅色大字卡 + 顶部和纸胶带（tspan 同基线紧排，彻底修复间距断开）
    out.push(
      `<g transform="translate(36,112) rotate(-1.2 262 112)">`,
      `<rect x="6" y="10" width="524" height="224" fill="#0B0C0E" fill-opacity="0.45"/>`,
      `<rect x="0" y="0" width="524" height="224" fill="${c.card1}"/>`,
      `<g transform="translate(216,-11) rotate(2 46 11)"><rect width="92" height="22" fill="${c.card3}" fill-opacity="0.86"/></g>`,
      k.text(isDaily ? '这一天，AI 累计干活' : `近 ${m.days} 天，AI 累计干活`, 28, 48, {size: 16, weight: 700, fill: c.card1Muted, width: 468}),
      k.numUnit(k.one(m.hours), '小时', 24, 144, {
        size: 88, unitSize: 30, weight: 900, unitWeight: 700, fill: c.card1Ink, width: 472, track: -3, dx: 10,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日 · ${k.headline(view)}`, 28, 194, {size: 20, weight: 800, fill: c.band, width: 468}),
      `</g>`,
    );

    // 贴纸 2：珊瑚橘三栏实绩贴纸（轻微搭接，不再机械等距）
    out.push(
      `<g transform="translate(44,364) rotate(1.3 256 66)">`,
      `<rect x="6" y="10" width="512" height="136" fill="#0B0C0E" fill-opacity="0.44"/>`,
      `<rect x="0" y="0" width="512" height="136" fill="${c.band}"/>`,
    );
    const colW = 460 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = 26 + idx * colW;
      out.push(
        k.text(item.label, gx, 38, {size: 14, weight: 700, fill: c.band_ink, opacity: 0.92, width: colW - 10}),
        k.text(item.value, gx, 80, {size: 28, weight: 800, fill: c.band_ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 108, {size: 13.5, fill: c.band_ink, opacity: 0.9, width: colW - 10}),
      );
    });
    out.push('</g>');

    // 贴纸 3：亮黄/薄荷拼贴语录（平衡换行防孤行）+ 带刻度的实测柱图
    out.push(
      `<g transform="translate(36,528) rotate(-0.9 264 102)">`,
      `<rect x="6" y="10" width="528" height="206" fill="#0B0C0E" fill-opacity="0.44"/>`,
      `<rect x="0" y="0" width="528" height="206" fill="${c.card3}"/>`,
      k.lines(`“${k.subline(view)}”`, 26, 44, 28, {size: 20, weight: 800, fill: c.card3Ink, width: 476, maxLines: 2}),
    );
    const barW = 476, step = barW / Math.max(1, items.length), bw = Math.min(44, step - 8);
    const baseY = 148;
    out.push(`<line x1="26" y1="${baseY}" x2="${26 + barW}" y2="${baseY}" stroke="${c.card3Ink}" stroke-opacity="0.35" stroke-width="1.2"/>`);
    items.forEach((it, idx) => {
      const bx = 26 + idx * step + (step - bw) / 2;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 12}" width="${bw.toFixed(1)}" height="12" fill="url(#m22-hatch)" stroke="${c.card3Ink}" stroke-opacity="0.45" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(6, (it.value / maxV) * 44);
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m22-hatch)" stroke="${c.card3Ink}" stroke-width="1.6"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${idx === pk ? c.band : c.card3Ink}" fill-opacity="${idx === pk ? 1 : 0.82}"/>`);
        }
      }
      const tick = isDaily ? it.short : (it.isPartial ? `${it.short}*` : it.short);
      out.push(k.text(tick, (bx + bw / 2).toFixed(1), baseY + 18, {size: 12.5, weight: 700, fill: c.card3Muted, anchor: 'middle', mono: isDaily}));
    });
    const metaStr = [k.toolsLine(view), k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : ''].filter(Boolean).join(' · ') || `约等于 ${k.one(m.workdays)} 个工作日`;
    out.push(
      k.text(metaStr, 26, 190, {size: 13.5, weight: 700, fill: c.card3Muted, width: 476}),
      `</g>`,
    );

    // 底部落款
    out.push(
      k.text('COVEY CUTOUT ZINE', 38, 784, {size: 13.5, weight: 700, fill: c.muted, mono: true}),
      k.text(cutTxt || `${view.date_key} · EDITION`, 562, 784, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 220, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m22', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
