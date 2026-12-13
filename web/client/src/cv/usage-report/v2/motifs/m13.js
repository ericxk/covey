// m13 图书馆借书卡：牛皮米黄借阅卡 + 顶部装订圆孔 + 全覆盖 8 段日报 / 7 日周报明细表与绿色圆印。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '牛皮森绿', backdrop: '#D6CEBE', shadow: '#B7AD9A', paper: '#F7F0DE', ink: '#2A2621', muted: '#5D5446', band: '#2A473E', band_ink: '#F7F0DE', red: '#8E3128', rule: '#B5A78C', line: '#C3D7DE', border: '#C6BA9F'},
    {name: '档案藏青', backdrop: '#CED5DC', shadow: '#AEB8C2', paper: '#F4F7FA', ink: '#1C2733', muted: '#4E5D6C', band: '#1F3A56', band_ink: '#F4F7FA', red: '#9A2E25', rule: '#A5B4C2', line: '#CCD8E4', border: '#B7C4D0'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 40, cy = 28, cw = 520, ch = 764, lx = 72, rx = 528;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m13">`,
      `<defs>${k.hatchDef('m13-hatch', c.band, 0.45, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${cx + 6}" y="${cy + 8}" width="${cw}" height="${ch}" rx="6" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="6" fill="${c.paper}" stroke="${c.border}" stroke-width="1.5"/>`,
      // 顶部装订圆孔
      `<circle cx="${W / 2}" cy="${cy + 24}" r="11" fill="${c.backdrop}" stroke="${c.rule}" stroke-width="1.5"/>`,
    ];

    // 双红线卡头
    out.push(
      `<line x1="${lx}" y1="${cy + 48}" x2="${rx}" y2="${cy + 48}" stroke="${c.red}" stroke-width="2.5"/>`,
      k.text('COVEY 借阅登记卡', lx, cy + 78, {size: 21, weight: 700, fill: c.red, family: k.SERIF, track: 1.5}),
      k.badge(view.label, rx, cy + 56, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 230, num: true}).svg,
      `<line x1="${lx}" y1="${cy + 94}" x2="${rx}" y2="${cy + 94}" stroke="${c.red}" stroke-width="2.5"/>`,
    );

    // 借阅人与连跑元数据（保留宽度防长署名撞右列，右侧留出圆印空位）
    const metaRight = m.done > 0
      ? (k.has(view, 'streak') ? `连跑 ${m.streak} 天 · ${k.comma(m.done)} 轮` : `${k.comma(m.done)} 轮`)
      : (k.has(view, 'streak') ? `连跑 ${m.streak} 天` : `${m.days} 天记录`);
    out.push(
      k.text('借阅人', lx, cy + 116, {size: 13, fill: c.muted}),
      k.text(view.owner.name || '匿名借阅', lx, cy + 144, {size: 23, weight: 700, fill: c.ink, family: k.SERIF, width: 150}),
      k.text('连跑 / 完成', lx + 166, cy + 116, {size: 13, fill: c.muted}),
      k.text(metaRight, lx + 166, cy + 144, {size: 18, weight: 700, fill: c.ink, width: 185, num: true}),
      `<line x1="${lx}" y1="${cy + 160}" x2="${rx - 94}" y2="${cy + 160}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    // 倾斜绿色圆形馆藏印章（与下方工作日行留足空隙）
    const stampTop = k.has(view, 'pass_rate') ? '一次跑通' : '折合工日';
    const stampVal = k.has(view, 'pass_rate') ? k.pct(m.pass_rate) : `${k.one(m.workdays)} 天`;
    out.push(
      `<g transform="translate(${rx - 42},${cy + 136}) rotate(10)" opacity="0.92">`,
      `<circle cx="0" cy="0" r="35" fill="none" stroke="${c.band}" stroke-width="2.2"/>`,
      `<circle cx="0" cy="0" r="29" fill="none" stroke="${c.band}" stroke-width="1"/>`,
      k.text(stampTop, 0, -6, {size: 11.5, weight: 700, fill: c.band, anchor: 'middle'}),
      k.text(stampVal, 0, 14, {size: 15, weight: 800, fill: c.band, anchor: 'middle', num: true, width: 54}),
      '</g>',
    );

    // 主角数字行（tspan 同基线紧排）
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx, cy + 226, {
        size: 56, unitSize: 21, weight: 800, unitWeight: 700, fill: c.band, width: 235, track: -2, dx: 8,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, rx, cy + 210, {size: 17.5, weight: 700, fill: c.red, anchor: 'end', width: 208, num: true}),
      k.text(k.has(view, 'peak') ? `最多 ${m.peak} 个 AI 并行` : k.headline(view), rx, cy + 234, {size: 13.5, fill: c.muted, anchor: 'end', width: 208}),
      `<line x1="${lx}" y1="${cy + 244}" x2="${rx}" y2="${cy + 244}" stroke="${c.red}" stroke-width="1.5"/>`,
    );

    // 借阅明细表格（浅蓝横格；日报合并时间列并画全 8 段 00–24 点，不截断 7 行上限）
    const thY = cy + 270;
    out.push(
      k.text(isDaily ? '时段区间' : '日期', lx, thY, {size: 13, weight: 700, fill: c.muted}),
      isDaily ? '' : k.text('星期', lx + 68, thY, {size: 13, weight: 700, fill: c.muted}),
      k.text('AI 干活', lx + 122, thY, {size: 13, weight: 700, fill: c.muted}),
      k.text('工时对比条', lx + 230, thY, {size: 13, weight: 700, fill: c.muted}),
      k.text('盖章', rx, thY, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
      `<line x1="${lx}" y1="${thY + 10}" x2="${rx}" y2="${thY + 10}" stroke="${c.red}" stroke-width="1.5"/>`,
    );
    const rowH = items.length >= 8 ? 42 : 46;
    items.forEach((it, idx) => {
      const ry = thY + 38 + idx * rowH;
      const hi = idx === pk && it.value > 0;
      const col = hi ? c.red : c.band;
      const bw = it.value > 0 ? Math.max(6, (it.value / maxV) * 126) : 0;
      const mark = hi
        ? (isDaily ? '最忙时段' : '本周最猛')
        : it.isFuture
          ? '未到'
          : it.isPartial
            ? `截至 ${view.cutoff}`
            : (it.value > 0 ? '' : '无记录');
      const barSvg = it.isFuture
        ? `<rect x="${lx + 230}" y="${ry - 9}" width="44" height="9" fill="url(#m13-hatch)" stroke="${c.band}" stroke-opacity="0.45" stroke-width="1"/>`
        : bw > 0
          ? (it.isPartial
            ? `<rect x="${lx + 230}" y="${ry - 9}" width="${bw.toFixed(1)}" height="9" fill="url(#m13-hatch)" stroke="${col}" stroke-width="1.4"/>`
            : `<rect x="${lx + 230}" y="${ry - 9}" width="${bw.toFixed(1)}" height="9" fill="${col}"/>`)
          : '';
      out.push(
        isDaily
          ? k.text(it.spanLabel, lx, ry, {size: 14, weight: hi ? 700 : 500, fill: c.ink, mono: true, width: 112})
          : k.text(it.date, lx, ry, {size: 14, fill: c.ink, mono: true, width: 62})
            + k.text(it.isPartial ? `${it.label}*` : it.label, lx + 68, ry, {size: 14, weight: hi ? 700 : 500, fill: c.ink, width: 48}),
        k.text(it.isFuture ? '—' : `${k.one(it.value)} 小时`, lx + 122, ry, {size: 14.5, weight: 700, fill: it.isFuture ? c.muted : col, num: true, width: 100}),
        barSvg,
        mark ? k.text(mark, rx, ry, {size: 13, weight: 700, fill: hi ? c.red : c.muted, anchor: 'end', width: 92}) : '',
        `<line x1="${lx}" y1="${ry + 13}" x2="${rx}" y2="${ry + 13}" stroke="${c.line}" stroke-width="1"/>`,
      );
    });

    // 底部落款与私章
    const cutTxt = k.cutoffText(view);
    out.push(
      `<line x1="${lx}" y1="${cy + 678}" x2="${rx}" y2="${cy + 678}" stroke="${c.band}" stroke-width="2"/>`,
      k.seal(view.owner, lx, cy + 694, 34, c.band),
      k.text(`“${k.headline(view)}”`, lx + 44, cy + 716, {size: 15, weight: 700, fill: c.band, width: 256}),
      k.text(cutTxt || 'CARD NO. 013', rx, cy + 716, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 152, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m13', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
