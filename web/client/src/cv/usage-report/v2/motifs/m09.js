// m09 老电影票根：复古暖杏卡纸 + 酒红双框 + 电影胶片齿孔曝光条 + 撕副券。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖杏酒红', backdrop: '#2B1F1E', paper: '#F4E8D1', stub: '#EADBC0', ink: '#4A141A', muted: '#6D4B3B', band: '#7E1D26', band_ink: '#F4E8D1', film: '#231918', filmHi: '#C83B3F', filmDay: '#F4E8D1', rule: '#B89D7A'},
    {name: '怀旧米青', backdrop: '#1E2A2E', paper: '#F1ECE0', stub: '#E5DEC9', ink: '#173A42', muted: '#465D61', band: '#1D4D58', band_ink: '#F1ECE0', film: '#192326', filmHi: '#D48A36', filmDay: '#F1ECE0', rule: '#A5B2AE'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const tx = 40, ty = 32, tw = 520, th = 756, tearY = 562;
    const ix = tx + 18, iy = ty + 18, iw = tw - 36, ih = th - 36;
    const lx = ix + 24, rx = ix + iw - 24, span = rx - lx;
    const isDaily = view.period === 'daily';
    const cards = k.cards(view).slice(0, 3);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m09">`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 票身主体与底部副券底色
      `<rect x="${tx}" y="${ty}" width="${tw}" height="${th}" fill="${c.paper}"/>`,
      `<rect x="${ix}" y="${tearY}" width="${iw}" height="${iy + ih - tearY}" fill="${c.stub}"/>`,
      `<rect x="${ix}" y="${iy}" width="${iw}" height="${ih}" fill="none" stroke="${c.band}" stroke-width="2.5"/>`,
      `<line x1="${ix}" y1="${tearY}" x2="${ix + iw}" y2="${tearY}" stroke="${c.band}" stroke-width="2" stroke-dasharray="6 5"/>`,
    ];

    // 顶栏
    out.push(
      k.text('COVEY 映演票', lx, iy + 40, {size: 22, weight: 700, fill: c.band, family: k.SERIF, track: 2}),
      k.badge(view.label, rx, iy + 18, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 230, num: true}).svg,
      `<line x1="${lx}" y1="${iy + 58}" x2="${rx}" y2="${iy + 58}" stroke="${c.band}" stroke-width="2"/>`,
    );

    // 主看板大数字
    const kicker = `${isDaily ? '全天加映' : `近 ${m.days} 天连映`} · 折合 ${k.one(m.workdays)} 个工作日`;
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 82, 270);
    const hW = k.measure(hStr, hSize);
    const unitW = k.measure('小时', 26);
    const totW = hW + 8 + unitW;
    const startX = W / 2 - totW / 2;
    out.push(
      k.text(kicker, W / 2, iy + 94, {size: 14, weight: 700, fill: c.muted, anchor: 'middle', width: span, track: 1.5}),
      k.text(hStr, startX.toFixed(1), iy + 180, {size: hSize, weight: 800, fill: c.band, width: 270, track: -2, num: true}),
      k.text('小时', (startX + hW + 8).toFixed(1), iy + 178, {size: 26, weight: 700, fill: c.band}),
      k.text(`“${k.headline(view)}”`, W / 2, iy + 216, {size: 21, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'middle', width: span}),
    );

    // 35mm 电影胶片曝光条
    const fx = lx, fy = iy + 244, fw = span, fh = 84;
    out.push(`<rect x="${fx}" y="${fy}" width="${fw}" height="${fh}" fill="${c.film}"/>`);
    for (let i = 0; i < 20; i += 1) {
      const sx = fx + 8 + i * 21.5;
      if (sx + 10 <= fx + fw - 4) {
        out.push(`<rect x="${sx.toFixed(1)}" y="${fy + 5}" width="10" height="6" rx="1.5" fill="${c.filmDay}" fill-opacity="0.65"/>`);
        out.push(`<rect x="${sx.toFixed(1)}" y="${fy + fh - 11}" width="10" height="6" rx="1.5" fill="${c.filmDay}" fill-opacity="0.65"/>`);
      }
    }
    if (isDaily) {
      const hourly = view.series.hourly || [];
      const top = Math.max(...hourly, 0.001), bw = 12, step = (fw - 16 - bw) / 23;
      hourly.forEach((v, i) => {
        const bh = v > 0 ? Math.max(7, (v / top) * 46) : 3;
        out.push(`<rect x="${(fx + 8 + i * step).toFixed(1)}" y="${(fy + 64 - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${i < 7 ? c.filmHi : c.filmDay}" fill-opacity="${v > 0 ? 1 : 0.25}"/>`);
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const pk = k.peakInfo(view).index;
      const step = (fw - 16) / Math.max(1, days.length), bw = Math.min(44, step * 0.72);
      days.forEach((d, i) => {
        const bh = d.hours > 0 ? Math.max(8, (d.hours / top) * 46) : 3;
        const bx = fx + 8 + i * step + (step - bw) / 2;
        out.push(`<rect x="${bx.toFixed(1)}" y="${(fy + 64 - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${i === pk ? c.filmHi : c.filmDay}" fill-opacity="${d.hours > 0 ? 1 : 0.25}"/>`);
      });
    }

    // 三栏演职表实绩
    const crY = iy + 362;
    out.push(
      `<line x1="${lx}" y1="${crY}" x2="${rx}" y2="${crY}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="${crY + 86}" x2="${rx}" y2="${crY + 86}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = lx + (idx + 0.5) * colW;
      out.push(
        k.text(item.label, cx.toFixed(1), crY + 26, {size: 12, fill: c.muted, anchor: 'middle', width: colW - 8}),
        k.text(item.value, cx.toFixed(1), crY + 58, {size: 21, weight: 700, fill: c.ink, anchor: 'middle', width: colW - 8, num: true}),
        k.text(item.sub, cx.toFixed(1), crY + 76, {size: 11, fill: c.muted, anchor: 'middle', width: colW - 8}),
      );
    });

    // 撕副券区
    out.push(k.seal(view.owner, lx, tearY + 24, 34, c.band));
    const cast = view.owner.name ? `领衔 · ${view.owner.name}` : '匿名映演';
    out.push(k.text(cast, lx + 44, tearY + 48, {size: 21, weight: 700, fill: c.ink, width: 220}));
    const seatTag = k.has(view, 'streak') ? `连映第 ${m.streak} 天` : `共 ${m.days} 天`;
    out.push(k.badge(seatTag, rx, tearY + 26, {h: 28, px: 12, size: 13, weight: 700, fg: c.band, stroke: c.band, strokeWidth: 1.5, align: 'right', maxW: 140, num: true}).svg);
    out.push(
      k.lines(k.subline(view), lx, tearY + 90, 22, {size: 14.5, weight: 600, fill: c.ink, width: span, maxLines: 2}),
      k.text(k.toolsLine(view) || 'ADMIT ONE · COVEY', lx, iy + ih - 18, {size: 11.5, weight: 600, fill: c.muted, width: 250, mono: true}),
      k.text(view.footnote || `NO. ${String(view.date_key || '').replace(/-/g, '')}`, rx, iy + ih - 18, {size: 11.5, weight: 600, fill: c.muted, anchor: 'end', width: 180, mono: !view.footnote}),
    );

    // 四角与中腰圆形裁切缺口
    [[tx, ty], [tx + tw, ty], [tx, ty + th], [tx + tw, ty + th], [tx, tearY], [tx + tw, tearY]].forEach(([px, py]) => {
      out.push(`<circle cx="${px}" cy="${py}" r="15" fill="${c.backdrop}"/>`);
    });
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m09', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
