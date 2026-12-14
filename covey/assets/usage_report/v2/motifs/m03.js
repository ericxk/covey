// m03 双联登机牌：实体航空硬卡双联结构（去网页圆角灰卡）+ 不停机航程起止 + 半圆撕口副联真实凭据。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '航司钴蓝', backdrop: '#D7DDE8', shadow: '#AEB8CA', paper: '#FCFBF7', stub: '#F4F1E8', ink: '#121B2E', muted: '#4D586E', band: '#153D9E', band_ink: '#FFFFFF', accent: '#C43822', rule: '#121B2E', subRule: '#C7CFDF', tint: '#EDF2FB'},
    {name: '远洋墨绿', backdrop: '#D0DBD6', shadow: '#A6B9B1', paper: '#FCFBF7', stub: '#F2F5F1', ink: '#12241D', muted: '#435B52', band: '#13523E', band_ink: '#FFFFFF', accent: '#B83C22', rule: '#12241D', subRule: '#C0D1C9', tint: '#EAF4F0'},
  ];

  // 把 "12-11 10:50" 拆成大主码和副时刻，用于航空牌起止展示
  function splitStamp(raw, fallbackMain, fallbackSub) {
    const s = String(raw || '').trim();
    const m = /^(\d{2}-\d{2})\s+(\d{2}:\d{2})$/.exec(s);
    if (m) return {main: m[1].replace('-', '.'), sub: m[2]};
    if (/^\d{2}:\d{2}$/.test(s)) return {main: s, sub: fallbackSub};
    return {main: s || fallbackMain, sub: fallbackSub};
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const cx = 36, cy = 28, cw = 528, ch = 764, tearY = 548;
    const lx = cx + 32, rx = cx + cw - 32, span = rx - lx;

    // 优先读取 v2.2 不停机字段（周报 >= 12h，日报 >= 6h），缺字段优雅退回 v2.1 活跃时段
    const ns = m.nonstop && k.has(view, 'nonstop') ? m.nonstop : null;
    const nsHours = ns ? Number(ns.hours || 0) : 0;
    const useNonstop = Boolean(ns && nsHours >= (isDaily ? 6 : 12));
    const sp = k.activeSpan(view);
    const parallelAvg = k.has(view, 'parallel_avg') ? Number(m.parallel_avg || 0) : 0;
    const busyHours = k.has(view, 'busy_hours') ? Number(m.busy_hours || 0) : 0;
    const nsRec = m.nonstop_record && Number(m.nonstop_record.hours || 0) > 0 ? m.nonstop_record : null;

    let fromMain = sp.from, fromSub = sp.fromSub;
    let toMain = sp.to, toSub = sp.toSub;
    let heroLabel = isDaily ? 'AI 当日航程' : `AI 近 ${m.days} 天航程`;
    let heroNum = k.one(m.hours);
    let heroSub = `折合 ${k.one(m.workdays)} 个工作日`;

    if (useNonstop) {
      const f = splitStamp(ns.from, sp.from, '起飞时刻');
      fromMain = f.main;
      fromSub = f.sub.includes('起飞') ? '当日启程时刻' : `${f.sub} 起飞`;
      if (ns.ongoing) {
        toMain = '巡航中';
        toSub = cutTxt || '仍在连续运转';
      } else {
        const t = splitStamp(ns.to, sp.to, '落地时刻');
        toMain = t.main;
        toSub = t.sub.includes('落地') ? '当日收工时刻' : `${t.sub} 落地`;
      }
      heroLabel = '最长连续不停机航程';
      heroNum = k.one(nsHours);
      heroSub = nsRec
        ? `历史最长 ${k.one(nsRec.hours)} 小时`
        : (ns.ongoing ? '两轮间隔不足 1 分钟，仍在连续运转' : '两轮间隔不足 1 分钟，全程没断档');
    } else if (isDaily && busyHours >= 6) {
      heroLabel = `全天 24 小时里 ${k.one(busyHours)} 小时在转`;
    }

    // 三格航空飞行参数（与主联数据统一，去千篇一律三栏，避免重复工时）
    const flightCells = [
      {
        k: parallelAvg > 0 ? '巡航高度' : '最高并行',
        v: parallelAvg > 0 ? `平均 ${k.one(parallelAvg)} 路` : (k.has(view, 'peak') ? `${m.peak} 个 AI` : '单路巡航'),
        sub: parallelAvg > 0 && k.has(view, 'peak') ? `峰值 ${m.peak} 路` : (m.peak_at || '平稳推进'),
      },
      {
        k: '登机座位',
        v: k.has(view, 'peak') ? `${m.peak} A` : '01 A',
        sub: k.has(view, 'peak') ? `最多 ${m.peak} 路同飞` : '单席专机',
      },
      {
        k: busyHours > 0 ? '钟表在途' : (isDaily ? '最忙钟点' : '活跃天数'),
        v: busyHours > 0
          ? `${k.one(busyHours)} 小时`
          : (isDaily ? `${k.pad2(m.hot_hour || 0)} 点档` : `${m.active_days} / ${m.days} 天`),
        sub: busyHours > 0
          ? (isDaily ? '全天 24 小时窗口' : `共 ${m.active_days} / ${m.days} 天有活`)
          : (isDaily
            ? `连跑第 ${m.streak} 天`
            : (m.best_day ? `最忙 ${view.period === 'weekly_7d' ? m.best_day.weekday : k.shortDate(m.best_day.date)}` : `累计 ${k.one(m.hours)} 小时`)),
      },
    ];

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m03">`,
      `<defs>${k.grainDef('m03-grain', c.ink, 0.025)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 硬卡投影 + 带真实两侧半圆撕口的登机牌路径（微圆角硬卡，摆脱网页大圆角）
      `<path d="M ${cx + 6} ${cy + 14} Q ${cx + 6} ${cy + 8} ${cx + 12} ${cy + 8} H ${cx + cw} Q ${cx + cw + 6} ${cy + 8} ${cx + cw + 6} ${cy + 14} V ${tearY - 14} A 14 14 0 0 0 ${cx + cw + 6} ${tearY + 14} V ${cy + ch + 2} Q ${cx + cw + 6} ${cy + ch + 8} ${cx + cw} ${cy + ch + 8} H ${cx + 12} Q ${cx + 6} ${cy + ch + 8} ${cx + 6} ${cy + ch + 2} V ${tearY + 14} A 14 14 0 0 0 ${cx + 6} ${tearY - 14} Z" fill="${c.shadow}" fill-opacity="0.48"/>`,
      `<path d="M ${cx} ${cy + 6} Q ${cx} ${cy} ${cx + 6} ${cy} H ${cx + cw - 6} Q ${cx + cw} ${cy} ${cx + cw} ${cy + 6} V ${tearY - 14} A 14 14 0 0 0 ${cx + cw} ${tearY + 14} V ${cy + ch - 6} Q ${cx + cw} ${cy + ch} ${cx + cw - 6} ${cy + ch} H ${cx + 6} Q ${cx} ${cy + ch} ${cx} ${cy + ch - 6} V ${tearY + 14} A 14 14 0 0 0 ${cx} ${tearY - 14} Z" fill="${c.paper}"/>`,
      // 副联微暖纸底
      `<path d="M ${cx} ${tearY + 14} V ${cy + ch - 6} Q ${cx} ${cy + ch} ${cx + 6} ${cy + ch} H ${cx + cw - 6} Q ${cx + cw} ${cy + ch} ${cx + cw} ${cy + ch - 6} V ${tearY + 14} A 14 14 0 0 1 ${cx + cw} ${tearY} H ${cx} A 14 14 0 0 1 ${cx} ${tearY + 14} Z" fill="${c.stub}"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="6" fill="url(#m03-grain)"/>`,

      // 窄航司印刷顶栏
      `<path d="M ${cx} ${cy + 6} Q ${cx} ${cy} ${cx + 6} ${cy} H ${cx + cw - 6} Q ${cx + cw} ${cy} ${cx + cw} ${cy + 6} V ${cy + 62} H ${cx} Z" fill="${c.band}"/>`,
      k.text('COVEY AIR  ·  不停机航程登机牌', lx, cy + 40, {size: 18, weight: 800, fill: c.band_ink, width: 310, track: 0.6}),
      k.text(isDaily ? 'FLT CV-24H' : `FLT CV-${k.pad2(m.days)}D`, rx, cy + 40, {size: 16, weight: 800, fill: c.band_ink, anchor: 'end', mono: true}),
    ];

    // 共用日期与周期基线（主联与副联统一左对齐基线）
    out.push(
      k.text(view.label, lx, cy + 98, {size: 17, weight: 800, fill: c.band, width: 280, num: true}),
      k.text(cutTxt || '全期收版', rx, cy + 98, {size: 15, weight: 700, fill: c.muted, anchor: 'end', width: 170}),
      `<line x1="${lx}" y1="${cy + 112}" x2="${rx}" y2="${cy + 112}" stroke="${c.rule}" stroke-width="2"/>`,
    );

    // 航程起止大字区（真实机场牌排版，无灰盒无胶囊）
    const routeY = cy + 174;
    out.push(
      k.text('DEPARTURE · 启程', lx, cy + 138, {size: 12.5, weight: 700, fill: c.muted, mono: true}),
      k.text('ARRIVAL · 抵达', rx, cy + 138, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      k.text(fromMain, lx, routeY, {size: 40, weight: 900, fill: c.ink, mono: true, width: 170}),
      k.text(fromSub, lx, routeY + 26, {size: 14.5, weight: 700, fill: c.muted, width: 170}),
      // 居中航线矢量飞机图标
      `<line x1="226" y1="${routeY - 12}" x2="366" y2="${routeY - 12}" stroke="${c.band}" stroke-width="2.2" stroke-dasharray="5 4"/>`,
      `<circle cx="226" cy="${routeY - 12}" r="4.5" fill="${c.band}"/>`,
      `<polygon points="376,${routeY - 12} 358,${routeY - 21} 363,${routeY - 12} 358,${routeY - 3}" fill="${c.band}"/>`,
      k.text(useNonstop ? 'NONSTOP' : (isDaily ? '24H LOG' : `${m.days}D LOG`), W / 2, routeY - 26, {size: 13, weight: 800, fill: c.accent, anchor: 'middle', mono: true}),
      k.text(toMain, rx, routeY, {size: toMain === '巡航中' ? 34 : 40, weight: 900, fill: toMain === '巡航中' ? c.accent : c.ink, anchor: 'end', mono: toMain !== '巡航中', width: 170}),
      k.text(toSub, rx, routeY + 26, {size: 14.5, weight: 700, fill: c.muted, anchor: 'end', width: 170}),
      `<line x1="${lx}" y1="${cy + 220}" x2="${rx}" y2="${cy + 220}" stroke="${c.subRule}" stroke-width="1.5"/>`,
    );

    // 核心航程数字（超大 tspan 同基线紧排）
    out.push(
      k.text(heroLabel, lx, cy + 256, {size: 16, weight: 700, fill: c.muted, width: span}),
      k.numUnit(heroNum, '小时', lx - 2, cy + 336, {
        size: 86, unitSize: 28, weight: 900, unitWeight: 700, fill: c.band, width: span, track: -3, dx: 10,
      }),
      k.text(heroSub, lx, cy + 370, {size: 15.5, weight: 700, fill: c.ink, width: span}),
      `<line x1="${lx}" y1="${cy + 390}" x2="${rx}" y2="${cy + 390}" stroke="${c.rule}" stroke-width="2"/>`,
    );

    // 三格航电铭牌（细竖线分隔，干净利落）
    const gY = cy + 390, gH = 114, colW = span / 3;
    flightCells.forEach((cell, idx) => {
      const gx = lx + idx * colW;
      if (idx > 0) {
        out.push(`<line x1="${gx.toFixed(1)}" y1="${gY + 12}" x2="${gx.toFixed(1)}" y2="${gY + gH - 12}" stroke="${c.subRule}" stroke-width="1.5"/>`);
      }
      const px0 = idx === 0 ? gx : gx + 14;
      out.push(
        k.text(cell.k, px0.toFixed(1), gY + 32, {size: 13.5, weight: 700, fill: c.muted, width: colW - 18}),
        k.text(cell.v, px0.toFixed(1), gY + 68, {size: 24, weight: 900, fill: c.ink, width: colW - 18, num: true}),
        k.text(cell.sub, px0.toFixed(1), gY + 94, {size: 13, weight: 600, fill: c.muted, width: colW - 18}),
      );
    });

    // 撕线（严格穿接两侧真实半圆缺口）
    out.push(`<line x1="${cx + 18}" y1="${tearY}" x2="${cx + cw - 18}" y2="${tearY}" stroke="${c.rule}" stroke-width="2" stroke-dasharray="7 5"/>`);

    // 窄副联（登机存根：只印真凭据——完成轮次、完成占比、截止时间、旅客名与几何印记，绝不把完成率写为准点率）
    const sy = tearY + 34;
    const passNote = k.has(view, 'pass_rate') && m.pass_rate != null
      ? `完成占比 ${k.pct(m.pass_rate)}（停住 ${k.comma(m.stopped)} 轮）`
      : `新开 ${k.comma(m.created)} 轮`;
    out.push(
      k.text('BOARDING STUB · 登机存根', lx, sy, {size: 13, weight: 800, fill: c.band, mono: true}),
      k.text(cutTxt || view.date_key, rx, sy, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 175, mono: !cutTxt}),
      k.text('完成轮次', lx, sy + 36, {size: 14, weight: 700, fill: c.muted}),
      k.numUnit(k.comma(m.done), '轮', lx - 1, sy + 88, {
        size: 46, unitSize: 20, weight: 900, unitWeight: 700, fill: c.ink, width: 280, track: -1.5, dx: 7,
      }),
      k.text(passNote, lx, sy + 116, {size: 14.5, weight: 700, fill: c.muted, width: 325}),
      `<line x1="${lx}" y1="${sy + 134}" x2="${rx - 108}" y2="${sy + 134}" stroke="${c.subRule}" stroke-width="1.2"/>`,
      k.text('PASSENGER · 旅客', lx, sy + 158, {size: 12.5, weight: 700, fill: c.muted, mono: true}),
      k.text(hidden ? '匿名旅客' : view.owner.name, lx, sy + 188, {size: 22, weight: 800, fill: c.ink, width: 295}),
      // 右侧 5×5 对称几何印记块
      k.gridMark(view.owner, rx - 94, sy + 44, 94, c.band, c.tint, 8),
      k.text(isDaily ? 'COVEY DAY' : `COVEY ${m.days}D`, rx - 47, sy + 162, {size: 12.5, weight: 800, fill: c.muted, anchor: 'middle', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m03', render, {palettes: PALETTES, heroFamilies: ['continuous'], requires: ['nonstop'], series: 'objects'});
})(typeof window !== 'undefined' ? window : globalThis);
