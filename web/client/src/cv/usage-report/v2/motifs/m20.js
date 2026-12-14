// m20 线装和风文库书与折回横腰封：参差书口、靛青书脊、章节式目录（7 日或 0–24 点 8 段）与跨书脊包覆腰封。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '靛青柿红', backdrop: '#DDD6C8', shadow: '#B3AA9B', paper: '#F7F3EA', edge1: '#EFE9DC', edge2: '#E4DCCB', ink: '#1D334A', muted: '#485A6C', band: '#1D334A', band_ink: '#F7F3EA', obi: '#B53B22', obiDark: '#872916', obiInk: '#FBF7F0', rule: '#D5CCB9', spineMuted: '#D6CBB8'},
    {name: '墨绿赭红', backdrop: '#D7DDD6', shadow: '#AAB5AA', paper: '#F6F4EC', edge1: '#ECE9DC', edge2: '#E0DCCB', ink: '#1A382F', muted: '#475D55', band: '#1A382F', band_ink: '#F6F4EC', obi: '#A6461D', obiDark: '#7C3213', obiInk: '#FBF8F1', rule: '#CFCBB8', spineMuted: '#D1D8CE'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};
  const REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个 AI'};
  const CH_NUM = ['一', '二', '三', '四', '五', '六', '七', '八'];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const items = k.buckets(view, 8);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};

    // v2.2 本期发现腰封文案（严格先查 hidden，缺字段回退 v2.1 实绩发现）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let obiTag = '本期发现';
    let obiTitle = '';
    let obiSub = '';
    if (recs) {
      const r0 = recs[0];
      const rLabel = REC_NAME[r0.key] || '单期纪录';
      const rUnit = REC_UNIT[r0.key] || '';
      const rVal = r0.key === 'hours' ? k.one(r0.value) : k.comma(r0.value);
      const rPrev = r0.key === 'hours' ? k.one(r0.previous) : k.comma(r0.previous);
      const prevScope = isDaily
        ? `${k.shortDate(r0.previous_date)} 的`
        : `${k.recordWhenText(view, r0.previous_date)}的`;
      obiTag = '刷新纪录';
      obiTitle = recs.length > 1
        ? `${rLabel}等 ${recs.length} 项破纪录`
        : `${rLabel}冲上 ${rVal} ${rUnit}`.trim();
      obiSub = `${rLabel} ${rVal} ${rUnit}，超过 ${prevScope} ${rPrev} ${rUnit}。`.replace(/\s+，/g, '，').replace(/\s+。/g, '。');
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const chg = wow.hours.change;
      const delta = k.wowDelta(chg);
      obiTag = '上期对照';
      obiTitle = delta === '持平' ? `与${prevLbl}工时持平` : `较${prevLbl}${chg > 0 ? '多跑' : '少跑'} ${k.pct(Math.abs(chg))}`;
      obiSub = `本期 ${k.one(wow.hours.this)} 小时，${prevLbl} ${k.one(wow.hours.last)} 小时。`;
    } else if (nearRecs) {
      const nr = nearRecs[0];
      const nLabel = REC_NAME[nr.key] || '纪录';
      const nUnit = REC_UNIT[nr.key] || '';
      const nVal = nr.key === 'hours' ? k.one(nr.value) : k.comma(nr.value);
      const nRec = nr.key === 'hours' ? k.one(nr.record) : k.comma(nr.record);
      const recWhen = isDaily ? k.shortDate(nr.record_date) : k.recordWhenText(view, nr.record_date);
      obiTag = '逼近纪录';
      obiTitle = `${nLabel}差一点追平历史最高`;
      obiSub = `本期 ${nVal} ${nUnit}，历史纪录 ${nRec} ${nUnit}（${recWhen}）。`;
    } else if (del) {
      obiTag = '协同派活';
      obiTitle = `负责人派活占总工时 ${k.pct(del.lead_share)}`;
      obiSub = `${del.leads} 位负责人共派发 ${k.comma(del.dispatches)} 次，覆盖 ${k.comma(del.topics)} 个话题。`;
    } else {
      obiTitle = k.headline(view);
      obiSub = k.subline(view);
    }

    // 腰封底部双栏轻附注（绝不套三栏模板）
    const noteLeft = topics
      ? `活跃话题 ${k.comma(topics)} 个`
      : (m.done > 0 ? `累计完成 ${k.comma(m.done)} 轮` : `新开任务 ${k.comma(m.created)} 轮`);
    const noteRight = del
      ? `派活占工时 ${k.pct(del.lead_share)}`
      : (k.has(view, 'peak') ? `峰值 ${m.peak} 个 AI` : `折合 ${k.one(m.workdays)} 工作日`);

    // 书本体坐标：左侧露参差书口（x: 30..52），主封面（x: 52..472），右侧圆脊（x: 472..562）
    const by = 28, bh = 764;
    const covX = 52, covR = 472, spineW = 90;
    const lx = covX + 26, rx = covR - 24, span = rx - lx;
    const dateRange = isDaily
      ? String(view.until || '').replace(/-/g, '.')
      : k.dateRange(view.since, view.until);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m20">`,
      `<defs>${k.grainDef('m20-grain', c.ink, 0.032)}${k.hatchDef('m20-hatch', c.ink, 0.35, 6)}</defs>`,
      // 书案背景 + 实体书投影
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="38" y="${by + 10}" width="530" height="${bh}" rx="3" fill="${c.shadow}" fill-opacity="0.52"/>`,
      // 左侧多层参差纸口（3 层错落书页，一眼认出实体线装文库本）
      `<polygon points="30,${by + 10} 52,${by + 6} 52,${by + bh - 6} 30,${by + bh - 10}" fill="${c.edge2}"/>`,
      `<polygon points="36,${by + 6} 52,${by + 3} 52,${by + bh - 3} 36,${by + bh - 6}" fill="${c.edge1}"/>`,
      `<line x1="36" y1="${by + 8}" x2="36" y2="${by + bh - 8}" stroke="${c.rule}" stroke-width="0.9"/>`,
      `<line x1="42" y1="${by + 5}" x2="42" y2="${by + bh - 5}" stroke="${c.rule}" stroke-width="0.9"/>`,
      `<line x1="47" y1="${by + 3}" x2="47" y2="${by + bh - 3}" stroke="${c.rule}" stroke-width="0.8"/>`,
      // 封面主纸面 + 轻纸纹
      `<rect x="${covX}" y="${by}" width="${covR - covX}" height="${bh}" fill="${c.paper}"/>`,
      `<rect x="${covX}" y="${by}" width="${covR - covX}" height="${bh}" fill="url(#m20-grain)"/>`,
      // 右侧实体靛青/墨绿书脊 + 封面脊沟压痕线
      `<rect x="${covR}" y="${by}" width="${spineW}" height="${bh}" rx="2" fill="${c.band}"/>`,
      `<line x1="${covR}" y1="${by}" x2="${covR}" y2="${by + bh}" stroke="#000000" stroke-opacity="0.22" stroke-width="2.2"/>`,
      `<line x1="${covR - 8}" y1="${by}" x2="${covR - 8}" y2="${by + bh}" stroke="${c.rule}" stroke-width="1"/>`,
      `<line x1="${covR + 8}" y1="${by}" x2="${covR + 8}" y2="${by + bh}" stroke="#FFFFFF" stroke-opacity="0.16" stroke-width="1"/>`,
      // 书脊竖排短书名（仅短书名与年份日期）
      k.text(isDaily ? '个人日报' : (m.days === 7 ? '七日手记' : (m.days === 1 ? '单日手记' : '多日手记')), covR + 50, by + 44, {size: 23, weight: 700, fill: c.band_ink, family: k.SERIF, vertical: true, track: 6}),
      k.text(dateRange, covR + 24, by + 56, {size: 13, fill: c.spineMuted, mono: true, vertical: true, track: 1.5}),
      k.text('COVEY 文库', covR + 46, by + bh - 30, {size: 12, weight: 700, fill: c.spineMuted, anchor: 'middle'}),
    ];

    // 封面顶部：横排期次、作者名与私章
    out.push(
      k.text(`COVEY 文库 · ${view.label}`, lx, by + 38, {size: 13.5, weight: 700, fill: c.muted, width: span - 54, num: true}),
      k.text(hidden ? '无名氏手记' : view.owner.name, lx, by + 76, {size: 24, weight: 700, fill: c.ink, family: k.SERIF, width: span - 56, track: 1.5}),
      k.seal(view.owner, rx - 40, by + 30, 40, c.obi),
      `<line x1="${lx}" y1="${by + 92}" x2="${rx}" y2="${by + 92}" stroke="${c.ink}" stroke-opacity="0.28" stroke-width="1.2"/>`,
    );

    // 封面主数（tspan 同基线紧排）+ 折算副句
    const doneBrief = m.done > 0 ? `做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    out.push(
      k.numUnit(k.one(m.hours), '小时', lx - 2, by + 158, {
        size: 60, unitSize: 22, weight: 800, unitWeight: 700, fill: c.ink, width: span, track: -2, dx: 9,
      }),
      k.text(`折合 ${k.one(m.workdays)} 个工作日 · ${doneBrief}`, lx, by + 198, {size: 14.5, weight: 600, fill: c.muted, width: span}),
    );

    // 章节目录区（取代旧版重复山脊：周报 7 章按日排，日报 8 章按 00–03 至 21–24 排，长周期按周或分段）
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const tocY = by + 224;
    out.push(
      k.text(
        isDaily ? '目次 · 0–24 点八段实录' : (bKind === 'weekly' ? `目次 · 近 ${m.days} 天按周实录` : (bKind === 'segment' ? `目次 · 近 ${m.days} 天分段实录` : `目次 · 近 ${m.days} 天逐日实录`)),
        lx, tocY, {size: 14, weight: 800, fill: c.ink, family: k.SERIF, width: 220},
      ),
      k.text(isDaily || isSeg ? `最忙 ${pkItem.spanLabel}` : `最忙 ${pkItem.label}`, rx, tocY, {size: 13.5, weight: 700, fill: c.obi, anchor: 'end', width: 150}),
      `<line x1="${lx}" y1="${tocY + 10}" x2="${rx}" y2="${tocY + 10}" stroke="${c.ink}" stroke-width="1.4"/>`,
    );
    const rowStep = items.length <= 7 ? 31 : 27.5;
    items.forEach((it, idx) => {
      const ry = tocY + 34 + idx * rowStep;
      const hi = idx === pk && it.value > 0;
      const chWord = CH_NUM[idx] || String(idx + 1);
      const leftTxt = isDaily
        ? `第${chWord}段  ${it.date} 点${it.isPartial ? '*' : ''}`
        : (isSeg
          ? `第${chWord}章  ${it.spanLabel}${it.isPartial ? '*' : ''}`
          : `第${chWord}章  ${it.label} ${it.date}${it.isPartial ? '*' : ''}`);
      const rightTxt = it.isFuture
        ? '未到'
        : `${k.one(it.value)} 小时`;
      if (hi) {
        out.push(`<rect x="${lx - 6}" y="${(ry - 17).toFixed(1)}" width="${span + 12}" height="${(rowStep - 4).toFixed(1)}" rx="2" fill="${c.obi}" fill-opacity="0.1"/>`);
      }
      out.push(
        k.text(leftTxt, lx, ry, {size: 14, weight: hi ? 800 : 600, fill: hi ? c.obi : c.ink, width: 196, mono: false}),
        `<line x1="${lx + 196}" y1="${(ry - 4).toFixed(1)}" x2="${rx - 96}" y2="${(ry - 4).toFixed(1)}" stroke="${hi ? c.obi : c.rule}" stroke-width="1.1" stroke-dasharray="2 4"/>`,
        k.text(rightTxt, rx, ry, {size: 14.5, weight: hi ? 800 : 700, fill: hi ? c.obi : (it.isFuture ? c.muted : c.ink), anchor: 'end', width: 92, num: true}),
      );
    });

    // 折回包覆书脊的柿红横腰封（实体纸带从左纸口折入，包过正面并转折至右侧书脊）
    const obiY = by + 480, obiH = 198;
    out.push(
      // 左侧折口暗影 + 腰封底部压在封面上的投影
      `<polygon points="44,${obiY + 4} 52,${obiY} 52,${obiY + obiH} 44,${obiY + obiH - 4}" fill="${c.obiDark}"/>`,
      `<rect x="${covX}" y="${obiY + obiH}" width="${covR - covX + spineW}" height="6" fill="#000000" fill-opacity="0.14"/>`,
      // 正面主腰封带
      `<rect x="${covX}" y="${obiY}" width="${covR - covX}" height="${obiH}" fill="${c.obi}"/>`,
      `<rect x="${covX}" y="${obiY}" width="${covR - covX}" height="${obiH}" fill="url(#m20-grain)"/>`,
      // 转过书脊的腰封折段（更深一层明度表现立体转角）
      `<rect x="${covR}" y="${obiY}" width="${spineW + 4}" height="${obiH}" fill="${c.obiDark}"/>`,
      `<line x1="${covR}" y1="${obiY}" x2="${covR}" y2="${obiY + obiH}" stroke="#000000" stroke-opacity="0.32" stroke-width="2"/>`,
      `<line x1="${covX}" y1="${obiY + 1}" x2="${covR + spineW + 4}" y2="${obiY + 1}" stroke="#FFFFFF" stroke-opacity="0.22" stroke-width="1"/>`,
      // 书脊腰封竖排四字标签
      k.text(obiTag, covR + 46, obiY + 42, {size: 20, weight: 800, fill: c.obiInk, family: k.SERIF, vertical: true, track: 6}),
      // 腰封正面内容：标签、主发现、依据与双项轻注
      k.badge(obiTag, lx, obiY + 18, {h: 24, px: 10, size: 12.5, weight: 800, bg: c.obiInk, fg: c.obi, maxW: 110}).svg,
      k.text(obiTitle, lx, obiY + 78, {size: 23, weight: 800, fill: c.obiInk, family: k.SERIF, width: span}),
      k.lines(obiSub, lx, obiY + 110, 22, {size: 14.5, weight: 500, fill: c.obiInk, opacity: 0.94, width: span, maxLines: 2}),
      `<line x1="${lx}" y1="${obiY + 152}" x2="${rx}" y2="${obiY + 152}" stroke="${c.obiInk}" stroke-opacity="0.32" stroke-width="1"/>`,
      k.text(noteLeft, lx, obiY + 178, {size: 14, weight: 700, fill: c.obiInk, width: span * 0.52, num: true}),
      k.text(noteRight, rx, obiY + 178, {size: 14, weight: 700, fill: c.obiInk, anchor: 'end', width: span * 0.46, num: true}),
    );

    // 封面底栏（腰封下方露出米色封底与截止信息）
    out.push(
      k.text(k.toolsLine(view) || 'Covey 文库 · 实测编印', lx, by + bh - 34, {size: 12.5, weight: 600, fill: c.muted, width: 258}),
      k.text(cutTxt || `${view.date_key} 收版`, rx, by + bh - 34, {size: 12.5, weight: 700, fill: c.ink, anchor: 'end', width: 112, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m20', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
