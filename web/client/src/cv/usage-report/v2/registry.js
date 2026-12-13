// 用量战报 v2 的海报模板注册表：32 套母题共用的入口和小工具。飞书出图（app/panels/usage_report.py 把本文件、
// motifs/mNN.js 和一期数据放进一页，无头 Chromium 截图）和网页用同一份，契约见同目录 README.md。
//
// 每套母题一个文件 motifs/mNN.js，调 CoveyReport.register('mNN', render, meta) 注册：render(view, opts) 返回一段
// W × H（600 × 820）的 SVG 字符串；meta.palettes 是它的配色变体（个数和 motifs.json 的 variants 一样，前景对底色过
// WCAG 4.5:1）。还没注册的母题按 FALLBACK 画。模板不联网、不读文件、不用随机函数：要“随机”的装饰从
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
  // 匿名态判定：隐藏姓名或署名为空均视为匿名态，禁止外泄个人种子、真实仓库名与专项名。
  const isHidden = view => Boolean(view && view.owner && (view.owner.hidden || !view.owner.name));
  // 图面装饰专用随机数流：按人 + 周期 + 日期 + 母题号固定，换发群配文时不跳动；匿名时不依赖个人种子。
  const deco = (view, motifId) => stream(seed(
    isHidden(view) ? 'covey-anon' : ((view.owner && view.owner.seed) || 'covey'),
    view.period, view.date_key, motifId,
  ));

  // 解析实时未完结截止时刻：返回 {hour, minute, decimal}，整期已收版时 decimal 为 24。
  function cutoffHour(view) {
    if (!view || !view.partial) return {hour: 24, minute: 0, decimal: 24};
    const match = /^(\d{1,2}):(\d{2})$/.exec(String(view.cutoff || '').trim());
    if (!match) return {hour: 24, minute: 0, decimal: 24};
    const hr = Math.max(0, Math.min(24, Number(match[1])));
    const mn = Math.max(0, Math.min(59, Number(match[2])));
    return {hour: hr, minute: mn, decimal: hr + mn / 60};
  }
  // 固定返回截止时间说明，不被连跑等装饰标签挤掉。
  function cutoffText(view) {
    if (!view) return '';
    if (view.partial && view.cutoff && view.cutoff !== '24:00') return `截至 ${view.cutoff}`;
    if (view.footnote) return String(view.footnote).replace(/^\*\s*/, '');
    return '';
  }

  // 把纵轴或表盘上限规整为易读刻度，绝不把超过上限的实测值压平。
  function niceCeil(value, minCap) {
    const v = Math.max(Number(value || 0), Number(minCap || 1));
    const mag = Math.pow(10, Math.floor(Math.log10(v)));
    for (const step of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) {
      const cap = step * mag;
      if (cap >= v - 1e-9) return Math.round(cap * 10) / 10;
    }
    return Math.ceil(v);
  }

  // Token 与耗时大白话格式化（中英文与数字间统一留空格）。
  function fmtTokens(n) {
    const num = Number(n || 0);
    if (num >= 1e8) return `${one(num / 1e8)} 亿`;
    if (num >= 1e4) return `${one(num / 1e4)} 万`;
    return comma(num);
  }
  function fmtDuration(sec) {
    const s = Number(sec || 0);
    if (s < 60) return `${Math.max(1, Math.round(s))} 秒`;
    if (s < 3600) return `${one(s / 60)} 分钟`;
    return `${one(s / 3600)} 小时`;
  }
  // 清洗可能混入的任何话题号（不依赖词边界，兼容下划线与前后字母），并清理首尾连接符。
  function stripTopicIds(raw) {
    return String(raw == null ? '' : raw)
      .replace(/T\d{2,}/g, '')
      .replace(/([._/-])\1+/g, '$1')
      .replace(/^[\s._/-]+|[\s._/-]+$/g, '')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }
  // 主战场脱敏视图：默认取仓库/专项短名，开启「隐藏姓名」时优先用后端 code（缺省回退「仓库 A / 专项 A」），并透传后端 count。
  function battlefieldRows(view) {
    const bf = view && view.metrics && view.metrics.battlefield;
    if (!bf || !Array.isArray(bf.rows) || !bf.rows.length || !has(view, 'battlefield')) return null;
    const hide = isHidden(view);
    const by = bf.by === 'project' ? 'project' : 'repo';
    const unit = by === 'project' ? '专项' : '仓库';
    const rows = bf.rows
      .filter(r => r && Number(r.share || 0) > 0)
      .slice(0, 6)
      .map((r, idx) => {
        const fallbackCode = `${unit} ${String.fromCharCode(65 + (idx % 26))}`;
        const rawCode = typeof r.code === 'string' ? stripTopicIds(r.code) : '';
        const alias = rawCode ? spaced(rawCode) : fallbackCode;
        const raw = stripTopicIds(String(r.name || '').split(/[\\/]/).filter(Boolean).pop() || '');
        const label = hide || !raw ? alias : spaced(raw);
        return {name: label, share: Number(r.share || 0), code: alias, isAlias: hide || !raw};
      });
    if (!rows.length) return null;
    const countNum = Number(bf.count);
    const count = Number.isFinite(countNum) && countNum > 0 ? Math.round(countNum) : null;
    const hardest = bf.hardest && Number(bf.hardest.hours || 0) > 0
      ? {
          days: Math.max(1, Math.round(Number(bf.hardest.days || 1))),
          rounds: Math.max(0, Math.round(Number(bf.hardest.rounds || 0))),
          hours: Number(bf.hardest.hours || 0),
        }
      : null;
    return {by, unit, hidden: hide, rows, count, hardest};
  }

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

  // 数字与单位同基线合排：用单 <text> 内双 <tspan> + dx 跟随真实渲染宽度，数字负字距绝不传染单位，彻底消除间距断开。
  function numUnit(numStr, unitStr, x, y, o) {
    const nText = String(numStr == null ? '' : numStr);
    const uText = String(unitStr == null ? '' : unitStr);
    let nSize = o.size || 64;
    let uSize = o.unitSize != null ? o.unitSize : Math.max(16, Math.round(nSize * 0.34));
    let gap = o.dx != null ? o.dx : Math.max(6, Math.min(12, Math.round(nSize * 0.11)));
    const totalW = measure(nText, nSize) + (uText ? gap + measure(uText, uSize) : 0);
    if (o.width && totalW > o.width) {
      const ratio = o.width / totalW;
      nSize = Math.floor(nSize * ratio * 10) / 10;
      uSize = Math.max(12, Math.floor(uSize * ratio * 10) / 10);
      gap = Math.max(4, Math.round(gap * ratio));
    }
    const fam = o.family || (o.mono ? MONO : SANS);
    const uFam = o.unitFamily || fam;
    const nTrack = o.track ? ` letter-spacing="${o.track}"` : '';
    const uFill = o.unitFill || o.fill;
    const uOp = o.unitOpacity != null ? ` fill-opacity="${o.unitOpacity}"` : '';
    const op = o.opacity != null ? ` fill-opacity="${o.opacity}"` : '';
    const halo = o.halo ? ` paint-order="stroke" stroke="${o.halo}" stroke-width="${o.haloWidth || 4}" stroke-linejoin="round"` : '';
    const numSpan = `<tspan font-size="${nSize}" font-weight="${o.weight || 800}" fill="${o.fill}"${nTrack}>${esc(nText)}</tspan>`;
    const unitSpan = uText
      ? `<tspan dx="${gap}" font-family='${uFam}' font-size="${uSize}" font-weight="${o.unitWeight || 700}" fill="${uFill}" letter-spacing="0"${uOp}>${esc(uText)}</tspan>`
      : '';
    return `<text x="${x}" y="${y}" font-family='${fam}' text-anchor="${o.anchor || 'start'}"${op}${halo} style="font-variant-numeric:tabular-nums">${numSpan}${unitSpan}</text>`;
  }

  // 把句中数字+单位、日期区间、工具名与附着标点合成不可拆原子，供平衡折行使用。
  function tokenizeAtoms(raw) {
    const chunkRe = /(?:Claude Code|Gemini 4 Neon|GPT-[0-9.]+ [A-Za-z]+|Antigravity|Codex|[0-9]{2}\.[0-9]{2}[–—-][0-9]{2}\.[0-9]{2}|[0-9]+(?:\.[0-9]+)?(?:\s*[%％]|(?:\s*(?:小时|分钟|工作日|个工作日|轮|天|晚|次|个\s*AI|个|张|点|时|月|日|亿|万|倍|人|件)))|[0-9]{2}[–—-][0-9]{2}(?:\s*[点时])?|[A-Za-z0-9]+(?:[.:%/-][A-Za-z0-9]+)*%?|\s+|.)/gu;
    const rawTokens = raw.match(chunkRe) || [];
    const noStart = /^[。，、：；！？》）”’%）.,:%·/]/;
    const noEnd = /^[《（“‘(\[]$/;
    const atoms = [];
    let prefix = '';
    for (const tok of rawTokens) {
      if (noEnd.test(tok)) {
        prefix += tok;
        continue;
      }
      const cur = prefix + tok;
      prefix = '';
      if (noStart.test(cur) && atoms.length && !/^\s+$/.test(atoms[atoms.length - 1])) {
        atoms[atoms.length - 1] += cur;
      } else {
        atoms.push(cur);
      }
    }
    if (prefix) {
      if (atoms.length) atoms[atoms.length - 1] += prefix;
      else atoms.push(prefix);
    }
    return atoms;
  }

  // 短语平衡多行折行：保持数字单位、日期与工具名完整，优先在分句处断行，消灭末行一两字孤行。
  function wrap(words, size, width, maxLines) {
    const raw = String(words == null ? '' : words).trim();
    if (!raw) return [];
    if (measure(raw, size) <= width) return [raw];
    if (maxLines === 1) return [ellipsize(raw, size, width)];

    const atoms = tokenizeAtoms(raw);
    const clauseEnd = /[，。；！？：、·]$/;
    const softBreak = /(?:\s|—|–)$/;
    const orphanFloor = Math.min(width * 0.25, size * 2.55);
    const contentWidth = str => measure(str.replace(/[“”‘’"'。，、；：！？（）()《》.,·\s]/g, ''), size);

    // 尝试两行平衡断行：枚举全部合法断点，优先分句、再平衡宽、坚决避开末行孤字。
    if (!maxLines || maxLines === 2) {
      let best = null;
      for (let i = 1; i < atoms.length; i += 1) {
        if (/^\s+$/.test(atoms[i - 1]) && i === 1) continue;
        const left = atoms.slice(0, i).join('').trim();
        const right = atoms.slice(i).join('').trim();
        if (!left || !right) continue;
        const lw = measure(left, size), rw = measure(right, size);
        if (lw > width || rw > width) continue;
        if (/^[。，、：；！？》）”’%）.,:%·/]/.test(right)) continue;
        const rcw = contentWidth(right);
        const lcw = contentWidth(left);
        let score = Math.abs(lw - rw) / Math.max(1, width);
        if (clauseEnd.test(left)) score -= 1.15;
        else if (softBreak.test(atoms[i - 1]) || /^\s+$/.test(atoms[i])) score -= 0.22;
        if (rcw < orphanFloor) score += 2.8;
        if (lcw < orphanFloor) score += 1.6;
        if (rw > lw * 1.35) score += 0.18;
        if (!best || score < best.score) best = {lines: [left, right], score};
      }
      if (best) return best.lines;
    }

    // 超过两行或两行放不下：先按不可拆原子贪心排，再对末行孤字尝试从上一行借一个完整短语。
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
          out.push(measure(rest, size) <= width ? rest : ellipsize(rest, size, width));
          return out;
        }
      }
    }
    if (cur.trim()) out.push(cur.trim());

    if (out.length >= 2 && contentWidth(out[out.length - 1]) < orphanFloor) {
      const prev = out[out.length - 2], last = out[out.length - 1];
      const prevAtoms = tokenizeAtoms(prev);
      for (let cut = prevAtoms.length - 1; cut >= 1; cut -= 1) {
        const pLeft = prevAtoms.slice(0, cut).join('').trim();
        const pMove = prevAtoms.slice(cut).join('').trim();
        const candLast = pMove + (/^[A-Za-z0-9]/.test(last) && /[A-Za-z0-9]$/.test(pMove) ? ' ' : '') + last;
        if (pLeft && contentWidth(pLeft) >= orphanFloor && measure(candLast, size) <= width && contentWidth(candLast) >= orphanFloor) {
          out[out.length - 2] = pLeft;
          out[out.length - 1] = candLast;
          break;
        }
      }
    }
    return out;
  }
  function lines(words, x, y, lineH, o) {
    const arr = wrap(words, o.size, o.width || 480, o.maxLines || 2);
    return arr.map((ln, idx) => text(ln, x, y + idx * lineH, Object.assign({}, o, {width: o.width}))).join('');
  }

  // 纯 SVG 斜纹与轻纸纹 pattern（不使用渐变标签，确保未完结日与材质克制清晰）。
  function hatchDef(id, color, opacity, step) {
    const s = step || 8;
    const op = opacity != null ? opacity : 0.35;
    return `<pattern id="${esc(id)}" width="${s}" height="${s}" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">`
      + `<line x1="0" y1="0" x2="0" y2="${s}" stroke="${color}" stroke-opacity="${op}" stroke-width="2"/></pattern>`;
  }
  function grainDef(id, color, opacity) {
    const op = opacity != null ? opacity : 0.035;
    return `<pattern id="${esc(id)}" width="28" height="28" patternUnits="userSpaceOnUse">`
      + `<circle cx="4" cy="6" r="0.8" fill="${color}" fill-opacity="${op}"/>`
      + `<circle cx="19" cy="12" r="0.7" fill="${color}" fill-opacity="${(op * 0.85).toFixed(4)}"/>`
      + `<circle cx="11" cy="23" r="0.8" fill="${color}" fill-opacity="${op}"/>`
      + `<line x1="2" y1="17" x2="6" y2="17" stroke="${color}" stroke-opacity="${(op * 0.7).toFixed(4)}" stroke-width="0.6"/>`
      + `<line x1="21" y1="4" x2="25" y2="4" stroke="${color}" stroke-opacity="${(op * 0.6).toFixed(4)}" stroke-width="0.6"/></pattern>`;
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
        sub: daily ? '凌晨 0–7 点在跑' : `${m.night_days} 晚 0–7 点在跑`,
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

  // 数据序列聚合：周报返回逐日列表（标记未完结日）；日报严格覆盖 0–24 点无断点无重叠（8 段每段 3 小时，或 12/24 段）。
  function buckets(view, dailyCount) {
    if (view.period === 'weekly_7d') {
      const days = view.series.days || [];
      return days.map((d, i) => ({
        index: i,
        label: d.weekday,
        short: String(d.weekday || '').replace(/^周/, ''),
        date: shortDate(d.date),
        spanLabel: d.weekday,
        value: Number(d.hours || 0),
        night: Number(d.night || 0),
        done: Number(d.done || 0),
        peak: Number(d.peak || 0),
        weekend: Boolean(d.weekend),
        isNight: false,
        isPartial: Boolean(view.partial && i === days.length - 1),
        isFuture: false,
      }));
    }
    const hourly = view.series.hourly || new Array(24).fill(0);
    const n = Math.max(1, Math.min(24, Math.round(dailyCount || 8)));
    const cut = cutoffHour(view);
    const out = [];
    for (let i = 0; i < n; i += 1) {
      const start = Math.floor((i * 24) / n);
      const end = Math.floor(((i + 1) * 24) / n);
      let sum = 0;
      let nightSum = 0;
      for (let h = start; h < end; h += 1) {
        const v = Number(hourly[h] || 0);
        sum += v;
        if (h < 7) nightSum += v;
      }
      const isFuture = Boolean(view.partial && start >= Math.ceil(cut.decimal) && cut.decimal < 24);
      const isPartial = Boolean(view.partial && !isFuture && end > cut.decimal && cut.decimal < 24);
      out.push({
        index: i,
        start,
        end,
        label: `${pad2(start)}:00`,
        short: pad2(start),
        date: `${pad2(start)}–${pad2(end)}`,
        spanLabel: `${pad2(start)}–${pad2(end)} 点`,
        value: sum,
        night: nightSum,
        isNight: start < 7,
        isPartial,
        isFuture,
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
    return {
      index: best,
      label: `${pad2(best)}:00`,
      spanLabel: `${pad2(best)}–${pad2(best + 1)} 点`,
      sub: `${pad2(best)}–${pad2(best + 1)} 点`,
      hours: Number(hourly[best] || 0),
      isDaily: true,
    };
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
      fromSub: '首个活跃时段',
      to: `${pad2(Math.min(24, last + 1))}:00`,
      toSub: view.partial ? `截至 ${view.cutoff}` : '末个活跃时段',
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

  // 确定性条形码（装饰用途，隐藏姓名时调用方须传脱敏种子）。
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

  // 私章：shape 是 round、square 或 grid；未隐藏且有名字时刻名字（最多 3 个字），否则刻 5×5 对称格子。
  function seal(owner, x, y, size, color) {
    const s = size, r = s / 2, cells = owner.seal.grid;
    const name = owner.hidden ? [] : Array.from(owner.name || '').slice(0, 3);
    const grid = (gx, gy, gs) => cells.map((row, i) => Array.from(row).map((bit, j) => bit === '1'
      ? `<rect x="${gx + j * gs / 5}" y="${gy + i * gs / 5}" width="${gs / 5}" height="${gs / 5}" fill="${color}"/>` : '').join('')).join('');
    let mark = owner.seal.shape === 'round'
      ? `<circle cx="${x + r}" cy="${y + r}" r="${r - 1.5}" fill="none" stroke="${color}" stroke-width="3"/>`
      : `<rect x="${x + 1.5}" y="${y + 1.5}" width="${s - 3}" height="${s - 3}" fill="none" stroke="${color}" stroke-width="3"/>`;
    if (name.length && owner.seal.shape !== 'grid') {
      // 竖排的字高加起来要落在章框里：三个字时 3 × .27 × 1.02 ≈ .83 个章高，两个字 .69，一个字 .5。
      const size2 = [s * .5, s * .34, s * .27][name.length - 1];
      mark += name.map((ch, i) => text(ch, x + r, y + r + size2 * .36 + (i - (name.length - 1) / 2) * size2 * 1.02,
        {size: size2, minSize: 6, weight: 700, fill: color, anchor: 'middle', family: SERIF})).join('');
    } else {
      mark += grid(x + s * .2, y + s * .2, s * .6);
    }
    return `<g data-seal="${esc(owner.seal.shape)}">${mark}</g>`;
  }

  // 把周报旧纪录末尾日期（YYYY-MM-DD）换算为对应的 7 天窗口起止（MM.DD–MM.DD）
  function weekSpan(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
    if (!m) return '';
    const end = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    const start = new Date(end.getTime() - 6 * 86400000);
    return `${pad2(start.getUTCMonth() + 1)}.${pad2(start.getUTCDate())}–${pad2(end.getUTCMonth() + 1)}.${pad2(end.getUTCDate())}`;
  }
  function dateRange(since, until) {
    const a = shortDate(since), b = shortDate(until);
    return !a || a === b ? b : `${a}–${b}`;
  }
  // 格式化周对比百分比，0% 统一写“持平”，避免 +0% / -0%
  function wowDelta(change) {
    const n = Number(change || 0);
    if (Math.round(Math.abs(n) * 1000) === 0) return '持平';
    return `${n > 0 ? '+' : '-'}${pct(Math.abs(n))}`;
  }
  function activeHours(view) {
    const hourly = (view && view.series && view.series.hourly) || [];
    return hourly.reduce((acc, v) => acc + (Number(v || 0) > 0 ? 1 : 0), 0);
  }
  // 仅当满 7 天且起始日为周一时才称“本周”，其余滚动窗口称“近 N 天”
  function isMondayWeek(view) {
    if (!view || !view.metrics || Number(view.metrics.days) !== 7) return false;
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(view.since || '').trim());
    if (!m) return false;
    return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))).getUTCDay() === 1;
  }

  const kit = {
    W, H, SANS, SERIF, MONO,
    esc, fixedHalfEven, one, pct, every, comma, pad2, shortDate, spaced,
    weekSpan, dateRange, wowDelta, activeHours, isMondayWeek,
    fnv1a32, seed, stream, deco, isHidden, cutoffHour, cutoffText, niceCeil,
    fmtTokens, fmtDuration, stripTopicIds, battlefieldRows,
    measure, fit, ellipsize, text, numUnit, wrap, lines, hatchDef, grainDef,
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
    const safeView = view && view.owner && view.owner.hidden && view.owner.name
      ? Object.assign({}, view, {owner: Object.assign({}, view.owner, {name: ''})})
      : view;
    return entry.render(safeView, Object.assign({width: W, height: H, kit, palette: entry.palettes[variant], variant}, opts || {}));
  }
  const info = id => (typeof id === 'string' && hasOwn(motifs, id) ? {palettes: motifs[id].palettes.slice()} : null);
  const registered = () => Object.keys(motifs).sort();

  root.CoveyReport = {W, H, FALLBACK, kit, register, resolve, renderMotif, info, registered};
})(typeof window !== 'undefined' ? window : globalThis);
