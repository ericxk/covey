// m43 球员卡：复古收藏球卡双框版式，以实测称号为正中锦旗大字，附真实数字依据与最多 4 条真实 0–1 比例条，不设排行与打分。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '复古球卡',
      paper: '#F7F1E3',
      ink: '#17253B',
      muted: '#4B5566',
      accent: '#A6301E',
      band: '#193052',
      band_ink: '#F9E9C2',
      sub_band: '#9E311E',
      sub_ink: '#FAF3E6',
      track: '#E4DAC3',
      rule: '#C6B89A',
      card_bg: '#FFFBF2',
    },
    {
      name: '砖红收藏',
      paper: '#F5EFE8',
      ink: '#241917',
      muted: '#5C4B47',
      accent: '#9C2C1E',
      band: '#8F2B1F',
      band_ink: '#FBF3E8',
      sub_band: '#212D3B',
      sub_ink: '#F5EFE8',
      track: '#E3D7CD',
      rule: '#CBB9AA',
      card_bg: '#FDF9F5',
    },
  ];

  function buildStats(view, k) {
    const m = view.metrics || {};
    const rows = [];
    const totalDays = Math.max(1, Number(m.days || 1));
    const actDays = Math.max(0, Number(m.active_days || 0));
    rows.push({
      label: '周期出勤',
      val: k.spaced(`${k.comma(actDays)} / ${k.comma(totalDays)} 天`),
      ratio: Math.min(1, actDays / totalDays),
    });
    if (k.has(view, 'pass_rate') && m.pass_rate != null) {
      rows.push({
        label: '一次跑通率',
        val: k.pct(m.pass_rate),
        ratio: Math.min(1, Math.max(0, Number(m.pass_rate))),
      });
    }
    const tagWithSince = (base, key) => {
      const note = k.coverageNote(view, key);
      return note ? k.spaced(`${base}（${note.replace(/\s*起$/, '').trim()}）`) : base;
    };
    if (k.has(view, 'deep_think_share') && m.deep_think_share != null && Number(m.deep_think_share) > 0) {
      rows.push({
        label: tagWithSince('高思考档工时比', 'deep_think_share'),
        val: k.pct(m.deep_think_share),
        ratio: Math.min(1, Math.max(0, Number(m.deep_think_share))),
      });
    }
    if (k.has(view, 'tokens') && m.tokens && m.tokens.cache_ratio != null && Number(m.tokens.input || 0) > 0) {
      rows.push({
        label: tagWithSince('缓存命中率', 'tokens'),
        val: k.pct(m.tokens.cache_ratio),
        ratio: Math.min(1, Math.max(0, Number(m.tokens.cache_ratio))),
      });
    }
    if (rows.length < 4 && k.has(view, 'agree') && m.agree && Number(m.agree.counted || 0) > 0) {
      const r = m.agree.picked / m.agree.counted;
      rows.push({
        label: tagWithSince('推荐采纳率', 'agree'),
        val: k.pct(r),
        ratio: Math.min(1, Math.max(0, r)),
      });
    }
    if (rows.length < 4 && k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0 && Number(m.hours || 0) > 0) {
      const r = Number(m.night_hours) / Number(m.hours);
      rows.push({
        label: '0–7 点时段占比',
        val: k.pct(r),
        ratio: Math.min(1, Math.max(0, r)),
      });
    }
    return rows.slice(0, 4);
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const m = view.metrics || {};
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 44, rx = W - 44, span = rx - lx;

    const titles = Array.isArray(view.titles) ? view.titles.filter(t => t && t.name) : [];
    const mainT = titles[0] || {name: '持续出活', text: k.spaced(`本期做完 ${k.comma(m.done)} 轮`), family: 'pass'};
    const subT = titles[1] || null;
    const rawBasis = hidden ? (mainT.anon || mainT.text || '') : (mainT.text || '');
    const mainBasis = k.spaced(k.stripTopicIds(rawBasis));
    const subBasis = subT ? k.spaced(k.stripTopicIds(hidden ? (subT.anon || subT.text || '') : (subT.text || ''))) : '';

    // 主力模型标注（仅展示真实模型，不编造）
    const topModel = k.has(view, 'models_by_hours') && Array.isArray(m.models_by_hours)
      ? m.models_by_hours.find(r => r && r.name && r.name !== '其他模型')
      : null;
    const roleTag = topModel
      ? k.spaced(`主力搭档 · ${topModel.name} ${k.pct(topModel.share)}`)
      : k.spaced(`本期累计 ${k.comma(m.created)} 轮 · ${k.commaHours(m.hours)} 小时`);

    const stats = buildStats(view, k);
    const titleFamilies = titles.map(t => t && t.family).filter(Boolean);
    const footCopy = k.dedupCopy(view, titleFamilies);
    const editionNo = `第 ${k.comma(m.days)} 天版`;

    const statStartY = subT ? 470 : 444;
    const statStep = 56;
    const statsSvg = [];
    stats.forEach((st, idx) => {
      const y = statStartY + idx * statStep;
      const barW = span - 32;
      const fillW = Math.max(8, Math.round(barW * st.ratio));
      statsSvg.push(
        k.text(st.label, lx + 16, y + 18, {size: 13.5, weight: 800, fill: c.ink, width: 220}),
        k.text(st.val, rx - 16, y + 18, {size: 14, weight: 900, fill: c.band, anchor: 'end', width: 220, num: true}),
        `<rect x="${lx + 16}" y="${y + 28}" width="${barW}" height="12" rx="3" fill="${c.track}"/>`,
        `<rect x="${lx + 16}" y="${y + 28}" width="${fillW}" height="12" rx="3" fill="${idx === 0 ? c.accent : c.band}"/>`,
      );
    });

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m43">`,
      `<defs>`
        + k.grainDef('m43-grain', c.ink, 0.03)
        + k.hatchDef('m43-hatch', c.rule, 9, 1)
        + '</defs>',
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m43-grain)"/>`,

      // 收藏球卡复古双外框与内卡片
      `<rect x="18" y="18" width="${W - 36}" height="${H - 36}" rx="14" fill="${c.card_bg}" stroke="${c.band}" stroke-width="3.5"/>`,
      `<rect x="27" y="27" width="${W - 54}" height="${H - 54}" rx="9" fill="none" stroke="${c.rule}" stroke-width="1.4"/>`,

      // 顶栏版次横条
      `<rect x="27" y="27" width="${W - 54}" height="46" rx="8" fill="${c.band}"/>`,
      `<rect x="27" y="55" width="${W - 54}" height="18" fill="${c.band}"/>`,
      k.text(`COVEY 球员卡 · ${view.label}`, lx, 57, {size: 15, weight: 800, fill: c.band_ink, width: 320, num: true}),
      k.text(editionNo, rx, 57, {size: 13.5, weight: 800, fill: c.band_ink, anchor: 'end', width: 160, num: true}),

      // 球员徽章肖像区
      `<rect x="${lx}" y="94" width="${span}" height="132" rx="8" fill="${c.paper}" stroke="${c.rule}" stroke-width="1.4"/>`,
      `<rect x="${lx + 14}" y="108" width="104" height="104" rx="8" fill="url(#m43-hatch)" stroke="${c.band}" stroke-width="2"/>`,
      k.seal(view.owner, lx + 26, 120, 80, c.accent),
      k.text(hidden ? '匿名球员' : view.owner.name, lx + 136, 146, {size: 28, weight: 900, fill: c.ink, family: k.SERIF, width: span - 154}),
      k.text(roleTag, lx + 136, 176, {size: 14, weight: 700, fill: c.muted, width: span - 154, num: true}),
      k.text(k.smartDateRange(view.since, view.until), lx + 136, 202, {size: 13, weight: 700, fill: c.band, mono: true, width: span - 154}),

      // 主称号深色锦旗大带
      `<rect x="${lx}" y="246" width="${span}" height="136" rx="8" fill="${c.band}"/>`,
      `<rect x="${lx + 8}" y="254" width="${span - 16}" height="120" rx="5" fill="none" stroke="${c.band_ink}" stroke-opacity="0.35" stroke-width="1.2"/>`,
      k.text('本期实测称号', W / 2, 276, {size: 12.5, weight: 700, fill: c.band_ink, anchor: 'middle', track: 2}),
      k.text(mainT.name, W / 2, 330, {size: 46, weight: 900, fill: c.band_ink, anchor: 'middle', family: k.SERIF, width: span - 44}),
      k.text(mainBasis, W / 2, 362, {size: 14.5, weight: 700, fill: c.band_ink, anchor: 'middle', width: span - 44, num: true}),

      // 副称号绶带（若有第二个实测称号）
      ...(subT ? [
        `<rect x="${lx}" y="396" width="${span}" height="44" rx="6" fill="${c.sub_band}"/>`,
        k.text(k.spaced(`副称号 · ${subT.name}：${subBasis}`), W / 2, 423, {
          size: 14, weight: 800, fill: c.sub_ink, anchor: 'middle', width: span - 28, num: true,
        }),
      ] : []),

      // 下半实测数据卡面
      `<rect x="${lx}" y="${statStartY - 12}" width="${span}" height="${stats.length * statStep + 18}" rx="8" fill="${c.paper}" stroke="${c.rule}" stroke-width="1.2"/>`,
      ...statsSvg,

      // 底部去重短句与落款
      `<line x1="${lx}" y1="714" x2="${rx}" y2="714" stroke="${c.rule}" stroke-width="1.4"/>`,
      k.text(footCopy.title || '所有称号均按实测门槛直接触发', lx, 742, {size: 14, weight: 800, fill: c.ink, width: span - 110}),
      k.text(cutTxt || '不设排行，不凭空打分，仅记实测数字', lx, 764, {size: 12, weight: 600, fill: c.muted, width: span - 110}),
      k.text('COVEY CARD', rx, 754, {size: 12.5, weight: 800, fill: c.band, anchor: 'end', mono: true}),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m43', render, {
    palettes: PALETTES,
    heroFamilies: [],
    requires: ['titles'],
    series: 'print',
  });
})(typeof window !== 'undefined' ? window : globalThis);
