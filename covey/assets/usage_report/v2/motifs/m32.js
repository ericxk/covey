// m32 装订孔单行的撕页台历：多层底纸口 + 顶部装订孔独占上行（cy=47）与正文下行（y=86）+ 撕口虚线 + 右下角半撕卷页，周报翻到最忙日，日报圈出峰时。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '经典朱红', backdrop: '#DDDAD0', shadow: '#B8B3A6', paper: '#FFFFFF', under: '#F4F1E8', curl: '#ECE8DC', ink: '#171717', muted: '#57544C', band: '#C5291D', band_ink: '#FFFFFF', rule: '#DDD9CE', grommet: '#7C1A12'},
    {name: '藏青金墨', backdrop: '#D3DBE3', shadow: '#AEBAC7', paper: '#FFFFFF', under: '#EFF3F8', curl: '#E3EAF2', ink: '#142033', muted: '#4A586B', band: '#173A70', band_ink: '#FFFFFF', rule: '#D3DCE8', grommet: '#0D2448'},
  ];

  const REC_NAME = {hours: '工时', created: '新开轮次', done: '完成轮次', topics: '活跃话题', peak: '同时峰值'};

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const px = 42, py = 28, pw = 516, ph = 752;
    const lx = 74, rx = 526, span = rx - lx;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);

    const focusIso = isDaily ? String(view.until || '2026-01-01') : String((m.best_day && m.best_day.date) || view.until || '2026-01-01');
    const [yr, mo, dy] = focusIso.split('-');
    const daysArr = view.series.days || [];
    const lastWk = daysArr.length ? daysArr[daysArr.length - 1].weekday : '';
    const monthLine = isDaily
      ? `${yr} 年 ${Number(mo)} 月${lastWk ? ` · ${lastWk}` : ''}`
      : `${yr} 年 · ${k.dateRange(view.since, view.until)}`;
    const bigGlyph = String(Number(dy));

    const hero = k.storyHero(view);
    const ser = k.storySeries(view, hero, 8);
    const items = ser.items;
    const fmtVal = ser.fmt;
    const unitWord = ser.unitWord;
    const maxV = Math.max(...items.filter(x => !x.isFuture).map(x => x.value), 0.001);
    const pk = items.reduce((best, cur, i) => (!cur.isFuture && cur.value > (items[best] && !items[best].isFuture ? items[best].value : -1) ? i : best), 0);
    const pkItem = items[pk] || {label: '', spanLabel: '00–03 点', value: 0};

    // v2.2 台历摘录
    const recs = k.has(view, 'records') && Array.isArray(m.records) && m.records.length ? m.records : null;
    const nearRecs = k.has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length ? m.near_records : null;
    const wow = k.has(view, 'wow') && m.wow && m.wow.hours && typeof m.wow.hours.change === 'number' ? m.wow : null;
    const del = k.has(view, 'delegation') && m.delegation && Number(m.delegation.dispatches || 0) > 0 ? m.delegation : null;
    const topics = k.has(view, 'topics_active') && Number(m.topics_active || 0) > 0 ? Math.round(Number(m.topics_active)) : null;

    let v22Tag = `折合 ${k.one(m.workdays)} 个工作日`;
    if (recs) {
      const rName = REC_NAME[recs[0].key] || '';
      v22Tag = recs.length > 1 ? `${rName}等 ${recs.length} 项破纪录` : `刷新${rName}纪录`;
    } else if (wow) {
      const prevLbl = k.prevPeriodLabel(view);
      const d = k.wowDelta(wow.hours.change);
      v22Tag = d === '持平' ? `与${prevLbl}持平` : `较${prevLbl} ${d}`;
    } else if (nearRecs) {
      v22Tag = `逼近${REC_NAME[nearRecs[0].key] || ''}纪录`;
    } else if (topics) {
      v22Tag = `本期活跃 ${k.comma(topics)} 个话题`;
    }

    // 撕页正面路径（右下角留 46px 半撕折角缺口，露出下层纸页）
    const curlS = 46;
    const frontPath = `M ${px} ${py} H ${px + pw} V ${py + ph - curlS} L ${px + pw - curlS} ${py + ph} H ${px} Z`;
    const tearY = py + 344;

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m32">`,
      `<defs>`,
      `<clipPath id="m32-front"><path d="${frontPath}"/></clipPath>`,
      k.grainDef('m32-grain', c.ink, 0.025),
      k.hatchDef('m32-hatch', c.ink, 0.44, 6),
      `</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 多层日历纸本厚底口（3 层错落纸口 + 投影）
      `<rect x="${px + 8}" y="${py + 18}" width="${pw}" height="${ph}" rx="3" fill="${c.shadow}" fill-opacity="0.5"/>`,
      `<rect x="${px + 2}" y="${py + 12}" width="${pw - 2}" height="${ph}" rx="2" fill="${c.curl}" stroke="${c.rule}" stroke-width="1"/>`,
      `<rect x="${px + 1}" y="${py + 6}" width="${pw - 1}" height="${ph}" rx="2" fill="${c.under}" stroke="${c.rule}" stroke-width="1"/>`,
      // 下层纸页在右下折角露出的底纹横线
      `<line x1="${px + pw - curlS + 8}" y1="${py + ph - 14}" x2="${px + pw - 8}" y2="${py + ph - 14}" stroke="${c.rule}" stroke-width="1.1"/>`,
      `<line x1="${px + pw - curlS + 16}" y1="${py + ph - 26}" x2="${px + pw - 8}" y2="${py + ph - 26}" stroke="${c.rule}" stroke-width="1.1"/>`,

      // 正面撕页本体（被右下折角自然裁切）
      `<g clip-path="url(#m32-front)">`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="${c.paper}"/>`,
      `<rect x="${px}" y="${py}" width="${pw}" height="${ph}" fill="url(#m32-grain)"/>`,
      // 顶部装订带：双圆装订孔独占上行（cy="47"），正文行严格置于下行（y="86"）
      `<rect x="${px}" y="${py}" width="${pw}" height="74" fill="${c.band}"/>`,
      `<circle cx="${px + 178}" cy="47" r="9.5" fill="${c.grommet}"/>`,
      `<circle cx="${px + 178}" cy="47" r="6.5" fill="${c.backdrop}"/>`,
      `<circle cx="${px + pw - 178}" cy="47" r="9.5" fill="${c.grommet}"/>`,
      `<circle cx="${px + pw - 178}" cy="47" r="6.5" fill="${c.backdrop}"/>`,
      `<line x1="${px + 12}" y1="${py + 35}" x2="${px + pw - 12}" y2="${py + 35}" stroke="${c.band_ink}" stroke-opacity="0.3" stroke-width="1.2" stroke-dasharray="4 4"/>`,
      k.text(
        isDaily
          ? 'COVEY 每日一页'
          : (view.period === 'weekly_7d'
            ? 'COVEY 每周一页'
            : (view.period === 'rolling_30d'
              ? 'COVEY 月度一页'
              : (view.period === 'rolling_90d' ? 'COVEY 季度一页' : 'COVEY 全程一页'))),
        lx, 86, {size: 14.5, weight: 700, fill: c.band_ink, width: 170},
      ),
      k.text(view.label, rx, 86, {size: 14.5, weight: 700, fill: c.band_ink, anchor: 'end', width: 255, num: true}),
    ];

    // 年月与人物行
    out.push(
      k.text(monthLine, lx, py + 114, {size: 18.5, weight: 700, fill: c.ink, width: 255}),
      k.seal(view.owner, rx - 34, py + 86, 34, c.band),
      !hidden ? k.text(view.owner.name, rx - 44, py + 111, {size: 20, weight: 700, fill: c.ink, anchor: 'end', width: 148}) : '',
      `<line x1="${lx}" y1="${py + 132}" x2="${rx}" y2="${py + 132}" stroke="${c.ink}" stroke-width="1.5"/>`,
    );

    // 左侧超大日期（1 天写“当日”，满 7 天且周一开局写“本周最忙日”，其余滚动窗口写“近 N 天最忙日”）+ 右侧整期累计与 v2.2 亮点
    const busyDayHead = m.days === 1
      ? (view.partial ? '当日*' : '当日')
      : (k.isMondayWeek(view) ? '本周最忙日' : `近 ${m.days} 天最忙日`);
    const bd = m.best_day || {weekday: '', hours: Number(m.hours || 0)};
    out.push(
      !isDaily
        ? k.text(`${busyDayHead} · ${Number(mo)} 月 ${Number(dy)} 日 ${bd.weekday || ''}`.trim(), lx, py + 154, {size: 14, weight: 800, fill: c.band, width: 215})
        : k.text(`${Number(mo)} 月 · 实测日历页`, lx, py + 154, {size: 14, weight: 700, fill: c.muted, width: 215}),
      k.text(bigGlyph, lx - 4, py + 282, {size: 98, weight: 900, fill: c.band, track: -4, num: true, width: 196}),
      !isDaily
        ? k.text(`当日 ${k.one(bd.hours)} 小时`, lx, py + 328, {size: 16, weight: 800, fill: c.ink, width: 205})
        : k.text(pkItem.value > 0 ? `最忙 ${pkItem.spanLabel} · ${k.one(pkItem.value)} 小时` : `累计 ${k.one(m.hours)} 小时`, lx, py + 328, {size: 14.5, weight: 700, fill: c.ink, width: 215}),
      k.text(hero ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label) : (isDaily ? '当日 AI 累计工时' : `近 ${m.days} 天累计工时`), rx, py + 178, {size: 14, weight: 700, fill: c.muted, anchor: 'end', width: 245}),
      k.numUnit(hero ? hero.num : k.one(m.hours), hero ? hero.unit : '小时', rx, py + 240, {
        size: 46, unitSize: 20, weight: 900, unitWeight: 700, fill: c.ink, anchor: 'end', width: 245, track: -1.5, dx: 7,
      }),
      k.text(hero ? (hero.sub || v22Tag) : v22Tag, rx, py + 282, {size: 16.5, weight: 800, fill: c.band, anchor: 'end', width: 245, num: true}),
      k.text(
        k.has(view, 'streak') ? `连跑第 ${m.streak} 天` : (isDaily ? `有活 ${k.activeHours(view)} 个钟点` : `活跃 ${m.active_days} / ${m.days} 天`),
        rx, py + 312, {size: 14, weight: 600, fill: c.muted, anchor: 'end', width: 245},
      ),
    );

    // 实体虚线撕口与两侧半圆缺口（取代旧版灰色内框）
    out.push(
      `<circle cx="${px}" cy="${tearY}" r="9" fill="${c.backdrop}"/>`,
      `<circle cx="${px + pw}" cy="${tearY}" r="9" fill="${c.backdrop}"/>`,
      `<line x1="${px + 16}" y1="${tearY}" x2="${px + pw - 16}" y2="${tearY}" stroke="${c.muted}" stroke-opacity="0.55" stroke-width="1.6" stroke-dasharray="6 5"/>`,
    );

    // 下半页：实绩摘录 + 带圈注刻度条（日报把峰时圈进当天刻度，多日跟随当前看点序列口径）
    const noteY = tearY + 34;
    out.push(
      k.text(hero ? (k.dedupCopy(view, [hero.family, 'hours']).title || k.headline(view)) : k.headline(view), lx, noteY + 8, {size: 21, weight: 800, fill: c.ink, family: k.SERIF, width: span}),
      k.lines(k.subline(view), lx, noteY + 38, 22, {size: 14.5, fill: c.muted, width: span, maxLines: 2}),
    );

    const chartTop = noteY + 88, baseY = noteY + 178, barMaxH = 62;
    const bKind = items[0] && items[0].kind;
    const chartTitle = ser.metric !== 'hours'
      ? `${ser.title}（${unitWord}）`
      : (isDaily
        ? '当天 0–24 点刻度（红圈标峰时）'
        : (bKind === 'weekly' ? '按周累计工时（小时）' : (bKind === 'segment' ? '分段累计工时（小时）' : `近 ${m.days} 天每日工时（小时）`)));
    out.push(
      k.text(chartTitle, lx, chartTop - 6, {size: 13, weight: 700, fill: c.muted, width: 270}),
      k.text(pkItem.value > 0 ? `最高 ${fmtVal(pkItem.value)} ${unitWord}` : '', rx, chartTop - 6, {size: 13, weight: 800, fill: c.band, anchor: 'end', width: 150}),
      `<line x1="${lx}" y1="${baseY}" x2="${rx}" y2="${baseY}" stroke="${c.ink}" stroke-width="1.3"/>`,
    );
    const step = span / Math.max(1, items.length);
    const bw = Math.min(38, step * 0.6);
    items.forEach((it, idx) => {
      const bx = lx + idx * step + (step - bw) / 2;
      const cx = bx + bw / 2;
      const hi = idx === pk && !it.isFuture && it.value > 0;
      if (it.isFuture) {
        out.push(`<rect x="${bx.toFixed(1)}" y="${baseY - 12}" width="${bw.toFixed(1)}" height="12" fill="url(#m32-hatch)" stroke="${c.muted}" stroke-width="1"/>`);
      } else if (it.value > 0) {
        const bh = Math.max(7, (it.value / maxV) * barMaxH);
        const by = baseY - bh;
        if (it.isPartial) {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="url(#m32-hatch)" stroke="${c.ink}" stroke-width="1.5" stroke-dasharray="3 2"/>`);
        } else {
          out.push(`<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${hi ? c.band : c.ink}" fill-opacity="${hi ? 1 : 0.78}"/>`);
        }
        out.push(k.text(fmtVal(it.value), cx.toFixed(1), (by - 6).toFixed(1), {size: 11.5, weight: 700, fill: hi ? c.band : c.muted, anchor: 'middle', mono: true}));
      }
      const tick = isDaily ? it.date : (it.isPartial ? `${it.label}*` : it.label);
      // 日报手画红椭圆把峰时直接圈进当天刻度
      if (isDaily && hi) {
        out.push(`<ellipse cx="${cx.toFixed(1)}" cy="${baseY + 15}" rx="${Math.max(22, step * 0.44).toFixed(1)}" ry="11" fill="none" stroke="${c.band}" stroke-width="1.8"/>`);
      }
      out.push(k.text(tick, cx.toFixed(1), baseY + 20, {size: isDaily ? 10.5 : (bKind === 'weekly' || bKind === 'segment' ? 12 : 13), weight: hi ? 800 : 600, fill: hi ? c.band : c.muted, anchor: 'middle', mono: isDaily || bKind === 'weekly' || bKind === 'segment', width: Math.max(24, step - 4)}));
    });

    // 日历双栏宜记（左：节奏/协同；右：完工收口 — 取代通用三栏）
    const almY = baseY + 46;
    const midX = lx + span / 2;
    const showDel = del && (!hero || hero.key !== 'delegation');
    const leftTitle = showDel ? '记 · 协同派活' : (topics ? '记 · 活跃广度' : (k.has(view, 'peak') ? '记 · 并行峰值' : (isDaily ? '记 · 活跃钟点' : '记 · 活跃出勤')));
    const leftVal = showDel
      ? `派活占工时 ${k.pct(del.lead_share)}（${k.comma(del.dispatches)} 次）`
      : (topics ? `推进 ${k.comma(topics)} 个活跃话题` : (k.has(view, 'peak') ? `同时最高 ${m.peak} 个 AI` : (isDaily ? `共 ${k.activeHours(view)} 个钟点有活` : `共 ${m.active_days} 天活跃`)));
    const rightTitle = m.done > 0 ? '核 · 完工收口' : '核 · 任务进展';
    const rightVal = m.done > 0
      ? `完成 ${k.comma(m.done)} 轮${k.has(view, 'pass_rate') && m.pass_rate != null ? ` · ${k.pct(m.pass_rate)}` : ''}`
      : (m.stopped > 0
        ? `新开 ${k.comma(m.created)} 轮 · 停住 ${k.comma(m.stopped)} 轮`
        : (view.partial ? `新开 ${k.comma(m.created)} 轮 · 推进中` : `新开 ${k.comma(m.created)} 轮 · 尚无完成轮次`));

    out.push(
      `<line x1="${lx}" y1="${almY}" x2="${rx}" y2="${almY}" stroke="${c.ink}" stroke-width="1.5"/>`,
      `<line x1="${midX}" y1="${almY + 8}" x2="${midX}" y2="${almY + 66}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(leftTitle, lx, almY + 26, {size: 13.5, weight: 800, fill: c.band, width: span / 2 - 12}),
      k.text(leftVal, lx, almY + 54, {size: 15.5, weight: 800, fill: c.ink, width: span / 2 - 12, num: true}),
      k.text(rightTitle, midX + 14, almY + 26, {size: 13.5, weight: 800, fill: c.muted, width: span / 2 - 14}),
      k.text(rightVal, midX + 14, almY + 54, {size: 15.5, weight: 800, fill: c.ink, width: span / 2 - 14, num: true}),
    );

    // 页脚严格避开右下 46px 卷角
    out.push(
      `<line x1="${lx}" y1="${py + ph - 58}" x2="${rx - 32}" y2="${py + ph - 58}" stroke="${c.rule}" stroke-width="1.2"/>`,
      k.text(k.toolsLine(view) || 'Covey 个人撕页台历', lx, py + ph - 26, {size: 13, weight: 700, fill: c.muted, width: 245}),
      k.text(cutTxt || String(view.date_key || '').replace(/-/g, '.'), rx - 46, py + ph - 26, {size: 13, weight: 700, fill: c.band, anchor: 'end', width: 155, mono: !cutTxt}),
      `</g>`,
      // 右下角半撕卷起折角（露出翻页背面与柔和投影）
      `<polygon points="${px + pw},${py + ph - curlS} ${px + pw - curlS},${py + ph - curlS + 6} ${px + pw - curlS},${py + ph}" fill="${c.curl}" stroke="${c.rule}" stroke-width="1.2"/>`,
      `<line x1="${px + pw}" y1="${py + ph - curlS}" x2="${px + pw - curlS}" y2="${py + ph}" stroke="${c.shadow}" stroke-opacity="0.45" stroke-width="1.4"/>`,
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m32', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
