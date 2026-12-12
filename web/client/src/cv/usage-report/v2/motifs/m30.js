// m30 潘通大色卡：上半部大面积专属高质感色块（嵌白色数据柱）+ 下半部色卡名牌。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '松石绿', backdrop: '#E8E6E1', shadow: '#CAC7BE', paper: '#FFFFFF', ink: '#161817', muted: '#565E5B', band: '#0E7A65', band_ink: '#FFFFFF', code: '124-8C', rule: '#E3E5E4'},
    {name: '克莱因蓝', backdrop: '#E5E7EC', shadow: '#C4C8D4', paper: '#FFFFFF', ink: '#141824', muted: '#525A6E', band: '#1B47A8', band_ink: '#FFFFFF', code: '286-2C', rule: '#E1E4EC'},
    {name: '陶土红', backdrop: '#EBE6E1', shadow: '#CFC7BE', paper: '#FFFFFF', ink: '#1D1816', muted: '#615752', band: '#B53D26', band_ink: '#FFFFFF', code: '7522-C', rule: '#E8E2DC'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const sx = 36, sy = 32, sw = 528, sh = 756, chipH = 436;
    const lx = sx + 32, rx = sx + sw - 32, span = rx - lx;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', value: 0};
    const cards = k.cards(view).slice(0, 3);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m30">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${sx + 6}" y="${sy + 10}" width="${sw}" height="${sh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="${c.paper}"/>`,
      // 上半部专属大色块
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${chipH}" fill="${c.band}"/>`,
      k.badge(view.label, lx, sy + 28, {h: 32, px: 14, size: 14.5, weight: 700, bg: c.paper, fg: c.band, maxW: 280, num: true}).svg,
      k.text(`COLOR ${c.code}`, rx, sy + 49, {size: 13, weight: 700, fill: c.band_ink, anchor: 'end', opacity: 0.9, mono: true}),
      k.text(`${isDaily ? `${pkItem.short} 时` : pkItem.label}最亮 ${k.one(pkItem.value)} 小时`, lx, sy + 96, {size: 14, weight: 700, fill: c.band_ink, opacity: 0.92, width: span}),
      k.text(`${k.one(m.hours)} 小时`, lx, sy + 166, {size: 62, weight: 800, fill: c.band_ink, width: span, track: -2, num: true}),
    ];

    // 色块内嵌白色圆角数据柱
    const baseY = sy + 382, barMaxH = 166;
    const step = span / Math.max(1, items.length);
    const bw = Math.min(38, step * 0.62);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(20, (it.value / maxV) * barMaxH) : 6;
      const bx = lx + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="4" fill="${c.band_ink}" fill-opacity="${hi ? 1 : 0.42}"/>`);
      out.push(k.text(isDaily ? `${it.short} 时` : it.label, (bx + bw / 2).toFixed(1), baseY + 26, {size: 12.5, weight: 700, fill: c.band_ink, anchor: 'middle'}));
    });

    // 下半部白色潘通色卡名牌（按可用宽度减去署名实占宽与留白限制标题宽，防长署名与克莱因蓝标题相撞）
    const by = sy + chipH;
    const ownerName = view.owner.name || '';
    const nameMaxW = 132;
    const availToSeal = (rx - 46) - lx;
    const nameW = ownerName
      ? Math.min(nameMaxW, Math.ceil(k.measure(ownerName, Math.max(11, k.fit(ownerName, 20, nameMaxW)))))
      : 0;
    const titleMaxW = Math.max(180, availToSeal - (nameW > 0 ? nameW + 24 : 0));
    out.push(
      k.text(`COVEY 色卡 · ${c.name}`, lx, by + 62, {size: 30, weight: 800, fill: c.ink, width: titleMaxW}),
      k.text(k.headline(view), lx, by + 94, {size: 16, weight: 700, fill: c.band, width: span - 48}),
      k.seal(view.owner, rx - 36, by + 32, 36, c.band),
      ownerName ? k.text(ownerName, rx - 46, by + 58, {size: 20, weight: 700, fill: c.ink, anchor: 'end', width: nameMaxW}) : '',
      `<line x1="${lx}" y1="${by + 124}" x2="${rx}" y2="${by + 124}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, by + 156, {size: 12, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, by + 188, {size: 22, weight: 800, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, by + 210, {size: 11.5, fill: c.muted, width: colW - 8}),
      );
    });

    out.push(
      k.lines(`“${k.subline(view)}”`, lx, sy + sh - 34, 16, {size: 11.5, weight: 600, fill: c.muted, width: 325, maxLines: 2}),
      k.text(view.footnote || `SWATCH · ${view.date_key.slice(0, 4)}`, rx, sy + sh - 22, {size: 12, weight: 700, fill: c.muted, anchor: 'end', width: 130, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m30', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
