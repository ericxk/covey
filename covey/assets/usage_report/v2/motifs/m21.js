// m21 折叠工程晒图：折叠折痕蓝图纸 + 压淡工程网格 + 真实量程尺寸线 + 黄色引线峰值标注 + 右下标准工程图签。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '晒图深蓝', paper: '#133A76', ink: '#FFFFFF', muted: '#C4DCFF', band: '#0D2A57', band_ink: '#FFFFFF', accent: '#F7C948', grid: '#FFFFFF', creaseDark: '#091F42'},
    {name: '墨黑青图', paper: '#112633', ink: '#F4FAFC', muted: '#B2D4E0', band: '#0B1B24', band_ink: '#F4FAFC', accent: '#F2C14E', grid: '#A8DAE8', creaseDark: '#07131A'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};
  const REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个 AI'};

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const sx = 22, sy = 22, sw = 556, sh = 776, lx = 48, rx = 552, span = rx - lx;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.map(x => x.value), 0);
    const yCap = k.niceCeil(maxV, isDaily ? 2 : 10);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 工程规格摘录
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let specBadge = `折合 ${k.one(m.workdays)} 工作日`;
    let specNote = m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    if (recs) {
      const r0 = recs[0];
      const rName = REC_NAME[r0.key] || '个人新高';
      const rUnit = REC_UNIT[r0.key] || '';
      const rPrev = r0.key === 'hours' ? k.one(r0.previous) : k.comma(r0.previous);
      specBadge = recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `破纪录 · ${rName}`;
      if (isDaily) {
        specNote = `超 ${k.shortDate(r0.previous_date)} 的 ${rPrev} ${rUnit}`.trim();
      } else {
        specNote = `超 ${k.recordWhenText(view, r0.previous_date)}`;
      }
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const delta = k.wowDelta(wow.hours.change);
      specBadge = delta === '持平' ? `较${prevLbl}持平` : `较${prevLbl} ${delta}`;
      specNote = `${prevLbl} ${k.one(wow.hours.last)} 小时`;
    } else if (nearRecs) {
      const nr = nearRecs[0];
      const nUnit = REC_UNIT[nr.key] || '';
      const nRec = nr.key === 'hours' ? k.one(nr.record) : k.comma(nr.record);
      specBadge = `逼近${REC_NAME[nr.key] || ''}纪录`;
      specNote = `原纪录 ${nRec} ${nUnit}`.trim();
    } else if (topics) {
      specBadge = `活跃话题 ${k.comma(topics)} 个`;
      specNote = del ? `派活占工时 ${k.pct(del.lead_share)}` : specNote;
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m21">`,
      `<defs>`,
      // 压淡底网格，让标注与数据柱成为绝对视觉主体
      `<pattern id="m21-grid" width="24" height="24" patternUnits="userSpaceOnUse"><path d="M 24 0 L 0 0 0 24" fill="none" stroke="${c.grid}" stroke-opacity="0.05" stroke-width="1"/></pattern>`,
      k.hatchDef('m21-hatch', c.ink, 0.48, 6),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m21-grid)"/>`,
      // 折叠晒图真实十字折痕（一暗一亮极细折线，展现折叠纸张质感且不干扰读数）
      `<line x1="0" y1="410" x2="${W}" y2="410" stroke="${c.creaseDark}" stroke-opacity="0.45" stroke-width="2"/>`,
      `<line x1="0" y1="412" x2="${W}" y2="412" stroke="#FFFFFF" stroke-opacity="0.16" stroke-width="1"/>`,
      `<line x1="300" y1="0" x2="300" y2="${H}" stroke="${c.creaseDark}" stroke-opacity="0.32" stroke-width="1.6"/>`,
      `<line x1="301.5" y1="0" x2="301.5" y2="${H}" stroke="#FFFFFF" stroke-opacity="0.12" stroke-width="1"/>`,
      // 工程双线图框 + 边栏区位刻度
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="none" stroke="${c.ink}" stroke-width="2"/>`,
      `<rect x="${sx + 6}" y="${sy + 6}" width="${sw - 12}" height="${sh - 12}" fill="none" stroke="${c.ink}" stroke-opacity="0.4" stroke-width="0.9"/>`,
    ];

    // 顶栏（中文标题与周期标签）
    out.push(
      k.text('COVEY 工程晒图 · 实测立面', lx, 64, {size: 17, weight: 700, fill: c.ink, width: 255}),
      k.badge(view.label, rx, 40, {h: 28, px: 12, size: 13.5, weight: 700, fg: c.accent, stroke: c.accent, strokeWidth: 1.4, align: 'right', maxW: 245, num: true}).svg,
      `<line x1="${lx}" y1="80" x2="${rx}" y2="80" stroke="${c.ink}" stroke-opacity="0.5" stroke-width="1.4"/>`,
    );

    // 真实量程尺寸线（纯中文，随当前看点序列切换单位）
    const unitTitle = ser.metric !== 'hours' ? `${ser.title.replace(/^各段/, '')}（${unitWord}）` : 'AI 累计小时';
    const dimText = `图幅量程 0–${fmtVal(yCap)} ${unitWord} · 单位：${unitTitle}`;
    const dimW = k.measure(dimText, 13);
    const midL = Math.max(lx + 16, W / 2 - dimW / 2 - 12);
    const midR = Math.min(rx - 16, W / 2 + dimW / 2 + 12);
    out.push(
      `<line x1="${lx}" y1="98" x2="${lx}" y2="112" stroke="${c.muted}" stroke-width="1.2"/>`,
      `<line x1="${lx}" y1="105" x2="${midL.toFixed(1)}" y2="105" stroke="${c.muted}" stroke-width="1"/>`,
      k.text(dimText, W / 2, 110, {size: 13, weight: 600, fill: c.muted, anchor: 'middle', width: span - 40}),
      `<line x1="${midR.toFixed(1)}" y1="105" x2="${rx}" y2="105" stroke="${c.muted}" stroke-width="1"/>`,
      `<line x1="${rx}" y1="98" x2="${rx}" y2="112" stroke="${c.muted}" stroke-width="1.2"/>`,
    );

    // 主数 + 右侧规格引框（有非工时看点时主数切为该看点）
    const showBadge = hero ? hero.label : specBadge;
    const showNote = hero ? (hero.sub || hero.since || specNote) : specNote;
    out.push(
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx - 2, 192, {
        size: 64, unitSize: 23, weight: 800, unitWeight: 700, fill: c.ink, width: 318, track: -2, dx: 9,
      }),
      `<rect x="374" y="130" width="178" height="74" fill="${c.band}" fill-opacity="0.65" stroke="${c.accent}" stroke-width="1.3"/>`,
      k.text(showBadge, 386, 160, {size: 15, weight: 800, fill: c.accent, width: 154, num: true}),
      k.text(showNote, 386, 188, {size: 13, weight: 600, fill: c.muted, width: 154, num: true}),
      k.text(hero ? (k.dedupCopy(view, [hero.family, 'hours']).title || k.headline(view)) : k.headline(view), lx, 236, {size: 20, weight: 700, fill: c.accent, width: span}),
    );

    // 立面剖面柱图（左侧留出工程标尺轴槽，中线标值彻底避开所有柱体，仅峰值用黄色工程引线）
    const ex = lx, ey = 260, ew = span, eh = 304;
    const wideAxis = ser.metric !== 'hours' && yCap >= 1000;
    const plotL = ex + (wideAxis ? 76 : 64), plotR = ex + ew - 16, plotW = plotR - plotL;
    const baseY = ey + 252, barMaxH = 152;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const elevTitle = ser.metric !== 'hours'
      ? `${ser.title}立面剖面（${unitWord}）`
      : (isDaily
        ? '0–24 点每 3 小时立面剖面（小时）'
        : (bKind === 'weekly' ? '按周累计立面剖面（小时）' : (bKind === 'segment' ? '分段累计立面剖面（小时）' : `近 ${m.days} 天每日立面剖面（小时）`)));
    out.push(
      `<rect x="${ex}" y="${ey}" width="${ew}" height="${eh}" fill="${c.band}" fill-opacity="0.38" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1.3"/>`,
      k.text(elevTitle, ex + 14, ey + 26, {size: 13.5, weight: 700, fill: c.muted, width: 290}),
      k.text(`上限 ${fmtVal(yCap)} ${unitWord}`, ex + ew - 14, ey + 26, {size: 13, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      // 零基线与中值参考虚线（标尺刻度放在左侧轴槽外，绝不撞柱体）
      `<line x1="${plotL}" y1="${baseY}" x2="${plotR}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.6"/>`,
      `<line x1="${plotL}" y1="${baseY - barMaxH / 2}" x2="${plotR}" y2="${baseY - barMaxH / 2}" stroke="${c.ink}" stroke-opacity="0.32" stroke-dasharray="4 4"/>`,
      `<line x1="${plotL}" y1="${baseY - barMaxH}" x2="${plotR}" y2="${baseY - barMaxH}" stroke="${c.ink}" stroke-opacity="0.16" stroke-dasharray="2 4"/>`,
      k.text(fmtVal(yCap), plotL - 8, baseY - barMaxH + 4, {size: 11, fill: c.muted, anchor: 'end', mono: true}),
      k.text(`中线 ${fmtVal(yCap / 2)}`, plotL - 8, baseY - barMaxH / 2 + 4, {size: 11, weight: 700, fill: c.muted, anchor: 'end', mono: false, width: wideAxis ? 66 : 56}),
      k.text('0', plotL - 8, baseY + 4, {size: 11, fill: c.muted, anchor: 'end', mono: true}),
    );

    const step = plotW / Math.max(1, items.length);
    const bw = Math.min(40, step * 0.64);
    let pkCx = plotL + plotW / 2, pkTopY = baseY - 20;
    items.forEach((it, idx) => {
      const bx = plotL + idx * step + (step - bw) / 2;
      const cx = bx + bw / 2;
      const hi = idx === pk && it.value > 0;
      const stroke = hi ? c.accent : c.ink;
      if (it.isFuture) {
        out.push(
          `<rect x="${bx.toFixed(1)}" y="${baseY - 14}" width="${bw.toFixed(1)}" height="14" fill="none" stroke="${c.muted}" stroke-opacity="0.55" stroke-width="1" stroke-dasharray="3 2"/>`,
          k.text('未到', cx.toFixed(1), baseY - 19, {size: 11, fill: c.muted, anchor: 'middle'}),
        );
      } else if (it.value > 0) {
        const bh = Math.max(8, (it.value / yCap) * barMaxH);
        const by = baseY - bh;
        if (hi) { pkCx = cx; pkTopY = by; }
        if (it.isPartial) {
          // 周日未完结：空心虚线框 + 斜纹
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m21-hatch)" stroke="${stroke}" stroke-width="1.8" stroke-dasharray="4 3"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${stroke}" fill-opacity="${hi ? 0.24 : 0.12}" stroke="${stroke}" stroke-width="1.8"/>`);
        }
        // 峰值柱已由上方黄色工程引线标明精确读数，避免柱顶数字与引线重叠；其余柱顶数字带底色描边防中线虚线穿过
        if (!hi) {
          const vLbl = fmtVal(it.value) + (it.isPartial ? '*' : '');
          out.push(k.text(vLbl, cx.toFixed(1), (by - 7).toFixed(1), {size: 12, weight: 700, fill: stroke, anchor: 'middle', mono: true, halo: c.paper, haloWidth: 4}));
        }
      } else {
        out.push(k.text('0', cx.toFixed(1), baseY - 6, {size: 11.5, fill: c.muted, anchor: 'middle', mono: true}));
      }
      const xLbl = isDaily ? (it.isPartial ? `${it.date}*` : it.date) : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, cx.toFixed(1), baseY + 24, {size: isDaily || isSeg ? 11 : 13.5, weight: 700, fill: hi ? c.accent : c.muted, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 4)}));
    });

    // 黄色工程引线仅标最忙柱（高柱引线抬到上限虚线上方，绝不被上限虚线穿过）
    if (pkItem.value > 0) {
      const goLeft = pkCx > plotL + plotW * 0.54;
      const topLimitY = baseY - barMaxH;
      const elbowY = pkTopY < baseY - barMaxH * 0.65
        ? Math.max(ey + 52, Math.min(topLimitY - 8, pkTopY - 22))
        : Math.max(ey + 54, pkTopY - 24);
      const elbowX = goLeft ? pkCx - 22 : pkCx + 22;
      const shelfX = goLeft ? Math.max(plotL + 6, elbowX - 165) : Math.min(plotR - 6, elbowX + 165);
      const callTxt = `${isDaily || isSeg ? pkItem.spanLabel : pkItem.label} 最忙 ${fmtVal(pkItem.value)} ${unitWord}`;
      out.push(
        `<circle cx="${pkCx.toFixed(1)}" cy="${pkTopY.toFixed(1)}" r="3.5" fill="${c.accent}"/>`,
        `<polyline points="${pkCx.toFixed(1)},${pkTopY.toFixed(1)} ${elbowX.toFixed(1)},${elbowY.toFixed(1)} ${shelfX.toFixed(1)},${elbowY.toFixed(1)}" fill="none" stroke="${c.accent}" stroke-width="1.5"/>`,
        k.text(callTxt, goLeft ? elbowX - 4 : elbowX + 4, elbowY - 6, {size: 13, weight: 800, fill: c.accent, anchor: goLeft ? 'end' : 'start', width: 175, halo: c.paper, haloWidth: 3}),
      );
    }

    // 底部标准工程图签栏（左：技术附注与 v2.2 实测项；右：标准制图签格 + 角签署名）
    const ty = 584, th = 186;
    const splitX = lx + 258;
    out.push(
      `<rect x="${lx}" y="${ty}" width="${span}" height="${th}" fill="${c.band}" fill-opacity="0.45" stroke="${c.ink}" stroke-width="1.6"/>`,
      `<line x1="${splitX}" y1="${ty}" x2="${splitX}" y2="${ty + th}" stroke="${c.ink}" stroke-width="1.4"/>`,
    );

    // 左半：技术说明与 2 条核心实测核对
    const leftFacts = [];
    if (topics) leftFacts.push(`活跃话题：${k.comma(topics)} 个`);
    if (del && (!hero || hero.key !== 'delegation')) leftFacts.push(`负责人派活：占工时 ${k.pct(del.lead_share)}（${k.comma(del.dispatches)} 次）`);
    if (leftFacts.length < 2 && k.has(view, 'busy_hours') && k.has(view, 'parallel_avg') && m.busy_hours > 0) {
      leftFacts.push(`有活 ${k.one(m.busy_hours)} 小时 · 平均 ${k.one(m.parallel_avg)} 路并行`);
    }
    if (leftFacts.length < 2 && m.done > 0) {
      leftFacts.push(`完成 ${k.comma(m.done)} 轮${k.has(view, 'pass_rate') && m.pass_rate != null ? ` · 跑通 ${k.pct(m.pass_rate)}` : ''}`);
    }
    if (leftFacts.length < 2) {
      leftFacts.push(k.has(view, 'peak') ? `同时最高 ${m.peak} 个 AI（${m.peak_at || '同期'}）` : `新开 ${k.comma(m.created)} 轮 · ${isDaily ? `${k.activeHours(view)} 个钟点有活` : `共 ${m.days} 天`}`);
    }
    if (leftFacts.length < 2) {
      leftFacts.push(`折合 ${k.one(m.workdays)} 个工作日（8 小时/天）`);
    }
    out.push(
      k.text('图注说明', lx + 14, ty + 26, {size: 13, weight: 700, fill: c.muted}),
      k.lines(k.subline(view), lx + 14, ty + 54, 21, {size: 14.5, weight: 600, fill: c.ink, width: splitX - lx - 28, maxLines: 2}),
      `<line x1="${lx + 14}" y1="${ty + 96}" x2="${splitX - 14}" y2="${ty + 96}" stroke="${c.ink}" stroke-opacity="0.3" stroke-width="1"/>`,
      k.text(leftFacts[0] || '', lx + 14, ty + 126, {size: 14, weight: 700, fill: c.accent, width: splitX - lx - 28, num: true}),
      k.text(leftFacts[1] || '', lx + 14, ty + 158, {size: 13.5, weight: 600, fill: c.muted, width: splitX - lx - 28, num: true}),
    );

    // 右半：标准工程标题栏与角签署名（周期 / 单位 / 截止 / 署名）
    const rMid = splitX + 122;
    out.push(
      `<line x1="${splitX}" y1="${ty + 54}" x2="${rx}" y2="${ty + 54}" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1"/>`,
      `<line x1="${splitX}" y1="${ty + 112}" x2="${rx}" y2="${ty + 112}" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1"/>`,
      `<line x1="${rMid}" y1="${ty + 54}" x2="${rMid}" y2="${ty + 112}" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1"/>`,
      k.text('工作周期', splitX + 12, ty + 22, {size: 12, fill: c.muted}),
      k.text(view.label, splitX + 12, ty + 44, {size: 14.5, weight: 800, fill: c.ink, width: rx - splitX - 22, num: true}),
      k.text('计量单位', splitX + 12, ty + 76, {size: 12, fill: c.muted}),
      k.text(unitTitle, splitX + 12, ty + 100, {size: 14, weight: 700, fill: c.ink, width: rMid - splitX - 20}),
      k.text('截止时刻', rMid + 12, ty + 76, {size: 12, fill: c.muted}),
      k.text(cutTxt || '已收版', rMid + 12, ty + 100, {size: 14, weight: 700, fill: c.accent, width: rx - rMid - 20}),
      k.text('角签署名', splitX + 12, ty + 134, {size: 12, fill: c.muted}),
      k.text(hidden ? '匿名工程图' : view.owner.name, splitX + 12, ty + 166, {size: 20, weight: 800, fill: c.ink, width: rx - splitX - 68}),
      k.seal(view.owner, rx - 48, ty + 130, 38, c.ink),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m21', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
