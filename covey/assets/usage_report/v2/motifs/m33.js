// m33 话题单行本：暖黄/亚麻海报纸面 + 倾斜精装硬壳书 + 随轮次增厚的层叠书页切口 + 丝带书签（绝不印话题标题）。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '琥珀书衣',
      paper: '#F6DF86',
      ink: '#17223B',
      muted: '#4A432C',
      cover: '#23519E',
      cover_dark: '#183A75',
      cover_ink: '#FFF8E2',
      page: '#FCF7E8',
      page_line: '#C5B68E',
      ribbon: '#C43822',
      band: '#17223B',
      band_ink: '#F6DF86',
      accent: '#A82D1A',
      rule: '#C9B25D',
    },
    {
      name: '赤陶布面',
      paper: '#F4EDE1',
      ink: '#1C1B19',
      muted: '#574F45',
      cover: '#9E3824',
      cover_dark: '#752517',
      cover_ink: '#FAF3E6',
      page: '#FFFDF8',
      page_line: '#C7BDAE',
      ribbon: '#1D4F7A',
      band: '#1C1B19',
      band_ink: '#FAF3E6',
      accent: '#9E3824',
      rule: '#CFC4B2',
    },
  ];

  function resolveBook(view, k) {
    const m = view.metrics || {};
    if (k.has(view, 'book') && m.book && Number(m.book.rounds || 0) > 0) {
      return {
        rounds: Math.max(1, Math.round(Number(m.book.rounds))),
        days: Math.max(1, Math.round(Number(m.book.days || 1))),
        hours: Number(m.book.hours || 0),
        since: m.book.since || view.since,
        until: m.book.until || view.until,
      };
    }
    const hard = m.battlefield && m.battlefield.hardest && Number(m.battlefield.hardest.rounds || 0) > 0
      ? m.battlefield.hardest
      : null;
    if (hard) {
      return {
        rounds: Math.max(1, Math.round(Number(hard.rounds))),
        days: Math.max(1, Math.round(Number(hard.days || 1))),
        hours: Number(hard.hours || 0),
        since: view.since,
        until: view.until,
      };
    }
    return {
      rounds: Math.max(1, Math.round(Number(m.created || m.done || 1))),
      days: Math.max(1, Math.round(Number(m.days || 1))),
      hours: Number(m.hours || 0),
      since: view.since,
      until: view.until,
    };
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const book = resolveBook(view, k);
    const lx = 44, rx = W - 44, span = rx - lx;

    const headTitle = book.days >= 7 ? '一件事，追成了单行本。' : '一件事，聊成了连载。';
    const spanTxt = k.dateRange(book.since, book.until);
    const headSub = k.spaced(`同一个话题，前后追了 ${book.days} 天（${spanTxt}）`);
    const comp = k.dedupCopy(view, ['book', 'hours']);

    // 精装书几何：书页厚度随轮次平方根增长，克制在 26–68px，切口细线真实呈现纸页层次
    const bw = 248, bh = 312;
    const bx = -bw / 2, by = -bh / 2;
    const depth = Math.max(26, Math.min(68, Math.round(20 + Math.sqrt(book.rounds) * 4.0)));
    const dx = Math.round(depth * 0.56);
    const dy = Math.round(depth * 0.62);
    const lineCount = Math.max(8, Math.min(34, Math.round(book.rounds <= 34 ? book.rounds : 18 + Math.sqrt(book.rounds))));

    const pageLines = [];
    for (let i = 1; i < lineCount; i += 1) {
      const t = i / lineCount;
      const ox = (dx * t).toFixed(1);
      const oy = (dy * t).toFixed(1);
      // 右切口竖页线 + 底切口横页线
      pageLines.push(
        `<line x1="${(bx + bw + Number(ox)).toFixed(1)}" y1="${(by + 5 + Number(oy)).toFixed(1)}" x2="${(bx + bw + Number(ox)).toFixed(1)}" y2="${(by + bh - 2 + Number(oy)).toFixed(1)}" stroke="${c.page_line}" stroke-width="0.9"/>`,
        `<line x1="${(bx + 10 + Number(ox)).toFixed(1)}" y1="${(by + bh + Number(oy)).toFixed(1)}" x2="${(bx + bw - 2 + Number(ox)).toFixed(1)}" y2="${(by + bh + Number(oy)).toFixed(1)}" stroke="${c.page_line}" stroke-width="0.9"/>`,
      );
    }

    // 书签丝带（从书页中缝垂下，带燕尾缺口）
    const ribX = bx + 154 + Math.round(dx * 0.5);
    const ribTop = by + bh + Math.round(dy * 0.48);
    const ribW = 22, ribH = 62;
    const ribbonPath = `M ${ribX} ${ribTop} L ${ribX + ribW} ${ribTop} L ${ribX + ribW} ${ribTop + ribH} L ${ribX + ribW / 2} ${ribTop + ribH - 13} L ${ribX} ${ribTop + ribH} Z`;

    // 硬壳底板与书页块多边形
    const backBoard = `${bx + dx + 3},${by + dy + 3} ${bx + bw + dx + 3},${by + dy + 3} ${bx + bw + dx + 3},${by + bh + dy + 3} ${bx + dx + 3},${by + bh + dy + 3}`;
    const shadowPoly = `${bx + dx + 18},${by + dy + 22} ${bx + bw + dx + 18},${by + dy + 22} ${bx + bw + dx + 18},${by + bh + dy + 22} ${bx + dx + 18},${by + bh + dy + 22}`;
    const rightPages = `${bx + bw},${by + 4} ${bx + bw + dx},${by + 4 + dy} ${bx + bw + dx},${by + bh + dy} ${bx + bw},${by + bh}`;
    const bottomPages = `${bx + 6},${by + bh} ${bx + bw},${by + bh} ${bx + bw + dx},${by + bh + dy} ${bx + 6 + dx},${by + bh + dy}`;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m33">`,
      `<defs>${k.grainDef('m33-grain', c.ink, 0.032)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m33-grain)"/>`,

      // 顶栏眉与标题区
      k.text(view.label, lx, 50, {size: 13.5, weight: 700, fill: c.muted, width: 375, num: true}),
      k.text('COVEY PRESS', rx, 50, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', mono: true, track: 1}),
      `<line x1="${lx}" y1="${64}" x2="${rx}" y2="${64}" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.text(headTitle, lx, 118, {size: 36, weight: 800, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headSub, lx, 154, {size: 16.5, weight: 600, fill: c.muted, width: span, num: true}),

      // 中央主角：微倾精装话题单行本
      `<g transform="translate(284, 378) rotate(-10)">`,
      `<polygon points="${shadowPoly}" fill="${c.ink}" fill-opacity="0.14"/>`,
      `<polygon points="${backBoard}" fill="${c.cover_dark}"/>`,
      `<polygon points="${rightPages}" fill="${c.page}" stroke="${c.ink}" stroke-width="1.4" stroke-linejoin="round"/>`,
      `<polygon points="${bottomPages}" fill="${c.page}" stroke="${c.ink}" stroke-width="1.4" stroke-linejoin="round"/>`,
      ...pageLines,
      `<path d="${ribbonPath}" fill="${c.ribbon}"/>`,
      // 硬壳封面与布面书脊
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="5" fill="${c.cover}" stroke="${c.ink}" stroke-width="1.6"/>`,
      `<rect x="${bx}" y="${by}" width="28" height="${bh}" rx="3" fill="${c.cover_dark}"/>`,
      `<line x1="${bx + 28}" y1="${by + 2}" x2="${bx + 28}" y2="${by + bh - 2}" stroke="${c.ink}" stroke-width="1.4"/>`,
      `<line x1="${bx + 34}" y1="${by + 2}" x2="${bx + 34}" y2="${by + bh - 2}" stroke="${c.cover_ink}" stroke-opacity="0.32" stroke-width="1"/>`,
      // 封面压凹框线与烫印文字
      `<rect x="${bx + 44}" y="${by + 22}" width="${bw - 60}" height="${bh - 44}" fill="none" stroke="${c.cover_ink}" stroke-opacity="0.38" stroke-width="1.1"/>`,
      k.text('话题单行本', bx + 138, by + 62, {size: 16, weight: 700, fill: c.cover_ink, anchor: 'middle', family: k.SERIF, track: 3}),
      `<line x1="${bx + 76}" y1="${by + 78}" x2="${bx + 200}" y2="${by + 78}" stroke="${c.cover_ink}" stroke-opacity="0.45" stroke-width="1"/>`,
      k.numUnit(k.comma(book.rounds), '轮', bx + 138, by + 174, {
        size: 64, unitSize: 22, weight: 900, unitWeight: 700, fill: c.cover_ink, anchor: 'middle', width: 174, track: -2, dx: 7,
      }),
      k.text(`连续 ${book.days} 天`, bx + 138, by + 214, {size: 16, weight: 700, fill: c.cover_ink, anchor: 'middle', opacity: 0.9, num: true}),
      k.text(spanTxt, bx + 138, by + 266, {size: 12.5, weight: 600, fill: c.cover_ink, anchor: 'middle', mono: true, opacity: 0.82}),
      `</g>`,

      // 底部刊记与去重辅证
      `<line x1="${lx}" y1="${612}" x2="${rx}" y2="${612}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text('每一页，都是新开的一轮。', lx, 650, {size: 20, weight: 800, fill: c.ink, family: k.SERIF, width: 340}),
      k.text(comp.title, lx, 682, {size: 14.5, weight: 600, fill: c.muted, width: 340}),
    ];

    if (book.hours > 0) {
      out.push(
        k.text('这本投入', rx, 644, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
        k.numUnit(k.one(book.hours), '小时', rx, 684, {
          size: 30, unitSize: 15, weight: 900, unitWeight: 700, fill: c.accent, anchor: 'end', width: 155, dx: 5,
        }),
      );
    }

    const footNote = cutTxt ? `${cutTxt} · 不含话题标题` : '不含话题标题 · 只记轮数与跨度';
    out.push(
      `<line x1="${lx}" y1="${714}" x2="${rx}" y2="${714}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(footNote, lx, 756, {size: 13, weight: 600, fill: c.muted, width: 295}),
      k.text(hidden ? '匿名读者' : view.owner.name, rx - 54, 758, {size: 17, weight: 800, fill: c.ink, anchor: 'end', width: 170}),
      k.seal(view.owner, rx - 42, 730, 42, c.accent),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m33', render, {palettes: PALETTES, heroFamilies: ['book']});
})(typeof window !== 'undefined' ? window : globalThis);
