// m10 铁道硬板车票：日本怀旧切符薄荷绿底 + 检票圆缺口 + 折线里程图（去准点话术，补 3 小时区间与未完结虚线）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '薄荷切符', backdrop: '#23313B', paper: '#DDF0E7', fare: '#EEF8F3', ink: '#16304B', muted: '#334E63', band: '#16304B', band_ink: '#DDF0E7', accent: '#B33522', rule: '#8CB3A4'},
    {name: '暖黄硬票', backdrop: '#282520', paper: '#F4EBD0', fare: '#FAF5E6', ink: '#2B241B', muted: '#574C3E', band: '#2B241B', band_ink: '#F4EBD0', accent: '#AD3120', rule: '#C2B492'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 38, cy = 32, cw = 524, ch = 756, lx = 72, rx = 528, span = rx - lx;
    const isDaily = view.period === 'daily';
    const sp = k.activeSpan(view);
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m10">`,
      `<defs>`,
      `<clipPath id="m10-clip"><rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="10"/></clipPath>`,
      `<pattern id="m10-hatch" width="14" height="14" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)"><rect width="6" height="14" fill="${c.ink}" fill-opacity="0.035"/></pattern>`,
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<g clip-path="url(#m10-clip)">`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" fill="${c.paper}"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" fill="url(#m10-hatch)"/>`,
    ];

    // 顶栏
    out.push(
      k.text(isDaily ? 'COVEY 日行切符' : 'COVEY 周行切符', lx, cy + 52, {size: 22, weight: 700, fill: c.ink, track: 1.5}),
      k.badge(view.label, rx, cy + 28, {h: 30, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 240, num: true}).svg,
      `<rect x="${lx}" y="${cy + 70}" width="${span}" height="3" fill="${c.ink}"/>`,
    );

    // 始发与到站（去掉“准点率”误导，如实写完成占比）
    const passStr = k.has(view, 'pass_rate') ? `完成占比 ${k.pct(m.pass_rate)}` : `累计完成 ${k.comma(m.done)} 轮`;
    out.push(
      k.text(sp.from, lx, cy + 128, {size: 34, weight: 700, fill: c.ink, mono: true}),
      k.text(sp.fromSub, lx, cy + 150, {size: 13.5, weight: 600, fill: c.muted}),
      k.text(passStr, W / 2, cy + 112, {size: 14, weight: 700, fill: c.accent, anchor: 'middle', width: 175}),
      `<line x1="216" y1="${cy + 130}" x2="376" y2="${cy + 130}" stroke="${c.accent}" stroke-width="3"/>`,
      `<polygon points="386,${cy + 130} 372,${cy + 123} 372,${cy + 137}" fill="${c.accent}"/>`,
      k.text(sp.to, rx, cy + 128, {size: 34, weight: 700, fill: c.ink, anchor: 'end', mono: true}),
      k.text(sp.toSub, rx, cy + 150, {size: 13.5, weight: 600, fill: c.muted, anchor: 'end'}),
      `<line x1="${lx}" y1="${cy + 170}" x2="${rx}" y2="${cy + 170}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 票价框（tspan 同基线紧排，限宽 210 绝不撞右侧文案）
    const fy = cy + 190;
    out.push(
      `<rect x="${lx}" y="${fy}" width="${span}" height="96" fill="${c.fare}" stroke="${c.ink}" stroke-width="2"/>`,
      k.numUnit(k.one(m.hours), '小时', lx + 18, fy + 66, {
        size: 54, unitSize: 20, weight: 800, unitWeight: 700, fill: c.ink, width: 210, track: -2, dx: 7,
      }),
      k.text(`约等于 ${k.one(m.workdays)} 个工作日`, rx - 18, fy + 44, {size: 18.5, weight: 700, fill: c.accent, anchor: 'end', width: 205, num: true}),
      k.text(k.headline(view), rx - 18, fy + 72, {size: 14, weight: 600, fill: c.muted, anchor: 'end', width: 205}),
    );

    // 沿途折线里程图（标清 3 小时完整区间，末日未完结虚线空心点）
    const chY = cy + 318;
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const chTitle = isDaily
      ? `0–24 点 8 站曲线（${pkItem.spanLabel}累计 ${k.one(pkItem.value)} 小时）`
      : `沿途 ${items.length} 站每日工时（${pkItem.label}最忙 ${k.one(pkItem.value)} 小时）`;
    out.push(k.text(chTitle, lx, chY, {size: 13.5, weight: 700, fill: c.muted, width: span}));

    const baseY = chY + 124;
    out.push(`<line x1="${lx + 12}" y1="${baseY}" x2="${rx - 12}" y2="${baseY}" stroke="${c.rule}" stroke-width="1.3"/>`);
    const solidPts = [];
    let partialPair = null;
    const nodes = [];
    items.forEach((it, idx) => {
      const nx = items.length === 1 ? W / 2 : lx + 24 + (idx / (items.length - 1)) * (span - 48);
      const ny = baseY - 12 - (it.value / maxV) * 74;
      if (!it.isFuture) {
        if (it.isPartial && solidPts.length) {
          partialPair = [solidPts[solidPts.length - 1], [nx, ny]];
        } else {
          solidPts.push([nx, ny]);
        }
      }
      const hi = idx === pk && it.value > 0;
      if (!it.isFuture) {
        nodes.push(`<circle cx="${nx.toFixed(1)}" cy="${ny.toFixed(1)}" r="${hi ? 6 : 4.2}" fill="${it.isPartial ? c.paper : (hi ? c.accent : c.ink)}" stroke="${hi ? c.accent : c.ink}" stroke-width="2"/>`);
      }
      const tick = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      nodes.push(k.text(tick, nx.toFixed(1), baseY + 22, {size: isDaily ? 11.5 : 13, weight: 700, fill: c.ink, anchor: 'middle', mono: isDaily}));
      if (hi) {
        nodes.push(k.text(`${k.one(it.value)} 小时`, nx.toFixed(1), Math.max(chY + 24, ny - 12).toFixed(1), {size: 12.5, weight: 700, fill: c.accent, anchor: 'middle', num: true, halo: c.paper, haloWidth: 3}));
      }
    });
    if (solidPts.length >= 2) {
      out.push(`<polyline points="${solidPts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')}" fill="none" stroke="${c.ink}" stroke-width="2.5"/>`);
    }
    if (partialPair) {
      out.push(`<line x1="${partialPair[0][0].toFixed(1)}" y1="${partialPair[0][1].toFixed(1)}" x2="${partialPair[1][0].toFixed(1)}" y2="${partialPair[1][1].toFixed(1)}" stroke="${c.ink}" stroke-width="2.2" stroke-dasharray="5 4"/>`);
    }
    out.push(nodes.join(''));

    // 三栏车票实绩
    const gY = cy + 492;
    out.push(
      `<line x1="${lx}" y1="${gY}" x2="${rx}" y2="${gY}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="${gY + 100}" x2="${rx}" y2="${gY + 100}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, gY + 28, {size: 13.5, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, gY + 62, {size: 22.5, weight: 700, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, gY + 86, {size: 12.5, fill: c.muted, width: colW - 8}),
      );
    });

    // 底部乘车人与倾斜检票红章（拓宽红章防截断截止时间，去掉“准点抵达”）
    out.push(
      `<line x1="${lx}" y1="${cy + 644}" x2="${rx}" y2="${cy + 644}" stroke="${c.ink}" stroke-width="2.5"/>`,
      k.seal(view.owner, lx, cy + 662, 36, c.ink),
      k.text(view.owner.name ? `乘车人 · ${view.owner.name}` : '匿名切符', lx + 46, cy + 688, {size: 20, weight: 700, fill: c.ink, width: 205}),
      `<g transform="translate(${rx - 86},${cy + 680}) rotate(-3)">`,
      `<rect x="-86" y="-17" width="172" height="34" fill="none" stroke="${c.accent}" stroke-width="2"/>`,
      k.text(cutTxt || '检票核验 · 已收版', 0, 5, {size: 13, weight: 700, fill: c.accent, anchor: 'middle', width: 160}),
      '</g></g>',
      // 标志性右侧检票半圆缺口
      `<circle cx="${cx + cw}" cy="${cy + 368}" r="18" fill="${c.backdrop}"/>`,
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m10', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
