// m11 复古卡带封壳：盒式磁带 A/B 纸签直印昼夜工时与合计 + 卷盘大小仅作视觉辅助（去冗余说明）+ 抽出式遮挡 J-Card 内页。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '奶油橙黑', backdrop: '#E2DACB', shadow: '#BBB09E', paper: '#FBF8F1', card: '#FFFDF8', ink: '#1B1B19', muted: '#5A5247', band: '#C84418', band_ink: '#FFFDF8', shell: '#262522', shellHi: '#3A3833', roll: '#4B453D', s3: '#EAB038', s4: '#2F6B60', rule: '#D8D1C2'},
    {name: '淡灰墨青', backdrop: '#D7DFDC', shadow: '#B2BEB9', paper: '#F7FAF8', card: '#FCFDFC', ink: '#172326', muted: '#4B5B5F', band: '#176653', band_ink: '#FCFDFC', shell: '#1F282B', shellHi: '#313F44', roll: '#435258', s3: '#E09C34', s4: '#B8452C', rule: '#CFD7D4'},
  ];

  function screw(cx, cy, deg, c) {
    return `<g transform="translate(${cx},${cy}) rotate(${deg})">`
      + `<circle cx="0" cy="0" r="5" fill="${c.shellHi}" stroke="${c.ink}" stroke-width="1"/>`
      + `<line x1="-3.2" y1="0" x2="3.2" y2="0" stroke="${c.ink}" stroke-width="1.3"/>`
      + `</g>`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const hasNight = k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0;
    const totalH = Math.max(0, Number(m.hours || 0));
    const nightH = hasNight ? Math.max(0, Number(m.night_hours || 0)) : 0;
    const dayH = Math.max(0, totalH - nightH);
    const denom = Math.max(0.01, totalH);
    const nightPct = Math.max(0, Math.min(1, nightH / denom));
    const dayPct = Math.max(0, 1 - nightPct);
    const nightPctNum = Math.round(nightPct * 1000) / 10;
    const dayPctNum = Math.max(0, Math.round((100 - nightPctNum) * 10) / 10);
    const nightPctStr = `${Number(nightPctNum.toFixed(1))}%`;
    const dayPctStr = `${Number(dayPctNum.toFixed(1))}%`;
    const scopeWord = isDaily ? '占全天' : '占全期';
    const rLeft = hasNight ? Math.round(30 + nightPct * 34) : 42;
    const rRight = hasNight ? Math.round(30 + dayPct * 34) : 52;
    const tapeCode = `C-${Math.max(10, Math.round(totalH))}`;
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（睡后交付 / 最晚收工 / 工作日与周末节奏 / 负责人派活，缺失退回 v2.1）
    const sleep = k.has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0
      && typeof m.sleep.from === 'string' && typeof m.sleep.to === 'string'
      ? m.sleep
      : null;
    const lastWord = k.has(view, 'last_word_at') && typeof m.last_word_at === 'string' && m.last_word_at.trim() ? m.last_word_at.trim() : '';
    const hasRhythm = k.has(view, 'rhythm') && Number(m.weekday_avg || 0) > 0 && Number(m.weekend_avg || 0) > 0;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;
    const pk = k.peakInfo(view);

    const lx = 34, rx = 566, span = rx - lx;
    const sx = 34, sy = 96, sw = 532, sh = 318;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m11">`,
      `<defs>`,
      `<clipPath id="m11-win"><rect x="78" y="180" width="376" height="72" rx="36"/></clipPath>`,
      k.grainDef('m11-grain', c.ink, 0.028),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m11-grain)"/>`,

      // 顶部经典四色彩条与卡带型号
      `<rect x="${lx}" y="26" width="214" height="12" fill="${c.ink}"/>`,
      `<rect x="${lx + 214}" y="26" width="142" height="12" fill="${c.band}"/>`,
      `<rect x="${lx + 356}" y="26" width="106" height="12" fill="${c.s3}"/>`,
      `<rect x="${lx + 462}" y="26" width="70" height="12" fill="${c.s4}"/>`,
      k.text(`COVEY ${tapeCode} 双面磁带`, lx, 74, {size: 23, weight: 800, fill: c.ink, mono: true, width: 275}),
      k.badge(view.label, rx, 50, {h: 30, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 245, num: true}).svg,
    ];

    // 1) 下层可抽出 J-Card 纸质内页（顶边压在磁带外壳下方形成真实物理遮挡，正文与折痕落在磁带投影外）
    const jx = 50, jy = 386, jw = 500, jh = 406;
    const jl = jx + 28, jr = jx + jw - 28;
    out.push(
      `<rect x="${jx + 5}" y="${jy + 8}" width="${jw}" height="${jh}" rx="4" fill="${c.shadow}" fill-opacity="0.45"/>`,
      `<rect x="${jx}" y="${jy}" width="${jw}" height="${jh}" rx="4" fill="${c.card}" stroke="${c.ink}" stroke-width="2"/>`,
      `<rect x="${jx}" y="${jy}" width="${jw}" height="${jh}" rx="4" fill="url(#m11-grain)"/>`,
      // 折页压痕线（清晰落在磁带投影下方 y=434）
      `<line x1="${jx}" y1="434" x2="${jx + jw}" y2="434" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${jx}" y1="436" x2="${jx + jw}" y2="436" stroke="#FFFFFF" stroke-opacity="0.7" stroke-width="1"/>`,
    );

    // 2) 上层盒式磁带外壳（实体投影盖在 J-Card 上沿）
    out.push(
      `<rect x="${sx + 6}" y="${sy + 12}" width="${sw}" height="${sh}" rx="18" fill="${c.shadow}" fill-opacity="0.58"/>`,
      `<g transform="translate(${sx},${sy})">`,
      `<rect x="0" y="0" width="${sw}" height="${sh}" rx="16" fill="${c.ink}"/>`,
      `<rect x="14" y="14" width="${sw - 28}" height="${sh - 28}" rx="11" fill="${c.shell}" stroke="${c.shellHi}" stroke-width="1.5"/>`,
      // 四角一字螺钉（角度各异）
      screw(28, 28, -28, c),
      screw(sw - 28, 28, 34, c),
      screw(28, sh - 28, 52, c),
      screw(sw - 28, sh - 28, -16, c),

      // 磁带正面大纸签（A 面凌晨 / B 面日间直印在纸签上，顶条写清合计）
      `<rect x="34" y="30" width="${sw - 68}" height="232" rx="8" fill="${c.paper}"/>`,
      // 纸签顶部彩色合计条
      `<path d="M 34 38 Q 34 30 42 30 H ${sw - 42} Q ${sw - 34} 30 ${sw - 34} 38 V 68 H 34 Z" fill="${c.band}"/>`,
      k.text(hasNight ? `A + B 合计 ${k.one(totalH)} 小时` : `全期录制合计 ${k.one(totalH)} 小时`, 50, 55, {size: 16, weight: 800, fill: c.band_ink, width: 310, num: true}),
      k.text(isDaily ? '24 H · TYPE II' : `${m.days} D · TYPE II`, sw - 50, 55, {size: 13.5, weight: 800, fill: c.band_ink, anchor: 'end', mono: true}),

      // 纸签左右双区：SIDE A（凌晨 0–7 点）| SIDE B（其余 7–24 点）直接印大数字
      `<line x1="${sw / 2}" y1="78" x2="${sw / 2}" y2="168" stroke="${c.rule}" stroke-width="1.6"/>`,
      k.text(hasNight ? 'SIDE A · 凌晨 0–7 点' : 'SIDE A · 累计工时', 52, 98, {size: 13.5, weight: 800, fill: c.band, width: 204}),
      k.numUnit(hasNight ? k.one(nightH) : k.one(totalH), '小时', 50, 144, {
        size: 38, unitSize: 16, weight: 900, unitWeight: 700, fill: c.ink, width: 206, track: -1.5, dx: 6,
      }),
      k.text(hasNight ? (isDaily ? `${scopeWord} ${nightPctStr}` : `${m.night_days} 晚有活 · 占 ${nightPctStr}`) : (isDaily ? '主要在日间运行' : `日均 ${k.one(totalH / Math.max(1, m.days))} 小时`), 52, 165, {size: 12.5, weight: 700, fill: c.muted, width: 204}),

      k.text(hasNight ? 'SIDE B · 其余 7–24 点' : (m.done > 0 ? 'SIDE B · 累计做完' : 'SIDE B · 新开任务'), sw / 2 + 18, 98, {size: 13.5, weight: 800, fill: c.ink, width: 204}),
      k.numUnit(hasNight ? k.one(dayH) : k.comma(m.done > 0 ? m.done : m.created), hasNight ? '小时' : '轮', sw / 2 + 16, 144, {
        size: 38, unitSize: 16, weight: 900, unitWeight: 700, fill: c.ink, width: 206, track: -1.5, dx: 6,
      }),
      k.text(hasNight ? `${scopeWord} ${dayPctStr}` : (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : (m.done > 0 ? `新开 ${k.comma(m.created)} 轮` : '任务推进中')), sw / 2 + 18, 165, {size: 12.5, weight: 700, fill: c.muted, width: 204}),

      // 磁带视窗与左右卷盘（纯视觉辅助，不塞微型 11px 读数，也不写解释卷盘的说明句）
      `<rect x="78" y="180" width="376" height="72" rx="36" fill="${c.ink}"/>`,
      `<g clip-path="url(#m11-win)">`,
      `<circle cx="142" cy="216" r="${rLeft}" fill="${c.roll}"/>`,
      `<circle cx="390" cy="216" r="${rRight}" fill="${c.roll}"/>`,
      // 视窗中央透明带桥刻度
      `<rect x="210" y="198" width="112" height="36" rx="4" fill="${c.shell}" stroke="${c.shellHi}" stroke-width="1.2"/>`,
      `<line x1="226" y1="216" x2="306" y2="216" stroke="${c.paper}" stroke-opacity="0.35" stroke-width="1.2"/>`,
      `<line x1="234" y1="208" x2="234" y2="224" stroke="${c.paper}" stroke-opacity="0.45" stroke-width="1.2"/>`,
      `<line x1="266" y1="206" x2="266" y2="226" stroke="${c.s3}" stroke-width="1.8"/>`,
      `<line x1="298" y1="208" x2="298" y2="224" stroke="${c.paper}" stroke-opacity="0.45" stroke-width="1.2"/>`,
      `</g>`,
      `<circle cx="142" cy="216" r="20" fill="${c.paper}"/>`,
      `<circle cx="142" cy="216" r="9" fill="${c.ink}"/>`,
      `<circle cx="390" cy="216" r="20" fill="${c.paper}"/>`,
      `<circle cx="390" cy="216" r="9" fill="${c.ink}"/>`,

      // 底部磁头梯形槽与双导向孔
      `<polygon points="104,${sh - 14} 128,274 ${sw - 128},274 ${sw - 104},${sh - 14}" fill="${c.ink}"/>`,
      `<circle cx="168" cy="292" r="7" fill="${c.roll}"/>`,
      `<circle cx="${sw - 168}" cy="292" r="7" fill="${c.roll}"/>`,
      `<circle cx="${sw / 2}" cy="292" r="5" fill="${c.shellHi}"/>`,
      `</g>`,
    );

    // 3) J-Card 内页正文（选定非工时看点时以当前看点为主数字，避免满屏工时重复）
    const headY = 516;
    const roundSummary = m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    out.push(
      k.text(hero ? `内页焦点  ·  ${hero.label}` : '内页记录  ·  J-CARD LINER', jl, 456, {size: 12.5, weight: 800, fill: c.muted, mono: !hero, width: 260}),
      k.text(cutTxt || (hero && hero.since ? hero.since : '双面合计可核对'), jr, 456, {size: 13, weight: 700, fill: c.band, anchor: 'end', width: 170}),
      k.numUnit(hero ? hero.num : k.one(totalH), hero ? hero.unit : '小时', jl - 2, headY, {
        size: 54, unitSize: 20, weight: 900, unitWeight: 700, fill: c.ink, width: 235, track: -2, dx: 7,
      }),
      k.text(hero ? (k.dedupCopy(view, [hero.family, 'hours']).title || k.headline(view)) : k.headline(view), jr, headY - 22, {size: 17, weight: 800, fill: c.band, anchor: 'end', width: 200}),
      k.text(hero ? (hero.sub || roundSummary) : `${roundSummary} · 折合 ${k.one(m.workdays)} 工作日`, jr, headY + 2, {size: 13, weight: 600, fill: c.muted, anchor: 'end', width: 205}),
      `<line x1="${jl}" y1="${headY + 18}" x2="${jr}" y2="${headY + 18}" stroke="${c.ink}" stroke-width="1.8"/>`,
    );

    // 行首数字对齐的内页明细（4 行干货，A/B 占比互补相加 100%，去重工作日与 0 凑数）
    const linerRows = [];
    if (hasNight) {
      linerRows.push({left: `${k.one(nightH)} 小时`, label: 'A 面 · 凌晨 0–7 点', right: isDaily ? `${scopeWord} ${nightPctStr}` : `${m.night_days} 晚在跑`});
      linerRows.push({left: `${k.one(dayH)} 小时`, label: 'B 面 · 其余 7–24 点', right: `${scopeWord} ${dayPctStr}`});
    } else {
      linerRows.push({left: `${k.one(totalH)} 小时`, label: '全期累计 AI 工时', right: isDaily ? '单日实测' : `近 ${m.days} 天累计`});
      linerRows.push({
        left: `${k.comma(m.done > 0 ? m.done : m.created)} 轮`,
        label: m.done > 0 ? '累计完成任务' : '本期新开任务',
        right: m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : '推进中',
      });
    }
    if (sleep && (!hero || hero.key !== 'sleep')) {
      linerRows.push({left: `${k.one(sleep.ai_hours)} 小时`, label: `睡后录制（${sleep.from}–${sleep.to}）`, right: sleep.done > 0 ? `做完 ${k.comma(sleep.done)} 轮` : `离席 ${k.one(sleep.away_hours)} h`});
    } else if (hasRhythm) {
      linerRows.push({left: `${k.one(m.weekday_avg)} h`, label: '近 30 天工作日日均', right: `周末日均 ${k.one(m.weekend_avg)} h`});
    } else if (deleg && (!hero || hero.key !== 'delegation')) {
      linerRows.push({left: k.pct(deleg.lead_share), label: '负责人派活工时占比', right: deleg.leads > 0 ? `${deleg.leads} 位负责人` : `派活 ${k.comma(deleg.dispatches)} 次`});
    } else {
      linerRows.push({left: `${k.one(pk.hours)} 小时`, label: isDaily ? `最忙钟点 ${pk.spanLabel}` : `最忙一天 ${pk.label}`, right: isDaily ? '单小时峰值' : pk.sub});
    }
    if (lastWord) {
      linerRows.push({left: lastWord, label: '最晚收工时刻', right: '发出睡前最后一句'});
    } else if (k.has(view, 'peak')) {
      linerRows.push({left: `${m.peak} 个 AI`, label: '最多同时运行', right: m.peak_at || '并行峰值'});
    } else if (hasNight && m.done > 0) {
      const doneRight = m.stopped > 0
        ? `停住 ${k.comma(m.stopped)} 轮`
        : (k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : '全部顺利跑完');
      linerRows.push({left: `${k.comma(m.done)} 轮`, label: '累计做完轮次', right: doneRight});
    } else {
      linerRows.push({left: `${m.active_days} / ${m.days} 天`, label: '活跃天数记录', right: m.days > 1 && m.active_days >= m.days ? '全期都有产出' : '出活天数'});
    }

    linerRows.slice(0, 4).forEach((row, idx) => {
      const ry = 564 + idx * 41;
      if (idx > 0) out.push(`<line x1="${jl}" y1="${ry - 26}" x2="${jr}" y2="${ry - 26}" stroke="${c.rule}" stroke-width="1"/>`);
      out.push(
        k.text(row.left, jl, ry, {size: 17, weight: 800, fill: idx === 0 && hasNight ? c.band : c.ink, width: 108, num: true}),
        k.text(row.label, jl + 116, ry, {size: 14.5, weight: 700, fill: c.ink, width: 192}),
        k.text(row.right, jr, ry, {size: 13.5, weight: 600, fill: c.muted, anchor: 'end', width: 132}),
      );
    });

    // 内页底脚录制人（匿名时绝不印人名）
    const footY = jy + jh - 24;
    out.push(
      `<line x1="${jl}" y1="${footY - 36}" x2="${jr}" y2="${footY - 36}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.seal(view.owner, jl, footY - 26, 30, c.ink),
      k.text(!hidden && view.owner.name ? `录制人 · ${view.owner.name}` : 'Covey 个人磁带', jl + 38, footY - 6, {size: 17, weight: 800, fill: c.ink, width: 225}),
      k.text(cutTxt || `COVEY ${tapeCode} · ${view.date_key}`, jr, footY - 6, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 175, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m11', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
