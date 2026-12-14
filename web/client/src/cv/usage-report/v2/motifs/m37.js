// m37 换班线：瑞士双色交织织带图，展示模型按每日新开轮次的交替领跑与全期领跑色带（平手平排，断档断带）。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '印青朱带',
      paper: '#F1F5FA',
      ink: '#142033',
      muted: '#465469',
      accent: '#B32B1D',
      band: '#142033',
      band_ink: '#F1F5FA',
      lineA: '#1B469B',
      lineA_ink: '#FFFFFF',
      lineB: '#B32B1D',
      lineB_ink: '#FFFFFF',
      other: '#637082',
      rule: '#C9D3E0',
      chip: '#E5ECF5',
    },
    {
      name: '亚麻松墨',
      paper: '#F6F1E7',
      ink: '#1C211D',
      muted: '#4E574E',
      accent: '#A63420',
      band: '#1C211D',
      band_ink: '#F6F1E7',
      lineA: '#1E5643',
      lineA_ink: '#FAF7F0',
      lineB: '#A63420',
      lineB_ink: '#FAF7F0',
      other: '#6B675E',
      rule: '#D8CFC0',
      chip: '#ECE5D7',
    },
  ];

  function shortModel(name) {
    const s = String(name || '').trim();
    return s || '其他模型';
  }

  function pickFocus(view, ms, mSeries) {
    const days = Array.isArray(mSeries.days) ? mSeries.days : [];
    const weeks = Array.isArray(mSeries.weeks) ? mSeries.weeks : [];
    const names = Array.isArray(mSeries.names) ? mSeries.names : [];
    const swaps = Array.isArray(ms.swaps) ? ms.swaps : [];

    // 1. 优先聚焦最近一段 2–4 天紧凑交替换班窗口（alternation 完整落入窗口才用）
    if (ms.alternation && ms.alternation.since && ms.alternation.until && days.length) {
      const i0 = days.findIndex(d => d && d.date === ms.alternation.since);
      const i1 = days.findIndex(d => d && d.date === ms.alternation.until);
      if (i0 >= 0 && i1 >= i0 && (i1 - i0) <= 3) {
        const slice = days.slice(i0, i1 + 1);
        const sw0 = ms.alternation.swaps && ms.alternation.swaps[0];
        const mA = (sw0 && sw0.from) || names[0] || '';
        const mB = (sw0 && sw0.to) || names[1] || '';
        if (slice.length >= 2 && mA && mB && mA !== mB) {
          return {mode: 'days', cols: slice, startIdx: i0, endIdx: i0 + slice.length - 1, modelA: mA, modelB: mB, isAlt: true};
        }
      }
    }

    // 2. 其次聚焦最后一次换手前后 3 天
    if (swaps.length && days.length) {
      const sw = swaps[swaps.length - 1];
      const idx = days.findIndex(d => d && d.date === sw.date);
      if (idx >= 0) {
        const s = Math.max(0, Math.min(days.length - 3, idx - 1));
        const e = Math.min(days.length, s + 3);
        const slice = days.slice(s, e);
        if (slice.length >= 2 && sw.from && sw.to && sw.from !== sw.to) {
          return {mode: 'days', cols: slice, startIdx: s, endIdx: e - 1, modelA: sw.from, modelB: sw.to, isAlt: false};
        }
      }
    }

    // 3. 无逐日换手时，按完整周变化展示前两名模型走势
    const mA = names[0] || (ms.current && ms.current.name) || '主力模型';
    const mB = names[1] || (ms.week_shift && ms.week_shift.name !== mA ? ms.week_shift.name : '次主力模型');
    if (weeks.length >= 2) {
      const slice = weeks.slice(-Math.min(4, weeks.length));
      return {mode: 'weeks', cols: slice, startIdx: Math.max(0, weeks.length - slice.length), endIdx: weeks.length - 1, modelA: mA, modelB: mB, isAlt: false};
    }
    const tail = days.slice(-Math.min(3, days.length));
    return {mode: 'days', cols: tail, startIdx: Math.max(0, days.length - tail.length), endIdx: days.length - 1, modelA: mA, modelB: mB, isAlt: false};
  }

  function ribbonPath(pts) {
    if (!pts || pts.length < 2) return '';
    let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const mid = (x1 + x2) / 2;
      d += ` C ${mid.toFixed(1)} ${y1.toFixed(1)}, ${mid.toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
    }
    return d;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 44, rx = W - 44, span = rx - lx;
    const ms = (k.has(view, 'model_shifts') && m.model_shifts) || {};
    const mSeries = (view.series && view.series.models) || {names: [], days: [], weeks: []};
    const focus = pickFocus(view, ms, mSeries);
    const modelA = shortModel(focus.modelA);
    const modelB = shortModel(focus.modelB);
    const leadDays = ms.lead_days || {};

    const crossYear = k.isCrossYear(view.since, view.until);
    const fmtDate = iso => (crossYear ? k.fullDate(iso) : k.shortDate(iso));

    // 依据真实数据生成大标题（只写实测，不猜测原因）
    let headL1 = `${modelA} 与 ${modelB}，`;
    let headL2 = '这阵子轮流领跑。';
    if (focus.isAlt && ms.alternation && Array.isArray(ms.alternation.swaps)) {
      const diffs = ms.alternation.swaps
        .map(sw => (Array.isArray(sw.rounds) && sw.rounds.length >= 2 ? Math.abs(Number(sw.rounds[0]) - Number(sw.rounds[1])) : null))
        .filter(v => v != null && v > 0);
      const minDiff = diffs.length ? Math.min(...diffs) : null;
      if (minDiff != null && minDiff <= 30) {
        headL1 = k.spaced(`只差 ${k.comma(minDiff)} 轮，`);
        headL2 = '又换了第一。';
      } else {
        headL1 = k.spaced(`${focus.cols.length} 天里，`);
        headL2 = '换了两回第一。';
      }
    } else if (ms.current && Array.isArray(ms.swaps) && ms.swaps.length && ms.swaps[ms.swaps.length - 1].date === ms.current.since) {
      headL1 = k.spaced(`从 ${fmtDate(ms.current.since)} 起，`);
      headL2 = k.spaced(`${ms.current.name} 一直排第一。`);
    } else if (ms.week_shift) {
      const ws = ms.week_shift;
      headL1 = k.spaced(`${ws.name} 的份额，`);
      headL2 = k.spaced(`从 ${k.pct(ws.from.share)} 变到 ${k.pct(ws.to.share)}。`);
    }

    // 计算双织带列坐标与纵向次序（平手并排，缺数断带）
    const cols = focus.cols;
    const colCount = Math.max(2, cols.length);
    const padX = colCount <= 3 ? 66 : 46;
    const stepX = colCount > 1 ? (span - padX * 2) / (colCount - 1) : 0;
    const topY = 304, botY = 414, midY = 359;
    const ribbonW = colCount <= 3 ? 56 : 48;

    const colData = cols.map((item, i) => {
      const cx = lx + padX + i * stepX;
      const rMap = item && item.rounds && typeof item.rounds === 'object' ? item.rounds : null;
      const vA = rMap ? Number(rMap[modelA] || 0) : null;
      const vB = rMap ? Number(rMap[modelB] || 0) : null;
      const lbl = focus.mode === 'weeks' ? fmtDate(item.since) : fmtDate(item.date);
      let yA = topY, yB = botY, tied = false;
      if (vA != null && vB != null) {
        if (vA > vB) { yA = topY; yB = botY; }
        else if (vB > vA) { yA = botY; yB = topY; }
        else { yA = topY + 24; yB = botY - 24; tied = true; }
      }
      return {cx, lbl, vA, vB, yA, yB, tied, missing: rMap === null};
    });

    // 把有效连续段分段绘制（遇到 rounds === null 自动断带不硬连）
    const segsA = [], segsB = [];
    let curA = [], curB = [];
    colData.forEach(cd => {
      if (cd.missing) {
        if (curA.length) { segsA.push(curA); curA = []; }
        if (curB.length) { segsB.push(curB); curB = []; }
      } else {
        curA.push([cd.cx, cd.yA]);
        curB.push([cd.cx, cd.yB]);
      }
    });
    if (curA.length) segsA.push(curA);
    if (curB.length) segsB.push(curB);

    // 延伸首尾触边，使织带饱满横贯画面
    const extendSeg = seg => {
      if (seg.length < 2) return seg;
      const left = [0, seg[0][1]];
      const right = [W, seg[seg.length - 1][1]];
      return [left, ...seg, right];
    };

    const ribbonSvg = [];
    // 背景细垂线与日期标签
    colData.forEach(cd => {
      ribbonSvg.push(
        k.text(cd.lbl, cd.cx.toFixed(1), 234, {size: 17, weight: 800, fill: c.ink, anchor: 'middle', mono: true}),
        `<line x1="${cd.cx.toFixed(1)}" y1="246" x2="${cd.cx.toFixed(1)}" y2="462" stroke="${c.rule}" stroke-width="1.2"/>`,
      );
      if (cd.missing) {
        ribbonSvg.push(k.text('缺记录', cd.cx.toFixed(1), midY + 5, {size: 13, weight: 700, fill: c.muted, anchor: 'middle'}));
      }
    });

    // 先画 B 带，再以纸底色留缝，最后画 A 带，做出真实印刷编织交错感（零渐变）
    segsB.forEach(seg => {
      const ext = extendSeg(seg);
      if (ext.length >= 2) {
        ribbonSvg.push(`<path d="${ribbonPath(ext)}" fill="none" stroke="${c.lineB}" stroke-width="${ribbonW}" stroke-linecap="butt" stroke-linejoin="round"/>`);
      }
    });
    segsA.forEach(seg => {
      const ext = extendSeg(seg);
      if (ext.length >= 2) {
        ribbonSvg.push(
          `<path d="${ribbonPath(ext)}" fill="none" stroke="${c.paper}" stroke-width="${ribbonW + 14}" stroke-linecap="butt" stroke-linejoin="round"/>`,
          `<path d="${ribbonPath(ext)}" fill="none" stroke="${c.lineA}" stroke-width="${ribbonW}" stroke-linecap="butt" stroke-linejoin="round"/>`,
        );
      }
    });

    // 带内印实测新开轮数与色盲友好几何标（A 方点 ■，B 圆点 ●）
    const numFs = colCount <= 3 ? 25 : 21;
    colData.forEach(cd => {
      if (cd.missing) return;
      const drawTag = (val, y, inkCol, shape) => {
        const txt = k.comma(val);
        const tw = k.measure(txt, numFs);
        const markW = 14;
        const startX = cd.cx - (tw + markW) / 2;
        if (shape === 'sq') {
          ribbonSvg.push(`<rect x="${startX.toFixed(1)}" y="${(y - 5).toFixed(1)}" width="9" height="9" fill="${inkCol}"/>`);
        } else {
          ribbonSvg.push(`<circle cx="${(startX + 4.5).toFixed(1)}" cy="${(y - 0.5).toFixed(1)}" r="4.8" fill="${inkCol}"/>`);
        }
        ribbonSvg.push(k.text(txt, (startX + markW).toFixed(1), (y + numFs * 0.34).toFixed(1), {
          size: numFs, weight: 900, fill: inkCol, num: true, width: colCount <= 3 ? 115 : 88,
        }));
      };
      drawTag(cd.vA, cd.yA, c.lineA_ink, 'sq');
      drawTag(cd.vB, cd.yB, c.lineB_ink, 'dot');
    });

    // 全期领跑色带（≤75 天按日画，超长周期 90/180/365 天按周或合段，保证永不越界、每格可辨）
    const rawDays = Array.isArray(mSeries.days) ? mSeries.days : [];
    const useWeeksStrip = focus.mode === 'weeks' || rawDays.length > 75;
    let stripItems = [];
    let stripHighlight = [focus.startIdx, focus.endIdx];
    let stripLabel = '每天新开轮次最多的模型';
    if (!useWeeksStrip && rawDays.length) {
      stripItems = rawDays.map(d => ({lead: d.lead, missing: d.rounds === null, date: d.date}));
    } else {
      const wks = Array.isArray(mSeries.weeks) && mSeries.weeks.length ? mSeries.weeks : [];
      if (wks.length) {
        const maxTiles = 52;
        const step = wks.length > maxTiles ? Math.ceil(wks.length / maxTiles) : 1;
        for (let i = 0; i < wks.length; i += step) {
          const seg = wks.slice(i, i + step);
          const counts = {};
          seg.forEach(w => { if (w && w.lead) counts[w.lead] = (counts[w.lead] || 0) + 1; });
          const top = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0] || null;
          stripItems.push({lead: top, missing: false, date: seg[0].since});
        }
        stripLabel = step > 1 ? `每 ${step} 周新开轮次最多的模型` : '每周新开轮次最多的模型';
        if (focus.mode === 'days' && rawDays.length) {
          const sRatio = focus.startIdx / Math.max(1, rawDays.length);
          const eRatio = focus.endIdx / Math.max(1, rawDays.length);
          stripHighlight = [Math.floor(sRatio * stripItems.length), Math.min(stripItems.length - 1, Math.floor(eRatio * stripItems.length))];
        } else {
          stripHighlight = [Math.floor(focus.startIdx / step), Math.min(stripItems.length - 1, Math.floor(focus.endIdx / step))];
        }
      } else if (rawDays.length) {
        const step = Math.max(7, Math.ceil(rawDays.length / 52));
        for (let i = 0; i < rawDays.length; i += step) {
          const seg = rawDays.slice(i, i + step);
          const counts = {};
          let valid = 0;
          seg.forEach(d => {
            if (d && d.rounds !== null) {
              valid += 1;
              if (d.lead) counts[d.lead] = (counts[d.lead] || 0) + 1;
            }
          });
          const top = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0] || null;
          stripItems.push({lead: top, missing: valid === 0, date: seg[0].date});
        }
        stripLabel = step === 7 ? '每周新开轮次最多的模型' : `每 ${step} 天新开轮次最多的模型`;
        stripHighlight = [
          Math.floor(focus.startIdx / step),
          Math.min(stripItems.length - 1, Math.floor(focus.endIdx / step)),
        ];
      }
    }

    const stripY = 618, stripH = 38;
    const stripSvg = [];
    if (stripItems.length) {
      const gap = stripItems.length > 40 ? 1.5 : 2.5;
      const tileW = Math.max(3, (span - gap * (stripItems.length - 1)) / stripItems.length);
      stripItems.forEach((it, idx) => {
        const tx = lx + idx * (tileW + gap);
        if (it.missing) {
          stripSvg.push(`<rect x="${tx.toFixed(1)}" y="${stripY}" width="${tileW.toFixed(1)}" height="${stripH}" fill="none" stroke="${c.rule}" stroke-width="1" stroke-dasharray="2 2"/>`);
        } else {
          const isA = it.lead === modelA;
          const isB = it.lead === modelB;
          const fill = isA ? c.lineA : (isB ? c.lineB : c.other);
          stripSvg.push(`<rect x="${tx.toFixed(1)}" y="${stripY}" width="${tileW.toFixed(1)}" height="${stripH}" fill="${fill}"/>`);
          if (isB && tileW >= 5.5) {
            stripSvg.push(`<circle cx="${(tx + tileW / 2).toFixed(1)}" cy="${stripY + 8}" r="1.7" fill="${c.lineB_ink}" fill-opacity="0.9"/>`);
          }
        }
      });
      const hi0 = Math.max(0, Math.min(stripItems.length - 1, stripHighlight[0]));
      const hi1 = Math.max(hi0, Math.min(stripItems.length - 1, stripHighlight[1]));
      const bx = lx + hi0 * (tileW + gap) - 3;
      const bw = (hi1 - hi0 + 1) * tileW + (hi1 - hi0) * gap + 6;
      stripSvg.push(`<rect x="${bx.toFixed(1)}" y="${stripY - 4}" width="${bw.toFixed(1)}" height="${stripH + 8}" fill="none" stroke="${c.ink}" stroke-width="2.4" rx="2"/>`);
    }

    // 图例与领跑天数
    const aDays = Number(leadDays[modelA] || 0);
    const bDays = Number(leadDays[modelB] || 0);
    const legA = aDays > 0 ? `${modelA}（领跑 ${aDays} 天）` : modelA;
    const legB = bDays > 0 ? `${modelB}（领跑 ${bDays} 天）` : modelB;

    // 底部首见信息或去重辅证
    const firstNew = Array.isArray(ms.first_seen) ? ms.first_seen.find(f => f && f.in_period && f.name === modelB) || ms.first_seen.find(f => f && f.in_period) : null;
    const footNote = firstNew
      ? k.spaced(`${firstNew.name} 首见于 ${fmtDate(firstNew.date)}（当日 ${k.comma(firstNew.rounds)} 轮）`)
      : k.spaced(`全期共发生 ${Array.isArray(ms.swaps) ? ms.swaps.length : 0} 次单日领跑换手`);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m37">`,
      `<defs>${k.grainDef('m37-grain', c.ink, 0.024)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m37-grain)"/>`,

      // 顶栏眉
      k.text('COVEY 换班线', lx, 50, {size: 14, weight: 800, fill: c.ink, track: 0.6}),
      k.text(view.label, rx, 50, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 350, num: true}),
      `<line x1="${lx}" y1="66" x2="${rx}" y2="66" stroke="${c.ink}" stroke-width="1.6"/>`,

      // 大标题
      k.text(headL1, lx, 126, {size: 42, weight: 900, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headL2, lx, 178, {size: 42, weight: 900, fill: c.ink, family: k.SERIF, width: span}),

      // 双色编织换班主图
      ...ribbonSvg,

      // 图例（方点 A / 圆点 B）
      `<rect x="${lx}" y="492" width="14" height="14" fill="${c.lineA}"/>`,
      k.text(legA, lx + 22, 505, {size: 15.5, weight: 800, fill: c.ink, width: 224, num: true}),
      `<circle cx="${lx + 270}" cy="499" r="7.5" fill="${c.lineB}"/>`,
      k.text(legB, lx + 286, 505, {size: 15.5, weight: 800, fill: c.ink, width: 224, num: true}),
      k.text('按每天新开轮次排，多的在上面；条宽不代表数量。', lx, 538, {size: 14, weight: 600, fill: c.muted, width: span}),

      // 全期色带区
      `<line x1="${lx}" y1="564" x2="${rx}" y2="564" stroke="${c.rule}" stroke-width="1.3"/>`,
      k.text(stripLabel, lx, 598, {size: 15, weight: 800, fill: c.ink, width: 320}),
      `<rect x="${rx - 108}" y="586" width="12" height="12" fill="${c.other}"/>`,
      k.text('其他 / 并列', rx, 598, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end'}),
      ...stripSvg,
      k.text(footNote, lx, 688, {size: 14, weight: 700, fill: c.muted, width: span, num: true}),

      // 底栏署名与私章
      `<line x1="${lx}" y1="714" x2="${rx}" y2="714" stroke="${c.ink}" stroke-width="1.4"/>`,
      k.text(k.smartDateRange(view.since, view.until), lx, 754, {size: 14, weight: 700, fill: c.ink, mono: true, width: 230}),
      k.text(cutTxt || '模型换班实测记录', lx, 778, {size: 12.5, weight: 600, fill: c.muted, width: 250}),
      k.text(hidden ? '匿名记录' : view.owner.name, rx - 54, 762, {size: 17.5, weight: 800, fill: c.ink, anchor: 'end', width: 175}),
      k.seal(view.owner, rx - 42, 734, 42, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m37', render, {
    palettes: PALETTES,
    heroFamilies: ['model'],
    requires: ['model_shifts'],
    minDays: 7,
    series: 'data',
  });
})(typeof window !== 'undefined' ? window : globalThis);
