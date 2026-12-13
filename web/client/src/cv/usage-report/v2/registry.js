// 用量战报 v2 的海报模板注册表：32 套母题共用的入口和小工具。飞书出图（app/panels/usage_report.py 把本文件、
// motifs/mNN.js 和一期数据放进一页，无头 Chromium 截图）和网页用同一份，契约见同目录 README.md。
//
// 每套母题一个文件 motifs/mNN.js，调 CoveyReport.register('mNN', render, meta) 注册：render(view, opts) 返回一段
// W × H（600 × 820）的 SVG 字符串；meta.palettes 是它的配色变体（个数和 motifs.json 的 variants 一样，前景对底色过
// WCAG 4.5:1）。还没注册的母题按 FALLBACK 画。模板不联网、不读文件、不用 Math.random：要“随机”的装饰从
// kit.deco(view, 'mNN') 取，同一期同一张永远画得一样，换配文不改图面装饰。
(function (root) {
  'use strict';
  const W = 600, H = 820, FALLBACK = 'm01';
  const ID = /^m\d{2}$/;
  const SANS = '"Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", "DejaVu Sans", sans-serif';
  const SERIF = '"Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", "STSong", "DejaVu Serif", serif';
  const MONO = '"DejaVu Sans Mono", "JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace';
  const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  const motifs = Object.create(null);

  // 过滤 XML 1.0 非法控制字符，再转义实体，防止破坏 SVG 解析或注入属性。
  const XML_CTRL = /[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g;
  const esc = s => String(s == null ? '' : s).replace(XML_CTRL, '').replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  // IEEE-754 精确二进制浮点四舍六入五成双，与 Python report_copy.py 的 f"{x:.1f}" / round(x) 逐位一致。
  function fixedHalfEven(value, digits) {
    const num = Number(value || 0);
    if (!Number.isFinite(num)) return String(num);
    const neg = num < 0;
    const abs = Math.abs(num);
    if (abs >= 1e20) {
      const body = `${BigInt(abs).toString()}${digits === 1 ? '.0' : ''}`;
      return neg ? `-${body}` : body;
    }
    const exact = abs.toFixed(20);
    const dot = exact.indexOf('.');
    const intPart = exact.slice(0, dot);
    const fracPart = exact.slice(dot + 1);
    const keepFrac = fracPart.slice(0, digits);
    const nextDigit = fracPart[digits];
    const tail = fracPart.slice(digits + 1);
    let scaled = BigInt(intPart + keepFrac);
    const roundUp = nextDigit > '5' || (nextDigit === '5' && (/[^0]/.test(tail) || scaled % 2n !== 0n));
    if (roundUp) scaled += 1n;
    if (scaled === 0n) return digits === 1 ? '0.0' : '0';
    const raw = scaled.toString();
    const formatted = digits === 0 ? raw : `${raw.length > 1 ? raw.slice(0, -1) : '0'}.${raw.slice(-1)}`;
    return neg ? `-${formatted}` : formatted;
  }

  const one = x => fixedHalfEven(x, 1).replace(/\.0$/, '');
  const pct = x => fixedHalfEven(Number(x || 0) * 100, 1).replace(/\.0$/, '') + '%';
  const every = x => {
    const num = Number(x || 0);
    return num >= 10 ? fixedHalfEven(num, 0) : fixedHalfEven(num, 1).replace(/\.0$/, '');
  };
  const comma = n => String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const pad2 = n => String(n).padStart(2, '0');
  const shortDate = iso => String(iso || '').slice(5).replace('-', '.');
  const spaced = s => String(s == null ? '' : s)
    .replace(/([\u2e80-\u9fff]) +([\u2e80-\u9fff])/g, '$1$2')
    .replace(/([\u2e80-\u9fff])([0-9A-Za-z])/g, '$1 $2')
    .replace(/([0-9A-Za-z%])([\u2e80-\u9fff])/g, '$1 $2');

  // 32 位 FNV-1a（UTF-8 字节）和 mulberry32，和 core/report_motifs.py 的 seed、stream 逐位一样。
  function fnv1a32(text) {
    let h = 0x811c9dc5;
    for (const b of new TextEncoder().encode(String(text))) h = Math.imul(h ^ b, 0x01000193) >>> 0;
    return h >>> 0;
  }
  const seed = (ownerSeed, period, dateKey, nonce) => fnv1a32(`${ownerSeed}|${period}|${dateKey}|${nonce}`);
  function stream(value) {
    let a = value >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), a | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  // 图面装饰专用随机数流：按人 + 周期 + 日期 + 母题号固定，换发群配文时不跳动。
  const deco = (view, motifId) => stream(seed((view.owner && view.owner.seed) || 'covey', view.period, view.date_key, motifId));

  // 一行字估宽：按粗体中文字、大写拉丁字母与数字略留余量，避免长署名或三栏长值挨得太紧。
  function measure(words, size) {
    let wide = 0;
    for (const ch of String(words)) {
      wide += /[\u2e80-\u9fff\uff00-\uffef]/.test(ch)
        ? 1.05
        : /[.,:· ]/.test(ch)
          ? 0.34
          : /[0-9]/.test(ch)
            ? 0.63
            : /[WM]/.test(ch)
              ? 0.9
              : /[A-Z]/.test(ch)
                ? 0.72
                : 0.58;
    }
    return wide * size;
  }
  // 超过 width 就按比例缩字号：不折行、不截断。
  function fit(words, size, width) {
    const wide = measure(words, size);
    return width && wide > width ? Math.floor(size * width / wide * 10) / 10 : size;
  }
  // 超过 width 按比例缩字号；字号触底（默认 11px）仍超宽时按字符截断并补省略号，避免超长署名缩到不可读。
  function ellipsize(words, size, width) {
    if (!width || measure(words, size) <= width) return words;
    const chars = Array.from(words);
    let cut = '';
    for (const ch of chars) {
      if (measure(cut + ch + '…', size) > width) break;
      cut += ch;
    }
    return (cut || chars[0] || '').trim() + '…';
  }
  function text(words, x, y, o) {
    let str = String(words == null ? '' : words);
    let size = fit(str, o.size, o.width);
    const floor = o.minSize != null ? o.minSize : (o.size >= 11 ? 11 : o.size);
    if (o.width && size < floor) {
      size = floor;
      str = ellipsize(str, size, o.width);
    }
    const fam = o.family || (o.mono ? MONO : SANS);
    const extra = (o.track ? ` letter-spacing="${o.track}"` : '')
      + (o.opacity != null ? ` fill-opacity="${o.opacity}"` : '')
      + (o.num ? ' style="font-variant-numeric:tabular-nums"' : '')
      + (o.vertical ? ' writing-mode="vertical-rl"' : '')
      + (o.halo ? ` paint-order="stroke" stroke="${o.halo}" stroke-width="${o.haloWidth || 4}" stroke-linejoin="round"` : '');
    return `<text x="${x}" y="${y}" font-family='${fam}' font-size="${size}" font-weight="${o.weight || 400}"`
      + ` fill="${o.fill}" text-anchor="${o.anchor || 'start'}"${extra}>${esc(str)}</text>`;
  }

  // 多行折行：保持英文词与数字百分号整体不断开，避免行首落标点；支持 maxLines=1 及多行省略号截断。
  function wrap(words, size, width, maxLines) {
    const raw = String(words == null ? '' : words).trim();
    if (!raw) return [];
    if (maxLines === 1) {
      return [measure(raw, size) <= width ? raw : ellipsize(raw, size, width)];
    }
    const tokens = raw.match(/[A-Za-z0-9]+(?:[.:%/-][A-Za-z0-9]+)*%?|\s+|./gu) || [];
    const noStart = /^[。，、：；！？》）”’%）.,:%]/;
    const atoms = [];
    for (const tok of tokens) {
      if (noStart.test(tok) && atoms.length && !/^\s+$/.test(atoms[atoms.length - 1])) {
        atoms[atoms.length - 1] += tok;
      } else {
        atoms.push(tok);
      }
    }
    const out = [];
    let cur = '';
    for (let i = 0; i < atoms.length; i += 1) {
      const tok = atoms[i];
      if (/^\s+$/.test(tok) && !cur) continue;
      const next = cur + tok;
      if (measure(next, size) <= width || !cur) {
        cur = next;
      } else {
        out.push(cur.trim());
        cur = /^\s+$/.test(tok) ? '' : tok;
        if (maxLines && out.length === maxLines - 1) {
          const rest = (cur + atoms.slice(i + 1).join('')).trim();
          if (measure(rest, size) <= width) {
            out.push(rest);
          } else {
            let cut = '';
            for (const ch of Array.from(rest)) {
              if (measure(cut + ch + '…', size) > width) break;
              cut += ch;
            }
            out.push((cut || rest.slice(0, 1)).trim() + '…');
          }
          return out;
        }
      }
    }
    if (cur.trim()) out.push(cur.trim());
    return out;
  }
  function lines(words, x, y, lineH, o) {
    const arr = wrap(words, o.size, o.width || 480, o.maxLines || 2);
    return arr.map((ln, idx) => text(ln, x, y + idx * lineH, Object.assign({}, o, {width: o.width}))).join('');
  }

  const has = (view, key) => !(view.hidden || []).includes(key);
  const headline = view => (view.copy && view.copy.poster && view.copy.poster.title)
    || spaced(`累计干活 ${one(view.metrics.hours)} 小时`);
  const subline = view => (view.copy && view.copy.poster && view.copy.poster.sub)
    || spaced(`约等于 ${one(view.metrics.workdays)} 个工作日`);

  function toolsLine(view) {
    if (!has(view, 'top_tool')) return '';
    const named = (view.metrics.tools || []).filter(t => t && t.name && t.name !== '其他引擎' && t.share >= 0.05);
    return named.slice(0, 2).map(t => `${t.name} ${pct(t.share)}`).join(' / ');
  }

  // 大白话的辅证几行：[{key, label, value}]，按这一期的叙事顺序，降级藏起来的不出现。
  function facts(view) {
    const m = view.metrics, hide = new Set(view.hidden), rows = {};
    if (!hide.has('peak')) rows.peak = {label: '最多同时开动', value: `${m.peak} 个 AI`};
    if (!hide.has('night_hours')) rows.night = {label: '睡后加班（0–7 点）', value: `${one(m.night_hours)} 小时`};
    if (m.done > 0 || !hide.has('pass_rate')) {
      rows.done = {label: '做完', value: `${m.done} 轮` + (hide.has('pass_rate') ? '' : ` · 一次跑通 ${pct(m.pass_rate)}`)};
    } else {
      rows.done = {label: '新开任务', value: `${m.created} 轮`};
    }
    if (view.no_interrupt) rows.ask = {label: '打扰你', value: '全程没打扰'};
    else if (!hide.has('ask_every')) rows.ask = {label: '打扰你', value: `每 ${every(m.ask_every)} 轮问 1 次`};
    if (!hide.has('streak')) rows.streak = {label: '连跑', value: `${m.streak} 天`};
    if (!hide.has('top_tool')) rows.tool = {label: '主力工具', value: `${m.top_tool.name} ${pct(m.top_tool.share)}`};
    if (view.period === 'weekly_7d') rows.best = {label: '最猛一天', value: `${m.best_day.weekday} ${one(m.best_day.hours)} 小时`};
    const order = view.period === 'daily' ? ['peak', 'night', 'done', 'ask', 'streak', 'tool']
      : ['done', 'best', 'night', 'tool', 'ask', 'streak', 'peak'];
    return order.filter(key => rows[key]).map(key => Object.assign({key}, rows[key]));
  }

  // 适合三栏信息条的短卡：每条有 label、短 value 和补充说明 sub，严格过滤降级项，绝不写 0 凑数。
  function cards(view) {
    const m = view.metrics, hide = new Set(view.hidden), map = {};
    const daily = view.period === 'daily';
    if (!hide.has('peak')) {
      map.peak = {
        label: '最多同时干活',
        value: `${m.peak} 个 AI`,
        sub: m.peak_at ? `${m.peak_at} 冲顶` : '并行协作高峰',
      };
    }
    if (m.done > 0) {
      map.done = {
        label: daily ? '全天做完' : `近 ${m.days} 天做完`,
        value: `${comma(m.done)} 轮`,
        sub: hide.has('pass_rate') ? `新开 ${comma(m.created)} 轮` : `${pct(m.pass_rate)} 一次跑通`,
      };
    } else if (!hide.has('pass_rate')) {
      map.done = {label: '一次跑通', value: pct(m.pass_rate), sub: `共 ${comma(m.settled)} 轮`};
    }
    if (!hide.has('night_hours')) {
      map.night = {
        label: '睡后加班',
        value: `${one(m.night_hours)} 小时`,
        sub: daily ? '凌晨 0–7 点自动跑' : `${m.night_days} 晚 0–7 点在跑`,
      };
    }
    if (!daily && m.best_day && m.best_day.hours > 0) {
      map.best = {
        label: '最猛一天',
        value: `${m.best_day.weekday} ${one(m.best_day.hours)} 小时`,
        sub: shortDate(m.best_day.date),
      };
    }
    if (view.no_interrupt) {
      map.ask = {label: '省心程度', value: '全程没打扰', sub: '没发过问题卡'};
    } else if (!hide.has('ask_every')) {
      map.ask = {label: '省心程度', value: `${every(m.ask_every)} 轮问 1 次`, sub: `仅问 ${m.questions} 次`};
    }
    if (!hide.has('streak')) {
      map.streak = {label: '不断更记录', value: `${m.streak} 天`, sub: '连续每天有产出'};
    }
    if (!hide.has('top_tool') && m.top_tool) {
      map.tool = {label: '主力工具', value: m.top_tool.name, sub: `占全期 ${pct(m.top_tool.share)}`};
    }
    map.workdays = {label: '折合工作日', value: `${one(m.workdays)} 天`, sub: '按每天 8 小时算'};
    const order = daily
      ? ['peak', 'done', 'night', 'ask', 'streak', 'tool', 'workdays']
      : ['done', 'best', 'night', 'peak', 'tool', 'streak', 'ask', 'workdays'];
    return order.filter(key => map[key]).map(key => Object.assign({key}, map[key]));
  }

  // 数据序列聚合：周报返回逐日列表，日报可按 count 个时段聚合（如 8 个 3 小时段或 12 个 2 小时段）。
  function buckets(view, dailyCount) {
    if (view.period === 'weekly_7d') {
      return (view.series.days || []).map((d, i) => ({
        index: i,
        label: d.weekday,
        short: String(d.weekday || '').replace(/^周/, ''),
        date: shortDate(d.date),
        value: Number(d.hours || 0),
        night: Number(d.night || 0),
        isNight: false,
      }));
    }
    const hourly = view.series.hourly || new Array(24).fill(0);
    const n = dailyCount || 24;
    const step = Math.max(1, Math.floor(24 / n));
    const out = [];
    for (let i = 0; i < n; i += 1) {
      const start = i * step;
      let sum = 0;
      for (let h = start; h < Math.min(24, start + step); h += 1) sum += Number(hourly[h] || 0);
      out.push({
        index: i,
        label: `${pad2(start)}:00`,
        short: pad2(start),
        date: `${pad2(start)}–${pad2(Math.min(24, start + step))}`,
        value: sum,
        night: start < 7 ? sum : 0,
        isNight: start < 7,
      });
    }
    return out;
  }

  function peakInfo(view) {
    if (view.period === 'weekly_7d') {
      const days = view.series.days || [];
      let best = 0;
      days.forEach((d, i) => { if (d.hours > (days[best] ? days[best].hours : -1)) best = i; });
      const d = days[best] || {weekday: '当日', date: view.until, hours: 0};
      return {index: best, label: d.weekday, sub: shortDate(d.date), hours: Number(d.hours || 0), isDaily: false};
    }
    const hourly = view.series.hourly || [];
    let best = 0;
    hourly.forEach((v, i) => { if (v > (hourly[best] || -1)) best = i; });
    return {index: best, label: `${pad2(best)}:00`, sub: `${pad2(best)} 点`, hours: Number(hourly[best] || 0), isDaily: true};
  }

  function activeSpan(view) {
    if (view.period === 'weekly_7d') {
      const days = view.series.days || [];
      const first = days[0] ? days[0].weekday : '起点';
      const last = days.length ? days[days.length - 1].weekday : '收尾';
      return {
        from: shortDate(view.since),
        fromSub: `${first}启程`,
        to: shortDate(view.until),
        toSub: view.partial ? `截至 ${view.cutoff}` : `${last}收版`,
      };
    }
    const hourly = view.series.hourly || [];
    let first = hourly.findIndex(v => v > 0);
    let last = -1;
    for (let i = hourly.length - 1; i >= 0; i -= 1) { if (hourly[i] > 0) { last = i; break; } }
    if (first < 0) { first = 9; last = 18; }
    return {
      from: `${pad2(first)}:00`,
      fromSub: '首轮启动',
      to: `${pad2(Math.min(24, last + 1))}:00`,
      toSub: view.partial ? `截至 ${view.cutoff}` : '当日收尾',
    };
  }

  // Catmull-Rom 平滑曲线路径（供山脊线、水波、气温曲线、示波包络共用）。
  function catmull(pts, closeY, leftX, rightX) {
    if (!pts || pts.length < 2) return '';
    let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6;
      const c1y = p1[1] + (p2[1] - p0[1]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6;
      const c2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
    }
    if (closeY != null) {
      const lx = leftX != null ? leftX : pts[0][0];
      const rx = rightX != null ? rightX : pts[pts.length - 1][0];
      return `M ${lx.toFixed(1)} ${closeY.toFixed(1)} L ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)} `
        + d.slice(d.indexOf('C')) + ` L ${rx.toFixed(1)} ${closeY.toFixed(1)} Z`;
    }
    return d;
  }

  // 确定性个人种子条形码。
  function barcode(seedStr, x, y, w, h, fg) {
    const rnd = stream(fnv1a32(seedStr));
    const bars = [];
    let cx = 0;
    while (cx < w - 4) {
      const bw = 1.6 + Math.floor(rnd() * 4) * 1.1;
      const gap = 1.5 + Math.floor(rnd() * 3) * 1.15;
      if (cx + bw <= w) {
        bars.push(`<rect x="${(x + cx).toFixed(1)}" y="${y}" width="${bw.toFixed(1)}" height="${h}" fill="${fg}"/>`);
      }
      cx += bw + gap;
    }
    return `<g>${bars.join('')}</g>`;
  }

  // 5×5 对称几何印记块（来自 owner.seal.grid，用于登机牌等需要圆角方印的母题）。
  function gridMark(owner, x, y, size, fg, bg, rx) {
    const cells = (owner && owner.seal && owner.seal.grid) || ['01110', '10101', '11011', '10101', '01110'];
    const pad = size * 0.12;
    const cell = (size - pad * 2) / 5;
    const gap = Math.max(1.2, cell * 0.16);
    const rects = [`<rect x="${x}" y="${y}" width="${size}" height="${size}" rx="${rx || 8}" fill="${bg}"/>`];
    cells.forEach((row, r) => {
      Array.from(row).forEach((bit, c) => {
        if (bit === '1') {
          rects.push(`<rect x="${(x + pad + c * cell + gap / 2).toFixed(1)}" y="${(y + pad + r * cell + gap / 2).toFixed(1)}"`
            + ` width="${(cell - gap).toFixed(1)}" height="${(cell - gap).toFixed(1)}" rx="1.4" fill="${fg}"/>`);
        }
      });
    });
    return `<g data-mark="grid">${rects.join('')}</g>`;
  }

  // 自适应宽度徽标胶囊 / 色块：按字宽自动贴合，绝不压边框。
  function badge(words, x, y, o) {
    const h = o.h || 32, px = o.px || 14, size = o.size || 14;
    const maxW = o.maxW || 340;
    const fsize = fit(words, size, maxW - px * 2);
    const w = Math.min(maxW, Math.ceil(measure(words, fsize) + px * 2));
    const bx = o.align === 'right' ? x - w : o.align === 'center' ? x - w / 2 : x;
    const fillAttr = o.bg ? `fill="${o.bg}"` : 'fill="none"';
    const strokeAttr = o.stroke ? ` stroke="${o.stroke}" stroke-width="${o.strokeWidth || 1.5}"` : '';
    const ty = y + h * 0.5 + fsize * 0.35;
    return {
      width: w,
      svg: `<g><rect x="${bx.toFixed(1)}" y="${y}" width="${w}" height="${h}" rx="${o.rx || 0}" ${fillAttr}${strokeAttr}/>`
        + text(words, (bx + w / 2).toFixed(1), ty.toFixed(1), {
          size: fsize, weight: o.weight || 700, fill: o.fg, anchor: 'middle',
          family: o.family, mono: o.mono, num: o.num, track: o.track,
        }) + '</g>',
    };
  }

  // 私章：shape 是 round、square 或 grid；有名字时圆章、方章里刻名字（最多 3 个字），否则刻 5×5 对称格子。
  function seal(owner, x, y, size, color) {
    const s = size, r = s / 2, cells = owner.seal.grid, name = Array.from(owner.name || '').slice(0, 3);
    const grid = (gx, gy, gs) => cells.map((row, i) => Array.from(row).map((bit, j) => bit === '1'
      ? `<rect x="${gx + j * gs / 5}" y="${gy + i * gs / 5}" width="${gs / 5}" height="${gs / 5}" fill="${color}"/>` : '').join('')).join('');
    let mark = owner.seal.shape === 'round'
      ? `<circle cx="${x + r}" cy="${y + r}" r="${r - 1.5}" fill="none" stroke="${color}" stroke-width="3"/>`
      : `<rect x="${x + 1.5}" y="${y + 1.5}" width="${s - 3}" height="${s - 3}" fill="none" stroke="${color}" stroke-width="3"/>`;
    if (name.length && owner.seal.shape !== 'grid') {
      // 竖排的字高加起来要落在章框里：三个字时 3 × .27 × 1.02 ≈ .83 个章高，两个字 .69，一个字 .5。
      const size2 = [s * .5, s * .34, s * .27][name.length - 1];
      mark += name.map((ch, i) => text(ch, x + r, y + r + size2 * .36 + (i - (name.length - 1) / 2) * size2 * 1.02,
        {size: size2, weight: 700, fill: color, anchor: 'middle', family: SERIF})).join('');
    } else {
      mark += grid(x + s * .2, y + s * .2, s * .6);
    }
    return `<g data-seal="${esc(owner.seal.shape)}">${mark}</g>`;
  }

  const kit = {
    W, H, SANS, SERIF, MONO,
    esc, fixedHalfEven, one, pct, every, comma, pad2, shortDate, spaced,
    fnv1a32, seed, stream, deco,
    measure, fit, ellipsize, text, wrap, lines,
    has, headline, subline, toolsLine, facts, cards,
    buckets, peakInfo, activeSpan, catmull, barcode, gridMark, badge, seal,
  };

  function register(id, render, meta) {
    if (!ID.test(id) || typeof render !== 'function') throw new Error('母题要写成 mNN，并给一个 render(view, opts)');
    motifs[id] = {render, palettes: (meta && meta.palettes) || []};
  }
  // 这一期实际用哪套画：只查自有属性（防 __proto__/constructor 原型链穿透），未注册回落 FALLBACK。
  const resolve = view => {
    const id = view && view.draw ? view.draw.motif : '';
    return typeof id === 'string' && hasOwn(motifs, id) ? id : FALLBACK;
  };
  function renderMotif(view, opts) {
    const id = resolve(view), entry = motifs[id];
    const maxVar = Math.max(entry.palettes.length - 1, 0);
    const rawVar = view && view.draw ? Number(view.draw.variant) : 0;
    const variant = Number.isFinite(rawVar) ? Math.max(0, Math.min(Math.trunc(rawVar), maxVar)) : 0;
    return entry.render(view, Object.assign({width: W, height: H, kit, palette: entry.palettes[variant], variant}, opts || {}));
  }
  const info = id => (typeof id === 'string' && hasOwn(motifs, id) ? {palettes: motifs[id].palettes.slice()} : null);
  const registered = () => Object.keys(motifs).sort();

  root.CoveyReport = {W, H, FALLBACK, kit, register, resolve, renderMotif, info, registered};
})(typeof window !== 'undefined' ? window : globalThis);
