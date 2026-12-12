// m05 孔版专色画报：日本 Risograph 棉纸双色套印网点 + 7 天 / 8 时段雕塑粗柱。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '钴蓝朱红', paper: '#F8F3E8', ink: '#1A3BA8', muted: '#3F4A6B', band: '#C43419', band_ink: '#F8F3E8', body: '#1A2650'},
    {name: '松绿柿红', paper: '#F6F3EB', ink: '#175442', muted: '#3F5850', band: '#BF3A20', band_ink: '#F6F3EB', body: '#19352D'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const top = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = k.cards(view).slice(0, 3);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m05">`,
      `<defs>`,
      `<pattern id="m05-bg" width="12" height="12" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="0.9" fill="${c.ink}" fill-opacity="0.1"/></pattern>`,
      `<pattern id="m05-dots-a" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.5" fill="${c.ink}"/></pattern>`,
      `<pattern id="m05-dots-b" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.5" fill="${c.band}"/></pattern>`,
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m05-bg)"/>`,
    ];

    // 顶栏：双色套印印章 + 真名
    const tag = isDaily ? '日报' : `近 ${m.days} 天周报`;
    const stamp = k.badge(tag, 38, 30, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 160});
    out.push(stamp.svg);
    const dateRange = view.since === view.until ? k.shortDate(view.until) : `${k.shortDate(view.since)} – ${k.shortDate(view.until)}`;
    out.push(k.text(dateRange, 38 + stamp.width + 12, 53, {size: 15, weight: 700, fill: c.ink, mono: true, width: 170}));
    out.push(k.seal(view.owner, 526, 29, 36, c.ink));
    if (view.owner.name) {
      out.push(k.text(view.owner.name, 516, 55, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 145}));
    }

    // 主角数字区
    const kicker = isDaily ? '这一天，AI 替你扛下了' : `近 ${m.days} 天，AI 合起来替你顶了`;
    out.push(k.text(kicker, 38, 106, {size: 16, weight: 700, fill: c.band, width: 520}));
    const bigNum = isDaily ? k.one(m.hours) : k.one(m.workdays);
    const bigUnit = isDaily ? '小时' : '个工作日';
    const bigSize = k.fit(bigNum, 84, 300);
    out.push(
      k.text(bigNum, 36, 192, {size: bigSize, weight: 800, fill: c.ink, width: 300, track: -3, num: true}),
      k.text(bigUnit, (48 + k.measure(bigNum, bigSize)).toFixed(1), 190, {size: 28, weight: 700, fill: c.ink}),
    );
    const chipStr = isDaily ? `折合 ${k.one(m.workdays)} 个工作日` : `累计 ${k.one(m.hours)} 小时`;
    const chip = k.badge(chipStr, 38, 210, {h: 28, px: 10, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, maxW: 190, num: true});
    out.push(chip.svg);
    out.push(k.text(k.headline(view), 38 + chip.width + 12, 230, {size: 17, weight: 700, fill: c.body, width: 524 - chip.width - 12}));
    out.push(`<line x1="38" y1="254" x2="562" y2="254" stroke="${c.ink}" stroke-width="2.5"/>`);

    // 孔版套印柱状图
    const chartTitle = isDaily ? '全天分时段工时（每 3 小时 · 小时）' : `近 ${m.days} 天每日工时（小时）`;
    out.push(
      k.text(chartTitle, 38, 286, {size: 14, weight: 700, fill: c.ink, width: 320}),
      k.text(view.footnote || (isDaily ? '深红为最高峰时段' : '深红为本周最猛一天'), 562, 286, {size: 12.5, weight: 700, fill: c.band, anchor: 'end', width: 200}),
    );
    const baseY = 532, chartH = 204, startX = 46, usableW = 508;
    const step = usableW / Math.max(1, items.length);
    const bw = Math.min(54, step * 0.68);
    items.forEach((it, idx) => {
      const bh = it.value > 0 ? Math.max(14, (it.value / top) * chartH) : 4;
      const bx = startX + idx * step + (step - bw) / 2;
      const by = baseY - bh;
      const hi = idx === pk && it.value > 0;
      // 孔版错位网点套印阴影 + 主色柱
      out.push(`<rect x="${(bx + 6).toFixed(1)}" y="${(by + 5).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#${hi ? 'm05-dots-a' : 'm05-dots-b'})" fill-opacity="0.7"/>`);
      out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.band : c.ink}" fill-opacity="0.92"/>`);
      if (it.value > 0) {
        const valLbl = k.one(it.value) + (view.partial && idx === items.length - 1 ? '*' : '');
        out.push(k.text(valLbl, (bx + bw / 2).toFixed(1), (by - 10).toFixed(1), {size: hi ? 15 : 13, weight: 700, fill: hi ? c.band : c.ink, anchor: 'middle', num: true}));
      }
      out.push(k.text(isDaily ? `${it.short} 时` : it.label, (bx + bw / 2).toFixed(1), baseY + 22, {size: 13.5, weight: 700, fill: c.body, anchor: 'middle'}));
      if (!isDaily) {
        out.push(k.text(it.date, (bx + bw / 2).toFixed(1), baseY + 40, {size: 11, fill: c.muted, anchor: 'middle', mono: true}));
      }
    });
    out.push(`<line x1="38" y1="${baseY}" x2="562" y2="${baseY}" stroke="${c.ink}" stroke-width="2"/>`);

    // 底部三栏与落款
    out.push(`<line x1="38" y1="600" x2="562" y2="600" stroke="${c.ink}" stroke-width="2.5"/>`);
    const colW = 524 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = 38 + idx * colW;
      out.push(
        k.text(item.label, cx, 632, {size: 13, weight: 700, fill: c.band, width: colW - 10}),
        k.text(item.value, cx, 668, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, cx, 692, {size: 12, fill: c.muted, width: colW - 10}),
      );
    });
    out.push(
      `<line x1="38" y1="734" x2="562" y2="734" stroke="${c.ink}" stroke-opacity="0.3" stroke-width="1.2"/>`,
      k.text(`“${k.subline(view)}”`, 38, 774, {size: 14.5, weight: 700, fill: c.body, width: 396}),
      k.text('Covey 孔版印记', 562, 774, {size: 12, weight: 700, fill: c.ink, anchor: 'end', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m05', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
