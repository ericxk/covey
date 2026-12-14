// m24 护照盖章页（主战场）：摊开双页护照 + 中缝装订线 + 主战场出入境印章群（隐藏姓名强制换代号、永不印话题号）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '勃艮第红护照', cover: '#5D1E26', trim: '#C8A35B', paper: '#FBF7EE', pageShade: '#EFE7D6', ink: '#1E1B18', muted: '#595046', band: '#A82920', band_ink: '#FBF7EE', stamp2: '#1F4B85', stamp3: '#1D5E47', stamp4: '#6B4226', rule: '#D4C9B4', spine: '#C4B79E'},
    {name: '深靛蓝护照', cover: '#1A2D4A', trim: '#C9A962', paper: '#F8F7F2', pageShade: '#E9ECF0', ink: '#17202E', muted: '#4B586B', band: '#B53324', band_ink: '#F8F7F2', stamp2: '#1B4980', stamp3: '#1B5E4A', stamp4: '#634A2B', rule: '#C8D1DC', spine: '#B6C1CE'},
  ];

  // 多种真实出入境印章绘制（圆章、圆角方章、椭圆章、八角章），绝不仿造真实证件号
  function drawStamp(k, spec, c) {
    const {cx, cy, rot, shape, color, top, main, sub, scale, dashed} = spec;
    const sc = scale || 1;
    const dash = dashed ? ' stroke-dasharray="6 4"' : '';
    const out = [`<g transform="translate(${cx},${cy}) rotate(${rot})" opacity="0.9">`];
    if (shape === 'round') {
      const r = Math.round(62 * sc);
      out.push(
        `<circle cx="0" cy="0" r="${r}" fill="none" stroke="${color}" stroke-width="3"${dash}/>`,
        `<circle cx="0" cy="0" r="${r - 7}" fill="none" stroke="${color}" stroke-width="1.2"${dash}/>`,
        `<line x1="${-r + 12}" y1="-16" x2="${r - 12}" y2="-16" stroke="${color}" stroke-width="1.2"/>`,
        `<line x1="${-r + 12}" y1="18" x2="${r - 12}" y2="18" stroke="${color}" stroke-width="1.2"/>`,
      );
    } else if (shape === 'rect') {
      const hw = Math.round(78 * sc), hh = Math.round(52 * sc);
      out.push(
        `<rect x="${-hw}" y="${-hh}" width="${hw * 2}" height="${hh * 2}" rx="10" fill="none" stroke="${color}" stroke-width="3"${dash}/>`,
        `<rect x="${-hw + 6}" y="${-hh + 6}" width="${hw * 2 - 12}" height="${hh * 2 - 12}" rx="6" fill="none" stroke="${color}" stroke-width="1.2"${dash}/>`,
        `<line x1="${-hw + 12}" y1="-15" x2="${hw - 12}" y2="-15" stroke="${color}" stroke-width="1.1"/>`,
        `<line x1="${-hw + 12}" y1="18" x2="${hw - 12}" y2="18" stroke="${color}" stroke-width="1.1"/>`,
      );
    } else if (shape === 'oval') {
      const rx = Math.round(80 * sc), ry = Math.round(52 * sc);
      out.push(
        `<ellipse cx="0" cy="0" rx="${rx}" ry="${ry}" fill="none" stroke="${color}" stroke-width="3"${dash}/>`,
        `<ellipse cx="0" cy="0" rx="${rx - 7}" ry="${ry - 6}" fill="none" stroke="${color}" stroke-width="1.2"${dash}/>`,
        `<line x1="${-rx + 18}" y1="-14" x2="${rx - 18}" y2="-14" stroke="${color}" stroke-width="1.1"/>`,
        `<line x1="${-rx + 18}" y1="18" x2="${rx - 18}" y2="18" stroke="${color}" stroke-width="1.1"/>`,
      );
    } else {
      const hw = Math.round(74 * sc), hh = Math.round(52 * sc), cut = 14;
      const pts = `${-hw + cut},${-hh} ${hw - cut},${-hh} ${hw},${-hh + cut} ${hw},${hh - cut} ${hw - cut},${hh} ${-hw + cut},${hh} ${-hw},${hh - cut} ${-hw},${-hh + cut}`;
      out.push(
        `<polygon points="${pts}" fill="none" stroke="${color}" stroke-width="3"${dash}/>`,
        `<line x1="${-hw + 14}" y1="-15" x2="${hw - 14}" y2="-15" stroke="${color}" stroke-width="1.1"/>`,
        `<line x1="${-hw + 14}" y1="18" x2="${hw - 14}" y2="18" stroke="${color}" stroke-width="1.1"/>`,
      );
    }
    const maxW = Math.round((shape === 'round' ? 104 : 134) * sc);
    out.push(
      k.text(top, 0, -24, {size: 13 * sc, weight: 800, fill: color, anchor: 'middle', width: maxW - 10}),
      k.text(main, 0, 9, {size: (main.length > 8 ? 19 : 23) * sc, weight: 900, fill: color, anchor: 'middle', width: maxW, num: true}),
      k.text(sub, 0, 35, {size: 13 * sc, weight: 700, fill: color, anchor: 'middle', width: maxW - 10, mono: /^[0-9.\-:– ]+$/.test(sub)}),
      '</g>',
    );
    return out.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const bf = k.battlefieldRows(view); // 已在 kit 内强制完成隐藏姓名换代号与剔除话题号

    const px = 22, py = 24, pw = W - 44, ph = H - 48;
    const ix = px + 14, iy = py + 14, iw = pw - 28, ih = ph - 28;
    const lx = ix + 24, rx = ix + iw - 24, span = rx - lx;
    const midX = W / 2;

    // 准备主结论和印章列表
    let headLine = '';
    let subLine = '';
    let footLeft = '';
    const stamps = [];

    if (bf && bf.rows.length) {
      const r0 = bf.rows[0], r1 = bf.rows[1];
      const top2Share = r0.share + (r1 ? r1.share : 0);
      const totalCount = bf.count;
      const singleOnly = bf.rows.length === 1 && (!totalCount || totalCount === 1);
      if (singleOnly) {
        headLine = hidden ? `全情投入 1 个${bf.unit}` : `主战场 · ${r0.name}`;
        subLine = `本期 ${k.pct(r0.share)} 工时集中投入 · 共 ${k.one(m.hours)} 小时`;
      } else {
        headLine = hidden
          ? `头号战场占 ${k.pct(r0.share)}`
          : `主战场 ${r0.name}，占 ${k.pct(r0.share)}`;
        subLine = r1
          ? (totalCount
            ? `前两个${bf.unit}合计占 ${k.pct(top2Share)} · 共涉足 ${totalCount} 个${bf.unit}`
            : `前两个${bf.unit}合计占 ${k.pct(top2Share)} · 累计 ${k.one(m.hours)} 小时`)
          : (totalCount
            ? `本期共涉足 ${totalCount} 个${bf.unit} · 累计 ${k.one(m.hours)} 小时`
            : `本期累计 ${k.one(m.hours)} 小时`);
      }
      footLeft = bf.hardest
        ? `最硬骨头：跨 ${bf.hardest.days} 天 · ${k.comma(bf.hardest.rounds)} 轮 · ${k.one(bf.hardest.hours)} 小时`
        : `本期累计 ${k.one(m.hours)} 小时 · 完成 ${k.comma(m.done)} 轮`;

      const slots = [
        {cx: 174, cy: 356, rot: -7, shape: 'round', color: c.band, scale: 1.15},
        {cx: 424, cy: 364, rot: 6, shape: 'rect', color: c.stamp2, scale: 1.0},
        {cx: 178, cy: 544, rot: 5, shape: 'oval', color: c.stamp3, scale: 0.94},
        {cx: 422, cy: 548, rot: -6, shape: 'oct', color: c.stamp4, scale: 0.92},
      ];
      bf.rows.slice(0, 4).forEach((row, idx) => {
        const s = slots[idx];
        stamps.push({
          ...s,
          top: idx === 0 ? `主战场 · ${k.pct(row.share)}` : `${bf.unit}入境 · ${k.pct(row.share)}`,
          main: row.name,
          sub: isDaily ? k.shortDate(view.until) : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`,
          dashed: false,
        });
      });
    } else if (!isDaily) {
      // v2.1 周报/长周期退路：按活跃日盖入境章；超 7 天时精选最忙日 + 最近活跃日共 7 枚并如实标清总数
      const allDays = (view.series.days || []).filter(d => Number(d.hours || 0) > 0);
      const pkAll = allDays.reduce((b, d, i) => (d.hours > (allDays[b] ? allDays[b].hours : -1) ? i : b), 0);
      const pkDay = allDays[pkAll] || {weekday: '本期', date: view.until, hours: m.hours};
      const shownDays = allDays.length <= 7
        ? allDays
        : (() => {
            const tail = allDays.slice(-7);
            if (tail.includes(pkDay)) return tail;
            return [pkDay, ...allDays.slice(-6)].sort((a, b) => String(a.date || '').localeCompare(String(b.date || '')));
          })();
      headLine = allDays.length > 7
        ? `近 ${m.days} 天 ${allDays.length} 天有活 · 精选 7 枚足迹章`
        : `近 ${m.days} 天留下 ${allDays.length} 枚足迹章`;
      const pkName = allDays.length > 7 ? k.shortDate(pkDay.date) : pkDay.weekday;
      subLine = k.spaced(`${pkName}最忙 ${k.one(pkDay.hours)} 小时 · 全期累计 ${k.one(m.hours)} 小时`);
      footLeft = k.has(view, 'streak')
        ? `连续打卡第 ${m.streak} 天 · 共做完 ${k.comma(m.done)} 轮`
        : `全期做完 ${k.comma(m.done)} 轮 · 折合 ${k.one(m.workdays)} 工作日`;

      const weekSlots = [
        {cx: 158, cy: 294, rot: -6, shape: 'rect'},
        {cx: 432, cy: 316, rot: 6, shape: 'oval'},
        {cx: 172, cy: 400, rot: 5, shape: 'round'},
        {cx: 422, cy: 454, rot: -6, shape: 'oct'},
        {cx: 156, cy: 506, rot: -5, shape: 'oval'},
        {cx: 434, cy: 586, rot: 7, shape: 'rect'},
        {cx: 172, cy: 608, rot: 4, shape: 'oct'},
      ];
      const colors = [c.stamp2, c.stamp3, c.stamp4, c.stamp2, c.stamp3, c.stamp4, c.stamp2];
      const peakLabel = k.isMondayWeek(view) ? '本周最忙日' : '全期最忙日';
      shownDays.forEach((d, idx) => {
        const isPeak = d === pkDay;
        const isLastPartial = Boolean(view.partial && d.date === view.until);
        const slot = weekSlots[idx];
        stamps.push({
          ...slot,
          scale: isPeak ? 0.86 : 0.72,
          color: isPeak ? c.band : colors[idx % colors.length],
          top: isPeak ? peakLabel : (isLastPartial ? `截至 ${view.cutoff}` : '已打卡'),
          main: `${d.weekday} · ${k.one(d.hours)} h`,
          sub: k.shortDate(d.date),
          dashed: isLastPartial,
        });
      });
    } else {
      // v2.1 日报退路：盖首班入境、最忙峰时、末班离境与累计工时 4 枚章
      const sp = k.activeSpan(view);
      const pk = k.peakInfo(view);
      headLine = `当日累计 ${k.one(m.hours)} 小时 · 4 枚行程章`;
      subLine = `活跃跨度 ${sp.from}–${sp.to} · 最忙在 ${pk.spanLabel}（${k.one(pk.hours)} 小时）`;
      footLeft = `当日完成 ${k.comma(m.done)} 轮 · 折合 ${k.one(m.workdays)} 个工作日`;
      stamps.push(
        {cx: 174, cy: 356, rot: -7, shape: 'rect', scale: 1.0, color: c.stamp2, top: '首个活跃时段', main: sp.from, sub: k.shortDate(view.until), dashed: false},
        {cx: 424, cy: 362, rot: 7, shape: 'round', scale: 1.12, color: c.band, top: '当日最忙钟点', main: `${k.one(pk.hours)} 小时`, sub: pk.spanLabel, dashed: false},
        {cx: 178, cy: 544, rot: 5, shape: 'oval', scale: 0.96, color: c.stamp3, top: view.partial ? `截至 ${view.cutoff}` : '末个活跃时段', main: sp.to, sub: view.partial ? '进行中' : '当日收版', dashed: Boolean(view.partial)},
        {cx: 422, cy: 548, rot: -6, shape: 'oct', scale: 0.98, color: c.stamp4, top: '当日完工交付', main: `${k.comma(m.done)} 轮`, sub: k.has(view, 'pass_rate') ? `占比 ${k.pct(m.pass_rate)}` : `${k.one(m.hours)} h`, dashed: false},
      );
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m24">`,
      `<defs>`,
      `<pattern id="m24-guilloche" width="36" height="36" patternUnits="userSpaceOnUse">`
        + `<circle cx="18" cy="18" r="14" fill="none" stroke="${c.stamp2}" stroke-opacity="0.06" stroke-width="0.8"/>`
        + `<circle cx="18" cy="18" r="7" fill="none" stroke="${c.band}" stroke-opacity="0.05" stroke-width="0.7"/>`
        + `</pattern>`,
      k.grainDef('m24-grain', c.ink, 0.025),
      `</defs>`,
      // 护照皮质封面底与金色压边线
      `<rect width="${W}" height="${H}" fill="${c.cover}"/>`,
      `<rect x="10" y="10" width="${W - 20}" height="${H - 20}" rx="12" fill="none" stroke="${c.trim}" stroke-opacity="0.55" stroke-width="1.5"/>`,
      // 摊开双内页（左页 + 右页）
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${ih}" rx="6" fill="${c.paper}" stroke="${c.spine}" stroke-width="1.5"/>`,
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${ih}" rx="6" fill="url(#m24-guilloche)"/>`,
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${ih}" rx="6" fill="url(#m24-grain)"/>`,
      // 中缝立体装订阴影与 4 针棉线装订点
      `<rect x="${midX - 10}" y="${iy}" width="20" height="${ih}" fill="${c.pageShade}" fill-opacity="0.65"/>`,
      `<line x1="${midX}" y1="${iy}" x2="${midX}" y2="${iy + ih}" stroke="${c.spine}" stroke-width="1.5"/>`,
      `<line x1="${midX}" y1="120" x2="${midX}" y2="146" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/>`,
      `<line x1="${midX}" y1="310" x2="${midX}" y2="336" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/>`,
      `<line x1="${midX}" y1="500" x2="${midX}" y2="526" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/>`,
      `<line x1="${midX}" y1="680" x2="${midX}" y2="706" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/>`,
    ];

    // 签证页页眉（不仿造任何真实护照号码）
    out.push(
      k.text('签证记录  ·  VISAS', lx, iy + 36, {size: 14, weight: 800, fill: c.muted, track: 1.5}),
      k.text(view.label, rx, iy + 36, {size: 14, weight: 800, fill: c.band, anchor: 'end', width: 225, num: true}),
      `<line x1="${lx}" y1="${iy + 50}" x2="${rx}" y2="${iy + 50}" stroke="${c.rule}" stroke-width="1.5"/>`,
      // 主结论区（放在印章区上方，确保印章绝不压主字）
      k.text(headLine, W / 2, iy + 104, {size: 32, weight: 900, fill: c.ink, family: k.SERIF, anchor: 'middle', width: span}),
      k.text(subLine, W / 2, iy + 138, {size: 16, weight: 600, fill: c.muted, anchor: 'middle', width: span}),
      `<line x1="${lx}" y1="${iy + 158}" x2="${rx}" y2="${iy + 158}" stroke="${c.rule}" stroke-width="1.2" stroke-dasharray="4 4"/>`,
    );

    // 印章群落位双页安全区（y: 230..648）
    stamps.forEach(s => out.push(drawStamp(k, s, c)));

    // 签证页底部注记区（最硬骨头、持照人、截止时间）
    const fy = iy + ih - 94;
    out.push(
      `<line x1="${lx}" y1="${fy}" x2="${rx}" y2="${fy}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(footLeft, lx, fy + 34, {size: 15.5, weight: 800, fill: c.ink, width: span}),
      k.seal(view.owner, lx, fy + 48, 32, c.band),
      k.text(hidden ? '匿名持照人' : `持照人：${view.owner.name}`, lx + 42, fy + 70, {size: 16, weight: 700, fill: c.ink, width: 220}),
      k.text(cutTxt || `${view.date_key} · COVEY`, rx, fy + 70, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 195, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m24', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
