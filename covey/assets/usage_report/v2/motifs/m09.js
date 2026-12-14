// m09 老电影票根：四角挖口 + 齿孔下排场次（颜色统一标峰值）+ 缩短且微错位可撕副联（主票写累计、副联只留场次/截止/完成轮次）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖杏酒红', backdrop: '#2A1E1D', shadow: '#17100F', paper: '#F4E8D1', stub: '#EBDAC0', ink: '#4A141A', muted: '#6D4B3B', band: '#7E1D26', band_ink: '#F4E8D1', film: '#211817', filmHi: '#CC3E3C', filmBar: '#F1E5CF', rule: '#BA9F7C'},
    {name: '怀旧米青', backdrop: '#1D292D', shadow: '#10181B', paper: '#F1ECE0', stub: '#E5DEC9', ink: '#173A42', muted: '#465D61', band: '#1D4D58', band_ink: '#F1ECE0', film: '#172124', filmHi: '#D48A36', filmBar: '#EFEAE0', rule: '#A5B2AE'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const tx = 38, ty = 26, tw = 524, th = 768, tearY = 616;
    const ix = tx + 18, iy = ty + 18, iw = tw - 36, ih = th - 36;
    const lx = ix + 24, rx = ix + iw - 24, span = rx - lx;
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

    // v2.2 新看点（负责人派活 / 活跃话题 / 纪录，缺失优雅退回 v2.1）
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const hoursRec = recs ? recs.find(r => r && r.key === 'hours') : null;
    const recMeta = {
      hours: {name: '工时', fmt: v => `${k.one(v)} 小时`},
      created: {name: '新开轮次', fmt: v => `${k.comma(v)} 轮`},
      done: {name: '做完轮次', fmt: v => `${k.comma(v)} 轮`},
      topics: {name: '活跃话题', fmt: v => `${k.comma(v)} 个`},
      peak: {name: '最高并行', fmt: v => `${Math.round(Number(v || 0))} 个 AI`},
    };
    const leadRec = recs && recs[0] && recMeta[recs[0].key] ? {meta: recMeta[recs[0].key], rec: recs[0]} : null;
    const topKicker = hero
      ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label)
      : (hoursRec
        ? '特映场 · 累计工时刷新纪录'
        : (isDaily ? '全天加映 · 累计时长' : `近 ${m.days} 天连映 · 累计时长`));
    const heroQuote = hero
      ? (hero.sub || `“${k.headline(view)}”`)
      : (!hoursRec && leadRec
        ? `刷新${leadRec.meta.name}纪录：${leadRec.meta.fmt(leadRec.rec.value)}${recs.length > 1 ? `（共 ${recs.length} 项）` : ''}`
        : `“${k.headline(view)}”`);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m09">`,
      `<defs>${k.grainDef('m09-grain', c.ink, 0.03)}${k.hatchDef('m09-hatch', c.filmBar, 0.52, 6)}${k.hatchDef('m09-hatch-hi', c.filmHi, 0.68, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,

      // 主票本体（y: 26..616）
      `<rect x="${tx + 5}" y="${ty + 7}" width="${tw}" height="${tearY - ty}" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<rect x="${tx}" y="${ty}" width="${tw}" height="${tearY - ty}" fill="${c.paper}"/>`,
      `<rect x="${tx}" y="${ty}" width="${tw}" height="${tearY - ty}" fill="url(#m09-grain)"/>`,
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${tearY - iy}" fill="none" stroke="${c.band}" stroke-width="2.5"/>`,

      // 顶栏
      k.text('COVEY 映演票', lx, iy + 40, {size: 24, weight: 800, fill: c.band, family: k.SERIF, track: 2}),
      k.badge(view.label, rx, iy + 18, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 230, num: true}).svg,
      `<line x1="${lx}" y1="${iy + 58}" x2="${rx}" y2="${iy + 58}" stroke="${c.band}" stroke-width="2"/>`,

      // 主票大数：仅在工时本身破纪录时上方标工时新高，非工时破纪录在下方明写具体项
      k.text(topKicker, W / 2, iy + 94, {size: 15, weight: 700, fill: c.muted, anchor: 'middle', width: span, track: 1}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', W / 2, iy + 182, {
        size: 88, unitSize: 28, weight: 900, unitWeight: 700, fill: c.band, anchor: 'middle', width: span, track: -2.5, dx: 10,
      }),
      k.text(heroQuote, W / 2, iy + 222, {size: 21, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'middle', width: span}),
    ];

    // 35mm 胶片场次条（齿孔下逐格排 7 天或 8 场，颜色永远统一标峰值！）
    const fx = lx, fy = iy + 244, fw = span, fh = 128;
    out.push(
      `<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="${c.film}"/>`,
    );
    for (let i = 0; i < 20; i += 1) {
      const sx = fx + 8 + i * 21.8;
      if (sx + 11 <= fx + fw - 4) {
        out.push(`<rect x="${sx.toFixed(1)}" y="${fy + 6}" width="11" height="7" rx="1.5" fill="${c.filmBar}" fill-opacity="0.72"/>`);
        out.push(`<rect x="${sx.toFixed(1)}" y="${fy + fh - 13}" width="11" height="7" rx="1.5" fill="${c.filmBar}" fill-opacity="0.72"/>`);
      }
    }
    const innerPad = 10, step = (fw - innerPad * 2) / Math.max(1, items.length);
    const bw = Math.min(44, step * 0.68);
    const plotBottom = fy + fh - 20, plotMaxH = 46;
    items.forEach((it, idx) => {
      const bx = fx + innerPad + idx * step + (step - bw) / 2;
      const cx = bx + bw / 2;
      const hi = idx === pk && it.value > 0;
      // 齿孔正下方印场次片号 01..08
      out.push(k.text(k.pad2(idx + 1), cx.toFixed(1), fy + 28, {size: 11.5, weight: 800, fill: hi ? c.filmHi : c.filmBar, opacity: hi ? 1 : 0.62, anchor: 'middle', mono: true}));
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${plotBottom - 14}" width="${bw.toFixed(1)}" height="14" fill="url(#m09-hatch)" stroke="${c.filmBar}" stroke-opacity="0.45" stroke-width="0.9"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(8, (it.value / maxV) * plotMaxH);
        const by = plotBottom - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#${hi ? 'm09-hatch-hi' : 'm09-hatch'})" stroke="${hi ? c.filmHi : c.filmBar}" stroke-width="1.5"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.filmHi : c.filmBar}"/>`);
        }
        if (hi) {
          out.push(k.text(`${fmtVal(it.value)} ${ser.unit}`, Math.max(fx + 28, Math.min(fx + fw - 28, cx)).toFixed(1), Math.max(fy + 48, by - 7).toFixed(1), {size: 12, weight: 800, fill: c.filmHi, anchor: 'middle', mono: true}));
        }
      }
      const bKind = items[0] && items[0].kind;
      const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, cx.toFixed(1), fy + fh + 20, {size: isDaily || isSeg ? 12 : 14, weight: hi ? 800 : 700, fill: hi ? c.band : c.muted, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 6)}));
    });

    // 主票演职双栏注记（替代千篇一律三栏）
    const crY = iy + 414;
    const rightMeta = deleg && (!hero || hero.key !== 'delegation')
      ? {k: '负责人排片', v: `占工时 ${k.pct(deleg.lead_share)}`, sub: deleg.leads > 0 ? `${deleg.leads} 位负责人 · ${k.comma(deleg.dispatches)} 次` : `共派活 ${k.comma(deleg.dispatches)} 次`}
      : topicsActive > 0
        ? {k: '同映话题', v: `${k.comma(topicsActive)} 个`, sub: `折合 ${k.one(m.workdays)} 个工作日`}
        : k.has(view, 'peak')
          ? {k: '最高同场', v: `${m.peak} 个 AI`, sub: m.peak_at || '并行高峰'}
          : {k: '折合工作日', v: `${k.one(m.workdays)} 天`, sub: '按 8 小时 / 天折算'};
    const peakTitle = pkItem.isPartial ? '最忙场次（斜纹彩柱在跑）' : '最忙场次（彩柱标峰）';
    out.push(
      `<line x1="${lx}" y1="${crY}" x2="${rx}" y2="${crY}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${W / 2}" y1="${crY + 14}" x2="${W / 2}" y2="${crY + 92}" stroke="${c.rule}" stroke-width="1.3"/>`,
      k.text(peakTitle, lx, crY + 30, {size: 13.5, weight: 700, fill: c.muted, width: span / 2 - 14}),
      k.text(isDaily || (items[0] && (items[0].kind === 'weekly' || items[0].kind === 'segment')) ? `${pkItem.spanLabel} · ${fmtVal(pkItem.value)} ${ser.unit}` : `${pkItem.label} · ${fmtVal(pkItem.value)} ${unitWord}`, lx, crY + 66, {size: 22, weight: 800, fill: c.band, width: span / 2 - 14, num: true}),
      k.text(m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : (m.done > 0 ? `累计完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`), lx, crY + 90, {size: 13.5, weight: 600, fill: c.muted, width: span / 2 - 14}),

      k.text(rightMeta.k, W / 2 + 16, crY + 30, {size: 13.5, weight: 700, fill: c.muted, width: span / 2 - 16}),
      k.text(rightMeta.v, W / 2 + 16, crY + 66, {size: 22, weight: 800, fill: c.ink, width: span / 2 - 16, num: true}),
      k.text(rightMeta.sub, W / 2 + 16, crY + 90, {size: 13.5, weight: 600, fill: c.muted, width: span / 2 - 16}),
    );

    // 缩短后的撕下副联（沿切口轻微向右错位 3px；单日或 1 天周报只印单日，绝不印重复区间）
    const stubH = ty + th - tearY;
    const isSingleDay = isDaily || view.since === view.until;
    const stubDate = isSingleDay ? String(view.until || view.date_key || '') : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    const sessionTxt = isDaily ? `场次 ${pkItem.spanLabel}` : (isSingleDay ? `场次 ${k.shortDate(view.until)}` : `场次 ${stubDate}`);
    out.push(
      `<g transform="translate(3,0)">`,
      `<rect x="${tx + 5}" y="${tearY + 5}" width="${tw}" height="${stubH}" fill="${c.shadow}" fill-opacity="0.52"/>`,
      `<rect x="${tx}" y="${tearY}" width="${tw}" height="${stubH}" fill="${c.stub}"/>`,
      `<rect x="${tx}" y="${tearY}" width="${tw}" height="${stubH}" fill="url(#m09-grain)"/>`,
      `<rect x="${ix}" y="${tearY}" width="${iw}" height="${iy + ih - tearY}" fill="none" stroke="${c.band}" stroke-width="2.5"/>`,
      // 副联精简存根内容（零大片留白）
      k.text('副联存根  ·  ADMIT ONE', lx, tearY + 34, {size: 13, weight: 800, fill: c.band, mono: true}),
      k.text(cutTxt || `${stubDate} 收版`, rx, tearY + 34, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 205, mono: !cutTxt}),
      k.text(m.done > 0 ? '完成轮次' : '新开轮次', lx, tearY + 68, {size: 13.5, weight: 700, fill: c.muted}),
      k.numUnit(k.comma(m.done > 0 ? m.done : m.created), '轮', lx - 1, tearY + 114, {
        size: 42, unitSize: 18, weight: 900, unitWeight: 700, fill: c.ink, width: 220, track: -1.5, dx: 6,
      }),
      k.seal(view.owner, rx - 36, tearY + 60, 36, c.band),
      k.text(!hidden && view.owner.name ? `领衔 · ${view.owner.name}` : '匿名映演存根', rx - 46, tearY + 84, {size: 18, weight: 800, fill: c.ink, anchor: 'end', width: 195}),
      k.text(sessionTxt, rx - 46, tearY + 110, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 195, mono: !isDaily}),
      `</g>`,

      // 切口虚线与四角 + 中腰真实裁切圆缺口
      `<line x1="${ix}" y1="${tearY}" x2="${ix + iw}" y2="${tearY}" stroke="${c.band}" stroke-width="2" stroke-dasharray="6 5"/>`,
      `<circle cx="${tx}" cy="${ty}" r="15" fill="${c.backdrop}"/>`,
      `<circle cx="${tx + tw}" cy="${ty}" r="15" fill="${c.backdrop}"/>`,
      `<circle cx="${tx + 3}" cy="${ty + th}" r="15" fill="${c.backdrop}"/>`,
      `<circle cx="${tx + tw + 3}" cy="${ty + th}" r="15" fill="${c.backdrop}"/>`,
      `<circle cx="${tx}" cy="${tearY}" r="15" fill="${c.backdrop}"/>`,
      `<circle cx="${tx + tw + 2}" cy="${tearY}" r="15" fill="${c.backdrop}"/>`,
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m09', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
