// m11 复古卡带封壳：1980s 盒式磁带 + 左右卷盘半径按夜/日班工时动态变化。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '奶油橙黑', paper: '#F4EFE4', card: '#FFFDF8', ink: '#1B1B19', muted: '#5D564A', band: '#C84418', band_ink: '#FFFDF8', shell: '#262623', roll: '#3D3831', s3: '#EAB038', s4: '#2F6B60', rule: '#D8D1C2'},
    {name: '淡灰墨青', paper: '#EEF1EF', card: '#FAFDFB', ink: '#172326', muted: '#4D5C60', band: '#176653', band_ink: '#FAFDFB', shell: '#1F282B', roll: '#354247', s3: '#E09C34', s4: '#B8452C', rule: '#CFD7D4'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const leftH = Math.max(0, m.night_hours);
    const rightH = Math.max(0, m.hours - leftH);
    const total = Math.max(0.01, leftH + rightH);
    const rLeft = Math.round(32 + (leftH / total) * 34);
    const rRight = Math.round(32 + (rightH / total) * 34);
    const tapeCode = `C-${Math.max(10, Math.round(m.hours))}`;
    const cards = k.cards(view).slice(0, 3);
    const lx = 36, rx = 564, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m11">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      // 顶部经典四色彩条
      `<rect x="${lx}" y="28" width="212" height="14" fill="${c.ink}"/>`,
      `<rect x="${lx + 212}" y="28" width="140" height="14" fill="${c.band}"/>`,
      `<rect x="${lx + 352}" y="28" width="106" height="14" fill="${c.s3}"/>`,
      `<rect x="${lx + 458}" y="28" width="70" height="14" fill="${c.s4}"/>`,
      // 磁带型号与周期标
      k.text(`COVEY ${tapeCode} 磁带`, lx, 78, {size: 23, weight: 700, fill: c.ink, mono: true, width: 270}),
      k.badge(view.label, rx, 54, {h: 30, px: 14, size: 14, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 245, num: true}).svg,
      `<line x1="${lx}" y1="96" x2="${rx}" y2="96" stroke="${c.ink}" stroke-width="2"/>`,
    ];

    // 盒式磁带外壳（纯 SVG）
    const sx = 36, sy = 114, sw = 528, sh = 276;
    out.push(
      `<g transform="translate(${sx},${sy})">`,
      `<rect x="0" y="0" width="${sw}" height="${sh}" rx="16" fill="${c.ink}"/>`,
      `<rect x="18" y="16" width="${sw - 36}" height="${sh - 32}" rx="10" fill="${c.shell}"/>`,
      `<rect x="38" y="34" width="${sw - 76}" height="162" rx="8" fill="${c.paper}"/>`,
      `<rect x="38" y="34" width="${sw - 76}" height="34" rx="6" fill="${c.band}"/>`,
      k.text(isDaily ? 'SIDE A · 全天双面连播（00:00–24:00）' : `SIDE A · 近 ${m.days} 天连续录制`, 54, 56, {size: 13.5, weight: 700, fill: c.band_ink, width: 320}),
      k.text('HI-BIAS', sw - 54, 56, {size: 12.5, weight: 700, fill: c.band_ink, anchor: 'end', mono: true}),
      // 磁带视窗与左右卷盘
      `<rect x="102" y="86" width="324" height="90" rx="45" fill="${c.ink}"/>`,
      `<clipPath id="m11-win"><rect x="102" y="86" width="324" height="90" rx="45"/></clipPath>`,
      `<g clip-path="url(#m11-win)">`,
      `<circle cx="168" cy="131" r="${rLeft}" fill="${c.roll}"/>`,
      `<circle cx="360" cy="131" r="${rRight}" fill="${c.roll}"/>`,
      `</g>`,
      `<circle cx="168" cy="131" r="22" fill="${c.paper}"/>`,
      `<circle cx="168" cy="131" r="10" fill="${c.ink}"/>`,
      `<circle cx="360" cy="131" r="22" fill="${c.paper}"/>`,
      `<circle cx="360" cy="131" r="10" fill="${c.ink}"/>`,
      // 中间磁带窗读数
      `<rect x="222" y="105" width="84" height="52" rx="4" fill="#2D2B27" stroke="#5A554C" stroke-width="1.5"/>`,
      k.text(`夜 ${k.one(leftH)} 小时`, 264, 126, {size: 11, weight: 700, fill: c.s3, anchor: 'middle', width: 76, num: true}),
      k.text(`日 ${k.one(rightH)} 小时`, 264, 146, {size: 11, weight: 700, fill: c.paper, anchor: 'middle', width: 76, num: true}),
      // 底部磁带梯形壳与四角螺孔
      `<polygon points="108,${sh - 16} 134,212 ${sw - 134},212 ${sw - 108},${sh - 16}" fill="${c.ink}"/>`,
      `<circle cx="168" cy="240" r="8" fill="#464540"/><circle cx="360" cy="240" r="8" fill="#464540"/>`,
      `<circle cx="32" cy="30" r="4.5" fill="#464540"/><circle cx="${sw - 32}" cy="30" r="4.5" fill="#464540"/>`,
      `<circle cx="32" cy="${sh - 30}" r="4.5" fill="#464540"/><circle cx="${sw - 32}" cy="${sh - 30}" r="4.5" fill="#464540"/>`,
      `</g>`,
    );

    // 主角工时条
    const hStr = k.one(m.hours);
    const hSize = k.fit(hStr, 60, 210);
    out.push(
      k.text(hStr, lx, 466, {size: hSize, weight: 800, fill: c.ink, width: 210, track: -2, num: true}),
      k.text('小时', (lx + 8 + k.measure(hStr, hSize)).toFixed(1), 464, {size: 22, weight: 700, fill: c.ink}),
      k.text(k.headline(view), rx, 444, {size: 19, weight: 700, fill: c.band, anchor: 'end', width: 255}),
      k.text('左右卷盘大小 = 凌晨 vs 日间工时', rx, 468, {size: 12.5, fill: c.muted, anchor: 'end', width: 255}),
    );

    // J-Card 曲目笔记框
    const jy = 496, jh = 224;
    out.push(`<rect x="${lx}" y="${jy}" width="${span}" height="${jh}" fill="${c.card}" stroke="${c.ink}" stroke-width="2"/>`);
    const prefixes = ['曲目 A', '曲目 B', '隐藏轨'];
    cards.forEach((item, idx) => {
      const ry = jy + 48 + idx * 66;
      if (idx > 0) out.push(`<line x1="${lx + 22}" y1="${ry - 36}" x2="${rx - 22}" y2="${ry - 36}" stroke="${c.rule}" stroke-width="1.5"/>`);
      out.push(
        k.text(`${prefixes[idx]} · ${item.label}`, lx + 22, ry, {size: 14, weight: 700, fill: c.muted, width: 210}),
        k.text(item.value, rx - 22, ry, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 250, num: true}),
        k.text(item.sub, rx - 22, ry + 20, {size: 12, fill: c.muted, anchor: 'end', width: 250}),
      );
    });

    // 页脚录制人
    out.push(
      k.seal(view.owner, lx, 744, 34, c.ink),
      k.text(view.owner.name ? `录制人 · ${view.owner.name}` : 'Covey 个人磁带', lx + 44, 768, {size: 20, weight: 700, fill: c.ink, width: 260}),
      k.text(view.footnote || `COVEY TAPE · ${view.date_key.slice(0, 4)}`, rx, 768, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 220, mono: !view.footnote}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m11', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
