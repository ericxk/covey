// m01 瑞士国际大字报：满版朱红/钴蓝/芥末黄撞色 + 巨型无衬线数字 + 日报 24 小时夜日双色柱 / 周报逐日柱。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '朱红', paper: '#C2361F', ink: '#FFFFFF', muted: '#FFEAE3', band: '#181715', band_ink: '#FAF5EC', dark: '#181715', night: '#181715'},
    {name: '钴蓝', paper: '#1B449C', ink: '#FFFFFF', muted: '#DCE7FC', band: '#F2C230', band_ink: '#171614', dark: '#111622', night: '#F2C230'},
    {name: '芥末黄', paper: '#E3B23C', ink: '#171614', muted: '#382B0E', band: '#B32D1A', band_ink: '#FFFFFF', dark: '#171614', night: '#B32D1A'},
  ];

  function drawChart(view, k, c, x, y, w, h) {
    const out = [`<line x1="${x}" y1="${y + h}" x2="${x + w}" y2="${y + h}" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1.5"/>`];
    if (view.period === 'daily') {
      const hours = view.series.hourly || [];
      const top = Math.max(...hours, 0.001);
      const cut = k.cutoffHour(view).decimal;
      const bw = 16, step = (w - bw) / 23;
      hours.forEach((v, i) => {
        const bx = x + i * step;
        const future = Boolean(view.partial && i >= Math.ceil(cut) && cut < 24);
        if (future) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(y + h - 18).toFixed(1)}" width="${bw}" height="18" fill="url(#m01-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1" stroke-dasharray="2 2"/>`);
        } else if (v > 0) {
          const bh = Math.max(6, (v / top) * h);
          const fill = i < 7 ? c.night : c.ink;
          out.push(`<rect x="${bx.toFixed(1)}" y="${(y + h - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${fill}"/>`);
        } else {
          out.push(`<circle cx="${(bx + bw / 2).toFixed(1)}" cy="${(y + h - 3).toFixed(1)}" r="2" fill="${c.muted}" fill-opacity="0.5"/>`);
        }
      });
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? x : anc === 'end' ? x + w : x + hr * step + bw / 2;
        out.push(k.text(lbl, tx.toFixed(1), y + h + 22, {size: 13, weight: 600, fill: c.muted, anchor: anc, mono: true}));
      });
      return out.join('');
    }
    const days = view.series.days || [];
    if (!days.length) return '';
    const top = Math.max(...days.map(d => d.hours), 0.001);
    const pk = k.peakInfo(view).index;
    const step = w / days.length;
    const bw = Math.min(54, step * 0.62);
    days.forEach((d, i) => {
      const bx = x + i * step + (step - bw) / 2;
      const isLastPartial = Boolean(view.partial && i === days.length - 1);
      if (d.hours > 0) {
        const bh = Math.max(8, (d.hours / top) * (h - 18));
        const by = y + h - bh;
        if (isLastPartial) {
          out.push(
            `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m01-hatch)" stroke="${c.ink}" stroke-width="2" stroke-dasharray="4 3"/>`,
          );
        } else {
          const fill = i === pk ? c.night : c.ink;
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${fill}"/>`);
        }
        if (i === pk || isLastPartial) {
          const valLbl = isLastPartial ? `${k.one(d.hours)}*` : k.one(d.hours);
          out.push(k.text(valLbl, (bx + bw / 2).toFixed(1), (by - 6).toFixed(1), {size: 13, weight: 800, fill: c.ink, anchor: 'middle', num: true}));
        }
      } else {
        out.push(`<circle cx="${(bx + bw / 2).toFixed(1)}" cy="${(y + h - 3).toFixed(1)}" r="2.2" fill="${c.muted}" fill-opacity="0.5"/>`);
      }
      const wkLbl = isLastPartial ? `${d.weekday}*` : d.weekday;
      out.push(k.text(wkLbl, (bx + bw / 2).toFixed(1), y + h + 22, {size: 13.5, weight: 700, fill: c.muted, anchor: 'middle'}));
    });
    return out.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cards = k.cards(view).slice(0, 3);
    const head = k.headline(view), sub = k.subline(view), tools = k.toolsLine(view);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m01">`,
      `<defs>${k.hatchDef('m01-hatch', c.ink, 0.5, 7)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
    ];

    // 顶栏：周期大块徽标 + 真名与几何私章
    const pill = k.badge(view.label, 40, 32, {h: 36, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 320, num: true});
    out.push(pill.svg);
    out.push(k.seal(view.owner, 524, 32, 36, c.ink));
    if (view.owner.name) {
      out.push(k.text(view.owner.name, 514, 58, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 150}));
    }
    out.push(`<rect x="40" y="84" width="520" height="3" fill="${c.ink}"/>`);

    // 主角数字区（tspan 同基线紧排，彻底消除数字与单位断开）
    const kicker = view.fallback || (view.period === 'daily' ? '这一天，AI 累计干活' : `近 ${m.days} 天，AI 累计干活`);
    out.push(k.text(kicker, 40, 114, {size: 19, weight: 700, fill: c.muted, width: 520}));
    out.push(
      k.numUnit(k.one(m.hours), '小时', 36, 246, {
        size: 116, unitSize: 34, weight: 900, unitWeight: 700, fill: c.ink, width: 520, track: -4, dx: 10,
      }),
      k.text(head, 40, 298, {size: 32, weight: 800, fill: c.ink, width: 520}),
      k.lines(sub, 40, 336, 27, {size: 18, weight: 500, fill: c.muted, width: 520, maxLines: 2}),
    );

    // 三栏实绩条
    out.push(`<rect x="40" y="388" width="520" height="2.5" fill="${c.ink}"/>`);
    const colW = 520 / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = 40 + idx * colW;
      out.push(
        k.text(item.label, cx, 418, {size: 14, weight: 700, fill: c.muted, width: colW - 12}),
        k.text(item.value, cx, 456, {size: 30, weight: 800, fill: c.ink, width: colW - 12, num: true}),
        k.text(item.sub, cx, 482, {size: 13.5, weight: 500, fill: c.muted, width: colW - 12}),
      );
    });
    out.push(`<rect x="40" y="504" width="520" height="2.5" fill="${c.ink}"/>`);

    // 节奏图区
    const chartTitle = view.period === 'daily' ? '24 小时干活节奏' : `近 ${m.days} 天每日工时`;
    out.push(k.text(chartTitle, 40, 538, {size: 15, weight: 700, fill: c.ink, width: 210}));
    if (view.period === 'daily' && k.has(view, 'night_hours')) {
      const dayH = Math.max(0, m.hours - m.night_hours);
      out.push(
        `<rect x="272" y="527" width="10" height="10" fill="${c.night}"/>`,
        k.text(`凌晨 ${k.one(m.night_hours)} 小时`, 288, 537, {size: 13.5, weight: 600, fill: c.muted, width: 128}),
        `<rect x="424" y="527" width="10" height="10" fill="${c.ink}"/>`,
        k.text(`日间 ${k.one(dayH)} 小时`, 440, 537, {size: 13.5, weight: 600, fill: c.muted, width: 120}),
      );
    } else if (view.period === 'weekly_7d') {
      const pk = k.peakInfo(view);
      out.push(k.text(`最猛 ${pk.label} · ${k.one(pk.hours)} 小时`, 560, 537, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 280}));
    } else {
      out.push(k.text(`约等于 ${k.one(m.workdays)} 个工作日`, 560, 537, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 280}));
    }
    out.push(drawChart(view, k, c, 40, 558, 520, 124));

    // 底栏色带
    out.push(`<rect x="0" y="744" width="${W}" height="76" fill="${c.band}"/>`);
    const leftFoot = view.owner.name ? `${view.owner.name} · Covey 个人战报` : 'Covey 个人战报';
    out.push(k.text(leftFoot, 40, 789, {size: 15.5, weight: 700, fill: c.band_ink, width: 250}));
    const cutTxt = k.cutoffText(view);
    const rightFoot = cutTxt || tools || `约等于 ${k.one(m.workdays)} 个工作日`;
    out.push(k.text(rightFoot, 560, 789, {size: 14, weight: 600, fill: c.band_ink, anchor: 'end', width: 270, mono: !cutTxt && Boolean(tools)}));
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m01', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
