// m22 撕角工作手账贴纸：装订点阵手账页 + 窄日期签 + 撕角主便笺 + 搭接的亮色证据短笺与手画红圈标记。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '牛皮暖橘贴', desk: '#232426', paper: '#F6F2E8', dot: '#B5AEA0', ink: '#1B1C1E', muted: '#55544E', band: '#C53D20', band_ink: '#FFFDF8', memo: '#FFFFFF', memoInk: '#17181A', memoMuted: '#575A60', slip: '#F5E663', slipInk: '#1A1A14', slipMuted: '#4C4A22', tape: '#D9D0B8', rule: '#DDD6C6'},
    {name: '深松薄荷贴', desk: '#1B2327', paper: '#F1F4F0', dot: '#9FAEA5', ink: '#162420', muted: '#4B5E57', band: '#1D5C4B', band_ink: '#F6FAF8', memo: '#FFFFFF', memoInk: '#14211D', memoMuted: '#4D5E58', slip: '#A3E8CE', slipInk: '#102922', slipMuted: '#275447', tape: '#C7D6CE', rule: '#D1DCD6'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};
  const REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个 AI'};

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const hourly = view.series.hourly || new Array(24).fill(0);
    const hotHr = m.hot_hour != null ? Number(m.hot_hour) : hourly.reduce((b, v, i) => (v > hourly[b] ? i : b), 0);
    const hotVal = Number(hourly[hotHr] || 0);

    // v2.2 笔记摘录（删掉复述总工时的空引语，直写最值得记的一件事）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let memoNote = '';
    if (recs) {
      const r0 = recs[0];
      const rName = REC_NAME[r0.key] || '纪录';
      const rUnit = REC_UNIT[r0.key] || '';
      const rVal = r0.key === 'hours' ? k.one(r0.value) : k.comma(r0.value);
      const rPrev = r0.key === 'hours' ? k.one(r0.previous) : k.comma(r0.previous);
      const prevScope = isDaily
        ? `${k.shortDate(r0.previous_date)} 的`
        : `${k.recordWhenText(view, r0.previous_date)}的`;
      memoNote = recs.length > 1
        ? `${rName}等 ${recs.length} 项破纪录，${rName}达到 ${rVal} ${rUnit}。`
        : `${rName}冲到 ${rVal} ${rUnit}，超过 ${prevScope} ${rPrev} ${rUnit}。`;
      memoNote = memoNote.replace(/\s+，/g, '，').replace(/\s+。/g, '。');
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const chg = wow.hours.change;
      const delta = k.wowDelta(chg);
      memoNote = delta === '持平'
        ? `与${prevLbl}工时持平，${prevLbl} ${k.one(wow.hours.last)} 小时。`
        : `比${prevLbl}${chg > 0 ? '多跑' : '少跑'} ${k.pct(Math.abs(chg))}，${prevLbl} ${k.one(wow.hours.last)} 小时。`;
    } else if (del) {
      memoNote = `负责人派活占总工时 ${k.pct(del.lead_share)}，共派发 ${k.comma(del.dispatches)} 次。`;
    } else if (topics) {
      memoNote = `同期共有 ${k.comma(topics)} 个活跃话题在推进。`;
    } else if (!isDaily && m.best_day && m.best_day.hours > 0) {
      memoNote = m.days === 1
        ? `${m.best_day.weekday}单日跑出 ${k.one(m.best_day.hours)} 小时。`
        : `${m.best_day.weekday}单日跑出 ${k.one(m.best_day.hours)} 小时，是近 ${m.days} 天最忙一天。`;
    } else if (m.done > 0) {
      memoNote = `这一期共完成 ${k.comma(m.done)} 轮${k.has(view, 'pass_rate') && m.pass_rate != null ? `，一次跑通率 ${k.pct(m.pass_rate)}` : ''}。`;
    } else {
      memoNote = view.partial ? `这一期新开 ${k.comma(m.created)} 轮，仍在推进中。` : `这一期新开 ${k.comma(m.created)} 轮，尚无完成轮次。`;
    }

    // 右下搭接短笺的手画圈注证据：日报圈最忙小时，周报圈最忙日
    const evidHead = isDaily
      ? (view.partial ? '截至目前最忙' : '全天最忙钟点')
      : (m.days === 1 ? (view.partial ? '当日工时*' : '当日工时') : (k.isMondayWeek(view) ? '本周最忙一天' : `近 ${m.days} 天最忙一天`));
    const evidWhen = isDaily
      ? `${k.pad2(hotHr)}–${k.pad2(hotHr + 1)} 点`
      : (m.best_day ? `${m.best_day.weekday} ${k.shortDate(m.best_day.date)}` : k.dateRange(view.since, view.until));
    const evidVal = isDaily ? `${k.one(hotVal)} 小时` : `${k.one(m.best_day ? m.best_day.hours : m.hours)} 小时`;
    let evidSub = '';
    if (nearRecs) {
      const nr = nearRecs[0];
      const nUnit = REC_UNIT[nr.key] || '';
      const nVal = nr.key === 'hours' ? k.one(nr.value) : k.comma(nr.value);
      const nRec = nr.key === 'hours' ? k.one(nr.record) : k.comma(nr.record);
      const gap = /[A-Za-z0-9]$/.test(nUnit) ? ' ' : '';
      evidSub = `${REC_NAME[nr.key] || '纪录'} ${nVal} ${nUnit}，距纪录 ${nRec} ${nUnit}${gap}差一点`;
    } else if (topics) {
      evidSub = `覆盖 ${k.comma(topics)} 个活跃话题`;
    } else if (k.has(view, 'peak')) {
      evidSub = `同时最高 ${m.peak} 个 AI`;
    } else {
      evidSub = `折合 ${k.one(m.workdays)} 个工作日`;
    }

    // 撕角主便笺路径（右下角手工撕去一块，折线长短不一模拟真手撕纸边）
    const memoPath = 'M 0 0 H 474 V 214 L 456 226 L 444 234 L 424 246 L 408 262 L 386 274 L 366 286 H 0 Z';

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m22">`,
      `<defs>`,
      `<pattern id="m22-dots" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.15" fill="${c.dot}" fill-opacity="0.45"/></pattern>`,
      k.grainDef('m22-grain', c.ink, 0.028),
      k.hatchDef('m22-hatch', c.ink, 0.4, 6),
      `</defs>`,
      // 深色桌面 + 装订点阵手账纸本
      `<rect width="${W}" height="${H}" fill="${c.desk}"/>`,
      `<rect x="34" y="24" width="538" height="776" rx="4" fill="#0B0C0E" fill-opacity="0.45"/>`,
      `<rect x="28" y="18" width="544" height="784" rx="4" fill="${c.paper}"/>`,
      `<rect x="28" y="18" width="544" height="784" rx="4" fill="url(#m22-dots)"/>`,
      `<rect x="28" y="18" width="544" height="784" rx="4" fill="url(#m22-grain)"/>`,
      // 左侧活页装订孔与双线圈（物理手账特征）
      `<line x1="62" y1="18" x2="62" y2="802" stroke="${c.band}" stroke-opacity="0.28" stroke-width="1.2"/>`,
    ];
    for (let r = 0; r < 10; r += 1) {
      const ry = 60 + r * 76;
      out.push(
        `<circle cx="46" cy="${ry}" r="6" fill="${c.desk}"/>`,
        `<rect x="18" y="${ry - 3}" width="26" height="6" rx="3" fill="#8C8980" stroke="#363532" stroke-width="1"/>`,
      );
    }

    // 1. 顶部窄日期签（斜贴 + 胶带压住左纸边）与右上作者印章
    out.push(
      `<g transform="translate(80,44) rotate(-2.1 130 20)">`,
      `<rect x="3" y="5" width="268" height="40" fill="#000000" fill-opacity="0.12"/>`,
      `<rect x="0" y="0" width="268" height="40" fill="${c.band}"/>`,
      `<rect x="-18" y="8" width="38" height="20" fill="${c.tape}" fill-opacity="0.82" transform="rotate(-12 0 18)"/>`,
      k.text(view.label, 24, 26, {size: 14.5, weight: 800, fill: c.band_ink, width: 230, num: true}),
      `</g>`,
      k.seal(view.owner, 514, 38, 36, c.band),
      !hidden ? k.text(view.owner.name, 504, 64, {size: 20, weight: 700, fill: c.ink, anchor: 'end', width: 138}) : '',
    );

    // 2. 主撕角便笺（微倾 -1.1°，和纸胶带只压顶部纸边，右下撕角）
    out.push(
      `<g transform="translate(78,120) rotate(-1.1 237 143)">`,
      `<g transform="translate(5,8)"><path d="${memoPath}" fill="#000000" fill-opacity="0.16"/></g>`,
      `<path d="${memoPath}" fill="${c.memo}" stroke="${c.rule}" stroke-width="1"/>`,
      // 胶带横跨便笺与手账纸边，绝不盖文字
      `<g transform="translate(188,-13) rotate(2.5 52 12)"><rect width="104" height="24" fill="${c.tape}" fill-opacity="0.85"/></g>`,
      k.text(isDaily ? '当日工作手记' : `近 ${m.days} 天工作手记`, 26, 38, {size: 15, weight: 700, fill: c.memoMuted, width: 320}),
      k.text(`折合 ${k.one(m.workdays)} 工作日`, 448, 38, {size: 13.5, weight: 700, fill: c.band, anchor: 'end', width: 145}),
      // 大数字与单位同基线合排（<tspan> + dx）
      k.numUnit(k.one(m.hours), '小时', 22, 138, {
        size: 72, unitSize: 25, weight: 900, unitWeight: 700, fill: c.memoInk, width: 424, track: -2.5, dx: 10,
      }),
      `<line x1="26" y1="164" x2="430" y2="164" stroke="${c.rule}" stroke-width="1.2"/>`,
      // 平衡换行防孤字，避让右下撕角
      k.lines(memoNote, 26, 198, 28, {size: 18.5, weight: 700, fill: c.memoInk, width: 344, maxLines: 2}),
      `</g>`,
    );

    // 3. 搭接在主便笺右下撕角之上的亮色证据短笺（真实层叠覆盖 + 胶带 + 手画红圈证据）
    out.push(
      `<g transform="translate(216,364) rotate(2.1 166 84)">`,
      `<rect x="6" y="9" width="332" height="168" fill="#000000" fill-opacity="0.22"/>`,
      `<rect x="0" y="0" width="332" height="168" fill="${c.slip}"/>`,
      `<g transform="translate(256,-11) rotate(-14 38 11)"><rect width="76" height="20" fill="${c.tape}" fill-opacity="0.86"/></g>`,
      k.text(evidHead, 22, 34, {size: 14, weight: 800, fill: c.slipMuted, width: 220}),
      k.text(evidWhen, 22, 68, {size: 21, weight: 900, fill: c.slipInk, width: 168, num: true}),
      // 手画双圈红笔圈出最硬核的小时数
      `<ellipse cx="236" cy="78" rx="62" ry="29" transform="rotate(-5 236 78)" fill="none" stroke="${c.band}" stroke-width="2.6"/>`,
      `<ellipse cx="238" cy="80" rx="60" ry="26" transform="rotate(-2 238 80)" fill="none" stroke="${c.band}" stroke-opacity="0.55" stroke-width="1.3"/>`,
      k.text(evidVal, 236, 86, {size: 22, weight: 900, fill: c.band, anchor: 'middle', width: 112, num: true}),
      `<line x1="22" y1="122" x2="310" y2="122" stroke="${c.slipInk}" stroke-opacity="0.2" stroke-width="1.1"/>`,
      k.text(evidSub, 22, 148, {size: 14, weight: 700, fill: c.slipMuted, width: 288, num: true}),
      `</g>`,
    );

    // 手账下方页面：直接画在点阵纸上的节奏小图与标数（彻底告别无标黑胶条）
    const chartX = 82, chartR = 548, chartW = chartR - chartX;
    const baseY = 708, barMaxH = 88;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const jTitle = isDaily
      ? '手账刻录 · 0–24 点每 3 小时（小时）'
      : (bKind === 'weekly' ? '手账刻录 · 按周累计工时（小时）' : (bKind === 'segment' ? '手账刻录 · 分段累计工时（小时）' : `手账刻录 · 近 ${m.days} 天每日工时（小时）`));
    out.push(
      k.text(jTitle, chartX, 586, {size: 14, weight: 800, fill: c.ink, width: 320}),
      k.text(m.done > 0 ? `共完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`, chartR, 586, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 140}),
      `<line x1="${chartX}" y1="${baseY}" x2="${chartR}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );
    const step = chartW / Math.max(1, items.length);
    const bw = Math.min(40, step * 0.6);
    items.forEach((it, idx) => {
      const bx = chartX + idx * step + (step - bw) / 2;
      const cx = bx + bw / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        // 未到时段画虚线空框并明标“未到”，绝不画成比真实柱还高的斜纹实块
        out.push(
          `<rect x="${bx.toFixed(1)}" y="${baseY - 10}" width="${bw.toFixed(1)}" height="10" fill="none" stroke="${c.muted}" stroke-opacity="0.6" stroke-width="1" stroke-dasharray="3 2"/>`,
          k.text('未到', cx.toFixed(1), baseY - 15, {size: 10.5, fill: c.muted, anchor: 'middle'}),
        );
      } else if (it.value > 0) {
        const bh = Math.max(8, (it.value / maxV) * barMaxH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m22-hatch)" stroke="${c.ink}" stroke-width="1.6" stroke-dasharray="3 2"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.band : c.ink}" fill-opacity="${hi ? 1 : 0.78}"/>`);
        }
        const vLbl = k.one(it.value) + (it.isPartial ? '*' : '');
        out.push(k.text(vLbl, cx.toFixed(1), (by - 6).toFixed(1), {size: 12, weight: 700, fill: hi ? c.band : c.muted, anchor: 'middle', mono: true}));
      }
      const xLbl = isDaily ? (it.isPartial ? `${it.date}*` : it.date) : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, cx.toFixed(1), baseY + 20, {size: isDaily || isSeg ? 11 : 13, weight: hi ? 800 : 600, fill: hi ? c.band : c.muted, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 4)}));
    });

    // 手账页底边
    out.push(
      `<line x1="${chartX}" y1="744" x2="${chartR}" y2="744" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(k.toolsLine(view) || 'Covey 工作手账 · 实测记录', chartX, 774, {size: 13.5, weight: 700, fill: c.muted, width: 280}),
      k.text(cutTxt || view.date_key, chartR, 774, {size: 13.5, weight: 700, fill: c.band, anchor: 'end', width: 170, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m22', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
