// m20 和风文库书腰：宣纸白 + 右侧靛青竖排书脊 + 柿红书腰与全覆盖 8 段 / 逐日山海波纹。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '靛青柿红', paper: '#F7F3EA', ink: '#1E344D', muted: '#465666', band: '#1E344D', band_ink: '#F7F3EA', obi: '#B83E25', obiInk: '#F7F3EA', sky: '#EFE7D6', wave1: '#537894', wave2: '#1E344D', spineMuted: '#D7CBB8'},
    {name: '墨绿赭黄', paper: '#F6F4EC', ink: '#1D3B32', muted: '#4A5F57', band: '#1D3B32', band_ink: '#F6F4EC', obi: '#A94B1F', obiInk: '#F6F4EC', sky: '#ECE6D6', wave1: '#5B8073', wave2: '#1D3B32', spineMuted: '#D5D0BE'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const mainW = 478, lx = 38, rx = 442, span = rx - lx;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const cards = k.cards(view).slice(0, 3);

    const aw = span, ah = 242, ax = lx, ay = 264;
    const xs = items.map((_, i) => (items.length === 1 ? aw / 2 : 18 + (i / (items.length - 1)) * (aw - 36)));
    const p1 = items.length >= 2 ? k.catmull(items.map((it, i) => [xs[i], 174 - (it.value / maxV) * 86]), ah - 24, 0, aw) : `M 0 150 L ${aw} 150 L ${aw} ${ah - 24} L 0 ${ah - 24} Z`;
    const p2 = items.length >= 2 ? k.catmull(items.map((it, i) => [xs[i], 202 - (it.value / maxV) * 62]), ah - 24, 0, aw) : `M 0 185 L ${aw} 185 L ${aw} ${ah - 24} L 0 ${ah - 24} Z`;
    const sunX = xs[pk] != null ? Math.max(52, Math.min(aw - 52, xs[pk])) : aw - 78;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m20">`,
      `<defs><clipPath id="m20-win"><rect x="${ax}" y="${ay}" width="${aw}" height="${ah}"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 右侧竖排靛青书脊
      `<rect x="${mainW}" y="0" width="${W - mainW}" height="${H}" fill="${c.band}"/>`,
      k.text(isDaily ? '个人日报' : `近 ${m.days} 天周报`, mainW + 76, 48, {size: 24, weight: 700, fill: c.band_ink, family: k.SERIF, vertical: true, track: 5}),
      k.text(view.since === view.until ? k.shortDate(view.until) : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`, mainW + 42, 60, {size: 14, fill: c.spineMuted, mono: true, vertical: true, track: 2}),
      `<rect x="${mainW + 40}" y="726" width="42" height="2" fill="${c.obi}"/>`,
      k.text('COVEY', mainW + 61, 756, {size: 13, weight: 700, fill: c.spineMuted, anchor: 'middle', mono: true}),
      k.text('NO. 20', mainW + 61, 778, {size: 12, fill: c.spineMuted, anchor: 'middle', mono: true, opacity: 0.8}),
    ];

    // 左侧封面顶部：文库标 + 作者名 + 朱印私章
    out.push(
      k.text('COVEY 文库 · 个人实测版', lx, 54, {size: 14, weight: 700, fill: c.muted}),
      k.text(view.owner.name || '个人手记', lx, 94, {size: 28, weight: 700, fill: c.ink, family: k.SERIF, width: 320, track: 2}),
      k.seal(view.owner, rx - 46, 44, 46, c.obi),
    );

    // 主角工时与副题（tspan 同基线紧排）
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx - 2, 198, {
        size: 74, unitSize: 25, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -2, dx: 10,
      }),
      k.text(k.headline(view), lx, 238, {size: 22, weight: 700, fill: c.obi, family: k.SERIF, width: span}),
    );

    // 浮世绘风格山海波纹窗（红日随峰值位置走，日报全覆盖 0–24 点并标清完整 3 小时区间）
    const waveTitle = isDaily
      ? `0–24 点波纹 · ${pkItem.spanLabel}峰顶 ${k.one(pkItem.value)} 小时`
      : `近 ${m.days} 天波纹 · ${pkItem.label}峰顶 ${k.one(pkItem.value)} 小时`;
    out.push(
      `<g clip-path="url(#m20-win)"><g transform="translate(${ax},${ay})">`,
      `<rect width="${aw}" height="${ah}" fill="${c.sky}"/>`,
      `<circle cx="${sunX.toFixed(1)}" cy="68" r="28" fill="${c.obi}" fill-opacity="0.88"/>`,
      `<path d="${p1}" fill="${c.wave1}"/>`,
      `<path d="${p2}" fill="${c.wave2}"/>`,
      `<rect x="0" y="${ah - 24}" width="${aw}" height="24" fill="${c.band}"/>`,
      k.text(waveTitle, 14, 26, {size: 13.5, weight: 700, fill: c.ink, width: aw - 28, halo: c.sky, haloWidth: 3}),
    );
    // 底栏时刻/星期刻度
    if (isDaily) {
      [[0, 'start', '00'], [2, 'middle', '06'], [4, 'middle', '12'], [6, 'middle', '18'], [7, 'end', '24 点']].forEach(([idx, anc, lbl]) => {
        const tx = anc === 'start' ? 12 : anc === 'end' ? aw - 12 : xs[Math.min(idx, xs.length - 1)];
        out.push(k.text(lbl, tx.toFixed(1), ah - 7, {size: 12, weight: 700, fill: c.band_ink, anchor: anc, mono: true}));
      });
    } else {
      items.forEach((it, idx) => {
        const lbl = it.isPartial ? `${it.short}*` : it.short;
        out.push(k.text(lbl, xs[idx].toFixed(1), ah - 7, {size: 12.5, weight: 700, fill: c.band_ink, anchor: 'middle'}));
      });
    }
    out.push(`</g></g><rect x="${ax}" y="${ay}" width="${aw}" height="${ah}" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`);

    // 柿红书腰带（三栏实绩）
    const oy = 536, oh = 108;
    out.push(`<rect x="${lx}" y="${oy}" width="${span}" height="${oh}" fill="${c.obi}"/>`);
    const colW = (span - 32) / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = lx + 16 + idx * colW;
      out.push(
        k.text(item.label, cx, oy + 32, {size: 13.5, fill: c.obiInk, opacity: 0.9, width: colW - 8}),
        k.text(item.value, cx, oy + 68, {size: 22, weight: 800, fill: c.obiInk, width: colW - 8, num: true}),
        k.text(item.sub, cx, oy + 92, {size: 12.5, fill: c.obiInk, opacity: 0.88, width: colW - 8}),
      );
    });

    // 底部手记导语与备注
    const cutTxt = k.cutoffText(view);
    out.push(
      k.lines(`“${k.subline(view)}”`, lx, 686, 26, {size: 16.5, weight: 600, fill: c.ink, family: k.SERIF, width: span, maxLines: 2}),
      k.text(cutTxt || `折合 ${k.one(m.workdays)} 个工作日`, lx, 774, {size: 13.5, fill: c.muted, width: span}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m20', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
