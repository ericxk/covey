// m05 孔版专色画报：日本 Risograph 棉纸双色套印网点 + 累计值当题眼 + 逐柱标数基准图（移开基线错版红点、补全日版 3 小时区间）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '钴蓝朱红', paper: '#F8F3E8', ink: '#1A3BA8', muted: '#3F4A6B', band: '#C43419', band_ink: '#F8F3E8', body: '#1A2650'},
    {name: '松绿柿红', paper: '#F6F3EB', ink: '#175442', muted: '#3F5850', band: '#BF3A20', band_ink: '#F6F3EB', body: '#19352D'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxRaw = Math.max(...items.map(x => x.value), 0.001);
    const cap = k.niceCeil(maxRaw, 1);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（周对比 / 负责人派活 / 活跃话题，缺失优雅回退 v2.1）
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;

    // 底部双栏孔版读数注记（去掉重复三栏，仅留峰值占比与 v2.2/v2.1 核验信息）
    const bKind = items[0] && items[0].kind;
    const isSeg = !isDaily && (bKind === 'weekly' || bKind === 'segment');
    const totalSer = items.reduce((acc, x) => acc + Number(x.value || 0), 0);
    const pkShare = ser.metric === 'hours'
      ? (m.hours > 0 && pkItem.value > 0 ? pkItem.value / m.hours : 0)
      : (totalSer > 0 && pkItem.value > 0 ? pkItem.value / totalSer : 0);
    const colA = {
      label: isDaily
        ? '最忙 3 小时段'
        : (bKind === 'weekly'
          ? '最忙一周'
          : (bKind === 'segment'
            ? '最忙一段'
            : (k.isMondayWeek(view) ? '本周最忙一天' : `近 ${m.days} 天最忙一天`))),
      value: isDaily
        ? `${pkItem.spanLabel} · ${fmtVal(pkItem.value)} ${ser.unit}`
        : `${isSeg ? pkItem.spanLabel : pkItem.label} · ${fmtVal(pkItem.value)} ${unitWord}`,
      sub: pkShare > 0 ? `占本期${ser.metric === 'hours' ? '工时' : ''} ${k.pct(pkShare)}` : '本期暂无峰值',
    };
    let colB;
    if (wowH && (!hero || hero.key !== 'wow')) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      colB = {
        label: `较${prevLbl}变化`,
        value: pctStr === '0%' ? '持平' : `${ch > 0 ? '+' : '-'}${pctStr}`,
        sub: `${prevLbl}累计 ${k.one(wowH.last)} 小时`,
      };
    } else if (deleg && (!hero || hero.key !== 'delegation')) {
      colB = {
        label: '负责人派活工时占比',
        value: k.pct(deleg.lead_share),
        sub: deleg.leads > 0 ? `${deleg.leads} 位负责人 · 派活 ${k.comma(deleg.dispatches)} 次` : `累计派活 ${k.comma(deleg.dispatches)} 次`,
      };
    } else if (topicsActive > 0) {
      colB = {
        label: '活跃话题',
        value: `${k.comma(topicsActive)} 个`,
        sub: m.done > 0 ? `累计做完 ${k.comma(m.done)} 轮` : `本期新开 ${k.comma(m.created)} 轮`,
      };
    } else if (k.has(view, 'night_hours') && m.night_hours > 0) {
      colB = {
        label: '凌晨 0–7 点',
        value: `${k.one(m.night_hours)} 小时`,
        sub: isDaily ? `占全天 ${k.pct(m.night_hours / Math.max(0.01, m.hours))}` : `${m.night_days} 晚有任务在跑`,
      };
    } else if (m.done > 0) {
      colB = {
        label: '累计完成',
        value: `${k.comma(m.done)} 轮`,
        sub: k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : `新开 ${k.comma(m.created)} 轮`,
      };
    } else {
      colB = {
        label: '新开任务',
        value: `${k.comma(m.created)} 轮`,
        sub: `活跃 ${m.active_days} / ${m.days} 天`,
      };
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m05">`,
      `<defs>`,
      `<pattern id="m05-bg" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="0.8" fill="${c.ink}" fill-opacity="0.08"/></pattern>`,
      `<pattern id="m05-dots-a" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.35" fill="${c.ink}"/></pattern>`,
      `<pattern id="m05-dots-b" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1.35" fill="${c.band}"/></pattern>`,
      k.hatchDef('m05-hatch', c.ink, 0.45, 7),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m05-bg)"/>`,
    ];

    // 顶栏：双色套印印章 + 周期 + 署名（匿名时隐藏真名）
    const tag = isDaily ? '孔版日报' : `孔版近 ${m.days} 天`;
    const stamp = k.badge(tag, 38, 28, {h: 34, px: 14, size: 15, weight: 800, bg: c.band, fg: c.band_ink, maxW: 165});
    out.push(stamp.svg);
    const dateRange = view.since === view.until ? k.shortDate(view.until) : `${k.shortDate(view.since)}–${k.shortDate(view.until)}`;
    out.push(k.text(dateRange, 38 + stamp.width + 12, 51, {size: 15, weight: 700, fill: c.ink, mono: true, width: 155}));
    out.push(k.seal(view.owner, 526, 28, 36, c.ink));
    if (!hidden && view.owner.name) {
      out.push(k.text(view.owner.name, 516, 54, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 145}));
    }

    // 主角数字区：有看点换核时以当前看点为主数字，否则保留累计工时
    const kicker = hero
      ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label)
      : (isDaily ? '这一天，AI 累计干活' : `近 ${m.days} 天，AI 累计干活`);
    const subHeadline = hero ? (hero.sub || k.headline(view)) : k.headline(view);
    out.push(
      k.text(kicker, 38, 102, {size: 17, weight: 700, fill: c.band, width: 340}),
      cutTxt ? k.text(cutTxt, 562, 102, {size: 14.5, weight: 700, fill: c.muted, anchor: 'end', width: 185}) : '',
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', 36, 198, {
        size: 96, unitSize: 30, weight: 900, unitWeight: 700, fill: c.ink, width: 524, track: -3, dx: 10,
      }),
      k.text(subHeadline, 38, 236, {size: 19, weight: 700, fill: c.body, width: 524}),
      `<line x1="38" y1="256" x2="562" y2="256" stroke="${c.ink}" stroke-width="2.5"/>`,
    );

    // 孔版双色逐柱基准图：基线干净无错版毛刺，错版网点缩进柱身上段且距零线留足 6px 空白
    const chartTitle = ser.metric !== 'hours'
      ? `${ser.title}（${unitWord}）`
      : (isDaily
        ? '0–24 点每 3 小时累计工时（小时）'
        : (bKind === 'weekly' ? '按周累计工时（小时）' : (bKind === 'segment' ? '分段累计工时（小时）' : `近 ${m.days} 天每日工时（小时）`)));
    const chartLeg = isDaily
      ? '专色红为最忙 3 小时段'
      : (isSeg
        ? (view.partial ? '专色红为最忙段 · 斜纹为末段未完结' : '专色红为最忙一段')
        : (view.partial ? '专色红为最高日 · 斜纹为今日' : (k.isMondayWeek(view) ? '专色红为本周最高日' : '专色红为最高日')));
    out.push(
      k.text(chartTitle, 38, 286, {size: 15, weight: 800, fill: c.ink, width: 315}),
      k.text(chartLeg, 562, 286, {size: 13.5, weight: 700, fill: c.band, anchor: 'end', width: 215}),
    );

    const baseY = 548, chartH = 212, startX = 42, usableW = 516;
    // 中位参考虚线与上限标注（单版印刷，清晰可读）
    out.push(
      `<line x1="38" y1="${(baseY - chartH).toFixed(1)}" x2="562" y2="${(baseY - chartH).toFixed(1)}" stroke="${c.ink}" stroke-opacity="0.14" stroke-width="1" stroke-dasharray="3 4"/>`,
      `<line x1="38" y1="${(baseY - chartH / 2).toFixed(1)}" x2="562" y2="${(baseY - chartH / 2).toFixed(1)}" stroke="${c.ink}" stroke-opacity="0.14" stroke-width="1" stroke-dasharray="3 4"/>`,
    );
    const step = usableW / Math.max(1, items.length);
    const bw = Math.min(54, step * 0.66);

    items.forEach((it, idx) => {
      const bx = startX + idx * step + (step - bw) / 2;
      const hi = idx === pk && it.value > 0;
      if (it.isFuture) {
        out.push(
          `<rect x="${bx.toFixed(1)}" y="${baseY - 18}" width="${bw.toFixed(1)}" height="18" fill="url(#m05-hatch)" stroke="${c.ink}" stroke-opacity="0.45" stroke-width="1.2" stroke-dasharray="3 2"/>`,
          k.text('未到', (bx + bw / 2).toFixed(1), baseY - 26, {size: 12.5, weight: 700, fill: c.muted, anchor: 'middle'}),
        );
      } else if (it.value > 0) {
        const bh = Math.max(12, (it.value / cap) * chartH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m05-hatch)" stroke="${c.ink}" stroke-width="2" stroke-dasharray="4 3"/>`);
        } else {
          // 仅对高柱加错版网点，且严格收在零线以上 8px 处，绝不压基线造成毛刺
          if (bh >= 26) {
            const dotH = bh - 8;
            out.push(`<rect x="${(bx + 5).toFixed(1)}" y="${(by - 4).toFixed(1)}" width="${bw.toFixed(1)}" height="${dotH.toFixed(1)}" fill="url(#${hi ? 'm05-dots-a' : 'm05-dots-b'})" fill-opacity="0.42"/>`);
          }
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.band : c.ink}"/>`);
        }
        const valLbl = fmtVal(it.value) + (it.isPartial ? '*' : '');
        out.push(k.text(valLbl, (bx + bw / 2).toFixed(1), (by - 10).toFixed(1), {size: hi ? 16.5 : 14, weight: 800, fill: hi ? c.band : c.ink, anchor: 'middle', num: true}));
      } else {
        out.push(k.text('0', (bx + bw / 2).toFixed(1), baseY - 8, {size: 12.5, weight: 600, fill: c.muted, anchor: 'middle', mono: true}));
      }
      // 日版清晰标完整区间 00–03 .. 21–24；周版标星期 + 日期；长周期分段只印段首/段尾防叠字
      const xLbl = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      const cellMaxW = Math.max(24, step - 6);
      out.push(k.text(xLbl, (bx + bw / 2).toFixed(1), baseY + 23, {size: isDaily || isSeg ? 12.5 : 14.5, weight: hi ? 800 : 700, fill: hi ? c.band : c.body, anchor: 'middle', mono: isDaily || isSeg, width: cellMaxW}));
      if (!isDaily) {
        const subDate = isSeg
          ? (it.spanLabel && it.spanLabel.includes('–') ? `–${it.spanLabel.split('–')[1]}` : '')
          : it.date;
        if (subDate) {
          out.push(k.text(subDate, (bx + bw / 2).toFixed(1), baseY + 42, {size: 11.5, weight: 600, fill: c.muted, anchor: 'middle', mono: true, width: cellMaxW}));
        }
      }
    });
    // 单版利落零基线（无任何错版红点干扰）
    out.push(`<line x1="38" y1="${baseY}" x2="562" y2="${baseY}" stroke="${c.ink}" stroke-width="2.2"/>`);

    // 底部孔版双栏注记
    const footTop = 612;
    out.push(
      `<line x1="38" y1="${footTop}" x2="562" y2="${footTop}" stroke="${c.ink}" stroke-width="2.5"/>`,
      `<line x1="306" y1="${footTop + 16}" x2="306" y2="${footTop + 102}" stroke="${c.ink}" stroke-opacity="0.26" stroke-width="1.4"/>`,
      k.text(colA.label, 38, footTop + 34, {size: 14.5, weight: 700, fill: c.band, width: 252}),
      k.text(colA.value, 38, footTop + 72, {size: 26, weight: 800, fill: c.ink, width: 252, num: true}),
      k.text(colA.sub, 38, footTop + 98, {size: 14, weight: 600, fill: c.muted, width: 252}),
      k.text(colB.label, 322, footTop + 34, {size: 14.5, weight: 700, fill: c.band, width: 240}),
      k.text(colB.value, 322, footTop + 72, {size: 26, weight: 800, fill: c.ink, width: 240, num: true}),
      k.text(colB.sub, 322, footTop + 98, {size: 14, weight: 600, fill: c.muted, width: 240}),
      `<line x1="38" y1="740" x2="562" y2="740" stroke="${c.ink}" stroke-opacity="0.28" stroke-width="1.2"/>`,
      k.text(hero ? k.spaced(`全期累计 ${k.commaHours(m.hours)} 小时 · ${k.comma(m.active_days)}/${k.comma(m.days)} 天有活`) : `折合 ${k.one(m.workdays)} 个工作日（8 小时 / 天）`, 38, 778, {size: 14.5, weight: 600, fill: c.muted, width: 340}),
      k.text('Covey 孔版印记', 562, 778, {size: 14, weight: 800, fill: c.ink, anchor: 'end', mono: true}),
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m05', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
