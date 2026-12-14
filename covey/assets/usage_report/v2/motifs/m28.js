// m28 掌机全进屏结算：暖灰/靛蓝掌机外壳（壳上只留实体 3D 方向键、SELECT/START、A/B 按键与扬声器格栅），结算数据全部进点阵液晶屏。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典灰橄榄', backdrop: '#DBD7CD', shadow: '#B7B2A7', paper: '#E8E5DC', ink: '#1E2125', muted: '#4F545C', bezel: '#505561', bezelInk: '#E3E6EC', band: '#B9C78F', band_ink: '#1A2D17', lcdMid: '#37542C', lcdBorder: '#2A3921', btn: '#9C2447', btnDark: '#61132A', btnInk: '#FFFFFF', dpad: '#2B2E34', dpadSide: '#181A1E', rule: '#C5C0B4'},
    {name: '靛壳海盐屏', backdrop: '#D1DAE2', shadow: '#AEBCCD', paper: '#E5EBF0', ink: '#1A2430', muted: '#495868', bezel: '#3B4A5B', bezelInk: '#E2E9F0', band: '#A8CFC5', band_ink: '#152E2A', lcdMid: '#2D5B55', lcdBorder: '#1D3C38', btn: '#214A8F', btnDark: '#132C59', btnInk: '#FFFFFF', dpad: '#24303D', dpadSide: '#141C24', rule: '#BFCAD5'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};

  // 上限取能被 8 整除到至多一位小数的档，保证“每格 = X 小时”与总高度精确对齐
  function niceDiv8(v, floor) {
    const target = Math.max(Number(v || 0), floor);
    const steps = [0.8, 1.6, 2.4, 3.2, 4, 4.8, 6.4, 8, 12, 16, 20, 24, 32, 40, 48, 64, 80, 96, 120, 160, 200, 240, 320, 400, 640, 800, 1000];
    for (let i = 0; i < steps.length; i += 1) {
      if (steps[i] >= target) return steps[i];
    }
    return Math.ceil(target / 80) * 80;
  }

  function shellPath(x, y, w, h, r, rbr) {
    return `M ${x + r} ${y} H ${x + w - r} A ${r} ${r} 0 0 1 ${x + w} ${y + r} V ${y + h - rbr} A ${rbr} ${rbr} 0 0 1 ${x + w - rbr} ${y + h} H ${x + r} A ${r} ${r} 0 0 1 ${x} ${y + h - r} V ${y + r} A ${r} ${r} 0 0 1 ${x + r} ${y} Z`;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.filter(x => !x.isFuture).map(x => x.value), 0);
    const yCap = niceDiv8(maxV, isDaily ? 2.4 : 8);
    const rows = 8;
    const unitPerRow = yCap / rows;
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};

    // 屏内主结算：选定非工时看点时以该看点为主数，否则保留完成轮次（done === 0 退回累计小时）
    const showRounds = m.done > 0;
    const mainLabel = hero
      ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label)
      : (showRounds
        ? (isDaily ? '本局完成轮次' : `近 ${m.days} 天完成轮次`)
        : (isDaily ? '本局累计工时' : `近 ${m.days} 天累计工时`));
    const mainNum = hero ? hero.num : (showRounds ? k.comma(m.done) : k.one(m.hours));
    const mainUnit = hero ? hero.unit : (showRounds ? '轮' : '小时');

    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    const rightLine1 = hero ? (hero.sub || (showRounds ? `累计 ${k.one(m.hours)} 小时` : `新开 ${k.comma(m.created)} 轮`)) : (showRounds ? `累计 ${k.one(m.hours)} 小时` : `新开 ${k.comma(m.created)} 轮`);
    let rightLine2 = (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null)
      ? `一次跑通 ${k.pct(m.pass_rate)}`
      : `折合 ${k.one(m.workdays)} 工作日`;
    if (recs) {
      const rName = REC_NAME[recs[0].key] || '';
      rightLine2 = recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `刷新${rName}纪录`;
    } else if (nearRecs) {
      rightLine2 = `逼近${REC_NAME[nearRecs[0].key] || ''}纪录`;
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const d = k.wowDelta(wow.hours.change);
      rightLine2 = d === '持平' ? `较${prevLbl}持平` : `较${prevLbl} ${d}`;
    } else if (topics) {
      rightLine2 = `活跃话题 ${k.comma(topics)} 个`;
    }
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const rightLine3 = pkItem.value > 0
      ? k.spaced(`${isDaily || isSeg ? pkItem.spanLabel : pkItem.label} 最忙 ${fmtVal(pkItem.value)} ${unitWord}`)
      : (isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `共 ${m.active_days} 天活跃`);

    const dateStamp = isDaily
      ? String(view.until || '').replace(/-/g, '.')
      : k.dateRange(view.since, view.until);
    const saveTag = k.has(view, 'streak') && Number(m.streak || 0) >= 2
      ? `存档 连跑 ${m.streak} 天`
      : (isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `存档 共 ${m.days} 天`);

    const sx = 30, sy = 22, sw = 540, sh = 776;
    const lensX = sx + 22, lensY = sy + 24, lensW = sw - 44, lensH = 492;
    const lcdX = lensX + 20, lcdY = lensY + 38, lcdW = lensW - 40, lcdH = 434;
    const lx = lcdX + 16, rx = lcdX + lcdW - 16, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m28">`,
      `<defs>`,
      `<pattern id="m28-px" width="6" height="6" patternUnits="userSpaceOnUse"><rect x="0" y="0" width="5" height="5" fill="none" stroke="${c.band_ink}" stroke-opacity="0.06" stroke-width="0.6"/></pattern>`,
      k.grainDef('m28-grain', c.ink, 0.025),
      k.hatchDef('m28-hatch', c.band_ink, 0.5, 5),
      `</defs>`,
      // 桌面背景 + 掌机实体壳体与厚重投影
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<path d="${shellPath(sx + 7, sy + 10, sw, sh, 20, 56)}" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<path d="${shellPath(sx, sy, sw, sh, 20, 56)}" fill="${c.paper}" stroke="${c.ink}" stroke-width="3"/>`,
      `<path d="${shellPath(sx, sy, sw, sh, 20, 56)}" fill="url(#m28-grain)"/>`,
      // 机壳顶部经典模塑凹槽
      `<line x1="${sx + 48}" y1="${sy + 2}" x2="${sx + 48}" y2="${sy + 14}" stroke="${c.rule}" stroke-width="2"/>`,
      `<line x1="${sx + sw - 48}" y1="${sy + 2}" x2="${sx + sw - 48}" y2="${sy + 14}" stroke="${c.rule}" stroke-width="2"/>`,
      `<line x1="${sx + 2}" y1="${sy + 14}" x2="${sx + sw - 2}" y2="${sy + 14}" stroke="${c.rule}" stroke-width="1.4"/>`,

      // 深灰内陷屏幕护框（加高以完整容纳全部结算数据）
      `<path d="${shellPath(lensX, lensY, lensW, lensH, 14, 34)}" fill="${c.bezel}"/>`,
      `<circle cx="${lensX + 26}" cy="${lensY + 20}" r="4.5" fill="#DF4C4C"/>`,
      k.text('电源', lensX + 38, lensY + 24, {size: 11.5, weight: 700, fill: c.bezelInk}),
      k.text('COVEY 掌机结算屏', lensX + lensW - 22, lensY + 24, {size: 12, weight: 700, fill: c.bezelInk, anchor: 'end'}),

      // 浅绿/海盐点阵液晶屏 + 真实内框暗边
      `<rect x="${lcdX}" y="${lcdY}" width="${lcdW}" height="${lcdH}" fill="${c.band}" stroke="${c.lcdBorder}" stroke-width="3"/>`,
      `<rect x="${lcdX + 2}" y="${lcdY + 2}" width="${lcdW - 4}" height="${lcdH - 4}" fill="url(#m28-px)"/>`,
      `<line x1="${lcdX + 2}" y1="${lcdY + 3}" x2="${lcdX + lcdW - 2}" y2="${lcdY + 3}" stroke="${c.lcdBorder}" stroke-opacity="0.28" stroke-width="2"/>`,
      `<line x1="${lcdX + 3}" y1="${lcdY + 2}" x2="${lcdX + 3}" y2="${lcdY + lcdH - 2}" stroke="${c.lcdBorder}" stroke-opacity="0.24" stroke-width="2"/>`,
    ];

    // 屏内第 1 行：真实日期 + 存档连跑
    out.push(
      k.badge(dateStamp, lx, lcdY + 14, {h: 24, px: 10, size: 13, weight: 800, bg: c.band_ink, fg: c.band, mono: true, maxW: 190}).svg,
      k.text(saveTag, rx, lcdY + 31, {size: 13.5, weight: 800, fill: c.band_ink, anchor: 'end', width: 205, num: true}),
      `<line x1="${lx}" y1="${lcdY + 48}" x2="${rx}" y2="${lcdY + 48}" stroke="${c.band_ink}" stroke-width="2"/>`,
    );

    // 屏内第 2 块：唯一大数 + 右侧三行实测附记
    out.push(
      k.text(mainLabel, lx, lcdY + 72, {size: 13.5, weight: 800, fill: c.lcdMid, width: 210}),
      k.numUnit(mainNum, mainUnit, lx - 2, lcdY + 132, {
        size: 56, unitSize: 20, weight: 900, unitWeight: 800, fill: c.band_ink, family: k.MONO, unitFamily: k.SANS, width: 214, track: -2, dx: 6,
      }),
      k.text(rightLine1, rx, lcdY + 80, {size: 14.5, weight: 800, fill: c.band_ink, anchor: 'end', width: 196, num: true}),
      k.text(rightLine2, rx, lcdY + 106, {size: 13.5, weight: 700, fill: c.band_ink, anchor: 'end', width: 196, num: true}),
      k.text(rightLine3, rx, lcdY + 132, {size: 13, weight: 700, fill: c.lcdMid, anchor: 'end', width: 196, num: true}),
      `<line x1="${lx}" y1="${lcdY + 150}" x2="${rx}" y2="${lcdY + 150}" stroke="${c.band_ink}" stroke-opacity="0.4" stroke-width="1.2"/>`,
    );

    // 屏内第 3 块：按真实范围标格值的像素方块柱图（每格小时数可读可验算）
    const chartTop = lcdY + 174, baseY = lcdY + 354, blockPitch = 19, blockH = 13;
    const m28ChartTitle = ser.metric !== 'hours'
      ? `${ser.title}分布`
      : (isDaily
        ? '0–24 点每 3 小时分布'
        : (bKind === 'weekly' ? '按周累计工时分布' : (bKind === 'segment' ? '分段累计工时分布' : `近 ${m.days} 天每日工时分布`)));
    out.push(
      k.text(m28ChartTitle, lx, chartTop, {size: 13, weight: 800, fill: c.band_ink, width: 220}),
      k.text(`每格 = ${fmtVal(unitPerRow)} ${unitWord}`, rx, chartTop, {size: 12.5, weight: 800, fill: c.lcdMid, anchor: 'end', width: 180, num: true}),
      `<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.band_ink}" stroke-width="2"/>`,
    );
    const step = span / Math.max(1, items.length);
    const bw = Math.min(38, step * 0.68);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const cx = bx + bw / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(
          `<rect x="${bx.toFixed(1)}" y="${baseY - blockH - 3}" width="${bw.toFixed(1)}" height="${blockH}" fill="none" stroke="${c.lcdMid}" stroke-width="1.2" stroke-dasharray="2 2"/>`,
        );
      } else if (it.value > 0) {
        const blocks = Math.max(1, Math.min(rows, Math.round((it.value / yCap) * rows)));
        const fill = hi ? c.band_ink : c.lcdMid;
        for (let b = 0; b < blocks; b += 1) {
          const by = baseY - 4 - (b + 1) * blockPitch + (blockPitch - blockH);
          if (it.isPartial) {
            out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${blockH}" fill="url(#m28-hatch)" stroke="${c.band_ink}" stroke-width="1.1"/>`);
          } else {
            out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${blockH}" fill="${fill}"/>`);
          }
        }
        const topY = baseY - 4 - blocks * blockPitch;
        const vLbl = fmtVal(it.value) + (it.isPartial ? '*' : '');
        out.push(k.text(vLbl, cx.toFixed(1), (topY - 2).toFixed(1), {size: 11, weight: 800, fill: hi ? c.band_ink : c.lcdMid, anchor: 'middle', mono: true}));
      }
      const xLbl = isDaily ? (it.isPartial ? `${it.date}*` : it.date) : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, cx.toFixed(1), baseY + 19, {size: isDaily || isSeg ? 10.5 : 12.5, weight: 800, fill: c.band_ink, anchor: 'middle', mono: isDaily || isSeg, width: Math.max(24, step - 4)}));
    });

    // 屏内底栏：玩家身份（含小私章）与截止状态全部收进屏内
    out.push(
      `<line x1="${lx}" y1="${lcdY + lcdH - 42}" x2="${rx}" y2="${lcdY + lcdH - 42}" stroke="${c.band_ink}" stroke-opacity="0.38" stroke-width="1.2"/>`,
      k.seal(view.owner, lx, lcdY + lcdH - 34, 24, c.band_ink),
      k.text(hidden ? '匿名存档' : view.owner.name, lx + 32, lcdY + lcdH - 16, {size: 14, weight: 800, fill: c.band_ink, width: 180}),
      k.text(cutTxt || `${view.date_key} 已结算`, rx, lcdY + lcdH - 16, {size: 13, weight: 700, fill: c.lcdMid, anchor: 'end', width: 190, mono: !cutTxt}),
    );

    // 机身下半部（y: 540..798）：只留真实物理硬件控件与扬声器，绝不在塑料壳上印数据表！
    const padCx = sx + 126, padCy = sy + 616;
    // 左侧 3D 十字方向键（带侧壁暗影与方向凹槽）
    out.push(
      // 侧壁投影
      `<rect x="${padCx - 19}" y="${padCy - 51}" width="38" height="106" rx="5" fill="${c.dpadSide}"/>`,
      `<rect x="${padCx - 53}" y="${padCy - 17}" width="106" height="38" rx="5" fill="${c.dpadSide}"/>`,
      // 十字键主体
      `<rect x="${padCx - 19}" y="${padCy - 54}" width="38" height="106" rx="5" fill="${c.dpad}"/>`,
      `<rect x="${padCx - 53}" y="${padCy - 20}" width="106" height="38" rx="5" fill="${c.dpad}"/>`,
      `<circle cx="${padCx}" cy="${padCy - 1}" r="11" fill="${c.dpadSide}" fill-opacity="0.65"/>`,
      // 方向三角指示
      `<polygon points="${padCx},${padCy - 47} ${padCx - 6},${padCy - 36} ${padCx + 6},${padCy - 36}" fill="${c.bezelInk}" fill-opacity="0.45"/>`,
      `<polygon points="${padCx},${padCy + 45} ${padCx - 6},${padCy + 34} ${padCx + 6},${padCy + 34}" fill="${c.bezelInk}" fill-opacity="0.45"/>`,
      `<polygon points="${padCx - 46},${padCy - 1} ${padCx - 35},${padCy - 7} ${padCx - 35},${padCy + 5}" fill="${c.bezelInk}" fill-opacity="0.45"/>`,
      `<polygon points="${padCx + 46},${padCy - 1} ${padCx + 35},${padCy - 7} ${padCx + 35},${padCy + 5}" fill="${c.bezelInk}" fill-opacity="0.45"/>`,
    );

    // 右侧倾斜 B / A 圆形实体按键（带凸起侧壁与微亮边）
    const bX = sx + sw - 156, bY = sy + 634;
    const aX = sx + sw - 82, aY = sy + 596;
    out.push(
      `<g transform="translate(${(bX + aX) / 2},${(bY + aY) / 2}) rotate(-26)">`,
      `<rect x="-78" y="-36" width="156" height="72" rx="36" fill="${c.rule}" fill-opacity="0.52"/>`,
      `</g>`,
      `<circle cx="${bX}" cy="${bY + 6}" r="27" fill="${c.btnDark}"/>`,
      `<circle cx="${bX}" cy="${bY}" r="27" fill="${c.btn}"/>`,
      `<circle cx="${bX - 7}" cy="${bY - 8}" r="5" fill="#FFFFFF" fill-opacity="0.22"/>`,
      k.text('B', bX, bY + 7, {size: 18, weight: 800, fill: c.btnInk, anchor: 'middle', mono: true}),
      `<circle cx="${aX}" cy="${aY + 6}" r="27" fill="${c.btnDark}"/>`,
      `<circle cx="${aX}" cy="${aY}" r="27" fill="${c.btn}"/>`,
      `<circle cx="${aX - 7}" cy="${aY - 8}" r="5" fill="#FFFFFF" fill-opacity="0.22"/>`,
      k.text('A', aX, aY + 7, {size: 18, weight: 800, fill: c.btnInk, anchor: 'middle', mono: true}),
    );

    // 中下方经典斜置 SELECT / START 橡胶胶囊键
    const ssY = sy + 704;
    [
      {x: sx + 206, lbl: 'SELECT'},
      {x: sx + 286, lbl: 'START'},
    ].forEach(btn => {
      out.push(
        `<g transform="translate(${btn.x},${ssY}) rotate(-24)">`,
        `<rect x="-26" y="-6" width="52" height="14" rx="7" fill="${c.dpadSide}"/>`,
        `<rect x="-26" y="-8" width="52" height="12" rx="6" fill="${c.bezel}"/>`,
        `</g>`,
        k.text(btn.lbl, btn.x + 2, ssY + 26, {size: 11, weight: 700, fill: c.muted, anchor: 'middle', mono: true}),
      );
    });

    // 右下角 6 道倾斜扬声器孔栅
    for (let s = 0; s < 6; s += 1) {
      const gx = sx + sw - 122 + s * 16;
      const gy = sy + 716;
      out.push(
        `<g transform="translate(${gx},${gy}) rotate(-28)">`,
        `<rect x="-3" y="-22" width="6" height="44" rx="3" fill="${c.dpadSide}" fill-opacity="0.72"/>`,
        `</g>`,
      );
    }

    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m28', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
