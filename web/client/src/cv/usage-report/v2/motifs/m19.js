// m19 独立报纸头版：淡暖新闻纸 + 粗细双线报头 + 跨栏宋体头条与双栏快讯。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '新闻纸黑墨', paper: '#EFECE3', box: '#F7F5EE', ink: '#1A1917', muted: '#524D45', band: '#1A1917', band_ink: '#EFECE3', bar2: '#6D685F', rule: '#B5B0A3'},
    {name: '淡米墨绿', paper: '#EEF1EA', box: '#F6F8F3', ink: '#182C25', muted: '#4B5D56', band: '#182C25', band_ink: '#EEF1EA', bar2: '#63786F', rule: '#B2BDB7'},
  ];

  function buildDispatch(view, k) {
    const m = view.metrics, parts = [];
    parts.push(`【本报专电】本期 AI 合计干活 ${k.one(m.hours)} 小时，折合 ${k.one(m.workdays)} 个工作日。`);
    if (m.done > 0) {
      parts.push(`累计做完 ${k.comma(m.done)} 轮任务` + (k.has(view, 'pass_rate') ? `，一次跑通率 ${k.pct(m.pass_rate)}。` : '。'));
    }
    if (k.has(view, 'night_hours')) {
      parts.push(`凌晨 0–7 点无人值守期间自动跑完 ${k.one(m.night_hours)} 小时。`);
    }
    if (view.no_interrupt) {
      parts.push('全程零打扰安静收尾。');
    } else if (k.has(view, 'ask_every')) {
      parts.push(`平均每 ${k.every(m.ask_every)} 轮才询问一次。`);
    }
    const tl = k.toolsLine(view);
    if (tl) parts.push(`主力搭档：${tl}。`);
    return parts.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const lx = 34, rx = 566, span = rx - lx;
    const isDaily = view.period === 'daily';
    const briefs = k.cards(view).slice(0, 4);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m19">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 报头（粗线 + 双细线）
      `<rect x="${lx}" y="24" width="${span}" height="4" fill="${c.ink}"/>`,
      k.text(isDaily ? 'COVEY 日报' : 'COVEY 周报', W / 2, 74, {size: 38, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'middle', track: 5}),
      `<line x1="${lx}" y1="88" x2="${rx}" y2="88" stroke="${c.ink}" stroke-width="1"/>`,
      k.text(view.since === view.until ? view.until : `${view.since} – ${k.shortDate(view.until)}`, lx, 108, {size: 12.5, weight: 700, fill: c.ink, mono: true}),
      k.text(view.owner.name ? `特约主角：${view.owner.name}` : '特约专版', W / 2, 108, {size: 13, weight: 700, fill: c.ink, anchor: 'middle', width: 200}),
      k.text(k.has(view, 'streak') ? `连刊第 ${m.streak} 天` : `共 ${m.days} 天`, rx, 108, {size: 12.5, weight: 700, fill: c.ink, anchor: 'end', num: true}),
      `<line x1="${lx}" y1="118" x2="${rx}" y2="118" stroke="${c.ink}" stroke-width="2.5"/>`,
      `<line x1="${lx}" y1="123" x2="${rx}" y2="123" stroke="${c.ink}" stroke-width="1"/>`,
    ];

    // 跨栏头版头条
    out.push(
      k.badge(`头版快讯 · ${view.label}`, lx, 138, {h: 24, px: 10, size: 12.5, weight: 700, bg: c.band, fg: c.band_ink, maxW: 320, num: true}).svg,
      k.text(k.headline(view), lx, 212, {size: 42, weight: 700, fill: c.ink, family: k.SERIF, width: span}),
      k.lines(k.subline(view), lx, 244, 24, {size: 15.5, weight: 500, fill: c.muted, width: span, maxLines: 2}),
      `<line x1="${lx}" y1="286" x2="${rx}" y2="286" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 双栏主体（左栏：大数字 + 专电正文；右栏：图一柱图 + 2×2 快讯）
    const midX = 278;
    out.push(`<line x1="${midX}" y1="302" x2="${midX}" y2="736" stroke="${c.rule}" stroke-width="1"/>`);
    // 左栏
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 62, 165);
    out.push(
      k.text(isDaily ? '全天累计干活' : `近 ${m.days} 天累计干活`, lx, 326, {size: 12, weight: 700, fill: c.muted}),
      k.text(hStr, lx - 2, 396, {size: hSize, weight: 800, fill: c.ink, width: 165, track: -2, num: true}),
      k.text('小时', (lx + 4 + k.measure(hStr, hSize)).toFixed(1), 394, {size: 19, weight: 700, fill: c.ink}),
      k.text(`折合 ${k.one(m.workdays)} 个工作日`, lx, 424, {size: 14, weight: 700, fill: c.ink, width: 226}),
      `<line x1="${lx}" y1="440" x2="${midX - 18}" y2="440" stroke="${c.rule}" stroke-width="1"/>`,
      k.lines(buildDispatch(view, k), lx, 470, 26, {size: 14.5, fill: c.ink, width: 226, maxLines: 10}),
    );

    // 右栏：图一框 + 2×2 实绩简讯
    const rlx = midX + 18, rSpan = rx - rlx;
    const fx = rlx, fy = 304, fw = rSpan, fh = 194;
    out.push(`<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="${c.box}" stroke="${c.ink}" stroke-width="1.5"/>`);
    const figCap = isDaily ? '图一 · 24 小时出活（深黑为 0–7 点）' : `图一 · 近 ${m.days} 天每日出活（深黑为最高）`;
    out.push(k.text(figCap, fx + 12, fy + 24, {size: 11.5, weight: 700, fill: c.ink, width: fw - 24}));
    const chX = fx + 12, chW = fw - 24, baseY = fy + 162, chH = 120;
    out.push(`<line x1="${chX}" y1="${baseY}" x2="${chX + chW}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.2"/>`);
    if (isDaily) {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001), bw = 8, step = (chW - bw) / 23;
      hourly.forEach((v, i) => {
        const bh = v > 0 ? Math.max(5, (v / top) * chH) : 2;
        out.push(`<rect x="${(chX + i * step).toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${i < 7 ? c.ink : c.bar2}"/>`);
      });
      out.push(
        k.text('00 时', chX, fy + 182, {size: 11, fill: c.muted, mono: true}),
        k.text('12 时', (chX + chW / 2).toFixed(1), fy + 182, {size: 11, fill: c.muted, anchor: 'middle', mono: true}),
        k.text('23 时', chX + chW, fy + 182, {size: 11, fill: c.muted, anchor: 'end', mono: true}),
      );
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const pk = k.peakInfo(view).index;
      const step = chW / Math.max(1, days.length), bw = Math.min(24, step * 0.65);
      days.forEach((d, i) => {
        const bh = d.hours > 0 ? Math.max(6, (d.hours / top) * chH) : 2;
        const bx = chX + i * step + (step - bw) / 2;
        out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${i === pk ? c.ink : c.bar2}"/>`);
        out.push(k.text(d.weekday.replace(/^周/, ''), (bx + bw / 2).toFixed(1), fy + 182, {size: 11, weight: 700, fill: c.muted, anchor: 'middle'}));
      });
    }

    // 2×2 快讯指标
    briefs.forEach((b, idx) => {
      const bx = rlx + (idx % 2) * (rSpan / 2);
      const by = 532 + Math.floor(idx / 2) * 102;
      out.push(
        k.text(b.label, bx, by, {size: 12, weight: 700, fill: c.muted, width: rSpan / 2 - 8}),
        k.text(b.value, bx, by + 34, {size: 23, weight: 800, fill: c.ink, width: rSpan / 2 - 8, num: true}),
        k.text(b.sub, bx, by + 56, {size: 11.5, fill: c.muted, width: rSpan / 2 - 8}),
      );
    });

    // 报底栏与私章
    out.push(
      `<line x1="${lx}" y1="748" x2="${rx}" y2="748" stroke="${c.ink}" stroke-width="2"/>`,
      k.seal(view.owner, lx, 760, 36, c.ink),
      k.text('Covey 个人战报 · 头版号外', lx + 46, 784, {size: 13, weight: 700, fill: c.muted, width: 250}),
      k.text(view.footnote || '编辑部校对：全篇实测无虚数', rx, 784, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 240}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m19', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
