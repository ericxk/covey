// m39 纪录奖牌墙：胡桃木/深石板展板挂置 2×3 镌刻铜牌，本期新破纪录挂朱红绶带，差一点未破项留虚线待刷新位。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '核桃铜牌',
      paper: '#231B16',
      ink: '#F7F0E2',
      muted: '#C9B9A2',
      accent: '#F0A85B',
      band: '#3A2C23',
      band_ink: '#F7F0E2',
      plaque: '#EFE3CC',
      plaque_ink: '#241B14',
      plaque_muted: '#5E4D3C',
      plaque_border: '#B89B6E',
      ribbon: '#B63221',
      ribbon_ink: '#FFF7EE',
      rule: '#49392E',
      screw: '#9E825B',
    },
    {
      name: '石墨银牌',
      paper: '#1A2229',
      ink: '#F2F6F8',
      muted: '#B8C7D1',
      accent: '#F09B6A',
      band: '#2A3640',
      band_ink: '#F2F6F8',
      plaque: '#EBF0F2',
      plaque_ink: '#182128',
      plaque_muted: '#495A66',
      plaque_border: '#9BAAB5',
      ribbon: '#B23026',
      ribbon_ink: '#FFFFFF',
      rule: '#354450',
      screw: '#8D9FA9',
    },
  ];

  const WALL_META = {
    hours: {label: '单日最高工时', unit: '小时', isHours: true},
    week_hours: {label: '7 天最高工时', unit: '小时', isHours: true},
    nonstop: {label: '最长连续运转', unit: '小时', isHours: true},
    pass_streak: {label: '最长一次跑通', unit: '轮', isHours: false},
    peak: {label: '最高同时开动', unit: '个 AI', isHours: false},
    created: {label: '单日最多新开', unit: '轮', isHours: false},
    week_created: {label: '7 天最多新开', unit: '轮', isHours: false},
    done: {label: '单日最多做完', unit: '轮', isHours: false},
    topics: {label: '单日活跃话题', unit: '个', isHours: false},
    inputs: {label: '单日亲口话数', unit: '句', isHours: false},
  };
  const WALL_ORDER = ['hours', 'week_hours', 'nonstop', 'pass_streak', 'peak', 'created', 'week_created', 'done', 'topics', 'inputs'];

  function buildPlaques(view, k) {
    const m = view.metrics || {};
    const crossYear = k.isCrossYear(view.since, view.until);
    const fmtDate = iso => (crossYear ? k.fullDate(iso) : k.shortDate(iso));
    const fmtMoment = raw => {
      const s = String(raw || '').trim();
      if (!s) return '';
      if (/^\d{4}-\d{2}-\d{2}/.test(s)) return fmtDate(s.slice(0, 10));
      if (view.period === 'daily' && /^\d{2}-\d{2} \d{2}:\d{2}/.test(s)) return s.slice(6);
      return s.replace('-', '.');
    };
    const span = k.periodSpanDays(view);
    const spanLabel = (key, meta) => (span > 1 && key === 'hours' ? `${span} 天最高工时`
      : span > 1 && key === 'created' ? `${span} 天最多新开`
      : meta.label);
    const plaques = [];
    const seen = new Set();
    let usedPeriodFallback = false;

    // 1. 若有本期刚破的纪录（records），优先挂上朱红绶带
    if (k.has(view, 'records') && Array.isArray(m.records)) {
      for (const r of m.records) {
        if (!r || !r.key || seen.has(r.key)) continue;
        const meta = WALL_META[r.key] || {label: '个人纪录', unit: '', isHours: false};
        const title = spanLabel(r.key, meta);
        const val = meta.isHours ? k.commaHours(r.value) : k.comma(r.value);
        const prev = meta.isHours ? k.commaHours(r.previous) : k.comma(r.previous);
        plaques.push({
          key: r.key,
          label: title,
          val,
          unit: meta.unit,
          sub: k.spaced(`原 ${prev} ${meta.unit}（${fmtDate(r.previous_date)}）`),
          fresh: true,
          near: false,
        });
        seen.add(r.key);
      }
    }

    // 2. 差一点未破的纪录（near_records）按周期跨度标清 N 天 / 单日，挂虚线待刷新位
    if (k.has(view, 'near_records') && Array.isArray(m.near_records)) {
      for (const nr of m.near_records) {
        if (!nr || !nr.key || seen.has(`near:${nr.key}`)) continue;
        const meta = WALL_META[nr.key] || {label: '个人纪录', unit: '', isHours: false};
        const title = spanLabel(nr.key, meta);
        const gap = Math.max(0, Number(nr.record || 0) - Number(nr.value || 0));
        const gapStr = meta.isHours ? k.commaHours(gap) : k.comma(gap);
        const recStr = meta.isHours ? k.commaHours(nr.record) : k.comma(nr.record);
        plaques.push({
          key: `near:${nr.key}`,
          label: `${title} · 差一点`,
          val: gapStr,
          unit: meta.unit,
          sub: k.spaced(`原纪录 ${recStr} ${meta.unit}（${fmtDate(nr.record_date)}）`),
          fresh: false,
          near: true,
        });
        seen.add(`near:${nr.key}`);
      }
    }

    // 3. 全历史纪录墙（all 档 record_wall）按视觉最丰富的 6 项入墙，尊重后端 hidden 与低基数门槛
    const hiddenSet = new Set(Array.isArray(view.hidden) ? view.hidden : []);
    const wallAllowed = (key, item) => {
      if (hiddenSet.has(key)) return false;
      if (key === 'peak') return k.has(view, 'peak') && Number(item.value || 0) >= 2;
      if (key === 'nonstop') return (k.has(view, 'nonstop') || k.has(view, 'nonstop_record')) && Number(item.value || 0) > 0;
      if (key === 'pass_streak') return k.has(view, 'pass_streak') && Number(item.value || 0) >= 2;
      return Number(item.value || 0) > 0;
    };
    if (k.has(view, 'record_wall') && Array.isArray(m.record_wall) && m.record_wall.length) {
      const byKey = Object.create(null);
      m.record_wall.forEach(item => { if (item && item.key) byKey[item.key] = item; });
      for (const key of WALL_ORDER) {
        if (plaques.length >= 6) break;
        const item = byKey[key];
        if (!item || seen.has(key) || !wallAllowed(key, item)) continue;
        const meta = WALL_META[key];
        const val = meta.isHours ? k.commaHours(item.value) : k.comma(item.value);
        const dateTxt = item.since && item.until
          ? k.smartDateRange(item.since, item.until)
          : (item.from && item.to ? `${fmtMoment(item.from)}–${fmtMoment(item.to)}` : fmtDate(item.date));
        plaques.push({
          key,
          label: meta.label,
          val,
          unit: meta.unit,
          sub: dateTxt ? k.spaced(`创于 ${dateTxt}`) : '实测入墙',
          fresh: false,
          near: false,
        });
        seen.add(key);
      }
    }

    // 4. 非全历史视图若不足 6 块，只补当前视图真实存在的标杆（绝不编造）
    if (plaques.length < 6 && k.has(view, 'nonstop_record') && m.nonstop_record && Number(m.nonstop_record.hours || 0) > 0 && !seen.has('nonstop')) {
      const nr = m.nonstop_record;
      plaques.push({
        key: 'nonstop',
        label: '历史最长连续运转',
        val: k.commaHours(nr.hours),
        unit: '小时',
        sub: nr.from ? k.spaced(`${fmtMoment(nr.from)} 起`) : '全历史标杆',
        fresh: false,
        near: false,
      });
      seen.add('nonstop');
      usedPeriodFallback = true;
    }
    if (plaques.length < 6 && k.has(view, 'pass_streak') && m.pass_streak && Number(m.pass_streak.record || 0) > 0 && !seen.has('pass_streak')) {
      const ps = m.pass_streak;
      plaques.push({
        key: 'pass_streak',
        label: '历史一次跑通连胜',
        val: k.comma(ps.record),
        unit: '轮',
        sub: ps.record_at ? k.spaced(`创于 ${fmtMoment(ps.record_at)}`) : '全历史标杆',
        fresh: false,
        near: false,
      });
      seen.add('pass_streak');
      usedPeriodFallback = true;
    }
    if (plaques.length < 6 && k.has(view, 'peak') && Number(m.peak || 0) >= 2 && !seen.has('peak')) {
      plaques.push({
        key: 'peak',
        label: '本期最高同时开动',
        val: String(m.peak),
        unit: '个 AI',
        sub: m.peak_at ? k.spaced(fmtMoment(m.peak_at)) : '实测峰值',
        fresh: false,
        near: false,
      });
      seen.add('peak');
      usedPeriodFallback = true;
    }
    if (plaques.length < 6 && m.best_day && Number(m.best_day.hours || 0) > 0 && !seen.has('hours')) {
      plaques.push({
        key: 'hours',
        label: '本期最猛单日',
        val: k.commaHours(m.best_day.hours),
        unit: '小时',
        sub: k.spaced(`${fmtDate(m.best_day.date)} · ${m.best_day.weekday || ''}`).replace(/ · $/, ''),
        fresh: false,
        near: false,
      });
      seen.add('hours');
      usedPeriodFallback = true;
    }
    return {items: plaques.slice(0, 6), usedPeriodFallback};
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 40, rx = W - 40, span = rx - lx;

    const built = buildPlaques(view, k);
    const plaques = built.items;
    const freshCount = plaques.filter(p => p.fresh).length;
    const nearCount = plaques.filter(p => p.near).length;

    const headTitle = freshCount > 0
      ? k.spaced(`这一期，挂上 ${freshCount} 块新牌。`)
      : (nearCount > 0 ? '差一点，就能挂新牌。' : '一路跑出来的个人纪录。');
    const headSub = freshCount > 0
      ? '朱红绶带标出本期刚刷新的实测纪录'
      : built.usedPeriodFallback
        ? k.spaced(`共入墙 ${plaques.length} 项实测标杆 · 均取自本机账本`)
        : k.spaced(`共入墙 ${plaques.length} 项实测纪录 · 全部来自逐日账本`);

    // 展板木纹/拉丝背景细线
    const boardLines = [];
    for (let y = 24; y < H - 20; y += 36) {
      boardLines.push(`<line x1="18" y1="${y}" x2="${W - 18}" y2="${y}" stroke="${c.rule}" stroke-opacity="0.45" stroke-width="1"/>`);
    }
    // 四角铜钉
    const screws = [[26, 26], [W - 26, 26], [26, H - 26], [W - 26, H - 26]].map(([sx, sy]) =>
      `<circle cx="${sx}" cy="${sy}" r="5.5" fill="${c.screw}" stroke="${c.paper}" stroke-width="1.2"/>`
      + `<line x1="${sx - 3.5}" y1="${sy - 2}" x2="${sx + 3.5}" y2="${sy + 2}" stroke="${c.paper}" stroke-width="1.2"/>`,
    );

    // 2 列 × 最多 3 行奖牌阵
    const gapX = 18, gapY = 18;
    const cardW = (span - gapX) / 2;
    const rowsN = Math.max(1, Math.ceil(plaques.length / 2));
    const gridTop = 196;
    const cardH = rowsN <= 2 ? 196 : 146;
    const startY = rowsN <= 2 ? gridTop + 34 : gridTop;

    const cardsSvg = [];
    plaques.forEach((p, idx) => {
      const col = idx % 2;
      const row = Math.floor(idx / 2);
      const x = lx + col * (cardW + gapX);
      const y = startY + row * (cardH + gapY);

      if (p.near) {
        // 差一点未破：展板上虚线空位
        cardsSvg.push(
          `<rect x="${x}" y="${y}" width="${cardW}" height="${cardH}" rx="6" fill="${c.band}" stroke="${c.accent}" stroke-width="1.8" stroke-dasharray="6 4"/>`,
          k.text(p.label, x + 16, y + 32, {size: 13.5, weight: 700, fill: c.accent, width: cardW - 32}),
          k.numUnit(`还差 ${p.val}`, p.unit, x + 16, y + cardH * 0.58, {
            size: 30, unitSize: 15, weight: 900, unitWeight: 700, fill: c.ink, width: cardW - 32, dx: 5,
          }),
          k.text(p.sub, x + 16, y + cardH - 18, {size: 12.5, weight: 600, fill: c.muted, width: cardW - 32, num: true}),
        );
      } else {
        // 实心铜牌/银牌
        cardsSvg.push(
          `<rect x="${x + 3}" y="${y + 4}" width="${cardW}" height="${cardH}" rx="5" fill="#000000" fill-opacity="0.32"/>`,
          `<rect x="${x}" y="${y}" width="${cardW}" height="${cardH}" rx="5" fill="${c.plaque}" stroke="${c.plaque_border}" stroke-width="1.8"/>`,
          `<rect x="${x + 6}" y="${y + 6}" width="${cardW - 12}" height="${cardH - 12}" rx="3" fill="none" stroke="${c.plaque_border}" stroke-opacity="0.6" stroke-width="1"/>`,
          `<circle cx="${x + 15}" cy="${y + 15}" r="2.2" fill="${c.plaque_border}"/>`,
          `<circle cx="${x + cardW - 15}" cy="${y + 15}" r="2.2" fill="${c.plaque_border}"/>`,
          k.text(p.label, x + 18, y + 38, {size: 13.5, weight: 800, fill: c.plaque_muted, width: p.fresh ? cardW - 88 : cardW - 36}),
          k.numUnit(p.val, p.unit, x + 18, y + (rowsN <= 2 ? 114 : 92), {
            size: rowsN <= 2 ? 44 : 38, unitSize: 16, weight: 900, unitWeight: 700, fill: c.plaque_ink, width: cardW - 36, track: -1, dx: 5,
          }),
          `<line x1="${x + 18}" y1="${y + cardH - 38}" x2="${x + cardW - 18}" y2="${y + cardH - 38}" stroke="${c.plaque_border}" stroke-opacity="0.55" stroke-width="1"/>`,
          k.text(p.sub, x + 18, y + cardH - 18, {size: 12.5, weight: 700, fill: c.plaque_muted, width: cardW - 36, num: true}),
        );
        if (p.fresh) {
          // 朱红绶带书签
          const rx0 = x + cardW - 64, ry0 = y - 2;
          cardsSvg.push(
            `<path d="M ${rx0} ${ry0} H ${rx0 + 54} V ${ry0 + 36} L ${rx0 + 27} ${ry0 + 28} L ${rx0} ${ry0 + 36} Z" fill="${c.ribbon}"/>`,
            k.text('新纪录', rx0 + 27, ry0 + 20, {size: 11.5, weight: 800, fill: c.ribbon_ink, anchor: 'middle'}),
          );
        }
      }
    });

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m39">`,
      `<defs>${k.grainDef('m39-grain', c.ink, 0.03)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      ...boardLines,
      `<rect width="${W}" height="${H}" fill="url(#m39-grain)"/>`,
      `<rect x="14" y="14" width="${W - 28}" height="${H - 28}" rx="8" fill="none" stroke="${c.rule}" stroke-width="2"/>`,
      ...screws,

      // 顶栏铭牌
      k.text('COVEY 纪录奖牌墙', lx, 56, {size: 14.5, weight: 800, fill: c.accent, track: 1.2}),
      k.text(view.label, rx, 56, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 330, num: true}),
      `<line x1="${lx}" y1="72" x2="${rx}" y2="72" stroke="${c.rule}" stroke-width="1.5"/>`,

      // 主标题
      k.text(headTitle, lx, 126, {size: 36, weight: 900, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headSub, lx, 160, {size: 15, weight: 600, fill: c.muted, width: span, num: true}),

      // 奖牌阵
      ...cardsSvg,

      // 底栏铜质铭牌条
      `<rect x="${lx}" y="698" width="${span}" height="78" rx="5" fill="${c.band}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(k.smartDateRange(view.since, view.until), lx + 18, 730, {size: 14, weight: 700, fill: c.band_ink, mono: true, width: 240}),
      k.text(cutTxt || '每块奖牌均对应实测账本记录', lx + 18, 756, {size: 12.5, weight: 600, fill: c.muted, width: 260}),
      k.text(hidden ? '匿名藏家' : view.owner.name, rx - 70, 744, {size: 17.5, weight: 800, fill: c.band_ink, anchor: 'end', width: 170}),
      k.seal(view.owner, rx - 56, 716, 40, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m39', render, {
    palettes: PALETTES,
    heroFamilies: ['record'],
    requires: ['record_board'],
    series: 'objects',
  });
})(typeof window !== 'undefined' ? window : globalThis);
