// m29 老式打印终端：米色塑料机身与玻璃内框 + 单色荧光绿/琥珀终端屏，列出双峰实测对照表与离散块状柱图（不补全未来、不编造日志）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '米白绿屏', backdrop: '#CFC9BC', shadow: '#A49E91', paper: '#E8E3D5', bezel: '#C7C0AE', ink: '#1E211E', muted: '#4F544E', band: '#101C15', band_ink: '#76E89D', scrDim: '#9FD6B1', scrHi: '#F3C857', scrRule: '#243D2D', led: '#36B86C', accent: '#B84222'},
    {name: '暖灰琥珀', backdrop: '#CDCAC2', shadow: '#A29F97', paper: '#E5E2DA', bezel: '#C3BFB4', ink: '#1E1B17', muted: '#524D45', band: '#1A1510', band_ink: '#F7BD52', scrDim: '#DBB77A', scrHi: '#FFF0C2', scrRule: '#3B2F22', led: '#E38D26', accent: '#B3431E'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};
  const REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个 AI'};

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 7);
    const useSer = !isDaily && ser && ser.metric !== 'hours' && Array.isArray(ser.items) && ser.items.length > 0;
    const fmtVal = useSer ? ser.fmt : (v => k.one(v));
    const unitWord = useSer ? ser.unitWord : '小时';

    const hourly = view.series.hourly || new Array(24).fill(0);
    const hotHr = m.hot_hour != null ? Number(m.hot_hour) : hourly.reduce((b, v, i) => (v > hourly[b] ? i : b), 0);
    const hotVal = Number(hourly[hotHr] || 0);

    // 第 3 行优先决定 v2.2 实测看点，以便隐藏峰值时第 1 行避开与第 3 行重复
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let row3 = null;
    let row3CoversCreated = false;
    if (recs && (!hero || hero.key !== 'records')) {
      const r0 = recs[0];
      const rName = REC_NAME[r0.key] || '';
      const rUnit = REC_UNIT[r0.key] || '';
      const rVal = r0.key === 'hours' ? k.one(r0.value) : k.comma(r0.value);
      const rPrev = r0.key === 'hours' ? k.one(r0.previous) : k.comma(r0.previous);
      if (r0.key === 'created') row3CoversCreated = true;
      const spanDays = k.periodSpanDays(view);
      const prevSpan = k.windowSpan(r0.previous_date, spanDays);
      const recWhen = isDaily
        ? `原 ${k.shortDate(r0.previous_date)}（${rPrev}）`
        : (prevSpan ? `原 ${prevSpan}（${rPrev}）` : `此前最好 ${spanDays} 天（${rPrev}）`);
      row3 = {
        tag: '刷新纪录',
        when: recWhen,
        val: recs.length > 1 ? `${rName}等 ${recs.length} 项` : `${rName} ${rVal} ${rUnit}`.trim(),
      };
    } else if (wow && (!hero || hero.key !== 'wow')) {
      const prevLbl = k.prevPeriodLabel(view);
      row3 = {
        tag: `与${prevLbl}对比`,
        when: `${prevLbl} ${k.one(wow.hours.last)} 小时`,
        val: `工时 ${k.wowDelta(wow.hours.change)}`,
      };
    } else if (nearRecs && (!hero || hero.key !== 'near_records')) {
      const nr = nearRecs[0];
      const nVal = nr.key === 'hours' ? k.one(nr.value) : k.comma(nr.value);
      const nRec = nr.key === 'hours' ? k.one(nr.record) : k.comma(nr.record);
      const spanDays = k.periodSpanDays(view);
      const nrWhen = isDaily
        ? `纪录 ${k.shortDate(nr.record_date)}（${nRec}）`
        : `纪录 ${k.windowSpan(nr.record_date, spanDays) || `${spanDays} 天`}（${nRec}）`;
      row3 = {
        tag: '逼近纪录',
        when: nrWhen,
        val: `${REC_NAME[nr.key] || ''} ${nVal} ${REC_UNIT[nr.key] || ''}`.trim(),
      };
    } else if (del && (!hero || hero.key !== 'delegation')) {
      row3 = {
        tag: '派活占工时',
        when: `${del.leads} 位负责人`,
        val: `${k.pct(del.lead_share)}（${k.comma(del.dispatches)} 次）`,
      };
    } else if (topics) {
      row3 = {
        tag: '活跃话题',
        when: isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `共 ${m.active_days} 天活跃`,
        val: `${k.comma(topics)} 个`,
      };
    } else {
      row3 = {
        tag: '折合工作日',
        when: '按 8 小时算',
        val: `${k.one(m.workdays)} 天`,
      };
    }

    // 两条核心峰值实测记录（隐藏峰值时不与主数下方“完成/新开 N 轮”及第 3 行重复，也不把整期合计归到单日）
    const rangeWhen = isDaily ? k.shortDate(view.date_key) : k.dateRange(view.since, view.until);
    const peakRows = [];
    if (k.has(view, 'peak') && Number(m.peak || 0) > 0) {
      peakRows.push({
        tag: '同时峰值',
        when: m.peak_at || k.shortDate(view.date_key),
        val: `${m.peak} 个 AI`,
      });
    } else {
      const periodWhen = isDaily
        ? k.shortDate(view.date_key)
        : (m.days === 1 ? k.shortDate(view.since) : `近 ${m.days} 天合计`);
      if (m.done > 0 && !row3CoversCreated) {
        peakRows.push({tag: '新开总量', when: periodWhen, val: `${k.comma(m.created)} 轮`});
      } else if (m.done > 0) {
        // 主数右侧已印“完成 N 轮”、第 3 行已印新开纪录，改展示其他不重复实测项
        if (k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0) {
          peakRows.push({tag: '凌晨 0–7 点', when: rangeWhen, val: `${k.one(m.night_hours)} 小时`});
        } else if (topics && k.has(view, 'pass_rate') && m.pass_rate != null) {
          peakRows.push({tag: '一次跑通', when: rangeWhen, val: k.pct(m.pass_rate)});
        } else {
          peakRows.push({tag: '折合工作日', when: '按 8 小时算', val: `${k.one(m.workdays)} 天`});
        }
      } else if (isDaily || m.days === 1) {
        // done === 0 时主数右侧已印“新开 N 轮”，改展示有活钟点
        peakRows.push({tag: '有活钟点', when: rangeWhen, val: `${k.activeHours(view)} 个钟点`});
      } else {
        peakRows.push({tag: '活跃天数', when: rangeWhen, val: `${m.active_days} / ${m.days} 天`});
      }
    }
    if (isDaily) {
      peakRows.push({
        tag: '最忙钟点',
        when: `${k.pad2(hotHr)}:00–${k.pad2(hotHr + 1)}:00`,
        val: `${k.one(hotVal)} 小时`,
      });
    } else if (m.best_day) {
      peakRows.push({
        tag: '最久单日',
        when: `${m.best_day.weekday || ''} ${k.shortDate(m.best_day.date || '')}`.trim(),
        val: `${k.one(m.best_day.hours)} 小时`,
      });
    } else {
      peakRows.push({
        tag: '全期累计',
        when: rangeWhen,
        val: `${k.one(m.hours)} 小时`,
      });
    }
    peakRows.push(row3);

    // 离散终端柱图数据（不补全未来时段，看点换核时多日跟随 storySeries 切换口径）
    const longBuckets = !isDaily && (view.series.days || []).length > 7 ? k.buckets(view, 7) : null;
    const longKind = longBuckets && longBuckets[0] ? longBuckets[0].kind : '';
    const bars = isDaily
      ? hourly.map((v, hr) => ({
          lbl: k.pad2(hr),
          val: Number(v || 0),
          isFuture: Boolean(view.partial && hr >= Math.ceil(cut) && cut < 24),
          isPartial: false,
        }))
      : (useSer
        ? ser.items.map(b => ({
            lbl: b.label,
            val: Number(b.value || 0),
            isFuture: false,
            isPartial: Boolean(b.isPartial),
          }))
        : (longBuckets
          ? longBuckets.map(b => ({
              lbl: b.label,
              val: Number(b.value || 0),
              isFuture: false,
              isPartial: Boolean(b.isPartial),
            }))
          : (view.series.days || []).map((d, idx, arr) => ({
              lbl: d.weekday,
              val: Number(d.hours || 0),
              isFuture: false,
              isPartial: Boolean(view.partial && idx === arr.length - 1),
            }))));
    const validMax = Math.max(...bars.filter(b => !b.isFuture).map(b => b.val), 0);
    const yCap = k.niceCeil(validMax, isDaily ? 2 : 10);
    const pkBar = bars.reduce((best, cur, i) => (!cur.isFuture && cur.val > (bars[best] && !bars[best].isFuture ? bars[best].val : -1) ? i : best), 0);

    // 机壳与内嵌玻璃屏尺寸
    const cx = 24, cy = 22, cw = 552, ch = 776;
    const bx = 46, by = 64, bw = 508, bh = 584;
    const sx = 62, sy = 80, sw = 476, sh = 552;
    const lx = sx + 22, rx = sx + sw - 22, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m29">`,
      `<defs>${k.grainDef('m29-grain', c.ink, 0.028)}${k.hatchDef('m29-hatch', c.band_ink, 0.36, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 米色复古电脑外框与投影
      `<rect x="${cx + 7}" y="${cy + 10}" width="${cw}" height="${ch}" rx="18" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="18" fill="${c.paper}" stroke="${c.ink}" stroke-width="2.4"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="18" fill="url(#m29-grain)"/>`,
      // 机身顶缘散热格栅
    ];
    for (let v = 0; v < 12; v += 1) {
      out.push(`<rect x="${126 + v * 30}" y="${cy + 16}" width="18" height="5" rx="2.5" fill="${c.bezel}"/>`);
    }

    // 凹陷玻璃内框 + 单色终端 CRT 屏
    out.push(
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="16" fill="${c.bezel}" stroke="${c.ink}" stroke-opacity="0.24" stroke-width="1.5"/>`,
      `<rect x="${sx - 4}" y="${sy - 4}" width="${sw + 8}" height="${sh + 8}" rx="13" fill="#0A0E0B"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" rx="11" fill="${c.band}" stroke="${c.scrRule}" stroke-width="1.6"/>`,
      // 玻璃左上角极轻斜折高光（纯几何无发光）
      `<line x1="${sx + 16}" y1="${sy + 10}" x2="${sx + 76}" y2="${sy + 10}" stroke="#FFFFFF" stroke-opacity="0.14" stroke-width="2" stroke-linecap="round"/>`,
    );

    // 屏内第 1 行：命令行抬头与收版状态
    out.push(
      k.text(`> COVEY 终端  ${view.label}`, lx, sy + 32, {size: 13.5, weight: 700, fill: c.scrDim, mono: true, width: 315}),
      k.text(cutTxt || '已收版', rx, sy + 32, {size: 13, weight: 700, fill: c.scrHi, anchor: 'end', mono: true, width: 112}),
      `<line x1="${lx}" y1="${sy + 44}" x2="${rx}" y2="${sy + 44}" stroke="${c.scrRule}" stroke-width="1.4"/>`,
    );

    // 屏内第 2 块：选定非工时看点时主数切为该看点并将副注排在下方通栏防截断，纯工时态保持原两栏布局
    const doneTxt = m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    const subMetric = topics
      ? `活跃话题 ${k.comma(topics)} 个`
      : (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null
        ? `一次跑通 ${k.pct(m.pass_rate)}`
        : (isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `共 ${m.active_days} 天有活`));
    if (hero) {
      out.push(
        k.text(hero.since ? `${hero.label} · ${hero.since}` : hero.label, lx, sy + 65, {size: 13.5, weight: 700, fill: c.scrDim, width: span}),
        k.numUnit(hero.num, hero.unit, lx - 2, sy + 119, {
          size: 56, unitSize: 21, weight: 800, unitWeight: 700, fill: c.band_ink, family: k.MONO, unitFamily: k.SANS, width: 274, track: -2, dx: 8,
        }),
        k.text(`累计 ${k.commaHours(m.hours)} 小时`, rx, sy + 118, {size: 13.5, weight: 600, fill: c.scrDim, anchor: 'end', width: 148, num: true}),
        k.text(hero.sub || doneTxt, lx, sy + 144, {size: 13.5, weight: 700, fill: c.scrHi, width: span, num: true}),
      );
    } else {
      out.push(
        k.text(isDaily ? '当日实测累计工时' : `近 ${m.days} 天实测累计工时`, lx, sy + 70, {size: 13.5, weight: 700, fill: c.scrDim, width: span}),
        k.numUnit(k.one(m.hours), '小时', lx - 2, sy + 134, {
          size: 62, unitSize: 22, weight: 800, unitWeight: 700, fill: c.band_ink, family: k.MONO, unitFamily: k.SANS, width: 266, track: -2, dx: 8,
        }),
        k.text(doneTxt, rx, sy + 104, {size: 16, weight: 800, fill: c.scrHi, anchor: 'end', width: 158, num: true}),
        k.text(subMetric, rx, sy + 132, {size: 13.5, weight: 600, fill: c.scrDim, anchor: 'end', width: 158, num: true}),
      );
    }

    // 屏内第 3 块：等宽终端实测对照表（明确列出两条峰值：并发峰 vs 累计峰）
    const tblY = hero ? sy + 160 : sy + 156;
    out.push(
      `<rect x="${lx}" y="${tblY}" width="${span}" height="28" fill="${c.scrRule}"/>`,
      k.text('记录项', lx + 10, tblY + 19, {size: 12.5, weight: 700, fill: c.band_ink}),
      k.text('时间 / 口径', lx + 112, tblY + 19, {size: 12.5, weight: 700, fill: c.band_ink}),
      k.text('实测读数', rx - 10, tblY + 19, {size: 12.5, weight: 700, fill: c.band_ink, anchor: 'end'}),
    );
    peakRows.forEach((row, idx) => {
      const ry = tblY + 52 + idx * 34;
      out.push(
        `<line x1="${lx}" y1="${ry + 10}" x2="${rx}" y2="${ry + 10}" stroke="${c.scrRule}" stroke-width="1"/>`,
        k.text(row.tag, lx + 10, ry, {size: 13.5, weight: 700, fill: c.scrDim, width: 96}),
        k.text(row.when, lx + 112, ry, {size: 13.5, weight: 600, fill: c.band_ink, mono: true, width: 168}),
        k.text(row.val, rx - 10, ry, {size: 15, weight: 800, fill: idx < 2 ? c.scrHi : c.band_ink, anchor: 'end', width: 145, num: true}),
      );
    });

    // 屏内第 4 块：离散终端柱图（绝不画插值曲线，不补全未来，周日未完结直标截至）
    const chartY = sy + 306, baseY = sy + 468, chartH = 112;
    const plotL = lx + 42, plotR = rx, plotW = plotR - plotL;
    out.push(
      k.text(
        useSer
          ? `${ser.title}（${unitWord}）`
          : (isDaily ? '逐小时离散分布（小时）' : (longKind === 'weekly' ? '按周累计工时（小时）' : (longKind === 'segment' ? '分段累计工时（小时）' : `近 ${m.days} 天逐日分布（小时）`))),
        lx, chartY + 14, {size: 13, weight: 700, fill: c.scrDim, width: 255},
      ),
      k.text(`上限 ${fmtVal(yCap)} ${unitWord}`, rx, chartY + 14, {size: 12.5, weight: 700, fill: c.scrDim, anchor: 'end', mono: true}),
      `<line x1="${plotL}" y1="${baseY}" x2="${plotR}" y2="${baseY}" stroke="${c.band_ink}" stroke-opacity="0.55" stroke-width="1.2"/>`,
      `<line x1="${plotL}" y1="${baseY - chartH / 2}" x2="${plotR}" y2="${baseY - chartH / 2}" stroke="${c.scrRule}" stroke-dasharray="3 3"/>`,
      k.text(fmtVal(yCap), plotL - 8, baseY - chartH + 4, {size: 11, fill: c.scrDim, anchor: 'end', mono: true}),
      k.text(fmtVal(yCap / 2), plotL - 8, baseY - chartH / 2 + 4, {size: 11, fill: c.scrDim, anchor: 'end', mono: true}),
      k.text('0', plotL - 8, baseY + 4, {size: 11, fill: c.scrDim, anchor: 'end', mono: true}),
    );

    const step = plotW / Math.max(1, bars.length);
    const bwBar = isDaily ? Math.max(9, step * 0.68) : Math.min(36, step * 0.62);
    bars.forEach((b, idx) => {
      const bx0 = plotL + idx * step + (step - bwBar) / 2;
      const midX = bx0 + bwBar / 2;
      const hi = idx === pkBar && !b.isFuture && b.val > 0;
      if (b.isFuture) {
        out.push(`<line x1="${bx0.toFixed(1)}" y1="${baseY - 4}" x2="${(bx0 + bwBar).toFixed(1)}" y2="${baseY - 4}" stroke="${c.scrRule}" stroke-width="1.5"/>`);
      } else if (b.val > 0) {
        const bhBar = Math.max(5, (b.val / yCap) * chartH);
        const by0 = baseY - bhBar;
        const midLineY = baseY - chartH / 2;
        const lblY = Math.abs((by0 - 6) - midLineY) < 9 ? Math.min(by0 - 11, midLineY - 7) : by0 - 6;
        if (b.isPartial) {
          out.push(
            `<rect x="${bx0.toFixed(1)}" y="${by0.toFixed(1)}" width="${bwBar.toFixed(1)}" height="${bhBar.toFixed(1)}" fill="url(#m29-hatch)" stroke="${c.scrHi}" stroke-width="1.5" stroke-dasharray="3 2"/>`,
            k.text(`${fmtVal(b.val)}*`, midX.toFixed(1), lblY.toFixed(1), {size: 11, weight: 700, fill: c.scrHi, anchor: 'middle', mono: true, halo: c.band, haloWidth: 4}),
          );
        } else {
          out.push(`<rect x="${bx0.toFixed(1)}" y="${by0.toFixed(1)}" width="${bwBar.toFixed(1)}" height="${bhBar.toFixed(1)}" fill="${hi ? c.scrHi : c.band_ink}" fill-opacity="${hi ? 1 : 0.72}"/>`);
          if (!isDaily || hi) {
            out.push(k.text(fmtVal(b.val), midX.toFixed(1), lblY.toFixed(1), {size: 11, weight: 700, fill: hi ? c.scrHi : c.scrDim, anchor: 'middle', mono: true, halo: c.band, haloWidth: 4}));
          }
        }
      }
      if (!isDaily) {
        out.push(k.text(b.isPartial ? `${b.lbl}*` : b.lbl, midX.toFixed(1), baseY + 19, {size: 12, weight: hi ? 800 : 600, fill: hi ? c.scrHi : c.scrDim, anchor: 'middle', width: Math.max(24, step - 4)}));
      }
    });
    if (isDaily) {
      [[0, 'start', '00'], [6, 'middle', '06'], [12, 'middle', '12'], [18, 'middle', '18'], [23, 'end', '24 点']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? plotL : anc === 'end' ? plotR : plotL + (hr + 0.5) * step;
        out.push(k.text(lbl, tx.toFixed(1), baseY + 19, {size: 11.5, fill: c.scrDim, anchor: anc, mono: true}));
      });
    }

    // 屏内底行状态与光标块
    const termFoot = !isDaily && view.partial
      ? `> 注：* 今日只算到 ${view.cutoff}，未完结`
      : `> ${k.headline(view)}`;
    out.push(
      `<line x1="${lx}" y1="${sy + sh - 40}" x2="${rx}" y2="${sy + sh - 40}" stroke="${c.scrRule}" stroke-width="1.2"/>`,
      k.text(termFoot, lx, sy + sh - 16, {size: 13.5, weight: 700, fill: c.band_ink, mono: false, width: span - 22}),
      `<rect x="${rx - 10}" y="${sy + sh - 28}" width="9" height="14" fill="${c.band_ink}"/>`,
    );

    // 机身下方物理面板：铭牌、软驱缝、亮度旋钮、实体电源灯与署名
    const deckY = by + bh + 22;
    out.push(
      // 左侧品牌三色小标与机身铭牌
      `<rect x="${bx}" y="${deckY + 14}" width="6" height="28" fill="${c.accent}"/>`,
      `<rect x="${bx + 8}" y="${deckY + 14}" width="6" height="28" fill="${c.led}"/>`,
      `<rect x="${bx + 16}" y="${deckY + 14}" width="6" height="28" fill="${c.ink}"/>`,
      k.text('COVEY TERM-29', bx + 32, deckY + 34, {size: 16, weight: 800, fill: c.ink, mono: true}),
      k.text(hidden ? '匿名终端' : `操作员：${view.owner.name}`, bx + 32, deckY + 58, {size: 14, weight: 700, fill: c.muted, width: 225}),
      // 右侧实体私章 + 电源按钮与绿灯
      k.seal(view.owner, rx - 118, deckY + 18, 36, c.ink),
      `<rect x="${rx - 66}" y="${deckY + 20}" width="54" height="32" rx="4" fill="${c.bezel}" stroke="${c.ink}" stroke-width="1.4"/>`,
      `<circle cx="${rx - 50}" cy="${deckY + 36}" r="4.5" fill="${c.led}"/>`,
      k.text('ON', rx - 26, deckY + 41, {size: 12.5, weight: 800, fill: c.ink, anchor: 'middle', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m29', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
