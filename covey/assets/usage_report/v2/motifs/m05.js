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
    const cutTxt = k.cutoffText(view);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m05">`,
      `<defs>`,
      `<pattern id="m05-bg" width="12" height="12" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="0.9" fill="${c.ink}" fill-opacity="0.1"/></pattern>`,
      `<pattern id="m05-dots-a" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.4" fill="${c.ink}"/></pattern>`,
      `<pattern id="m05-dots-b" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.4" fill="${c.band}"/></pattern>`,
      k.hatchDef('m05-hatch', c.ink, 0.5, 7),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m05-bg)"/>`,
    ];

    // 顶栏：双色套印印章 + 真名（防满宽撞署名）
    const tag = isDaily ? '日报' : `近 ${m.days} 天周报`;
    const stamp = k.badge(tag, 38, 30, {h: 34, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 155});
    out.push(stamp.svg);
    const dateRange = view.since === view.until ? k.shortDate(view.until) : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    out.push(k.text(dateRange, 38 + stamp.width + 10, 53, {size: 14.5, weight: 700, fill: c.ink, mono: true, width: 152}));
    out.push(k.seal(view.owner, 526, 29, 36, c.ink));
    if (view.owner.name) {
      out.push(k.text(view.owner.name, 516, 55, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 145}));
    }

    // 主角数字区：始终以累计工时当题眼，折算工作日放胶囊备注，tspan 同基线紧排
    const kicker = isDaily ? '这一天，AI 累计干活' : `近 ${m.days} 天，AI 累计干活`;
    out.push(
      k.text(kicker, 38, 106, {size: 16.5, weight: 700, fill: c.band, width: 520}),
      k.numUnit(k.one(m.hours), '小时', 36, 192, {
        size: 86, unitSize: 28, weight: 800, unitWeight: 700, fill: c.ink, width: 520, track: -3, dx: 10,
      }),
    );
    const chipStr = `折合 ${k.one(m.workdays)} 个工作日`;
    const chip = k.badge(chipStr, 38, 210, {h: 28, px: 11, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, maxW: 205, num: true});
    out.push(chip.svg);
    out.push(k.text(k.headline(view), 38 + chip.width + 12, 230, {size: 17.5, weight: 700, fill: c.body, width: 524 - chip.width - 12}));
    out.push(`<line x1="38" y1="254" x2="562" y2="254" stroke="${c.ink}" stroke-width="2.5"/>`);

    // 孔版套印柱状图（错版阴影停在零线以上不压基线，周报未完结末日斜纹，日报写清 3 小时区间）
    const chartTitle = isDaily ? '0–24 点每 3 小时累计工时（小时）' : `近 ${m.days} 天每日工时（小时）`;
    out.push(
      k.text(chartTitle, 38, 286, {size: 14.5, weight: 700, fill: c.ink, width: 320}),
      k.text(cutTxt || (isDaily ? '深红为最高峰时段' : '深红为本周最猛一天'), 562, 286, {size: 13.5, weight: 700, fill: c.band, anchor: 'end', width: 200}),
    );
    const baseY = 528, chartH = 198, startX = 44, usableW = 512;
    const step = usableW / Math.max(1, items.length);
    const bw = Math.min(54, step * 0.68);
    items.forEach((it, idx) => {
      const bx = startX + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 18}" width="${bw.toFixed(1)}" height="18" fill="url(#m05-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1.2" stroke-dasharray="3 2"/>`);
        out.push(k.text('未到', (bx + bw / 2).toFixed(1), baseY - 24, {size: 12.5, weight: 600, fill: c.muted, anchor: 'middle'}));
      } else if (it.value > 0) {
        const bh = Math.max(14, (it.value / top) * chartH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m05-hatch)" stroke="${c.ink}" stroke-width="2" stroke-dasharray="4 3"/>`);
        } else {
          out.push(`<rect x="${(bx + 5).toFixed(1)}" y="${Math.max(by - 4, baseY - chartH - 4).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(8, bh - 2).toFixed(1)}" fill="url(#${hi ? 'm05-dots-a' : 'm05-dots-b'})" fill-opacity="0.58"/>`);
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.band : c.ink}" fill-opacity="0.93"/>`);
        }
        const valLbl = k.one(it.value) + (it.isPartial ? '*' : '');
        out.push(k.text(valLbl, (bx + bw / 2).toFixed(1), (by - 10).toFixed(1), {size: hi ? 15.5 : 13.5, weight: 700, fill: hi ? c.band : c.ink, anchor: 'middle', num: true}));
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), baseY + 22, {size: isDaily ? 12.5 : 14, weight: 700, fill: c.body, anchor: 'middle', mono: isDaily}));
      if (!isDaily) {
        out.push(k.text(it.date, (bx + bw / 2).toFixed(1), baseY + 41, {size: 12.5, fill: c.muted, anchor: 'middle', mono: true}));
      }
    });
    out.push(`<line x1="38" y1="${baseY}" x2="562" y2="${baseY}" stroke="${c.ink}" stroke-width="2"/>`);

    // 底部三栏与落款
    out.push(`<line x1="38" y1="598" x2="562" y2="598" stroke="${c.ink}" stroke-width="2.5"/>`);
    const colW = 524 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = 38 + idx * colW;
      out.push(
        k.text(item.label, cx, 630, {size: 14, weight: 700, fill: c.band, width: colW - 10}),
        k.text(item.value, cx, 668, {size: 27, weight: 800, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, cx, 694, {size: 13.5, fill: c.muted, width: colW - 10}),
      );
    });
    out.push(
      `<line x1="38" y1="734" x2="562" y2="734" stroke="${c.ink}" stroke-opacity="0.3" stroke-width="1.2"/>`,
      k.text(`“${k.subline(view)}”`, 38, 774, {size: 15, weight: 700, fill: c.body, width: 386}),
      k.text('Covey 孔版印记', 562, 774, {size: 13, weight: 700, fill: c.ink, anchor: 'end', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m05', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
