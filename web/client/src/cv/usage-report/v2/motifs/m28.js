// m28 掌机像素卡带：经典暖灰掌机外壳 + 橄榄绿 8-Bit 像素方块柱与 A、B 按键。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典灰橄榄', backdrop: '#DEDAD0', shadow: '#C0BBB0', paper: '#ECEAE2', ink: '#1F2226', muted: '#525760', bezel: '#555A66', bezelInk: '#E3E6EC', band: '#B8C68E', band_ink: '#1B2E18', lcdMid: '#36542B', lcdBorder: '#2B3922', btn: '#9E2448', btnDark: '#63132B', btnInk: '#FFFFFF', rule: '#C8C4B8'},
    {name: '靛壳海盐屏', backdrop: '#D4DCE4', shadow: '#B5C2CE', paper: '#E8EDF2', ink: '#1A2430', muted: '#4A5969', bezel: '#3E4D5E', bezelInk: '#E2E9F0', band: '#A8CFC6', band_ink: '#152E2B', lcdMid: '#2D5C57', lcdBorder: '#1E3C39', btn: '#214A8F', btnDark: '#132C59', btnInk: '#FFFFFF', rule: '#C2CDD8'},
  ];

  function shellPath(x, y, w, h, r, rbr) {
    return `M ${x + r} ${y} H ${x + w - r} A ${r} ${r} 0 0 1 ${x + w} ${y + r} V ${y + h - rbr} A ${rbr} ${rbr} 0 0 1 ${x + w - rbr} ${y + h} H ${x + r} A ${r} ${r} 0 0 1 ${x} ${y + h - r} V ${y + r} A ${r} ${r} 0 0 1 ${x + r} ${y} Z`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const sx = 32, sy = 26, sw = 536, sh = 768;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', value: 0};
    const cards = k.cards(view).slice(0, 3);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m28">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<path d="${shellPath(sx + 6, sy + 10, sw, sh, 18, 46)}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<path d="${shellPath(sx, sy, sw, sh, 18, 46)}" fill="${c.paper}" stroke="${c.ink}" stroke-width="3"/>`,

      // 屏幕深灰外框
      `<path d="${shellPath(sx + 26, sy + 24, sw - 52, 404, 12, 28)}" fill="${c.bezel}"/>`,
      `<circle cx="${sx + 50}" cy="${sy + 48}" r="4.5" fill="#E04E4E"/>`,
      k.text('POWER', sx + 60, sy + 52, {size: 11, weight: 700, fill: c.bezelInk, mono: true}),
      k.text('COVEY POCKET · 8-BIT', sx + sw - 44, sy + 52, {size: 11, weight: 700, fill: c.bezelInk, anchor: 'end', mono: true}),

      // 橄榄绿 8-Bit 液晶屏
      `<rect x="${sx + 44}" y="${sy + 68}" width="${sw - 88}" height="340" fill="${c.band}" stroke="${c.lcdBorder}" stroke-width="3"/>`,
    ];

    const lx = sx + 62, rx = sx + sw - 62, span = rx - lx;
    // 液晶屏顶部状态条
    out.push(
      k.badge(view.label, lx, sy + 84, {h: 24, px: 10, size: 12.5, weight: 700, bg: c.band_ink, fg: c.band, maxW: 245, num: true}).svg,
      k.text(k.has(view, 'streak') ? `STREAK ×${m.streak}` : `DAYS ×${m.days}`, rx, sy + 101, {size: 12, weight: 700, fill: c.band_ink, anchor: 'end', mono: true}),
      `<line x1="${lx}" y1="${sy + 118}" x2="${rx}" y2="${sy + 118}" stroke="${c.band_ink}" stroke-width="2"/>`,
    );

    // 液晶屏分数大字（用 tspan 紧跟单位，避免等宽字与“小时”贴边相撞）
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 50, 175);
    out.push(
      `<text x="${lx}" y="${sy + 178}" font-family='${k.MONO}' font-size="${hSize}" font-weight="800" fill="${c.band_ink}" letter-spacing="-2">${k.esc(hStr)}<tspan dx="6" font-family='${k.SANS}' font-size="18" font-weight="700" letter-spacing="0">小时</tspan></text>`,
      k.text(`约等于 ${k.one(m.workdays)} 工作日`, rx, sy + 154, {size: 13.5, weight: 700, fill: c.band_ink, anchor: 'end', width: 175, num: true}),
      k.text(`${isDaily ? `${pkItem.short} 时` : pkItem.label}最高 ${k.one(pkItem.value)} 小时`, rx, sy + 176, {size: 12, weight: 700, fill: c.lcdMid, anchor: 'end', width: 175, num: true}),
    );

    // 8-Bit 像素方块柱阵
    const baseY = sy + 368;
    out.push(`<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.band_ink}" stroke-width="2"/>`);
    const step = span / Math.max(1, items.length);
    const bw = Math.min(36, step * 0.68);
    items.forEach((it, idx) => {
      const blocks = it.value > 0 ? Math.max(2, Math.round((it.value / maxV) * 9)) : 1;
      const bx = lx + idx * step + (step - bw) / 2;
      const fill = idx === pk ? c.band_ink : c.lcdMid;
      for (let b = 0; b < blocks; b += 1) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 14 - b * 15}" width="${bw.toFixed(1)}" height="10" fill="${fill}" fill-opacity="${it.value > 0 ? 1 : 0.35}"/>`);
      }
      out.push(k.text(isDaily ? `${it.short} 时` : it.label, (bx + bw / 2).toFixed(1), baseY + 22, {size: 12, weight: 700, fill: c.band_ink, anchor: 'middle'}));
    });

    // 玩家信息与经典 A / B 圆键
    const cy = sy + 462;
    out.push(
      k.seal(view.owner, sx + 28, cy + 8, 40, c.ink),
      k.text('PLAYER 1', sx + 80, cy + 16, {size: 11.5, weight: 700, fill: c.muted, mono: true}),
      k.text(view.owner.name || '匿名玩家', sx + 80, cy + 48, {size: 27, weight: 800, fill: c.ink, width: 245}),
      k.lines(k.headline(view), sx + 28, cy + 84, 22, {size: 15, weight: 700, fill: c.muted, width: 325, maxLines: 2}),
      // B 键（略低）与 A 键（略高）
      `<circle cx="${sx + sw - 114}" cy="${cy + 60}" r="23" fill="${c.btnDark}"/>`,
      `<circle cx="${sx + sw - 114}" cy="${cy + 56}" r="23" fill="${c.btn}"/>`,
      k.text('B', sx + sw - 114, cy + 62, {size: 16, weight: 800, fill: c.btnInk, anchor: 'middle', mono: true}),
      `<circle cx="${sx + sw - 54}" cy="${cy + 40}" r="23" fill="${c.btnDark}"/>`,
      `<circle cx="${sx + sw - 54}" cy="${cy + 36}" r="23" fill="${c.btn}"/>`,
      k.text('A', sx + sw - 54, cy + 42, {size: 16, weight: 800, fill: c.btnInk, anchor: 'middle', mono: true}),
    );

    // 底部三栏过关实绩
    const stY = sy + 622;
    out.push(`<line x1="${sx + 28}" y1="${stY}" x2="${sx + sw - 28}" y2="${stY}" stroke="${c.rule}" stroke-width="2"/>`);
    const colW = (sw - 56) / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = sx + 28 + idx * colW;
      out.push(
        k.text(item.label, gx, stY + 32, {size: 12, weight: 700, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, stY + 66, {size: 22, weight: 800, fill: c.ink, width: colW - 8, num: true}),
        k.text(item.sub, gx, stY + 90, {size: 11.5, fill: c.muted, width: colW - 8}),
      );
    });
    if (view.footnote) {
      out.push(k.text(view.footnote, sx + 28, sy + sh - 18, {size: 11.5, fill: c.muted, width: sw - 90}));
    }
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m28', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
