// m30 车站翻牌时刻表：深色金属站牌机壳 + 带横缝与轴钉的机械翻片行（周报 7 行、日报 8 行按时序对齐），醒目浅色行标最高值，未结束行明示截至。
(function (root) {
  'use strict';
  // 保留 3 套配色与 motifs.json variants=3 对齐，全部满足 WCAG 4.5:1。
  const PALETTES = [
    {name: '黑黄站牌', backdrop: '#2A2C2E', paper: '#161719', ink: '#F6F4EC', muted: '#B2B5BC', band: '#F2C53D', band_ink: '#161719', tile: '#24262A', tileBorder: '#3A3D44', pin: '#6F747E', hiBg: '#F6F1DC', hiInk: '#161719', hiAccent: '#B5381E', rule: '#2F3238'},
    {name: '深蓝时刻', backdrop: '#222B38', paper: '#111926', ink: '#F2F6FC', muted: '#A9B9CE', band: '#57C4E5', band_ink: '#0E1924', tile: '#1C2738', tileBorder: '#31425B', pin: '#657A96', hiBg: '#EAF4FA', hiInk: '#101B29', hiAccent: '#B33B1F', rule: '#253348'},
    {name: '铁路墨绿', backdrop: '#222D28', paper: '#111B17', ink: '#F3F6F1', muted: '#A7B8AE', band: '#E8B647', band_ink: '#131C18', tile: '#1B2A23', tileBorder: '#31483D', pin: '#657D71', hiBg: '#F4F1E2', hiInk: '#121E19', hiAccent: '#B53B20', rule: '#263830'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};

  function bolt(cx, cy, c) {
    return `<circle cx="${cx}" cy="${cy}" r="5.5" fill="${c.tile}" stroke="${c.pin}" stroke-width="1.3"/>`
      + `<circle cx="${cx}" cy="${cy}" r="2" fill="${c.pin}"/>`;
  }

  function flapTile(x, y, w, h, hi, c) {
    const bg = hi ? c.hiBg : c.tile;
    const border = hi ? c.band : c.tileBorder;
    const midY = y + h / 2;
    return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" rx="3.5" fill="${bg}" stroke="${border}" stroke-width="${hi ? 1.5 : 1}"/>`
      // 轻横缝置于文字底层（极淡，绝不切断数字可读性）+ 左右机械轴钉
      + `<line x1="${(x + 2).toFixed(1)}" y1="${midY.toFixed(1)}" x2="${(x + w - 2).toFixed(1)}" y2="${midY.toFixed(1)}" stroke="${hi ? '#000000' : '#000000'}" stroke-opacity="${hi ? 0.1 : 0.28}" stroke-width="1"/>`
      + `<rect x="${(x - 1).toFixed(1)}" y="${(midY - 3).toFixed(1)}" width="3" height="6" rx="1" fill="${c.pin}"/>`
      + `<rect x="${(x + w - 2).toFixed(1)}" y="${(midY - 3).toFixed(1)}" width="3" height="6" rx="1" fill="${c.pin}"/>`;
  }

  function shiftWord(startHr) {
    if (startHr < 6) return '凌晨';
    if (startHr < 12) return '上午';
    if (startHr < 18) return '下午';
    return '晚间';
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const pk = items.reduce((best, cur, i) => (!cur.isFuture && cur.value > (items[best] && !items[best].isFuture ? items[best].value : -1) ? i : best), 0);

    // v2.2 车站公告牌摘录
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let statusPill = `折合 ${k.one(m.workdays)} 工作日`;
    if (recs) {
      const rName = REC_NAME[recs[0].key] || '';
      statusPill = recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `${rName}破纪录`;
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const d = k.wowDelta(wow.hours.change);
      statusPill = d === '持平' ? `与${prevLbl}持平` : `较${prevLbl} ${d}`;
    } else if (nearRecs) {
      statusPill = `逼近${REC_NAME[nearRecs[0].key] || ''}纪录`;
    } else if (topics) {
      statusPill = `活跃话题 ${k.comma(topics)} 个`;
    }

    let footLeft = k.headline(view);
    if (del) footLeft = `负责人派活占工时 ${k.pct(del.lead_share)} · 共派 ${k.comma(del.dispatches)} 次`;
    else if (topics) footLeft = `本期共推进 ${k.comma(topics)} 个活跃话题`;

    const sx = 18, sy = 18, sw = W - 36, sh = H - 36;
    const lx = 38, rx = 562, span = rx - lx;

    // 顶部站名与长署名动态空间分配（保留防长英文署名碰撞保护）
    const ownerName = hidden ? '' : (view.owner.name || '');
    const nameMaxW = 136;
    const availToSeal = (rx - 44) - lx;
    const nameW = ownerName
      ? Math.min(nameMaxW, Math.ceil(k.measure(ownerName, Math.max(11, k.fit(ownerName, 19, nameMaxW)))))
      : 0;
    const titleMaxW = Math.max(195, availToSeal - (nameW > 0 ? nameW + 24 : 0));

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m30">`,
      `<defs>${k.grainDef('m30-grain', '#FFFFFF', 0.02)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 金属翻牌机箱外框 + 四角固定螺栓
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" rx="10" fill="${c.paper}" stroke="${c.tileBorder}" stroke-width="2.5"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" rx="10" fill="url(#m30-grain)"/>`,
      bolt(30, 30, c),
      bolt(W - 30, 30, c),
      bolt(30, H - 30, c),
      bolt(W - 30, H - 30, c),
      // 顶部站牌标题行（与长署名动态避让）
      k.text(`COVEY 翻牌时刻表 · ${c.name}`, lx, 64, {size: 27, weight: 800, fill: c.band, width: titleMaxW}),
      k.seal(view.owner, rx - 34, 38, 34, c.band),
      ownerName ? k.text(ownerName, rx - 44, 61, {size: 19, weight: 700, fill: c.ink, anchor: 'end', width: nameMaxW}) : '',
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.rule}" stroke-width="1.6"/>`,
    ];

    // 第二区：总计主翻牌窗（有非工时看点时主翻牌展示该看点）+ 周期与公告牌
    const showPill = hero ? hero.label : statusPill;
    if (hero && hero.sub) footLeft = hero.sub;
    out.push(
      flapTile(lx, 96, 268, 80, false, c),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx + 16, 154, {
        size: 50, unitSize: 20, weight: 900, unitWeight: 700, fill: c.band, unitFill: c.ink, family: k.MONO, unitFamily: k.SANS, width: 236, track: -2, dx: 8,
      }),
      k.text(view.label, rx, 122, {size: 15, weight: 700, fill: c.ink, anchor: 'end', width: 240, num: true}),
      k.badge(showPill, rx, 140, {h: 32, px: 12, size: 14, weight: 800, bg: c.band, fg: c.band_ink, rx: 4, align: 'right', maxW: 240, num: true}).svg,
    );

    // 时刻表列头（日期 / 时段 | 星期 / 班次 | 主列 | 状态）
    const hdrY = 204;
    const c1x = lx, c1w = 136;
    const c2x = c1x + c1w + 8, c2w = 82;
    const c3x = c2x + c2w + 8, c3w = 140;
    const c4x = c3x + c3w + 8, c4w = rx - c4x;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    out.push(
      `<line x1="${lx}" y1="${hdrY - 14}" x2="${rx}" y2="${hdrY - 14}" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.text(isDaily ? '时段区间' : (isSeg ? '时间段' : '日期'), c1x + 10, hdrY + 6, {size: 13, weight: 700, fill: c.muted}),
      k.text(isDaily ? '班次' : (bKind === 'weekly' ? '周次' : (bKind === 'segment' ? '段次' : '星期')), c2x + c2w / 2, hdrY + 6, {size: 13, weight: 700, fill: c.muted, anchor: 'middle'}),
      k.text(ser.metric !== 'hours' ? ser.title.replace(/^各段/, '') : '累计工时', c3x + c3w - 10, hdrY + 6, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
      k.text(isDaily ? '运行状态' : '完成 / 状态', c4x + c4w - 10, hdrY + 6, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
    );

    // 翻牌主体行：周报按日（最多 7 行），日报 8 行（00–03 至 21–24 点），长周期按周或分段
    const rowsStartY = 224;
    const rowH = items.length <= 7 ? 56 : 50;
    const rowGap = items.length <= 7 ? 10 : 8;

    items.forEach((it, idx) => {
      const ry = rowsStartY + idx * (rowH + rowGap);
      const hi = idx === pk && !it.isFuture && it.value > 0;
      const col1 = isDaily ? `${it.date} 点` : (isSeg ? it.spanLabel : it.date);
      const col2 = isDaily ? shiftWord(it.start) : (bKind === 'weekly' ? `第 ${idx + 1} 周` : (bKind === 'segment' ? `第 ${idx + 1} 段` : it.label));
      const col3 = it.isFuture ? '未到' : `${fmtVal(it.value)} ${unitWord}`;
      let col4 = '';
      if (it.isFuture) col4 = '尚未到来';
      else if (it.isPartial) col4 = `截至 ${view.cutoff}`;
      else if (hi) col4 = isDaily ? '最忙时段' : (k.isMondayWeek(view) ? '本周最忙' : '本期最忙');
      else if (!isDaily && Number(it.done || 0) > 0) col4 = `${k.comma(it.done)} 轮`;
      else if (it.value > 0) col4 = '已收版';
      else col4 = '空闲';

      const textY = ry + rowH * 0.64;
      const mainFill = hi ? c.hiInk : (it.isFuture ? c.muted : c.ink);
      const valFill = hi ? c.hiAccent : (it.isFuture ? c.muted : c.band);
      const statFill = hi ? c.hiAccent : (it.isPartial ? c.band : c.muted);

      out.push(
        flapTile(c1x, ry, c1w, rowH, hi, c),
        flapTile(c2x, ry, c2w, rowH, hi, c),
        flapTile(c3x, ry, c3w, rowH, hi, c),
        flapTile(c4x, ry, c4w, rowH, hi, c),
        k.text(col1, c1x + 12, textY, {size: 16, weight: 800, fill: mainFill, mono: true, width: c1w - 20}),
        k.text(col2, c2x + c2w / 2, textY, {size: 16, weight: 800, fill: mainFill, anchor: 'middle', width: c2w - 10}),
        k.text(col3, c3x + c3w - 12, textY, {size: 18, weight: 900, fill: valFill, anchor: 'end', width: c3w - 20, num: true}),
        k.text(col4, c4x + c4w - 12, textY, {size: 14.5, weight: hi || it.isPartial ? 800 : 700, fill: statFill, anchor: 'end', width: c4w - 18, num: true}),
      );
    });

    // 底部发车公告与截止栏
    const footY = 716;
    out.push(
      `<line x1="${lx}" y1="${footY - 12}" x2="${rx}" y2="${footY - 12}" stroke="${c.rule}" stroke-width="1.6"/>`,
      k.text(footLeft, lx, footY + 20, {size: 15, weight: 700, fill: c.ink, width: 350}),
      k.text(m.done > 0 ? `总计做完 ${k.comma(m.done)} 轮` : `总计新开 ${k.comma(m.created)} 轮`, lx, footY + 48, {size: 13.5, weight: 600, fill: c.muted, width: 280}),
      k.text(cutTxt || `${String(view.date_key || '').replace(/-/g, '.')} 全班次收版`, rx, footY + 34, {size: 14, weight: 800, fill: c.band, anchor: 'end', width: 175, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m30', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
