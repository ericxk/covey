// m08 首日封与封角连票：实体纪念信封 + 右上角双联齿孔邮票（邮资位写峰值）+ 跨票齿日戳只压空白 + 单色语义工时柱。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '灰绿藏青', backdrop: '#CFD7CC', shadow: '#AAB5A6', paper: '#FCF9F1', flap: '#F2ECE0', ink: '#1F3556', muted: '#4A5B6E', band: '#1F3556', band_ink: '#FCF9F1', accent: '#B63827', stampBg: '#F4EFE4', rule: '#CFC8B8'},
    {name: '暖灰绛红', backdrop: '#D7CFC6', shadow: '#B5ABA0', paper: '#FDFBF6', flap: '#F3ECE2', ink: '#381D23', muted: '#5F4B4F', band: '#381D23', band_ink: '#FDFBF6', accent: '#A62D24', stampBg: '#F5EDE4', rule: '#D5CBBF'},
  ];

  // 实体邮票外圈与中缝圆齿孔
  function pairPerfs(x, y, w, h, midX, bg) {
    const out = [];
    const step = 14;
    for (let px = x + 10; px <= x + w - 8; px += step) {
      out.push(`<circle cx="${px}" cy="${y}" r="4.2" fill="${bg}"/>`);
      out.push(`<circle cx="${px}" cy="${y + h}" r="4.2" fill="${bg}"/>`);
    }
    for (let py = y + 10; py <= y + h - 8; py += step) {
      out.push(`<circle cx="${x}" cy="${py}" r="4.2" fill="${bg}"/>`);
      out.push(`<circle cx="${x + w}" cy="${py}" r="4.2" fill="${bg}"/>`);
      out.push(`<circle cx="${midX}" cy="${py}" r="3.4" fill="${bg}"/>`);
    }
    return out.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const cap = k.niceCeil(maxV, 1);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '当日', spanLabel: '00–03 点', date: '', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（纪录 / 周对比 / 活跃话题，缺失退回 v2.1）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const recMeta = {
      hours: {name: '工时', short: '工时', fmt: v => `${k.one(v)} 小时`},
      created: {name: '新开轮次', short: '新开', fmt: v => `${k.comma(v)} 轮`},
      done: {name: '做完轮次', short: '做完', fmt: v => `${k.comma(v)} 轮`},
      topics: {name: '活跃话题', short: '话题', fmt: v => `${k.comma(v)} 个`},
      peak: {name: '最高并行', short: '并行', fmt: v => `${Math.round(Number(v || 0))} 个 AI`},
    };
    const topRec = recs && recs[0] && recMeta[recs[0].key] ? {meta: recMeta[recs[0].key], rec: recs[0]} : null;

    // 信封主体几何
    const ex = 26, ey = 30, ew = 548, eh = 760;
    const lx = ex + 32, rx = ex + ew - 32, span = rx - lx;
    // 右上角双联邮票几何（左副票 + 右主票）
    const stX = 296, stY = 58, stW = 248, stH = 172, stMid = stX + 116;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m08">`,
      `<defs>${k.grainDef('m08-grain', c.ink, 0.028)}${k.hatchDef('m08-hatch', c.ink, 0.44, 6)}${k.hatchDef('m08-hatch-hi', c.accent, 0.56, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 信封实体投影与纸身
      `<rect x="${ex + 6}" y="${ey + 9}" width="${ew}" height="${eh}" rx="4" fill="${c.shadow}" fill-opacity="0.52"/>`,
      `<rect x="${ex}" y="${ey}" width="${ew}" height="${eh}" rx="4" fill="${c.paper}" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<rect x="${ex}" y="${ey}" width="${ew}" height="${eh}" rx="4" fill="url(#m08-grain)"/>`,
      // 信封顶底航空首日封斜纹细边条（仅 6px，点出信封轮廓）
    ];
    for (let ax = ex + 8; ax < ex + ew - 16; ax += 28) {
      out.push(
        `<polygon points="${ax},${ey} ${ax + 12},${ey} ${ax + 7},${ey + 7} ${ax - 5},${ey + 7}" fill="${c.accent}" fill-opacity="0.82"/>`,
        `<polygon points="${ax + 14},${ey} ${ax + 24},${ey} ${ax + 19},${ey + 7} ${ax + 9},${ey + 7}" fill="${c.ink}" fill-opacity="0.82"/>`,
        `<polygon points="${ax},${ey + eh - 7} ${ax + 12},${ey + eh - 7} ${ax + 7},${ey + eh} ${ax - 5},${ey + eh}" fill="${c.accent}" fill-opacity="0.82"/>`,
        `<polygon points="${ax + 14},${ey + eh - 7} ${ax + 24},${ey + eh - 7} ${ax + 19},${ey + eh} ${ax + 9},${ey + eh}" fill="${c.ink}" fill-opacity="0.82"/>`,
      );
    }

    // 1) 左上信封首日封抬头（避开邮戳与连票）
    out.push(
      k.text('COVEY 首日封', lx, ey + 58, {size: 24, weight: 800, fill: c.ink, family: k.SERIF, track: 1.5, width: 220}),
      k.text('FIRST DAY COVER', lx, ey + 78, {size: 11.5, weight: 700, fill: c.muted, mono: true, track: 1.2}),
      k.badge(view.label, lx, ey + 92, {h: 28, px: 11, size: 13, weight: 700, bg: c.band, fg: c.band_ink, maxW: 222, num: true}).svg,
    );

    // 2) 右上角双联齿孔邮票（主票邮资位写峰值，副票记活跃天数/最忙钟点）
    out.push(
      `<rect x="${stX + 3}" y="${stY + 4}" width="${stW}" height="${stH}" fill="${c.shadow}" fill-opacity="0.35"/>`,
      `<rect x="${stX}" y="${stY}" width="${stW}" height="${stH}" fill="${c.stampBg}"/>`,
      pairPerfs(stX, stY, stW, stH, stMid, c.paper),
      // 左副票内框
      `<rect x="${stX + 11}" y="${stY + 12}" width="${stMid - stX - 20}" height="${stH - 24}" fill="${c.paper}" stroke="${c.ink}" stroke-width="1.5"/>`,
      // 右主票内框（邮资位写峰值）
      `<rect x="${stMid + 9}" y="${stY + 12}" width="${stX + stW - stMid - 20}" height="${stH - 24}" fill="${c.band}"/>`,
      `<rect x="${stMid + 14}" y="${stY + 17}" width="${stX + stW - stMid - 30}" height="${stH - 34}" fill="none" stroke="${c.band_ink}" stroke-opacity="0.45" stroke-width="1"/>`,
    );

    // 副票内容（顶部恒标真实指标名不被破纪录覆盖，全周打卡须满 7 天且全勤）
    const subCx = stX + 11 + (stMid - stX - 20) / 2;
    const hourly = view.series.hourly || [];
    const hotHr = m.hot_hour != null ? Number(m.hot_hour) : hourly.reduce((b, v, i) => (v > (hourly[b] || -1) ? i : b), 0);
    const hotVal = Number(hourly[hotHr] || 0);
    const fullActive = Number(m.active_days || 0) >= m.days && m.days > 1;
    const activeSub = fullActive ? (m.days === 7 ? '全周打卡' : '全期打卡') : '天有产出';
    out.push(
      k.text(isDaily ? '最忙单时' : '活跃天数', subCx.toFixed(1), stY + 38, {size: 12.5, weight: 800, fill: c.muted, anchor: 'middle'}),
      k.text(
        isDaily ? `${k.pad2(hotHr)} 点` : `${m.active_days}/${m.days}`,
        subCx.toFixed(1), stY + 84,
        {size: 30, weight: 900, fill: c.ink, anchor: 'middle', width: 84, num: true},
      ),
      k.text(
        isDaily ? `${k.one(hotVal)} 小时` : activeSub,
        subCx.toFixed(1), stY + 114,
        {size: 13, weight: 700, fill: c.accent, anchor: 'middle', width: 86, num: true},
      ),
    );

    // 主票内容（邮资位写峰值数字）
    const mainCx = stMid + 9 + (stX + stW - stMid - 20) / 2;
    out.push(
      k.text('峰值邮资 · PEAK', mainCx.toFixed(1), stY + 38, {size: 11.5, weight: 700, fill: c.band_ink, opacity: 0.82, anchor: 'middle', mono: true}),
      k.numUnit(fmtVal(pkItem.value), ser.unit, mainCx, stY + 98, {
        size: 38, unitSize: 16, weight: 900, unitWeight: 700, fill: c.band_ink, anchor: 'middle', width: 96, track: -1.5, dx: 4,
      }),
      `<line x1="${stMid + 24}" y1="${stY + 114}" x2="${stX + stW - 24}" y2="${stY + 114}" stroke="${c.band_ink}" stroke-opacity="0.35" stroke-width="1"/>`,
      k.text(
        isDaily ? pkItem.spanLabel : (pkItem.kind === 'weekly' ? '最忙一周' : (pkItem.kind === 'segment' ? '最忙一段' : pkItem.label)),
        mainCx.toFixed(1), stY + 135, {size: 13.5, weight: 800, fill: c.band_ink, anchor: 'middle', width: 94},
      ),
      k.text(
        isDaily ? k.shortDate(view.until) : (pkItem.kind === 'weekly' || pkItem.kind === 'segment' ? pkItem.spanLabel : pkItem.date),
        mainCx.toFixed(1), stY + 153, {size: 11.5, weight: 600, fill: c.band_ink, opacity: 0.78, anchor: 'middle', mono: true, width: 94},
      ),
    );

    // 3) 跨票齿和信封纸的邮政日戳（只压在信封空白区与副票底部纯白边上，零压字）
    const pmx = 248, pmy = 224;
    const isPkSeg = !isDaily && (pkItem.kind === 'weekly' || pkItem.kind === 'segment');
    const pmDate = isDaily ? k.shortDate(view.until) : (isPkSeg ? pkItem.spanLabel : (pkItem.date || k.shortDate(view.until)));
    out.push(
      `<g transform="translate(${pmx},${pmy}) rotate(-8)" opacity="0.88">`,
      `<path d="M 44 -6 Q 56 -11 68 -6 T 92 -6 T 116 -6" fill="none" stroke="${c.accent}" stroke-width="1.3"/>`,
      `<path d="M 44 2 Q 56 -3 68 2 T 92 2 T 116 2" fill="none" stroke="${c.accent}" stroke-width="1.3"/>`,
      `<path d="M 44 10 Q 56 5 68 10 T 92 10 T 116 10" fill="none" stroke="${c.accent}" stroke-width="1.3"/>`,
      `<circle cx="0" cy="0" r="42" fill="none" stroke="${c.accent}" stroke-width="2.2"/>`,
      `<circle cx="0" cy="0" r="35" fill="none" stroke="${c.accent}" stroke-width="1"/>`,
      `<line x1="-33" y1="-11" x2="33" y2="-11" stroke="${c.accent}" stroke-width="1"/>`,
      `<line x1="-33" y1="11" x2="33" y2="11" stroke="${c.accent}" stroke-width="1"/>`,
      k.text(topRec ? (recs.length > 1 ? `${recs.length} 项新高` : `${topRec.meta.short}新高`) : 'COVEY 邮戳', 0, -18, {size: 10.5, weight: 800, fill: c.accent, anchor: 'middle'}),
      k.text(pmDate, 0, 5, {size: isPkSeg ? 10 : 13, minSize: 8.5, weight: 800, fill: c.accent, anchor: 'middle', mono: true, width: 64}),
      k.text(isDaily ? '24 H 实测' : (isPkSeg ? (pkItem.kind === 'weekly' ? '最忙一周' : '最忙一段') : k.spaced(`${pkItem.label} 最忙`)), 0, 25, {size: 10.5, weight: 700, fill: c.accent, anchor: 'middle'}),
      `</g>`,
    );

    // 4) 信封正中收件与主数区（手写信封横线排版，大气直读）
    const midTop = 278;
    out.push(
      `<line x1="${lx}" y1="${midTop}" x2="${rx}" y2="${midTop}" stroke="${c.ink}" stroke-width="2"/>`,
      k.seal(view.owner, lx, midTop + 16, 36, c.ink),
      k.text('收件人', lx + 46, midTop + 26, {size: 12.5, weight: 700, fill: c.muted}),
      k.text(!hidden && view.owner.name ? view.owner.name : '匿名纪念封', lx + 46, midTop + 52, {size: 23, weight: 800, fill: c.ink, family: k.SERIF, width: 220}),
      k.text(cutTxt || '已核验收版', rx, midTop + 44, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 170}),
      `<line x1="${lx}" y1="${midTop + 68}" x2="${rx}" y2="${midTop + 68}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(hero ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label) : (isDaily ? '当日累计 AI 工时' : `近 ${m.days} 天累计 AI 工时`), lx, midTop + 98, {size: 15, weight: 700, fill: c.muted, width: span}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx - 2, midTop + 174, {
        size: 76, unitSize: 26, weight: 900, unitWeight: 700, fill: c.ink, width: span, track: -2.5, dx: 10,
      }),
    );

    // 附邮摘要行（看点换核时直接印当前看点副说明，否则走原 v2.2 纪录/周对比/话题）
    const roundNote = m.done > 0 ? `累计完成 ${k.comma(m.done)} 轮` : `本期新开 ${k.comma(m.created)} 轮`;
    let postNote = '';
    if (hero) {
      postNote = hero.sub || k.headline(view);
    } else if (topRec) {
      const more = recs.length > 1 ? `等 ${recs.length} 项` : '';
      postNote = `刷新${topRec.meta.name}纪录（${topRec.meta.fmt(topRec.rec.value)}）${more} · ${roundNote}`;
    } else if (wowH) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      postNote = pctStr === '0%'
        ? `与${prevLbl}持平 · ${roundNote}`
        : `比${prevLbl}${ch > 0 ? '多' : '少'}跑 ${pctStr} · ${roundNote}`;
    } else if (topicsActive > 0) {
      postNote = `寄出 ${k.comma(topicsActive)} 个活跃话题 · ${roundNote}`;
    } else {
      postNote = k.headline(view);
    }
    out.push(
      k.text(postNote, lx, midTop + 210, {size: 16.5, weight: 700, fill: c.accent, width: span}),
      `<line x1="${lx}" y1="${midTop + 228}" x2="${rx}" y2="${midTop + 228}" stroke="${c.ink}" stroke-width="1.6"/>`,
    );

    // 5) 下半区实测柱图（删掉无义多色柱：仅普通色 c.ink + 峰值色 c.accent + 未完结斜纹）
    const chTop = 534, baseY = 682, chH = 114;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const chTitle = ser.metric !== 'hours'
      ? `${ser.title}（${unitWord}）`
      : (isDaily
        ? '0–24 点每 3 小时投递记录'
        : (bKind === 'weekly' ? '按周累计投递记录' : (bKind === 'segment' ? '分段累计投递记录' : `近 ${m.days} 天逐日投递记录`)));
    out.push(
      k.text(chTitle, lx, chTop, {size: 14.5, weight: 800, fill: c.ink, width: 290}),
      k.text(`峰值 ${isDaily || isSeg ? pkItem.spanLabel : pkItem.label} ${fmtVal(pkItem.value)} ${unitWord}`, rx, chTop, {size: 13.5, weight: 700, fill: c.accent, anchor: 'end', width: 205, num: true}),
      `<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.6"/>`,
    );
    const step = span / Math.max(1, items.length);
    const bw = Math.min(42, step * 0.6);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 16}" width="${bw.toFixed(1)}" height="16" fill="url(#m08-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(10, (it.value / cap) * chH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#${hi ? 'm08-hatch-hi' : 'm08-hatch'})" stroke="${hi ? c.accent : c.ink}" stroke-width="1.8" stroke-dasharray="3 2"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.accent : c.ink}" fill-opacity="${hi ? 1 : 0.72}"/>`);
        }
        if (hi || it.isPartial) {
          out.push(k.text(fmtVal(it.value) + (it.isPartial ? '*' : ''), (bx + bw / 2).toFixed(1), (by - 8).toFixed(1), {size: hi ? 14.5 : 13, weight: 800, fill: hi ? c.accent : c.ink, anchor: 'middle', num: true}));
        }
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), baseY + 22, {size: isDaily || isSeg ? 12.5 : 14, weight: hi ? 800 : 700, fill: hi ? c.accent : c.ink, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 6)}));
    });

    // 信封底脚（done=0 时即使 pass_rate 不隐藏也不印“完成 0 轮”）
    const footLeft = m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null
      ? `完成 ${k.comma(m.done)} 轮 · 一次跑通率 ${k.pct(m.pass_rate)}`
      : `${m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`} · ${hero ? `累计 ${k.commaHours(m.hours)} 小时` : `折合 ${k.one(m.workdays)} 工作日`}`;
    out.push(
      `<line x1="${lx}" y1="726" x2="${rx}" y2="726" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(footLeft, lx, 756, {size: 14, weight: 700, fill: c.muted, width: 315, num: true}),
      k.text(cutTxt || `FDC ${view.date_key}`, rx, 756, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 165, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m08', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
