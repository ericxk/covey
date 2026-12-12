// m03 航空登机牌：亮色顶栏 + 半圆撕口虚线 + 5×5 对称几何印记。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '航空钴蓝', backdrop: '#DCE3EE', shadow: '#C1CCE0', paper: '#FCFBF7', ink: '#111827', muted: '#525C6E', band: '#1746D6', band_ink: '#FFFFFF', tint: '#F1F4FA', rule: '#E4E7EF', cells: ['#E6E9F0', '#9AB2F5', '#4D74E8', '#1746D6']},
    {name: '远洋墨绿', backdrop: '#D4DFDB', shadow: '#B7C8C2', paper: '#FCFBF7', ink: '#13241E', muted: '#465D54', band: '#145C46', band_ink: '#FFFFFF', tint: '#EEF6F3', rule: '#DCE8E3', cells: ['#E3ECE8', '#8DC4B2', '#3F8E75', '#145C46']},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 40, cy = 30, cw = 520, ch = 760, lx = 72, rx = 528, span = rx - lx;
    const spanInfo = k.activeSpan(view);
    const cards = k.cards(view).slice(0, 3);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m03">`,
      `<defs><clipPath id="m03-clip"><rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="22"/></clipPath></defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${cx + 4}" y="${cy + 10}" width="${cw}" height="${ch}" rx="22" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<g clip-path="url(#m03-clip)">`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" fill="${c.paper}"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="78" fill="${c.band}"/>`,
    ];

    // 亮色顶栏
    out.push(k.text('Covey 战报登机牌', lx, cy + 47, {size: 19, weight: 700, fill: c.band_ink, width: 200}));
    const pill = k.badge(view.label, rx, cy + 23, {h: 32, px: 14, size: 14, weight: 700, bg: c.paper, fg: c.band, rx: 16, align: 'right', maxW: 250, num: true});
    out.push(pill.svg);

    // 持票人行
    out.push(k.seal(view.owner, lx, 130, 42, c.band));
    out.push(
      k.text(view.owner.name ? '持票人' : '匿名航程', lx + 54, 146, {size: 12, weight: 600, fill: c.muted}),
      k.text(view.owner.name || 'Covey 旅客', lx + 54, 173, {size: 24, weight: 700, fill: c.ink, width: 230}),
    );
    const rightTag = view.no_interrupt ? '全程没打扰'
      : k.has(view, 'streak') ? `连跑 ${m.streak} 天`
        : k.has(view, 'peak') ? `最高 ${m.peak} 个 AI` : `${m.days} 天记录`;
    out.push(k.badge(rightTag, rx, 136, {h: 30, px: 12, size: 13, weight: 700, bg: c.tint, fg: c.band, rx: 8, align: 'right', maxW: 150}).svg);
    out.push(`<line x1="${lx}" y1="192" x2="${rx}" y2="192" stroke="${c.rule}" stroke-width="1.5"/>`);

    // 航程起止
    const midText = k.has(view, 'pass_rate') ? `${k.pct(m.pass_rate)} 顺利抵达` : `累计 ${k.comma(m.done)} 轮抵达`;
    out.push(
      k.text(spanInfo.from, lx, 240, {size: 28, weight: 700, fill: c.ink, mono: true}),
      k.text(spanInfo.fromSub, lx, 260, {size: 12, fill: c.muted}),
      k.text(midText, W / 2, 224, {size: 12.5, weight: 700, fill: c.band, anchor: 'middle', width: 170}),
      `<line x1="210" y1="242" x2="384" y2="242" stroke="${c.band}" stroke-width="2" stroke-dasharray="4 4"/>`,
      `<circle cx="210" cy="242" r="4" fill="${c.band}"/>`,
      `<polygon points="392,242 380,236 383,242 380,248" fill="${c.band}"/>`,
      k.text(spanInfo.to, rx, 240, {size: 28, weight: 700, fill: c.ink, anchor: 'end', mono: true}),
      k.text(spanInfo.toSub, rx, 260, {size: 12, fill: c.muted, anchor: 'end'}),
    );

    // 浅底主角工时块
    out.push(`<rect x="${lx}" y="284" width="${span}" height="106" rx="14" fill="${c.tint}"/>`);
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 58, 180);
    out.push(
      k.text(hStr, lx + 22, 354, {size: hSize, weight: 800, fill: c.band, width: 180, track: -2, num: true}),
      k.text('小时', (lx + 28 + k.measure(hStr, hSize)).toFixed(1), 352, {size: 20, weight: 700, fill: c.band}),
      k.text(`约等于 ${k.one(m.workdays)} 个工作日`, rx - 22, 332, {size: 19, weight: 700, fill: c.ink, anchor: 'end', width: 210, num: true}),
      k.text(view.fallback || 'AI 累计干活时长', rx - 22, 358, {size: 13, fill: c.muted, anchor: 'end', width: 210}),
    );

    // 三栏登机口实绩
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, 428, {size: 12, weight: 600, fill: c.muted, width: colW - 10}),
        k.text(item.value, gx, 460, {size: 23, weight: 700, fill: c.ink, width: colW - 10, num: true}),
        k.text(item.sub, gx, 482, {size: 11.5, fill: c.muted, width: colW - 10}),
      );
    });

    // 撕口虚线
    const tearY = 530;
    out.push(`<line x1="${cx}" y1="${tearY}" x2="${cx + cw}" y2="${tearY}" stroke="${c.rule}" stroke-width="2" stroke-dasharray="6 5"/>`);

    // 副券活跃格
    const isDaily = view.period === 'daily';
    out.push(
      k.text(isDaily ? '24 小时活跃格（颜色越深越忙）' : `近 ${m.days} 天每日活跃度`, lx, 568, {size: 12, fill: c.muted, width: 280}),
      k.text(view.footnote || (k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : view.date_key), rx, 568, {size: 12, fill: c.muted, anchor: 'end', width: 170, mono: !view.footnote}),
    );
    if (isDaily) {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001), dw = 14, step = (span - dw) / 23;
      hourly.forEach((v, i) => {
        const lvl = v <= 0 ? 0 : v < top * 0.35 ? 1 : v < top * 0.7 ? 2 : 3;
        out.push(`<rect x="${(lx + i * step).toFixed(1)}" y="582" width="${dw}" height="28" rx="3" fill="${c.cells[lvl]}"/>`);
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const gap = 8, bw = (span - gap * (Math.max(1, days.length) - 1)) / Math.max(1, days.length);
      days.forEach((d, i) => {
        const lvl = d.hours <= 0 ? 0 : d.hours < top * 0.35 ? 1 : d.hours < top * 0.7 ? 2 : 3;
        const bx = lx + i * (bw + gap);
        out.push(`<rect x="${bx.toFixed(1)}" y="582" width="${bw.toFixed(1)}" height="28" rx="4" fill="${c.cells[lvl]}"/>`);
        out.push(k.text(d.weekday, (bx + bw / 2).toFixed(1), 626, {size: 11, weight: 600, fill: c.muted, anchor: 'middle'}));
      });
    }

    // 副券底栏：金句 + 5×5 对称几何印记
    out.push(
      k.lines(k.headline(view), lx, 666, 26, {size: 19, weight: 700, fill: c.ink, width: 356, maxLines: 2}),
      k.text(k.toolsLine(view) || k.subline(view), lx, 728, {size: 13, fill: c.muted, width: 356}),
      k.gridMark(view.owner, rx - 76, 650, 76, c.band, c.tint, 10),
    );
    out.push('</g>');

    // 两侧真实半圆撕口（覆盖在卡片边缘上）
    out.push(
      `<circle cx="${cx}" cy="${tearY}" r="14" fill="${c.backdrop}"/>`,
      `<circle cx="${cx + cw}" cy="${tearY}" r="14" fill="${c.backdrop}"/>`,
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m03', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
