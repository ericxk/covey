// m44 行情牌：哑光炭黑/深松机械翻牌行情板，有 wow 时聚焦较上期涨跌与“少说多跑”反差对，无 wow 时切换 Token 盘口规模报价。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '炭黑行情',
      paper: '#16191D',
      ink: '#F3F5F7',
      muted: '#AAB5C2',
      accent: '#F27D6B',
      band: '#242A32',
      band_ink: '#F3F5F7',
      up: '#F27D6B',
      down: '#6ED1A4',
      rule: '#323B46',
      flap: '#1E232A',
    },
    {
      name: '深松报价',
      paper: '#13211C',
      ink: '#F2F7F4',
      muted: '#A6BEB4',
      accent: '#F08B6C',
      band: '#1E342D',
      band_ink: '#F2F7F4',
      up: '#F08B6C',
      down: '#76D4B0',
      rule: '#2D483F',
      flap: '#182B24',
    },
  ];

  function deltaColor(change, c) {
    const n = Number(change || 0);
    if (Math.round(Math.abs(n) * 1000) === 0) return c.muted;
    return n > 0 ? c.up : c.down;
  }
  function deltaBadge(change, k) {
    const n = Number(change || 0);
    if (Math.round(Math.abs(n) * 1000) === 0) return '— 持平';
    return `${n > 0 ? '▲' : '▼'} ${k.wowDelta(n)}`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const m = view.metrics || {};
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 36, rx = W - 36, span = rx - lx;

    const hasWow = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null;
    const prevLbl = k.prevPeriodLabel(view);

    const heroSvg = [];
    const tableRows = [];
    const auxCardsSvg = [];
    let tableHeader = [];
    const tokSince = k.coverageNote(view, 'tokens');

    if (hasWow) {
      const wh = m.wow.hours;
      const wc = m.wow.created && m.wow.created.change != null ? m.wow.created : null;
      const wi = m.wow.inputs && m.wow.inputs.change != null ? m.wow.inputs : null;
      const contrastPair = Boolean(wi && wh.change > 0 && wi.change < 0);

      if (contrastPair) {
        // “话少说了，活多干了”双翻牌反差主格
        const halfW = (span - 16) / 2;
        const drawFlap = (x, title, delta, detail, col) => [
          `<rect x="${x}" y="106" width="${halfW}" height="168" rx="6" fill="${c.flap}" stroke="${c.rule}" stroke-width="1.4"/>`,
          `<line x1="${x + 6}" y1="190" x2="${x + halfW - 6}" y2="190" stroke="${c.paper}" stroke-width="1.6"/>`,
          k.text(title, x + 16, 134, {size: 13.5, weight: 700, fill: c.muted, width: halfW - 32}),
          k.text(delta, x + 16, 206, {size: 40, weight: 900, fill: col, width: halfW - 32, num: true, track: -1}),
          k.text(detail, x + 16, 254, {size: 13, weight: 600, fill: c.muted, width: halfW - 32, num: true}),
        ];
        heroSvg.push(
          ...drawFlap(lx, `工时 · 较${prevLbl}`, deltaBadge(wh.change, k), `${k.commaHours(wh.last)}h → ${k.commaHours(wh.this)}h`, deltaColor(wh.change, c)),
          ...drawFlap(lx + halfW + 16, `亲口话数 · 较${prevLbl}`, deltaBadge(wi.change, k), `${k.comma(wi.last)} 句 → ${k.comma(wi.this)} 句`, deltaColor(wi.change, c)),
          k.text('话少说了，活多干了。', lx, 306, {size: 20, weight: 800, fill: c.ink, width: span}),
        );
      } else {
        // 单大翻牌聚焦较上期变化最明显项（优先工时）
        const lead = wc && Math.abs(wc.change) > Math.abs(wh.change)
          ? {title: `新开轮次 · 较${prevLbl}`, item: wc, fmt: v => `${k.comma(v)} 轮`}
          : {title: `累计工时 · 较${prevLbl}`, item: wh, fmt: v => `${k.commaHours(v)} 小时`};
        heroSvg.push(
          `<rect x="${lx}" y="106" width="${span}" height="168" rx="6" fill="${c.flap}" stroke="${c.rule}" stroke-width="1.4"/>`,
          `<line x1="${lx + 8}" y1="192" x2="${rx - 8}" y2="192" stroke="${c.paper}" stroke-width="1.8"/>`,
          k.text(lead.title, lx + 20, 138, {size: 14.5, weight: 700, fill: c.muted, width: span - 40}),
          k.text(deltaBadge(lead.item.change, k), lx + 20, 218, {
            size: 56, weight: 900, fill: deltaColor(lead.item.change, c), width: span - 40, num: true, track: -1.2,
          }),
          k.text(k.spaced(`${prevLbl} ${lead.fmt(lead.item.last)} → 本期 ${lead.fmt(lead.item.this)}`), lx + 20, 256, {
            size: 14, weight: 700, fill: c.ink, width: span - 40, num: true,
          }),
          k.text(k.spaced(`本期对比基准：紧邻的${prevLbl}同口径账本`), lx, 306, {size: 14, weight: 600, fill: c.muted, width: span}),
        );
      }

      tableHeader = ['指标标的', prevLbl, '本期实测', '涨跌'];
      tableRows.push({
        c1: '累计工时',
        c2: `${k.commaHours(wh.last)} h`,
        c3: `${k.commaHours(wh.this)} h`,
        c4: deltaBadge(wh.change, k),
        col: deltaColor(wh.change, c),
      });
      if (wc) {
        tableRows.push({
          c1: '新开轮次',
          c2: `${k.comma(wc.last)} 轮`,
          c3: `${k.comma(wc.this)} 轮`,
          c4: deltaBadge(wc.change, k),
          col: deltaColor(wc.change, c),
        });
      }
      if (wi) {
        tableRows.push({
          c1: '亲口话数',
          c2: `${k.comma(wi.last)} 句`,
          c3: `${k.comma(wi.this)} 句`,
          c4: deltaBadge(wi.change, k),
          col: deltaColor(wi.change, c),
        });
      }
      // 无同期基数的本期规模指标单独放在表格下方双附记牌，不塞进“前 N 天 / 涨跌”表头下
      const cardY = 550, cardH = 124, cardW = (span - 14) / 2;
      const hasTok = k.has(view, 'tokens') && m.tokens && Number(m.tokens.input || 0) > 0;
      const leftCard = hasTok
        ? {
            k: tokSince ? `本期读入 Token · ${tokSince}` : '本期读入 Token',
            v: k.fmtTokens(m.tokens.input),
            sub: m.tokens.cache_ratio != null
              ? k.spaced(`缓存命中 ${k.pct(m.tokens.cache_ratio)} · 写出 ${k.fmtTokens(m.tokens.output)}`)
              : k.spaced(`写出 ${k.fmtTokens(m.tokens.output)} Token`),
          }
        : {
            k: '本期日均工时',
            v: `${k.one(Number(m.hours || 0) / Math.max(1, Number(m.days || 1)))} 小时`,
            sub: k.spaced(`全期累计 ${k.commaHours(m.hours)} 小时`),
          };
      const rightCard = {
        k: '本期做完轮次',
        v: `${k.comma(m.done)} 轮`,
        sub: k.has(view, 'pass_rate') && m.pass_rate != null
          ? k.spaced(`一次跑通 ${k.pct(m.pass_rate)} · 活跃 ${k.comma(m.active_days)}/${k.comma(m.days)} 天`)
          : k.spaced(`活跃 ${k.comma(m.active_days)}/${k.comma(m.days)} 天`),
      };
      [
        {x: lx, item: leftCard, col: c.ink},
        {x: lx + cardW + 14, item: rightCard, col: c.down},
      ].forEach(({x, item, col}) => {
        auxCardsSvg.push(
          `<rect x="${x}" y="${cardY}" width="${cardW}" height="${cardH}" rx="6" fill="${c.flap}" stroke="${c.rule}" stroke-width="1.2"/>`,
          k.text(item.k, x + 14, cardY + 28, {size: 12.5, weight: 700, fill: c.muted, width: cardW - 28}),
          k.text(item.v, x + 14, cardY + 74, {size: 30, weight: 900, fill: col, width: cardW - 28, num: true, track: -0.6}),
          k.text(item.sub, x + 14, cardY + 104, {size: 12, weight: 600, fill: c.muted, width: cardW - 28, num: true}),
        );
      });
    } else {
      // 无 wow：切换 Token 盘口规模报价板
      const tk = m.tokens || {input: 0, output: 0, cache_ratio: null, untracked: 0};
      const tokStr = k.fmtTokens(tk.input);
      const parts = tokStr.split(' ');
      const leftW = Math.round(span * 0.62);
      const rightW = span - leftW - 14;
      const cacheNote = [tokSince, tk.untracked > 0 ? `另有 ${k.comma(tk.untracked)} 轮未计入` : '全部轮次已计入']
        .filter(Boolean).join(' · ');
      heroSvg.push(
        `<rect x="${lx}" y="106" width="${leftW}" height="168" rx="6" fill="${c.flap}" stroke="${c.rule}" stroke-width="1.4"/>`,
        `<line x1="${lx + 6}" y1="190" x2="${lx + leftW - 6}" y2="190" stroke="${c.paper}" stroke-width="1.6"/>`,
        k.text(tokSince ? `本期读入 Token（${tokSince}）` : '本期读入 Token 总量', lx + 18, 136, {size: 13.5, weight: 700, fill: c.muted, width: leftW - 36}),
        k.numUnit(parts[0], parts[1] ? `${parts[1]} Token` : 'Token', lx + 18, 214, {
          size: 48, unitSize: 16, weight: 900, unitWeight: 700, fill: c.ink, width: leftW - 36, track: -1, dx: 6,
        }),
        k.text(k.spaced(`写出 ${k.fmtTokens(tk.output)} Token`), lx + 18, 254, {size: 13.5, weight: 700, fill: c.muted, width: leftW - 36, num: true}),

        `<rect x="${lx + leftW + 14}" y="106" width="${rightW}" height="168" rx="6" fill="${c.flap}" stroke="${c.rule}" stroke-width="1.4"/>`,
        `<line x1="${lx + leftW + 20}" y1="190" x2="${rx - 6}" y2="190" stroke="${c.paper}" stroke-width="1.6"/>`,
        k.text('缓存命中率', lx + leftW + 28, 136, {size: 13.5, weight: 700, fill: c.muted, width: rightW - 28}),
        k.text(tk.cache_ratio != null ? k.pct(tk.cache_ratio) : '—', lx + leftW + 28, 214, {
          size: 44, weight: 900, fill: c.down, width: rightW - 28, num: true, track: -1,
        }),
        k.text(k.spaced(cacheNote), lx + leftW + 28, 254, {
          size: 12, weight: 600, fill: c.muted, width: rightW - 28, num: true,
        }),
        k.text('本期规模盘口一览', lx, 306, {size: 17, weight: 800, fill: c.ink, width: span}),
      );

      tableHeader = ['盘口指标', '口径说明', '实测数值', '状态'];
      tableRows.push(
        {c1: '读入 Token', c2: '含上下文与缓存', c3: tokStr, c4: tk.cache_ratio != null ? `命中 ${k.pct(tk.cache_ratio)}` : '实测', col: c.down},
        {c1: '写出 Token', c2: '模型实际输出', c3: k.fmtTokens(tk.output), c4: '已入账', col: c.muted},
        {c1: '累计工时', c2: `日均 ${k.one(Number(m.hours || 0) / Math.max(1, Number(m.days || 1)))} h`, c3: `${k.commaHours(m.hours)} h`, c4: `${k.comma(m.active_days)}/${k.comma(m.days)} 天`, col: c.ink},
        {c1: '任务吞吐', c2: `做完 ${k.comma(m.done)} 轮`, c3: `${k.comma(m.created)} 轮`, c4: k.has(view, 'pass_rate') && m.pass_rate != null ? `跑通 ${k.pct(m.pass_rate)}` : '新开', col: c.muted},
      );
      const topModel = k.has(view, 'models_by_hours') && Array.isArray(m.models_by_hours)
        ? m.models_by_hours.find(r => r && r.name && r.name !== '其他模型')
        : null;
      if (topModel) {
        tableRows.push({
          c1: '主力模型',
          c2: '按累计工时占比',
          c3: topModel.name,
          c4: k.pct(topModel.share),
          col: c.accent,
        });
      }
    }

    // 渲染行情表格
    const tTop = 326;
    const headH = 34;
    const rowH = 56;
    const cx1 = lx + 14;         // w=122
    const cx2 = lx + 148;        // w=128
    const cx3 = lx + 286;        // w=126
    const cx4 = rx - 14;         // anchor=end w=104

    const rowsSvg = [];
    tableRows.slice(0, 5).forEach((r, idx) => {
      const y = tTop + headH + idx * rowH;
      const midY = y + 34;
      rowsSvg.push(
        `<rect x="${lx}" y="${y + 4}" width="${span}" height="${rowH - 8}" rx="4" fill="${c.flap}" stroke="${c.rule}" stroke-width="1"/>`,
        k.text(r.c1, cx1, midY, {size: 14, weight: 800, fill: c.ink, width: 122}),
        k.text(r.c2, cx2, midY, {size: 13, weight: 600, fill: c.muted, width: 128, num: true}),
        k.text(r.c3, cx3, midY, {size: 14.5, weight: 800, fill: c.ink, width: 126, num: true}),
        k.text(r.c4, cx4, midY, {size: 14, weight: 900, fill: r.col, anchor: 'end', width: 104, num: true}),
      );
    });

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m44">`,
      `<defs>${k.grainDef('m44-grain', c.ink, 0.025)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m44-grain)"/>`,

      // 顶栏翻牌槽
      `<rect x="0" y="0" width="${W}" height="74" fill="${c.band}"/>`,
      `<line x1="0" y1="74" x2="${W}" y2="74" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text('COVEY 实测行情牌', lx, 38, {size: 18, weight: 900, fill: c.band_ink, track: 1, width: 220}),
      k.text(hasWow ? '同口径对比 · 涨红跌绿' : (view.period === 'daily' ? '当日规模报价 · 实测入账' : '本期规模报价 · 实测入账'), lx, 58, {size: 12.5, weight: 600, fill: c.muted, width: 260}),
      k.text(view.label, rx, 38, {size: 13.5, weight: 800, fill: c.accent, anchor: 'end', width: 280, num: true}),
      k.text(cutTxt || '已收齐当日账本', rx, 58, {size: 12, weight: 600, fill: c.muted, anchor: 'end', width: 240}),

      // 顶大翻牌主视觉
      ...heroSvg,

      // 表格头与行
      k.text(tableHeader[0], cx1, tTop + 22, {size: 12, weight: 800, fill: c.muted}),
      k.text(tableHeader[1], cx2, tTop + 22, {size: 12, weight: 800, fill: c.muted}),
      k.text(tableHeader[2], cx3, tTop + 22, {size: 12, weight: 800, fill: c.muted}),
      k.text(tableHeader[3], cx4, tTop + 22, {size: 12, weight: 800, fill: c.muted, anchor: 'end'}),
      ...rowsSvg,
      ...auxCardsSvg,

      // 底栏静态跑马灯条
      `<rect x="${lx}" y="698" width="${span}" height="74" rx="6" fill="${c.band}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(k.smartDateRange(view.since, view.until), lx + 16, 730, {size: 14, weight: 700, fill: c.band_ink, mono: true, width: 250}),
      k.text(k.spaced(`共 ${k.comma(m.days)} 天 · 新开 ${k.comma(m.created)} 轮`), lx + 16, 754, {size: 12.5, weight: 600, fill: c.muted, width: 260, num: true}),
      k.text(hidden ? '匿名席位' : view.owner.name, rx - 66, 742, {size: 16.5, weight: 800, fill: c.band_ink, anchor: 'end', width: 165}),
      k.seal(view.owner, rx - 54, 714, 40, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m44', render, {
    palettes: PALETTES,
    heroFamilies: ['change', 'scale'],
    requires: ['ticker'],
    series: 'data',
  });
})(typeof window !== 'undefined' ? window : globalThis);
