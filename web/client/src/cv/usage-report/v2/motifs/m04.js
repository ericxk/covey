// m04 半抽出黑胶唱片封套：方套吃住黑胶唱片三分之一、露出细密沟槽与窄高光盘心 + 完整 7 天 / 8 段曲目表逐项列数。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '午夜松蓝', backdrop: '#E6DFD2', shadow: '#BFB5A3', paper: '#FAF6EE', ink: '#16262E', muted: '#524E45', band: '#16262E', band_ink: '#FAF6EE', accent: '#B83F24', gold: '#E5A838', disc: '#111418', groove: '#2A3138', rule: '#D6CEC0', spine: '#0E1A20'},
    {name: '复古棕黑', backdrop: '#E4DACB', shadow: '#BDAF9B', paper: '#F9F3E9', ink: '#241B16', muted: '#5D5046', band: '#241B16', band_ink: '#F9F3E9', accent: '#A83A22', gold: '#DFA134', disc: '#161210', groove: '#302823', rule: '#D8CCB9', spine: '#1A130F'},
  ];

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
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '当日', spanLabel: '00–03 点', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 看点：破纪录限定标 / 活跃话题 / 周对比 / 负责人派活（缺失优雅回退 v2.1）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;

    // 上半区几何：唱片圆心在右、方封套在左，封套严格吃住黑胶唱片三分之一（覆盖 104 / 308 px）
    const sx = 28, sy = 30, sw = 338, sh = 338;
    const vcx = 416, vcy = sy + sh / 2, vr = 154;
    const spineDate = isDaily || view.since === view.until
      ? String(view.until || '').replace(/-/g, '.')
      : `${String(view.since || '').replace(/-/g, '.')} – ${k.shortDate(view.until)}`;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m04">`,
      `<defs>`,
      `<clipPath id="m04-disc-clip"><circle cx="${vcx}" cy="${vcy}" r="${vr}"/></clipPath>`,
      k.grainDef('m04-grain', c.ink, 0.028),
      k.hatchDef('m04-hatch', c.ink, 0.42, 6),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m04-grain)"/>`,

      // 1) 右侧半抽出黑胶唱片（先绘于底层，沟槽只负责像黑胶）
      `<circle cx="${vcx + 5}" cy="${vcy + 8}" r="${vr}" fill="${c.shadow}" fill-opacity="0.52"/>`,
      `<circle cx="${vcx}" cy="${vcy}" r="${vr}" fill="${c.disc}"/>`,
      `<g clip-path="url(#m04-disc-clip)">`,
      // 窄高光扇区（纯多边形低不透明白光，无渐变标签）
      `<polygon points="${vcx},${vcy} ${vcx + 150},${vcy - 102} ${vcx + 165},${vcy - 64}" fill="#FFFFFF" fill-opacity="0.075"/>`,
      `<polygon points="${vcx},${vcy} ${vcx + 68},${vcy + 158} ${vcx + 114},${vcy + 138}" fill="#FFFFFF" fill-opacity="0.055"/>`,
    ];
    for (let r = 64; r <= vr - 6; r += 6) {
      const strong = r === 94 || r === 124 || r === 146;
      out.push(`<circle cx="${vcx}" cy="${vcy}" r="${r}" fill="none" stroke="${strong ? '#FFFFFF' : c.groove}" stroke-opacity="${strong ? 0.14 : 0.52}" stroke-width="${strong ? 1 : 0.85}"/>`);
    }
    out.push(
      // 唱片盘心贴纸与真中孔（露出右侧盘心印刷与中孔）
      `<circle cx="${vcx}" cy="${vcy}" r="54" fill="${c.accent}"/>`,
      `<circle cx="${vcx}" cy="${vcy}" r="45" fill="none" stroke="${c.paper}" stroke-opacity="0.65" stroke-width="1"/>`,
      k.text('SIDE A', vcx + 22, vcy - 16, {size: 11, weight: 800, fill: c.paper, anchor: 'middle', mono: true}),
      k.text(isDaily ? '24 H' : `${m.days} D`, vcx + 25, vcy + 4, {size: 12, weight: 800, fill: c.gold, anchor: 'middle', mono: true}),
      k.text('33 RPM', vcx + 22, vcy + 24, {size: 10, weight: 700, fill: c.paper, opacity: 0.9, anchor: 'middle', mono: true}),
      `<circle cx="${vcx}" cy="${vcy}" r="7.5" fill="${c.backdrop}" stroke="${c.disc}" stroke-width="1.5"/>`,
      `</g>`,
      // 封套右缘投在黑胶唱片上的实景遮挡投影
      `<rect x="${sx + sw}" y="${sy + 8}" width="11" height="${sh - 12}" fill="#000000" fill-opacity="0.28"/>`,

      // 2) 左侧 1:1 方形黑胶封套（叠压在唱片左侧三分之一之上）
      `<rect x="${sx + 4}" y="${sy + 8}" width="${sw}" height="${sh}" fill="${c.shadow}" fill-opacity="0.48"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="${c.band}"/>`,
      `<rect x="${sx}" y="${sy}" width="24" height="${sh}" fill="${c.spine}"/>`,
      `<line x1="${sx + 24}" y1="${sy}" x2="${sx + 24}" y2="${sy + sh}" stroke="#FFFFFF" stroke-opacity="0.14" stroke-width="1"/>`,
      // 封套侧边竖排日期（书脊感）
      `<g transform="translate(${sx + 15},${sy + sh / 2}) rotate(-90)">`,
      k.text(spineDate, 0, 4, {size: 11.5, weight: 700, fill: c.band_ink, opacity: 0.78, anchor: 'middle', mono: true}),
      `</g>`,
    );

    // 封套正面排版：极简唱片封面设计（无混乱色弧，只留清晰标题、工时主数与倾斜主打贴签）
    const fx = sx + 40, fr = sx + sw - 18, fw = fr - fx;
    out.push(
      k.text('COVEY RECORDS', fx, sy + 36, {size: 13, weight: 800, fill: c.gold, mono: true, track: 1.4}),
      k.text(isDaily ? 'LP · 08 TRACKS' : `LP · 0${items.length} TRACKS`, fr, sy + 36, {size: 12, weight: 700, fill: c.band_ink, opacity: 0.72, anchor: 'end', mono: true}),
      `<line x1="${fx}" y1="${sy + 48}" x2="${fr}" y2="${sy + 48}" stroke="${c.band_ink}" stroke-opacity="0.28" stroke-width="1.2"/>`,
      k.text(hero ? hero.label : (isDaily ? '当日累计收录' : `近 ${m.days} 天收录`), fx, sy + 80, {size: 15, weight: 700, fill: c.band_ink, opacity: 0.8, width: fw}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', fx - 2, sy + 156, {
        size: 72, unitSize: 24, weight: 900, unitWeight: 700, fill: c.band_ink, width: fw, track: -2.5, dx: 8,
      }),
      k.text(hero ? (hero.sub || k.headline(view)) : k.headline(view), fx, sy + 194, {size: 18, weight: 700, fill: c.gold, width: fw}),
    );

    // 倾斜主打曲 / 破纪录实体贴签（贴在封套下半角；破纪录时明确写出具体破哪一项与对应值，绝不张冠李戴）
    const recMap = {
      hours: r => `累计工时 · ${k.one(r.value)} h`,
      created: r => `新开轮次 · ${k.comma(r.value)} 轮`,
      done: r => `做完轮次 · ${k.comma(r.value)} 轮`,
      topics: r => `活跃话题 · ${k.comma(r.value)} 个`,
      peak: r => `最高并行 · ${Math.round(Number(r.value || 0))} 个 AI`,
    };
    const recLine = (!hero || hero.key !== 'records') && recs && recs[0] && recMap[recs[0].key]
      ? recMap[recs[0].key](recs[0])
      : '';
    const hypeTop = recLine
      ? (recs.length > 1 ? `破纪录限定 · 共 ${recs.length} 项` : '破纪录限定')
      : '主打曲目';
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const hypeMain = recLine
      || (pkItem.value > 0
        ? `${isDaily || isSeg ? pkItem.spanLabel : pkItem.label} · ${fmtVal(pkItem.value)} ${ser.unit}`
        : `共 ${k.one(m.hours)} 小时`);
    out.push(
      `<g transform="translate(${fx + 96},${sy + 242}) rotate(-3)">`,
      `<rect x="-96" y="-22" width="192" height="46" rx="3" fill="${c.accent}"/>`,
      k.text(hypeTop, -84, -4, {size: 11.5, weight: 800, fill: c.gold, width: 168}),
      k.text(hypeMain, -84, 15, {size: 14.5, weight: 800, fill: c.paper, width: 168, num: true}),
      `</g>`,
      // 封套底栏发行人与私章（匿名态绝不印人名）
      `<line x1="${fx}" y1="${sy + 286}" x2="${fr}" y2="${sy + 286}" stroke="${c.band_ink}" stroke-opacity="0.24" stroke-width="1"/>`,
      k.seal(view.owner, fx, sy + 296, 28, c.band_ink),
      k.text(!hidden && view.owner.name ? view.owner.name : '匿名发行', fx + 36, sy + 316, {size: 16.5, weight: 700, fill: c.band_ink, width: 140}),
      k.text(cutTxt || (isDaily ? '已收版' : `共 ${m.days} 天`), fr, sy + 316, {size: 12.5, weight: 700, fill: c.band_ink, opacity: 0.78, anchor: 'end', width: 105}),
    );

    // 3) 下半区完整曲目表内页纸（逐项列全 7 天或 8 段，工时右对齐排齐）
    const lx = 28, ly = 392, lw = 544, lh = 398;
    const innerL = lx + 26, innerR = lx + lw - 26;
    out.push(
      `<rect x="${lx + 4}" y="${ly + 6}" width="${lw}" height="${lh}" fill="${c.shadow}" fill-opacity="0.4"/>`,
      `<rect x="${lx}" y="${ly}" width="${lw}" height="${lh}" fill="${c.paper}" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<rect x="${lx}" y="${ly}" width="${lw}" height="${lh}" fill="url(#m04-grain)"/>`,
      k.text('曲目表  ·  TRACKLIST', innerL, ly + 34, {size: 16.5, weight: 800, fill: c.ink, track: 1}),
      k.text(
        ser.metric !== 'hours'
          ? ser.title
          : (isDaily ? '0–24 点全覆盖 8 段' : (bKind === 'weekly' ? '按周累计工时' : (bKind === 'segment' ? '分段累计工时' : `近 ${m.days} 天逐日工时`))),
        innerR, ly + 34, {size: 14, weight: 700, fill: c.muted, anchor: 'end'},
      ),
      `<line x1="${innerL}" y1="${ly + 48}" x2="${innerR}" y2="${ly + 48}" stroke="${c.ink}" stroke-width="2"/>`,
    );

    const rowH = items.length >= 8 ? 35 : 40;
    const startY = ly + 78;
    const barX = innerL + 168, barMaxW = 174;
    items.forEach((it, idx) => {
      const ry = startY + idx * rowH;
      const hi = idx === pk && it.value > 0;
      const trackNo = k.pad2(idx + 1);
      const trackTitle = isDaily || isSeg
        ? `${it.spanLabel}${it.isPartial ? '*' : ''}`
        : `${it.isPartial ? `${it.label}*` : it.label}  ${it.date}`;
      if (hi) {
        out.push(`<rect x="${innerL - 8}" y="${ry - 21}" width="${innerR - innerL + 16}" height="${rowH - 4}" rx="3" fill="${c.accent}" fill-opacity="0.1"/>`);
      }
      if (idx > 0) {
        out.push(`<line x1="${innerL}" y1="${ry - 23}" x2="${innerR}" y2="${ry - 23}" stroke="${c.rule}" stroke-width="0.9"/>`);
      }
      out.push(
        k.text(trackNo, innerL, ry, {size: 13.5, weight: 800, fill: hi ? c.accent : c.muted, mono: true}),
        k.text(trackTitle, innerL + 30, ry, {size: 15, weight: hi ? 800 : 600, fill: hi ? c.accent : c.ink, width: 132, mono: isDaily || isSeg}),
      );
      // 比例音轨条（真实零基线比例，未完结斜纹、未到虚线）
      if (it.isFuture) {
        out.push(`<rect x="${barX}" y="${ry - 10}" width="44" height="10" fill="url(#m04-hatch)" stroke="${c.muted}" stroke-opacity="0.5" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bw = Math.max(6, (it.value / maxV) * barMaxW);
        if (it.isPartial) {
          out.push(`<rect x="${barX}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="url(#m04-hatch)" stroke="${c.ink}" stroke-width="1.3"/>`);
        } else {
          out.push(`<rect x="${barX}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="${hi ? c.accent : c.ink}" fill-opacity="${hi ? 1 : 0.72}"/>`);
        }
      } else {
        out.push(`<line x1="${barX}" y1="${ry - 5}" x2="${barX + 18}" y2="${ry - 5}" stroke="${c.rule}" stroke-width="1.5"/>`);
      }
      // 主打曲标与右对齐精确读数
      const valStr = it.isFuture ? '未到' : `${fmtVal(it.value)} ${unitWord}`;
      if (hi) {
        out.push(k.badge('主打', innerR - 92, ry - 16, {h: 21, px: 7, size: 11.5, weight: 800, bg: c.accent, fg: c.paper, align: 'right', rx: 2, maxW: 48}).svg);
      }
      out.push(k.text(valStr, innerR, ry, {size: 15.5, weight: hi ? 800 : 700, fill: it.isFuture ? c.muted : (hi ? c.accent : c.ink), anchor: 'end', width: 90, num: true}));
    });

    // 曲目表底部唱片注记（自然接入 v2.2 活跃话题 / 周对比 / 派活，缺省退回 v2.1）
    const footY = ly + lh - 20;
    const roundNote = m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    let linerNote = '';
    if (topicsActive > 0) {
      linerNote = `收录 ${k.comma(topicsActive)} 个活跃话题 · ${roundNote}`;
    } else if (wowH) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      linerNote = pctStr === '0%'
        ? `与${prevLbl}持平 · ${roundNote}`
        : `较${prevLbl}${ch > 0 ? '多' : '少'}跑 ${pctStr} · ${roundNote}`;
    } else if (deleg) {
      linerNote = `负责人派活占工时 ${k.pct(deleg.lead_share)} · ${roundNote}`;
    } else {
      linerNote = `${roundNote} · 折合 ${k.one(m.workdays)} 个工作日`;
    }
    out.push(
      `<line x1="${innerL}" y1="${footY - 24}" x2="${innerR}" y2="${footY - 24}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(linerNote, innerL, footY, {size: 14, weight: 700, fill: c.ink, width: 340, num: true}),
      k.text(cutTxt || `TOTAL ${k.one(m.hours)} H`, innerR, footY, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 145, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m04', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
