// m30 潘通大色卡：上半部大面积专属高质感色块（嵌白色数据柱、补 3 小时区间与未完结斜纹）+ 下半部色卡名牌。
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
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m30">`,
      `<defs>${k.hatchDef('m30-hatch', c.band_ink, 0.55, 7)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${sx + 6}" y="${sy + 10}" width="${sw}" height="${sh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="${c.paper}"/>`,
      // 上半部专属大色块
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${chipH}" fill="${c.band}"/>`,
      k.badge(view.label, lx, sy + 28, {h: 32, px: 14, size: 14.5, weight: 700, bg: c.paper, fg: c.band, maxW: 280, num: true}).svg,
      k.text(`COLOR ${c.code}`, rx, sy + 49, {size: 13.5, weight: 700, fill: c.band_ink, anchor: 'end', opacity: 0.9, mono: true}),
      k.text(`${isDaily ? pkItem.spanLabel : pkItem.label}最亮 ${k.one(pkItem.value)} 小时`, lx, sy + 96, {size: 15, weight: 700, fill: c.band_ink, opacity: 0.94, width: span}),
      k.numUnit(k.one(m.hours), '小时', lx, sy + 166, {
        size: 64, unitSize: 24, weight: 800, unitWeight: 700, fill: c.band_ink, width: span, track: -2, dx: 9,
      }),
    ];

    // 色块内嵌白色圆角数据柱（未完结日斜纹、零值不画高柱）
    const baseY = sy + 382, barMaxH = 166;
    const step = span / Math.max(1, items.length);
    const bw = Math.min(38, step * 0.62);
    out.push(`<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.band_ink}" stroke-opacity="0.35" stroke-width="1.2"/>`);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 16}" width="${bw.toFixed(1)}" height="16" rx="3" fill="url(#m30-hatch)" stroke="${c.band_ink}" stroke-opacity="0.55" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(12, (it.value / maxV) * barMaxH);
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="4" fill="url(#m30-hatch)" stroke="${c.band_ink}" stroke-width="1.8" stroke-dasharray="4 3"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="4" fill="${c.band_ink}" fill-opacity="${hi ? 1 : 0.45}"/>`);
        }
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), baseY + 26, {size: isDaily ? 11.5 : 13.5, weight: 700, fill: c.band_ink, anchor: 'middle', mono: isDaily}));
    });

    // 下半部白色潘通色卡名牌（保留长署名宽度保护，防长署名与克莱因蓝标题相撞）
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
      k.text(k.headline(view), lx, by + 94, {size: 16.5, weight: 700, fill: c.band, width: span - 48}),
      k.seal(view.owner, rx - 36, by + 32, 36, c.band),
      ownerName ? k.text(ownerName, rx - 46, by + 58, {size: 20, weight: 700, fill: c.ink, anchor: 'end', width: nameMaxW}) : '',
      `<line x1="${lx}" y1="${by + 122}" x2="${rx}" y2="${by + 122}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, by + 152, {size: 13.5, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, by + 186, {size: 22.5, weight: 800, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, by + 210, {size: 13, fill: c.muted, width: colW - 8}),
      );
    });

    // 放宽底部截止时间槽宽防截断
    out.push(
      k.lines(`“${k.subline(view)}”`, lx, sy + sh - 38, 19, {size: 13, weight: 600, fill: c.muted, width: 288, maxLines: 2}),
      k.text(cutTxt || `SWATCH · ${view.date_key.slice(0, 4)}`, rx, sy + sh - 22, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 164, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m30', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
