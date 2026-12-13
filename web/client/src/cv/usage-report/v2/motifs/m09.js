// m09 老电影票根：复古暖杏卡纸 + 酒红双框 + 带刻度电影胶片齿孔曝光条 + 撕副券。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '暖杏酒红', backdrop: '#2B1F1E', paper: '#F4E8D1', stub: '#EADBC0', ink: '#4A141A', muted: '#6D4B3B', band: '#7E1D26', band_ink: '#F4E8D1', film: '#231918', filmHi: '#C83B3F', filmDay: '#F4E8D1', rule: '#B89D7A'},
    {name: '怀旧米青', backdrop: '#1E2A2E', paper: '#F1ECE0', stub: '#E5DEC9', ink: '#173A42', muted: '#465D61', band: '#1D4D58', band_ink: '#F1ECE0', film: '#192326', filmHi: '#D48A36', filmDay: '#F1ECE0', rule: '#A5B2AE'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const tx = 40, ty = 30, tw = 520, th = 760, tearY = 566;
    const ix = tx + 18, iy = ty + 18, iw = tw - 36, ih = th - 36;
    const lx = ix + 24, rx = ix + iw - 24, span = rx - lx;
    const isDaily = view.period === 'daily';
    const cards = k.cards(view).slice(0, 3);
    const cutTxt = k.cutoffText(view);
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m09">`,
      `<defs>${k.hatchDef('m09-hatch', c.filmDay, 0.55, 6)}</defs>`,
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

    // 主看板大数字（tspan 居中同基线紧排）
    const kicker = `${isDaily ? '全天加映' : `近 ${m.days} 天连映`} · 折合 ${k.one(m.workdays)} 个工作日`;
    out.push(
      k.text(kicker, W / 2, iy + 92, {size: 14.5, weight: 700, fill: c.muted, anchor: 'middle', width: span, track: 1.2}),
      k.numUnit(k.one(m.hours), '小时', W / 2, iy + 174, {
        size: 82, unitSize: 27, weight: 800, unitWeight: 700, fill: c.band, anchor: 'middle', width: span, track: -2, dx: 10,
      }),
      k.text(`“${k.headline(view)}”`, W / 2, iy + 212, {size: 21, weight: 700, fill: c.ink, family: k.SERIF, anchor: 'middle', width: span}),
    );

    // 35mm 电影胶片曝光条（补齐刻度与图例，红柱统一标峰值，末日未完结斜纹）
    const fx = lx, fy = iy + 234, fw = span, fh = 84;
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
      const top = Math.max(...hourly, 0.001);
      const pk = k.peakInfo(view).index;
      const cut = k.cutoffHour(view).decimal;
      const bw = 12, step = (fw - 16 - bw) / 23;
      hourly.forEach((v, i) => {
        const bx = fx + 8 + i * step;
        const future = Boolean(view.partial && i >= Math.ceil(cut) && cut < 24);
        if (future) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${fy + 52}" width="${bw}" height="12" fill="url(#m09-hatch)" stroke="${c.filmDay}" stroke-opacity="0.45" stroke-width="0.8"/>`);
        } else if (v > 0) {
          const bh = Math.max(7, (v / top) * 46);
          out.push(`<rect x="${bx.toFixed(1)}" y="${(fy + 64 - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${i === pk ? c.filmHi : c.filmDay}"/>`);
        }
      });
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx2 = anc === 'start' ? fx : anc === 'end' ? fx + fw : fx + 8 + hr * step + bw / 2;
        out.push(k.text(lbl, tx2.toFixed(1), fy + fh + 18, {size: 12.5, weight: 600, fill: c.muted, anchor: anc, mono: true}));
      });
    } else {
      const days = view.series.days || [];
      const top = Math.max(...days.map(d => d.hours), 0.001);
      const pk = k.peakInfo(view).index;
      const step = (fw - 16) / Math.max(1, days.length), bw = Math.min(44, step * 0.72);
      days.forEach((d, i) => {
        const bx = fx + 8 + i * step + (step - bw) / 2;
        const isLastPartial = Boolean(view.partial && i === days.length - 1);
        if (d.hours > 0) {
          const bh = Math.max(8, (d.hours / top) * 46);
          if (isLastPartial) {
            out.push(`<rect x="${bx.toFixed(1)}" y="${(fy + 64 - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m09-hatch)" stroke="${c.filmDay}" stroke-width="1.5"/>`);
          } else {
            out.push(`<rect x="${bx.toFixed(1)}" y="${(fy + 64 - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${i === pk ? c.filmHi : c.filmDay}"/>`);
          }
        }
        const wkLbl = isLastPartial ? `${d.weekday}*` : d.weekday;
        out.push(k.text(wkLbl, (bx + bw / 2).toFixed(1), fy + fh + 18, {size: 13, weight: 700, fill: c.muted, anchor: 'middle'}));
      });
    }

    // 三栏演职表实绩
    const crY = iy + 356;
    out.push(
      `<line x1="${lx}" y1="${crY}" x2="${rx}" y2="${crY}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${lx}" y1="${crY + 98}" x2="${rx}" y2="${crY + 98}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );
    const colW = span / Math.max(1, cards.length);
    cards.forEach((item, idx) => {
      const cx = lx + (idx + 0.5) * colW;
      out.push(
        k.text(item.label, cx.toFixed(1), crY + 28, {size: 13.5, fill: c.muted, anchor: 'middle', width: colW - 8}),
        k.text(item.value, cx.toFixed(1), crY + 62, {size: 22, weight: 700, fill: c.ink, anchor: 'middle', width: colW - 8, num: true}),
        k.text(item.sub, cx.toFixed(1), crY + 84, {size: 12.5, fill: c.muted, anchor: 'middle', width: colW - 8}),
      );
    });

    // 撕副券区
    out.push(k.seal(view.owner, lx, tearY + 22, 34, c.band));
    const cast = view.owner.name ? `领衔 · ${view.owner.name}` : '匿名映演';
    out.push(k.text(cast, lx + 44, tearY + 46, {size: 21, weight: 700, fill: c.ink, width: 220}));
    const seatTag = k.has(view, 'streak') ? `连映第 ${m.streak} 天` : `共 ${m.days} 天`;
    out.push(k.badge(seatTag, rx, tearY + 24, {h: 28, px: 12, size: 13.5, weight: 700, fg: c.band, stroke: c.band, strokeWidth: 1.5, align: 'right', maxW: 145, num: true}).svg);
    out.push(
      k.lines(k.subline(view), lx, tearY + 86, 23, {size: 15, weight: 600, fill: c.ink, width: span, maxLines: 2}),
      k.text(k.toolsLine(view) || 'ADMIT ONE · COVEY', lx, iy + ih - 18, {size: 13, weight: 600, fill: c.muted, width: 245, mono: true}),
      k.text(cutTxt || `NO. ${String(view.date_key || '').replace(/-/g, '')}`, rx, iy + ih - 18, {size: 13, weight: 600, fill: c.muted, anchor: 'end', width: 185, mono: !cutTxt}),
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
