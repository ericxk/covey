// m14 精品咖啡压边纸袋与单向排气阀：实体牛皮压边豆袋、封口折线与单向透气阀 + 主标只留一个明确定义的真实比例（拆掉假进度条）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '烘焙陶红', backdrop: '#DDD3C3', shadow: '#B5A58E', bag: '#C9AE8A', bagShade: '#B69872', bagDark: '#9A7D58', paper: '#FFFDF8', ink: '#2B2118', muted: '#5F4E3F', band: '#2B2118', band_ink: '#FFFDF8', accent: '#AD4621', track: '#EFE8DC', rule: '#D9CEBE'},
    {name: '浅焙森绿', backdrop: '#D2DBD4', shadow: '#A8B7AC', bag: '#2D473C', bagShade: '#21362D', bagDark: '#172720', paper: '#FFFDF9', ink: '#1D2B24', muted: '#4A5D54', band: '#1D2B24', band_ink: '#FFFDF9', accent: '#1F6349', track: '#E3ECE6', rule: '#CDD8D1'},
  ];

  // 仅真正以百分比为主数的看点才进入比例大字槽，Token 总量与连续天数等看点展示对应实测主数
  const RATIO_HERO_KEYS = new Set(['delegation', 'battlefield', 'agree', 'reply', 'models', 'model_shifts']);
  function isRatioHero(hero) {
    return Boolean(hero && RATIO_HERO_KEYS.has(hero.key) && hero.ratio != null && Number.isFinite(hero.ratio));
  }

  // 从真数据中仅挑一个明确定义的真实比例（比例型看点直显该看点比例，非比例看点则由主大字展示看点数、比例槽独立展示真实比例）
  function primaryRatio(view, k, hero) {
    const m = view.metrics;
    const isDaily = view.period === 'daily';
    if (isRatioHero(hero)) {
      const r = Math.max(0, Math.min(1, Number(hero.ratio)));
      return {
        title: hero.label,
        pctText: k.pct(r),
        detail: hero.sub || k.spaced(`${k.pct(r)} · 本期实测占比`),
        sub: hero.since || k.spaced(`全期累计 ${k.commaHours(m.hours)} 小时`),
        ratio: r,
      };
    }
    if (hero && (hero.key === 'models' || hero.key === 'model_shifts') && k.has(view, 'models_by_hours') && Array.isArray(m.models_by_hours)) {
      const rows = m.models_by_hours.filter(r => r && r.name && r.name !== '其他模型');
      if (rows.length) {
        const ratio = Math.max(0, Math.min(1, Number(rows[0].share || 0)));
        return {
          title: k.spaced(`主力拼配 · ${rows[0].name}`),
          pctText: k.pct(ratio),
          detail: rows[1] ? k.spaced(`第二 ${rows[1].name} 占 ${k.pct(rows[1].share)}`) : k.spaced(`全期工时占 ${k.pct(ratio)}`),
          sub: hero.sub || k.spaced(`全期累计 ${k.commaHours(m.hours)} 小时`),
          ratio,
        };
      }
    }
    if (k.has(view, 'night_hours') && Number(m.hours || 0) > 0) {
      const ratio = Math.max(0, Math.min(1, Number(m.night_hours || 0) / Number(m.hours)));
      return {
        title: '凌晨 0–7 点工时占比',
        pctText: k.pct(ratio),
        detail: `${k.pct(ratio)}（${k.one(m.night_hours)} / ${k.one(m.hours)} 小时）`,
        sub: isDaily ? `0–7 点累计 ${k.one(m.night_hours)} 小时` : `近 ${m.days} 天有 ${m.night_days} 晚凌晨在跑`,
        ratio,
      };
    }
    if (k.has(view, 'deep_think_share') && Number(m.deep_think_share || 0) > 0) {
      const ratio = Math.max(0, Math.min(1, Number(m.deep_think_share)));
      return {
        title: '高阶深度思考占比',
        pctText: k.pct(ratio),
        detail: `${k.pct(ratio)}（深思预算工时占全期）`,
        sub: `全期累计 ${k.one(m.hours)} 小时`,
        ratio,
      };
    }
    if (m.done > 0 && k.has(view, 'pass_rate') && Number(m.settled || 0) > 0 && m.pass_rate != null) {
      const ratio = Math.max(0, Math.min(1, Number(m.pass_rate)));
      return {
        title: '一次跑通占比',
        pctText: k.pct(ratio),
        detail: `${k.pct(ratio)}（${k.comma(m.done)} / ${k.comma(m.settled)} 轮）`,
        sub: Number(m.stopped || 0) > 0
          ? `停住 ${k.comma(m.stopped)} 轮 · 共结 ${k.comma(m.settled)} 轮`
          : `共结 ${k.comma(m.settled)} 轮 · 全程未停住`,
        ratio,
      };
    }
    if (Number(m.days || 1) > 1) {
      const ratio = Math.max(0, Math.min(1, Number(m.active_days || 0) / Math.max(1, Number(m.days || 1))));
      return {
        title: '活跃天数占比',
        pctText: k.pct(ratio),
        detail: `${k.pct(ratio)}（${m.active_days} / ${m.days} 天）`,
        sub: `累计 ${k.one(m.hours)} 小时`,
        ratio,
      };
    }
    // 单日或 1 天周报退路：按 24 小时逐时数组切 8 段求最忙 3 小时段占比，避免无信息的 100%（1 / 1 天）
    const hourly = Array.isArray(view.series.hourly) && view.series.hourly.length === 24 ? view.series.hourly : [];
    let bestSeg = 0, bestVal = 0;
    for (let s = 0; s < 8; s += 1) {
      const v = Number(hourly[s * 3] || 0) + Number(hourly[s * 3 + 1] || 0) + Number(hourly[s * 3 + 2] || 0);
      if (v > bestVal) { bestVal = v; bestSeg = s; }
    }
    const segSpan = `${k.pad2(bestSeg * 3)}–${k.pad2((bestSeg + 1) * 3)} 点`;
    const ratio = Number(m.hours || 0) > 0 ? Math.max(0, Math.min(1, bestVal / Number(m.hours))) : 0;
    return {
      title: '最忙时段工时占比',
      pctText: k.pct(ratio),
      detail: `${k.pct(ratio)}（${k.one(bestVal)} / ${k.one(m.hours)} 小时）`,
      sub: `${segSpan} 为当日高峰`,
      ratio,
    };
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const hero = k.storyHero(view);
    const meter = primaryRatio(view, k, hero);
    const useNonRatioHero = Boolean(hero && !isRatioHero(hero) && hero.key !== 'models' && hero.key !== 'model_shifts');

    // 烘焙度标签
    const roast = k.has(view, 'night_hours') && Number(m.night_hours || 0) >= 10 ? '深焙 · 凌晨在跑'
      : (view.no_interrupt || (k.has(view, 'ask_every') && Number(m.ask_every || 0) >= 15)) ? '中浅焙 · 少打扰' : '中焙 · 稳定出活';

    // v2.2 规格行（纯文字烘焙表，绝不补假进度条）
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;
    const deepShare = k.has(view, 'deep_think_share') && Number(m.deep_think_share || 0) > 0 ? Number(m.deep_think_share) : 0;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;

    const specs = [
      {k: '全期累计', v: `${k.one(m.hours)} 小时 · ${m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`}`},
      deleg && (!hero || hero.key !== 'delegation')
        ? {k: '负责人派活', v: deleg.leads > 0 ? `占工时 ${k.pct(deleg.lead_share)}（${deleg.leads} 位负责人）` : `占工时 ${k.pct(deleg.lead_share)}（派活 ${k.comma(deleg.dispatches)} 次）`}
        : (deepShare > 0 && meter.title !== '高阶深度思考占比')
          ? {k: '深度思考', v: `占全期 ${k.pct(deepShare)}`}
          : k.has(view, 'top_tool') && m.top_tool
            ? {k: '主力风味', v: `${m.top_tool.name} ${k.pct(m.top_tool.share)}`}
            : {k: '折合工作日', v: `${k.one(m.workdays)} 个工作日`},
      topicsActive > 0
        ? {k: '活跃话题', v: `${k.comma(topicsActive)} 个话题`}
        : k.has(view, 'peak')
          ? {k: '最高并行', v: `${m.peak} 个 AI（${m.peak_at || '并行高峰'}）`}
          : (m.best_day
            ? {k: '最忙一天', v: `${m.best_day.weekday} ${k.one(m.best_day.hours)} 小时`}
            : {k: '累计工时', v: `${k.one(m.hours)} 小时`}),
    ];

    // 压边咖啡豆纸袋几何
    const bx = 46, by = 24, bw = 508, bh = 772;
    const sealH = 38;
    // 正面烘焙主贴纸几何
    const px = 84, py = 158, pw = 432, ph = 588;
    const lx = px + 26, rx = px + pw - 26, span = rx - lx;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m14">`,
      `<defs>${k.grainDef('m14-grain', c.ink, 0.036)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,

      // 1) 咖啡豆压边纸袋实体轮廓（带投影、左右风琴折边、顶部热封竖纹与双侧撕口）
      `<rect x="${bx + 7}" y="${by + 11}" width="${bw}" height="${bh}" rx="8" fill="${c.shadow}" fill-opacity="0.52"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="8" fill="${c.bag}"/>`,
      // 左右风琴折边暗面与折线
      `<path d="M ${bx} ${by + sealH} H ${bx + 24} L ${bx + 18} ${by + bh - 28} L ${bx} ${by + bh} Z" fill="${c.bagShade}"/>`,
      `<path d="M ${bx + bw} ${by + sealH} H ${bx + bw - 24} L ${bx + bw - 18} ${by + bh - 28} L ${bx + bw} ${by + bh} Z" fill="${c.bagShade}"/>`,
      `<line x1="${bx + 24}" y1="${by + sealH}" x2="${bx + 18}" y2="${by + bh - 28}" stroke="${c.bagDark}" stroke-opacity="0.55" stroke-width="1.3"/>`,
      `<line x1="${bx + bw - 24}" y1="${by + sealH}" x2="${bx + bw - 18}" y2="${by + bh - 28}" stroke="${c.bagDark}" stroke-opacity="0.55" stroke-width="1.3"/>`,
      // 袋底立式折边
      `<polygon points="${bx},${by + bh} ${bx + 18},${by + bh - 28} ${bx + bw - 18},${by + bh - 28} ${bx + bw},${by + bh}" fill="${c.bagDark}" fill-opacity="0.48"/>`,
      `<line x1="${bx + 18}" y1="${by + bh - 28}" x2="${bx + bw - 18}" y2="${by + bh - 28}" stroke="${c.bagDark}" stroke-opacity="0.55" stroke-width="1.2"/>`,
      // 顶部热封压纹带 + 封口折线
      `<path d="M ${bx + 8} ${by} H ${bx + bw - 8} Q ${bx + bw} ${by} ${bx + bw} ${by + 8} V ${by + sealH} H ${bx} V ${by + 8} Q ${bx} ${by} ${bx + 8} ${by} Z" fill="${c.bagShade}"/>`,
    ];
    for (let rx0 = bx + 14; rx0 < bx + bw - 10; rx0 += 10) {
      out.push(`<line x1="${rx0}" y1="${by + 4}" x2="${rx0}" y2="${by + sealH - 4}" stroke="${c.bagDark}" stroke-opacity="0.45" stroke-width="2"/>`);
    }
    out.push(
      // 左右两侧 V 形易撕口（背景色镂空）
      `<polygon points="${bx},${by + 16} ${bx + 11},${by + 21} ${bx},${by + 26}" fill="${c.backdrop}"/>`,
      `<polygon points="${bx + bw},${by + 16} ${bx + bw - 11},${by + 21} ${bx + bw},${by + 26}" fill="${c.backdrop}"/>`,
      // 顶部翻折折痕（一暗一亮）
      `<line x1="${bx}" y1="${by + sealH}" x2="${bx + bw}" y2="${by + sealH}" stroke="${c.bagDark}" stroke-width="2"/>`,
      `<line x1="${bx + 4}" y1="${by + sealH + 2}" x2="${bx + bw - 4}" y2="${by + sealH + 2}" stroke="#FFFFFF" stroke-opacity="0.28" stroke-width="1"/>`,
      `<line x1="${bx + 22}" y1="${by + 68}" x2="${bx + bw - 22}" y2="${by + 68}" stroke="${c.bagDark}" stroke-opacity="0.42" stroke-width="1.5" stroke-dasharray="6 4"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="8" fill="url(#m14-grain)"/>`,

      // 2) 标志性圆形单向排气阀（袋面上部居中 cx=300, cy=114）
      `<circle cx="300" cy="116" r="24" fill="${c.bagDark}" fill-opacity="0.5"/>`,
      `<circle cx="300" cy="114" r="22" fill="${c.bagShade}" stroke="${c.bagDark}" stroke-width="2"/>`,
      `<circle cx="300" cy="114" r="15" fill="${c.bag}" stroke="${c.bagDark}" stroke-width="1.2"/>`,
      `<circle cx="300" cy="114" r="3" fill="${c.bagDark}"/>`,
    );
    for (let a = 0; a < 6; a += 1) {
      const ang = (a * 60) * Math.PI / 180;
      const vx = 300 + 9 * Math.cos(ang), vy = 114 + 9 * Math.sin(ang);
      out.push(`<circle cx="${vx.toFixed(1)}" cy="${vy.toFixed(1)}" r="1.8" fill="${c.bagDark}"/>`);
    }

    // 3) 贴在豆袋正中的精品烘焙主贴纸
    const barW = Math.max(0, Math.min(span, span * meter.ratio));
    const numMain = meter.pctText.replace(/%$/, '');
    out.push(
      `<rect x="${px + 4}" y="${py + 6}" width="${pw}" height="${ph}" rx="3" fill="${c.bagDark}" fill-opacity="0.4"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="3" fill="${c.paper}"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" rx="3" fill="url(#m14-grain)"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="10" fill="${c.accent}"/>`,

      // 贴纸顶栏
      k.text('COVEY 烘焙豆袋标', lx, py + 44, {size: 17, weight: 800, fill: c.ink, track: 1.2}),
      k.badge(view.label, rx, py + 24, {h: 26, px: 10, size: 12.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 195, num: true}).svg,
      `<line x1="${lx}" y1="${py + 64}" x2="${rx}" y2="${py + 64}" stroke="${c.ink}" stroke-width="2"/>`,

      // 烘焙人与焙度标（匿名隐藏姓名）
      k.seal(view.owner, lx, py + 78, 32, c.ink),
      k.text(!hidden && view.owner.name ? view.owner.name : '匿名拼配', lx + 42, py + 102, {size: 21, weight: 800, fill: c.ink, family: k.SERIF, width: 165}),
      k.badge(roast, rx, py + 80, {h: 26, px: 10, size: 12.5, weight: 700, fg: c.accent, stroke: c.accent, strokeWidth: 1.5, rx: 13, align: 'right', maxW: 158}).svg,
      `<line x1="${lx}" y1="${py + 124}" x2="${rx}" y2="${py + 124}" stroke="${c.rule}" stroke-width="1.3"/>`,

      // 唯一真实比例主焦点区（若当前选定非比例看点则大字展示该看点，比例槽照旧标清真实 meter.title）
      k.text(useNonRatioHero ? hero.label : meter.title, lx, py + 156, {size: 15.5, weight: 800, fill: c.muted, width: span}),
      k.numUnit(useNonRatioHero ? hero.num : numMain, useNonRatioHero ? hero.unit : '%', lx - 2, py + 242, {
        size: 86, unitSize: 32, weight: 900, unitWeight: 800, fill: c.accent, width: span, track: -2.5, dx: 6,
      }),
      k.text(useNonRatioHero ? (hero.sub || meter.detail) : meter.detail, lx, py + 276, {size: 16, weight: 800, fill: c.ink, width: span, num: true}),
      // 唯一一条 0–100% 真实比例槽（height=10，精准等于 span × ratio）
      `<rect x="${lx}" y="${py + 292}" width="${span}" height="10" fill="${c.track}"/><rect x="${lx}" y="${py + 292}" width="${barW.toFixed(1)}" height="10" fill="${c.accent}"/>`,
      k.text('0%', lx, py + 318, {size: 11.5, weight: 700, fill: c.muted, mono: true}),
      k.text('50%', (lx + span / 2).toFixed(1), py + 318, {size: 11.5, weight: 700, fill: c.muted, anchor: 'middle', mono: true}),
      k.text('100%', rx, py + 318, {size: 11.5, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      k.text(useNonRatioHero ? `${meter.title} ${meter.pctText}` : meter.sub, lx, py + 346, {size: 14.5, weight: 700, fill: c.muted, width: span}),
      `<line x1="${lx}" y1="${py + 366}" x2="${rx}" y2="${py + 366}" stroke="${c.ink}" stroke-width="1.8"/>`,
    );

    // 烘焙规格明细（纯文字三行，无额外进度条）
    specs.forEach((sp, idx) => {
      const sy = py + 402 + idx * 44;
      if (idx > 0) out.push(`<line x1="${lx}" y1="${sy - 28}" x2="${rx}" y2="${sy - 28}" stroke="${c.rule}" stroke-width="1"/>`);
      out.push(
        k.text(sp.k, lx, sy, {size: 14, weight: 700, fill: c.muted, width: 112}),
        k.text(sp.v, rx, sy, {size: 15.5, weight: 800, fill: c.ink, anchor: 'end', width: span - 118, num: true}),
      );
    });

    // 贴纸底边批次号（严格只用报告日期，绝不泄个人种子）
    out.push(
      `<line x1="${lx}" y1="${py + 528}" x2="${rx}" y2="${py + 528}" stroke="${c.ink}" stroke-width="1.8"/>`,
      k.text(`BATCH ${view.date_key}`, lx, py + 560, {size: 13.5, weight: 800, fill: c.muted, mono: true}),
      k.text(cutTxt || `NET ${k.one(m.hours)} H`, rx, py + 560, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 185, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m14', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
