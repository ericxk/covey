// m02 热敏杠杆小票：精细锯齿热敏纸 + 真实折痕 + 杠杆比（付出→换来）对账明细 + 票尾实测小柱 + 脱敏条形码。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '热敏暖纸', backdrop: '#DCD4C5', shadow: '#B5AA96', paper: '#FCFBF7', ink: '#1B1A18', muted: '#544F46', accent: '#B33522', rule: '#857E71', dot: '#ADA597', band: '#1B1A18', band_ink: '#FCFBF7', fold: '#EAE3D5'},
    {name: '淡绿票纸', backdrop: '#CBD5CE', shadow: '#A5B4AA', paper: '#F6FBF7', ink: '#16251D', muted: '#43574B', accent: '#1B664C', rule: '#758E7F', dot: '#9CB2A5', band: '#16251D', band_ink: '#F6FBF7', fold: '#E2EEE6'},
  ];

  function zigzag(x, y, w, h, teeth, flip) {
    const step = w / teeth;
    const pts = [flip ? `${x},${y}` : `${x},${y + h}`];
    for (let i = 0; i < teeth; i += 1) {
      pts.push(`${(x + i * step + step / 2).toFixed(1)},${flip ? y + h : y}`);
      pts.push(`${(x + (i + 1) * step).toFixed(1)},${flip ? y : y + h}`);
    }
    return pts.join(' ');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 54, pw = 492, lx = 88, rx = 512, span = rx - lx;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);

    // 优先读取 v2.2 杠杆比字段（亲口话数 >= 3 且未隐藏），缺字段时优雅退回 v2.1 可核验小时明细
    const ownerInputs = Number(m.owner_inputs || 0);
    const minsPer = Number(m.minutes_per_input || 0);
    const roundsPer = Number(m.rounds_per_input || 0);
    const hasLeverage = k.has(view, 'leverage') && ownerInputs >= 3 && minsPer > 0;

    const hasNight = k.has(view, 'night_hours') && m.night_hours > 0;
    const dayHours = Math.max(0, Number(m.hours || 0) - (hasNight ? Number(m.night_hours || 0) : 0));

    const levAux = k.coverageNote(view, 'leverage');
    // 构建可核对明细行（绝不重复连跑或轮次行，也避免与底部大数重复同一家族）
    const rows = [];
    if (hasLeverage) {
      rows.push({label: '亲口说的话', value: `${k.comma(ownerInputs)} 句`, accent: true});
      rows.push({label: 'AI 累计干活', value: `${k.one(m.hours)} 小时`});
      if (hasNight) {
        rows.push({label: '其中凌晨 0–7 点', value: `${k.one(m.night_hours)} 小时`});
        rows.push({label: '其中白天 7–24 点', value: `${k.one(dayHours)} 小时`});
      }
      if (m.done > 0 && rows.length < 5) {
        rows.push({label: '累计做完轮次', value: `${k.comma(m.done)} 轮`});
      }
      if (k.has(view, 'peak') && rows.length < 5) {
        rows.push({label: '最多同时运行', value: `${m.peak} 个 AI`});
      }
      if (rows.length < 5 && (view.no_interrupt || k.has(view, 'ask_every'))) {
        rows.push({label: '问题卡间隔', value: view.no_interrupt ? '全程没打扰' : `每 ${k.every(m.ask_every)} 轮问 1 次`});
      }
    } else {
      // v2.1 真实账单：先拆可加总工时，再列完成/并发/打扰
      if (hasNight) {
        rows.push({label: '凌晨 0–7 点工时', value: `${k.one(m.night_hours)} 小时`});
        rows.push({label: '其余 7–24 点工时', value: `${k.one(dayHours)} 小时`});
      } else {
        rows.push({label: isDaily ? '当日累计工时' : `近 ${m.days} 天工时`, value: `${k.one(m.hours)} 小时`});
      }
      if (m.done > 0) {
        const doneVal = k.has(view, 'pass_rate')
          ? `${k.comma(m.done)} 轮（${k.pct(m.pass_rate)}）`
          : `${k.comma(m.done)} 轮`;
        rows.push({label: '做完与跑通', value: doneVal});
      }
      if (k.has(view, 'peak')) {
        rows.push({label: '最多同时运行', value: `${m.peak} 个 AI`});
      }
      if (view.no_interrupt) {
        rows.push({label: '问题卡打扰', value: '全程没打扰'});
      } else if (k.has(view, 'ask_every')) {
        rows.push({label: '问题卡间隔', value: `每 ${k.every(m.ask_every)} 轮问 1 次`});
      }
    }
    const detailRows = rows.slice(0, 5);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m02">`,
      `<defs>${k.grainDef('m02-grain', c.ink, 0.032)}${k.hatchDef('m02-hatch', c.ink, 0.45, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 票身硬投影与精细锯齿热敏纸（48 齿细尖）
      `<rect x="${px + 7}" y="38" width="${pw}" height="748" fill="${c.shadow}" fill-opacity="0.52"/>`,
      `<polygon points="${zigzag(px, 24, pw, 7, 48, false)}" fill="${c.paper}"/>`,
      `<rect x="${px}" y="31" width="${pw}" height="754" fill="${c.paper}"/>`,
      `<rect x="${px}" y="31" width="${pw}" height="754" fill="url(#m02-grain)"/>`,
      `<polygon points="${zigzag(px, 785, pw, 7, 48, true)}" fill="${c.paper}"/>`,
      // 纸身轻微横折痕（一暗一亮细线）
      `<line x1="${px}" y1="454" x2="${px + pw}" y2="454" stroke="${c.fold}" stroke-width="2"/>`,
      `<line x1="${px}" y1="456" x2="${px + pw}" y2="456" stroke="#FFFFFF" stroke-opacity="0.7" stroke-width="1"/>`,
    ];

    // 抬头与周期票头
    out.push(
      k.text(hasLeverage ? 'COVEY 杠杆结算小票' : 'COVEY 个人工作小票', W / 2, 74, {size: 24, weight: 800, fill: c.ink, anchor: 'middle', track: 2}),
      k.badge(view.label, W / 2, 88, {h: 28, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'center', maxW: 360, num: true}).svg,
      `<line x1="${lx}" y1="130" x2="${rx}" y2="130" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`,
    );

    // 持票人与截止时间（绝不与明细重复）
    out.push(k.seal(view.owner, lx, 140, 32, c.ink));
    const holder = hidden ? '匿名持票人' : `持票人：${view.owner.name}`;
    const metaR = cutTxt || (k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : `共 ${m.days} 天`);
    out.push(
      k.text(holder, lx + 42, 162, {size: 17, weight: 700, fill: c.ink, width: 225}),
      k.text(metaR, rx, 162, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 155, mono: !cutTxt}),
      `<line x1="${lx}" y1="184" x2="${rx}" y2="184" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`,
    );

    // 点引线明细账单
    const rowGap = detailRows.length >= 5 ? 36 : 41;
    detailRows.forEach((r, idx) => {
      const ry = 218 + idx * rowGap;
      const valFill = r.accent ? c.accent : c.ink;
      const lw = k.measure(r.label, 16);
      const vw = k.measure(r.value, k.fit(r.value, 17, 215));
      const d1 = lx + Math.min(190, lw) + 10;
      const d2 = rx - Math.min(215, vw) - 10;
      out.push(k.text(r.label, lx, ry, {size: 16, weight: 600, fill: c.ink, width: 192}));
      if (d2 > d1 + 14) {
        out.push(`<line x1="${d1.toFixed(1)}" y1="${ry - 4}" x2="${d2.toFixed(1)}" y2="${ry - 4}" stroke="${c.dot}" stroke-width="1.5" stroke-dasharray="2 5"/>`);
      }
      out.push(k.text(r.value, rx, ry, {size: 17, weight: 800, fill: valFill, anchor: 'end', width: 218, num: true}));
    });

    // 双线收银总计（唯一大数字焦点：v2.2 显每句换来分钟数，v2.1 显累计小时）
    const totTop = 218 + detailRows.length * rowGap + 4;
    out.push(
      `<line x1="${lx}" y1="${totTop}" x2="${rx}" y2="${totTop}" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="${totTop + 4}" x2="${rx}" y2="${totTop + 4}" stroke="${c.ink}" stroke-width="1"/>`,
    );
    const totY = totTop + 62;
    if (hasLeverage) {
      const subParts = [];
      if (roundsPer > 0) subParts.push(`每句约 ${k.one(roundsPer)} 轮`);
      if (levAux) subParts.push(levAux);
      const subNote = subParts.join(' · ') || `亲口 ${k.comma(ownerInputs)} 句带动全期`;
      out.push(
        k.text('每说 1 句换来', lx, totY - 14, {size: 17, weight: 800, fill: c.ink}),
        k.text(subNote, lx, totY + 12, {size: 13.5, fill: c.muted, width: 235}),
        k.numUnit(k.one(minsPer), '分钟', rx, totY + 4, {
          size: 56, unitSize: 22, weight: 900, unitWeight: 700, fill: c.accent, anchor: 'end', width: 210, track: -2, dx: 7,
        }),
      );
    } else {
      const subNote = `折合 ${k.one(m.workdays)} 个工作日（8 小时 / 天）`;
      out.push(
        k.text('总计 AI 工时', lx, totY - 14, {size: 17, weight: 800, fill: c.ink}),
        k.text(subNote, lx, totY + 12, {size: 13.5, fill: c.muted, width: 230}),
        k.numUnit(k.one(m.hours), '小时', rx, totY + 4, {
          size: 56, unitSize: 22, weight: 900, unitWeight: 700, fill: c.ink, anchor: 'end', width: 215, track: -2, dx: 7,
        }),
      );
    }
    const afterTotY = totY + 26;
    out.push(`<line x1="${lx}" y1="${afterTotY}" x2="${rx}" y2="${afterTotY}" stroke="${c.ink}" stroke-width="2.2"/>`);

    // 票尾实测节奏柱（带峰值与完整刻度，日报全覆盖 0–24 点 8 段，周报标星期与未完结斜纹）
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const chY = afterTotY + 28;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const chTitle = isDaily
      ? '0–24 点每 3 小时工时'
      : (bKind === 'weekly' ? '按周累计工时' : (bKind === 'segment' ? '分段累计工时' : `近 ${m.days} 天每日工时`));
    const chPeak = pkItem.value > 0
      ? `峰值 ${isDaily || isSeg ? pkItem.spanLabel : pkItem.label} ${k.one(pkItem.value)} 小时`
      : '本期暂无峰值';
    out.push(
      k.text(chTitle, lx, chY, {size: 13.5, weight: 700, fill: c.ink, width: 180}),
      k.text(chPeak, rx, chY, {size: 13.5, weight: 700, fill: c.accent, anchor: 'end', width: 235, num: true}),
    );

    const barTop = chY + 14, barH = 56, baseY = barTop + barH;
    out.push(`<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.rule}" stroke-width="1.2"/>`);
    const step = span / Math.max(1, items.length);
    const bw = Math.min(40, step * 0.66);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 12}" width="${bw.toFixed(1)}" height="12" fill="url(#m02-hatch)" stroke="${c.rule}" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(6, (it.value / maxV) * barH);
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m02-hatch)" stroke="${c.ink}" stroke-width="1.4"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.accent : c.ink}" fill-opacity="${hi ? 1 : 0.56}"/>`);
        }
      }
      const tick = isDaily ? it.short : (it.isPartial ? `${it.short}*` : it.short);
      out.push(k.text(tick, (bx + bw / 2).toFixed(1), baseY + 18, {size: 12.5, weight: hi ? 800 : 600, fill: hi ? c.accent : c.muted, anchor: 'middle', mono: isDaily}));
    });

    // 可撕存根线 + 脱敏条形码（严修匿名序号泄漏：绝不拼入 owner.seed）
    const tearY = 642;
    out.push(
      `<line x1="${px + 12}" y1="${tearY}" x2="${px + pw - 12}" y2="${tearY}" stroke="${c.rule}" stroke-width="1.5" stroke-dasharray="5 4"/>`,
      `<circle cx="${px}" cy="${tearY}" r="9" fill="${c.backdrop}"/>`,
      `<circle cx="${px + pw}" cy="${tearY}" r="9" fill="${c.backdrop}"/>`,
    );
    const usedFams = hasLeverage ? ['leverage', 'hours'] : ['hours'];
    if (detailRows.some(r => r.label.includes('轮'))) usedFams.push('pass');
    if (detailRows.some(r => r.label.includes('同时'))) usedFams.push('parallel');
    if (detailRows.some(r => r.label.includes('问题卡'))) usedFams.push('ask');
    const quote = k.dedupCopy(view, usedFams).title;
    out.push(k.text(quote, W / 2, 676, {size: 17, weight: 700, fill: c.ink, anchor: 'middle', width: span}));

    const dateCompact = String(view.date_key || '').replace(/-/g, '');
    const pCode = isDaily ? 'DAY' : `${m.days}D`;
    const bcSeed = `COVEY-${dateCompact}-${pCode}-${Math.round(m.hours * 10)}-${m.done}`;
    out.push(k.barcode(bcSeed, lx + 26, 692, span - 52, 46, c.ink));
    const serial = `CV-${dateCompact}-${pCode}-${k.one(m.hours)}H`;
    out.push(k.text(cutTxt ? `${serial} · ${cutTxt}` : serial, W / 2, 760, {size: 13, weight: 600, fill: c.muted, anchor: 'middle', width: span, mono: true, track: 0.8}));
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m02', render, {palettes: PALETTES, heroFamilies: ['leverage'], requires: ['leverage'], series: 'print'});
})(typeof window !== 'undefined' ? window : globalThis);
