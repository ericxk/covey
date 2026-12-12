// m13 图书馆借书卡：牛皮米黄借阅卡 + 顶部装订圆孔 + 盖戳明细表与绿色圆印。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '牛皮森绿', backdrop: '#D6CEBE', shadow: '#B7AD9A', paper: '#F7F0DE', ink: '#2A2621', muted: '#5D5446', band: '#2A473E', band_ink: '#F7F0DE', red: '#8E3128', rule: '#B5A78C', line: '#C3D7DE', border: '#C6BA9F'},
    {name: '档案藏青', backdrop: '#CED5DC', shadow: '#AEB8C2', paper: '#F4F7FA', ink: '#1C2733', muted: '#4E5D6C', band: '#1F3A56', band_ink: '#F4F7FA', red: '#9A2E25', rule: '#A5B4C2', line: '#CCD8E4', border: '#B7C4D0'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 40, cy = 30, cw = 520, ch = 760, lx = 72, rx = 528, span = rx - lx;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 7);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m13">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${cx + 6}" y="${cy + 8}" width="${cw}" height="${ch}" rx="6" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="6" fill="${c.paper}" stroke="${c.border}" stroke-width="1.5"/>`,
      // 顶部装订圆孔
      `<circle cx="${W / 2}" cy="${cy + 26}" r="12" fill="${c.backdrop}" stroke="${c.rule}" stroke-width="1.5"/>`,
    ];

    // 双红线卡头
    out.push(
      `<line x1="${lx}" y1="${cy + 52}" x2="${rx}" y2="${cy + 52}" stroke="${c.red}" stroke-width="2.5"/>`,
      k.text('COVEY 借阅登记卡', lx, cy + 84, {size: 21, weight: 700, fill: c.red, family: k.SERIF, track: 1.5}),
      k.badge(view.label, rx, cy + 62, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 230, num: true}).svg,
      `<line x1="${lx}" y1="${cy + 100}" x2="${rx}" y2="${cy + 100}" stroke="${c.red}" stroke-width="2.5"/>`,
    );

    // 借阅人与连跑元数据（右侧留出圆印空位，不叠字）
    const metaRight = m.done > 0
      ? (k.has(view, 'streak') ? `${m.streak} 天 · ${k.comma(m.done)} 轮` : `${k.comma(m.done)} 轮`)
      : (k.has(view, 'streak') ? `连跑 ${m.streak} 天` : `${m.days} 天记录`);
    out.push(
      k.text('借阅人', lx, cy + 122, {size: 12, fill: c.muted}),
      k.text(view.owner.name || '匿名借阅', lx, cy + 150, {size: 23, weight: 700, fill: c.ink, family: k.SERIF, width: 150}),
      k.text('借期 / 轮次', lx + 166, cy + 122, {size: 12, fill: c.muted}),
      k.text(metaRight, lx + 166, cy + 150, {size: 19, weight: 700, fill: c.ink, width: 185, num: true}),
      `<line x1="${lx}" y1="${cy + 166}" x2="${rx - 94}" y2="${cy + 166}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    // 倾斜绿色圆形馆藏印章
    const stampTop = k.has(view, 'pass_rate') ? '一次跑通' : '折合工日';
    const stampVal = k.has(view, 'pass_rate') ? k.pct(m.pass_rate) : `${k.one(m.workdays)} 天`;
    out.push(
      `<g transform="translate(${rx - 44},${cy + 152}) rotate(10)" opacity="0.92">`,
      `<circle cx="0" cy="0" r="40" fill="none" stroke="${c.band}" stroke-width="2.2"/>`,
      `<circle cx="0" cy="0" r="33" fill="none" stroke="${c.band}" stroke-width="1"/>`,
      k.text(stampTop, 0, -8, {size: 11, weight: 700, fill: c.band, anchor: 'middle'}),
      k.text(stampVal, 0, 14, {size: 16.5, weight: 800, fill: c.band, anchor: 'middle', num: true, width: 60}),
      '</g>',
    );

    // 主角数字行
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 54, 175);
    out.push(
      k.text(hStr, lx, cy + 236, {size: hSize, weight: 800, fill: c.band, width: 175, track: -2, num: true}),
      k.text('小时', (lx + 6 + k.measure(hStr, hSize)).toFixed(1), cy + 234, {size: 20, weight: 700, fill: c.band}),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, rx, cy + 216, {size: 17.5, weight: 700, fill: c.red, anchor: 'end', width: 205, num: true}),
      k.text(k.has(view, 'peak') ? `最多 ${m.peak} 个 AI 并行` : k.headline(view), rx, cy + 238, {size: 12.5, fill: c.muted, anchor: 'end', width: 205}),
      `<line x1="${lx}" y1="${cy + 252}" x2="${rx}" y2="${cy + 252}" stroke="${c.red}" stroke-width="1.5"/>`,
    );

    // 借阅明细表格（浅蓝横格）
    const thY = cy + 278;
    out.push(
      k.text(isDaily ? '时段' : '日期', lx, thY, {size: 12, weight: 700, fill: c.muted}),
      k.text(isDaily ? '起止' : '星期', lx + 72, thY, {size: 12, weight: 700, fill: c.muted}),
      k.text('AI 干活', lx + 132, thY, {size: 12, weight: 700, fill: c.muted}),
      k.text('走势条', lx + 238, thY, {size: 12, weight: 700, fill: c.muted}),
      k.text('标记', rx, thY, {size: 12, weight: 700, fill: c.muted, anchor: 'end'}),
      `<line x1="${lx}" y1="${thY + 10}" x2="${rx}" y2="${thY + 10}" stroke="${c.red}" stroke-width="1.5"/>`,
    );
    const rowH = 44;
    items.slice(0, 7).forEach((it, idx) => {
      const ry = thY + 40 + idx * rowH;
      const hi = idx === pk && it.value > 0;
      const col = hi ? c.red : c.band;
      const bw = it.value > 0 ? Math.max(6, (it.value / maxV) * 124) : 0;
      const mark = hi ? (isDaily ? '最忙时段' : '本周最猛')
        : (view.partial && idx === items.length - 1 ? '今日实时' : (it.value > 0 ? '已登记' : '无记录'));
      out.push(
        k.text(isDaily ? `${it.short} 时` : it.date, lx, ry, {size: 13.5, fill: c.ink, mono: true}),
        k.text(isDaily ? it.date : it.label, lx + 72, ry, {size: 13.5, fill: c.ink, width: 54}),
        k.text(`${k.one(it.value)} 小时`, lx + 132, ry, {size: 14, weight: 700, fill: col, num: true, width: 96}),
        bw > 0 ? `<rect x="${lx + 238}" y="${ry - 9}" width="${bw.toFixed(1)}" height="9" fill="${col}"/>` : '',
        k.text(mark, rx, ry, {size: 12, weight: 700, fill: col, anchor: 'end', width: 76}),
        `<line x1="${lx}" y1="${ry + 14}" x2="${rx}" y2="${ry + 14}" stroke="${c.line}" stroke-width="1"/>`,
      );
    });

    // 底部落款与私章
    out.push(
      `<line x1="${lx}" y1="${cy + 676}" x2="${rx}" y2="${cy + 676}" stroke="${c.band}" stroke-width="2"/>`,
      k.seal(view.owner, lx, cy + 694, 34, c.band),
      k.text(`“${k.headline(view)}”`, lx + 44, cy + 716, {size: 14.5, weight: 700, fill: c.band, width: 278}),
      k.text(view.footnote || 'CARD NO. 013', rx, cy + 716, {size: 11.5, weight: 700, fill: c.muted, anchor: 'end', width: 132, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m13', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
