// m04 黑胶唱片封套：方形生成式黑胶专辑封面（全覆盖 0–24 点 8 段 / 逐日色弧）+ 专辑曲目表。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '午夜松蓝', paper: '#F5F0E6', ink: '#16262E', muted: '#585348', band: '#16262E', band_ink: '#F5F0E6', accent: '#B83F24', gold: '#E8A838', teal: '#5BA89B', disc: '#101C22', rule: '#D5CEC0'},
    {name: '复古棕黑', paper: '#F4EDE2', ink: '#241B16', muted: '#615349', band: '#241B16', band_ink: '#F4EDE2', accent: '#A83A22', gold: '#E5A83A', teal: '#5A9A8B', disc: '#18120F', rule: '#D6CBB9'},
  ];

  function arcPath(cx, cy, r, startDeg, endDeg) {
    const s = startDeg * Math.PI / 180, e = endDeg * Math.PI / 180;
    const x1 = cx + r * Math.cos(s), y1 = cy + r * Math.sin(s);
    const x2 = cx + r * Math.cos(e), y2 = cy + r * Math.sin(e);
    const large = (endDeg - startDeg) > 180 ? 1 : 0;
    return `M ${x1.toFixed(1)} ${y1.toFixed(1)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(1)} ${y2.toFixed(1)}`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const ax = 32, ay = 26, aw = 536, ah = 396, vcx = ax + 268, vcy = ay + 196;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const top = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '', value: 0};
    const arcColors = [c.band_ink, c.gold, c.accent, c.teal, c.gold, c.accent, '#93A8AC', c.teal];
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m04">`,
      `<defs><clipPath id="m04-art"><rect x="${ax}" y="${ay}" width="${aw}" height="${ah}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 专辑封面艺术框
      `<g clip-path="url(#m04-art)">`,
      `<rect x="${ax}" y="${ay}" width="${aw}" height="${ah}" fill="${c.band}"/>`,
      `<rect x="${ax}" y="${ay + 276}" width="224" height="120" fill="${c.accent}"/>`,
      `<circle cx="${ax + 446}" cy="${ay + 92}" r="54" fill="${c.gold}" fill-opacity="0.92"/>`,
      `<circle cx="${vcx}" cy="${vcy}" r="160" fill="${c.disc}"/>`,
    ];

    for (let r = 56; r <= 156; r += 9) {
      out.push(`<circle cx="${vcx}" cy="${vcy}" r="${r}" stroke="${c.band_ink}" stroke-opacity="0.13" stroke-width="1.2" fill="none"/>`);
    }
    const rStep = items.length > 7 ? 11.5 : 13;
    items.forEach((it, idx) => {
      const r = 64 + idx * rStep;
      if (it.value <= 0) {
        out.push(`<circle cx="${vcx}" cy="${vcy}" r="${r}" stroke="${c.band_ink}" stroke-opacity="0.12" stroke-width="1.5" stroke-dasharray="3 5" fill="none"/>`);
        return;
      }
      const frac = Math.max(0.12, (it.value / top) * 0.72);
      const start = -115 + idx * 22;
      const end = start + frac * 360;
      const sw = idx === pk ? 7 : 4.2;
      const dash = it.isPartial ? ' stroke-dasharray="6 4"' : '';
      out.push(`<path d="${arcPath(vcx, vcy, r, start, end)}" stroke="${arcColors[idx % arcColors.length]}" stroke-width="${sw}"${dash} fill="none"/>`);
    });
    // 唱片中心盘心标签
    out.push(
      `<circle cx="${vcx}" cy="${vcy}" r="48" fill="${c.accent}"/>`,
      `<circle cx="${vcx}" cy="${vcy}" r="36" fill="${c.paper}"/>`,
      `<circle cx="${vcx}" cy="${vcy}" r="6.5" fill="${c.band}"/>`,
      k.text(isDaily ? 'SIDE 24H' : `SIDE ${m.days}D`, vcx, vcy - 12, {size: 11.5, weight: 700, fill: c.ink, anchor: 'middle', mono: true}),
      k.text(k.has(view, 'streak') ? `${m.streak} DAYS` : `${k.one(m.hours)} H`, vcx, vcy + 22, {size: 11.5, weight: 700, fill: c.ink, anchor: 'middle', mono: true}),
      '</g>',
    );

    // 封面贴纸与说明
    out.push(k.badge(view.label, ax + 18, ay + 18, {h: 32, px: 14, size: 14, weight: 700, bg: c.gold, fg: c.ink, maxW: 310, num: true}).svg);
    out.push(k.text(`NO. ${String(view.date_key || '').slice(0, 7)}`, ax + aw - 18, ay + 38, {size: 13, weight: 700, fill: c.band_ink, anchor: 'end', opacity: 0.9, mono: true}));
    const artCap = isDaily
      ? `8 圈色弧覆盖 0–24 点 · 峰值 ${pkItem.spanLabel}`
      : `${items.length} 圈黑胶纹 = 近 ${m.days} 天每日工时`;
    out.push(
      k.text(artCap, ax + 20, ay + ah - 14, {size: 13, fill: c.band_ink, opacity: 0.9, width: 290}),
      k.text(k.cutoffText(view) || k.toolsLine(view) || 'COVEY LP', ax + aw - 20, ay + ah - 14, {size: 13, fill: c.band_ink, anchor: 'end', opacity: 0.9, width: 205, mono: !k.cutoffText(view)}),
    );

    // 下半部封套标题与持有人
    out.push(
      k.numUnit(k.one(m.hours), '小时', 32, 502, {
        size: 58, unitSize: 22, weight: 800, unitWeight: 700, fill: c.ink, width: 350, track: -2, dx: 8,
      }),
      k.text(k.headline(view), 32, 536, {size: 20, weight: 700, fill: c.accent, width: 370}),
    );
    out.push(k.seal(view.owner, 532, 456, 36, c.ink));
    if (view.owner.name) {
      out.push(k.text(view.owner.name, 522, 482, {size: 23, weight: 700, fill: c.ink, anchor: 'end', width: 150}));
    }
    out.push(k.text(k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `约等于 ${k.one(m.workdays)} 天`, 568, 514, {size: 13.5, fill: c.muted, anchor: 'end', width: 165}));
    out.push(`<line x1="32" y1="554" x2="568" y2="554" stroke="${c.ink}" stroke-width="2"/>`);

    // 曲目表（A1 / A2 / B1）
    const tracks = k.cards(view).slice(0, 3);
    const sides = ['A1', 'A2', 'B1'];
    tracks.forEach((tr, idx) => {
      const ty = 596 + idx * 54;
      if (idx > 0) out.push(`<line x1="32" y1="${ty - 34}" x2="568" y2="${ty - 34}" stroke="${c.rule}" stroke-width="1"/>`);
      out.push(
        k.text(sides[idx], 32, ty, {size: 14, weight: 700, fill: c.muted, mono: true}),
        k.text(tr.label, 74, ty, {size: 17, weight: 700, fill: c.ink, width: 185}),
        k.text(tr.value, 568, ty, {size: 20, weight: 800, fill: c.ink, anchor: 'end', width: 260, num: true}),
        k.text(tr.sub, 568, ty + 19, {size: 13, fill: c.muted, anchor: 'end', width: 260}),
      );
    });

    // 页脚
    const cutTxt = k.cutoffText(view);
    out.push(
      `<line x1="32" y1="758" x2="568" y2="758" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(k.subline(view), 32, 788, {size: 14, weight: 600, fill: c.muted, width: 370}),
      k.text(cutTxt || 'LP EDITION', 568, 788, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 160, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m04', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
