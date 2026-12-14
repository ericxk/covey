// m17 工地安全跑通计数牌：工业金属背板 + 安全斜纹警戒条 + 机械翻牌数字窗 + 0–24 点 8 段/7 日运行巡检灯。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '工地安全红', backdrop: '#C9CDD0', metal: '#3B4046', paper: '#AE231A', ink: '#FFFFFF', muted: '#FDE0DC', band: '#F2B824', band_ink: '#171715', slotBg: '#17181A', cardBg: '#FAF8F2', cardInk: '#151618', ok: '#2E9E63', warn: '#F2B824', rule: '#851912', rivet: '#A2A8AE'},
    {name: '铁道深绿牌', backdrop: '#CCD2CE', metal: '#2F3935', paper: '#164A37', ink: '#FFFFFF', muted: '#D4EDE2', band: '#E8A82E', band_ink: '#161A18', slotBg: '#121816', cardBg: '#F8F7F1', cardInk: '#141D19', ok: '#46C284', warn: '#E8A82E', rule: '#0E3325', rivet: '#9BA8A1'},
  ];

  function rivet(cx, cy, c) {
    return `<g><circle cx="${cx}" cy="${cy}" r="7.5" fill="${c.slotBg}"/>`
      + `<circle cx="${cx}" cy="${cy}" r="5.5" fill="${c.rivet}"/>`
      + `<circle cx="${cx - 1.5}" cy="${cy - 1.5}" r="1.5" fill="#FFFFFF" fill-opacity="0.65"/></g>`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const px = 28, py = 26, pw = W - 56, ph = H - 52;
    const lx = px + 30, rx = px + pw - 30, span = rx - lx;

    // 优先读取 v2.2 pass_streak（按深挖退路：current >= 20 显当前，否则显本期最长）；无 v2.2 退回 v2.1 连跑天数或完工轮次
    const ps = m.pass_streak && k.has(view, 'pass_streak') ? m.pass_streak : null;
    const psCur = ps ? Math.round(Number(ps.current || 0)) : 0;
    const psBest = ps ? Math.round(Number(ps.best_in_period || 0)) : 0;
    const psRec = ps ? Math.round(Number(ps.record || 0)) : 0;
    const hasPassStreak = Boolean(ps && (psCur >= 20 || psBest > 0));

    let bannerLine = '';
    let counterNum = 0;
    let counterUnit = '轮';
    let subLeftK = '', subLeftV = '', subLeftNote = '';
    let subRightK = '', subRightV = '', subRightNote = '';

    if (hasPassStreak) {
      const showCurrent = (!isDaily || view.partial) && psCur >= 20;
      if (showCurrent) {
        bannerLine = '本项目当前已连续安全跑通';
        counterNum = psCur;
      } else {
        bannerLine = isDaily ? '当日最长连续安全跑通' : `近 ${m.days} 天最长连续跑通`;
        counterNum = psBest > 0 ? psBest : psCur;
      }
      counterUnit = '轮';
      subLeftK = '历史最高连跑纪录';
      subLeftV = `${k.comma(Math.max(psRec, counterNum))} 轮`;
      const recAt = ps.record_at
        ? String(ps.record_at).trim().replace(/^\d{4}-/, '').replace(/^(\d{2})-(\d{2})\b/, '$1.$2')
        : '';
      subLeftNote = recAt ? `创于 ${recAt}` : '一次未停住纪录';
      subRightK = '本期完成与停住';
      subRightV = k.has(view, 'pass_rate') && m.pass_rate != null ? k.pct(m.pass_rate) : `${k.comma(m.done)} 轮`;
      subRightNote = `完成 ${k.comma(m.done)} · 停住 ${k.comma(m.stopped)}`;
    } else if (k.has(view, 'streak') && Number(m.streak || 0) >= 2) {
      bannerLine = '本项目已连续安全不断更';
      counterNum = Math.round(Number(m.streak || 0));
      counterUnit = '天';
      subLeftK = isDaily ? '当日完工轮次' : `近 ${m.days} 天完工轮次`;
      subLeftV = `${k.comma(m.done)} 轮`;
      subLeftNote = `累计运行 ${k.one(m.hours)} 小时`;
      subRightK = '本期跑通核对';
      subRightV = k.has(view, 'pass_rate') && m.pass_rate != null ? k.pct(m.pass_rate) : `停住 ${k.comma(m.stopped)} 轮`;
      subRightNote = `已结束 ${k.comma(m.settled)} · 停住 ${k.comma(m.stopped)}`;
    } else {
      bannerLine = isDaily ? '当日已安全完工交付' : `近 ${m.days} 天安全完工交付`;
      counterNum = m.done > 0 ? Math.round(Number(m.done)) : Math.round(Number(m.hours || 0));
      counterUnit = m.done > 0 ? '轮' : '小时';
      subLeftK = '累计运行工时';
      subLeftV = `${k.one(m.hours)} 小时`;
      subLeftNote = `折合 ${k.one(m.workdays)} 个工作日`;
      subRightK = '停住记录';
      subRightV = `${k.comma(m.stopped)} 轮`;
      subRightNote = m.settled > 0 ? `共结束 ${k.comma(m.settled)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    }

    const digits = String(Math.max(0, counterNum)).split('');
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m17">`,
      `<defs>`,
      `<pattern id="m17-hazard" width="24" height="24" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">`
        + `<rect width="12" height="24" fill="${c.band}"/><rect x="12" width="12" height="24" fill="${c.slotBg}"/>`
        + `</pattern>`,
      k.grainDef('m17-grain', '#FFFFFF', 0.03),
      k.hatchDef('m17-hatch', '#FFFFFF', 0.18, 6),
      `</defs>`,
      // 工业金属背板与圆角铁牌
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${px + 6}" y="${py + 8}" width="${pw}" height="${ph}" rx="12" fill="${c.metal}" fill-opacity="0.45"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="12" fill="${c.paper}" stroke="${c.metal}" stroke-width="4"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="12" fill="url(#m17-grain)"/>`,
      // 顶部与底部安全斜纹警戒带（克制 18px 窄条，一眼认出工地牌）
      `<clipPath id="m17-in"><rect x="${px + 2}" y="${py + 2}" width="${pw - 4}" height="${ph - 4}" rx="10"/></clipPath>`,
      `<g clip-path="url(#m17-in)">`,
      `<rect x="${px}" y="${py}" width="${pw}" height="22" fill="url(#m17-hazard)"/>`,
      `<rect x="${px}" y="${py + ph - 22}" width="${pw}" height="22" fill="url(#m17-hazard)"/>`,
      `</g>`,
      // 四角工业铆钉
      rivet(px + 20, py + 44, c),
      rivet(px + pw - 20, py + 44, c),
      rivet(px + 20, py + ph - 44, c),
      rivet(px + pw - 20, py + ph - 44, c),
    ];

    // 顶部标语头与周期标签
    out.push(
      k.text('COVEY 安全生产跑通计数牌', W / 2, py + 72, {size: 24, weight: 900, fill: c.ink, anchor: 'middle', width: 420, track: 1.5}),
      k.badge(view.label, W / 2, py + 88, {h: 28, px: 14, size: 14, weight: 800, bg: c.band, fg: c.band_ink, align: 'center', maxW: 340, num: true}).svg,
      `<line x1="${lx}" y1="${py + 132}" x2="${rx}" y2="${py + 132}" stroke="${c.ink}" stroke-opacity="0.35" stroke-width="2"/>`,
      k.text(bannerLine, W / 2, py + 178, {size: 25, weight: 800, fill: c.ink, anchor: 'middle', width: span}),
    );

    // 中央嵌入式机械翻牌数字窗（每位独立白卡片 + 中心横轴线）
    const boxY = py + 204, boxH = 166;
    out.push(
      `<rect x="${lx}" y="${boxY}" width="${span}" height="${boxH}" rx="10" fill="${c.slotBg}" stroke="${c.rule}" stroke-width="3"/>`,
    );
    const nDig = digits.length;
    const unitW = counterUnit.length > 1 ? 76 : 54;
    const availDigW = span - 42 - unitW;
    const gap = 10;
    const cardW = Math.min(82, Math.floor((availDigW - gap * (nDig - 1)) / Math.max(1, nDig)));
    const totalW = nDig * cardW + (nDig - 1) * gap + unitW;
    const startX = W / 2 - totalW / 2;
    const cardY = boxY + 20, cardH = 126;
    digits.forEach((d, idx) => {
      const dx = startX + idx * (cardW + gap);
      out.push(
        `<rect x="${dx.toFixed(1)}" y="${cardY}" width="${cardW}" height="${cardH}" rx="7" fill="${c.cardBg}"/>`,
        `<rect x="${dx.toFixed(1)}" y="${cardY + cardH / 2 - 1}" width="${cardW}" height="2.4" fill="${c.slotBg}" fill-opacity="0.28"/>`,
        k.text(d, (dx + cardW / 2).toFixed(1), cardY + 98, {size: cardW < 62 ? 72 : 88, weight: 900, fill: c.cardInk, anchor: 'middle', mono: true}),
      );
    });
    const unitX = startX + nDig * (cardW + gap) + 6;
    out.push(
      k.text(counterUnit, unitX.toFixed(1), cardY + 104, {size: counterUnit.length > 1 ? 30 : 38, weight: 900, fill: c.band}),
    );

    // 双栏实测核对铭牌（深底白字高对比）
    const midY = boxY + boxH + 26;
    const halfW = (span - 16) / 2;
    [
      {x: lx, k: subLeftK, v: subLeftV, note: subLeftNote, hi: true},
      {x: lx + halfW + 16, k: subRightK, v: subRightV, note: subRightNote, hi: false},
    ].forEach(col => {
      out.push(
        `<rect x="${col.x.toFixed(1)}" y="${midY}" width="${halfW.toFixed(1)}" height="114" rx="8" fill="${c.rule}" stroke="${c.ink}" stroke-opacity="0.28" stroke-width="1.5"/>`,
        k.text(col.k, (col.x + 16).toFixed(1), midY + 30, {size: 14, weight: 700, fill: c.muted, width: halfW - 32}),
        k.text(col.v, (col.x + 16).toFixed(1), midY + 72, {size: 30, weight: 900, fill: col.hi ? c.band : c.ink, width: halfW - 32, num: true}),
        k.text(col.note, (col.x + 16).toFixed(1), midY + 98, {size: 13.5, weight: 600, fill: c.muted, width: halfW - 32}),
      );
    });

    // 底部 0–24 点 8 段 / 近 7 天安全运行状态灯格（彻底修复旧 m17 日报漏 21–24 点）
    const ledY = midY + 144;
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const ledTitle = isDaily
      ? '0–24 点全天 8 段运行状态'
      : (bKind === 'weekly' ? '按周累计运行状态' : (bKind === 'segment' ? '分段累计运行状态' : `近 ${m.days} 天每日运行状态`));
    out.push(
      k.text(ledTitle, lx, ledY, {size: 15, weight: 800, fill: c.ink, width: 250}),
      k.text(cutTxt || '全期运行稳定', rx, ledY, {size: 14, weight: 700, fill: c.band, anchor: 'end', width: 205}),
    );
    const barY = ledY + 14, barH = 60, step = span / Math.max(1, items.length), bw = Math.min(48, step - 8);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${barY}" width="${bw.toFixed(1)}" height="36" rx="4" fill="url(#m17-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1.2"/>`);
      } else if (it.isPartial) {
        out.push(
          `<rect x="${bx.toFixed(1)}" y="${barY}" width="${bw.toFixed(1)}" height="36" rx="4" fill="${c.rule}"/>`,
          `<rect x="${bx.toFixed(1)}" y="${barY}" width="${bw.toFixed(1)}" height="36" rx="4" fill="url(#m17-hatch)" stroke="${c.band}" stroke-width="1.8" stroke-dasharray="3 2"/>`,
        );
      } else {
        const fill = it.value <= 0 ? c.rule : (hi ? c.band : c.ok);
        out.push(`<rect x="${bx.toFixed(1)}" y="${barY}" width="${bw.toFixed(1)}" height="36" rx="4" fill="${fill}" stroke="${c.slotBg}" stroke-opacity="0.35" stroke-width="1.2"/>`);
      }
      const valTxt = it.isFuture ? '未到' : (it.value > 0 ? k.one(it.value) : '0');
      out.push(
        k.text(valTxt, (bx + bw / 2).toFixed(1), barY + 23, {size: 13.5, weight: 800, fill: (hi && !it.isPartial) ? c.band_ink : c.ink, anchor: 'middle', num: true, width: bw - 4}),
        k.text(isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label), (bx + bw / 2).toFixed(1), barY + 56, {size: isDaily || isSeg ? 11.5 : 13, weight: 700, fill: c.muted, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 4)}),
      );
    });

    // 底部铭牌署名（隐藏姓名不留工号）
    const signTxt = hidden ? `周期 ${view.date_key} · Covey 安全计数牌` : `值班人 · ${view.owner.name}`;
    out.push(
      k.text(signTxt, W / 2, py + ph - 38, {size: 15, weight: 700, fill: c.muted, anchor: 'middle', width: 390}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m17', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
