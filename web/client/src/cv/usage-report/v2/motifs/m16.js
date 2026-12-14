// m16 施工验收单（动手画像）：工程纸单双装订孔 + 工序明细表（命令/改文件/帮手或完工核验）+ 微斜竣工核验红章。
(function (root) {
  'use strict';
  const PALETTES = [
    {name: '蓝图白单', backdrop: '#D3D7DC', shadow: '#ABB2BC', paper: '#FBFBF8', ink: '#172336', muted: '#4A576B', band: '#1A345E', band_ink: '#FFFFFF', accent: '#B83222', tint: '#F0F3F8', rule: '#172336', subRule: '#C7D0DC'},
    {name: '墨绿档案', backdrop: '#D0D6CE', shadow: '#A8B3A5', paper: '#FAF9F3', ink: '#182B22', muted: '#495D53', band: '#1B4937', band_ink: '#FFFFFF', accent: '#B33522', tint: '#EEF4EF', rule: '#182B22', subRule: '#C3CFC7'},
  ];

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const isDaily = view.period === 'daily';
    const hidden = k.isHidden(view);
    const cutTxt = k.cutoffText(view);
    const bx = 38, by = 28, bw = 524, bh = 764;
    const lx = bx + 32, rx = bx + bw - 32, span = rx - lx;

    // 优先读取 v2.2 hands / fiercest（先查 hidden，门槛统一交给后端），缺字段优雅退回 v2.1 工程交付验收单
    const hands = m.hands && k.has(view, 'hands') && Number(m.hands.commands || 0) > 0 ? m.hands : null;
    const fiercest = m.fiercest && k.has(view, 'fiercest') && Number(m.fiercest.commands || 0) > 0 ? m.fiercest : null;

    let heroLabel = '';
    let heroNum = '';
    let heroUnit = '';
    let heroSub = '';
    const rows = [];

    const handsAux = k.coverageNote(view, 'hands');
    if (hands) {
      const cmds = Math.round(Number(hands.commands || 0));
      const failed = Math.round(Number(hands.failed || 0));
      const failRate = cmds > 0 ? failed / cmds : 0;
      const files = Math.round(Number(hands.files || 0));
      const edits = Math.round(Number(hands.edits || 0));
      const subs = Math.round(Number(hands.subagents || 0));

      heroLabel = isDaily ? '当日实测执行终端命令' : `近 ${m.days} 天实测执行命令`;
      heroNum = k.comma(cmds);
      heroUnit = '条';
      const subParts = [`报错 ${k.comma(failed)} 条（失败率 ${k.pct(failRate)}）`];
      if (handsAux) subParts.push(handsAux);
      heroSub = subParts.join(' · ');

      rows.push({
        no: '01',
        name: '执行终端命令',
        qty: `${k.comma(cmds)} 次`,
        note: `失败率 ${k.pct(failRate)}`,
      });
      rows.push({
        no: '02',
        name: '各轮改文件合计',
        qty: `${k.comma(files)} 个`,
        note: edits > 0 ? `共改 ${k.comma(edits)} 次 · 按轮相加` : '各轮去重后相加',
      });
      if (subs > 0) {
        rows.push({
          no: '03',
          name: '调派协作帮手',
          qty: `${k.comma(subs)} 人次`,
          note: `累计 ${k.one(m.hours)} 小时`,
        });
      } else {
        rows.push({
          no: '03',
          name: '累计施工工时',
          qty: `${k.one(m.hours)} 小时`,
          note: `折合 ${k.one(m.workdays)} 工作日`,
        });
      }
      if (fiercest) {
        const fSubs = Number(fiercest.subagents || 0);
        const fToks = Number(fiercest.tokens || 0);
        const fParts = [];
        if (fSubs > 0) fParts.push(`${fSubs} 帮手`);
        if (fToks > 0) fParts.push(`${k.fmtTokens(fToks)} Token`);
        rows.push({
          no: '04',
          name: '最猛单轮施工',
          qty: `${k.comma(fiercest.commands)} 条命令`,
          note: fParts.join(' · ') || '单轮纪录',
        });
      } else {
        rows.push({
          no: '04',
          name: '完工结算轮次',
          qty: `${k.comma(m.done)} 轮`,
          note: k.has(view, 'pass_rate') ? `占比 ${k.pct(m.pass_rate)}` : `停住 ${k.comma(m.stopped)} 轮`,
        });
      }
    } else {
      // v2.1 退路：分清已完成、停住、已结束，不虚构检验合格阈值
      const showDone = m.done > 0;
      heroLabel = isDaily ? '当日完工验收总量' : `近 ${m.days} 天完工验收总量`;
      heroNum = showDone ? k.comma(m.done) : k.one(m.hours);
      heroUnit = showDone ? '轮' : '小时';
      heroSub = showDone
        ? `已结束 ${k.comma(m.settled)} 轮（停住 ${k.comma(m.stopped)} 轮）· 累计 ${k.one(m.hours)} 小时`
        : `折合 ${k.one(m.workdays)} 个工作日`;

      rows.push({
        no: '01',
        name: '累计运行工时',
        qty: `${k.one(m.hours)} 小时`,
        note: `折合 ${k.one(m.workdays)} 工作日`,
      });
      rows.push({
        no: '02',
        name: '已结束轮次核对',
        qty: `${k.comma(m.settled)} 轮`,
        note: `完成 ${k.comma(m.done)} · 停住 ${k.comma(m.stopped)}`,
      });
      if (k.has(view, 'pass_rate') && m.pass_rate != null) {
        rows.push({
          no: '03',
          name: '一次跑通占比',
          qty: k.pct(m.pass_rate),
          note: '按已结束轮次算',
        });
      } else {
        rows.push({
          no: '03',
          name: '新开与活跃天数',
          qty: `${k.comma(m.created)} 轮`,
          note: `${m.active_days} / ${m.days} 天有活`,
        });
      }
      if (k.has(view, 'top_tool') && m.top_tool) {
        rows.push({
          no: '04',
          name: '主力施工引擎',
          qty: m.top_tool.name,
          note: `占全期 ${k.pct(m.top_tool.share)}`,
        });
      } else if (k.has(view, 'peak')) {
        rows.push({
          no: '04',
          name: '并行施工峰值',
          qty: `${m.peak} 个 AI`,
          note: m.peak_at || '同期最高',
        });
      }
    }

    const docNo = String(view.date_key || '').replace(/-/g, '');
    const out = [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m16">`,
      `<defs>${k.grainDef('m16-grain', c.ink, 0.03)}</defs>`,
      `<rect width="${W}" height="${H}" fill="${c.backdrop}"/>`,
      // 验收单硬投影 + 工程纸主体 + 顶部双装订孔
      `<rect x="${bx + 6}" y="${by + 10}" width="${bw}" height="${bh}" rx="3" fill="${c.shadow}" fill-opacity="0.48"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="3" fill="${c.paper}"/>`,
      `<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="3" fill="url(#m16-grain)"/>`,
      // 双装订孔（独立占顶沿 38px 带，绝不压标题）
      `<circle cx="210" cy="${by + 20}" r="8" fill="${c.backdrop}" stroke="${c.subRule}" stroke-width="1.5"/>`,
      `<circle cx="390" cy="${by + 20}" r="8" fill="${c.backdrop}" stroke="${c.subRule}" stroke-width="1.5"/>`,
      // 工程单外双框
      `<rect x="${bx + 18}" y="${by + 42}" width="${bw - 36}" height="${bh - 60}" fill="none" stroke="${c.rule}" stroke-width="2.2"/>`,
      `<rect x="${bx + 22}" y="${by + 46}" width="${bw - 44}" height="${bh - 68}" fill="none" stroke="${c.rule}" stroke-width="0.9"/>`,
    ];

    // 工程单头
    out.push(
      k.text('COVEY 施工验收单', lx, by + 92, {size: 27, weight: 900, fill: c.band, track: 2}),
      k.text(`单号 ${docNo}`, rx, by + 84, {size: 14, weight: 700, fill: c.muted, anchor: 'end', mono: true}),
      k.text(cutTxt || '已收版', rx, by + 104, {size: 13.5, weight: 700, fill: c.accent, anchor: 'end'}),
      `<line x1="${lx}" y1="${by + 116}" x2="${rx}" y2="${by + 116}" stroke="${c.rule}" stroke-width="2"/>`,
      // 概况两栏
      k.text('验收周期', lx, by + 142, {size: 13, weight: 700, fill: c.muted}),
      k.text(view.label, lx + 72, by + 142, {size: 14.5, weight: 800, fill: c.ink, width: 225, num: true}),
      k.text('委托人', rx - 150, by + 142, {size: 13, weight: 700, fill: c.muted}),
      k.text(hidden ? '匿名委托' : view.owner.name, rx, by + 142, {size: 15, weight: 800, fill: c.ink, anchor: 'end', width: 100}),
      `<line x1="${lx}" y1="${by + 156}" x2="${rx}" y2="${by + 156}" stroke="${c.subRule}" stroke-width="1.2"/>`,
    );

    // 核心工程量区（超大 tspan 同基线）
    out.push(
      `<rect x="${lx}" y="${by + 170}" width="${span}" height="136" fill="${c.tint}" stroke="${c.subRule}" stroke-width="1"/>`,
      k.text(heroLabel, lx + 18, by + 198, {size: 15, weight: 700, fill: c.muted, width: span - 36}),
      k.numUnit(heroNum, heroUnit, lx + 16, by + 266, {
        size: 66, unitSize: 26, weight: 900, unitWeight: 800, fill: c.band, width: span - 36, track: -2, dx: 9,
      }),
      k.text(heroSub, lx + 18, by + 294, {size: 15, weight: 700, fill: c.ink, width: span - 36}),
    );

    // 施工工序核对表（规范工程分栏表格）
    const tblY = by + 324;
    out.push(
      `<rect x="${lx}" y="${tblY}" width="${span}" height="34" fill="${c.band}"/>`,
      k.text('序号', lx + 12, tblY + 23, {size: 13.5, weight: 700, fill: c.band_ink}),
      k.text('施工工序', lx + 54, tblY + 23, {size: 13.5, weight: 700, fill: c.band_ink}),
      k.text('实测工程量', lx + 192, tblY + 23, {size: 13.5, weight: 700, fill: c.band_ink}),
      k.text('核验备注', rx - 12, tblY + 23, {size: 13.5, weight: 700, fill: c.band_ink, anchor: 'end'}),
    );
    const rowH = 56;
    rows.forEach((r, idx) => {
      const ry = tblY + 34 + idx * rowH;
      if (idx % 2 === 1) {
        out.push(`<rect x="${lx}" y="${ry}" width="${span}" height="${rowH}" fill="${c.tint}" fill-opacity="0.6"/>`);
      }
      out.push(
        `<line x1="${lx}" y1="${ry + rowH}" x2="${rx}" y2="${ry + rowH}" stroke="${c.subRule}" stroke-width="1.2"/>`,
        k.text(r.no, lx + 12, ry + 35, {size: 15, weight: 800, fill: c.muted, mono: true}),
        k.text(r.name, lx + 54, ry + 35, {size: 16, weight: 700, fill: c.ink, width: 132}),
        k.text(r.qty, lx + 192, ry + 35, {size: 18.5, weight: 900, fill: idx === 0 ? c.band : c.ink, width: 102, num: true}),
        k.text(r.note, rx - 12, ry + 35, {size: 13.5, minSize: 10.5, weight: 600, fill: c.muted, anchor: 'end', width: 150, num: true}),
      );
    });
    const tblEnd = tblY + 34 + rows.length * rowH;
    out.push(`<rect x="${lx}" y="${tblY}" width="${span}" height="${tblEnd - tblY}" fill="none" stroke="${c.rule}" stroke-width="1.6"/>`);

    // 底部验收意见栏 + 私章 + 微斜双圈红章（只印已核验与日期，不伪造合格阈值，标题与主体家族去重）
    const footY = tblEnd + 24;
    const summaryCopy = k.dedupCopy(view, hands ? ['hands', 'hours'] : ['pass', 'hours']);
    out.push(
      k.text('验收纪要', lx, footY + 14, {size: 13.5, weight: 700, fill: c.muted}),
      k.lines(summaryCopy.title, lx, footY + 42, 24, {size: 17.5, weight: 800, fill: c.ink, width: 315, maxLines: 2}),
      k.text(hands ? `* 文件数为各轮改过文件数相加，未跨轮去重${handsAux ? ` · ${handsAux}` : ''}` : summaryCopy.sub, lx, by + bh - 44, {size: 12.5, fill: c.muted, width: 320}),
      k.seal(view.owner, lx + 308, footY + 56, 36, c.band),
      // 右侧竣工核验红章（严格避开文字）
      `<g transform="translate(${rx - 52},${footY + 54}) rotate(-9)" opacity="0.9">`,
      `<circle cx="0" cy="0" r="46" fill="none" stroke="${c.accent}" stroke-width="2.6"/>`,
      `<circle cx="0" cy="0" r="39" fill="none" stroke="${c.accent}" stroke-width="1.1"/>`,
      `<line x1="-36" y1="-12" x2="36" y2="-12" stroke="${c.accent}" stroke-width="1.1"/>`,
      `<line x1="-36" y1="12" x2="36" y2="12" stroke="${c.accent}" stroke-width="1.1"/>`,
      k.text('施工核验', 0, -19, {size: 12.5, weight: 700, fill: c.accent, anchor: 'middle'}),
      k.text('已核验', 0, 6, {size: 17, weight: 900, fill: c.accent, anchor: 'middle'}),
      k.text(k.shortDate(view.until), 0, 28, {size: 12.5, weight: 700, fill: c.accent, anchor: 'middle', mono: true}),
      `</g>`,
      '</svg>',
    );
    return out.join('');
  }

  root.CoveyReport.register('m16', render, {palettes: PALETTES, heroFamilies: ['hands'], requires: ['hands'], series: 'objects'});
})(typeof window !== 'undefined' ? window : globalThis);
