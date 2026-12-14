// m18 瓦楞箱快递面单：暖棕瓦楞纸箱 + 封箱带 + 微倾厚实快递面单、分拣栏每日完成数、双圈红章与存根条码。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '瓦楞明黄', box: '#C59E70', flute: '#B3895B', tape: '#D9BC8F', shadow: '#8C6A42', paper: '#FBF9F2', ink: '#1B1A17', muted: '#57524A', band: '#1B1A17', band_ink: '#FBF9F2', tagBg: '#F0C53A', tagInk: '#1B1A17', accent: '#C63826', accentInk: '#FFFFFF', rule: '#1B1A17', subRule: '#CFC9BC'},
    {name: '牛皮橘黑', box: '#A98562', flute: '#967250', tape: '#C7A681', shadow: '#725539', paper: '#FAF8F3', ink: '#17231E', muted: '#4B5852', band: '#19352B', band_ink: '#FAF8F3', tagBg: '#E78B36', tagInk: '#17231E', accent: '#B83422', accentInk: '#FFFFFF', rule: '#17231E', subRule: '#C8CFC9'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const dateRange = isDaily
      ? String(view.until || '').replace(/-/g, '.')
      : `${String(view.since || '').replace(/-/g, '.')} – ${k.shortDate(view.until)}`;

    const lx = 38, rx = 478, span = rx - lx;
    const cw = 516, ch = 720, tearY = 548;

    // 看点换核：当 view.story 选定非工时看点（尤其 agree/reply）时以该看点为主数，否则保留完成轮次
    const hero = k.storyHero(view);
    const showRounds = m.done > 0;
    const mainNum = hero ? hero.num : (showRounds ? k.comma(m.done) : k.one(m.hours));
    const mainUnit = hero ? hero.unit : (showRounds ? '轮' : '小时');
    const mainLabel = hero
      ? (hero.since ? `${hero.label} · ${hero.since}` : hero.label)
      : (isDaily
        ? (showRounds ? '当日已完成' : '当日累计干活')
        : (showRounds ? `近 ${m.days} 天已完成` : `近 ${m.days} 天累计干活`));

    const hasReply = Boolean(m.reply && Number(m.reply.median_s || 0) > 0 && k.has(view, 'reply'));
    const hasAgree = Boolean(m.agree && Number(m.agree.counted || 0) >= 10 && k.has(view, 'agree'));

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m18">`,
      `<defs>`,
      `<pattern id="m18-flute" width="12" height="12" patternUnits="userSpaceOnUse">`
        + `<rect width="5" height="12" fill="${c.flute}" fill-opacity="0.32"/>`
        + `<line x1="9" y1="0" x2="9" y2="12" stroke="#FFFFFF" stroke-opacity="0.08" stroke-width="1"/>`
        + `</pattern>`,
      k.grainDef('m18-grain', c.ink, 0.03),
      k.hatchDef('m18-hatch', c.ink, 0.36, 6),
      `</defs>`,
      // 暖棕瓦楞纸箱背景 + 中央半透明牛皮封箱胶带
      `<rect width="${W}" height="${H}" fill="${c.box}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m18-flute)"/>`,
      `<rect x="260" y="0" width="80" height="${H}" fill="${c.tape}" fill-opacity="0.36"/>`,
      `<line x1="260" y1="0" x2="260" y2="${H}" stroke="#FFFFFF" stroke-opacity="0.22" stroke-width="1"/>`,
      `<line x1="340" y1="0" x2="340" y2="${H}" stroke="${c.shadow}" stroke-opacity="0.25" stroke-width="1"/>`,
    ];

    // 微倾快递面单本体（对标 05_objects.png 左图）
    out.push(`<g transform="translate(42,50) rotate(-1.2 258 360)">`);
    // 票面硬投影与白纸
    out.push(
      `<path d="M 8 16 Q 8 8 16 8 H 508 Q 516 8 516 16 V ${tearY - 12} A 12 12 0 0 0 516 ${tearY + 12} V ${ch - 8} Q 516 ${ch} 508 ${ch} H 16 Q 8 ${ch} 8 ${ch - 8} V ${tearY + 12} A 12 12 0 0 0 8 ${tearY - 12} Z" fill="${c.shadow}" fill-opacity="0.45"/>`,
      `<path d="M 0 8 Q 0 0 8 0 H ${cw - 8} Q ${cw} 0 ${cw} 8 V ${tearY - 12} A 12 12 0 0 0 ${cw} ${tearY + 12} V ${ch - 8} Q ${cw} ${ch} ${cw - 8} ${ch} H 8 Q 0 ${ch} 0 ${ch - 8} V ${tearY + 12} A 12 12 0 0 0 0 ${tearY - 12} Z" fill="${c.paper}"/>`,
      `<path d="M 0 8 Q 0 0 8 0 H ${cw - 8} Q ${cw} 0 ${cw} 8 V ${ch - 8} Q ${cw} ${ch} ${cw - 8} ${ch} H 8 Q 0 ${ch} 0 ${ch - 8} Z" fill="url(#m18-grain)"/>`,
    );

    // 顶栏黑黄速递头
    out.push(
      `<path d="M 0 8 Q 0 0 8 0 H 302 V 66 H 0 Z" fill="${c.band}"/>`,
      `<path d="M 302 0 H ${cw - 8} Q ${cw} 0 ${cw} 8 V 66 H 302 Z" fill="${c.tagBg}"/>`,
      k.text('Covey 速递', 24, 45, {size: 28, weight: 900, fill: c.band_ink, track: 0.5}),
      // 速递斜杠标
      `<polygon points="196,46 204,22 211,22 203,46" fill="${c.band_ink}"/>`,
      `<polygon points="212,46 220,22 227,22 219,46" fill="${c.band_ink}"/>`,
      `<polygon points="228,46 236,22 243,22 235,46" fill="${c.band_ink}"/>`,
      `<polygon points="244,46 252,22 259,22 251,46" fill="${c.band_ink}"/>`,
      k.text(isDaily ? 'DAY  /  24H' : `WEEK  /  ${m.days}D`, 409, 44, {size: 22, weight: 800, fill: c.tagInk, anchor: 'middle', mono: true}),
    );

    // 日期与截止时间行
    out.push(
      k.text(dateRange, lx, 104, {size: 18, weight: 700, fill: c.ink, mono: true, width: 280}),
      k.text(cutTxt || (view.partial ? `截至 ${view.cutoff}` : '全期收版'), rx, 104, {size: 17, weight: 700, fill: c.muted, anchor: 'end', width: 155}),
      `<line x1="${lx}" y1="120" x2="${rx}" y2="120" stroke="${c.rule}" stroke-width="2"/>`,
    );

    // 超大主数（tspan 同基线紧排）+ 避字双圈红色圆章
    out.push(
      k.text(mainLabel, lx, 162, {size: 20, weight: 700, fill: c.muted, width: 220}),
      !hidden ? k.text(`收件：${view.owner.name}`, 310, 162, {size: 16, weight: 700, fill: c.muted, anchor: 'end', width: 145}) : '',
      k.numUnit(mainNum, mainUnit, lx - 2, 266, {
        size: 92, unitSize: 34, weight: 900, unitWeight: 800, fill: c.ink, width: 325, track: -3, dx: 10,
      }),
      // 双圈红章（严格置于右侧空白处，绝不压数字）
      `<g transform="translate(422,192) rotate(11)" opacity="0.9">`,
      `<circle cx="0" cy="0" r="52" fill="none" stroke="${c.accent}" stroke-width="2.6"/>`,
      `<circle cx="0" cy="0" r="45" fill="none" stroke="${c.accent}" stroke-width="1.1"/>`,
      `<line x1="-42" y1="-15" x2="42" y2="-15" stroke="${c.accent}" stroke-width="1.2"/>`,
      `<line x1="-42" y1="15" x2="42" y2="15" stroke="${c.accent}" stroke-width="1.2"/>`,
      k.text(isDaily ? '日结单' : '周结单', 0, -23, {size: 13.5, weight: 700, fill: c.accent, anchor: 'middle'}),
      k.text(k.shortDate(view.until), 0, 7, {size: 19, weight: 800, fill: c.accent, anchor: 'middle', mono: true}),
      k.text('COVEY', 0, 32, {size: 12, weight: 700, fill: c.accent, anchor: 'middle', mono: true}),
      `</g>`,
    );

    // 粗黑框双格核对栏：agree/reply 看点时直显问题卡签收核对，其余保留已结束 | 停住
    const rowY = 296, rowH = 62;
    const isAgreeHero = Boolean(hero && hero.key === 'agree' && m.agree && Number(m.agree.counted || 0) > 0 && k.has(view, 'agree'));
    const isReplyHero = Boolean(hero && hero.key === 'reply' && m.reply && Number(m.reply.count || 0) > 0 && k.has(view, 'reply'));
    const cell1K = isAgreeHero ? '计入问题卡' : (isReplyHero ? '亲自签收' : '已结束');
    const cell1V = isAgreeHero ? `${k.comma(m.agree.counted)} 题` : (isReplyHero ? `${k.comma(m.reply.count)} 题` : `${k.comma(m.settled)} 轮`);
    const cell2K = isAgreeHero ? '选了推荐' : (isReplyHero ? '中位耗时' : '停住');
    const cell2V = isAgreeHero ? `${k.comma(m.agree.picked)} 题` : (isReplyHero ? k.fmtDuration(m.reply.median_s) : `${k.comma(m.stopped)} 轮`);
    const cell2Hi = isAgreeHero || isReplyHero || m.stopped > 0;
    out.push(
      `<line x1="${lx}" y1="${rowY}" x2="${rx}" y2="${rowY}" stroke="${c.rule}" stroke-width="2.6"/>`,
      `<line x1="${lx}" y1="${rowY + rowH}" x2="${rx}" y2="${rowY + rowH}" stroke="${c.rule}" stroke-width="2.2"/>`,
      `<line x1="274" y1="${rowY}" x2="274" y2="${rowY + rowH}" stroke="${c.rule}" stroke-width="1.8"/>`,
      k.text(cell1K, lx, rowY + 40, {size: 17, weight: 700, fill: c.muted}),
      k.text(cell1V, 254, rowY + 42, {size: 24, weight: 800, fill: c.ink, anchor: 'end', width: 148, num: true}),
      k.text(cell2K, 292, rowY + 40, {size: 17, weight: 700, fill: c.muted}),
      k.text(cell2V, rx, rowY + 42, {size: 24, weight: 800, fill: cell2Hi ? c.accent : c.ink, anchor: 'end', width: 125, num: true}),
    );

    // 中间分拣栏：周报列每日完成轮次（最高日红底白字）；日报不瞎推每小时完成数，展示签收核对或 v2.2 拍板速度
    const sortY = 398;
    if (!isDaily) {
      const rawDays = view.series.days || [];
      const slots = k.buckets(view, 7);
      const bKind = slots[0] && slots[0].kind;
      const isChunked = bKind === 'weekly' || bKind === 'segment';
      const maxDone = Math.max(...slots.map(d => d.done), 0);
      let pkIdx = 0;
      slots.forEach((d, i) => { if (d.done > (slots[pkIdx] ? slots[pkIdx].done : -1)) pkIdx = i; });
      const lastDay = rawDays[rawDays.length - 1];
      const partialNote = view.partial && lastDay ? `${lastDay.weekday}只算到 ${view.cutoff}` : `累计 ${k.one(m.hours)} 小时`;
      const sortHead = bKind === 'weekly' ? '每周完成轮次' : (isChunked ? '各段完成轮次' : '每天完成轮次');
      out.push(
        k.text(sortHead, lx, sortY, {size: 18, weight: 800, fill: c.ink, width: 210}),
        k.text(partialNote, rx, sortY, {size: 14.5, weight: 600, fill: c.muted, anchor: 'end', width: 210}),
      );
      const colW = span / Math.max(1, slots.length);
      slots.forEach((d, idx) => {
        const cx = lx + (idx + 0.5) * colW;
        const hi = idx === pkIdx && maxDone > 0;
        const isLastPartial = d.isPartial;
        out.push(k.text(isLastPartial ? `${d.label}*` : d.label, cx.toFixed(1), sortY + 44, {size: isChunked ? 13 : 16, weight: hi ? 800 : 600, fill: hi ? c.accent : c.muted, anchor: 'middle', width: Math.max(24, colW - 6)}));
        if (hi) {
          out.push(`<rect x="${(cx - Math.min(28, colW * 0.44)).toFixed(1)}" y="${sortY + 60}" width="${(Math.min(56, colW * 0.88)).toFixed(1)}" height="38" rx="3" fill="${c.accent}"/>`);
        } else if (isLastPartial) {
          out.push(`<rect x="${(cx - Math.min(26, colW * 0.42)).toFixed(1)}" y="${sortY + 62}" width="${(Math.min(52, colW * 0.84)).toFixed(1)}" height="34" rx="3" fill="url(#m18-hatch)" stroke="${c.subRule}" stroke-width="1"/>`);
        }
        out.push(k.text(k.comma(d.done || 0), cx.toFixed(1), sortY + 88, {size: 22, weight: 800, fill: hi ? c.accentInk : c.ink, anchor: 'middle', width: Math.max(24, colW - 8), num: true}));
      });
    } else if (hasReply) {
      // 日报 + v2.2 快递签收时效（问题卡拍板速度）
      const qCount = k.has(view, 'answered_by') && m.answered_by && Number(m.answered_by.owner || 0) > 0
        ? m.answered_by.owner
        : (m.reply && Number(m.reply.count || 0) > 0 ? m.reply.count : m.questions);
      out.push(
        k.text('快递签收时效', lx, sortY, {size: 18, weight: 800, fill: c.ink, width: 210}),
        k.text(hasAgree ? `推荐一致 ${k.pct(m.agree.picked / m.agree.counted)}` : `本人签收 ${qCount} 件`, rx, sortY, {size: 14.5, weight: 700, fill: c.accent, anchor: 'end', width: 210}),
      );
      const boxes = [
        {k: '中位签收', v: k.fmtDuration(m.reply.median_s), hi: true},
        {k: '最快签收', v: m.reply.fastest_s ? k.fmtDuration(m.reply.fastest_s) : '—', hi: false},
        {k: '全天工时', v: `${k.one(m.hours)} 小时`, hi: false},
      ];
      const cw3 = span / 3;
      boxes.forEach((b, idx) => {
        const bx = lx + idx * cw3;
        out.push(
          k.text(b.k, bx, sortY + 46, {size: 15, weight: 600, fill: c.muted, width: cw3 - 8}),
          k.text(b.v, bx, sortY + 86, {size: 26, weight: 800, fill: b.hi ? c.accent : c.ink, width: cw3 - 8, num: true}),
        );
      });
    } else {
      // 日报 v2.1：真实全天核对，绝不推算每小时完成数
      const askTxt = view.no_interrupt ? '0 件（免签）' : `${m.questions} 件`;
      out.push(
        k.text('当日收派核对', lx, sortY, {size: 18, weight: 800, fill: c.ink, width: 210}),
        k.text(`折合 ${k.one(m.workdays)} 个工作日`, rx, sortY, {size: 14.5, weight: 600, fill: c.muted, anchor: 'end', width: 210}),
      );
      const boxes = [
        {k: '新开轮次', v: `${k.comma(m.created)} 轮`, hi: false},
        {k: '累计工时', v: `${k.one(m.hours)} 小时`, hi: true},
        {k: '问题卡签收', v: askTxt, hi: false},
      ];
      const cw3 = span / 3;
      boxes.forEach((b, idx) => {
        const bx = lx + idx * cw3;
        out.push(
          k.text(b.k, bx, sortY + 46, {size: 15, weight: 600, fill: c.muted, width: cw3 - 8}),
          k.text(b.v, bx, sortY + 86, {size: 25, weight: 800, fill: b.hi ? c.accent : c.ink, width: cw3 - 8, num: true}),
        );
      });
    }

    // 撕线（穿接两侧真实半圆缺口）
    out.push(`<line x1="16" y1="${tearY}" x2="${cw - 16}" y2="${tearY}" stroke="${c.subRule}" stroke-width="2" stroke-dasharray="8 6"/>`);

    // 票尾存根区：左侧完成占比 + 右侧装饰条码
    const hasPass = k.has(view, 'pass_rate') && m.pass_rate != null;
    const stubLeftTop = hasPass ? '完成占比' : '累计 AI 工时';
    const stubLeftVal = hasPass ? k.pct(m.pass_rate) : `${k.one(m.hours)} 小时`;
    const stubLeftSub = hasPass ? '按已结束的轮次计算' : `折合 ${k.one(m.workdays)} 个工作日`;
    out.push(
      k.text(stubLeftTop, lx, tearY + 42, {size: 17, weight: 700, fill: c.ink}),
      k.text(stubLeftVal, lx - 2, tearY + 104, {size: hasPass ? 52 : 38, weight: 900, fill: c.ink, width: 205, track: -2, num: true}),
      k.text(stubLeftSub, lx, tearY + 134, {size: 14, fill: c.muted, width: 210}),
    );

    const sinceCompact = k.shortDate(view.since).replace('.', '');
    const untilCompact = k.shortDate(view.until).replace('.', '');
    const codeTxt = `CV  ${sinceCompact}  ${untilCompact}  ${m.done}`;
    out.push(
      k.barcode(`M18-${sinceCompact}-${untilCompact}-${m.done}-${Math.round(m.hours)}`, 264, tearY + 32, 214, 78, c.ink),
      k.text(codeTxt, 371, tearY + 134, {size: 14, weight: 700, fill: c.ink, anchor: 'middle', width: 220, mono: true}),
    );

    out.push('</g></svg>');
    return out.join('');
  }

  root.CoveyReport.register('m18', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
