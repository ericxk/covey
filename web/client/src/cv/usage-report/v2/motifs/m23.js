// m23 针式绿条电费账单：连续针式打印绿条纸 + 左右链孔撕边 + Token/谷电占比与双模型用电结构（缺字段退回工时流水单）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典绿条纸', backdrop: '#4A504D', paper: '#F9FBF8', stripe: '#E4F1E7', ink: '#17271F', muted: '#465B50', band: '#1D523A', band_ink: '#F9FBF8', accent: '#B83422', hole: '#4A504D', perf: '#9BB5A4', rule: '#17271F', subRule: '#BCD1C3'},
    {name: '蓝灰报表纸', backdrop: '#464C54', paper: '#F8FAFC', stripe: '#E6EFF8', ink: '#162336', muted: '#475970', band: '#1A4478', band_ink: '#F8FAFC', accent: '#B83824', hole: '#464C54', perf: '#9EB3CB', rule: '#162336', subRule: '#C0CFE0'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);

    // 链式纸几何：左右各 38px 独立送纸孔带（孔与撕边严格在字栏外）
    const px = 22, py = 20, pw = W - 44, ph = H - 40;
    const perfL = px + 38, perfR = px + pw - 38;
    const lx = perfL + 22, rx = perfR - 22, span = rx - lx;

    // 优先读 v2.2 tokens / models_by_hours / deep_think_share（先查 hidden），绝不把 Token 折算成金额
    const tok = k.has(view, 'tokens') && m.tokens && Number(m.tokens.input || 0) > 0 ? m.tokens : null;
    const hasModels = k.has(view, 'models_by_hours') && Array.isArray(m.models_by_hours) && m.models_by_hours.length > 0;
    const models = hasModels
      ? m.models_by_hours.filter(x => x && x.name && Number(x.share || 0) > 0).slice(0, 4)
      : (m.tools || []).filter(x => x && x.name && Number(x.share || 0) > 0).slice(0, 4);
    const deepThink = k.has(view, 'deep_think_share') ? Number(m.deep_think_share || 0) : 0;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m23">`,
      `<defs>${k.grainDef('m23-grain', c.ink, 0.025)}${k.hatchDef('m23-hatch', c.band, 0.42, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 针式打印纸主体
      `<rect x="${px + 4}" y="${py + 6}" width="${pw}" height="${ph}" fill="#141816" fill-opacity="0.35"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="${c.paper}"/>`,
    ];

    // 经典绿条纸隔行底纹（严格限制在左右撕边内）
    for (let gy = py + 114; gy + 32 <= py + ph - 48; gy += 64) {
      out.push(`<rect x="${perfL + 4}" y="${gy}" width="${perfR - perfL - 8}" height="32" fill="${c.stripe}"/>`);
    }
    out.push(`<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="url(#m23-grain)"/>`);

    // 左右链式送纸圆孔（每侧 15 孔透底）+ 竖撕裂虚线
    out.push(
      `<line x1="${perfL}" y1="${py}" x2="${perfL}" y2="${py + ph}" stroke="${c.perf}" stroke-width="1.3" stroke-dasharray="4 4"/>`,
      `<line x1="${perfR}" y1="${py}" x2="${perfR}" y2="${py + ph}" stroke="${c.perf}" stroke-width="1.3" stroke-dasharray="4 4"/>`,
    );
    for (let i = 0; i < 15; i += 1) {
      const hy = py + 32 + i * 51;
      out.push(
        `<circle cx="${px + 19}" cy="${hy}" r="7.5" fill="${c.hole}" stroke="${c.perf}" stroke-width="1"/>`,
        `<circle cx="${px + pw - 19}" cy="${hy}" r="7.5" fill="${c.hole}" stroke="${c.perf}" stroke-width="1"/>`,
      );
    }

    // 针式报表抬头（等宽点阵风格）
    out.push(
      k.text(tok ? 'COVEY 算力电费账单' : 'COVEY 针式工时流水单', lx, py + 56, {size: 24, weight: 900, fill: c.band, width: 300, track: 1}),
      k.text(view.label, lx, py + 84, {size: 14.5, weight: 700, fill: c.ink, mono: true, width: 270}),
      k.text(cutTxt || '全期已核算', rx, py + 84, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 140}),
      // 右上角微斜双圈结清红章（严格位于顶栏空白处）
      `<g transform="translate(${rx - 44},${py + 44}) rotate(10)" opacity="0.88">`,
      `<rect x="-42" y="-18" width="84" height="36" rx="3" fill="none" stroke="${c.accent}" stroke-width="2.2"/>`,
      `<rect x="-37" y="-13" width="74" height="26" rx="2" fill="none" stroke="${c.accent}" stroke-width="1"/>`,
      k.text(tok ? '已结清' : '已核对', 0, 6, {size: 16, weight: 900, fill: c.accent, anchor: 'middle'}),
      `</g>`,
      `<line x1="${lx}" y1="${py + 98}" x2="${rx}" y2="${py + 98}" stroke="${c.rule}" stroke-width="2.2"/>`,
      `<line x1="${lx}" y1="${py + 102}" x2="${rx}" y2="${py + 102}" stroke="${c.rule}" stroke-width="1"/>`,
    );

    const tokAux = k.coverageNote(view, 'tokens');
    if (tok) {
      // v2.2 完整电费账单视图：总用电（读入）+ 谷电占比（缓存命中）+ 真正产出（写出）+ 双模型用电结构 + 思考档位
      const inStr = k.fmtTokens(tok.input);
      const outStr = k.fmtTokens(tok.output);
      const cacheStr = tok.cache_ratio != null ? k.pct(tok.cache_ratio) : '—';
      const tokLabel = tokAux ? `本期总用电量（读入 Token · ${tokAux}）` : '本期总用电量（读入 Token）';
      out.push(
        k.text(tokLabel, lx, py + 132, {size: 14.5, weight: 700, fill: c.muted, width: span}),
        k.numUnit(inStr, 'Token', lx - 2, py + 194, {
          size: 56, unitSize: 22, weight: 900, unitWeight: 700, fill: c.ink, width: span, track: -1.5, dx: 9,
        }),
        `<line x1="${lx}" y1="${py + 214}" x2="${rx}" y2="${py + 214}" stroke="${c.subRule}" stroke-width="1.5"/>`,
        // 谷电占比与真正产出双栏
        k.text('谷电占比（缓存命中）', lx, py + 244, {size: 14, weight: 700, fill: c.muted, width: 210}),
        k.text(cacheStr, lx, py + 286, {size: 36, weight: 900, fill: c.band, width: 205, num: true}),
        `<line x1="${W / 2}" y1="${py + 224}" x2="${W / 2}" y2="${py + 296}" stroke="${c.subRule}" stroke-width="1.2"/>`,
        k.text('真正产出（写出 Token）', W / 2 + 16, py + 244, {size: 14, weight: 700, fill: c.muted, width: 205}),
        k.text(outStr, W / 2 + 16, py + 286, {size: 36, weight: 900, fill: c.ink, width: 205, num: true}),
        `<line x1="${lx}" y1="${py + 308}" x2="${rx}" y2="${py + 308}" stroke="${c.rule}" stroke-width="1.8"/>`,
      );

      // 用电结构（模型或工具占比明细）
      const stY = py + 338;
      out.push(
        k.text(hasModels ? '用电结构（按工时分工）' : '工具结构（按工时分工）', lx, stY, {size: 15, weight: 800, fill: c.band}),
        k.text('占比', rx, stY, {size: 14, weight: 700, fill: c.muted, anchor: 'end'}),
      );
      models.forEach((md, idx) => {
        const my = stY + 42 + idx * 54;
        const ratio = Math.max(0, Math.min(1, Number(md.share || 0)));
        const barW = Math.max(6, ratio * span);
        out.push(
          k.text(md.name, lx, my, {size: 16.5, weight: 800, fill: c.ink, width: 280}),
          k.text(k.pct(ratio), rx, my, {size: 18, weight: 900, fill: idx === 0 ? c.band : c.ink, anchor: 'end', mono: true}),
          `<rect x="${lx}" y="${my + 9}" width="${span}" height="10" fill="${c.subRule}" fill-opacity="0.45"/>`,
          `<rect x="${lx}" y="${my + 9}" width="${barW.toFixed(1)}" height="10" fill="${idx === 0 ? c.band : (idx === 1 ? c.accent : c.muted)}"/>`,
        );
      });

      // 计费档位与汇总结算双线
      const sumY = py + 586;
      out.push(`<line x1="${lx}" y1="${sumY}" x2="${rx}" y2="${sumY}" stroke="${c.rule}" stroke-width="1.8"/>`);
      const billRows = [];
      if (deepThink >= 0.5) {
        billRows.push({k: '计费档位（最高思考档）', v: `占 ${k.pct(deepThink)}`});
      }
      billRows.push({k: '本期累计 AI 工时', v: `${k.one(m.hours)} 小时`});
      billRows.push({k: '本期完成轮次', v: `${k.comma(m.done)} 轮${k.has(view, 'pass_rate') ? ` · ${k.pct(m.pass_rate)}` : ''}`});
      billRows.slice(0, 3).forEach((br, idx) => {
        const by = sumY + 32 + idx * 34;
        out.push(
          k.text(br.k, lx, by, {size: 14.5, weight: 700, fill: c.muted, width: 215}),
          k.text(br.v, rx, by, {size: 16, weight: 800, fill: c.ink, anchor: 'end', width: 225, num: true}),
        );
      });
    } else {
      // v2.1 针式工时流水单：不叠加等义柱图，逐行等宽打印 7 日或 8 段（00–24 点全覆盖）
      const items = k.buckets(view, 8);
      const maxV = Math.max(...items.map(x => x.value), 0.001);
      const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
      out.push(
        k.text(isDaily ? '当日累计 AI 工时' : `近 ${m.days} 天累计 AI 工时`, lx, py + 132, {size: 14.5, weight: 700, fill: c.muted}),
        k.numUnit(k.one(m.hours), '小时', lx - 2, py + 190, {
          size: 56, unitSize: 22, weight: 900, unitWeight: 700, fill: c.ink, width: 265, track: -2, dx: 8,
        }),
        k.text(`完成 ${k.comma(m.done)} 轮`, rx, py + 164, {size: 20, weight: 800, fill: c.band, anchor: 'end', width: 175, num: true}),
        k.text(k.has(view, 'pass_rate') ? `跑通占比 ${k.pct(m.pass_rate)}` : `折合 ${k.one(m.workdays)} 工作日`, rx, py + 192, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 175}),
        `<line x1="${lx}" y1="${py + 210}" x2="${rx}" y2="${py + 210}" stroke="${c.rule}" stroke-width="1.8"/>`,
      );

      // 绿条明细表头
      const thY = py + 236;
      out.push(
        k.text(isDaily ? '时段（0–24 点）' : '日期 / 星期', lx, thY, {size: 13.5, weight: 800, fill: c.band}),
        k.text('AI 工时', lx + 178, thY, {size: 13.5, weight: 800, fill: c.band, anchor: 'end'}),
        k.text(isDaily ? '占比' : '完成轮次', lx + 276, thY, {size: 13.5, weight: 800, fill: c.band, anchor: 'end'}),
        k.text(isDaily ? '负荷条' : '并发峰值', rx, thY, {size: 13.5, weight: 800, fill: c.band, anchor: 'end'}),
        `<line x1="${lx}" y1="${thY + 10}" x2="${rx}" y2="${thY + 10}" stroke="${c.subRule}" stroke-width="1.5"/>`,
      );
      const rowH = items.length >= 8 ? 48 : 54;
      items.forEach((it, idx) => {
        const ry = thY + 42 + idx * rowH;
        const hi = idx === pk && it.value > 0;
        const col = hi ? c.accent : c.ink;
        const leftCol = isDaily || (it.kind === 'weekly' || it.kind === 'segment')
          ? `${it.spanLabel}${it.isPartial ? '*' : ''}`
          : `${it.date} ${it.isPartial ? `${it.label}*` : it.label}`;
        const midCol = it.isFuture ? '未到' : `${k.one(it.value)} h`;
        const col3 = isDaily
          ? (it.isFuture ? '—' : k.pct(m.hours > 0 ? it.value / m.hours : 0))
          : `${k.comma(it.done || 0)} 轮`;
        out.push(
          k.text(leftCol, lx, ry, {size: 15, weight: hi ? 800 : 600, fill: col, mono: true, width: 122}),
          k.text(midCol, lx + 178, ry, {size: 16, weight: 800, fill: it.isFuture ? c.muted : col, anchor: 'end', mono: true, width: 78}),
          k.text(col3, lx + 276, ry, {size: 15, weight: 700, fill: c.ink, anchor: 'end', mono: isDaily, num: true, width: 92}),
        );
        if (isDaily) {
          const bw = it.value > 0 ? Math.max(6, (it.value / maxV) * 116) : 0;
          if (it.isFuture) {
            out.push(`<rect x="${rx - 116}" y="${ry - 10}" width="44" height="10" fill="url(#m23-hatch)" stroke="${c.subRule}" stroke-width="1"/>`);
          } else if (bw > 0) {
            out.push(`<rect x="${rx - 116}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="${hi ? c.accent : c.band}"/>`);
          }
        } else {
          const pkTxt = it.peak ? `${it.peak} 路` : '—';
          out.push(k.text(hi ? `${pkTxt} · 峰` : pkTxt, rx, ry, {size: 15, weight: hi ? 800 : 600, fill: col, anchor: 'end', width: 112, num: true}));
        }
      });

      // 双实线结算底栏
      const totY = py + 668;
      out.push(
        `<line x1="${lx}" y1="${totY}" x2="${rx}" y2="${totY}" stroke="${c.rule}" stroke-width="2"/>`,
        `<line x1="${lx}" y1="${totY + 4}" x2="${rx}" y2="${totY + 4}" stroke="${c.rule}" stroke-width="1"/>`,
        k.text('主力工具分工', lx, totY + 34, {size: 14, weight: 700, fill: c.muted}),
        k.text(k.toolsLine(view) || `折合 ${k.one(m.workdays)} 工作日`, rx, totY + 34, {size: 15, weight: 800, fill: c.ink, anchor: 'end', width: 290}),
      );
    }

    // 纸尾等宽页脚（留出底边，绝不碰孔）
    const footLeft = hidden ? 'ACCOUNT: ANONYMOUS' : `户名：${view.owner.name}`;
    out.push(
      `<line x1="${lx}" y1="${py + ph - 52}" x2="${rx}" y2="${py + ph - 52}" stroke="${c.subRule}" stroke-width="1.2"/>`,
      k.text(footLeft, lx, py + ph - 26, {size: 14, weight: 700, fill: c.muted, width: 225, mono: hidden}),
      k.text(cutTxt || `PRINT ${view.date_key}`, rx, py + ph - 26, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 195, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m23', render, {palettes: PALETTES, heroFamilies: ['scale', 'model'], requires: ['tokens'], series: 'art'});
})(typeof window !== 'undefined' ? window : globalThis);
