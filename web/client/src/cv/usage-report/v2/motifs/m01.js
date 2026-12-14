// m01 瑞士国际大字报：满版朱红/钴蓝/芥末黄撞色 + 大字只承载累计工时 + 峰柱标数与今日空心 + v2.2 纪录/周对比接入。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '朱红', paper: '#C2361F', ink: '#FFFFFF', muted: '#FFEAE3', band: '#181715', band_ink: '#FAF5EC', dark: '#181715', night: '#181715'},
    {name: '钴蓝', paper: '#1B449C', ink: '#FFFFFF', muted: '#DCE7FC', band: '#F2C230', band_ink: '#171614', dark: '#111622', night: '#F2C230'},
    {name: '芥末黄', paper: '#E3B23C', ink: '#171614', muted: '#382B0E', band: '#B32D1A', band_ink: '#FFFFFF', dark: '#171614', night: '#B32D1A'},
  ];

  // 把 v2.2 单条纪录或差一点纪录翻成大白话短句
  function formatRecord(rec, k, isNear) {
    if (!rec || !rec.key) return '';
    const map = {
      hours: {name: '工时', fmt: v => `${k.one(v)} 小时`},
      created: {name: '新开轮次', fmt: v => `${k.comma(v)} 轮`},
      done: {name: '做完轮次', fmt: v => `${k.comma(v)} 轮`},
      topics: {name: '活跃话题', fmt: v => `${k.comma(v)} 个`},
      peak: {name: '同时运行', fmt: v => `${Math.round(Number(v || 0))} 个 AI`},
    };
    const meta = map[rec.key];
    if (!meta) return '';
    const cur = meta.fmt(rec.value);
    if (isNear) {
      const top = rec.record != null ? meta.fmt(rec.record) : '';
      return top ? `差一点破纪录：${meta.name} ${cur}（历史 ${top}）` : `逼近纪录：${meta.name} ${cur}`;
    }
    const prev = rec.previous != null ? meta.fmt(rec.previous) : '';
    return prev ? `刷新${meta.name}纪录：${cur}（原纪录 ${prev}）` : `刷新${meta.name}纪录：${cur}`;
  }

  function drawChart(view, k, c, x, y, w, h, ser) {
    const out = [
      `<line x1="${x}" y1="${y + h}" x2="${x + w}" y2="${y + h}" stroke="${c.ink}" stroke-opacity="0.55" stroke-width="1.8"/>`,
      `<line x1="${x}" y1="${(y + h * 0.5).toFixed(1)}" x2="${x + w}" y2="${(y + h * 0.5).toFixed(1)}" stroke="${c.ink}" stroke-opacity="0.18" stroke-width="1" stroke-dasharray="4 4"/>`,
    ];
    if (view.period === 'daily') {
      const hours = view.series.hourly || [];
      const top = Math.max(...hours, 0.001);
      const cap = k.niceCeil(top, 1);
      const pkHr = hours.reduce((b, v, i) => (v > (hours[b] || -1) ? i : b), 0);
      const cut = k.cutoffHour(view).decimal;
      const bw = 16, step = (w - bw) / 23;
      const capOnLeft = pkHr >= 12;
      out.push(k.text(`${k.one(cap)} h`, capOnLeft ? x : x + w, y + 6, {size: 12, weight: 700, fill: c.muted, anchor: capOnLeft ? 'start' : 'end', mono: true}));
      hours.forEach((v, i) => {
        const bx = x + i * step;
        const future = Boolean(view.partial && i >= Math.ceil(cut) && cut < 24);
        if (future) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${(y + h - 16).toFixed(1)}" width="${bw}" height="16" fill="none" stroke="${c.ink}" stroke-opacity="0.48" stroke-width="1.2" stroke-dasharray="2 2"/>`);
        } else if (v > 0) {
          const bh = Math.max(6, (v / cap) * (h - 24));
          const by = y + h - bh;
          const fill = i < 7 ? c.night : c.ink;
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" fill="${fill}"/>`);
          if (i === pkHr) {
            const lx = Math.max(x + 28, Math.min(x + w - 28, bx + bw / 2));
            out.push(k.text(`${k.one(v)} h`, lx.toFixed(1), (by - 8).toFixed(1), {size: 13.5, weight: 800, fill: c.ink, anchor: 'middle', num: true}));
          }
        } else {
          out.push(`<circle cx="${(bx + bw / 2).toFixed(1)}" cy="${(y + h - 3).toFixed(1)}" r="2" fill="${c.muted}" fill-opacity="0.5"/>`);
        }
      });
      [[0, 'start', '00:00'], [6, 'middle', '06:00'], [12, 'middle', '12:00'], [18, 'middle', '18:00'], [23, 'end', '24:00']].forEach(([hr, anc, lbl]) => {
        const tx = anc === 'start' ? x : anc === 'end' ? x + w : x + hr * step + bw / 2;
        out.push(k.text(lbl, tx.toFixed(1), y + h + 24, {size: 13.5, weight: 700, fill: c.muted, anchor: anc, mono: true}));
      });
      return out.join('');
    }
    const days = view.series.days || [];
    if (!days.length) return '';
    // 30 / 90 / 全部周期超过 7 天时按 7 段聚合，避免 30–60 个周几标签叠成一团；看点换核时跟随 storySeries 切换口径
    const useSer = ser && ser.metric !== 'hours' && Array.isArray(ser.items) && ser.items.length > 0;
    const fmtVal = useSer ? ser.fmt : (v => k.one(v));
    const items = useSer
      ? ser.items.map(b => ({label: b.label, hours: Number(b.value || 0), isPartial: Boolean(b.isPartial)}))
      : (days.length > 7
        ? k.buckets(view, 7).map(b => ({label: b.label, hours: Number(b.value || 0), isPartial: Boolean(b.isPartial)}))
        : days.map((d, i) => ({label: d.weekday, hours: Number(d.hours || 0), isPartial: Boolean(view.partial && i === days.length - 1)})));
    const top = Math.max(...items.map(d => d.hours), 0.001);
    const cap = k.niceCeil(top, 1);
    let pk = 0;
    items.forEach((d, i) => { if (d.hours > items[pk].hours) pk = i; });
    const step = w / items.length;
    const bw = Math.min(54, step * 0.62);
    const lblSize = days.length > 7 ? 12.5 : 14.5;
    items.forEach((d, i) => {
      const bx = x + i * step + (step - bw) / 2;
      const hrs = d.hours;
      const isLastPartial = d.isPartial;
      if (hrs > 0) {
        const bh = Math.max(10, (hrs / cap) * (h - 26));
        const by = y + h - bh;
        if (isLastPartial) {
          // 今日未完结：空心轮廓 + 轻斜纹，明确区别于完整日实柱
          out.push(
            `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m01-hatch)" stroke="${c.ink}" stroke-width="2.4" stroke-dasharray="5 3"/>`,
          );
        } else {
          const fill = i === pk ? c.night : c.ink;
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${fill}"/>`);
        }
        if (i === pk || isLastPartial) {
          const valLbl = isLastPartial ? `${fmtVal(hrs)}*` : fmtVal(hrs);
          out.push(k.text(valLbl, (bx + bw / 2).toFixed(1), (by - 9).toFixed(1), {size: i === pk ? 16 : 14, weight: 800, fill: c.ink, anchor: 'middle', num: true}));
        }
      } else {
        out.push(`<circle cx="${(bx + bw / 2).toFixed(1)}" cy="${(y + h - 3).toFixed(1)}" r="2.2" fill="${c.muted}" fill-opacity="0.5"/>`);
      }
      const wkLbl = isLastPartial ? `${d.label}*` : d.label;
      out.push(k.text(wkLbl, (bx + bw / 2).toFixed(1), y + h + 24, {size: lblSize, weight: i === pk ? 800 : 700, fill: i === pk ? c.ink : c.muted, anchor: 'middle', width: Math.max(24, step - 6)}));
    });
    return out.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const tools = k.toolsLine(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 7);

    // 读取 v2.2 新看点（缺失或被 hidden 时优雅回退 v2.1）
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = !recs && k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;

    // 顶栏右侧主事件标（纪录 > 周对比 > 差一点破纪录）
    let eventBadge = '';
    let heroLead = '';
    if (recs) {
      eventBadge = recs.length > 1 ? `刷新 ${recs.length} 项纪录` : '刷新个人纪录';
      heroLead = formatRecord(recs[0], k, false) || k.headline(view);
    } else if (wowH) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      if (pctStr === '0%') {
        eventBadge = `与${prevLbl}持平`;
        heroLead = `与${prevLbl}基本持平（${prevLbl} ${k.one(wowH.last)} 小时）`;
      } else {
        const sign = ch > 0 ? '+' : '-';
        eventBadge = `较${prevLbl} ${sign}${pctStr}`;
        heroLead = `较${prevLbl}${ch > 0 ? '多跑' : '少跑'} ${pctStr}（${prevLbl} ${k.one(wowH.last)} 小时）`;
      }
    } else if (nearRecs) {
      eventBadge = '逼近个人纪录';
      heroLead = formatRecord(nearRecs[0], k, true) || k.headline(view);
    } else {
      heroLead = k.headline(view);
    }

    // 中部瑞士双栏索引（去重复三栏，仅留最核心的两个可核对维度）
    const pk = k.peakInfo(view);
    const leftBlock = isDaily
      ? {
          label: '最忙钟点',
          value: pk.spanLabel,
          sub: pk.hours > 0 ? `单小时累计 ${k.one(pk.hours)} 小时` : '当日平稳运行',
        }
      : {
          label: view.period === 'weekly_7d'
            ? (k.isMondayWeek(view) ? '本周最忙一天' : `近 ${m.days} 天最忙一天`)
            : '全期最忙一天',
          value: `${pk.label} ${k.one(pk.hours)} 小时`,
          sub: `${pk.sub}${view.partial ? ` · ${cutTxt || '今日未完结'}` : ''}`,
        };

    let rightBlock;
    if (topicsActive > 0) {
      rightBlock = {
        label: '活跃话题',
        value: `${k.comma(topicsActive)} 个`,
        sub: deleg
          ? `负责人派活占工时 ${k.pct(deleg.lead_share)}`
          : (m.done > 0 ? `累计做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`),
      };
    } else if (k.has(view, 'peak') && Number(m.peak || 0) >= 2) {
      rightBlock = {
        label: '最多同时运行',
        value: `${m.peak} 个 AI`,
        sub: m.peak_at ? `${m.peak_at} 首次达到` : (m.done > 0 ? `累计做完 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`),
      };
    } else if (m.done > 0) {
      rightBlock = {
        label: '累计完成',
        value: `${k.comma(m.done)} 轮`,
        sub: k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : `新开 ${k.comma(m.created)} 轮`,
      };
    } else {
      rightBlock = {
        label: '新开任务',
        value: `${k.comma(m.created)} 轮`,
        sub: `活跃 ${m.active_days} / ${m.days} 天`,
      };
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m01">`,
      `<defs>${k.grainDef('m01-grain', c.ink, 0.025)}${k.hatchDef('m01-hatch', c.ink, 0.28, 7)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m01-grain)"/>`,
    ];

    // 顶栏：周期块徽标 + 真名与几何私章（隐藏姓名时绝不印人名）
    const pill = k.badge(view.label, 40, 30, {h: 36, px: 14, size: 15, weight: 700, bg: c.band, fg: c.band_ink, maxW: 315, num: true});
    out.push(pill.svg);
    out.push(k.seal(view.owner, 524, 30, 36, c.ink));
    if (!hidden && view.owner.name) {
      out.push(k.text(view.owner.name, 514, 56, {size: 21, weight: 700, fill: c.ink, anchor: 'end', width: 152}));
    }
    out.push(`<rect x="40" y="82" width="520" height="3.5" fill="${c.ink}"/>`);

    // 主角数字区：有选定非工时看点时换核为当前看点主角，否则回落累计工时
    const kicker = hero
      ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label)
      : (view.fallback || (isDaily ? '这一天，AI 累计干活' : `近 ${m.days} 天，AI 累计干活`));
    const mainNum = hero ? hero.num : k.one(m.hours);
    const mainUnit = hero ? hero.unit : '小时';
    const leadText = hero ? (hero.sub || heroLead) : heroLead;
    const altFacts = hero ? k.facts(view, [hero.family, 'hours']) : [];
    const showLeft = hero && altFacts[0]
      ? {label: altFacts[0].label, value: altFacts[0].value, sub: altFacts[2] ? `${altFacts[2].label} ${altFacts[2].value}` : (cutTxt || k.smartDateRange(view.since, view.until))}
      : leftBlock;
    const showRight = hero && altFacts[1]
      ? {
          label: altFacts[1].label,
          value: altFacts[1].value,
          sub: hero.key === 'records' && hero.metricKey === 'hours'
            ? `活跃 ${k.comma(m.active_days)}/${k.comma(m.days)} 天 · 新开 ${k.comma(m.created)} 轮`
            : `累计 ${k.commaHours(m.hours)} 小时 · ${k.comma(m.active_days)}/${k.comma(m.days)} 天`,
        }
      : rightBlock;
    out.push(k.text(kicker, 40, 118, {size: 19, weight: 700, fill: c.muted, width: eventBadge ? 320 : 520}));
    if (eventBadge) {
      out.push(k.badge(eventBadge, 560, 96, {h: 30, px: 12, size: 13.5, weight: 800, bg: c.band, fg: c.band_ink, align: 'right', maxW: 190, num: true}).svg);
    }
    out.push(
      k.numUnit(mainNum, mainUnit, 36, 250, {
        size: 122, unitSize: 36, weight: 900, unitWeight: 700, fill: c.ink, width: 524, track: -4, dx: 11,
      }),
      k.lines(leadText, 40, 298, 34, {size: 26, weight: 800, fill: c.ink, width: 520, maxLines: 2}),
    );

    // 瑞士双栏索引带（干净竖线分割，字体放大清晰）
    out.push(
      `<rect x="40" y="366" width="520" height="2.5" fill="${c.ink}"/>`,
      `<line x1="308" y1="382" x2="308" y2="462" stroke="${c.ink}" stroke-opacity="0.35" stroke-width="1.5"/>`,
      k.text(showLeft.label, 40, 398, {size: 14.5, weight: 700, fill: c.muted, width: 252}),
      k.text(showLeft.value, 40, 434, {size: 28, weight: 800, fill: c.ink, width: 252, num: true}),
      k.text(showLeft.sub, 40, 460, {size: 14, weight: 600, fill: c.muted, width: 252}),
      k.text(showRight.label, 324, 398, {size: 14.5, weight: 700, fill: c.muted, width: 236}),
      k.text(showRight.value, 324, 434, {size: 28, weight: 800, fill: c.ink, width: 236, num: true}),
      k.text(showRight.sub, 324, 460, {size: 14, weight: 600, fill: c.muted, width: 236}),
      `<rect x="40" y="478" width="520" height="2.5" fill="${c.ink}"/>`,
    );

    // 同宽瑞士节奏图（周版峰柱顶标数、今日空心；长周期按周/分段聚合，看点换核时图题同步切口径）
    const dayCount = (view.series.days || []).length;
    const isSeg = !isDaily && dayCount > 7;
    const bktsPreview = isSeg ? k.buckets(view, 7) : [];
    const isWeeklySeg = isSeg && bktsPreview[0] && bktsPreview[0].kind === 'weekly';
    const chartTitle = ser && ser.metric !== 'hours'
      ? `${ser.title}（${ser.unitWord}）`
      : (isDaily
        ? '24 小时干活节奏'
        : (isWeeklySeg ? '按周累计工时（小时）' : (isSeg ? '分段累计工时（小时）' : `近 ${m.days} 天每日工时（小时）`)));
    out.push(k.text(chartTitle, 40, 512, {size: 16, weight: 800, fill: c.ink, width: 225}));
    if (isDaily && k.has(view, 'night_hours')) {
      const dayH = Math.max(0, Number(m.hours || 0) - Number(m.night_hours || 0));
      out.push(
        `<rect x="272" y="501" width="11" height="11" fill="${c.night}"/>`,
        k.text(`凌晨 ${k.one(m.night_hours)} 小时`, 289, 511, {size: 13.5, weight: 700, fill: c.muted, width: 126}),
        `<rect x="424" y="501" width="11" height="11" fill="${c.ink}"/>`,
        k.text(`日间 ${k.one(dayH)} 小时`, 441, 511, {size: 13.5, weight: 700, fill: c.muted, width: 120}),
      );
    } else if (!isDaily) {
      if (view.partial) {
        out.push(
          `<rect x="346" y="501" width="11" height="11" fill="${c.night}"/>`,
          k.text(isSeg ? '异色柱为峰 · 空心为末段未完结' : '异色柱为峰 · 空心为今日未完结', 560, 511, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 214}),
        );
      } else if (ser && ser.metric !== 'hours' && Array.isArray(ser.items) && ser.items.length) {
        const serPk = ser.items.reduce((best, cur) => (Number(cur.value || 0) > Number(best.value || 0) ? cur : best), ser.items[0]);
        out.push(k.text(`最高 ${serPk.label} ${ser.fmt(serPk.value)} ${ser.unitWord}`, 560, 511, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 280, num: true}));
      } else {
        out.push(k.text(`最忙 ${pk.label} ${k.one(pk.hours)} 小时`, 560, 511, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 280}));
      }
    } else if (pk.hours > 0) {
      out.push(k.text(`最忙 ${pk.spanLabel} ${k.one(pk.hours)} 小时`, 560, 511, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 280, num: true}));
    }
    out.push(drawChart(view, k, c, 40, 534, 520, 152, ser));

    // 底栏色带
    out.push(`<rect x="0" y="744" width="${W}" height="76" fill="${c.band}"/>`);
    const leftFoot = !hidden && view.owner.name ? `${view.owner.name} · Covey 个人战报` : 'Covey 个人战报';
    out.push(k.text(leftFoot, 40, 789, {size: 16, weight: 700, fill: c.band_ink, width: 255}));
    const fallbackDate = view.since === view.until
      ? String(view.until || view.date_key || '').replace(/-/g, '.')
      : `${String(view.since || '').replace(/-/g, '.')}–${k.shortDate(view.until)}`;
    const rightFoot = cutTxt || tools || fallbackDate;
    out.push(k.text(rightFoot, 560, 789, {size: 14.5, weight: 700, fill: c.band_ink, anchor: 'end', width: 265, mono: !cutTxt && Boolean(tools)}));
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m01', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
