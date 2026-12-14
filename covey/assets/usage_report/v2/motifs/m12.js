// m12 拍立得天光相纸：实体厚底相纸 + 斜贴和纸胶带 + 单幅真实 24 小时逐时天际线（周报定格峰值日轮廓）+ 固定截止时间（移除连跑）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '白边天光', backdrop: '#DCD6CB', shadow: '#B5AEA1', paper: '#FFFFFF', ink: '#1D2838', muted: '#505966', band: '#1D2838', band_ink: '#FFFDF8', accent: '#C84B2A', sky: '#1A2738', skyMid: '#263950', horizon: '#3B526E', skyline: '#F6F1E6', peakGlow: '#F0934E', tape: '#E6D6B0', rule: '#E4DFD4'},
    {name: '炭边暮色', backdrop: '#D2CEC7', shadow: '#ABA69D', paper: '#1D2026', ink: '#F5F2EB', muted: '#A9B0BA', band: '#F5F2EB', band_ink: '#1D2026', accent: '#F0934E', sky: '#111824', skyMid: '#1C293B', horizon: '#2E435E', skyline: '#F3ECE0', peakGlow: '#F0934E', tape: '#D9C9A3', rule: '#343A46'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);

    // 决定唯一一幅真实 24 小时逐时轮廓：日报用当日 hourly；周报提取最忙日的 24 小时 matrix 行并注明日期
    let profile = new Array(24).fill(0);
    let profileDate = String(view.until || '');
    let profileHours = Number(m.hours || 0);
    let profileTitle = '';
    let profilePartial = Boolean(view.partial);

    if (isDaily) {
      profile = Array.isArray(view.series.hourly) && view.series.hourly.length === 24
        ? view.series.hourly.map(v => Number(v || 0))
        : new Array(24).fill(0);
      profileTitle = `当日逐时天际线 · ${profileDate.replace(/-/g, '.')}`;
    } else {
      const days = view.series.days || [];
      const mat = view.series.matrix || [];
      let pkDayIdx = 0;
      days.forEach((d, i) => { if (Number(d.hours || 0) > Number((days[pkDayIdx] && days[pkDayIdx].hours) || -1)) pkDayIdx = i; });
      const pkDay = days[pkDayIdx] || {date: view.until, weekday: '最忙日', hours: m.hours};
      const row = Array.isArray(mat[pkDayIdx]) && mat[pkDayIdx].length === 24 ? mat[pkDayIdx] : null;
      profile = row ? row.map(v => Number(v || 0)) : (Array.isArray(view.series.hourly) && view.series.hourly.length === 24 ? view.series.hourly.map(v => Number(v || 0)) : new Array(24).fill(0));
      profileDate = String(pkDay.date || view.until || '');
      profileHours = Number(pkDay.hours || 0);
      profilePartial = Boolean(view.partial && pkDayIdx === days.length - 1);
      profileTitle = `定格最忙日 · ${pkDay.weekday} ${k.shortDate(profileDate)}`;
    }

    let pkHr = 0;
    profile.forEach((v, i) => { if (v > profile[pkHr]) pkHr = i; });
    const pkVal = Number(profile[pkHr] || 0);
    const maxV = Math.max(...profile, 0.001);
    const cap = k.niceCeil(maxV, 1);
    const pkSpan = `${k.pad2(pkHr)}–${k.pad2(pkHr + 1)} 点`;

    // v2.2 看点（纪录 / 最晚收工 / 活跃话题，缺失优雅退回 v2.1；绝不印连跑）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const lastWord = k.has(view, 'last_word_at') && typeof m.last_word_at === 'string' && m.last_word_at.trim() ? m.last_word_at.trim() : '';
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;

    // 实体拍立得相纸框：窄上左右边 + 经典宽白底边（236px）
    const fx = 40, fy = 36, fw = 520, fh = 752;
    const px = fx + 26, py = fy + 26, ps = 468;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m12">`,
      `<defs>`,
      `<clipPath id="m12-photo"><rect x="${px}" y="${py}" width="${ps}" height="${ps}"/></clipPath>`,
      k.grainDef('m12-grain', c.ink, 0.025),
      k.hatchDef('m12-hatch', '#FFFDF8', 0.36, 7),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 拍立得实体投影与厚相纸底
      `<rect x="${fx + 7}" y="${fy + 11}" width="${fw}" height="${fh}" rx="2" fill="${c.shadow}" fill-opacity="0.54"/>`,
      `<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" rx="2" fill="${c.paper}"/>`,
      `<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" rx="2" fill="url(#m12-grain)"/>`,

      // 照片主体（真实单幅 24 小时逐时天际线，去掉假彩虹竖条）
      `<g clip-path="url(#m12-photo)">`,
      `<rect x="${px}" y="${py}" width="${ps}" height="${ps}" fill="${c.sky}"/>`,
      // 分层夜空静谧水平幕（纯平色块，无渐变标签）
      `<rect x="${px}" y="${py + 210}" width="${ps}" height="120" fill="${c.skyMid}" fill-opacity="0.72"/>`,
      `<rect x="${px}" y="${py + 318}" width="${ps}" height="150" fill="${c.horizon}" fill-opacity="0.55"/>`,
    ];

    // 真实 24 小时天际线轮廓（阶梯城市天际线 + 实测顶轮廓 + 峰时高亮柱 + 未到斜纹）
    const plotL = px + 18, plotR = px + ps - 18, plotW = plotR - plotL;
    const baseY = py + ps - 46, maxBarH = 198;
    const colW = plotW / 24;

    // 水平曝光参考线与量程刻度（量程标自动躲到峰值对侧，避免 23 点单峰贴边碰撞）
    const capOnLeft = pkHr >= 12;
    out.push(
      `<line x1="${plotL}" y1="${baseY}" x2="${plotR}" y2="${baseY}" stroke="#FFFDF8" stroke-opacity="0.48" stroke-width="1.4"/>`,
      `<line x1="${plotL}" y1="${(baseY - maxBarH * 0.5).toFixed(1)}" x2="${plotR}" y2="${(baseY - maxBarH * 0.5).toFixed(1)}" stroke="#FFFDF8" stroke-opacity="0.16" stroke-width="1" stroke-dasharray="3 4"/>`,
      `<line x1="${plotL}" y1="${(baseY - maxBarH).toFixed(1)}" x2="${plotR}" y2="${(baseY - maxBarH).toFixed(1)}" stroke="#FFFDF8" stroke-opacity="0.16" stroke-width="1" stroke-dasharray="3 4"/>`,
      k.text(`${k.one(cap)} h`, capOnLeft ? plotL : plotR, (baseY - maxBarH - 6).toFixed(1), {size: 11.5, weight: 700, fill: '#D5DFEC', anchor: capOnLeft ? 'start' : 'end', mono: true}),
    );

    // 若该天未过完，把未到小时区间铺上斜纹暗幕
    if (profilePartial && cut < 24) {
      const cutIdx = Math.min(24, Math.ceil(cut));
      const cutX = plotL + cutIdx * colW;
      out.push(
        `<rect x="${cutX.toFixed(1)}" y="${baseY - maxBarH}" width="${Math.max(4, plotR - cutX).toFixed(1)}" height="${maxBarH}" fill="url(#m12-hatch)"/>`,
        `<line x1="${cutX.toFixed(1)}" y1="${baseY - maxBarH}" x2="${cutX.toFixed(1)}" y2="${baseY}" stroke="#FFFDF8" stroke-opacity="0.65" stroke-width="1.2" stroke-dasharray="4 3"/>`,
      );
    }

    // 拼接无缝 24 小时剪影多边形（真实天际线轮廓，零值贴基线绝不画假高柱）
    const polyPts = [`${plotL.toFixed(1)},${baseY}`];
    let peakCx = plotL + (pkHr + 0.5) * colW;
    let peakTopY = baseY;
    profile.forEach((v, hr) => {
      const future = Boolean(profilePartial && hr >= Math.ceil(cut) && cut < 24);
      const x0 = plotL + hr * colW;
      const x1 = x0 + colW;
      const bh = !future && v > 0 ? Math.max(4, (v / cap) * maxBarH) : 0;
      const yTop = baseY - bh;
      polyPts.push(`${x0.toFixed(1)},${yTop.toFixed(1)}`, `${x1.toFixed(1)},${yTop.toFixed(1)}`);
      if (hr === pkHr && bh > 0) {
        peakCx = x0 + colW / 2;
        peakTopY = yTop;
      }
    });
    polyPts.push(`${plotR.toFixed(1)},${baseY}`);
    out.push(`<polygon points="${polyPts.join(' ')}" fill="${c.skyline}" fill-opacity="0.92"/>`);

    // 峰值单小时亮橙柱与灯塔圆点标记（文字严格收在灯塔圆点上方 22px，零擦碰）
    if (pkVal > 0) {
      const px0 = plotL + pkHr * colW;
      const pbh = Math.max(6, (pkVal / cap) * maxBarH);
      const lblAnc = pkHr >= 18 ? 'end' : (pkHr <= 5 ? 'start' : 'middle');
      const lblX = lblAnc === 'end' ? plotR : (lblAnc === 'start' ? plotL : peakCx);
      out.push(
        `<rect x="${px0.toFixed(1)}" y="${(baseY - pbh).toFixed(1)}" width="${colW.toFixed(1)}" height="${pbh.toFixed(1)}" fill="${c.peakGlow}"/>`,
        `<circle cx="${peakCx.toFixed(1)}" cy="${(peakTopY - 8).toFixed(1)}" r="4.5" fill="${c.peakGlow}" stroke="#FFFDF8" stroke-width="1.8"/>`,
        k.text(`${pkSpan} · ${k.one(pkVal)} h`, lblX.toFixed(1), Math.max(py + 194, peakTopY - 22).toFixed(1), {size: 13, weight: 800, fill: '#FFFDF8', anchor: lblAnc, num: true, halo: c.sky, haloWidth: 3.5}),
      );
    }

    // 底部 00 / 06 / 12 / 18 / 24 曝光标尺
    [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [24, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
      const tx = plotL + hr * colW;
      out.push(k.text(lbl, tx.toFixed(1), py + ps - 16, {size: 12.5, weight: 700, fill: '#E8EDF5', anchor: anc, mono: true}));
    });

    // 照片内顶部数字与取景标注（选定非工时看点时以当前看点为主数字，天际线仍保真刻录 24 小时节律）
    const photoHead = hero ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label) : profileTitle;
    const photoSub = hero
      ? (hero.sub || `${profileTitle} · ${k.one(profileHours)} h`)
      : (isDaily
        ? `${m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`} · 折合 ${k.one(m.workdays)} 个工作日`
        : `全期近 ${m.days} 天累计 ${k.one(m.hours)} 小时 · ${m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`}`);
    out.push(
      k.text(photoHead, px + 20, py + 34, {size: 14.5, weight: 700, fill: '#D5DFEC', width: 300}),
      k.text(isDaily ? '24 H SKYLINE' : 'PEAK DAY 24 H', px + ps - 20, py + 34, {size: 12.5, weight: 700, fill: c.peakGlow, anchor: 'end', mono: true}),
      k.numUnit(hero ? hero.num : k.one(profileHours), hero ? hero.unit : '小时', px + 18, py + 122, {
        size: 76, unitSize: 26, weight: 900, unitWeight: 700, fill: '#FFFDF8', width: 432, track: -2.5, dx: 9,
      }),
      k.text(photoSub, px + 20, py + 158, {size: 15.5, weight: 700, fill: '#E4EAF2', width: 428}),
      `</g>`,
      // 相纸内凹相框边线
      `<rect x="${px}" y="${py}" width="${ps}" height="${ps}" fill="none" stroke="${c.ink}" stroke-opacity="0.22" stroke-width="1.5"/>`,

      // 右上角微斜半透明和纸胶带（真实贴纸感，绝不压照片文字）
      `<g transform="translate(${fx + fw - 44},${fy + 10}) rotate(28)">`,
      `<rect x="-56" y="-14" width="112" height="28" fill="${c.tape}" fill-opacity="0.72" stroke="${c.shadow}" stroke-opacity="0.28" stroke-width="0.8"/>`,
      `</g>`,
    );

    // 拍立得厚白底留白区（固定落位拍摄日期、峰时、截止时间；破纪录明写具体项，绝不与峰时混搭；单日/1天周报只印单日）
    const cy = py + ps + 22;
    const recMeta = {
      hours: {name: '工时', fmt: v => `${k.one(v)} 小时`},
      created: {name: '新开轮次', fmt: v => `${k.comma(v)} 轮`},
      done: {name: '做完轮次', fmt: v => `${k.comma(v)} 轮`},
      topics: {name: '活跃话题', fmt: v => `${k.comma(v)} 个`},
      peak: {name: '最高并行', fmt: v => `${Math.round(Number(v || 0))} 个 AI`},
    };
    const topRec = recs && recs[0] && recMeta[recs[0].key] ? {meta: recMeta[recs[0].key], rec: recs[0]} : null;
    let momentLine = '';
    if (hero) {
      momentLine = hero.title || k.dedupCopy(view, [hero.family, 'hours']).title || k.headline(view);
    } else if (topRec) {
      momentLine = `刷新${topRec.meta.name}纪录：${topRec.meta.fmt(topRec.rec.value)}${recs.length > 1 ? `（共 ${recs.length} 项）` : ''}`;
    } else if (lastWord) {
      momentLine = `最晚收工 ${lastWord} · 全天峰时 ${pkSpan}`;
    } else if (topicsActive > 0) {
      momentLine = `活跃 ${k.comma(topicsActive)} 个话题 · 峰时 ${pkSpan}`;
    } else {
      momentLine = k.headline(view);
    }

    const shootDate = isDaily || view.since === view.until
      ? `拍摄 ${String(view.until || view.date_key || '').replace(/-/g, '.')}`
      : `周期 ${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    const fixedCutoff = cutTxt || '全期收版';
    const topTool = k.has(view, 'top_tool')
      ? (m.top_tool && m.top_tool.name ? m.top_tool : (Array.isArray(m.tools) && m.tools[0] && m.tools[0].name ? m.tools[0] : null))
      : null;
    const bottomRightNote = topTool
      ? `主力 ${topTool.name}${topTool.share != null ? ` ${k.pct(topTool.share)}` : ''}`
      : (m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`);

    out.push(
      k.seal(view.owner, px, cy + 4, 34, c.ink),
      k.text(!hidden && view.owner.name ? view.owner.name : 'Covey 即时成像', px + 44, cy + 28, {size: 22, weight: 800, fill: c.ink, family: k.SERIF, width: 220}),
      k.badge(fixedCutoff, px + ps, cy + 6, {h: 28, px: 12, size: 13.5, weight: 800, bg: c.band, fg: c.band_ink, align: 'right', maxW: 175, num: true}).svg,
      k.text(momentLine, px, cy + 78, {size: 20.5, weight: 700, fill: c.ink, family: k.SERIF, width: ps}),
      `<line x1="${px}" y1="${cy + 102}" x2="${px + ps}" y2="${cy + 102}" stroke="${c.rule}" stroke-width="1.5"/>`,
      k.text(shootDate, px, cy + 134, {size: 14.5, weight: 700, fill: c.muted, mono: true, width: 215}),
      k.text(`峰时 ${pkSpan} · ${k.one(pkVal)} 小时`, px + ps, cy + 134, {size: 14.5, weight: 800, fill: c.accent, anchor: 'end', width: 235, num: true}),
      k.text(isDaily ? 'COVEY INSTANT · 24 H' : `COVEY INSTANT · ${m.days} D`, px, cy + 168, {size: 12.5, weight: 700, fill: c.muted, mono: true, width: 170}),
      k.text(bottomRightNote, px + ps, cy + 168, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 280}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m12', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
