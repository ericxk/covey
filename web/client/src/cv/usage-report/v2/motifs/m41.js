// m41 化验单：门诊/档案单页检验报告，用实测数据列清推荐采纳率、连胜、两句间隔推进与高思考档等指标，配克制轻自嘲附注。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '门诊蓝表',
      paper: '#F8FAFB',
      ink: '#142430',
      muted: '#465B6B',
      accent: '#B32B1E',
      band: '#174263',
      band_ink: '#F8FAFB',
      ok: '#1F5D46',
      tint: '#EDF3F7',
      rule: '#C6D4DF',
    },
    {
      name: '档案绿笺',
      paper: '#F4F8F4',
      ink: '#16261E',
      muted: '#455B4F',
      accent: '#A83121',
      band: '#1E4D39',
      band_ink: '#F4F8F4',
      ok: '#1E5A42',
      tint: '#E8F1EB',
      rule: '#C3D4C9',
    },
  ];

  function buildRows(view, k) {
    const m = view.metrics || {};
    const rows = [];
    const withSince = (base, key) => {
      const note = k.coverageNote(view, key);
      return note ? k.spaced(`${base} · ${note.replace(/起$/, '')}`) : k.spaced(base);
    };

    if (k.has(view, 'agree') && m.agree && Number(m.agree.counted || 0) > 0) {
      const ag = m.agree;
      const ratio = ag.picked / ag.counted;
      rows.push({
        key: 'agree',
        name: '推荐采纳率',
        val: k.pct(ratio),
        ref: withSince(`${k.comma(ag.picked)}/${k.comma(ag.counted)} 题`, 'agree'),
        flag: ratio >= 0.8 ? '↑ 偏高' : (ratio <= 0.4 ? '↓ 偏低' : '正常'),
        alert: ratio >= 0.8 || ratio <= 0.4,
        ratio,
      });
    }

    if (k.has(view, 'pass_streak') && m.pass_streak) {
      const ps = m.pass_streak;
      const val = view.period === 'all'
        ? Number(ps.record || ps.best_in_period || 0)
        : Number(ps.best_in_period || ps.record || 0);
      if (val > 0) {
        const refBase = ps.record && Number(ps.record) > val
          ? `历史最长 ${k.comma(ps.record)} 轮`
          : (ps.record_at ? `创于 ${String(ps.record_at).slice(0, 5).replace('-', '.')}` : `本期做完 ${k.comma(m.done)} 轮`);
        rows.push({
          key: 'pass_streak',
          name: '连续一次跑通',
          val: k.spaced(`${k.comma(val)} 轮`),
          ref: withSince(refBase, 'pass_streak'),
          flag: val >= 100 ? '↑ 偏高' : '正常',
          alert: val >= 100,
          raw: val,
        });
      }
    }

    if (k.has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0) {
      const sl = m.sleep;
      const spanTxt = sl.from && sl.to ? `${sl.from}–${sl.to}` : '最长空档';
      rows.push({
        key: 'sleep',
        name: '两句间隔推进',
        val: k.spaced(`${k.one(sl.ai_hours)} 小时`),
        ref: withSince(`${spanTxt} 隔 ${k.one(sl.away_hours)} h`, 'sleep'),
        flag: Number(sl.ai_hours) >= 15 ? '↑ 偏高' : '正常',
        alert: Number(sl.ai_hours) >= 15,
        raw: sl,
      });
    }

    if (k.has(view, 'reply') && m.reply && Number(m.reply.count || 0) > 0) {
      const rp = m.reply;
      const fast = rp.within5_share != null && rp.within5_share >= 0.7;
      rows.push({
        key: 'reply',
        name: '问题卡回复速度',
        val: k.spaced(`中位 ${k.fmtDuration(rp.median_s)}`),
        ref: withSince(`5 分钟内 ${k.pct(rp.within5_share)}/${k.comma(rp.count)} 题`, 'reply'),
        flag: fast ? '↑ 偏快' : '正常',
        alert: fast,
      });
    }

    if (k.has(view, 'night_hours') && Number(m.night_hours || 0) > 0) {
      const share = m.night_share != null ? Number(m.night_share) : (Number(m.hours || 0) > 0 ? Number(m.night_hours) / Number(m.hours) : 0);
      rows.push({
        key: 'night',
        name: '0–7 点时段占比',
        val: k.pct(share),
        ref: k.spaced(`凌晨累计 ${k.one(m.night_hours)} 小时`),
        flag: share >= 0.3 ? '↑ 偏高' : '正常',
        alert: share >= 0.3,
        share,
      });
    }

    if (k.has(view, 'deep_think_share') && Number(m.deep_think_share || 0) > 0) {
      const dts = Number(m.deep_think_share);
      rows.push({
        key: 'deep_think',
        name: '高思考档占比',
        val: k.pct(dts),
        ref: '按有效轮次实测统计',
        flag: dts >= 0.8 ? '↑ 偏高' : '正常',
        alert: dts >= 0.8,
        share: dts,
      });
    }

    if (rows.length < 6 && k.has(view, 'leverage') && Number(m.owner_inputs || 0) >= 3 && Number(m.minutes_per_input || 0) > 0) {
      const mins = Number(m.minutes_per_input);
      rows.push({
        key: 'leverage',
        name: '每句换来推进',
        val: k.spaced(`${k.one(mins)} 分钟`),
        ref: k.spaced(`亲口说了 ${k.comma(m.owner_inputs)} 句话`),
        flag: mins >= 30 ? '↑ 偏高' : '正常',
        alert: mins >= 30,
      });
    }

    return rows.slice(0, 6);
  }

  function pickRemark(rows, k) {
    const byKey = Object.create(null);
    rows.forEach(r => { byKey[r.key] = r; });
    if (byKey.agree && byKey.agree.ratio >= 0.8) {
      return '十道问题卡里有八道多顺着推荐选项走，省心是真的，关键处仍建议多看一眼。';
    }
    if (byKey.pass_streak && byKey.pass_streak.raw >= 100) {
      return k.spaced(`连续 ${k.comma(byKey.pass_streak.raw)} 轮一次跑通，手顺的阶段最容易忽略边界回退。`);
    }
    if (byKey.sleep && byKey.sleep.raw) {
      return k.spaced(`两句话中间隔了 ${k.one(byKey.sleep.raw.away_hours)} 小时，机器照样往前拱了 ${k.one(byKey.sleep.raw.ai_hours)} 小时。`);
    }
    if (byKey.deep_think && byKey.deep_think.share >= 0.85) {
      return '绝大部分轮次都开着高思考档，大活小活一律按硬骨头来算。';
    }
    if (byKey.agree && byKey.agree.ratio >= 0.6) {
      return '多数问题卡采纳了推荐项，分歧主要留在需要人拍板的几道题。';
    }
    return '以上各项均取自本机实测账本，按本期完整口径逐项核验。';
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 38, rx = W - 38, span = rx - lx;
    const rows = buildRows(view, k);
    const alertCount = rows.filter(r => r.alert).length;
    const remark = pickRemark(rows, k);
    const specimenNo = `NO.${String(k.fnv1a32(`${view.period}:${view.since}:${view.until}:m41`) % 900000 + 100000)}`;

    // 表格布局（给对照口径列留足 204px，带自 MM.DD 标注也不截断省略号）
    const tableTop = 210;
    const headH = 34;
    const rowH = rows.length <= 4 ? 72 : (rows.length === 5 ? 60 : 52);
    const col1 = lx + 12;          // 项目 w=122
    const col2 = lx + 142;         // 实测 w=98
    const col3 = lx + 248;         // 对照 w=206
    const col4 = rx - 12;          // 提示 anchor=end w=58

    const tableRows = [];
    rows.forEach((r, idx) => {
      const y = tableTop + headH + idx * rowH;
      const midY = y + rowH * 0.56;
      if (idx % 2 === 1) {
        tableRows.push(`<rect x="${lx}" y="${y}" width="${span}" height="${rowH}" fill="${c.tint}"/>`);
      }
      tableRows.push(
        k.text(r.name, col1, midY, {size: 13.5, weight: 800, fill: c.ink, width: 122}),
        k.text(r.val, col2, midY, {size: 15, weight: 900, fill: r.alert ? c.accent : c.ink, width: 98, num: true}),
        k.text(r.ref, col3, midY, {size: 12, weight: 600, fill: c.muted, width: 206, num: true}),
        k.text(r.flag, col4, midY, {size: 13, weight: 800, fill: r.alert ? c.accent : c.ok, anchor: 'end', width: 58}),
        `<line x1="${lx}" y1="${y + rowH}" x2="${rx}" y2="${y + rowH}" stroke="${c.rule}" stroke-width="1"/>`,
      );
    });

    const tableEndY = tableTop + headH + rows.length * rowH;
    const noteY = Math.max(tableEndY + 24, 566);
    const remarkLines = k.wrap(remark, 14.5, span - 144, 2);

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m41">`,
      `<defs>${k.grainDef('m41-grain', c.ink, 0.02)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m41-grain)"/>`,

      // 顶部化验单深色条眉
      `<rect x="0" y="0" width="${W}" height="68" fill="${c.band}"/>`,
      k.text('COVEY 检验科 · 协作化验报告单', lx, 34, {size: 18, weight: 800, fill: c.band_ink, width: 350}),
      k.text(k.spaced(`共核验 ${rows.length} 项 · ${alertCount > 0 ? `${alertCount} 项偏高提示` : '全部平稳'}`), lx, 54, {size: 12.5, weight: 600, fill: c.band_ink, width: 350}),
      k.text(specimenNo, rx, 34, {size: 13.5, weight: 700, fill: c.band_ink, anchor: 'end', mono: true, width: 150}),
      k.text(view.label, rx, 54, {size: 12.5, weight: 600, fill: c.band_ink, anchor: 'end', width: 150, num: true}),

      // 受检人三栏信息条
      `<rect x="${lx}" y="86" width="${span}" height="66" rx="4" fill="${c.tint}" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<line x1="${lx + 158}" y1="96" x2="${lx + 158}" y2="142" stroke="${c.rule}" stroke-width="1"/>`,
      `<line x1="${lx + 318}" y1="96" x2="${lx + 318}" y2="142" stroke="${c.rule}" stroke-width="1"/>`,
      k.text('受检对象', lx + 14, 108, {size: 11.5, weight: 700, fill: c.muted}),
      k.text(hidden ? '匿名标本' : view.owner.name, lx + 14, 134, {size: 16.5, weight: 800, fill: c.ink, width: 134}),
      k.text('样本跨度', lx + 172, 108, {size: 11.5, weight: 700, fill: c.muted}),
      k.text(k.spaced(`${k.comma(view.metrics.days)} 天（活跃 ${k.comma(view.metrics.active_days)} 天）`), lx + 172, 134, {size: 14.5, weight: 800, fill: c.ink, width: 138, num: true}),
      k.text('采集日期', lx + 332, 108, {size: 11.5, weight: 700, fill: c.muted}),
      k.text(k.smartDateRange(view.since, view.until), lx + 332, 134, {size: 14, weight: 700, fill: c.ink, mono: true, width: 180}),

      // 报告摘要副行
      k.text('检验结果一览', lx, 186, {size: 17, weight: 900, fill: c.ink}),
      k.text(cutTxt || '仅列当前周期实测达标项', rx, 186, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end', width: 320}),

      // 表头与双线
      `<line x1="${lx}" y1="${tableTop}" x2="${rx}" y2="${tableTop}" stroke="${c.band}" stroke-width="2.2"/>`,
      `<rect x="${lx}" y="${tableTop + 2}" width="${span}" height="${headH - 2}" fill="${c.tint}"/>`,
      k.text('检验项目', col1, tableTop + 23, {size: 12.5, weight: 800, fill: c.band}),
      k.text('实测结果', col2, tableTop + 23, {size: 12.5, weight: 800, fill: c.band}),
      k.text('对照口径', col3, tableTop + 23, {size: 12.5, weight: 800, fill: c.band}),
      k.text('提示', col4, tableTop + 23, {size: 12.5, weight: 800, fill: c.band, anchor: 'end'}),
      `<line x1="${lx}" y1="${tableTop + headH}" x2="${rx}" y2="${tableTop + headH}" stroke="${c.band}" stroke-width="1.4"/>`,
      ...tableRows,
      `<line x1="${lx}" y1="${tableEndY}" x2="${rx}" y2="${tableEndY}" stroke="${c.band}" stroke-width="2"/>`,

      // 检验科附注 + 椭圆核验红章
      `<rect x="${lx}" y="${noteY}" width="${span}" height="106" rx="4" fill="${c.tint}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text('检验附注', lx + 16, noteY + 26, {size: 12.5, weight: 800, fill: c.band}),
      k.lines(remarkLines, lx + 16, noteY + 54, 24, {size: 14.5, weight: 700, fill: c.ink, family: k.SERIF}),
      `<g transform="translate(${rx - 64}, ${noteY + 54}) rotate(-11)">`
        + `<ellipse cx="0" cy="0" rx="44" ry="26" fill="none" stroke="${c.accent}" stroke-width="2.2"/>`
        + `<ellipse cx="0" cy="0" rx="38" ry="20" fill="none" stroke="${c.accent}" stroke-width="0.9" stroke-dasharray="3 2"/>`
        + k.text('已核验', 0, -2, {size: 13.5, weight: 900, fill: c.accent, anchor: 'middle'})
        + k.text(k.shortDate(view.until), 0, 14, {size: 11, weight: 700, fill: c.accent, anchor: 'middle', mono: true})
        + '</g>',

      // 底栏落款
      `<line x1="${lx}" y1="716" x2="${rx}" y2="716" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text('本单仅据实记录，不作工时焦虑诊断依据', lx, 746, {size: 12.5, weight: 600, fill: c.muted, width: 320}),
      k.text(k.spaced(`共做完 ${k.comma(view.metrics.done)} 轮 · ${k.commaHours(view.metrics.hours)} 小时`), lx, 768, {size: 12.5, weight: 700, fill: c.ink, width: 320, num: true}),
      k.text(hidden ? '匿名受检' : view.owner.name, rx - 58, 756, {size: 16.5, weight: 800, fill: c.ink, anchor: 'end', width: 150}),
      k.seal(view.owner, rx - 44, 728, 42, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m41', render, {
    palettes: PALETTES,
    heroFamilies: ['ask', 'pass'],
    requires: ['checkup'],
    series: 'objects',
  });
})(typeof window !== 'undefined' ? window : globalThis);
