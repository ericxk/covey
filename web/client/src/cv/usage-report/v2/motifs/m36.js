// m36 夜班交接本：横线缝装值班账本，真实记录两句消息之间的离席时段推进量与多晚交接索引（绝不猜测作息）。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '台灯账本',
      backdrop: '#232833',
      shadow: '#12151C',
      paper: '#FBF7EE',
      spine: '#2B3A55',
      spine_ink: '#FBF7EE',
      ink: '#171E2B',
      muted: '#4D5768',
      line: '#DDD6C8',
      margin: '#C46858',
      bar: '#2B4C7E',
      accent: '#B33522',
      band: '#1D2940',
      band_ink: '#FBF7EE',
      tab: '#F1EAD9',
    },
    {
      name: '墨青交班册',
      backdrop: '#1E2A26',
      shadow: '#101815',
      paper: '#F6F9F6',
      spine: '#1C4739',
      spine_ink: '#F6F9F6',
      ink: '#14231E',
      muted: '#445952',
      line: '#D0DBD5',
      margin: '#BD5D4C',
      bar: '#1F5C48',
      accent: '#AD3320',
      band: '#18362C',
      band_ink: '#F6F9F6',
      tab: '#E7F0EB',
    },
  ];

  function validClock(raw, fallback) {
    const s = typeof raw === 'string' ? raw.trim() : '';
    return /^\d{1,2}:\d{2}$/.test(s) ? s.padStart(5, '0') : fallback;
  }

  function clockHour(str) {
    const m = /^(\d{2}):(\d{2})$/.exec(str);
    return m ? Number(m[1]) + Number(m[2]) / 60 : 0;
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const sleepAux = k.coverageNote(view, 'sleep');

    const rawSleep = k.has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0 ? m.sleep : null;
    const validSleeps = k.has(view, 'sleep') && Array.isArray(m.sleeps)
      ? m.sleeps.filter(s => s && Number(s.ai_hours || 0) > 0)
      : [];
    const night = rawSleep || validSleeps[validSleeps.length - 1] || null;

    const fromStr = night ? validClock(night.from, '') : '';
    const toStr = night ? validClock(night.to, '') : '';
    const hasClocks = Boolean(fromStr && toStr);
    const awayH = night ? Number(night.away_hours || 0) : 0;
    const aiH = night ? Number(night.ai_hours || 0) : 0;
    const doneN = night ? Math.round(Number(night.done || 0)) : 0;
    const topicsN = night ? Math.round(Number(night.topics || 0)) : 0;

    const nx = 30, ny = 24, nw = 532, nh = 772;
    const spineW = 30;
    const marginX = nx + spineW + 28; // 88
    const lx = marginX + 18; // 106
    const rx = nx + nw - 26; // 536
    const span = rx - lx; // 430

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m36">`,
      `<defs>${k.grainDef('m36-grain', c.ink, 0.026)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,

      // 账本投影 + 右侧叠页厚边 + 纸本主体
      `<rect x="${nx + 10}" y="${ny + 12}" width="${nw + 6}" height="${nh}" rx="4" fill="${c.shadow}" fill-opacity="0.55"/>`,
      `<rect x="${nx + nw - 2}" y="${ny + 5}" width="8" height="${nh - 10}" rx="2" fill="${c.tab}" stroke="${c.line}" stroke-width="1"/>`,
      `<rect x="${nx + nw - 5}" y="${ny + 2}" width="6" height="${nh - 4}" rx="1.5" fill="${c.paper}" stroke="${c.line}" stroke-width="1"/>`,
      `<rect x="${nx}" y="${ny}" width="${nw}" height="${nh}" rx="4" fill="${c.paper}"/>`,
      `<rect x="${nx}" y="${ny}" width="${nw}" height="${nh}" rx="4" fill="url(#m36-grain)"/>`,

      // 左侧布面装订书脊与缝线
      `<path d="M ${nx + 4} ${ny} H ${nx + spineW} V ${ny + nh} H ${nx + 4} Q ${nx} ${ny + nh} ${nx} ${ny + nh - 4} V ${ny + 4} Q ${nx} ${ny} ${nx + 4} ${ny} Z" fill="${c.spine}"/>`,
    ];

    for (let i = 0; i < 6; i += 1) {
      const sy = ny + 82 + i * 120;
      out.push(
        `<line x1="${nx + 8}" y1="${sy}" x2="${nx + spineW - 6}" y2="${sy}" stroke="${c.spine_ink}" stroke-opacity="0.52" stroke-width="2" stroke-linecap="round"/>`,
        `<circle cx="${nx + 8}" cy="${sy}" r="1.5" fill="${c.spine_ink}" fill-opacity="0.65"/>`,
        `<circle cx="${nx + spineW - 6}" cy="${sy}" r="1.5" fill="${c.spine_ink}" fill-opacity="0.65"/>`,
      );
    }

    // 账本红边线与水平横格线
    out.push(`<line x1="${marginX}" y1="${ny + 12}" x2="${marginX}" y2="${ny + nh - 12}" stroke="${c.margin}" stroke-opacity="0.58" stroke-width="1.3"/>`);
    for (let ry = ny + 132; ry <= ny + nh - 44; ry += 32) {
      out.push(`<line x1="${nx + spineW + 6}" y1="${ry}" x2="${nx + nw - 12}" y2="${ry}" stroke="${c.line}" stroke-opacity="0.68" stroke-width="1"/>`);
    }

    // 账本抬头
    const subMeta = sleepAux ? `${view.label} · ${sleepAux}` : view.label;
    out.push(
      k.text('COVEY 夜班交接本', lx, ny + 56, {size: 25, weight: 800, fill: c.ink, family: k.SERIF, track: 1.5, width: 310}),
      k.badge('值班交接', rx, ny + 32, {h: 26, px: 11, size: 12.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', rx: 3}).svg,
      k.text(subMeta, lx, ny + 84, {size: 13.5, weight: 600, fill: c.muted, width: span, num: true}),
      `<line x1="${lx}" y1="${ny + 100}" x2="${rx}" y2="${ny + 100}" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${lx}" y1="${ny + 104}" x2="${rx}" y2="${ny + 104}" stroke="${c.ink}" stroke-width="0.9"/>`,
    );

    // 交班与接班时间轴（只写客观消息时刻，不猜人是否入睡，缺记录时绝不造 00:00/07:00）
    const tlY = ny + 186;
    const midX = lx + span / 2;
    out.push(
      k.text('交班 · 最后一句', lx, ny + 134, {size: 13, weight: 700, fill: c.muted}),
      k.text('接班 · 下一句', rx, ny + 134, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
      k.text(fromStr || '—', lx, tlY, {size: 40, weight: 900, fill: c.ink, mono: true, width: 145}),
      k.text(toStr || '—', rx, tlY, {size: 40, weight: 900, fill: c.accent, anchor: 'end', mono: true, width: 145}),
      `<line x1="${lx + 144}" y1="${tlY - 12}" x2="${rx - 144}" y2="${tlY - 12}" stroke="${c.muted}" stroke-width="1.6" stroke-dasharray="4 4"/>`,
      `<polygon points="${rx - 138},${tlY - 12} ${rx - 148},${tlY - 17} ${rx - 148},${tlY - 7}" fill="${c.accent}"/>`,
      k.badge(awayH > 0 ? `间隔 ${k.one(awayH)} 小时` : '暂无离席记录', midX, tlY - 40, {
        h: 24, px: 10, size: 12, weight: 700, bg: c.tab, fg: c.ink, stroke: c.line, align: 'center', rx: 12, num: true,
      }).svg,
    );
    if (!isDaily && night && night.date) {
      out.push(k.text(`最忙交接 · ${k.shortDate(night.date)} 早班前`, midX, tlY + 18, {
        size: 12.5, weight: 700, fill: c.muted, anchor: 'middle', num: true,
      }));
    }

    // 核心交接账目框（两句之间 AI 推进小时 + 轮次/话题，严格跳过 0 项）
    const boxY = ny + 228, boxH = 122;
    const subParts = [];
    if (doneN > 0) subParts.push(`完成 ${k.comma(doneN)} 轮`);
    if (topicsN > 0) subParts.push(`推进 ${k.comma(topicsN)} 个话题`);
    const deliverySub = subParts.length ? subParts.join(' · ') : '离席时段照常运转';

    out.push(
      `<rect x="${lx}" y="${boxY}" width="${span}" height="${boxH}" fill="${c.tab}" stroke="${c.line}" stroke-width="1.2"/>`,
      `<rect x="${lx}" y="${boxY}" width="5" height="${boxH}" fill="${c.accent}"/>`,
      k.text('离席时段 AI 累计推进', lx + 20, boxY + 28, {size: 14, weight: 700, fill: c.muted}),
      k.numUnit(k.one(aiH), '小时', lx + 18, boxY + 86, {
        size: 56, unitSize: 22, weight: 900, unitWeight: 700, fill: c.accent, width: span - 36, track: -2, dx: 8,
      }),
      k.text(deliverySub, lx + 20, boxY + 110, {size: 14.5, weight: 700, fill: c.ink, width: span - 36, num: true}),
    );

    // 中部实测记录区：多日且有多晚记录时画各晚交接索引表，单日画 00–12 点实测逐时条
    const secY = ny + 382;
    if (!isDaily && validSleeps.length >= 2) {
      const shown = validSleeps.slice(-6);
      const maxAi = Math.max(...shown.map(s => Number(s.ai_hours || 0)), 0.1);
      out.push(
        k.text(`本期夜班交接索引（共 ${validSleeps.length} 次）`, lx, secY, {size: 14, weight: 800, fill: c.ink, width: 280}),
        k.text('推进工时', rx, secY, {size: 13, weight: 700, fill: c.muted, anchor: 'end'}),
      );
      const rowH = 31;
      const barX = lx + 178, barMaxW = 166;
      shown.forEach((s, idx) => {
        const ry = secY + 30 + idx * rowH;
        const val = Number(s.ai_hours || 0);
        const hi = Math.abs(val - maxAi) < 0.05;
        const bw = Math.max(6, (val / maxAi) * barMaxW);
        const spanClock = `${validClock(s.from, '00:00')}–${validClock(s.to, '07:00')}`;
        out.push(
          k.text(k.shortDate(s.date), lx, ry, {size: 13.5, weight: hi ? 800 : 600, fill: hi ? c.accent : c.ink, mono: true}),
          k.text(spanClock, lx + 56, ry, {size: 13, weight: 600, fill: c.muted, mono: true}),
          `<rect x="${barX}" y="${ry - 10}" width="${barMaxW}" height="10" fill="${c.line}" fill-opacity="0.5"/>`,
          `<rect x="${barX}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="${hi ? c.accent : c.bar}"/>`,
          k.text(`${k.one(val)} h`, rx, ry, {size: 14, weight: hi ? 900 : 700, fill: hi ? c.accent : c.ink, anchor: 'end', mono: true}),
        );
      });
    } else {
      const hourly = (view.series && view.series.hourly) || new Array(24).fill(0);
      const slice = hourly.slice(0, 12).map(v => Number(v || 0));
      const maxH = Math.max(...slice, 0.1);
      const pkH = slice.reduce((best, cur, i) => (cur > slice[best] ? i : best), 0);
      const fHr = hasClocks ? clockHour(fromStr) : 0;
      const tHr = hasClocks ? clockHour(toStr) : 0;
      const winStart = hasClocks ? (fHr >= 18 ? 0 : Math.max(0, Math.min(12, fHr))) : 0;
      const winEnd = hasClocks ? Math.max(winStart, Math.min(12, tHr)) : 0;

      const chartTop = secY + 20, chartH = 148, baseY = chartTop + chartH;
      const step = span / 12;
      const bw = Math.floor(step * 0.62);
      out.push(
        k.text('00–12 点逐时推进', lx, secY, {size: 14, weight: 800, fill: c.ink}),
        k.text(slice[pkH] > 0 ? `峰值 ${k.pad2(pkH)}:00 · ${k.one(slice[pkH])} 小时` : '区间平稳推进', rx, secY, {
          size: 13, weight: 700, fill: c.accent, anchor: 'end', num: true,
        }),
      );
      if (winEnd > winStart) {
        const sx = lx + winStart * step;
        const sw = (winEnd - winStart) * step;
        out.push(`<rect x="${sx.toFixed(1)}" y="${chartTop}" width="${sw.toFixed(1)}" height="${chartH}" fill="${c.tab}" fill-opacity="0.9"/>`);
      }
      out.push(`<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.4"/>`);
      slice.forEach((v, h) => {
        const bx = lx + h * step + (step - bw) / 2;
        if (v > 0) {
          const bh = Math.max(5, (v / maxH) * (chartH - 12));
          const inWin = h >= Math.floor(winStart) && h < Math.ceil(winEnd);
          const fill = h === pkH ? c.accent : (inWin ? c.bar : c.muted);
          out.push(`<rect x="${bx.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${fill}" fill-opacity="${inWin || h === pkH ? 1 : 0.45}"/>`);
        }
        if (h % 2 === 0 || h === pkH) {
          out.push(k.text(k.pad2(h), (bx + bw / 2).toFixed(1), baseY + 18, {
            size: 11.5, weight: h === pkH ? 800 : 600, fill: h === pkH ? c.accent : c.muted, anchor: 'middle', mono: true,
          }));
        }
      });
    }

    // 底部非夜班家族交班附注 + 签收印章
    const comp = k.dedupCopy(view, ['night', 'hours']);
    const noteY = ny + 628;
    const signY = ny + 676;
    out.push(
      k.text('交班附注', lx, noteY, {size: 13, weight: 700, fill: c.muted}),
      k.text(comp.title, lx, noteY + 28, {size: 17, weight: 800, fill: c.ink, width: span}),
      `<line x1="${lx}" y1="${signY - 12}" x2="${rx}" y2="${signY - 12}" stroke="${c.ink}" stroke-width="1.4"/>`,
      k.text('接班确认', lx, signY + 14, {size: 12.5, weight: 700, fill: c.muted}),
      k.text(hidden ? '匿名接班' : view.owner.name, lx, signY + 46, {size: 21, weight: 800, fill: c.ink, width: 225}),
      k.text(cutTxt || view.date_key, lx, signY + 70, {size: 12.5, weight: 600, fill: c.muted, mono: !cutTxt, width: 225}),
      // 已交接红章（微倾避开文字）
      `<g transform="translate(${rx - 98},${signY + 38}) rotate(-8)" opacity="0.9">`,
      `<rect x="-38" y="-17" width="76" height="34" rx="3" fill="none" stroke="${c.accent}" stroke-width="2.2"/>`,
      `<rect x="-33" y="-12" width="66" height="24" rx="2" fill="none" stroke="${c.accent}" stroke-width="1"/>`,
      k.text('已交接', 0, 6, {size: 15.5, weight: 900, fill: c.accent, anchor: 'middle'}),
      `</g>`,
      k.seal(view.owner, rx - 42, signY + 16, 42, c.accent),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m36', render, {palettes: PALETTES, heroFamilies: ['night'], requires: ['sleep'], series: 'print'});
})(typeof window !== 'undefined' ? window : globalThis);
