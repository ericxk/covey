// m31 透底考勤打孔纸卡：深色桌面衬托浅色卡纸（切角定位角 + 顶部索引孔 + 真实透出桌面的打孔矩阵），周版 7×24 分档透底打孔、日版 24 列刻度透底孔柱。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '牛皮打孔卡', desk: '#252320', shadow: '#11100E', paper: '#F2E8D2', ink: '#1D1A15', muted: '#544B3E', band: '#B8391E', band_ink: '#FFFFFF', punchMid: '#4A4339', punchLow: '#8C7F6B', zeroRing: '#C2B69C', rule: '#CFC3A8', tint: '#E8DCBF'},
    {name: '蓝灰考勤卡', desk: '#1B2530', shadow: '#0E141A', paper: '#E9EEF3', ink: '#152230', muted: '#46586B', band: '#1B4982', band_ink: '#FFFFFF', punchMid: '#3C4F63', punchLow: '#798EA3', zeroRing: '#B6C3D0', rule: '#C2CEDB', tint: '#DCE5EE'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};

  function cardPath(x, y, w, h, cut) {
    return `M ${x + cut} ${y} H ${x + w - 8} Q ${x + w} ${y} ${x + w} ${y + 8} V ${y + h - 8} Q ${x + w} ${y + h} ${x + w - 8} ${y + h} H ${x + 8} Q ${x} ${y + h} ${x} ${y + h - 8} V ${y + cut} Z`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);

    // v2.2 考勤卡片附注
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let stampText = `折合 ${k.one(m.workdays)} 工作日`;
    if (recs) {
      const rName = REC_NAME[recs[0].key] || '';
      stampText = recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `${rName}破纪录`;
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const d = k.wowDelta(wow.hours.change);
      stampText = d === '持平' ? `与${prevLbl}持平` : `较${prevLbl} ${d}`;
    } else if (nearRecs) {
      stampText = `逼近${REC_NAME[nearRecs[0].key] || ''}纪录`;
    } else if (topics) {
      stampText = `活跃话题 ${k.comma(topics)} 个`;
    }

    const px = 28, py = 24, pw = 544, ph = 772, cornerCut = 34;
    const lx = px + 26, rx = px + pw - 26, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m31">`,
      `<defs>${k.grainDef('m31-grain', c.ink, 0.035)}${k.hatchDef('m31-hatch', c.muted, 0.42, 6)}</defs>`,
      // 深色桌面背景（所有真实打孔都会透出这层深色桌面！）
      `<rect width="${W}" height="${H}" fill="${c.desk}"/>`,
      // 卡纸投影与左上切角定位卡身
      `<path d="${cardPath(px + 6, py + 9, pw, ph, cornerCut)}" fill="${c.shadow}" fill-opacity="0.65"/>`,
      `<path d="${cardPath(px, py, pw, ph, cornerCut)}" fill="${c.paper}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<path d="${cardPath(px, py, pw, ph, cornerCut)}" fill="url(#m31-grain)"/>`,
      // 顶部中央考勤机索引槽孔（真实透出深色桌面）
      `<rect x="${W / 2 - 34}" y="${py + 14}" width="68" height="14" rx="7" fill="${c.desk}" stroke="${c.rule}" stroke-width="1.2"/>`,
      // 顶栏（避开左上切角与居中索引槽）
      k.text('COVEY 考勤打孔卡', lx + 12, py + 62, {size: 16.5, weight: 800, fill: c.band, width: 178}),
      k.text(view.label, rx, py + 62, {size: 14.5, weight: 700, fill: c.ink, anchor: 'end', width: 258, num: true}),
      `<line x1="${lx}" y1="${py + 76}" x2="${rx}" y2="${py + 76}" stroke="${c.ink}" stroke-width="1.8"/>`,
    ];

    // 主数 + 右侧持卡人/盖章（选定非工时看点时主数切为该看点，透底打孔矩阵继续保真刻录 24 小时考勤）
    const topStamp = hero ? hero.label : stampText;
    out.push(
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx - 2, py + 150, {
        size: 68, unitSize: 24, weight: 900, unitWeight: 700, fill: c.ink, width: 292, track: -2, dx: 9,
      }),
      k.badge(topStamp, rx, py + 94, {h: 28, px: 11, size: 13.5, weight: 800, bg: c.band, fg: c.band_ink, rx: 3, align: 'right', maxW: 196, num: true}).svg,
      k.seal(view.owner, rx - 34, py + 132, 34, c.band),
      !hidden ? k.text(view.owner.name, rx - 44, py + 156, {size: 18, weight: 700, fill: c.ink, anchor: 'end', width: 140}) : k.text('匿名工卡', rx - 44, py + 156, {size: 15, weight: 700, fill: c.muted, anchor: 'end', width: 140}),
      `<line x1="${lx}" y1="${py + 178}" x2="${rx}" y2="${py + 178}" stroke="${c.rule}" stroke-width="1.2"/>`,
    );

    // 核心打孔区框（带压印小时刻度尺）
    const bx = lx, by = py + 194, bw = span, bh = 342;
    out.push(
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="4" fill="${c.tint}" fill-opacity="0.45" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    if (!isDaily && view.series.matrix && view.series.matrix.length) {
      // 周版：7 × 24 透底考勤打孔矩阵；30 天等超过 7 行时截取最近 7 天，避免行距压扁叠孔
      const rawMat = view.series.matrix;
      const rawDays = view.series.days || [];
      const rowOff = Math.max(0, rawMat.length - 7);
      const mat = rawMat.slice(rowOff);
      const days = rawDays.length >= rawMat.length ? rawDays.slice(rowOff) : rawDays;
      let topCell = 0, pkR = 0, pkC = 0;
      mat.forEach((row, r) => {
        const isLastPartial = Boolean(view.partial && r === mat.length - 1);
        row.forEach((v, col) => {
          if (isLastPartial && col >= Math.ceil(cut) && cut < 24) return;
          if (Number(v || 0) > topCell) { topCell = Number(v || 0); pkR = r; pkC = col; }
        });
      });
      const topSafe = Math.max(topCell, 0.001);
      const pkDay = days[pkR] ? days[pkR].weekday : `D${pkR + 1}`;
      const pkBanner = topCell > 0
        ? `最忙 ${pkDay} ${k.pad2(pkC)} 点 · ${k.one(topCell)} 小时`
        : '本期无打孔记录';

      // 顶部档位图例（明确空位、三档透底孔、未来斜线）
      out.push(
        k.text('空位 0', bx + 12, by + 24, {size: 11.5, weight: 700, fill: c.muted}),
        `<rect x="${bx + 54}" y="${by + 16}" width="6" height="8" rx="1.5" fill="none" stroke="${c.zeroRing}" stroke-width="1.1"/>`,
        k.text('低→高', bx + 68, by + 24, {size: 11.5, weight: 700, fill: c.muted}),
        `<rect x="${bx + 106}" y="${by + 17}" width="5" height="6" rx="1" fill="${c.punchLow}"/>`,
        `<rect x="${bx + 115}" y="${by + 15}" width="7" height="10" rx="1.5" fill="${c.punchMid}"/>`,
        `<rect x="${bx + 126}" y="${by + 13}" width="9" height="14" rx="2" fill="${c.desk}"/>`,
        k.text('斜线=未到', bx + 142, by + 24, {size: 11.5, weight: 700, fill: c.muted}),
        k.text(pkBanner, bx + bw - 12, by + 24, {size: 12.5, weight: 800, fill: c.band, anchor: 'end', width: 230, num: true}),
        `<line x1="${bx + 10}" y1="${by + 36}" x2="${bx + bw - 10}" y2="${by + 36}" stroke="${c.rule}" stroke-width="1"/>`,
      );

      const gridLeft = bx + 54, colStep = 18.0;
      const rowArea = 250;
      const rowPitch = Math.min(34, rowArea / Math.max(1, mat.length));
      const y0 = by + 62 + Math.max(0, (rowArea - rowPitch * mat.length) / 2);

      mat.forEach((row, r) => {
        const ry = y0 + r * rowPitch;
        const isLastPartial = Boolean(view.partial && r === mat.length - 1);
        const wk = (days[r] ? days[r].weekday : `D${r + 1}`) + (isLastPartial ? '*' : '');
        out.push(
          `<line x1="${bx + 10}" y1="${(ry + rowPitch / 2).toFixed(1)}" x2="${bx + bw - 10}" y2="${(ry + rowPitch / 2).toFixed(1)}" stroke="${c.rule}" stroke-opacity="0.55" stroke-width="0.7"/>`,
          k.text(wk, bx + 12, ry + 5, {size: 13, weight: 700, fill: r === pkR && topCell > 0 ? c.band : c.ink}),
        );
        for (let col = 0; col < 24; col += 1) {
          const cx = gridLeft + col * colStep;
          const future = Boolean(isLastPartial && col >= Math.ceil(cut) && cut < 24);
          if (future) {
            // 未来时段：不打孔，在卡纸上划细斜线
            out.push(`<line x1="${(cx - 4).toFixed(1)}" y1="${(ry + 5).toFixed(1)}" x2="${(cx + 4).toFixed(1)}" y2="${(ry - 5).toFixed(1)}" stroke="${c.muted}" stroke-opacity="0.6" stroke-width="1.3"/>`);
            continue;
          }
          const val = Number(row[col] || 0);
          const ratio = val / topSafe;
          const isPk = topCell > 0 && r === pkR && col === pkC;
          if (val <= 0) {
            // 零活动：仅印卡纸空位框，保持浅纸色，与透底孔一眼区分
            out.push(`<rect x="${(cx - 3).toFixed(1)}" y="${(ry - 4).toFixed(1)}" width="6" height="8" rx="1.2" fill="${c.paper}" stroke="${c.zeroRing}" stroke-width="0.9"/>`);
          } else if (ratio > 0.66) {
            out.push(`<rect x="${(cx - 5.2).toFixed(1)}" y="${(ry - 8.5).toFixed(1)}" width="10.4" height="17" rx="2.2" fill="${c.desk}"/>`);
          } else if (ratio > 0.3) {
            out.push(`<rect x="${(cx - 4.2).toFixed(1)}" y="${(ry - 6.5).toFixed(1)}" width="8.4" height="13" rx="1.8" fill="${c.punchMid}"/>`);
          } else {
            out.push(`<rect x="${(cx - 3.2).toFixed(1)}" y="${(ry - 4.5).toFixed(1)}" width="6.4" height="9" rx="1.4" fill="${c.punchLow}"/>`);
          }
          if (isPk) {
            out.push(`<rect x="${(cx - 7.5).toFixed(1)}" y="${(ry - 11).toFixed(1)}" width="15" height="22" rx="3" fill="none" stroke="${c.band}" stroke-width="2"/>`);
          }
        }
      });

      // 底部压印小时尺（00 / 06 / 12 / 18 / 24 点）
      [[0, 'start', '00 点'], [6, 'middle', '06 点'], [12, 'middle', '12 点'], [18, 'middle', '18 点'], [23, 'end', '24 点']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? gridLeft - 4 : anc === 'end' ? gridLeft + 23 * colStep + 6 : gridLeft + hr * colStep;
        out.push(k.text(lbl, tx.toFixed(1), by + bh - 12, {size: 12, weight: 700, fill: c.muted, anchor: anc, mono: true}));
      });
    } else {
      // 日版：24 列透底打孔长槽柱图（保留明确小时刻度与峰值读数，替代无解释多排灯）
      const hourly = view.series.hourly || new Array(24).fill(0);
      let topH = 0, pkHr = 0;
      hourly.forEach((v, hr) => {
        if (view.partial && hr >= Math.ceil(cut) && cut < 24) return;
        if (Number(v || 0) > topH) { topH = Number(v || 0); pkHr = hr; }
      });
      const yCap = k.niceCeil(topH, 2);
      const plotL = bx + 48, plotR = bx + bw - 16, plotT = by + 60, plotB = by + bh - 36;
      const plotW = plotR - plotL, plotH = plotB - plotT;
      const pkTxt = topH > 0 ? `最忙 ${k.pad2(pkHr)}–${k.pad2(pkHr + 1)} 点 · ${k.one(topH)} 小时` : '当日暂无工时';

      out.push(
        k.text('逐小时打孔工时（小时）', bx + 14, by + 24, {size: 12.5, weight: 800, fill: c.ink, width: 205}),
        k.text(pkTxt, bx + bw - 14, by + 24, {size: 12.5, weight: 800, fill: c.band, anchor: 'end', width: 255, num: true}),
        `<line x1="${plotL}" y1="${plotB}" x2="${plotR}" y2="${plotB}" stroke="${c.ink}" stroke-width="1.4"/>`,
        `<line x1="${plotL}" y1="${(plotT + plotB) / 2}" x2="${plotR}" y2="${(plotT + plotB) / 2}" stroke="${c.rule}" stroke-dasharray="3 3"/>`,
        `<line x1="${plotL}" y1="${plotT}" x2="${plotR}" y2="${plotT}" stroke="${c.rule}" stroke-dasharray="3 3"/>`,
        k.text(k.one(yCap), plotL - 8, plotT + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
        k.text(k.one(yCap / 2), plotL - 8, (plotT + plotB) / 2 + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
        k.text('0', plotL - 8, plotB + 4, {size: 11.5, fill: c.muted, anchor: 'end', mono: true}),
      );

      const step = plotW / 24, bwBar = Math.max(9, step * 0.62);
      for (let hr = 0; hr < 24; hr += 1) {
        const future = Boolean(view.partial && hr >= Math.ceil(cut) && cut < 24);
        const val = Number(hourly[hr] || 0);
        const bx0 = plotL + hr * step + (step - bwBar) / 2;
        if (future) {
          out.push(`<rect x="${bx0.toFixed(1)}" y="${plotB - 14}" width="${bwBar.toFixed(1)}" height="14" rx="2" fill="url(#m31-hatch)" stroke="${c.zeroRing}" stroke-width="0.9"/>`);
        } else if (val > 0) {
          const bhBar = Math.max(8, (val / yCap) * plotH);
          const by0 = plotB - bhBar;
          const isPk = hr === pkHr;
          out.push(`<rect x="${bx0.toFixed(1)}" y="${by0.toFixed(1)}" width="${bwBar.toFixed(1)}" height="${bhBar.toFixed(1)}" rx="2.5" fill="${c.desk}" stroke="${isPk ? c.band : c.ink}" stroke-width="${isPk ? 2.2 : 0.8}"/>`);
          if (isPk) {
            const pkAnc = hr >= 21 ? 'end' : hr <= 2 ? 'start' : 'middle';
            const lxLbl = hr >= 21 ? bx0 + bwBar : hr <= 2 ? bx0 : bx0 + bwBar / 2;
            const rawLblY = by0 - 7;
            const pkLblY = Math.abs(rawLblY - plotT) < 11 ? plotT - 7 : rawLblY;
            out.push(k.text(k.one(val), lxLbl.toFixed(1), pkLblY.toFixed(1), {size: 12, weight: 800, fill: c.band, anchor: pkAnc, mono: true, halo: c.paper, haloWidth: 4}));
          }
        } else {
          out.push(`<rect x="${bx0.toFixed(1)}" y="${plotB - 5}" width="${bwBar.toFixed(1)}" height="5" rx="1" fill="${c.paper}" stroke="${c.zeroRing}" stroke-width="0.8"/>`);
        }
      }
      [[0, 'start', '00 点'], [6, 'middle', '06 点'], [12, 'middle', '12 点'], [18, 'middle', '18 点'], [23, 'end', '24 点']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? plotL : anc === 'end' ? plotR : plotL + (hr + 0.5) * step;
        out.push(k.text(lbl, tx.toFixed(1), by + bh - 12, {size: 12, weight: 700, fill: c.muted, anchor: anc, mono: true}));
      });
    }

    // 底部考勤卡核验格（真实考勤台账，非通用三栏）
    const ledY = by + bh + 18, ledH = 114;
    const c1 = lx + 164, c2 = lx + 328;
    const box1K = topics ? '活跃话题' : (isDaily ? '有活钟点' : '出勤天数');
    const box1V = topics
      ? `${k.comma(topics)} 个`
      : (isDaily ? `${k.activeHours(view)} 个钟点` : `${m.active_days} / ${m.days} 天`);
    const box1Sub = k.has(view, 'streak')
      ? `连跑第 ${m.streak} 天`
      : (isDaily ? (view.partial ? '截至目前有活时段' : '全天 24 小时统计') : `共 ${m.days} 天周期`);

    const showDel = del && (!hero || hero.key !== 'delegation');
    const hasPeak = k.has(view, 'peak');
    const box2K = showDel ? '派活占工时' : (k.has(view, 'night_hours') ? '凌晨 0–7 点' : (hasPeak ? '同时峰值' : '折合工作日'));
    const box2V = showDel
      ? k.pct(del.lead_share)
      : (k.has(view, 'night_hours') ? `${k.one(m.night_hours)} 小时` : (hasPeak ? `${m.peak} 个 AI` : `${k.one(m.workdays)} 天`));
    const box2Sub = showDel
      ? `${del.leads} 位 · ${k.comma(del.dispatches)} 次`
      : (k.has(view, 'night_hours') ? `占全期 ${k.pct(m.night_hours / Math.max(m.hours, 0.01))}` : (hasPeak ? (m.peak_at || '实测峰值') : '按 8 小时/天算'));

    const box3K = m.done > 0 ? '完工核验' : '新开轮次';
    const box3V = m.done > 0 ? `${k.comma(m.done)} 轮` : `${k.comma(m.created)} 轮`;
    const box3Sub = m.done > 0
      ? (k.has(view, 'pass_rate') && m.pass_rate != null
        ? `一次跑通 ${k.pct(m.pass_rate)}`
        : (m.stopped > 0 ? `已停住 ${k.comma(m.stopped)} 轮` : `共新开 ${k.comma(m.created)} 轮`))
      : (m.stopped > 0 ? `已停住 ${k.comma(m.stopped)} 轮` : (view.partial ? '任务推进中' : '尚无完成轮次'));

    out.push(
      `<rect x="${lx}" y="${ledY}" width="${span}" height="${ledH}" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${c1}" y1="${ledY}" x2="${c1}" y2="${ledY + ledH}" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<line x1="${c2}" y1="${ledY}" x2="${c2}" y2="${ledY + ledH}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(box1K, lx + 12, ledY + 26, {size: 13, weight: 700, fill: c.muted, width: 140}),
      k.text(box1V, lx + 12, ledY + 64, {size: 24, weight: 900, fill: c.ink, width: 140, num: true}),
      k.text(box1Sub, lx + 12, ledY + 94, {size: 12.5, weight: 600, fill: c.muted, width: 140, num: true}),
      k.text(box2K, c1 + 12, ledY + 26, {size: 13, weight: 700, fill: c.muted, width: 140}),
      k.text(box2V, c1 + 12, ledY + 64, {size: 24, weight: 900, fill: c.band, width: 140, num: true}),
      k.text(box2Sub, c1 + 12, ledY + 94, {size: 12.5, weight: 600, fill: c.muted, width: 140, num: true}),
      k.text(box3K, c2 + 12, ledY + 26, {size: 13, weight: 700, fill: c.muted, width: 140}),
      k.text(box3V, c2 + 12, ledY + 64, {size: 24, weight: 900, fill: c.ink, width: 140, num: true}),
      k.text(box3Sub, c2 + 12, ledY + 94, {size: 12.5, weight: 600, fill: c.muted, width: 140, num: true}),
    );

    // 卡片底缘签名行
    out.push(
      k.text(hero ? (hero.sub || k.headline(view)) : k.headline(view), lx, py + ph - 32, {size: 14, weight: 700, fill: c.ink, width: 315}),
      k.text(cutTxt || `${view.date_key} 打孔归档`, rx, py + ph - 32, {size: 13.5, weight: 700, fill: c.band, anchor: 'end', width: 165, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m31', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
