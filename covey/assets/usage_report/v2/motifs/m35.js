// m35 杆秤：传统提纽杆秤意象——短臂满载秤盘（AI 产出）与长臂小铜秤砣（亲口话数）平衡出真实杠杆比。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '胡桃秤杆',
      paper: '#F7F1E5',
      ink: '#1C1915',
      muted: '#574E42',
      wood: '#4B2F1D',
      wood_hi: '#7A5136',
      brass: '#8F5E16',
      brass_ink: '#FAF3E6',
      pan: '#22473A',
      pan_ink: '#F7F1E5',
      accent: '#B33522',
      band: '#1C1915',
      band_ink: '#F7F1E5',
      rule: '#D5CBB8',
    },
    {
      name: '青釉墨秤',
      paper: '#EFF4F2',
      ink: '#142321',
      muted: '#455A56',
      wood: '#1E3C38',
      wood_hi: '#37665F',
      brass: '#8A5714',
      brass_ink: '#F4F8F6',
      pan: '#1F4B73',
      pan_ink: '#EFF4F2',
      accent: '#B53824',
      band: '#142321',
      band_ink: '#EFF4F2',
      rule: '#C7D5D0',
    },
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 44, rx = W - 44, span = rx - lx;

    const hasLeverage = k.has(view, 'leverage') && Number(m.owner_inputs || 0) >= 1 && Number(m.minutes_per_input || 0) > 0;
    const ownerInputs = hasLeverage ? Math.round(Number(m.owner_inputs || 0)) : 0;
    const minsPer = hasLeverage ? Number(m.minutes_per_input || 0) : 0;
    const roundsPer = hasLeverage ? Number(m.rounds_per_input || 0) : 0;
    const levAux = k.coverageNote(view, 'leverage');
    const minsDisplay = minsPer >= 10 ? k.fixedHalfEven(minsPer, 0) : k.one(minsPer);
    const hrsText = Number(m.hours || 0) >= 1000
      ? (() => {
          const raw = k.one(m.hours);
          const parts = raw.split('.');
          parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
          return parts.join('.');
        })()
      : k.one(m.hours);

    const headTitle = !hasLeverage
      ? '本期未记亲口话数。'
      : (minsPer >= 45 ? '话不多，压得住场。' : '寥寥几句，撬开长活。');
    const headSub = hasLeverage
      ? k.spaced(`短臂压着全期产出，长臂挂着亲口说出的 ${k.comma(ownerInputs)} 句话。`)
      : '本期缺少亲口输入统计，不估算杠杆比。';

    // 杆秤几何：提纽在 x=224，左短臂秤盘在 x=122，右长臂秤砣随分钟/句位置滑动（x=356..498）
    const fx = 224, fy = 226, beamY = 278;
    const panX = 122;
    const ratio = Math.max(0.15, Math.min(1, minsPer / 85));
    const weightX = Math.round(352 + ratio * 142);

    // 秤星刻度（13 颗黄铜镶点）
    const stars = [];
    for (let i = 0; i < 13; i += 1) {
      const sx = 248 + i * 21.5;
      const major = i % 4 === 0;
      stars.push(`<circle cx="${sx.toFixed(1)}" cy="${(beamY - 0.5).toFixed(1)}" r="${major ? 2.4 : 1.5}" fill="${c.brass_ink}" fill-opacity="${major ? 0.92 : 0.72}"/>`);
    }

    // 秤盘内堆叠的几何工时块（层数随工时量级变化，视觉反差直白不花哨）
    const blockRows = m.hours >= 500 ? 4 : (m.hours >= 80 ? 3 : 2);
    const stackSvg = [];
    for (let r = 0; r < blockRows; r += 1) {
      const bw = 92 - r * 16;
      const bx = panX - bw / 2;
      const by = 374 - (r + 1) * 16;
      const fill = r % 2 === 0 ? c.pan : c.brass;
      stackSvg.push(`<rect x="${bx.toFixed(1)}" y="${by}" width="${bw}" height="13" rx="2" fill="${fill}" stroke="${c.paper}" stroke-width="1"/>`);
    }

    // 底部两栏辅证（严格避开 leverage 与 hours 家族）
    const extraFacts = k.facts(view, ['leverage', 'hours']);
    const leftCell = roundsPer > 0
      ? {label: '每句触发', value: `${k.one(roundsPer)} 轮`}
      : (k.has(view, 'delegation') && m.delegation && m.delegation.lead_share > 0
          ? {label: '负责人派活', value: `占 ${k.pct(m.delegation.lead_share)}`}
          : (extraFacts[0] || {label: '累计新开', value: `${k.comma(m.created)} 轮`}));
    const rightCell = (extraFacts[0] && extraFacts[0].label !== leftCell.label)
      ? extraFacts[0]
      : (extraFacts[1] || {label: '累计做完', value: `${k.comma(m.done)} 轮`});

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m35">`,
      `<defs>${k.grainDef('m35-grain', c.ink, 0.03)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m35-grain)"/>`,

      // 顶栏与标题
      k.text(view.label, lx, 50, {size: 13.5, weight: 700, fill: c.muted, width: 380, num: true}),
      k.text(levAux || '话少活多', rx, 50, {size: 13, weight: 700, fill: levAux ? c.accent : c.muted, anchor: 'end', width: 135}),
      `<line x1="${lx}" y1="${64}" x2="${rx}" y2="${64}" stroke="${c.rule}" stroke-width="1.3"/>`,
      k.text(headTitle, lx, 118, {size: 36, weight: 800, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headSub, lx, 154, {size: 16, weight: 600, fill: c.muted, width: span, num: true}),

      // 主角：传统提纽杆秤
      // 提纽挂环与双绳
      `<circle cx="${fx}" cy="${fy}" r="11" fill="none" stroke="${c.brass}" stroke-width="3.2"/>`,
      `<line x1="${fx - 4}" y1="${fy + 10}" x2="${fx - 3}" y2="${beamY - 7}" stroke="${c.ink}" stroke-width="2"/>`,
      `<line x1="${fx + 4}" y1="${fy + 10}" x2="${fx + 3}" y2="${beamY - 7}" stroke="${c.ink}" stroke-width="2"/>`,
      k.text('提纽', fx + 18, fy + 5, {size: 12, weight: 700, fill: c.muted}),

      // 锥形木秤杆 + 高光 + 秤星
      `<polygon points="70,${beamY - 7} 540,${beamY - 3.5} 540,${beamY + 3.5} 70,${beamY + 8}" fill="${c.wood}"/>`,
      `<line x1="72" y1="${beamY - 5}" x2="538" y2="${beamY - 2.2}" stroke="${c.wood_hi}" stroke-width="1.6"/>`,
      `<rect x="${fx - 5}" y="${beamY - 9}" width="10" height="19" rx="2" fill="${c.brass}"/>`,
      ...stars,

      // 左短臂：三绳吊起满载秤盘
      `<circle cx="${panX}" cy="${beamY + 8}" r="4.5" fill="${c.brass}"/>`,
      `<line x1="${panX}" y1="${beamY + 11}" x2="${panX - 60}" y2="378" stroke="${c.ink}" stroke-width="1.6"/>`,
      `<line x1="${panX}" y1="${beamY + 11}" x2="${panX}" y2="378" stroke="${c.ink}" stroke-width="1.4" stroke-opacity="0.72"/>`,
      `<line x1="${panX}" y1="${beamY + 11}" x2="${panX + 60}" y2="378" stroke="${c.ink}" stroke-width="1.6"/>`,
      ...stackSvg,
      `<path d="M ${panX - 64} 378 Q ${panX} 418 ${panX + 64} 378 Z" fill="${c.pan}"/>`,
      `<line x1="${panX - 66}" y1="378" x2="${panX + 66}" y2="378" stroke="${c.ink}" stroke-width="2.2"/>`,
      k.text('换来推进', panX, 434, {size: 13, weight: 700, fill: c.muted, anchor: 'middle'}),
      k.text(`${hrsText} 小时`, panX, 462, {size: 22, weight: 900, fill: c.ink, anchor: 'middle', num: true, width: 170}),

      // 右长臂：朱红挂绳 + 精致小铜秤砣
      `<rect x="${weightX - 4}" y="${beamY - 6}" width="8" height="13" rx="2" fill="${c.accent}"/>`,
      `<line x1="${weightX}" y1="${beamY + 7}" x2="${weightX}" y2="354" stroke="${c.accent}" stroke-width="2.2"/>`,
      `<circle cx="${weightX}" cy="356" r="5" fill="none" stroke="${c.brass}" stroke-width="2.4"/>`,
      `<polygon points="${weightX - 18},362 ${weightX + 18},362 ${weightX + 24},382 ${weightX + 19},406 ${weightX - 19},406 ${weightX - 24},382" fill="${c.brass}" stroke="${c.ink}" stroke-width="1.4" stroke-linejoin="round"/>`,
      k.text('砣', weightX, 391, {size: 16, weight: 800, fill: c.brass_ink, anchor: 'middle', family: k.SERIF}),
      k.text('亲口说了', weightX, 434, {size: 13, weight: 700, fill: c.muted, anchor: 'middle'}),
      k.text(hasLeverage ? `${k.comma(ownerInputs)} 句` : '暂无记录', weightX, 462, {size: 22, weight: 900, fill: c.accent, anchor: 'middle', num: true, width: 160}),

      // 中央焦点大数字：每句换来分钟数
      `<line x1="${lx + 60}" y1="${490}" x2="${rx - 60}" y2="${490}" stroke="${c.rule}" stroke-width="1.2" stroke-dasharray="4 4"/>`,
      hasLeverage
        ? k.numUnit(minsDisplay, '分钟 / 句', W / 2, 560, {
            size: 68, unitSize: 24, weight: 900, unitWeight: 700, fill: c.accent, anchor: 'middle', width: 470, track: -2, dx: 9,
          })
        : k.text('暂无杠杆数据', W / 2, 554, {size: 32, weight: 800, fill: c.muted, anchor: 'middle'}),

      // 底部双栏去重辅证
      `<line x1="${lx}" y1="${594}" x2="${rx}" y2="${594}" stroke="${c.rule}" stroke-width="1.5"/>`,
      `<line x1="${W / 2}" y1="${610}" x2="${W / 2}" y2="${678}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(leftCell.label, lx, 628, {size: 13.5, weight: 700, fill: c.muted, width: 230}),
      k.text(leftCell.value, lx, 666, {size: 24, weight: 900, fill: c.ink, width: 235, num: true}),
      k.text(rightCell.label, W / 2 + 24, 628, {size: 13.5, weight: 700, fill: c.muted, width: 230}),
      k.text(rightCell.value, W / 2 + 24, 666, {size: 24, weight: 900, fill: c.ink, width: 235, num: true}),
    ];

    if (levAux) {
      out.push(k.text(`* 亲口话数${levAux}按来源统计`, lx, 706, {size: 12.5, weight: 600, fill: c.muted, width: span}));
    }

    out.push(
      `<line x1="${lx}" y1="${722}" x2="${rx}" y2="${722}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(cutTxt || k.dateRange(view.since, view.until), lx, 764, {size: 13, weight: 600, fill: c.muted, width: 260, mono: !cutTxt}),
      k.text(hidden ? '匿名掌秤' : view.owner.name, rx - 54, 766, {size: 17, weight: 800, fill: c.ink, anchor: 'end', width: 175}),
      k.seal(view.owner, rx - 42, 738, 42, c.accent),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m35', render, {palettes: PALETTES, heroFamilies: ['leverage'], requires: ['leverage'], series: 'art'});
})(typeof window !== 'undefined' ? window : globalThis);
