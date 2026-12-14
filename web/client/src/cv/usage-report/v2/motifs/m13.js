// m13 图书馆借书卡：牛皮档案借阅卡 + 顶孔护环 + 合并时间列 8 行完整明细与末尾合计验算行（仅在峰值/未完结行盖章）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '牛皮森绿', backdrop: '#D6CEBE', shadow: '#B7AD9A', paper: '#F7F0DE', ink: '#2A2621', muted: '#5D5446', band: '#2A473E', band_ink: '#F7F0DE', red: '#942F25', rule: '#B5A78C', line: '#C3D7DE', border: '#C6BA9F'},
    {name: '档案藏青', backdrop: '#CED5DC', shadow: '#AEB8C2', paper: '#F4F7FA', ink: '#1C2733', muted: '#4E5D6C', band: '#1F3A56', band_ink: '#F4F7FA', red: '#9A2E25', rule: '#A5B4C2', line: '#CCD8E4', border: '#B7C4D0'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const cx = 40, cy = 26, cw = 520, ch = 768, lx = 72, rx = 528;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（活跃话题 / 破纪录 / 连续跑通，缺失退回 v2.1）
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m13">`,
      `<defs>${k.grainDef('m13-grain', c.ink, 0.032)}${k.hatchDef('m13-hatch', c.band, 0.45, 6)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      `<rect x="${cx + 6}" y="${cy + 8}" width="${cw}" height="${ch}" rx="6" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="6" fill="${c.paper}" stroke="${c.border}" stroke-width="1.5"/>`,
      `<rect x="${cx}" y="${cy}" width="${cw}" height="${ch}" rx="6" fill="url(#m13-grain)"/>`,
      // 顶部装订圆孔与牛皮护圈
      `<circle cx="${W / 2}" cy="${cy + 24}" r="15" fill="none" stroke="${c.rule}" stroke-width="2.5"/>`,
      `<circle cx="${W / 2}" cy="${cy + 24}" r="10.5" fill="${c.backdrop}" stroke="${c.rule}" stroke-width="1.4"/>`,
    ];

    // 双红线借阅卡头
    out.push(
      `<line x1="${lx}" y1="${cy + 48}" x2="${rx}" y2="${cy + 48}" stroke="${c.red}" stroke-width="2.5"/>`,
      k.text('COVEY 借阅登记卡', lx, cy + 77, {size: 21, weight: 800, fill: c.red, family: k.SERIF, track: 1.5}),
      k.badge(view.label, rx, cy + 56, {h: 28, px: 12, size: 13.5, weight: 700, bg: c.band, fg: c.band_ink, align: 'right', maxW: 225, num: true}).svg,
      `<line x1="${lx}" y1="${cy + 93}" x2="${rx}" y2="${cy + 93}" stroke="${c.red}" stroke-width="2.5"/>`,
    );

    // 借阅人与连跑原义栏（留足安全宽距，确保超长全大写英文署名与同 y 右列零碰撞）
    const roundLabel = m.done > 0 ? '累计完成' : '新开任务';
    const roundVal = `${k.comma(m.done > 0 ? m.done : m.created)} 轮`;
    const rightLabel = k.has(view, 'streak') ? '连续在跑' : (topicsActive > 0 ? '活跃话题' : roundLabel);
    const rightVal = k.has(view, 'streak')
      ? `连续 ${m.streak} 天`
      : (topicsActive > 0 ? `${k.comma(topicsActive)} 个话题` : roundVal);
    out.push(
      k.text('借阅人', lx, cy + 114, {size: 12.5, weight: 700, fill: c.muted}),
      k.text(!hidden && view.owner.name ? view.owner.name : '匿名借阅', lx, cy + 142, {size: 22, weight: 700, fill: c.ink, family: k.SERIF, width: 152}),
      k.text(rightLabel, lx + 178, cy + 114, {size: 12.5, weight: 700, fill: c.muted}),
      k.text(rightVal, lx + 178, cy + 142, {size: 18.5, weight: 800, fill: c.ink, width: 162, num: true}),
      `<line x1="${lx}" y1="${cy + 158}" x2="${rx - 96}" y2="${cy + 158}" stroke="${c.rule}" stroke-width="1.5"/>`,
    );

    // 右上倾斜圆形馆藏印章（单项破纪录明写该项，无 pass_rate 时印活跃天数避免和右侧轮次重复）
    const recShort = {
      hours: {top: '工时新高', fmt: v => `${k.one(v)} h`},
      created: {top: '新开新高', fmt: v => `${k.comma(v)} 轮`},
      done: {top: '做完新高', fmt: v => `${k.comma(v)} 轮`},
      topics: {top: '话题新高', fmt: v => `${k.comma(v)} 个`},
      peak: {top: '并行新高', fmt: v => `${Math.round(Number(v || 0))} 个`},
    };
    let stampTop = '活跃天数';
    let stampVal = `${m.active_days} / ${m.days} 天`;
    if (recs && (!hero || hero.key !== 'records') && recs.length === 1 && recShort[recs[0].key]) {
      stampTop = recShort[recs[0].key].top;
      stampVal = recShort[recs[0].key].fmt(recs[0].value);
    } else if (recs && (!hero || hero.key !== 'records')) {
      stampTop = '刷新纪录';
      stampVal = `${recs.length} 项新高`;
    } else if (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null) {
      stampTop = '跑通率';
      stampVal = k.pct(m.pass_rate);
    }
    out.push(
      `<g transform="translate(${rx - 40},${cy + 134}) rotate(10)" opacity="0.92">`,
      `<circle cx="0" cy="0" r="38" fill="none" stroke="${c.band}" stroke-width="2.2"/>`,
      `<circle cx="0" cy="0" r="32" fill="none" stroke="${c.band}" stroke-width="1"/>`,
      k.text(stampTop, 0, -7, {size: 11, weight: 700, fill: c.band, anchor: 'middle', width: 56}),
      k.text(stampVal, 0, 14, {size: 14.5, weight: 800, fill: c.band, anchor: 'middle', num: true, width: 56}),
      `</g>`,
    );

    // 主角数字行（看点换核时大数跟随当前选定看点，否则保持累计工时 + 完成/新开轮次）
    const rightSummary = hero
      ? hero.label
      : (topicsActive > 0 && rightLabel !== '活跃话题'
        ? `活跃 ${k.comma(topicsActive)} 个话题 · ${m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`}`
        : `${roundLabel} ${roundVal}`);
    const rightSubLine = hero
      ? (hero.sub || hero.since || `累计 ${k.commaHours(m.hours)} 小时`)
      : (k.has(view, 'peak') ? `最多 ${m.peak} 个 AI 并行` : `折合 ${k.one(m.workdays)} 个工作日`);
    out.push(
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', lx, cy + 218, {
        size: 54, unitSize: 20, weight: 900, unitWeight: 700, fill: c.band, width: 230, track: -2, dx: 8,
      }),
      k.text(rightSummary, rx, cy + 204, {size: 15.5, weight: 800, fill: c.red, anchor: 'end', width: 214, num: true}),
      k.text(rightSubLine, rx, cy + 226, {size: 13.5, weight: 600, fill: c.muted, anchor: 'end', width: 214}),
      `<line x1="${lx}" y1="${cy + 236}" x2="${rx}" y2="${cy + 236}" stroke="${c.red}" stroke-width="1.6"/>`,
    );

    // 借阅明细表：日报合并时间列并画满 8 行（00–24 点），周报画全 7 行，长周期按周/分段合并时间段列
    const thY = cy + 260;
    const isSegTable = !isDaily && items.some(it => it.kind === 'weekly' || it.kind === 'segment');
    out.push(
      k.text(isDaily ? '时段区间' : (isSegTable ? '时间段' : '日期'), lx, thY, {size: 13, weight: 800, fill: c.muted}),
      isDaily || isSegTable ? '' : k.text('星期', lx + 68, thY, {size: 13, weight: 800, fill: c.muted}),
      k.text(ser.metric !== 'hours' ? ser.title.replace(/^各段/, '') : 'AI 干活', lx + 124, thY, {size: 13, weight: 800, fill: c.muted}),
      k.text(ser.metric !== 'hours' ? '分布对比条' : '工时对比条', lx + 230, thY, {size: 13, weight: 800, fill: c.muted}),
      k.text('印记', rx, thY, {size: 13, weight: 800, fill: c.muted, anchor: 'end'}),
      `<line x1="${lx}" y1="${thY + 10}" x2="${rx}" y2="${thY + 10}" stroke="${c.red}" stroke-width="1.6"/>`,
    );

    const rowH = items.length >= 8 ? 38 : 42;
    items.forEach((it, idx) => {
      const ry = thY + 34 + idx * rowH;
      const hi = idx === pk && it.value > 0;
      const col = hi ? c.red : c.band;
      const bw = it.value > 0 ? Math.max(6, (it.value / maxV) * 116) : 0;

      const barSvg = it.isFuture
        ? `<rect x="${lx + 230}" y="${ry - 9}" width="42" height="9" fill="url(#m13-hatch)" stroke="${c.band}" stroke-opacity="0.45" stroke-width="1"/>`
        : bw > 0
          ? (it.isPartial
            ? `<rect x="${lx + 230}" y="${ry - 9}" width="${bw.toFixed(1)}" height="9" fill="url(#m13-hatch)" stroke="${col}" stroke-width="1.4"/>`
            : `<rect x="${lx + 230}" y="${ry - 9}" width="${bw.toFixed(1)}" height="9" fill="${col}"/>`)
          : '';

      // 仅在峰值、未完结、未到行盖章（删除逐行“已登记”）
      const bKind = it.kind;
      const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
      let stampCell = '';
      if (hi) {
        const lbl = isDaily ? '最忙时段' : (bKind === 'weekly' ? '最忙一周' : (bKind === 'segment' ? '最忙一段' : '最忙日'));
        stampCell = `<g transform="translate(${rx - 38},${ry - 4}) rotate(-2)">`
          + `<rect x="-38" y="-11" width="76" height="21" rx="2" fill="none" stroke="${c.red}" stroke-width="1.5"/>`
          + k.text(lbl, 0, 4, {size: 12, weight: 800, fill: c.red, anchor: 'middle', width: 70})
          + `</g>`;
      } else if (it.isPartial) {
        stampCell = `<g transform="translate(${rx - 44},${ry - 4})">`
          + `<rect x="-44" y="-11" width="88" height="21" rx="2" fill="none" stroke="${c.band}" stroke-width="1.2" stroke-dasharray="3 2"/>`
          + k.text(`截至 ${view.cutoff}`, 0, 4, {size: 11.5, weight: 700, fill: c.band, anchor: 'middle', width: 82})
          + `</g>`;
      } else if (it.isFuture) {
        stampCell = k.text('未到', rx, ry, {size: 12.5, weight: 600, fill: c.muted, anchor: 'end'});
      }

      out.push(
        isDaily || isSeg
          ? k.text(`${it.spanLabel}${it.isPartial ? '*' : ''}`, lx, ry, {size: 14, weight: hi ? 800 : 600, fill: hi ? c.red : c.ink, mono: true, width: 116})
          : k.text(it.date, lx, ry, {size: 14, fill: c.ink, mono: true, width: 62})
            + k.text(it.isPartial ? `${it.label}*` : it.label, lx + 68, ry, {size: 14, weight: hi ? 800 : 600, fill: hi ? c.red : c.ink, width: 50}),
        k.text(it.isFuture ? '—' : `${fmtVal(it.value)} ${unitWord}`, lx + 124, ry, {size: 14.5, weight: hi ? 800 : 700, fill: it.isFuture ? c.muted : col, num: true, width: 98}),
        barSvg,
        stampCell,
        `<line x1="${lx}" y1="${ry + 12}" x2="${rx}" y2="${ry + 12}" stroke="${c.line}" stroke-width="1"/>`,
      );
    });

    // 单列原始精度合计行（工时口径按银行家舍入校验尾差，换核口径合计各段实测值）
    const sumY = thY + 34 + items.length * rowH + 6;
    if (ser.metric !== 'hours') {
      const serTotal = ser.metric === 'peak'
        ? Math.max(...items.map(it => Number(it.value || 0)), 0)
        : items.reduce((acc, it) => acc + (it.isFuture ? 0 : Number(it.value || 0)), 0);
      out.push(
        `<line x1="${lx}" y1="${sumY - 19}" x2="${rx}" y2="${sumY - 19}" stroke="${c.band}" stroke-width="1.8"/>`,
        k.text(ser.metric === 'peak' ? '全期最高并发' : '各段实测合计', lx, sumY, {size: 14.5, weight: 800, fill: c.ink}),
        k.text(`${fmtVal(serTotal)} ${unitWord}`, lx + 124, sumY, {size: 16, weight: 900, fill: c.band, num: true, width: 110}),
        k.text(`累计工时 ${k.commaHours(m.hours)} 小时`, rx, sumY, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 200, num: true}),
      );
    } else {
      const shownTenths = v => Math.round(Number(String(k.one(v)).replace(/,/g, '')) * 10);
      const shownSumTenths = items.reduce((acc, it) => acc + (it.isFuture ? 0 : shownTenths(it.value)), 0);
      const totalShownTenths = shownTenths(m.hours);
      const hasRoundDiff = shownSumTenths !== totalShownTenths;
      out.push(
        `<line x1="${lx}" y1="${sumY - 19}" x2="${rx}" y2="${sumY - 19}" stroke="${c.band}" stroke-width="1.8"/>`,
        k.text('原始精度合计', lx, sumY, {size: 14.5, weight: 800, fill: c.ink}),
        k.text(`${k.one(m.hours)} 小时`, lx + 124, sumY, {size: 16, weight: 900, fill: c.band, num: true, width: 110}),
        k.text(
          hasRoundDiff
            ? '各行取整之和略有尾差'
            : (isDaily ? '8 段覆盖 0–24 点' : (items[0] && items[0].kind === 'weekly' ? `近 ${m.days} 天按周相加` : (items[0] && items[0].kind === 'segment' ? `近 ${m.days} 天分段相加` : `近 ${m.days} 天逐日相加`))),
          rx, sumY, {size: 12.5, weight: 700, fill: c.muted, anchor: 'end', width: 200},
        ),
      );
    }

    // 底部落款与私章
    const footLineY = cy + ch - 76;
    out.push(
      `<line x1="${lx}" y1="${footLineY}" x2="${rx}" y2="${footLineY}" stroke="${c.band}" stroke-width="2"/>`,
      k.seal(view.owner, lx, footLineY + 14, 34, c.band),
      k.text(`“${k.headline(view)}”`, lx + 44, footLineY + 36, {size: 15.5, weight: 700, fill: c.band, width: 256}),
      k.text(cutTxt || `ARCHIVE ${view.date_key}`, rx, footLineY + 36, {size: 13, weight: 700, fill: c.muted, anchor: 'end', width: 152, mono: !cutTxt}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m13', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
