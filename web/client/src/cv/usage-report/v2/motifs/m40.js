// m40 片尾字幕：暗房影幕居中演职员表，呈现主演模型、首日搭档、脱敏取景地、场记话数与片长总账，以“未完待续”收尾。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '暗房影幕',
      paper: '#16171A',
      ink: '#F4EFE4',
      muted: '#B9B2A3',
      accent: '#E6BE70',
      band: '#27292E',
      band_ink: '#F4EFE4',
      rule: '#353840',
    },
    {
      name: '蓝夜影院',
      paper: '#131D2B',
      ink: '#F2F4F7',
      muted: '#AFC0D4',
      accent: '#E8C379',
      band: '#213147',
      band_ink: '#F2F4F7',
      rule: '#2B3E57',
    },
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const fd = (k.has(view, 'first_day') && m.first_day) || {date: view.first_date || view.since, created: 0, models: []};

    // 主演（按工时前 3 公开模型，缺省回退工具列表）
    const modelRows = k.has(view, 'models_by_hours') && Array.isArray(m.models_by_hours)
      ? m.models_by_hours.filter(r => r && r.name && r.name !== '其他模型').slice(0, 3)
      : [];
    const castLines = modelRows.length
      ? modelRows.map(r => k.spaced(`${r.name} · ${k.pct(r.share)}`))
      : ((m.tools || []).filter(t => t && t.name && t.name !== '其他引擎').slice(0, 3).map(t => k.spaced(`${t.name} · ${k.pct(t.share)}`)));
    if (!castLines.length) castLines.push('Covey 协作引擎');

    // 取景地（严格经 k.battlefieldRows 自动脱敏仓库/专项代号）
    const bf = k.battlefieldRows(view);
    const locLines = bf && bf.rows.length
      ? bf.rows.slice(0, 3).map(r => k.spaced(`${r.name} · ${k.pct(r.share)}`))
      : (k.has(view, 'topics_active') && m.topics_active ? [k.spaced(`共 ${k.comma(m.topics_active)} 个话题`)] : []);
    if (bf && bf.count && locLines.length) {
      locLines[locLines.length - 1] += k.spaced(`（共 ${bf.count} 处）`);
    }

    // 整理演职员表分块（每块 1–3 行，严格按可用空间控制行数不拥挤）
    const blocks = [];
    blocks.push({role: '主演', lines: castLines.slice(0, 3)});
    if (fd.models && fd.models.length) {
      const fdDate = k.isCrossYear(fd.date, view.until) ? k.fullDate(fd.date) : k.shortDate(fd.date);
      blocks.push({
        role: '首日搭档',
        lines: [k.spaced(`${fd.models.slice(0, 2).join('、')} · ${fdDate}`)],
      });
    }
    if (locLines.length) {
      blocks.push({role: '取景地', lines: locLines.slice(0, 3)});
    }
    if (k.has(view, 'leverage') && Number(m.owner_inputs || 0) > 0) {
      const levAux = k.coverageNote(view, 'leverage');
      blocks.push({
        role: '场记',
        lines: [k.spaced(`亲口说了 ${k.comma(m.owner_inputs)} 句话${levAux ? `（${levAux}）` : ''}`)],
      });
    }
    const runtimeTxt = m.done > 0
      ? k.spaced(`${k.commaHours(m.hours)} 小时 · 做完 ${k.comma(m.done)} 轮`)
      : k.spaced(`${k.commaHours(m.hours)} 小时`);
    blocks.push({role: '片长', lines: [runtimeTxt]});
    blocks.push({
      role: '拍摄周期',
      lines: [k.spaced(`${k.fullDate(fd.date)} — ${k.fullDate(view.until)} · 共 ${k.comma(m.days)} 天`)],
    });
    blocks.push({role: '出品人', lines: [hidden ? '匿名出品人' : view.owner.name]});

    // 垂直排版演职员表（y = 228..640 安全区内均匀排布）
    const roleX = 186, valX = 210, valW = 336;
    const totalLines = blocks.reduce((acc, b) => acc + b.lines.length, 0);
    const lineStep = totalLines >= 10 ? 27 : 31;
    const blockGap = totalLines >= 10 ? 14 : 18;
    const estH = totalLines * lineStep + (blocks.length - 1) * blockGap;
    let cy = Math.max(236, Math.round(224 + (414 - estH) / 2));

    const creditSvg = [];
    blocks.forEach((blk, bIdx) => {
      blk.lines.forEach((ln, lIdx) => {
        if (lIdx === 0) {
          creditSvg.push(k.text(blk.role, roleX, cy, {
            size: 14, weight: 700, fill: c.accent, anchor: 'end', track: 1.5, width: 120,
          }));
        }
        creditSvg.push(k.text(ln, valX, cy, {
          size: bIdx === 0 && lIdx === 0 ? 19 : 16.5,
          weight: bIdx === 0 && lIdx === 0 ? 800 : 600,
          fill: lIdx === 0 ? c.ink : c.muted,
          width: valW,
          num: true,
        }));
        cy += lineStep;
      });
      cy += blockGap;
    });

    const subLine = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0
      ? k.spaced(`自 ${k.fullDate(fd.date)} 开机 · 一共开过 ${k.comma(m.topics_active)} 个话题`)
      : k.spaced(`自 ${k.fullDate(fd.date)} 开机 · 持续记录中`);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m40">`,
      `<defs>${k.grainDef('m40-grain', c.ink, 0.025)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m40-grain)"/>`,
      // 细框影幕边界
      `<rect x="24" y="24" width="${W - 48}" height="${H - 48}" fill="none" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<rect x="30" y="30" width="${W - 60}" height="${H - 60}" fill="none" stroke="${c.rule}" stroke-opacity="0.55" stroke-width="0.8"/>`,

      // 顶部居中片名与副题
      k.text('生涯总账 · 演职员表', W / 2, 74, {size: 13.5, weight: 700, fill: c.accent, anchor: 'middle', track: 3}),
      k.text(k.spaced(`第 ${k.comma(m.days)} 天，${k.comma(m.created)} 轮`), W / 2, 134, {
        size: 40, weight: 900, fill: c.ink, family: k.SERIF, anchor: 'middle', width: 500, num: true,
      }),
      k.text(subLine, W / 2, 168, {size: 14.5, weight: 600, fill: c.muted, anchor: 'middle', width: 490, num: true}),
      `<line x1="120" y1="192" x2="${W - 120}" y2="192" stroke="${c.accent}" stroke-opacity="0.6" stroke-width="1.2"/>`,

      // 居中两栏片尾字幕
      ...creditSvg,

      // 未完待续落幕
      `<line x1="96" y1="684" x2="226" y2="684" stroke="${c.accent}" stroke-opacity="0.55" stroke-width="1"/>`,
      k.text('未完待续', W / 2, 692, {size: 22, weight: 800, fill: c.accent, family: k.SERIF, anchor: 'middle', track: 6}),
      `<line x1="${W - 226}" y1="684" x2="${W - 96}" y2="684" stroke="${c.accent}" stroke-opacity="0.55" stroke-width="1"/>`,

      // 底栏放映信息与私章
      k.text(view.label, 52, 748, {size: 13, weight: 600, fill: c.muted, width: 320, num: true}),
      k.text(cutTxt || '全部实测数据 · 绝不虚构', 52, 770, {size: 12, weight: 600, fill: c.muted, opacity: 0.85, width: 320}),
      k.seal(view.owner, W - 92, 730, 40, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m40', render, {
    palettes: PALETTES,
    heroFamilies: ['career', 'model'],
    requires: ['first_day'],
    series: 'art',
  });
})(typeof window !== 'undefined' ? window : globalThis);
