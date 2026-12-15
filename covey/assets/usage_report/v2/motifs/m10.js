// m10 铁道窄横硬板双票：上下略错位双联硬板切符 + 真实检票钳孔 + 逐站工时与区间表（彻底去掉准点话术）。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '薄荷切符', backdrop: '#23313B', shadow: '#131C22', paper: '#DDF0E7', ticket2: '#EBF5EE', fare: '#F2FAF6', ink: '#16304B', muted: '#334E63', band: '#16304B', band_ink: '#DDF0E7', accent: '#B33522', rule: '#8CB3A4'},
    {name: '暖黄硬票', backdrop: '#282520', shadow: '#161411', paper: '#F4EBD0', ticket2: '#F8F2DF', fare: '#FBF7EA', ink: '#2B241B', muted: '#574C3E', band: '#2B241B', band_ink: '#F4EBD0', accent: '#AD3120', rule: '#C2B492'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const sp = k.activeSpan(view);
    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (cur.value > items[best].value ? i : best), 0);
    const pkItem = items[pk] || {label: '当日', spanLabel: '00–03 点', value: 0};
    const cutTxt = k.cutoffText(view);

    // v2.2 新看点（不停机连续运转 / 活跃话题 / 周对比 / 负责人派活，缺失退回 v2.1）
    const ns = k.has(view, 'nonstop') && m.nonstop && Number(m.nonstop.hours || 0) >= (isDaily ? 6 : 12) ? m.nonstop : null;
    const topicsActive = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : 0;
    const wowH = k.has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null ? m.wow.hours : null;
    const deleg = k.has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0 ? m.delegation : null;

    // 按日期与工时生成压印编号（绝不拼入 owner.seed）
    const dateCompact = String(view.date_key || '').replace(/-/g, '');
    const ticketNo = `NO. ${dateCompact.slice(-4)}-${k.pad2(Math.round(m.hours) % 100)}`;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m10">`,
      `<defs>`,
      `<pattern id="m10-weave" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)"><rect width="5" height="12" fill="${c.ink}" fill-opacity="0.04"/></pattern>`,
      k.grainDef('m10-grain', c.ink, 0.03),
      k.hatchDef('m10-hatch', c.ink, 0.44, 6),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
    ];

    // ======================== 上票：主硬板车票（略向左倾） ========================
    const t1x = 28, t1y = 32, t1w = 544, t1h = 312;
    const l1 = 30, r1 = t1w - 30, s1 = r1 - l1;
    const roundLabel = m.done > 0 ? `完成 ${k.comma(m.done)} 轮` : `新开 ${k.comma(m.created)} 轮`;
    const heroSubBase = hero ? (hero.sub || roundLabel) : '';
    const heroSub = hero && hero.since && !heroSubBase.includes(hero.since)
      ? `${heroSubBase} · ${hero.since}`
      : heroSubBase;
    const showNs = ns && (!hero || hero.key !== 'nonstop');
    const midRouteTxt = showNs
      ? (ns.ongoing ? `已连续运转 ${k.one(ns.hours)} 小时` : `连续不停机 ${k.one(ns.hours)} 小时`)
      : (m.done > 0 && k.has(view, 'pass_rate') && m.pass_rate != null ? `一次跑通率 ${k.pct(m.pass_rate)}` : `累计${roundLabel}`);
    const nsSpanTxt = showNs && typeof ns.from === 'string' && ns.from.trim()
      ? `${ns.from.trim()} → ${ns.ongoing ? '运转中' : (typeof ns.to === 'string' && ns.to.trim() ? ns.to.trim() : '结束')}`
      : '';
    const statusBadge = view.partial
      ? `${view.date_key} 运行中`
      : (cutTxt || `${view.date_key} 收版`);

    out.push(
      `<g transform="translate(${t1x},${t1y}) rotate(-0.8 ${t1w / 2} ${t1h / 2})">`,
      // 票身阴影与硬板纸本体（带右侧真实检票半圆穿孔）
      `<path d="M 10 14 H ${t1w - 2} Q ${t1w + 6} 14 ${t1w + 6} 22 V ${t1h / 2 - 14} A 14 14 0 0 0 ${t1w + 6} ${t1h / 2 + 14} V ${t1h} Q ${t1w + 6} ${t1h + 8} ${t1w - 2} ${t1h + 8} H 10 Q 4 ${t1h + 8} 4 ${t1h} V 22 Q 4 14 10 14 Z" fill="${c.shadow}" fill-opacity="0.56"/>`,
      `<path d="M 6 0 H ${t1w - 6} Q ${t1w} 0 ${t1w} 6 V ${t1h / 2 - 14} A 14 14 0 0 0 ${t1w} ${t1h / 2 + 14} V ${t1h - 6} Q ${t1w} ${t1h} ${t1w - 6} ${t1h} H 6 Q 0 ${t1h} 0 ${t1h - 6} V 6 Q 0 0 6 0 Z" fill="${c.paper}"/>`,
      `<rect x="0" y="0" width="${t1w}" height="${t1h}" rx="6" fill="url(#m10-weave)"/>`,
      `<rect x="0" y="0" width="${t1w}" height="${t1h}" rx="6" fill="url(#m10-grain)"/>`,
      `<rect x="12" y="12" width="${t1w - 24}" height="${t1h - 24}" rx="3" fill="none" stroke="${c.ink}" stroke-width="1.6"/>`,
      // 右侧穿孔补画背景遮盖，保证穿孔真透底
      `<circle cx="${t1w}" cy="${t1h / 2}" r="14" fill="${c.backdrop}"/>`,

      // 主票顶栏
      k.text(isDaily ? 'COVEY 铁道日行切符' : 'COVEY 铁道周行切符', l1, 44, {size: 19, weight: 800, fill: c.ink, track: 1}),
      k.text(ticketNo, r1 - 8, 44, {size: 14, weight: 800, fill: c.accent, anchor: 'end', mono: true}),
      `<line x1="${l1}" y1="58" x2="${r1}" y2="58" stroke="${c.ink}" stroke-width="2.2"/>`,

      // 起止站点（彻底去除准点话术；有连续运转时下方附起止时刻或运转中）
      k.text(sp.from, l1, 108, {size: 34, weight: 900, fill: c.ink, mono: true}),
      k.text(sp.fromSub, l1, 130, {size: 13.5, weight: 700, fill: c.muted}),
      k.text(midRouteTxt, t1w / 2, 92, {size: 13.5, weight: 800, fill: c.accent, anchor: 'middle', width: 175}),
      `<line x1="186" y1="108" x2="346" y2="108" stroke="${c.accent}" stroke-width="3"/>`,
      `<polygon points="356,108 342,101 342,115" fill="${c.accent}"/>`,
      nsSpanTxt ? k.text(nsSpanTxt, t1w / 2, 129, {size: 11.5, weight: 700, fill: c.muted, anchor: 'middle', width: 175, mono: true}) : '',
      k.text(sp.to, r1 - 8, 108, {size: 34, weight: 900, fill: c.ink, anchor: 'end', mono: true}),
      k.text(sp.toSub, r1 - 8, 130, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end'}),

      // 中央硬票运程框（看点换核态将副注排在下方通栏防 30 天环比/纪录长文截断，纯工时态保留原两栏布局）
      ...(hero ? [
        `<rect x="${l1}" y="144" width="${s1 - 12}" height="92" fill="${c.fare}" stroke="${c.ink}" stroke-width="1.8"/>`,
        k.numUnit(hero.num, hero.unit, l1 + 16, 193, {
          size: 46, unitSize: 18, weight: 900, unitWeight: 700, fill: c.ink, width: 228, track: -1.5, dx: 6,
        }),
        k.text(hero.label, r1 - 24, 188, {
          size: 19, weight: 800, fill: c.accent, anchor: 'end', width: 204, num: true,
        }),
        `<line x1="${l1 + 14}" y1="205" x2="${r1 - 24}" y2="205" stroke="${c.rule}" stroke-opacity="0.55" stroke-width="1"/>`,
        k.text(heroSub, l1 + 16, 225, {
          size: 13.5, weight: 700, fill: c.muted, width: s1 - 44, num: true,
        }),
      ] : [
        `<rect x="${l1}" y="146" width="${s1 - 12}" height="86" fill="${c.fare}" stroke="${c.ink}" stroke-width="1.8"/>`,
        k.numUnit(k.one(m.hours), '小时', l1 + 16, 208, {
          size: 54, unitSize: 20, weight: 900, unitWeight: 700, fill: c.ink, width: 225, track: -2, dx: 7,
        }),
        k.text(roundLabel, r1 - 24, 184, {size: 20, weight: 800, fill: c.accent, anchor: 'end', width: 210, num: true}),
        k.text(`折合 ${k.one(m.workdays)} 个工作日`, r1 - 24, 212, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 210}),
      ]),

      // 主票底部乘车人、日期与核验印（实时态不与右上“截至 HH:MM”重复）
      k.seal(view.owner, l1, 248, 34, c.ink),
      k.text(!hidden && view.owner.name ? `乘车人 · ${view.owner.name}` : '匿名硬板票', l1 + 44, 272, {size: 18, weight: 800, fill: c.ink, width: 215}),
      k.badge(statusBadge, r1 - 12, 250, {h: 28, px: 12, size: 13, weight: 800, fg: c.accent, stroke: c.accent, strokeWidth: 1.8, align: 'right', maxW: 195}).svg,
      `</g>`,
    );

    // ======================== 下票：副票站序工时表（略向右倾） ========================
    const t2x = 30, t2y = 368, t2w = 540, t2h = 420;
    const l2 = 44, r2 = t2w - 28;
    const rowH = items.length >= 8 ? 35 : 40;
    const listTop = 94;
    const peakPunchY = listTop + pk * rowH - 5;

    out.push(
      `<g transform="translate(${t2x},${t2y}) rotate(0.7 ${t2w / 2} ${t2h / 2})">`,
      `<rect x="6" y="10" width="${t2w}" height="${t2h}" rx="6" fill="${c.shadow}" fill-opacity="0.54"/>`,
      `<rect x="0" y="0" width="${t2w}" height="${t2h}" rx="6" fill="${c.ticket2}"/>`,
      `<rect x="0" y="0" width="${t2w}" height="${t2h}" rx="6" fill="url(#m10-weave)"/>`,
      `<rect x="0" y="0" width="${t2w}" height="${t2h}" rx="6" fill="url(#m10-grain)"/>`,
      `<rect x="12" y="12" width="${t2w - 24}" height="${t2h - 24}" rx="3" fill="none" stroke="${c.ink}" stroke-width="1.5"/>`,
      // 真实钳孔：正好落在最忙站旁边的左票缘（绝不挡字，透出深色底）
      `<circle cx="0" cy="${peakPunchY.toFixed(1)}" r="10.5" fill="${c.backdrop}"/>`,
      `<circle cx="0" cy="${peakPunchY.toFixed(1)}" r="10.5" fill="none" stroke="${c.accent}" stroke-width="1.4" stroke-opacity="0.55"/>`,

      // 副票头
      k.text(
        ser.metric !== 'hours'
          ? `副票 · ${ser.title}`
          : (isDaily ? '副票 · 0–24 点沿途 8 站工时' : (items[0] && items[0].kind === 'weekly' ? `副票 · 近 ${m.days} 天按周工时` : (items[0] && items[0].kind === 'segment' ? `副票 · 近 ${m.days} 天分段工时` : `副票 · 近 ${m.days} 天逐站工时`))),
        l2, 44, {size: 16.5, weight: 800, fill: c.ink, width: 280},
      ),
      k.text(
        isDaily ? `最忙站 ${pkItem.spanLabel}` : (items[0] && items[0].kind === 'weekly' ? `最忙周 ${pkItem.spanLabel}` : (items[0] && items[0].kind === 'segment' ? `最忙段 ${pkItem.spanLabel}` : `最忙站 ${pkItem.label}`)),
        r2, 44, {size: 14, weight: 800, fill: c.accent, anchor: 'end', width: 185},
      ),
      `<line x1="${l2}" y1="58" x2="${r2}" y2="58" stroke="${c.ink}" stroke-width="2"/>`,
      // 垂直铁道主干线
      `<line x1="${l2 + 10}" y1="${listTop - 6}" x2="${l2 + 10}" y2="${listTop + (items.length - 1) * rowH - 6}" stroke="${c.ink}" stroke-width="2.2"/>`,
    );

    const barX = l2 + 162, barMaxW = 194;
    items.forEach((it, idx) => {
      const ry = listTop + idx * rowH;
      const hi = idx === pk && it.value > 0;
      const nearPeak = Math.abs(idx - pk) === 1;
      if (hi) {
        out.push(`<rect x="${l2 + 24}" y="${ry - 21}" width="${r2 - l2 - 20}" height="${rowH - 4}" rx="3" fill="${c.accent}" fill-opacity="0.11"/>`);
      }
      // 站台节点圆（最忙站红色双圈，未完结空心圈，未到灰圈）
      if (hi) {
        out.push(
          `<circle cx="${l2 + 10}" cy="${ry - 5}" r="7" fill="${c.accent}"/>`,
          `<circle cx="${l2 + 10}" cy="${ry - 5}" r="3" fill="${c.ticket2}"/>`,
        );
      } else if (it.isPartial || it.isFuture) {
        out.push(`<circle cx="${l2 + 10}" cy="${ry - 5}" r="5" fill="${c.ticket2}" stroke="${c.ink}" stroke-width="1.8"/>`);
      } else {
        out.push(`<circle cx="${l2 + 10}" cy="${ry - 5}" r="${nearPeak ? 5 : 4}" fill="${c.ink}"/>`);
      }

      const isSeg = !isDaily && (it.kind === 'weekly' || it.kind === 'segment');
      const stLabel = isDaily || isSeg
        ? `${it.spanLabel}${it.isPartial ? '*' : ''}`
        : `${it.isPartial ? `${it.label}*` : it.label}  ${it.date}`;
      out.push(k.text(stLabel, l2 + 30, ry, {size: 15, weight: hi ? 800 : (nearPeak ? 700 : 600), fill: hi ? c.accent : c.ink, width: 126, mono: isDaily || isSeg}));

      // 站间工时条
      if (it.isFuture) {
        out.push(`<rect x="${barX}" y="${ry - 10}" width="44" height="10" fill="url(#m10-hatch)" stroke="${c.ink}" stroke-opacity="0.4" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bw = Math.max(6, (it.value / maxV) * barMaxW);
        if (it.isPartial) {
          out.push(`<rect x="${barX}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="url(#m10-hatch)" stroke="${c.ink}" stroke-width="1.4"/>`);
        } else {
          out.push(`<rect x="${barX}" y="${ry - 10}" width="${bw.toFixed(1)}" height="10" fill="${hi ? c.accent : c.ink}" fill-opacity="${hi ? 1 : 0.7}"/>`);
        }
      }

      const valTxt = it.isFuture ? '未到' : (it.isPartial ? `${fmtVal(it.value)} ${unitWord}*` : `${fmtVal(it.value)} ${unitWord}`);
      out.push(k.text(valTxt, r2, ry, {size: 15.5, weight: hi ? 800 : 700, fill: it.isFuture ? c.muted : (hi ? c.accent : c.ink), anchor: 'end', width: 100, num: true}));
    });

    // 副票底部注记（接入 v2.2 活跃话题 / 周对比 / 负责人派活）
    const footY = t2h - 26;
    let railNote = '';
    if (topicsActive > 0) {
      railNote = `途经 ${k.comma(topicsActive)} 个活跃话题 · ${k.headline(view)}`;
    } else if (wowH) {
      const prevLbl = k.prevPeriodLabel(view);
      const ch = Number(wowH.change);
      const pctStr = k.pct(Math.abs(ch));
      railNote = pctStr === '0%'
        ? `与${prevLbl}持平 · ${k.headline(view)}`
        : `较${prevLbl}${ch > 0 ? '多' : '少'}跑 ${pctStr} · ${k.headline(view)}`;
    } else if (deleg) {
      railNote = `负责人派活占工时 ${k.pct(deleg.lead_share)} · 共派 ${k.comma(deleg.dispatches)} 次`;
    } else {
      railNote = k.toolsLine(view) ? `主力引擎：${k.toolsLine(view)}` : k.headline(view);
    }
    out.push(
      `<line x1="${l2}" y1="${footY - 24}" x2="${r2}" y2="${footY - 24}" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(railNote, l2, footY, {size: 13.5, weight: 700, fill: c.muted, width: 340}),
      k.text(isDaily ? 'COVEY RAIL · 24 H' : `COVEY RAIL · ${m.days} D`, r2, footY, {size: 12.5, weight: 700, fill: c.ink, anchor: 'end', width: 132, mono: true}),
      `</g></svg>`,
    );
    return out.join('');
  }

  root.CoveyReport.register('m10', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
