// m15 机械并发峰值表：深墨绿/锻黑金属外壳 + 四角斜槽螺钉 + 动态量程机械模拟表盘 + 每日峰值刻字底牌。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '墨绿表盘', paper: '#294847', frame: '#1D3534', bevel: '#416866', ink: '#F4F1E8', muted: '#C2D3D1', dial: '#F3EFE4', dialInk: '#1A1C1B', dialMuted: '#4B504E', band: '#C93A22', band_ink: '#FFFFFF', plate: '#D4DCD7', plateInk: '#1A2422', plateHi: '#1B2120', plateHiInk: '#F4F1E8', screw: '#9FB3B0', screwSlot: '#1D3534'},
    {name: '锻黑黄铜', paper: '#202226', frame: '#131518', bevel: '#3B4048', ink: '#F4F1E8', muted: '#B6BDC6', dial: '#F4EFE2', dialInk: '#17181A', dialMuted: '#4E5156', band: '#C4451C', band_ink: '#FFFFFF', plate: '#D9D4C8', plateInk: '#1A1C1E', plateHi: '#17191C', plateHiInk: '#F4F1E8', screw: '#9FA4AB', screwSlot: '#131518'},
  ];

  function screw(cx, cy, deg, c) {
    return `<g transform="translate(${cx},${cy}) rotate(${deg})">`
      + `<circle cx="0" cy="0" r="9.5" fill="${c.frame}"/>`
      + `<circle cx="0" cy="0" r="8" fill="${c.screw}" stroke="${c.bevel}" stroke-width="1"/>`
      + `<line x1="-5.5" y1="0" x2="5.5" y2="0" stroke="${c.screwSlot}" stroke-width="2.2" stroke-linecap="round"/>`
      + `</g>`;
  }

  // 动态仪表盘量程：5 档整刻度，峰值超过量程 90% 自动升档留余量，避免指针顶死终点
  function gaugeCap(peak) {
    const p = Math.max(1, Number(peak || 0));
    for (const cap of [5, 10, 15, 20, 25, 30, 40, 50, 60, 80, 100, 125, 150, 200]) {
      if (p <= cap * 0.9) return cap;
    }
    return Math.ceil((p / 0.9) / 25) * 25;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const hasPeak = k.has(view, 'peak') && Number(m.peak || 0) >= 2;
    const peakVal = Math.max(0, Number(m.peak || 0));
    const cap = gaugeCap(Math.max(peakVal, 5));
    const parallelAvg = Number(m.parallel_avg || 0);
    const over10 = Number(m.over10_hours || 0);

    // 统一表盘几何参数（零点 148° → 满刻度 392°，共 244° 扫角；指针尖收在数字圈内，下半盘文字在极限扫角下方，几何上永不相交）
    const cx = 300, cy = 368, dialR = 198, tickR = 178, labelR = 148, needleR = 114, tailR = 26;
    const angleOf = v => (148 + (Math.max(0, Math.min(cap, v)) / cap) * 244) * Math.PI / 180;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m15">`,
      `<defs>${k.grainDef('m15-grain', '#FFFFFF', 0.032)}</defs>`,
      // 金属外壳与斜切双框
      `<rect width="${W}" height="${H}" fill="${c.frame}"/>`,
      `<rect x="14" y="14" width="${W - 28}" height="${H - 28}" rx="18" fill="${c.paper}" stroke="${c.bevel}" stroke-width="2.5"/>`,
      `<rect x="14" y="14" width="${W - 28}" height="${H - 28}" rx="18" fill="url(#m15-grain)"/>`,
      `<rect x="26" y="26" width="${W - 52}" height="${H - 52}" rx="12" fill="none" stroke="${c.frame}" stroke-width="1.5"/>`,
      // 四角一字槽斜角螺钉（角度各异）
      screw(46, 46, -32, c),
      screw(W - 46, 46, 24, c),
      screw(46, H - 46, 48, c),
      screw(W - 46, H - 46, -18, c),
      // 顶部蚀刻铭牌
      k.text(hidden ? 'COVEY  /  并发峰值记录表' : `COVEY  /  ${view.owner.name} · 并发峰值表`, W / 2, 74, {size: 21, weight: 700, fill: c.ink, anchor: 'middle', width: 420, track: 0.8}),
      `<line x1="60" y1="98" x2="${W - 60}" y2="98" stroke="${c.bevel}" stroke-width="1.5"/>`,
    ];

    // 圆形机械表盘（外黑圈 + 金属磨砂圈 + 象牙盘面 + 内暗环）
    out.push(
      `<circle cx="${cx}" cy="${cy + 6}" r="${dialR + 28}" fill="${c.frame}" fill-opacity="0.55"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${dialR + 26}" fill="#141818"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${dialR + 14}" fill="#BFC7C4"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${dialR + 6}" fill="#222625"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${dialR}" fill="${c.dial}"/>`,
      `<circle cx="${cx}" cy="${cy}" r="${dialR - 5}" fill="none" stroke="#D8D2C3" stroke-width="2"/>`,
    );

    // 25 格精细刻度与 6 个主数字刻度
    const majorCount = 5;
    const minorTotal = 25;
    for (let i = 0; i <= minorTotal; i += 1) {
      const val = (i / minorTotal) * cap;
      const a = angleOf(val);
      const isMajor = i % (minorTotal / majorCount) === 0;
      const rOuter = tickR + 6;
      const rInner = isMajor ? tickR - 14 : tickR - 5;
      const x1 = cx + rInner * Math.cos(a), y1 = cy + rInner * Math.sin(a);
      const x2 = cx + rOuter * Math.cos(a), y2 = cy + rOuter * Math.sin(a);
      out.push(`<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${c.dialInk}" stroke-width="${isMajor ? 2.8 : 1.3}" stroke-linecap="round"/>`);
      if (isMajor) {
        const lx2 = cx + labelR * Math.cos(a);
        const ly2 = cy + labelR * Math.sin(a) + 8;
        out.push(k.text(k.one(val), lx2.toFixed(1), ly2.toFixed(1), {size: 21, weight: 800, fill: c.dialInk, anchor: 'middle', mono: true}));
      }
    }

    // 峰值红色指针（尖端缩进数字圈内不压刻度）与外圈刻度红点（共用 angleOf）
    const pAng = angleOf(peakVal);
    const tipX = cx + needleR * Math.cos(pAng), tipY = cy + needleR * Math.sin(pAng);
    const tailX = cx - tailR * Math.cos(pAng), tailY = cy - tailR * Math.sin(pAng);
    const perpX = -Math.sin(pAng), perpY = Math.cos(pAng);
    const dotX = cx + (tickR + 6) * Math.cos(pAng), dotY = cy + (tickR + 6) * Math.sin(pAng);

    // 盘面内部文字全收至下半盘安全区（y >= cy + 88），上半盘与数字圈完全留给指针扫过
    const peakSub = hasPeak
      ? (m.peak_at ? `${m.peak_at} 首次达到` : '本期最高同时运行')
      : '单路平稳推进';
    out.push(
      k.text('最多同时运行', cx, cy + 88, {size: 16.5, weight: 700, fill: c.dialMuted, anchor: 'middle'}),
      k.numUnit(String(peakVal), '个 AI', cx, cy + 136, {
        size: 46, unitSize: 22, weight: 900, unitWeight: 800, fill: c.dialInk, anchor: 'middle', width: 176, track: -2, dx: 7,
      }),
      k.text(peakSub, cx, cy + 168, {size: 15.5, weight: 800, fill: c.band, anchor: 'middle', width: 205}),
      // 机械红指针 + 双层铆钉轴帽 + 外圈刻度红点
      `<polygon data-needle="m15" points="${(tipX).toFixed(1)},${(tipY).toFixed(1)} ${(cx + perpX * 6).toFixed(1)},${(cy + perpY * 6).toFixed(1)} ${(tailX + perpX * 7.5).toFixed(1)},${(tailY + perpY * 7.5).toFixed(1)} ${(tailX - perpX * 7.5).toFixed(1)},${(tailY - perpY * 7.5).toFixed(1)} ${(cx - perpX * 6).toFixed(1)},${(cy - perpY * 6).toFixed(1)}" fill="${c.band}" stroke="${c.dialInk}" stroke-width="1"/>`,
      `<circle cx="${dotX.toFixed(1)}" cy="${dotY.toFixed(1)}" r="6" fill="${c.band}" stroke="${c.dial}" stroke-width="1.5"/>`,
      `<circle cx="${cx}" cy="${cy}" r="18" fill="#2A2E2D" stroke="${c.dial}" stroke-width="2"/>`,
      `<circle cx="${cx}" cy="${cy}" r="10" fill="#B5BDB9"/>`,
      `<circle cx="${cx}" cy="${cy}" r="4.5" fill="${c.band}"/>`,
    );

    // 下方嵌入式金属铭牌（周报：每日峰值 7 格；日报：无小时级并发，不造假小时表，列三格真实运行参数）
    const px = 46, py = 626, pw = W - 92, ph = 98;
    out.push(
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="8" fill="${c.plate}" stroke="${c.frame}" stroke-width="2.5"/>`,
    );
    if (!isDaily) {
      const rawDays = view.series.days || [];
      const isChunked = rawDays.length > 7;
      let slots;
      if (isChunked) {
        // 30/90/全部周期把逐日峰值压成 7 段每段取最高并发，避免底部数字窗挤叠
        const n = 7;
        slots = [];
        for (let i = 0; i < n; i += 1) {
          const s0 = Math.floor((i * rawDays.length) / n);
          const s1 = Math.floor(((i + 1) * rawDays.length) / n);
          const seg = rawDays.slice(s0, Math.max(s0 + 1, s1));
          let segPeak = 0;
          seg.forEach(d => { const p = Number(d.peak || 0); if (p > segPeak) segPeak = p; });
          const first = seg[0] || {};
          slots.push({
            label: k.shortDate(first.date || ''),
            peak: segPeak,
            isPartial: Boolean(view.partial && i === n - 1),
          });
        }
      } else {
        slots = rawDays.map((d, i) => ({
          label: d.weekday,
          peak: Number(d.peak || 0),
          isPartial: Boolean(view.partial && i === rawDays.length - 1),
        }));
      }
      const colW = pw / Math.max(1, slots.length);
      let bestIdx = 0;
      slots.forEach((d, i) => { if (d.peak > (slots[bestIdx] ? slots[bestIdx].peak : -1)) bestIdx = i; });
      slots.forEach((d, idx) => {
        const bx = px + idx * colW;
        const hi = idx === bestIdx && d.peak > 0;
        if (hi) {
          out.push(`<rect x="${(bx + 2).toFixed(1)}" y="${py + 2}" width="${(colW - 4).toFixed(1)}" height="${ph - 4}" rx="4" fill="${c.plateHi}"/>`);
        } else if (idx > 0) {
          out.push(`<line x1="${bx.toFixed(1)}" y1="${py + 12}" x2="${bx.toFixed(1)}" y2="${py + ph - 12}" stroke="${c.frame}" stroke-opacity="0.24" stroke-width="1.2"/>`);
        }
        const wk = d.isPartial ? `${d.label}*` : d.label;
        out.push(
          k.text(wk, (bx + colW / 2).toFixed(1), py + 32, {size: isChunked ? 13 : 16, weight: 700, fill: hi ? c.plateHiInk : c.plateInk, opacity: hi ? 0.9 : 0.72, anchor: 'middle'}),
          k.text(String(d.peak), (bx + colW / 2).toFixed(1), py + 76, {size: 32, weight: 900, fill: hi ? c.plateHiInk : c.plateInk, anchor: 'middle', num: true}),
        );
      });
    } else {
      const cols = [
        {k: '首次冲顶', v: m.peak_at || '全天平稳', hi: true},
        {k: parallelAvg > 0 ? '平均同时跑' : '当日累计', v: parallelAvg > 0 ? `${k.one(parallelAvg)} 个` : `${k.one(m.hours)} 小时`, hi: false},
        {k: over10 >= 0.5 ? '10 路以上' : '全天做完', v: over10 >= 0.5 ? `${k.one(over10)} 小时` : `${k.comma(m.done)} 轮`, hi: false},
      ];
      const colW = pw / 3;
      cols.forEach((col, idx) => {
        const bx = px + idx * colW;
        if (idx > 0) {
          out.push(`<line x1="${bx.toFixed(1)}" y1="${py + 14}" x2="${bx.toFixed(1)}" y2="${py + ph - 14}" stroke="${c.frame}" stroke-opacity="0.28" stroke-width="1.5"/>`);
        }
        out.push(
          k.text(col.k, (bx + colW / 2).toFixed(1), py + 32, {size: 15, weight: 700, fill: c.plateInk, opacity: 0.72, anchor: 'middle'}),
          k.text(col.v, (bx + colW / 2).toFixed(1), py + 74, {size: 26, weight: 900, fill: col.hi ? c.band : c.plateInk, anchor: 'middle', width: colW - 14, num: true}),
        );
      });
    }

    // 底部刻字说明
    const footKind = (view.series.days || []).length > 7 ? '分段峰值' : '每日峰值';
    const footRange = isDaily
      ? `单日峰值记录  /  ${String(view.until || '').replace(/-/g, '.')}`
      : `${footKind}  /  ${k.shortDate(view.since)} – ${k.shortDate(view.until)}`;
    const avgExtra = !isDaily && parallelAvg > 0 ? ` · 平均 ${k.one(parallelAvg)} 路` : '';
    const footTxt = cutTxt ? `${footRange}  * ${cutTxt}` : `${footRange}${avgExtra}`;
    out.push(
      k.text(footTxt, W / 2, 764, {size: 16, weight: 700, fill: c.muted, anchor: 'middle', width: 450, num: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m15', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
