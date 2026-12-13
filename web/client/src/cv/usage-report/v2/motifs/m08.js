// m08 邮票收藏卡：真实四周齿孔邮票 + 倾斜圆形邮政日戳 + 圆角几何柱（日戳与太阳均避让峰柱）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '灰绿藏青', backdrop: '#D6DDD2', shadow: '#B7C2B1', paper: '#FFFDF7', ink: '#23395B', muted: '#4C5C6E', band: '#23395B', band_ink: '#FFFDF7', accent: '#B53B2B', artBg: '#F4EFE4', bar2: '#3B6978', bar3: '#738C8B', sun: '#E8A838', rule: '#D3CEC0'},
    {name: '暖灰绛红', backdrop: '#DDD6CE', shadow: '#C0B6AB', paper: '#FFFDF8', ink: '#3A1F24', muted: '#614B4F', band: '#3A1F24', band_ink: '#FFFDF8', accent: '#9E2B25', artBg: '#F4ECE2', bar2: '#7A4248', bar3: '#9C7A7D', sun: '#DDA242', rule: '#D9CFC4'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const sx = 42, sy = 40, sw = 516, sh = 740;
    const ix = sx + 34, iy = sy + 32, iw = sw - 68, ih = sh - 64;
    const isDaily = view.period === 'daily';
    const items = k.buckets(view, 8);
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);
    const holes = [];
    for (let x = 18; x < sw; x += 24) {
      holes.push(`<circle cx="${sx + x}" cy="${sy}" r="7" fill="${c.backdrop}"/>`);
      holes.push(`<circle cx="${sx + x}" cy="${sy + sh}" r="7" fill="${c.backdrop}"/>`);
    }
    for (let y = 18; y < sh; y += 24) {
      holes.push(`<circle cx="${sx}" cy="${sy + y}" r="7" fill="${c.backdrop}"/>`);
      holes.push(`<circle cx="${sx + sw}" cy="${sy + y}" r="7" fill="${c.backdrop}"/>`);
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m08">`,
      `<defs>${k.hatchDef('m08-hatch', c.ink, 0.48, 7)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${sx + 6}" y="${sy + 8}" width="${sw}" height="${sh}" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${sx}" y="${sy}" width="${sw}" height="${sh}" fill="${c.paper}"/>`,
      holes.join(''),
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${ih}" fill="none" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    const lx = ix + 22, rx = ix + iw - 22, span = rx - lx;
    // 顶部周期票签 + 真名 + 面值
    out.push(k.badge(view.label, lx, iy + 20, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, maxW: 215, num: true}).svg);
    out.push(
      k.seal(view.owner, lx, iy + 56, 30, c.ink),
      k.text(view.owner.name || '纪念发行', lx + 38, iy + 78, {size: 22, weight: 700, fill: c.ink, family: k.SERIF, width: 175}),
      k.numUnit(k.one(m.hours), '小时', rx, iy + 60, {
        size: 38, unitSize: 18, weight: 800, unitWeight: 700, fill: c.accent, anchor: 'end', width: 195, track: -1.5, dx: 6,
      }),
      k.text(isDaily ? '当日累计干活' : `近 ${m.days} 天累计干活`, rx, iy + 84, {size: 13.5, weight: 700, fill: c.ink, anchor: 'end', width: 185}),
    );

    // 票面几何画框 + 倾斜邮政日戳（太阳和邮戳均放至峰柱对侧，绝不叠峰值数字）
    const ax = lx, ay = iy + 106, aw = span, ah = 248;
    const peakRight = pk >= items.length / 2;
    const sunX = peakRight ? ax + 148 : ax + aw - 148;
    const pmx = peakRight ? ax + 62 : ax + aw - 56, pmy = ay + 52;
    out.push(
      `<rect x="${ax}" y="${ay}" width="${aw}" height="${ah}" fill="${c.artBg}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<circle cx="${sunX}" cy="${ay + 54}" r="22" fill="${c.sun}" fill-opacity="0.85"/>`,
      `<line x1="${ax + 16}" y1="${ay + 206}" x2="${ax + aw - 16}" y2="${ay + 206}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );
    const step = (aw - 36) / Math.max(1, items.length);
    const bw = Math.min(34, step * 0.62);
    items.forEach((it, idx) => {
      const bx = ax + 18 + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${ay + 190}" width="${bw.toFixed(1)}" height="16" rx="4" fill="url(#m08-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(12, (it.value / maxV) * 122);
        const by = ay + 206 - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="6" fill="url(#m08-hatch)" stroke="${c.ink}" stroke-width="1.8" stroke-dasharray="3 2"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="6" fill="${hi ? c.accent : c.ink}" fill-opacity="${hi ? 1 : 0.78}"/>`);
        }
        if (hi) {
          out.push(k.text(`${k.one(it.value)} 小时`, (bx + bw / 2).toFixed(1), (by - 9).toFixed(1), {size: 13, weight: 700, fill: c.accent, anchor: 'middle', num: true, halo: c.artBg, haloWidth: 3}));
        }
      }
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), ay + 230, {size: isDaily ? 11.5 : 13, weight: 700, fill: c.ink, anchor: 'middle', mono: isDaily}));
    });

    // 倾斜圆形邮政日戳
    const pmDate = view.since === view.until ? k.shortDate(view.until) : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    const pmBot = k.has(view, 'streak') ? `连跑 ${m.streak} 天` : `约 ${k.one(m.workdays)} 天`;
    out.push(
      `<g transform="translate(${pmx},${pmy}) rotate(${peakRight ? -11 : 11})" opacity="0.9">`,
      `<circle cx="0" cy="0" r="41" fill="none" stroke="${c.accent}" stroke-width="2"/>`,
      `<circle cx="0" cy="0" r="35" fill="none" stroke="${c.accent}" stroke-width="1"/>`,
      `<line x1="-33" y1="-9" x2="33" y2="-9" stroke="${c.accent}" stroke-width="1"/>`,
      `<line x1="-33" y1="9" x2="33" y2="9" stroke="${c.accent}" stroke-width="1"/>`,
      k.text('COVEY 邮戳', 0, -16, {size: 10, weight: 700, fill: c.accent, anchor: 'middle'}),
      k.text(pmDate, 0, 3.5, {size: 10, weight: 700, fill: c.accent, anchor: 'middle', mono: true}),
      k.text(pmBot, 0, 22, {size: 10, weight: 700, fill: c.accent, anchor: 'middle'}),
      '</g>',
    );

    // 标题、辅证三栏与票底
    out.push(
      k.text(k.headline(view), lx, iy + 404, {size: 30, weight: 700, fill: c.ink, family: k.SERIF, width: span}),
      k.lines(k.subline(view), lx, iy + 438, 23, {size: 15, weight: 500, fill: c.muted, width: span, maxLines: 2}),
      `<line x1="${lx}" y1="${iy + 522}" x2="${rx}" y2="${iy + 522}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const gx = lx + idx * colW;
      out.push(
        k.text(item.label, gx, iy + 548, {size: 13, fill: c.muted, width: colW - 8}),
        k.text(item.value, gx, iy + 580, {size: 20, weight: 700, fill: c.ink, width: colW - 8, num: true}),
      );
    });
    out.push(
      `<line x1="${lx}" y1="${iy + 612}" x2="${rx}" y2="${iy + 612}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text('Covey 纪念邮票', lx, iy + 642, {size: 13, weight: 700, fill: c.muted, width: 175}),
      k.text(cutTxt || `STAMP ${view.date_key}`, rx, iy + 642, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 215, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m08', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
