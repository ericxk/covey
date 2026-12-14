// m19 折叠早报：暖新闻纸中缝折痕 + 睡后交付头版大标题 + 报纸「作息气象台」24 小时气温曲线。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '新闻纸黑墨', paper: '#F0ECE2', box: '#F8F5EE', ink: '#1B1917', muted: '#544E45', accent: '#B53322', band: '#1B1917', band_ink: '#F0ECE2', bar2: '#7C756A', rule: '#BEB8AA', crease: '#DDD6C7'},
    {name: '晨刊青墨', paper: '#ECF0EA', box: '#F6F8F4', ink: '#172A24', muted: '#495C55', accent: '#B84522', band: '#172A24', band_ink: '#ECF0EA', bar2: '#667B72', rule: '#B5C2BC', crease: '#D5DFD8'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const lx = 34, rx = 566, span = rx - lx;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cut = k.cutoffHour(view).decimal;
    const cutTxt = k.cutoffText(view);
    const hourly = view.series.hourly || new Array(24).fill(0);
    const hotHr = m.hot_hour != null ? Number(m.hot_hour) : hourly.reduce((b, v, i) => (v > hourly[b] ? i : b), 0);
    const hotVal = Number(hourly[hotHr] || 0);
    const hasNight = k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0;
    const nightRatio = m.hours > 0 ? Number(m.night_hours || 0) / Number(m.hours || 1) : 0;

    // 优先读 v2.2 睡后交付字段（sleep / sleeps；校验时刻为非空字符串），缺字段优雅退回 v2.1 凌晨 0–7 点 + 双峰值对比发现
    const sleep = isDaily && m.sleep && k.has(view, 'sleep')
      && typeof m.sleep.from === 'string' && m.sleep.from.trim()
      && typeof m.sleep.to === 'string' && m.sleep.to.trim()
      && Number(m.sleep.ai_hours || 0) >= 1 && Number(m.sleep.away_hours || 0) >= 3
      ? m.sleep
      : null;
    const sleeps = !isDaily && Array.isArray(m.sleeps) && m.sleeps.length > 0 && k.has(view, 'sleep')
      ? m.sleeps.filter(s => s && Number(s.ai_hours || 0) > 0)
      : null;

    let headTitle = '';
    let headSub = '';
    let bigLabel = '';
    let bigVal = '';
    let bigUnit = '小时';
    let bigSub = '';
    const dispatchLines = [];

    if (sleep) {
      const mult = sleep.away_hours > 0 ? sleep.ai_hours / sleep.away_hours : 0;
      const sleepTopics = Math.round(Number(sleep.topics || 0));
      const sleepDone = Math.round(Number(sleep.done || 0));
      headTitle = sleepTopics > 0
        ? `${sleep.from} 下线后，${sleepTopics} 个话题连夜交活`
        : `${sleep.from} 下线后，AI 连夜跑了 ${k.one(sleep.ai_hours)} 小时`;
      headSub = `你离开 ${k.one(sleep.away_hours)} 小时，AI 替你干了 ${k.one(sleep.ai_hours)} 小时（${k.one(mult)} 倍），到 ${sleep.to} 回来直接收稿。`;
      bigLabel = `睡后交付（${sleep.from}–${sleep.to}）`;
      bigVal = k.one(sleep.ai_hours);
      bigSub = sleepTopics > 0 && sleepDone > 0
        ? `交活 ${sleepTopics} 个话题 · 做完 ${k.comma(sleepDone)} 轮`
        : (sleepDone > 0
          ? `连夜做完 ${k.comma(sleepDone)} 轮`
          : `离席 ${k.one(sleep.away_hours)} 小时 · 持续推进`);
      dispatchLines.push(sleepDone > 0
        ? `你于 ${sleep.from} 发出睡前最后一句，至 ${sleep.to} 回归期间，AI 累计完成 ${k.comma(sleepDone)} 轮。`
        : `你于 ${sleep.from} 发出睡前最后一句，至 ${sleep.to} 回归期间，AI 连夜运行了 ${k.one(sleep.ai_hours)} 小时。`);
      dispatchLines.push(`全天共运行 ${k.one(m.hours)} 小时，${k.pad2(hotHr)} 点档最忙（${k.one(hotVal)} 小时）。`);
    } else if (sleeps && sleeps.length) {
      const sumAi = sleeps.reduce((a, s) => a + Number(s.ai_hours || 0), 0);
      const bestS = sleeps.reduce((b, s) => (Number(s.ai_hours || 0) > Number(b.ai_hours || 0) ? s : b), sleeps[0]);
      const bestFrom = typeof bestS.from === 'string' && bestS.from.trim() ? bestS.from.trim() : '';
      const bestDate = typeof bestS.date === 'string' && bestS.date.trim()
        ? `${bestS.date.trim().replace(/^\d{4}-/, '').replace(/-/g, '.')} 晚`
        : '最猛一晚';
      const bestWhen = bestFrom ? `${bestFrom} 下线后` : `${bestDate}睡后`;
      const bestTopics = Math.round(Number(bestS.topics || 0));
      const bestDone = Math.round(Number(bestS.done || 0));
      const bestTail = bestTopics > 0
        ? `${bestTopics} 个话题连夜交稿`
        : (bestDone > 0 ? `连夜跑完 ${k.comma(bestDone)} 轮` : '连夜持续推进');
      const bestNote = bestTopics > 0
        ? `交活 ${bestTopics} 个话题`
        : (bestDone > 0 ? `做完 ${k.comma(bestDone)} 轮` : '连夜交付');
      headTitle = `${sleeps.length} 晚睡后交付，累计跑完 ${k.one(sumAi)} 小时`;
      headSub = `最猛一晚 ${bestWhen} AI 干了 ${k.one(bestS.ai_hours)} 小时，${bestTail}。`;
      bigLabel = `${sleeps.length} 晚睡后 AI 工时`;
      bigVal = k.one(sumAi);
      bigSub = `单晚最高 ${k.one(bestS.ai_hours)} 小时 · 全期 ${k.one(m.hours)} 小时`;
      dispatchLines.push(`近 ${m.days} 天里 ${sleeps.length} 晚均有睡后交付，单晚最高 ${k.one(bestS.ai_hours)} 小时（${bestNote}）。`);
      if (k.has(view, 'peak') && m.peak_at) {
        const bdNote = m.best_day ? `，累计最久在 ${m.best_day.weekday}（${k.one(m.best_day.hours)} 小时）` : '';
        dispatchLines.push(`同时运行峰值 ${m.peak} 个（${m.peak_at}）${bdNote}。`);
      }
    } else if (hasNight) {
      // v2.1 退路：讲真实可核对的凌晨工时与双峰对比（绝不写“无人值守”）
      if (isDaily) {
        headTitle = `凌晨 0–7 点跑了 ${k.one(m.night_hours)} 小时`;
        headSub = `全天累计 ${k.one(m.hours)} 小时，最忙在 ${k.pad2(hotHr)}–${k.pad2(hotHr + 1)} 点（${k.one(hotVal)} 小时）${k.has(view, 'peak') ? `，${m.peak_at} 同时冲到 ${m.peak} 个 AI` : ''}。`;
      } else {
        const bd = m.best_day || null;
        const pkAtDay = String(m.peak_at || '').slice(0, 2);
        const splitPeak = Boolean(bd && k.has(view, 'peak') && pkAtDay && pkAtDay !== bd.weekday);
        headTitle = splitPeak
          ? k.spaced(`${pkAtDay} 同时最多，${bd.weekday}干得最久`)
          : `${m.night_days} 个凌晨有活，0–7 点跑了 ${k.one(m.night_hours)} 小时`;
        headSub = splitPeak
          ? `最高同时运行 ${m.peak} 个（${m.peak_at}），${bd.weekday}单日累计 ${k.one(bd.hours)} 小时；0–7 点占全期 ${k.pct(nightRatio)}。`
          : (bd
            ? `全期累计 ${k.one(m.hours)} 小时，${bd.weekday}单日最高 ${k.one(bd.hours)} 小时。`
            : `全期累计 ${k.one(m.hours)} 小时，0–7 点占全期 ${k.pct(nightRatio)}。`);
      }
      bigLabel = '凌晨 0–7 点累计';
      bigVal = k.one(m.night_hours);
      bigSub = `占全期 ${k.pct(nightRatio)} · 总计 ${k.one(m.hours)} 小时`;
      dispatchLines.push(`本期 0–7 点累计运行 ${k.one(m.night_hours)} 小时，完成任务 ${k.comma(m.done)} 轮${k.has(view, 'pass_rate') ? `（占比 ${k.pct(m.pass_rate)}）` : ''}。`);
      const tl = k.toolsLine(view);
      if (tl) dispatchLines.push(`工具分工：${tl}。`);
    } else {
      headTitle = k.headline(view);
      headSub = k.subline(view);
      bigLabel = isDaily ? '全天累计工时' : `近 ${m.days} 天累计工时`;
      bigVal = k.one(m.hours);
      bigSub = m.done > 0
        ? `折合 ${k.one(m.workdays)} 个工作日 · 做完 ${k.comma(m.done)} 轮`
        : `折合 ${k.one(m.workdays)} 个工作日 · 新开 ${k.comma(m.created)} 轮`;
      dispatchLines.push(`本期最忙钟点为 ${k.pad2(hotHr)}–${k.pad2(hotHr + 1)} 点，单小时累计 ${k.one(hotVal)} 小时。`);
      const tl = k.toolsLine(view);
      if (tl) dispatchLines.push(`主力搭档：${tl}。`);
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m19">`,
      `<defs>${k.grainDef('m19-grain', c.ink, 0.036)}${k.hatchDef('m19-hatch', c.ink, 0.4, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m19-grain)"/>`,
      // 实体折叠早报中缝竖折痕（一暗一亮折叠线，视觉可感又不压字）
      `<rect x="297" y="0" width="6" height="${H}" fill="${c.crease}" fill-opacity="0.55"/>`,
      `<line x1="300" y1="0" x2="300" y2="${H}" stroke="#FFFFFF" stroke-opacity="0.55" stroke-width="1"/>`,
      // 经典粗细双线报头
      `<rect x="${lx}" y="22" width="${span}" height="4.5" fill="${c.ink}"/>`,
      k.text(isDaily ? 'COVEY 早报' : 'COVEY 周末早报', W / 2, 70, {size: 38, weight: 800, fill: c.ink, family: k.SERIF, anchor: 'middle', track: 5}),
      `<line x1="${lx}" y1="84" x2="${rx}" y2="84" stroke="${c.ink}" stroke-width="1"/>`,
      k.text(isDaily ? view.until : `${view.since} – ${k.shortDate(view.until)}`, lx, 104, {size: 13.5, weight: 700, fill: c.ink, mono: true}),
      k.text(hidden ? '特约早报专版' : `特约读者：${view.owner.name}`, W / 2, 104, {size: 14, weight: 700, fill: c.ink, anchor: 'middle', width: 205}),
      k.text(cutTxt || (k.has(view, 'streak') ? `连刊第 ${m.streak} 天` : `共 ${m.days} 天`), rx, 104, {size: 13.5, weight: 700, fill: c.accent, anchor: 'end', width: 145, num: true}),
      `<line x1="${lx}" y1="115" x2="${rx}" y2="115" stroke="${c.ink}" stroke-width="2.5"/>`,
      `<line x1="${lx}" y1="120" x2="${rx}" y2="120" stroke="${c.ink}" stroke-width="1"/>`,
    ];

    // 跨栏头版头条 + 副题（升级 wrap 防孤行）
    out.push(
      k.badge(`头版 · ${view.label}`, lx, 134, {h: 26, px: 11, size: 13, weight: 700, bg: c.band, fg: c.band_ink, maxW: 320, num: true}).svg,
      k.text(headTitle, lx, 204, {size: 36, weight: 800, fill: c.ink, family: k.SERIF, width: span}),
      k.lines(headSub, lx, 238, 25, {size: 16.5, weight: 500, fill: c.muted, width: span, maxLines: 2}),
      `<line x1="${lx}" y1="286" x2="${rx}" y2="286" stroke="${c.ink}" stroke-width="2"/>`,
    );

    // 左栏（x: 34..284）：睡后主数 + 电讯正文 + 夜间柱图
    const colL = lx, colLW = 250;
    out.push(
      k.text(bigLabel, colL, 316, {size: 14, weight: 700, fill: c.accent, width: colLW}),
      k.numUnit(bigVal, bigUnit, colL - 2, 384, {
        size: 62, unitSize: 22, weight: 900, unitWeight: 700, fill: c.ink, width: colLW, track: -2, dx: 8,
      }),
      k.text(bigSub, colL, 414, {size: 14, weight: 700, fill: c.muted, width: colLW}),
      `<line x1="${colL}" y1="430" x2="${colL + colLW}" y2="430" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.lines(dispatchLines.join(''), colL, 458, 25, {size: 15, fill: c.ink, width: colLW, maxLines: 5}),
    );

    // 左栏底部柱图：周报 7 晚夜间工时 / 日报 0–7 点逐时柱
    const miniY = 604, miniH = 104, miniBase = miniY + miniH;
    const rawNightDays = view.series.days || [];
    const clippedNight = rawNightDays.length > 7;
    out.push(
      k.text(isDaily ? '凌晨 0–7 点逐时工时' : (sleeps && sleeps.length ? '各晚睡后 AI 工时' : (clippedNight ? '近 7 晚 0–7 点工时' : `近 ${m.days} 晚 0–7 点工时`)), colL, miniY - 8, {size: 13.5, weight: 700, fill: c.ink, width: colLW}),
      `<line x1="${colL}" y1="${miniBase}" x2="${colL + colLW}" y2="${miniBase}" stroke="${c.ink}" stroke-width="1.2"/>`,
    );
    const barItems = isDaily
      ? hourly.slice(0, 7).map((v, hr) => ({lbl: k.pad2(hr), val: Number(v || 0), partial: false}))
      : (sleeps && sleeps.length
        ? sleeps.slice(-7).map((s, i) => {
            const ds = typeof s.date === 'string' ? s.date.trim() : '';
            const lbl = ds.length >= 10 ? ds.slice(5) : (ds || `D${i + 1}`);
            return {lbl, val: Number(s.ai_hours || 0), partial: false};
          })
        : rawNightDays.slice(-7).map((d, i, arr) => ({
            lbl: clippedNight ? k.shortDate(d.date || '') : d.weekday.replace(/^周/, ''),
            val: Number(d.night || 0),
            partial: Boolean(view.partial && i === arr.length - 1),
          })));
    const bMax = Math.max(...barItems.map(x => x.val), 0.001);
    const bPk = barItems.reduce((b, cur, i) => (cur.val > barItems[b].val ? i : b), 0);
    const bStep = colLW / Math.max(1, barItems.length);
    const bW = Math.min(24, bStep * 0.66);
    barItems.forEach((it, idx) => {
      const bx = colL + idx * bStep + (bStep - bW) / 2;
      const hi = idx === bPk && it.val > 0;
      if (it.val > 0) {
        const bh = Math.max(6, (it.val / bMax) * (miniH - 18));
        if (it.partial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(miniBase - bh).toFixed(1)}" width="${bW.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m19-hatch)" stroke="${c.ink}" stroke-width="1.2"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(miniBase - bh).toFixed(1)}" width="${bW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.accent : c.bar2}"/>`);
        }
      }
      out.push(k.text(it.partial ? `${it.lbl}*` : it.lbl, (bx + bW / 2).toFixed(1), miniBase + 18, {size: 12, weight: hi ? 800 : 600, fill: hi ? c.accent : c.muted, anchor: 'middle', mono: isDaily}));
    });

    // 右栏（x: 316..566）：报纸「作息气象台」栏
    const rX = 316, rW = rx - rX;
    out.push(
      `<rect x="${rX}" y="302" width="${rW}" height="426" fill="${c.box}" stroke="${c.ink}" stroke-width="1.6"/>`,
      `<rect x="${rX}" y="302" width="${rW}" height="38" fill="${c.band}"/>`,
      k.text('作息气象台 · 24 小时温度', rX + 14, 327, {size: 15, weight: 700, fill: c.band_ink, width: rW - 54}),
      // 纯几何月亮线稿图标（非 emoji）
      `<circle cx="${rx - 22}" cy="321" r="9" fill="${c.band_ink}"/>`,
      `<circle cx="${rx - 18}" cy="318" r="7.5" fill="${c.band}"/>`,
    );

    // 24 小时实测气温曲线
    const tL = rX + 16, tR = rx - 16, tT = 376, tB = 516, tW = tR - tL, tH = tB - tT;
    const hMax = Math.max(...hourly, 0.001);
    const xOf = hr => tL + (hr / 23) * tW;
    const yOf = v => tB - (Math.max(0, v) / hMax) * tH;
    const tPts = [];
    hourly.forEach((v, hr) => {
      if (isDaily && view.partial && hr >= Math.ceil(cut) && cut < 24) return;
      tPts.push([xOf(hr), yOf(v), hr]);
    });
    const tLine = tPts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const hotX = xOf(hotHr), hotY = yOf(hotVal);
    out.push(
      `<line x1="${tL}" y1="${tB}" x2="${tR}" y2="${tB}" stroke="${c.ink}" stroke-width="1.2"/>`,
      `<line x1="${tL}" y1="${(tT + tB) / 2}" x2="${tR}" y2="${(tT + tB) / 2}" stroke="${c.rule}" stroke-dasharray="3 3"/>`,
      tLine ? `<path d="${tLine}" fill="none" stroke="${c.ink}" stroke-width="2.5" stroke-linejoin="round"/>` : '',
      hotVal > 0 ? `<circle cx="${hotX.toFixed(1)}" cy="${hotY.toFixed(1)}" r="5.5" fill="${c.accent}" stroke="${c.box}" stroke-width="2"/>` : '',
      hotVal > 0 ? k.text(`最热 ${k.pad2(hotHr)} 点`, Math.max(tL + 36, Math.min(tR - 36, hotX)).toFixed(1), Math.max(362, hotY - 12).toFixed(1), {size: 13, weight: 800, fill: c.accent, anchor: 'middle', halo: c.box, haloWidth: 3}) : '',
      k.text('00', tL, tB + 19, {size: 12, fill: c.muted, mono: true}),
      k.text('06', xOf(6).toFixed(1), tB + 19, {size: 12, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('12', xOf(12).toFixed(1), tB + 19, {size: 12, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('18', xOf(18).toFixed(1), tB + 19, {size: 12, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('24 点', tR, tB + 19, {size: 12, fill: c.muted, anchor: 'end', mono: true}),
    );

    // 气象台三行读数
    const wkAvg = Number(m.weekday_avg || 0);
    const weAvg = Number(m.weekend_avg || 0);
    const nightVal = Number(m.night_hours || 0);
    const wxRows = [
      {k: '全天最热档', v: `${k.pad2(hotHr)}:00–${k.pad2(hotHr + 1)}:00 · ${k.one(hotVal)} h`},
      (k.has(view, 'last_word_at') && m.last_word_at)
        ? {k: '最晚收工', v: `${m.last_word_at} 发出最后一句`}
        : {k: '凌晨 0–7 点', v: hasNight ? `${k.one(nightVal)} 小时（占 ${k.pct(nightRatio)}）` : (nightVal > 0 ? `凌晨合计 ${k.one(nightVal)} 小时` : '本期无凌晨加班')},
      (k.has(view, 'rhythm') && wkAvg > 0 && weAvg > 0)
        ? {k: '周末体感', v: `工作日的 ${k.pct(weAvg / wkAvg)}`}
        : {k: '本期总计', v: m.done > 0 ? `${k.one(m.hours)} 小时 · ${k.comma(m.done)} 轮` : `${k.one(m.hours)} 小时 · 新开 ${k.comma(m.created)} 轮`},
    ];
    wxRows.forEach((row, idx) => {
      const wy = 568 + idx * 52;
      out.push(
        `<line x1="${rX + 14}" y1="${wy - 16}" x2="${rx - 14}" y2="${wy - 16}" stroke="${c.rule}" stroke-width="1"/>`,
        k.text(row.k, rX + 16, wy + 2, {size: 13, weight: 700, fill: c.muted}),
        k.text(row.v, rX + 16, wy + 24, {size: 15.5, weight: 800, fill: idx === 0 ? c.accent : c.ink, width: rW - 32, num: true}),
      );
    });

    // 报底栏（干净实测落款，去掉自我吹捧句）
    out.push(
      `<line x1="${lx}" y1="748" x2="${rx}" y2="748" stroke="${c.ink}" stroke-width="2"/>`,
      k.seal(view.owner, lx, 760, 36, c.ink),
      k.text('Covey 个人早报 · 实测专版', lx + 46, 784, {size: 14, weight: 700, fill: c.muted, width: 250}),
      k.text(cutTxt || `${view.date_key} 收版`, rx, 784, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 215, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m19', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
