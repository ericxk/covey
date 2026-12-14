// m38 万轮纪念页：酒红/墨青档案账页，以一道烫金横压带铭刻刚跨过的整数关口（如第 10,000 轮）及下一关进度。
(function (root) {
  'use strict';
  const PALETTES = [
    {
      name: '酒红档案',
      paper: '#F5EFE8',
      ink: '#3E1924',
      muted: '#6B434E',
      accent: '#8F2723',
      band: '#4B1E2B',
      band_ink: '#F9E2B0',
      gold: '#F9E2B0',
      rule: '#CDBBBF',
      track: '#E4D8D5',
    },
    {
      name: '墨青馆藏',
      paper: '#F4F3EC',
      ink: '#182A30',
      muted: '#47595F',
      accent: '#8C421C',
      band: '#182D35',
      band_ink: '#F5DFB0',
      gold: '#F5DFB0',
      rule: '#C3CECE',
      track: '#DFE5E2',
    },
  ];

  const KIND_LABEL = {created: '新开轮次', hours: '累计工时', tokens: '已记 Token'};
  const KIND_ORDER = {created: 3, hours: 2, tokens: 1};

  function fmtMark(item, k) {
    if (item.key === 'created') return {prefix: '第', val: k.comma(item.value), unit: '轮'};
    if (item.key === 'hours') return {prefix: '满', val: k.commaHours(item.value), unit: '小时'};
    const raw = k.fmtTokens(item.value);
    const parts = raw.split(' ');
    return {prefix: '过', val: parts[0], unit: parts[1] ? `${parts[1]} Token` : 'Token'};
  }

  function pickLedgerRows(milestones) {
    const sorted = milestones.slice().sort((a, b) =>
      String(a.date || '').localeCompare(String(b.date || ''))
      || (KIND_ORDER[b.key] || 0) - (KIND_ORDER[a.key] || 0)
      || Number(a.value || 0) - Number(b.value || 0),
    );
    // 选出最具纪念意义的焦点关口：优先破万轮，其次最高轮次关口，再看最高工时关口
    const tenK = sorted.filter(x => x.key === 'created' && Number(x.value || 0) >= 10000);
    const createdAll = sorted.filter(x => x.key === 'created');
    const hoursAll = sorted.filter(x => x.key === 'hours');
    const focal = (tenK.length ? tenK.find(x => Number(x.value) === 10000) || tenK[tenK.length - 1] : null)
      || (createdAll.length ? createdAll[createdAll.length - 1] : null)
      || (hoursAll.length ? hoursAll[hoursAll.length - 1] : null)
      || sorted[sorted.length - 1];

    // 优先展示与焦点同口径的完整成长阶梯；不足 4 条时并入其他口径的里程碑，总数控制在 5 行
    const sameKind = sorted.filter(x => x.key === focal.key);
    let pool = sameKind.length >= 3 ? sameKind : sorted;
    if (pool.length > 5) {
      const picked = new Set([pool[0], focal, pool[pool.length - 1]]);
      for (let i = pool.length - 2; i >= 1 && picked.size < 5; i -= 1) {
        picked.add(pool[i]);
      }
      pool = pool.filter(x => picked.has(x));
    }
    return {rows: pool.slice(0, 5), focal};
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const lx = 44, rx = W - 44, span = rx - lx;

    const list = k.has(view, 'milestones') && Array.isArray(m.milestones) ? m.milestones.filter(Boolean) : [];
    const {rows, focal} = list.length ? pickLedgerRows(list) : {rows: [], focal: null};
    const multiYear = k.isCrossYear(view.since, view.until)
      || (rows.length > 1 && String(rows[0].date || '').slice(0, 4) !== String(rows[rows.length - 1].date || '').slice(0, 4));

    let headL1 = '跨过的关口，';
    let headL2 = '逐页记下来了。';
    if (focal) {
      if (focal.key === 'created' && Number(focal.value) >= 10000) {
        headL1 = Number(focal.value) === 10000 ? '过万的日子，' : k.spaced(`跨过 ${k.comma(focal.value)} 轮，`);
        headL2 = '记下来了。';
      } else if (focal.key === 'created') {
        headL1 = k.spaced(`第 ${k.comma(focal.value)} 轮，`);
        headL2 = '留在了账页上。';
      } else if (focal.key === 'hours') {
        headL1 = k.spaced(`跑满 ${k.commaHours(focal.value)} 小时，`);
        headL2 = '这一天记下来了。';
      } else {
        headL1 = k.spaced(`Token 过了 ${k.fmtTokens(focal.value)}，`);
        headL2 = '记入档案。';
      }
    }

    const rowTop = 266, rowStep = 64;
    const ledgerSvg = [];
    rows.forEach((item, idx) => {
      const y = rowTop + idx * rowStep;
      const isFocal = item === focal;
      const dateTxt = multiYear ? k.fullDate(item.date) : k.shortDate(item.date);
      const fm = fmtMark(item, k);
      const kindTxt = KIND_LABEL[item.key] || '里程碑';

      if (isFocal) {
        const by = y - 40, bh = 62;
        ledgerSvg.push(
          `<rect x="0" y="${by}" width="${W}" height="${bh}" fill="${c.band}"/>`,
          `<polygon points="18,${by + bh / 2} 25,${by + bh / 2 - 9} 32,${by + bh / 2} 25,${by + bh / 2 + 9}" fill="${c.gold}"/>`,
          `<polygon points="${W - 32},${by + bh / 2} ${W - 25},${by + bh / 2 - 9} ${W - 18},${by + bh / 2} ${W - 25},${by + bh / 2 + 9}" fill="${c.gold}"/>`,
          k.text(dateTxt, lx, y + 2, {size: multiYear ? 19 : 23, weight: 800, fill: c.band_ink, mono: true, width: 136}),
          k.text(kindTxt, lx + 148, y + 1, {size: 14, weight: 700, fill: c.band_ink, opacity: 0.85, width: 110}),
          k.text(fm.prefix, lx + 266, y + 1, {size: 18, weight: 700, fill: c.band_ink, anchor: 'end'}),
          k.numUnit(fm.val, fm.unit, rx, y + 4, {
            size: 36, unitSize: 18, weight: 900, unitWeight: 700, fill: c.band_ink, anchor: 'end', width: 230, track: -1, dx: 7,
          }),
        );
      } else {
        ledgerSvg.push(
          k.text(dateTxt, lx, y + 2, {size: multiYear ? 18 : 22, weight: 700, fill: c.accent, mono: true, width: 136}),
          k.text(kindTxt, lx + 148, y + 1, {size: 13.5, weight: 600, fill: c.muted, width: 110}),
          k.text(fm.prefix, lx + 266, y + 1, {size: 17, weight: 600, fill: c.muted, anchor: 'end'}),
          k.numUnit(fm.val, fm.unit, rx, y + 3, {
            size: 32, unitSize: 17, weight: 800, unitWeight: 700, fill: c.accent, anchor: 'end', width: 230, track: -1, dx: 6,
          }),
        );
      }
      ledgerSvg.push(`<line x1="${lx}" y1="${y + 22}" x2="${rx}" y2="${y + 22}" stroke="${c.rule}" stroke-width="1"/>`);
    });

    // 底部下一关实测进度条（绝不虚构目标，只读后端 next_milestones）
    const nextList = Array.isArray(m.next_milestones) ? m.next_milestones : [];
    const nextMatch = (focal && nextList.find(n => n && n.key === focal.key)) || nextList[0] || null;
    const progressSvg = [];
    const progY = 598;
    if (k.has(view, 'first_day') && m.first_day) {
      const fdTxt = multiYear ? k.fullDate(m.first_day.date) : k.shortDate(m.first_day.date);
      progressSvg.push(
        k.text(k.spaced(`首日 ${fdTxt} 开了 ${k.comma(m.first_day.created)} 轮，如今累计`), lx, progY, {
          size: 16.5, weight: 700, fill: c.ink, width: 325, num: true,
        }),
        k.text(k.spaced(`${k.comma(m.created)} 轮`), rx, progY + 1, {
          size: 24, weight: 900, fill: c.ink, anchor: 'end', width: 175, num: true,
        }),
      );
    } else {
      progressSvg.push(
        k.text(k.spaced(`本期共跨过 ${list.length} 道整数关口`), lx, progY, {size: 17, weight: 700, fill: c.ink, width: 320}),
        k.text(k.spaced(`新开 ${k.comma(m.created)} 轮`), rx, progY + 1, {size: 22, weight: 900, fill: c.ink, anchor: 'end', width: 180, num: true}),
      );
    }
    if (nextMatch && Number(nextMatch.value || 0) > 0) {
      const target = Number(nextMatch.value);
      const left = Math.max(0, Number(nextMatch.left || 0));
      const pctDone = Math.max(0.04, Math.min(0.99, (target - left) / target));
      const nextFm = fmtMark(nextMatch, k);
      const leftTxt = nextMatch.key === 'tokens'
        ? k.fmtTokens(left)
        : (nextMatch.key === 'hours' ? `${k.commaHours(left)} 小时` : `${k.comma(left)} 轮`);
      const nextLbl = k.spaced(`下一关：${nextFm.val} ${nextFm.unit} · 还差 ${leftTxt}`);
      progressSvg.push(
        k.text(nextLbl, lx, progY + 38, {size: 14, weight: 700, fill: c.muted, width: span, num: true}),
        `<rect x="${lx}" y="${progY + 52}" width="${span}" height="10" rx="2" fill="${c.track}"/>`,
        `<rect x="${lx}" y="${progY + 52}" width="${(span * pctDone).toFixed(1)}" height="10" rx="2" fill="${c.band}"/>`,
      );
    }

    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m38">`,
      `<defs>${k.grainDef('m38-grain', c.ink, 0.03)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`,
      `<rect width="${W}" height="${H}" fill="url(#m38-grain)"/>`,
      // 档案卡四角细刻线
      `<path d="M 22 36 V 22 H 36 M ${W - 36} 22 H ${W - 22} V 36 M 22 ${H - 36} V ${H - 22} H 36 M ${W - 36} ${H - 22} H ${W - 22} V ${H - 36}" fill="none" stroke="${c.rule}" stroke-width="1.4"/>`,

      // 顶栏
      k.text('COVEY 纪念账页', lx, 52, {size: 14.5, weight: 800, fill: c.ink, track: 1}),
      k.text(view.label, rx, 52, {size: 13.5, weight: 700, fill: c.muted, anchor: 'end', width: 340, num: true}),
      `<line x1="${lx}" y1="68" x2="${rx}" y2="68" stroke="${c.ink}" stroke-width="1.8"/>`,

      // 宋体主标题
      k.text(headL1, lx, 134, {size: 44, weight: 900, fill: c.ink, family: k.SERIF, width: span}),
      k.text(headL2, lx, 190, {size: 44, weight: 900, fill: c.ink, family: k.SERIF, width: span}),

      // 关口账表
      ...ledgerSvg,

      // 下一关进度
      ...progressSvg,

      // 底栏
      `<line x1="${lx}" y1="712" x2="${rx}" y2="712" stroke="${c.ink}" stroke-width="1.5"/>`,
      k.text(k.smartDateRange(view.since, view.until), lx, 752, {size: 14, weight: 700, fill: c.ink, mono: true, width: 240}),
      k.text(cutTxt || '按逐日账本累计首跨日', lx, 776, {size: 12.5, weight: 600, fill: c.muted, width: 260}),
      k.text(hidden ? '匿名档案' : view.owner.name, rx - 54, 760, {size: 17.5, weight: 800, fill: c.ink, anchor: 'end', width: 175}),
      k.seal(view.owner, rx - 42, 732, 42, c.accent),
      '</svg>',
    ];
    return out.join('');
  }

  root.CoveyReport.register('m38', render, {
    palettes: PALETTES,
    heroFamilies: ['milestone'],
    requires: ['milestones'],
    series: 'print',
  });
})(typeof window !== 'undefined' ? window : globalThis);
