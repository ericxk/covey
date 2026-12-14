// m27 台式示波器：金属机壳与四角斜槽螺钉 + 凹陷遮光罩 CRT 屏（屏外刻横纵每格小时档位）+ 实测折线与游标 + 旋钮参数台。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '硬件灰橘屏', backdrop: '#CFD3CC', paper: '#E8EAE4', ink: '#151714', muted: '#4F544D', band: '#C44015', band_ink: '#FFFFFF', hood: '#242723', screen: '#121512', scrGrid: '#283028', scrMuted: '#A8B3A5', wave: '#F05A28', env: '#55C78E', knob: '#30342F', knobCap: '#D7DAD2', rule: '#C2C6BD'},
    {name: '冷银绿示波', backdrop: '#C9D2D2', paper: '#E5EAEA', ink: '#141D1D', muted: '#475757', band: '#166350', band_ink: '#FFFFFF', hood: '#1D2928', screen: '#101817', scrGrid: '#21312F', scrMuted: '#A1B4B0', wave: '#4DD99C', env: '#F0B243', knob: '#283635', knobCap: '#D2DCDB', rule: '#BCC8C8'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};
  const REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个 AI'};

  // 纵轴上限只取能被 4 整除到至多一位小数的档位，保证“纵轴 1 格”与刻度完全吻合
  function niceDiv4(v, floor) {
    const target = Math.max(Number(v || 0), floor);
    const steps = [0.4, 0.8, 1.2, 1.6, 2, 2.4, 3.2, 4, 6, 8, 10, 12, 16, 20, 24, 28, 32, 40, 60, 80, 100, 120, 160, 200, 240, 280, 320, 400, 600, 800, 1000];
    for (let i = 0; i < steps.length; i += 1) {
      if (steps[i] >= target) return steps[i];
    }
    return Math.ceil(target / 40) * 40;
  }

  function screw(cx, cy, ang, c) {
    return `<g transform="translate(${cx},${cy}) rotate(${ang})">`
      + `<circle cx="0" cy="0" r="6.5" fill="${c.rule}" stroke="${c.muted}" stroke-width="1.2"/>`
      + `<line x1="-4.2" y1="0" x2="4.2" y2="0" stroke="${c.ink}" stroke-width="1.6"/></g>`;
  }

  function knob(cx, cy, r, ang, label, val, c, k) {
    const rad = (ang * Math.PI) / 180;
    const x2 = cx + Math.cos(rad) * (r - 6);
    const y2 = cy + Math.sin(rad) * (r - 6);
    return `<g>`
      + `<circle cx="${cx}" cy="${cy + 3}" r="${r + 2}" fill="#000000" fill-opacity="0.16"/>`
      + `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${c.knob}"/>`
      + `<circle cx="${cx}" cy="${cy}" r="${r - 6}" fill="${c.knobCap}" stroke="${c.knob}" stroke-width="1.2"/>`
      + `<line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${c.band}" stroke-width="2.6" stroke-linecap="round"/>`
      + k.text(label, cx, cy + r + 16, {size: 12, weight: 700, fill: c.muted, anchor: 'middle', width: 92})
      + k.text(val, cx, cy + r + 38, {size: 13.5, weight: 800, fill: c.ink, anchor: 'middle', width: 92, num: true})
      + `</g>`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const lx = 44, rx = 556, span = rx - lx;

    const daysArr = view.series.days || [];
    let metricKey = 'hours';
    let unitWord = '小时';
    let fmtVal = v => k.one(v);
    let chanName = isDaily ? '逐小时实测工时' : '逐日实测工时';
    if (!isDaily && hero && daysArr.length) {
      const hasExactCreated = daysArr.some(d => d && d.created != null);
      const pickMetric = (field, uWord, fn, title) => {
        const arr = daysArr.map(d => Number(d[field] != null ? d[field] : (field === 'created' ? d.done || 0 : 0)));
        if (arr.some(v => v > 0)) { metricKey = field; unitWord = uWord; fmtVal = fn; chanName = title; return arr; }
        return null;
      };
      const pickRounds = () => (hasExactCreated
        ? pickMetric('created', '轮', v => k.comma(Math.round(v)), '逐日新开轮次')
        : null) || pickMetric('done', '轮', v => k.comma(Math.round(v)), '逐日完成轮次');
      if (hero.key === 'records' || hero.key === 'near_records' || hero.key === 'milestone') {
        if (hero.metricKey === 'peak') pickMetric('peak', '个', v => String(Math.round(v)), '逐日并发峰值');
        else if (hero.metricKey === 'done') pickMetric('done', '轮', v => k.comma(Math.round(v)), '逐日完成轮次');
        else if (hero.metricKey !== 'hours') pickRounds();
      } else if (['pass_streak', 'book', 'career', 'hands', 'fiercest', 'tokens', 'agree', 'reply'].includes(hero.key)) {
        pickRounds();
      } else if (hero.key === 'leverage') {
        pickMetric('inputs', '句', v => k.comma(Math.round(v)), '逐日亲口话数');
      } else if (hero.key === 'peak') {
        pickMetric('peak', '个', v => String(Math.round(v)), '逐日并发峰值');
      } else if (hero.key === 'sleep') {
        pickMetric('night', '小时', v => k.one(v), '逐日凌晨工时');
      }
    }
    const rawSeries = isDaily
      ? (view.series.hourly || new Array(24).fill(0))
      : (daysArr.length
        ? daysArr.map(d => Number(metricKey === 'created' ? (d.created != null ? d.created : d.done || 0) : (d[metricKey] || 0)))
        : [0]);
    const rawMax = Math.max(...rawSeries, 0);
    const yCap = niceDiv4(rawMax, isDaily ? 2 : (metricKey === 'peak' ? 4 : 10));
    const yDiv = yCap / 4; // 纵轴 4 格，单格数值与总上限严格 4× 吻合
    let pkIdx = 0;
    rawSeries.forEach((v, i) => { if (v > rawSeries[pkIdx]) pkIdx = i; });
    const pkVal = Number(rawSeries[pkIdx] || 0);

    // 遮光罩与示波屏坐标（保证 plotH >= 148，且实测折线保留 stroke-width="2.8" 精确路径）
    const hx = 40, hy = 94, hw = 520, hh = 322;
    const sx = 54, sy = 108, sw = 492, sh = 266;
    const plotL = 54, plotR = sw - 20, plotT = 46, plotB = sh - 40;
    const plotW = plotR - plotL, plotH = plotB - plotT; // 180px
    const nPts = rawSeries.length;
    const xOf = i => (isDaily
      ? plotL + ((i + 0.5) / 24) * plotW
      : (nPts <= 1 ? plotL + plotW / 2 : plotL + (i / (nPts - 1)) * plotW));
    const yOf = v => plotB - (Math.max(0, v) / yCap) * plotH;

    const validPts = [];
    const partialSeg = [];
    rawSeries.forEach((v, i) => {
      const future = Boolean(isDaily && view.partial && i >= Math.ceil(cut) && cut < 24);
      if (future) return;
      const pt = [xOf(i), yOf(v), i, v];
      if (!isDaily && view.partial && i === nPts - 1 && validPts.length) {
        partialSeg.push(validPts[validPts.length - 1], pt);
      } else {
        validPts.push(pt);
      }
    });
    const lineD = validPts.map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const areaD = validPts.length >= 2
      ? `${lineD} L ${validPts[validPts.length - 1][0].toFixed(1)} ${plotB} L ${validPts[0][0].toFixed(1)} ${plotB} Z`
      : '';
    const pkX = xOf(pkIdx), pkY = yOf(pkVal);
    const pkDay = (view.series.days || [])[pkIdx] || {};
    const pkDayTag = (view.series.days || []).length > 7 ? k.shortDate(pkDay.date || '') : (pkDay.weekday || '');
    const pkLbl = isDaily
      ? `${k.pad2(pkIdx)}–${k.pad2(pkIdx + 1)} 点 · ${fmtVal(pkVal)} ${unitWord}`
      : `${pkDayTag} · ${fmtVal(pkVal)} ${unitWord}`;
    const pkAnc = pkX > sw - 150 ? 'end' : pkX < 150 ? 'start' : 'middle';
    const pkTx = pkAnc === 'end' ? pkX - 8 : pkAnc === 'start' ? pkX + 8 : pkX;

    // v2.2 仪器下方双实测槽
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;
    const hasBusy = k.has(view, 'busy_hours') && k.has(view, 'parallel_avg') && Number(m.busy_hours || 0) > 0;

    let bay1K = m.done > 0 ? '累计完工轮次' : '新开轮次';
    let bay1V = m.done > 0 ? `${k.comma(m.done)} 轮` : `${k.comma(m.created)} 轮`;
    let bay1Sub = m.done > 0
      ? (k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通 ${k.pct(m.pass_rate)}` : `新开 ${k.comma(m.created)} 轮`)
      : (view.partial ? '新开任务进行中' : (m.stopped > 0 ? `已停住 ${k.comma(m.stopped)} 轮` : '尚无完成轮次'));
    if (wow && (!hero || hero.key !== 'wow')) {
      const prevLbl = k.prevPeriodLabel(view);
      bay1K = `较${prevLbl}工时`;
      bay1V = k.wowDelta(wow.hours.change);
      bay1Sub = `${prevLbl} ${k.one(wow.hours.last)} 小时`;
    } else if (recs && (!hero || hero.key !== 'records')) {
      const r0 = recs[0];
      const rName = REC_NAME[r0.key] || '单期';
      const rUnit = REC_UNIT[r0.key] || '';
      const rPrev = r0.key === 'hours' ? k.one(r0.previous) : k.comma(r0.previous);
      bay1K = '刷新个人纪录';
      bay1V = recs.length > 1 ? `${rName}等 ${recs.length} 项` : `${rName}创新高`;
      if (isDaily) {
        bay1Sub = `超 ${k.shortDate(r0.previous_date)} 的 ${rPrev} ${rUnit}`.trim();
      } else {
        bay1Sub = `超 ${k.recordWhenText(view, r0.previous_date)}`;
      }
    } else if (nearRecs && (!hero || hero.key !== 'near_records')) {
      const nr = nearRecs[0];
      const nName = REC_NAME[nr.key] || '主力项';
      const nUnit = REC_UNIT[nr.key] || '';
      const nRec = nr.key === 'hours' ? k.one(nr.record) : k.comma(nr.record);
      bay1K = '逼近个人纪录';
      bay1V = `${nName}逼近最高`;
      bay1Sub = `原纪录 ${nRec} ${nUnit}`.trim();
    } else if (hasBusy) {
      bay1K = '有活时长与平均并行';
      bay1V = `${k.one(m.busy_hours)} 小时`;
      bay1Sub = `平均同时 ${k.one(m.parallel_avg)} 个 AI`;
    }

    let bay2K = '折合工作日';
    let bay2V = `${k.one(m.workdays)} 天`;
    let bay2Sub = '按每天 8 小时算';
    if (topics) {
      bay2K = '活跃通道（话题）';
      bay2V = `${k.comma(topics)} 个`;
      bay2Sub = del && (!hero || hero.key !== 'delegation')
        ? `派活占工时 ${k.pct(del.lead_share)}`
        : (isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `共 ${m.active_days} 天有活`);
    } else if (k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0) {
      bay2K = '凌晨 0–7 点通道';
      bay2V = `${k.one(m.night_hours)} 小时`;
      bay2Sub = `占全期 ${k.pct(m.night_hours / Math.max(m.hours, 0.01))}`;
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m27">`,
      `<defs>${k.grainDef('m27-grain', c.ink, 0.025)}${k.hatchDef('m27-hatch', c.scrMuted, 0.35, 8)}</defs>`,
      // 台式金属机壳
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="24" y="24" width="552" height="772" rx="14" fill="#000000" fill-opacity="0.16"/>`,
      `<rect x="18" y="18" width="564" height="784" rx="14" fill="${c.paper}" stroke="${c.ink}" stroke-width="2.4"/>`,
      `<rect x="18" y="18" width="564" height="784" rx="14" fill="url(#m27-grain)"/>`,
      // 四角实体斜槽螺钉
      screw(34, 34, 22, c),
      screw(566, 34, -35, c),
      screw(34, 786, -18, c),
      screw(566, 786, 48, c),
      // 仪器顶部铭牌栏（不满 7 天按真实天数标 ${m.days}D）
      k.text(isDaily ? 'COVEY 台式示波器 · 24H' : `COVEY 台式示波器 · ${m.days}D`, lx + 12, 64, {size: 18, weight: 800, fill: c.ink, width: 255}),
      k.badge(view.label, rx - 12, 40, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, rx: 4, align: 'right', maxW: 235, num: true}).svg,
      `<line x1="${lx}" y1="80" x2="${rx}" y2="80" stroke="${c.rule}" stroke-width="1.6"/>`,

      // 深色凹陷遮光罩（屏外刻横纵档位，读数与挡位一眼分明）
      `<rect x="${hx}" y="${hy}" width="${hw}" height="${hh}" rx="12" fill="${c.hood}" stroke="${c.ink}" stroke-width="2"/>`,
      `<rect x="${sx - 3}" y="${sy - 3}" width="${sw + 6}" height="${sh + 6}" rx="9" fill="#000000" fill-opacity="0.45"/>`,
      // 屏外底缘刻字：单格档位与横轴每格跨度
      k.text(`纵轴 1 格 = ${fmtVal(yDiv)} ${unitWord}`, hx + 22, hy + hh - 16, {size: 13, weight: 700, fill: c.scrMuted, width: 210}),
      k.text(isDaily ? '横轴 1 格 = 6 小时' : `横轴共 ${nPts} 天逐日`, hx + hw - 22, hy + hh - 16, {size: 13, weight: 700, fill: c.scrMuted, anchor: 'end', width: 210}),

      // CRT 示波屏主体
      `<g transform="translate(${sx},${sy})">`,
      `<rect width="${sw}" height="${sh}" rx="8" fill="${c.screen}" stroke="#394039" stroke-width="1.4"/>`,
      k.text(`通道 1 · ${chanName}（${unitWord}）`, 16, 26, {size: 12.5, weight: 700, fill: c.scrMuted, width: 270}),
      k.text(`量程 0–${fmtVal(yCap)} ${unitWord}`, sw - 16, 26, {size: 12.5, weight: 700, fill: c.wave, anchor: 'end', num: true}),
      // 4 等分水平参考线（匹配单格 = yDiv）
      `<line x1="${plotL}" y1="${plotB}" x2="${plotR}" y2="${plotB}" stroke="#445044" stroke-width="1.4"/>`,
      `<line x1="${plotL}" y1="${(plotB - plotH * 0.25).toFixed(1)}" x2="${plotR}" y2="${(plotB - plotH * 0.25).toFixed(1)}" stroke="${c.scrGrid}" stroke-dasharray="2 4"/>`,
      `<line x1="${plotL}" y1="${(plotB - plotH * 0.5).toFixed(1)}" x2="${plotR}" y2="${(plotB - plotH * 0.5).toFixed(1)}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      `<line x1="${plotL}" y1="${(plotB - plotH * 0.75).toFixed(1)}" x2="${plotR}" y2="${(plotB - plotH * 0.75).toFixed(1)}" stroke="${c.scrGrid}" stroke-dasharray="2 4"/>`,
      `<line x1="${plotL}" y1="${plotT}" x2="${plotR}" y2="${plotT}" stroke="${c.scrGrid}" stroke-dasharray="3 4"/>`,
      k.text(fmtVal(yCap), plotL - 8, plotT + 4, {size: 11.5, fill: c.scrMuted, anchor: 'end', mono: true}),
      k.text(fmtVal(yCap / 2), plotL - 8, (plotT + plotB) / 2 + 4, {size: 11.5, fill: c.scrMuted, anchor: 'end', mono: true}),
      k.text('0', plotL - 8, plotB + 4, {size: 11.5, fill: c.scrMuted, anchor: 'end', mono: true}),
    ];

    if (isDaily) {
      [6, 12, 18].forEach(hr => {
        const vx = plotL + (hr / 24) * plotW;
        out.push(`<line x1="${vx.toFixed(1)}" y1="${plotT}" x2="${vx.toFixed(1)}" y2="${plotB}" stroke="${c.scrGrid}" stroke-dasharray="2 4"/>`);
      });
    }
    if (isDaily && view.partial && cut < 24) {
      const cutX = plotL + (Math.min(24, Math.ceil(cut)) / 24) * plotW;
      if (plotR > cutX + 2) {
        out.push(`<rect x="${cutX.toFixed(1)}" y="${plotT}" width="${(plotR - cutX).toFixed(1)}" height="${plotH}" fill="url(#m27-hatch)"/>`);
      }
    }
    if (areaD) out.push(`<path d="${areaD}" fill="${c.wave}" fill-opacity="0.16"/>`);
    if (lineD) out.push(`<path d="${lineD}" fill="none" stroke="${c.wave}" stroke-width="2.8" stroke-linejoin="round" stroke-linecap="round"/>`);
    if (partialSeg.length === 2) {
      out.push(
        `<line x1="${partialSeg[0][0].toFixed(1)}" y1="${partialSeg[0][1].toFixed(1)}" x2="${partialSeg[1][0].toFixed(1)}" y2="${partialSeg[1][1].toFixed(1)}" stroke="${c.wave}" stroke-width="2.4" stroke-dasharray="5 4"/>`,
        `<circle cx="${partialSeg[1][0].toFixed(1)}" cy="${partialSeg[1][1].toFixed(1)}" r="4.2" fill="${c.screen}" stroke="${c.wave}" stroke-width="2"/>`,
      );
    }
    validPts.forEach(p => {
      out.push(`<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${p[2] === pkIdx ? 4.5 : 2.3}" fill="${p[2] === pkIdx ? c.env : c.wave}"/>`);
    });
    if (pkVal > 0) {
      out.push(
        `<line x1="${pkX.toFixed(1)}" y1="${plotT}" x2="${pkX.toFixed(1)}" y2="${plotB}" stroke="${c.env}" stroke-opacity="0.7" stroke-width="1.2" stroke-dasharray="3 3"/>`,
        k.text(pkLbl, pkTx.toFixed(1), Math.max(plotT + 14, pkY - 10).toFixed(1), {size: 12.5, weight: 700, fill: c.env, anchor: pkAnc, halo: c.screen, haloWidth: 4}),
      );
    }
    if (isDaily) {
      [[0, 'start', '00 点'], [6, 'middle', '06 点'], [12, 'middle', '12 点'], [18, 'middle', '18 点'], [24, 'end', '24 点']].forEach(([hr, anc, lbl]) => {
        const tx = plotL + (hr / 24) * plotW;
        out.push(k.text(lbl, tx.toFixed(1), sh - 14, {size: 12, fill: c.scrMuted, anchor: anc, mono: true}));
      });
    } else {
      const days = view.series.days || [];
      if (days.length > 7) {
        // 30 / 90 / 全部多日波形保持原样，横轴等距标 5 个 MM.DD 刻度防叠字
        const n = days.length;
        const tickIdxs = [...new Set([0, Math.round((n - 1) / 4), Math.round((n - 1) / 2), Math.round((3 * (n - 1)) / 4), n - 1])];
        tickIdxs.forEach(idx => {
          const d = days[idx] || {};
          const anc = idx === 0 ? 'start' : idx === n - 1 ? 'end' : 'middle';
          const lbl = view.partial && idx === n - 1 ? `${k.shortDate(d.date || '')}*` : k.shortDate(d.date || '');
          out.push(k.text(lbl, xOf(idx).toFixed(1), sh - 14, {size: 11.5, weight: 600, fill: c.scrMuted, anchor: anc, mono: true}));
        });
      } else {
        days.forEach((d, idx) => {
          const anc = days.length === 1 ? 'middle' : idx === 0 ? 'start' : idx === days.length - 1 ? 'end' : 'middle';
          const lbl = view.partial && idx === days.length - 1 ? `${d.weekday}*` : d.weekday;
          out.push(k.text(lbl, xOf(idx).toFixed(1), sh - 14, {size: 12, weight: 600, fill: c.scrMuted, anchor: anc}));
        });
      }
    }
    out.push('</g>');

    // 下部硬件操控台：左数字读数区（看点换核时以当前看点为主数）+ 右双机械旋钮
    out.push(
      k.text(hero ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label) : '实测累计工时', lx, 448, {size: 14, weight: 700, fill: c.muted, width: 294}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx - 2, 516, {
        size: 56, unitSize: 21, weight: 900, unitWeight: 700, fill: c.ink, width: 294, track: -2, dx: 8,
      }),
      k.lines(hero ? (hero.sub || k.headline(view)) : k.headline(view), lx, 558, 22, {size: 16.5, weight: 700, fill: c.band, width: 294, maxLines: 2}),
      // 双物理旋钮（按通道口径匹配满刻度，避免切换轮次/句数后旋钮顶满；工时保持原 /50 刻度）
      knob(
        404, 496, 30,
        -130 + Math.min(1, yDiv / (metricKey === 'hours' ? 50 : (metricKey === 'peak' ? 10 : (metricKey === 'night' ? 20 : 250)))) * 220,
        '纵轴每格', `${fmtVal(yDiv)} ${unitWord}`, c, k,
      ),
      knob(
        504, 496, 30,
        -130 + (k.has(view, 'peak') ? Math.min(1, m.peak / 24) * 220 : (isDaily ? (k.activeHours(view) / 24) * 220 : 110)),
        k.has(view, 'peak') ? '同时峰值' : (isDaily ? '有活钟点' : '活跃天数'),
        k.has(view, 'peak') ? `${m.peak} 个 AI` : (isDaily ? `${k.activeHours(view)} 个` : `${m.active_days} 天`),
        c, k,
      ),
    );

    // 底部双实测参数窗（替代三栏模板）
    const bayY = 610, bayH = 98, bayW = (span - 16) / 2;
    [
      {x: lx, k: bay1K, v: bay1V, sub: bay1Sub, hi: true},
      {x: lx + bayW + 16, k: bay2K, v: bay2V, sub: bay2Sub, hi: false},
    ].forEach(b => {
      out.push(
        `<rect x="${b.x.toFixed(1)}" y="${bayY}" width="${bayW.toFixed(1)}" height="${bayH}" rx="6" fill="#FFFFFF" fill-opacity="0.58" stroke="${c.rule}" stroke-width="1.4"/>`,
        k.text(b.k, (b.x + 14).toFixed(1), bayY + 26, {size: 13, weight: 700, fill: c.muted, width: bayW - 28}),
        k.text(b.v, (b.x + 14).toFixed(1), bayY + 60, {size: 25, weight: 900, fill: b.hi ? c.band : c.ink, width: bayW - 28, num: true}),
        k.text(b.sub, (b.x + 14).toFixed(1), bayY + 84, {size: 13, weight: 600, fill: c.muted, width: bayW - 28, num: true}),
      );
    });

    // 机身底部铭牌与私章
    out.push(
      `<line x1="${lx}" y1="726" x2="${rx}" y2="726" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.seal(view.owner, lx + 10, 738, 34, c.ink),
      k.text(hidden ? '匿名仪器面板' : view.owner.name, lx + 54, 762, {size: 19, weight: 700, fill: c.ink, width: 205}),
      k.text(cutTxt || k.toolsLine(view) || `${view.date_key} 实测`, rx - 10, 762, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 245, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m27', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
