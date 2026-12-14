// m26 暗房胶片印样：35mm 电影胶片齿孔、全格共尺度逐时柱、未到来斜纹与橙红油笔选片圈（日报 8 格覆盖 0–24 点）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暗房炭黑橙', paper: '#161719', film: '#0B0C0E', frame: '#4E6070', peakFrame: '#8E3E2A', ink: '#F5F2EB', muted: '#A9B0B8', band: '#F07542', band_ink: '#161719', bar: '#E8E3D6', barPeak: '#F5EFE2', legendBg: '#EDE7D8', legendInk: '#1C1A17', code: '#D69A58', rule: '#30343A'},
    {name: '银盐冷灰青', paper: '#14181A', film: '#090C0E', frame: '#425E5C', peakFrame: '#944324', ink: '#F1F5F4', muted: '#9DB0AE', band: '#E8A83A', band_ink: '#14181A', bar: '#E4EDE9', barPeak: '#F7F3E8', legendBg: '#EAECE5', legendInk: '#182120', code: '#D9A754', rule: '#2A3535'},
  ];

  function sprocketRow(x, y, w, c) {
    const out = [];
    for (let sx = x + 10; sx + 14 <= x + w - 6; sx += 22) {
      out.push(`<rect x="${sx}" y="${y}" width="12" height="8" rx="1.5" fill="${c.paper}" fill-opacity="0.92"/>`);
    }
    return out.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const lx = 26, rx = 574, span = rx - lx;
    const dateRange = isDaily
      ? String(view.until || '').replace(/-/g, '.')
      : `${String(view.since || '').replace(/-/g, '.')} – ${k.shortDate(view.until)}`;

    // 整理 8 格数据：周报 = 逐日 24 小时矩阵 + 第 8 格共用纵轴图例；日报 = 8 段（每段 3 小时，0–24 点全覆盖）
    const frames = [];
    let yCap = 2;
    let pkIdx = 0;
    let headLeft = '';
    let headRight = '';
    let subDesc = '';

    const rawDays = view.series.days || [];
    const rawMat = view.series.matrix || [];
    if (!isDaily && rawMat.length > 0 && rawDays.length > 0) {
      // 超过 7 天时只取最近 7 天底片切片，保证 2×4 接触印相网格不溢出画幅
      const off = Math.max(0, rawDays.length - 7);
      const days = rawDays.slice(off);
      const mat = rawMat.slice(off);
      let maxHourVal = 0;
      days.forEach((d, idx) => {
        const row = Array.isArray(mat[idx]) && mat[idx].length === 24 ? mat[idx] : new Array(24).fill(0);
        row.forEach(v => { if (Number(v || 0) > maxHourVal) maxHourVal = Number(v || 0); });
        const hrs = Number(d.hours || 0);
        if (hrs > Number((days[pkIdx] && days[pkIdx].hours) || -1)) pkIdx = idx;
        const ttl = off > 0 ? k.shortDate(d.date || '') : d.weekday;
        frames.push({
          type: 'day',
          code: `CV ${k.pad2(idx + 1)}`,
          title: (view.partial && idx === days.length - 1) ? `${ttl}*` : ttl,
          totalStr: `${k.one(hrs)} h`,
          hours: row,
          total: hrs,
          isPartial: Boolean(view.partial && idx === days.length - 1),
          isPeak: false,
        });
      });
      if (frames[pkIdx] && frames[pkIdx].total > 0) frames[pkIdx].isPeak = true;
      yCap = k.niceCeil(maxHourVal, 4);
      // 不足 7 天时只画真实天数 + 图例格，不造假格
      frames.push({type: 'legend', code: 'CV END'});
      const pkDay = days[pkIdx] || {weekday: '本期', hours: m.hours};
      headLeft = k.spaced(`${off > 0 ? k.shortDate(pkDay.date || '') : pkDay.weekday}最忙`);
      headRight = `AI 累计 ${k.one(pkDay.hours)} 小时`;
      subDesc = off > 0 ? '近 7 天底片切片，每格从左到右是 0 到 24 点。' : '按天看，每格从左到右是 0 到 24 点。';
    } else {
      const hourly = view.series.hourly || new Array(24).fill(0);
      // 日报或 90 天 / 全部无逐日矩阵时，按全期 24 小时 8 段印相
      const bkts = isDaily
        ? k.buckets(view, 8)
        : Array.from({length: 8}, (_, idx) => {
            const start = idx * 3, end = start + 3;
            let val = 0;
            for (let h = start; h < end; h += 1) val += Number(hourly[h] || 0);
            return {
              start, end, value: val,
              spanLabel: `${k.pad2(start)}–${k.pad2(end)} 点`,
              isFuture: false, isPartial: false,
            };
          });
      let maxHourVal = 0;
      hourly.forEach(v => { if (Number(v || 0) > maxHourVal) maxHourVal = Number(v || 0); });
      yCap = k.niceCeil(maxHourVal, isDaily ? 2 : 10);
      bkts.forEach((b, idx) => {
        if (b.value > (bkts[pkIdx] ? bkts[pkIdx].value : -1)) pkIdx = idx;
        const hrs = [];
        for (let h = b.start; h < b.end; h += 1) {
          hrs.push({
            hr: h,
            val: Number(hourly[h] || 0),
            future: Boolean(isDaily && view.partial && h >= Math.ceil(cut) && cut < 24),
          });
        }
        frames.push({
          type: 'slot',
          code: `CV ${k.pad2(idx + 1)}`,
          title: b.spanLabel,
          totalStr: b.isFuture ? '未到' : `${k.one(b.value)} h`,
          slots: hrs,
          total: b.value,
          isFuture: b.isFuture,
          isPartial: b.isPartial,
          isPeak: false,
        });
      });
      if (frames[pkIdx] && frames[pkIdx].total > 0) frames[pkIdx].isPeak = true;
      const pkB = bkts[pkIdx] || {spanLabel: '00–03 点', value: m.hours};
      headLeft = k.spaced(`${pkB.spanLabel}最忙`);
      headRight = `累计 ${k.one(pkB.value)} 小时`;
      subDesc = '按 8 段覆满 0–24 点，每格 3 根柱对应单个钟点。';
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m26">`,
      `<defs>${k.grainDef('m26-grain', '#FFFFFF', 0.028)}${k.hatchDef('m26-hatch', '#D8DEE6', 0.34, 7)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m26-grain)"/>`,
      // 暗房顶眉
      k.text(hidden ? `COVEY  /  ${dateRange}` : `COVEY  /  ${view.owner.name}  /  ${dateRange}`, lx, 44, {size: 15, weight: 700, fill: c.muted, mono: hidden, width: 390}),
      k.text(cutTxt || '全期收版', rx, 44, {size: 15, weight: 700, fill: c.muted, anchor: 'end', width: 145}),
      `<line x1="${lx}" y1="60" x2="${rx}" y2="60" stroke="${c.rule}" stroke-width="1.5"/>`,
      // 双色主标题（看点换核时大标题聚焦当前选定看点，接触印相底片继续如实记录 24 小时逐时节律）
      k.text(hero ? hero.label : headLeft, lx, 118, {size: 46, weight: 900, fill: c.ink, width: hero ? 280 : 270, track: -1}),
      k.text(hero ? `${hero.num}${hero.unit ? ` ${hero.unit}` : ''}` : headRight, rx, 116, {size: 27, weight: 800, fill: c.band, anchor: 'end', width: hero ? 258 : 268, num: true}),
      k.text(hero ? (hero.sub || subDesc) : subDesc, lx, 152, {size: 16.5, weight: 500, fill: c.muted, width: span}),
    ];

    // 4 条 35mm 电影胶片（每条 2 格）
    const stripX = 16, stripW = W - 32, stripH = 140, stripGap = 11, firstY = 174;
    let peakRingSvg = '';

    for (let rowIdx = 0; rowIdx < 4; rowIdx += 1) {
      const sy = firstY + rowIdx * (stripH + stripGap);
      const leftF = frames[rowIdx * 2];
      const rightF = frames[rowIdx * 2 + 1];
      if (!leftF && !rightF) continue;
      out.push(
        `<rect x="${stripX}" y="${sy}" width="${stripW}" height="${stripH}" fill="${c.film}"/>`,
        sprocketRow(stripX, sy + 5, stripW, c),
        sprocketRow(stripX, sy + stripH - 13, stripW, c),
      );
      [leftF, rightF].forEach((f, colIdx) => {
        if (!f) return;
        const cellX = stripX + 34 + colIdx * 270;
        const cellY = sy + 18;
        const cellW = 240;
        const cellH = 104;
        // 左侧竖排橙色胶片片号 + 小三角
        out.push(
          `<g transform="translate(${cellX - 14},${cellY + cellH / 2}) rotate(-90)">`,
          k.text(f.code, 0, 4, {size: 11, weight: 700, fill: c.code, anchor: 'middle', mono: true}),
          `</g>`,
          `<polygon points="${cellX + cellW + 8},${cellY + cellH / 2 - 4} ${cellX + cellW + 14},${cellY + cellH / 2} ${cellX + cellW + 8},${cellY + cellH / 2 + 4}" fill="${c.code}"/>`,
        );

        if (f.type === 'legend') {
          out.push(
            `<rect x="${cellX}" y="${cellY}" width="${cellW}" height="${cellH}" rx="2" fill="${c.legendBg}"/>`,
            k.text('每格共用纵轴', cellX + 16, cellY + 30, {size: 16.5, weight: 800, fill: c.legendInk, width: cellW - 32}),
            k.text(`0 – ${k.one(yCap)} 小时`, cellX + 16, cellY + 62, {size: 25, weight: 900, fill: c.legendInk, width: cellW - 32, num: true}),
            k.text('每小时累计 AI 工时', cellX + 16, cellY + 88, {size: 14, weight: 600, fill: c.legendInk, opacity: 0.78, width: cellW - 32}),
          );
          return;
        }

        const bgFill = f.isPeak ? c.peakFrame : c.frame;
        const barFill = f.isPeak ? c.barPeak : c.bar;
        out.push(
          `<rect x="${cellX}" y="${cellY}" width="${cellW}" height="${cellH}" rx="2" fill="${bgFill}"/>`,
          k.text(f.title, cellX + 12, cellY + 23, {size: 16, weight: 800, fill: c.ink, width: 115}),
          k.text(f.totalStr, cellX + cellW - 12, cellY + 23, {size: 15.5, weight: 700, fill: c.ink, anchor: 'end', width: 105, mono: true}),
        );

        const plotL = cellX + 8, plotW = cellW - 16, plotB = cellY + cellH - 8, plotH = 66;
        if (f.type === 'day') {
          const bw = plotW / 24;
          if (f.isPartial && cut < 24) {
            const cutX = plotL + (Math.min(24, Math.ceil(cut)) / 24) * plotW;
            out.push(`<rect x="${cutX.toFixed(1)}" y="${cellY + 28}" width="${Math.max(4, plotL + plotW - cutX).toFixed(1)}" height="${plotH + 10}" fill="url(#m26-hatch)"/>`);
          }
          f.hours.forEach((v, hr) => {
            const val = Number(v || 0);
            if (f.isPartial && hr >= Math.ceil(cut) && cut < 24) return;
            if (val > 0) {
              const bh = Math.max(3, (val / yCap) * plotH);
              out.push(`<rect x="${(plotL + hr * bw + 0.6).toFixed(1)}" y="${(plotB - bh).toFixed(1)}" width="${Math.max(2, bw - 1.2).toFixed(1)}" height="${bh.toFixed(1)}" fill="${barFill}"/>`);
            }
          });
        } else {
          // 日报：每格 3 根自然小时粗柱
          const colW = plotW / Math.max(1, f.slots.length);
          const bw = Math.min(46, colW * 0.64);
          f.slots.forEach((sl, sIdx) => {
            const bx = plotL + sIdx * colW + (colW - bw) / 2;
            if (sl.future) {
              out.push(`<rect x="${bx.toFixed(1)}" y="${cellY + 32}" width="${bw.toFixed(1)}" height="${plotH - 14}" fill="url(#m26-hatch)" stroke="${c.ink}" stroke-opacity="0.35" stroke-width="1"/>`);
            } else if (sl.val > 0) {
              const bh = Math.max(4, (sl.val / yCap) * (plotH - 14));
              out.push(`<rect x="${bx.toFixed(1)}" y="${(plotB - 14 - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${barFill}"/>`);
            }
            out.push(k.text(`${k.pad2(sl.hr)} 点`, (bx + bw / 2).toFixed(1), plotB + 2, {size: 11.5, weight: 700, fill: c.ink, opacity: 0.85, anchor: 'middle', mono: true}));
          });
        }

        // 油笔选片椭圆圈（最忙格手绘感双轨红橙圈，紧绕整格外沿绝不切字）
        if (f.isPeak) {
          const ecx = cellX + cellW / 2;
          const ecy = cellY + cellH / 2;
          peakRingSvg = `<g transform="rotate(-1.2 ${ecx} ${ecy})">`
            + `<ellipse cx="${ecx}" cy="${ecy}" rx="${cellW / 2 + 19}" ry="${cellH / 2 + 16}" fill="none" stroke="${c.band}" stroke-width="5.2" stroke-linecap="round"/>`
            + `<ellipse cx="${ecx + 2}" cy="${ecy - 1}" rx="${cellW / 2 + 15}" ry="${cellH / 2 + 13}" fill="none" stroke="${c.band}" stroke-opacity="0.52" stroke-width="2"/>`
            + `</g>`;
        }
      });
    }
    if (peakRingSvg) out.push(peakRingSvg);

    // 暗房底部注记
    const footLeft = !isDaily
      ? (view.partial ? `* ${(view.series.days[view.series.days.length - 1] || {}).weekday || '今日'}斜线部分尚未统计` : `全期 7 格共用纵轴 0 – ${k.one(yCap)} 小时`)
      : `8 格全覆盖 0–24 点 · 共用纵轴 0 – ${k.one(yCap)} 小时`;
    out.push(
      k.text(footLeft, lx, 796, {size: 14, weight: 600, fill: c.muted, width: 380}),
      k.text('COVEY 35 MM', rx, 796, {size: 14.5, weight: 800, fill: c.code, anchor: 'end', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m26', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
