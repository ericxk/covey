// 用量战报 v2 的海报模板注册表：44 套母题（42 套在役 + m20/m22 已收起兼容留档）共用的入口和小工具。飞书出图（app/panels/usage_report.py 把本文件、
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
  const commaHours = x => {
    const raw = one(x);
    const parts = raw.split('.');
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return parts.join('.');
  };
  const pad2 = n => String(n).padStart(2, '0');
  const shortDate = iso => String(iso || '').slice(5).replace('-', '.');
  const fullDate = iso => String(iso || '').slice(0, 10).replace(/-/g, '.');
  const isCrossYear = (since, until) => Boolean(since && until && String(since).slice(0, 4) !== String(until).slice(0, 4));
  const smartDateRange = (since, until) => {
    if (isCrossYear(since, until)) return `${fullDate(since)}–${fullDate(until)}`;
    return dateRange(since, until);
  };
  const spaced = s => String(s == null ? '' : s)
    .replace(/([\u4e00-\u9fff\u3400-\u4dbf]) +([\u4e00-\u9fff\u3400-\u4dbf])/g, '$1$2')
    .replace(/([\u4e00-\u9fff\u3400-\u4dbf])([0-9A-Za-z])/g, '$1 $2')
    .replace(/([0-9A-Za-z%])([\u4e00-\u9fff\u3400-\u4dbf])/g, '$1 $2');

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

  // Token 与耗时大白话格式化（中英文与数字间统一留空格，大数带千分位）。
  function fmtTokens(n) {
    const num = Number(n || 0);
    if (num >= 1e8) return `${commaHours(num / 1e8)} 亿`;
    if (num >= 1e4) return `${commaHours(num / 1e4)} 万`;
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
  // 匿名态下把主战场条目里的真实仓库/专项名统一换成代号（不改原对象）。
  function redactBattlefieldRows(rows, by) {
    const unit = by === 'project' ? '专项' : '仓库';
    return rows.map((r, idx) => {
      if (!r || typeof r !== 'object') return r;
      const fallbackCode = `${unit} ${String.fromCharCode(65 + (idx % 26))}`;
      const rawCode = typeof r.code === 'string' ? stripTopicIds(r.code) : '';
      const alias = rawCode ? spaced(rawCode) : fallbackCode;
      return Object.assign({}, r, {name: alias, code: alias});
    });
  }
  // 入口统一脱敏：隐藏姓名开启或署名为空时，克隆视图并把署名、种子、主战场名、stories/titles 及 battlefield values.rows 一并替换为匿名版。
  function sanitizeViewForPrivacy(view) {
    if (!view || !isHidden(view)) return view;
    const nextOwner = Object.assign({}, view.owner, {name: '', hidden: true, seed: 'covey-anon'});
    const bf = view.metrics && view.metrics.battlefield;
    const nextMetrics = bf && Array.isArray(bf.rows)
      ? Object.assign({}, view.metrics, {
          battlefield: Object.assign({}, bf, {rows: redactBattlefieldRows(bf.rows, bf.by)}),
        })
      : view.metrics;
    const nextStories = Array.isArray(view.stories)
      ? view.stories.map(s => {
          if (!s || typeof s !== 'object') return s;
          const nextText = s.anon && typeof s.anon === 'object'
            ? Object.assign({}, s.anon)
            : (s.text && typeof s.text === 'object' ? Object.assign({}, s.text) : s.text);
          let nextValues = s.values;
          if (s.key === 'battlefield' && s.values && Array.isArray(s.values.rows)) {
            nextValues = Object.assign({}, s.values, {
              rows: redactBattlefieldRows(s.values.rows, s.values.by || (bf && bf.by)),
            });
          }
          return Object.assign({}, s, {text: nextText, values: nextValues});
        })
      : view.stories;
    const nextTitles = Array.isArray(view.titles)
      ? view.titles.map(t => (t && typeof t === 'object'
          ? Object.assign({}, t, {text: typeof t.anon === 'string' ? t.anon : t.text})
          : t))
      : view.titles;
    return Object.assign({}, view, {
      owner: nextOwner,
      metrics: nextMetrics,
      stories: nextStories,
      titles: nextTitles,
    });
  }
  // aux 覆盖率起始日注记：仅当 since 非空时输出“自 MM.DD 起”，battlefield 等 since 为 null 时返回空串。
  function formatSinceNote(since) {
    const raw = typeof since === 'string' ? since.trim() : '';
    if (!raw) return '';
    const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(raw);
    const d = m ? `${m[1]}.${m[2]}` : (/^\d{2}[.-]\d{2}$/.test(raw) ? raw.replace('-', '.') : '');
    return d ? `自 ${d} 起` : '';
  }
  function coverageNote(view, key) {
    const cov = view && view.coverage && hasOwn(view.coverage, key) ? view.coverage[key] : null;
    if (!cov || cov.level !== 'aux') return '';
    return formatSinceNote(cov.since);
  }
  function storyNote(story) {
    if (!story || story.role !== 'aux') return '';
    return formatSinceNote(story.since);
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

  const has = (view, key) => {
    if (!view) return false;
    if (Array.isArray(view.hidden) && view.hidden.includes(key)) return false;
    const cov = view.coverage && hasOwn(view.coverage, key) ? view.coverage[key] : null;
    if (cov && cov.level === 'off') return false;
    return true;
  };
  const FACT_FAMILY = {
    peak: 'parallel',
    night: 'night',
    done: 'pass',
    ask: 'ask',
    streak: 'continuous',
    tool: 'model',
    best: 'hours',
    workdays: 'hours',
  };
  let copyBankById = Object.create(null);
  function registerCopyBank(bank) {
    const next = Object.create(null);
    const list = bank && Array.isArray(bank.poster_templates) ? bank.poster_templates : [];
    for (const item of list) {
      if (!item || typeof item.id !== 'string' || !item.id) continue;
      next[item.id] = {
        family: typeof item.family === 'string' ? item.family : '',
        prints: Array.isArray(item.prints) ? item.prints.filter(x => typeof x === 'string' && x) : [],
      };
    }
    copyBankById = next;
  }
  function toFamilySet(list) {
    const out = new Set();
    if (!list) return out;
    for (const item of list) {
      if (typeof item === 'string' && item) out.add(item);
    }
    return out;
  }
  // 从一句已渲染文案反推它提到的指标家族，供标题/主体/附注去重使用（与 usageReportV2.ts 的 inferCopyFamilies 逐字同步）。
  function inferFamilies(raw) {
    const s = String(raw == null ? '' : raw);
    const fams = new Set();
    if (!s) return fams;
    const isNightPhrase = /(?:凌晨|0\s*[–—-到]\s*7\s*点|夜班|交班|交完班|接班|离席时段|这段空档|两句话之间隔了|说完最后一句|再开口|中间\s*[0-9.]+\s*小时)/.test(s);
    const isContinuousPhrase = /(?:连转|连着转|连着跑|不停机|没停过|连跑|连着\s*[0-9,]+\s*天|天天有活|天天在出活|天里\s*[0-9,]+\s*天有活|不断更)/.test(s);
    if (isNightPhrase) fams.add('night');
    if (isContinuousPhrase) fams.add('continuous');
    if (/(?:亲口|每(?:说\s*1\s*)?句|换来(?:约)?\s*[0-9.]+\s*分钟|分钟\s*\/\s*句|负责人派|甩手掌柜|话少活多|说了\s*[0-9,]+\s*句话)/.test(s)) {
      fams.add('leverage');
    }
    if (/(?:条命令|个文件|施工工序|子\s*Agent|协作帮手)/.test(s)) fams.add('hands');
    if (/(?:同时|并行|条线并着推|同屏干活|路齐发|路同飞|一心多用|开着\s*[0-9.]+\s*个)/.test(s)) fams.add('parallel');
    if (/(?:一次跑通|连着\s*[0-9,]+\s*轮)/.test(s)) fams.add('pass');
    if (/(?:[Tt]oken|缓存|谷电|新开\s*[0-9,]+\s*轮|开了\s*[0-9,]+\s*轮)/.test(s)) fams.add('scale');
    if (/(?:问题卡|打扰|答完|推荐的|信得过|回得快|轮才问)/.test(s)) fams.add('ask');
    if (/(?:单行本|一个话题追了|连载)/.test(s)) fams.add('book');
    if (/(?:纪录|新纪录)/.test(s)) fams.add('record');
    if (/(?:比上一个|较前\s*\d+\s*天|较上周)/.test(s)) fams.add('change');
    if (/(?:跨过第|跑满\s*[0-9,]+|还差\s*[0-9,]+)/.test(s)) fams.add('milestone');
    if (/(?:第\s*[0-9,]+\s*天|从第一条记录走到现在)/.test(s)) fams.add('career');
    if (/(?:(?:碰了|走过)\s*[0-9,]+\s*个(?:仓库|专项|地方)|主战场|钉子户|满地跑|留在主线上|落在主线上|在主线上)/.test(s)) fams.add('field');
    if (/(?:换了两回第一|一直排第一|主力(?:工具|引擎|模型|换成了|是|搭档|交给)|最顺手的是?|用得最多的是?|最常搭档|双引擎|高思考档|思考档)/.test(s)) fams.add('model');
    const stripped = s
      .replace(/(?:凌晨|0\s*[–—-到]\s*7\s*点)[^，。；]*?[0-9.]+\s*小时/g, '')
      .replace(/(?:中间|离席|间隔|隔了|空档|连着?转了?|连着?跑了?|不停机|历史最长(?:是)?)[^，。；]*?[0-9.]+\s*小时/g, '')
      .replace(/[0-9.]+\s*小时(?:，还在转|的夜班)/g, '');
    const explicitTotal = /(?:工作日|(?:全天|全周|全期|单日|累计|合计|总计|平均一天)[^，。；]*?[0-9.]+\s*小时)/.test(stripped);
    if (explicitTotal || (!isNightPhrase && !isContinuousPhrase && /[0-9.]+\s*小时/.test(stripped))) {
      fams.add('hours');
    }
    return fams;
  }
  // 综合短句自带的 family/prints、按 id 反查文案库的登记家族与文本正则，兼容服务端仅下发 {id, title, sub} 的形状。
  function posterFamilies(poster) {
    const out = new Set();
    if (!poster || typeof poster !== 'object') return out;
    if (Array.isArray(poster.prints)) poster.prints.forEach(x => { if (x) out.add(x); });
    if (poster.family) out.add(poster.family);
    if (typeof poster.id === 'string' && hasOwn(copyBankById, poster.id)) {
      const meta = copyBankById[poster.id];
      if (meta.family) out.add(meta.family);
      meta.prints.forEach(x => out.add(x));
    }
    inferFamilies(`${poster.title || ''} ${poster.sub || ''}`).forEach(x => out.add(x));
    return out;
  }
  function familiesCollide(fams, excludeSet) {
    if (!excludeSet || !excludeSet.size) return false;
    for (const f of fams) {
      if (excludeSet.has(f)) return true;
    }
    return false;
  }
  function activeStory(view) {
    const list = Array.isArray(view && view.stories) ? view.stories : [];
    if (!list.length) return null;
    if (view.story) {
      const hit = list.find(s => s && s.key === view.story);
      if (hit) return hit;
    }
    return list.find(s => s && s.role === 'main' && s.key !== 'hours') || list[0] || null;
  }
  // 标题/副句家族去重：避开主体已占用的家族，优先用不冲突的 poster，其次挑不冲突的 story/title 或非工时短句。
  function dedupCopy(view, excludeFamilies) {
    const exclude = toFamilySet(excludeFamilies);
    const poster = view && view.copy && view.copy.poster;
    if (poster && poster.title) {
      const pf = posterFamilies(poster);
      if (!familiesCollide(pf, exclude)) {
        return {title: poster.title, sub: poster.sub || '', family: poster.family || [...pf][0] || '', since: ''};
      }
    }
    const list = Array.isArray(view && view.stories) ? view.stories : [];
    if (list.length) {
      const lead = activeStory(view);
      const ordered = lead ? [lead, ...list.filter(s => s !== lead)] : list;
      for (const st of ordered) {
        if (!st || !st.text || !st.text.title) continue;
        const sf = new Set();
        if (st.family) sf.add(st.family);
        inferFamilies(st.text.title).forEach(x => sf.add(x));
        inferFamilies(st.text.sub).forEach(x => sf.add(x));
        if (!familiesCollide(sf, exclude)) {
          return {title: st.text.title, sub: st.text.sub || '', family: st.family || '', since: storyNote(st)};
        }
      }
    }
    const tList = Array.isArray(view && view.titles) ? view.titles : [];
    for (const t of tList) {
      if (!t || !t.text) continue;
      const tf = new Set();
      if (t.family) tf.add(t.family);
      inferFamilies(t.text).forEach(x => tf.add(x));
      if (!familiesCollide(tf, exclude)) {
        return {title: `${t.name} · ${t.text}`, sub: '', family: t.family || '', since: ''};
      }
    }
    const m = (view && view.metrics) || {};
    if (m.done > 0 && !exclude.has('pass')) {
      return {
        title: spaced(`共做完 ${comma(m.done)} 轮`),
        sub: has(view, 'pass_rate') && m.pass_rate != null ? spaced(`一次跑通率 ${pct(m.pass_rate)}`) : '',
        family: 'pass',
        since: '',
      };
    }
    if (m.created > 0 && !exclude.has('scale')) {
      return {
        title: spaced(`本期新开 ${comma(m.created)} 轮`),
        sub: m.active_days > 1 ? spaced(`${m.active_days} 天有产出`) : '',
        family: 'scale',
        since: '',
      };
    }
    if (has(view, 'peak') && m.peak > 0 && !exclude.has('parallel')) {
      return {title: spaced(`最多 ${m.peak} 个 AI 同时在跑`), sub: m.peak_at ? spaced(`${m.peak_at} 冲顶`) : '', family: 'parallel', since: ''};
    }
    if (has(view, 'streak') && m.streak > 1 && !exclude.has('continuous')) {
      return {title: spaced(`连续不断更第 ${m.streak} 天`), sub: m.active_days > 1 ? spaced(`本期 ${m.active_days} 天有活`) : '', family: 'continuous', since: ''};
    }
    if (has(view, 'top_tool') && m.top_tool && !exclude.has('model')) {
      return {title: spaced(`主力搭档 ${m.top_tool.name}`), sub: spaced(`占全期 ${pct(m.top_tool.share)}`), family: 'model', since: ''};
    }
    if (view.no_interrupt && !exclude.has('ask')) {
      return {title: '全程没弹一次问题卡', sub: '', family: 'ask', since: ''};
    }
    if (has(view, 'ask_every') && m.ask_every != null && !exclude.has('ask')) {
      return {title: spaced(`平均 ${every(m.ask_every)} 轮才问一次`), sub: '', family: 'ask', since: ''};
    }
    if (poster && poster.title) {
      return {title: poster.title, sub: poster.sub || '', family: poster.family || '', since: ''};
    }
    return {
      title: spaced(`累计干活 ${one(m.hours)} 小时`),
      sub: spaced(`约等于 ${one(m.workdays)} 个工作日`),
      family: 'hours',
      since: '',
    };
  }
  const headline = (view, excludeFamilies) => {
    if (excludeFamilies) return dedupCopy(view, excludeFamilies).title;
    if (view && view.copy && view.copy.poster && view.copy.poster.title) return view.copy.poster.title;
    const st = activeStory(view);
    if (st && st.text && st.text.title) return st.text.title;
    return spaced(`累计干活 ${one(view.metrics.hours)} 小时`);
  };
  const subline = (view, excludeFamilies) => {
    if (excludeFamilies) return dedupCopy(view, excludeFamilies).sub;
    if (view && view.copy && view.copy.poster && view.copy.poster.sub) return view.copy.poster.sub;
    const st = activeStory(view);
    if (st && st.text && st.text.sub) return st.text.sub;
    return spaced(`约等于 ${one(view.metrics.workdays)} 个工作日`);
  };

  function toolsLine(view) {
    if (!has(view, 'top_tool')) return '';
    const named = (view.metrics.tools || []).filter(t => t && t.name && t.name !== '其他引擎' && t.share >= 0.05);
    return named.slice(0, 2).map(t => `${t.name} ${pct(t.share)}`).join(' / ');
  }

  // 大白话的辅证几行：[{key, family, label, value}]，按这一期的叙事顺序，降级藏起来的或与主体撞家族的不出现。
  function facts(view, excludeFamilies) {
    const m = view.metrics, exclude = toFamilySet(excludeFamilies), rows = {};
    if (has(view, 'peak')) rows.peak = {family: FACT_FAMILY.peak, label: '最多同时开动', value: `${m.peak} 个 AI`};
    if (has(view, 'night_hours')) rows.night = {family: FACT_FAMILY.night, label: '凌晨时段（0–7 点）', value: `${one(m.night_hours)} 小时`};
    if (m.done > 0 || has(view, 'pass_rate')) {
      rows.done = {family: FACT_FAMILY.done, label: '做完', value: `${comma(m.done)} 轮` + (!has(view, 'pass_rate') || m.pass_rate == null ? '' : ` · 一次跑通 ${pct(m.pass_rate)}`)};
    } else {
      rows.done = {family: 'scale', label: '新开任务', value: `${comma(m.created)} 轮`};
    }
    if (view.no_interrupt) rows.ask = {family: FACT_FAMILY.ask, label: '问题卡', value: '全程没打扰'};
    else if (has(view, 'ask_every') && m.ask_every != null) rows.ask = {family: FACT_FAMILY.ask, label: '问题卡', value: `每 ${every(m.ask_every)} 轮问 1 次`};
    if (has(view, 'streak')) rows.streak = {family: FACT_FAMILY.streak, label: '连跑', value: `${m.streak} 天`};
    if (has(view, 'top_tool') && m.top_tool) rows.tool = {family: FACT_FAMILY.tool, label: '主力工具', value: `${m.top_tool.name} ${pct(m.top_tool.share)}`};
    if (view.period !== 'daily' && m.best_day && m.best_day.hours > 0) {
      const bd = view.period === 'weekly_7d' ? m.best_day.weekday : shortDate(m.best_day.date);
      rows.best = {family: FACT_FAMILY.best, label: '最忙一天', value: `${bd} ${one(m.best_day.hours)} 小时`};
    }
    const order = view.period === 'daily' ? ['peak', 'night', 'done', 'ask', 'streak', 'tool']
      : ['done', 'best', 'night', 'tool', 'ask', 'streak', 'peak'];
    return order
      .filter(key => rows[key] && !exclude.has(rows[key].family))
      .map(key => Object.assign({key}, rows[key]));
  }

  // 数据序列聚合：周报 ≤7 天按日，超 7 天优先按周（≤7 周）否则均分 7 段；分段标签只印段首 MM.DD 防叠字，完整起止放 spanLabel。
  function buckets(view, dailyCount) {
    if (view.period !== 'daily') {
      const days = (view.series && view.series.days) || [];
      if (days.length <= 7) {
        return days.map((d, i) => ({
          index: i,
          kind: 'daily',
          label: d.weekday,
          short: String(d.weekday || '').replace(/^周/, ''),
          date: shortDate(d.date),
          spanLabel: d.weekday,
          value: Number(d.hours || 0),
          night: Number(d.night || 0),
          done: Number(d.done || 0),
          created: Number(d.created != null ? d.created : (d.done || 0)),
          createdExact: d.created != null,
          inputs: Number(d.inputs || 0),
          peak: Number(d.peak || 0),
          weekend: Boolean(d.weekend),
          isNight: false,
          isPartial: Boolean(view.partial && i === days.length - 1),
          isFuture: false,
        }));
      }
      const weeks = (view.series && view.series.weeks) || [];
      if (weeks.length >= 2 && weeks.length <= 7) {
        return weeks.map((w, i) => {
          const inWeek = days.filter(d => d && d.date && d.date >= w.since && d.date <= w.until);
          const peakVal = w.peak != null
            ? Number(w.peak || 0)
            : inWeek.reduce((mx, d) => Math.max(mx, Number(d.peak || 0)), 0);
          const nightVal = w.night != null
            ? Number(w.night || 0)
            : inWeek.reduce((acc, d) => acc + Number(d.night || 0), 0);
          const doneVal = w.done != null
            ? Number(w.done || 0)
            : inWeek.reduce((acc, d) => acc + Number(d.done || 0), 0);
          const createdVal = w.created != null
            ? Number(w.created || 0)
            : inWeek.reduce((acc, d) => acc + Number(d.created != null ? d.created : (d.done || 0)), 0);
          const createdExact = w.created != null || inWeek.some(d => d && d.created != null);
          const inputsVal = w.inputs != null
            ? Number(w.inputs || 0)
            : inWeek.reduce((acc, d) => acc + Number(d.inputs || 0), 0);
          const startTag = shortDate(w.since);
          return {
            index: i,
            kind: 'weekly',
            label: startTag,
            short: startTag,
            date: startTag,
            spanLabel: dateRange(w.since, w.until),
            value: Number(w.hours || 0),
            night: nightVal,
            done: doneVal,
            created: createdVal,
            createdExact,
            inputs: inputsVal,
            peak: peakVal,
            weekend: false,
            isNight: false,
            isPartial: Boolean(view.partial && i === weeks.length - 1),
            isFuture: false,
          };
        });
      }
      const n = 7;
      const out = [];
      for (let i = 0; i < n; i += 1) {
        const s = Math.floor((i * days.length) / n);
        const e = Math.floor(((i + 1) * days.length) / n);
        const slice = days.slice(s, Math.max(s + 1, e));
        const first = slice[0], last = slice[slice.length - 1];
        const startTag = shortDate(first && first.date);
        const span = dateRange(first && first.date, last && last.date);
        out.push({
          index: i,
          kind: 'segment',
          label: startTag,
          short: startTag,
          date: startTag,
          spanLabel: span,
          value: slice.reduce((acc, d) => acc + Number(d.hours || 0), 0),
          night: slice.reduce((acc, d) => acc + Number(d.night || 0), 0),
          done: slice.reduce((acc, d) => acc + Number(d.done || 0), 0),
          created: slice.reduce((acc, d) => acc + Number(d.created != null ? d.created : (d.done || 0)), 0),
          createdExact: slice.some(d => d && d.created != null),
          inputs: slice.reduce((acc, d) => acc + Number(d.inputs || 0), 0),
          peak: slice.reduce((acc, d) => Math.max(acc, Number(d.peak || 0)), 0),
          weekend: false,
          isNight: false,
          isPartial: Boolean(view.partial && i === n - 1),
          isFuture: false,
        });
      }
      return out;
    }
    const hourly = (view.series && view.series.hourly) || new Array(24).fill(0);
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
        kind: 'hourly',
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
    if (view.period !== 'daily') {
      const days = (view.series && view.series.days) || [];
      let best = 0;
      days.forEach((d, i) => { if (d.hours > (days[best] ? days[best].hours : -1)) best = i; });
      const d = days[best] || {weekday: '当日', date: view.until, hours: 0};
      const isWeek = view.period === 'weekly_7d';
      return {
        index: best,
        label: isWeek ? d.weekday : shortDate(d.date),
        sub: isWeek ? shortDate(d.date) : d.weekday,
        hours: Number(d.hours || 0),
        isDaily: false,
      };
    }
    const hourly = (view.series && view.series.hourly) || [];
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
    if (view.period !== 'daily') {
      const days = (view.series && view.series.days) || [];
      const first = days[0] ? days[0].weekday : '起点';
      const last = days.length ? days[days.length - 1].weekday : '收尾';
      return {
        from: shortDate(view.since),
        fromSub: `${first}启程`,
        to: shortDate(view.until),
        toSub: view.partial ? `截至 ${view.cutoff}` : `${last}收版`,
      };
    }
    const hourly = (view.series && view.series.hourly) || [];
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
  function windowSpan(iso, spanDays) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
    if (!m) return '';
    const span = Math.max(1, Math.round(Number(spanDays) || 7));
    const end = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    const start = new Date(end.getTime() - (span - 1) * 86400000);
    return `${pad2(start.getUTCMonth() + 1)}.${pad2(start.getUTCDate())}–${pad2(end.getUTCMonth() + 1)}.${pad2(end.getUTCDate())}`;
  }
  function weekSpan(iso) {
    return windowSpan(iso, 7);
  }
  function periodSpanDays(view) {
    if (!view) return 7;
    if (view.period === 'rolling_30d') return 30;
    if (view.period === 'rolling_90d') return 90;
    if (view.period === 'daily') return 1;
    return Number(view.span_days || (view.metrics && view.metrics.days) || 7) || 7;
  }
  function prevPeriodLabel(view) {
    return `前 ${periodSpanDays(view)} 天`;
  }
  function recordWhenText(view, iso) {
    const span = periodSpanDays(view);
    if (span <= 1) return shortDate(iso) || '此前最好单日';
    const rng = windowSpan(iso, span);
    return rng ? `${rng} 那 ${span} 天` : `之前最好 ${span} 天`;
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

  // 供旧图换核共用的“当前看点主角”提取器：仅当 view.story 明确选中了非 hours 看点且指标有效时返回主角数据，
  // 缺 view.story 或选定 hours 时返回 null（沿用工时兜底，兼容纯 v2.1/v2.2 视图）。
  const STORY_REC_NAME = {hours: '累计工时', created: '新开轮次', done: '做完轮次', topics: '活跃话题', peak: '同时峰值'};
  const STORY_REC_UNIT = {hours: '小时', created: '轮', done: '轮', topics: '个', peak: '个'};
  function pickStrongest(list, denomKey) {
    let best = list[0];
    let bestScore = -1;
    for (const item of list) {
      if (!item) continue;
      const denom = Number(item[denomKey] || 0);
      const score = denom > 0 ? Number(item.value || 0) / denom : 1.0;
      if (score > bestScore) {
        bestScore = score;
        best = item;
      }
    }
    return best;
  }
  function fmtMoment(moment, period) {
    const s = String(moment || '').trim();
    if (!s) return '';
    if (period === 'daily' && /^\d{2}-\d{2} \d{2}:\d{2}/.test(s)) return s.slice(6);
    return s.replace('-', '.');
  }
  function storyHero(view) {
    if (!view || !view.metrics || !view.story || view.story === 'hours') return null;
    const key = String(view.story);
    const m = view.metrics;
    const crossYear = isCrossYear(view.since, view.until);
    const fmtDate = iso => (crossYear ? fullDate(iso) : shortDate(iso));
    const stObj = Array.isArray(view.stories) ? view.stories.find(s => s && s.key === key) : null;
    const stTitle = stObj && stObj.text && stObj.text.title ? stObj.text.title : '';
    const stSub = stObj && stObj.text && stObj.text.sub ? stObj.text.sub : '';
    const since = storyNote(stObj) || coverageNote(view, key);
    const make = (family, num, unit, label, sub, ratio, metricKey) => ({
      key,
      family,
      num: String(num),
      unit: String(unit || ''),
      label: spaced(label || ''),
      sub: spaced(sub || stSub || ''),
      title: spaced(stTitle || label || ''),
      since: since || '',
      ratio: ratio != null ? Number(ratio) : null,
      metricKey: metricKey || '',
    });
    if (key === 'records' && has(view, 'records') && Array.isArray(m.records) && m.records.length) {
      const r = pickStrongest(m.records, 'previous');
      const valStr = r.key === 'hours' ? commaHours(r.value) : comma(r.value);
      const prevStr = r.key === 'hours' ? commaHours(r.previous) : comma(r.previous);
      const unit = STORY_REC_UNIT[r.key] || '';
      const nm = STORY_REC_NAME[r.key] || '个人';
      return make('record', valStr, unit, `刷新${nm}纪录`, `原纪录 ${prevStr} ${unit}（${recordWhenText(view, r.previous_date)}）`, null, r.key);
    }
    if (key === 'near_records' && has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length) {
      const nr = pickStrongest(m.near_records, 'record');
      const gap = Math.max(0, Number(nr.record || 0) - Number(nr.value || 0));
      const gapStr = nr.key === 'hours' ? commaHours(gap) : comma(gap);
      const recStr = nr.key === 'hours' ? commaHours(nr.record) : comma(nr.record);
      const unit = STORY_REC_UNIT[nr.key] || '';
      const nm = STORY_REC_NAME[nr.key];
      const lbl = nm ? `离${nm}纪录还差` : '离个人纪录还差';
      return make('record', gapStr, unit, lbl, `纪录 ${recStr} ${unit}（${recordWhenText(view, nr.record_date)}）`, null, nr.key);
    }
    if (key === 'sleep' && has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) > 0) {
      const sl = m.sleep;
      const spanTxt = sl.from && sl.to ? `${sl.from}–${sl.to}` : '离席时段';
      const extra = sl.done > 0 ? ` · 做完 ${comma(sl.done)} 轮` : '';
      return make('night', one(sl.ai_hours), '小时', `${spanTxt} 离席推进`, `间隔 ${one(sl.away_hours)} 小时${extra}`);
    }
    if (key === 'nonstop' && has(view, 'nonstop') && m.nonstop && Number(m.nonstop.hours || 0) > 0) {
      const ns = m.nonstop;
      let sub = '';
      if (ns.ongoing) {
        sub = '连续运转中';
      } else if (ns.from && ns.to) {
        const begin = fmtMoment(ns.from, view.period);
        let end = fmtMoment(ns.to, view.period);
        if (view.period === 'daily' && String(ns.to).slice(0, 5) !== String(ns.from).slice(0, 5)) {
          end = '24:00';
        } else if (String(ns.to).slice(0, 5) === String(ns.from).slice(0, 5) && String(ns.to).length > 6) {
          end = String(ns.to).slice(6);
        }
        sub = `${begin} 至 ${end}`;
      }
      return make('continuous', commaHours(ns.hours), '小时', '最长连续运转', sub);
    }
    if (key === 'leverage' && has(view, 'leverage') && Number(m.owner_inputs || 0) >= 3 && Number(m.minutes_per_input || 0) > 0) {
      const mins = Number(m.minutes_per_input);
      const numStr = mins >= 10 ? fixedHalfEven(mins, 0) : one(mins);
      return make('leverage', numStr, '分钟 / 句', '平均每句换来', `亲口说了 ${comma(m.owner_inputs)} 句话`);
    }
    if (key === 'delegation' && has(view, 'delegation') && m.delegation && Number(m.delegation.lead_share || 0) > 0) {
      const dl = m.delegation;
      const sub = dl.leads > 0 ? `${dl.leads} 个负责人派活 ${comma(dl.dispatches)} 次` : `派活 ${comma(dl.dispatches)} 次`;
      return make('leverage', pct(dl.lead_share), '', '负责人派活占工时', sub, dl.lead_share);
    }
    if (key === 'wow' && has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null) {
      const wh = m.wow.hours;
      const prev = prevPeriodLabel(view);
      return make('change', wowDelta(wh.change), '', `较${prev}工时`, `${prev} ${commaHours(wh.last)} 小时 → 本期 ${commaHours(wh.this)} 小时`);
    }
    if (key === 'pass_streak' && has(view, 'pass_streak') && m.pass_streak) {
      const ps = m.pass_streak;
      const val = Number((view.period === 'all' ? ps.record : ps.best_in_period) || 0);
      if (val > 0) {
        const sub = ps.record && ps.record > val ? `历史最长 ${comma(ps.record)} 轮` : (ps.record_at ? `创于 ${fmtMoment(ps.record_at, view.period)}` : '');
        return make('pass', comma(val), '轮', '连续一次跑通', sub);
      }
    }
    if (key === 'book' && has(view, 'book') && m.book && Number(m.book.rounds || 0) > 0) {
      const bk = m.book;
      return make('book', comma(bk.rounds), '轮', `单话题追了 ${bk.days} 天`, `${smartDateRange(bk.since, bk.until)} · 持续连载`);
    }
    if (key === 'battlefield') {
      const bf = battlefieldRows(view);
      if (bf && bf.rows.length) {
        const top = bf.rows[0];
        const sub = bf.count ? `共碰了 ${bf.count} 个${bf.unit}${bf.rows[1] ? ` · 第二 ${bf.rows[1].name} ${pct(bf.rows[1].share)}` : ''}` : '';
        return make('field', pct(top.share), '', `主战场 · ${top.name}`, sub, top.share);
      }
    }
    if (key === 'agree' && has(view, 'agree') && m.agree && Number(m.agree.counted || 0) > 0) {
      const ag = m.agree;
      const r = ag.picked / ag.counted;
      return make('ask', pct(r), '', '选了它推荐的', `${comma(ag.counted)} 道题里选了 ${comma(ag.picked)} 道`, r);
    }
    if (key === 'reply' && has(view, 'reply') && m.reply && m.reply.within5_share != null) {
      const rp = m.reply;
      return make('ask', pct(rp.within5_share), '', '5 分钟内答完', `共 ${rp.count} 题 · 中位 ${fmtDuration(rp.median_s)}`, rp.within5_share);
    }
    if (key === 'tokens' && has(view, 'tokens') && m.tokens && Number(m.tokens.input || 0) > 0) {
      const tk = m.tokens;
      const formatted = fmtTokens(tk.input);
      const parts = formatted.split(' ');
      const sub = tk.cache_ratio != null ? `其中 ${pct(tk.cache_ratio)} 直接命中缓存` : `写出 ${fmtTokens(tk.output)} Token`;
      return make('scale', parts[0], parts[1] ? `${parts[1]} Token` : 'Token', '本期读入 Token', sub, null);
    }
    if (key === 'hands' && has(view, 'hands') && m.hands && Number(m.hands.commands || 0) > 0) {
      const hd = m.hands;
      const sub = hd.files > 0 ? `改了 ${comma(hd.files)} 个文件 · ${comma(hd.edits)} 处改动` : (hd.failed > 0 ? `其中 ${comma(hd.failed)} 条报错` : '');
      return make('hands', comma(hd.commands), '条命令', '本期动手执行', sub);
    }
    if (key === 'fiercest' && has(view, 'fiercest') && m.fiercest && Number(m.fiercest.commands || 0) > 0) {
      const fc = m.fiercest;
      const sub = fc.subagents > 0 ? `中途叫了 ${fc.subagents} 个子 Agent 帮忙` : (fc.tokens ? `消耗 ${fmtTokens(fc.tokens)} Token` : '');
      return make('hands', comma(fc.commands), '条命令', '最猛单轮执行', sub);
    }
    if (key === 'peak' && has(view, 'peak') && Number(m.peak || 0) > 0) {
      const pkAt = m.peak_at ? fmtMoment(m.peak_at, view.period) : '';
      const sub = has(view, 'parallel_avg') && m.parallel_avg ? `${pkAt} · 平均同时 ${one(m.parallel_avg)} 个`.replace(/^ · /, '') : pkAt;
      return make('parallel', String(m.peak), '个 AI', '最多同时开动', sub);
    }
    if (key === 'streak' && Number(m.active_days || 0) > 0) {
      const useStreak = view.period === 'all' && has(view, 'streak') && Number(m.streak || 0) > 0;
      const val = useStreak ? m.streak : m.active_days;
      const lbl = useStreak ? '连续运转未断' : (m.active_days === m.days ? `${m.days} 天全勤有活` : `共 ${m.days} 天里活跃`);
      const sub = useStreak
        ? (m.active_days === m.days ? `共 ${comma(m.days)} 天每天都在跑` : `共 ${comma(m.days)} 天里有 ${comma(m.active_days)} 天在跑`)
        : (has(view, 'streak') && m.streak > 1 ? `已连跑到第 ${comma(m.streak)} 天` : `活跃占比 ${pct(m.active_days / Math.max(1, m.days))}`);
      return make('continuous', String(val), '天', lbl, sub, null);
    }
    if (key === 'models' && has(view, 'models_by_hours') && Array.isArray(m.models_by_hours)) {
      const rows = m.models_by_hours.filter(r => r && r.name && r.name !== '其他模型');
      if (rows.length) {
        const sub = rows[1] ? `第二 ${rows[1].name} 占 ${pct(rows[1].share)}` : '';
        return make('model', pct(rows[0].share), '', `主力模型 · ${rows[0].name}`, sub, rows[0].share);
      }
    }
    if (key === 'model_shifts' && has(view, 'model_shifts') && m.model_shifts) {
      const ms = m.model_shifts;
      if (ms.alternation && Array.isArray(ms.alternation.swaps) && ms.alternation.swaps.length >= 2) {
        const sw = ms.alternation.swaps[0];
        return make('model', String(ms.swaps ? ms.swaps.length : 2), '次换班', `${sw.from} / ${sw.to} 交替领跑`, `${smartDateRange(ms.alternation.since, ms.alternation.until)} 换了两回第一`);
      }
      if (ms.current) {
        return make('model', String(ms.current.days), '天领跑', `${ms.current.name} 连续排第一`, `自 ${fmtDate(ms.current.since)} 起按新开轮次计`);
      }
      if (ms.week_shift) {
        const ws = ms.week_shift;
        return make('model', pct(ws.to.share), '', `${ws.name} 周份额变化`, `从 ${pct(ws.from.share)} 变到 ${pct(ws.to.share)}`, ws.to.share);
      }
    }
    if (key === 'milestone' && has(view, 'milestones') && Array.isArray(m.milestones) && m.milestones.length) {
      const order = {created: 3, hours: 2, tokens: 1};
      const last = m.milestones.slice().sort((a, b) => String(b.date).localeCompare(String(a.date)) || (order[b.key] || 0) - (order[a.key] || 0) || b.value - a.value)[0];
      const valStr = last.key === 'tokens' ? fmtTokens(last.value) : (last.key === 'hours' ? commaHours(last.value) : comma(last.value));
      const unit = last.key === 'created' ? '轮' : (last.key === 'hours' ? '小时' : 'Token');
      const parts = last.key === 'tokens' ? valStr.split(' ') : [valStr, ''];
      return make('milestone', parts[0], parts[1] ? `${parts[1]} ${unit}` : unit, `${fmtDate(last.date)} 跨过关口`, stSub, null, last.key);
    }
    if (key === 'career' && has(view, 'first_day') && m.first_day) {
      const fd = m.first_day;
      const sub = has(view, 'topics_active') && m.topics_active ? `自 ${fullDate(fd.date)} 起 · ${comma(m.topics_active)} 个话题` : `自 ${fullDate(fd.date)} 起有记录`;
      return make('career', comma(m.created), '轮', `第 ${comma(m.days)} 天生涯总账`, sub);
    }
    if (key === 'record_wall' && has(view, 'record_wall') && Array.isArray(m.record_wall) && m.record_wall.length) {
      const bestH = m.record_wall.find(w => w && w.key === 'hours');
      const sub = bestH ? `最猛单日 ${fmtDate(bestH.date)} · ${commaHours(bestH.value)} 小时` : stSub;
      return make('record', String(m.record_wall.length), '项纪录', '个人纪录入墙', sub);
    }
    if (key === 'rhythm' && m.best_day && Number(m.best_day.hours || 0) > 0) {
      const bd = view.period === 'weekly_7d' ? m.best_day.weekday : fmtDate(m.best_day.date);
      const sub = has(view, 'rhythm') && m.weekday_avg != null && m.weekend_avg != null
        ? `工作日均 ${one(m.weekday_avg)} h · 周末均 ${one(m.weekend_avg)} h`
        : `日均 ${one(m.hours / Math.max(1, m.days))} 小时`;
      return make('hours', commaHours(m.best_day.hours), '小时', `最忙一天 · ${bd}`, sub);
    }
    return null;
  }

  // 按当前看点实际展示的指标口径选择主图序列（日报保留逐时工时，多日严格跟随 hero.metricKey 与看点真实口径）
  function storySeries(view, hero, dailyCount) {
    const raw = buckets(view, dailyCount || 8);
    if (!hero || view.period === 'daily') {
      return {items: raw, unit: 'h', unitWord: '小时', title: view.period === 'daily' ? '0–24 点逐段工时' : '各段工时分布', fmt: v => one(v), metric: 'hours'};
    }
    const mapMetric = (field, unit, unitWord, title, fmt) => {
      const mapped = raw.map(b => Object.assign({}, b, {value: Number(b[field] || 0)}));
      const total = mapped.reduce((s, b) => s + b.value, 0);
      return total > 0 ? {items: mapped, unit, unitWord, title, fmt, metric: field} : null;
    };
    const roundsSeries = () => (raw.some(b => b.createdExact)
      ? mapMetric('created', '轮', '轮', '各段新开轮次', v => comma(v))
      : null) || mapMetric('done', '轮', '轮', '各段完成轮次', v => comma(v));

    if (hero.key === 'records' || hero.key === 'near_records' || hero.key === 'milestone') {
      if (hero.metricKey === 'hours') {
        return {items: raw, unit: 'h', unitWord: '小时', title: '各段工时分布', fmt: v => one(v), metric: 'hours'};
      }
      if (hero.metricKey === 'peak') {
        const byPeak = mapMetric('peak', '个', '个 AI', '各段并发峰值', v => String(Math.round(v)));
        if (byPeak) return byPeak;
      }
      if (hero.metricKey === 'done') {
        const byDone = mapMetric('done', '轮', '轮', '各段完成轮次', v => comma(v));
        if (byDone) return byDone;
      }
      const byRounds = roundsSeries();
      if (byRounds) return byRounds;
    }
    if (['pass_streak', 'book', 'career', 'hands', 'fiercest', 'tokens', 'agree', 'reply'].includes(hero.key)) {
      const byRounds = roundsSeries();
      if (byRounds) return byRounds;
    }
    if (hero.key === 'leverage') {
      const byInputs = mapMetric('inputs', '句', '句', '各段亲口话数', v => comma(v));
      if (byInputs) return byInputs;
    }
    if (hero.key === 'peak') {
      const byPeak = mapMetric('peak', '个', '个 AI', '各段并发峰值', v => String(Math.round(v)));
      if (byPeak) return byPeak;
    }
    if (hero.key === 'sleep') {
      const byNight = mapMetric('night', 'h', '小时', '各段凌晨（0–7 点）', v => one(v));
      if (byNight) return byNight;
    }
    return {items: raw, unit: 'h', unitWord: '小时', title: '各段工时分布', fmt: v => one(v), metric: 'hours'};
  }

  const kit = {
    W, H, SANS, SERIF, MONO,
    esc, fixedHalfEven, one, pct, every, comma, commaHours, pad2, shortDate, fullDate, isCrossYear, smartDateRange, spaced,
    weekSpan, windowSpan, periodSpanDays, prevPeriodLabel, recordWhenText, dateRange, wowDelta, activeHours, isMondayWeek,
    fnv1a32, seed, stream, deco, isHidden, cutoffHour, cutoffText, niceCeil,
    fmtTokens, fmtDuration, stripTopicIds, battlefieldRows,
    sanitizeViewForPrivacy, formatSinceNote, coverageNote, storyNote,
    measure, fit, ellipsize, text, numUnit, wrap, lines, hatchDef, grainDef,
    has, inferFamilies, posterFamilies, activeStory, dedupCopy, headline, subline, toolsLine, facts,
    storyHero, storySeries,
    buckets, peakInfo, activeSpan, catmull, barcode, gridMark, badge, seal,
  };

  // 严格与 motifs.json 对齐（4 系列各 11 套，共 44 套；m20/m22 已从抽签池收起但保留注册兼容直接渲染）
  const DEFAULT_SERIES = {
    m01: 'print', m02: 'print', m03: 'print', m04: 'print',
    m05: 'print', m06: 'print', m07: 'print', m08: 'print',
    m09: 'objects', m10: 'objects', m11: 'objects', m12: 'objects',
    m13: 'objects', m14: 'objects', m15: 'objects', m16: 'objects',
    m17: 'art', m18: 'art', m19: 'art', m20: 'art',
    m21: 'art', m22: 'art', m23: 'art', m24: 'art',
    m25: 'data', m26: 'data', m27: 'data', m28: 'data',
    m29: 'data', m30: 'data', m31: 'data', m32: 'data',
    m33: 'objects', m34: 'data', m35: 'art', m36: 'print',
    m37: 'data', m38: 'print', m39: 'objects', m40: 'art',
    m41: 'objects', m42: 'art', m43: 'print', m44: 'data',
  };
  const DEFAULT_REQUIRES = {
    m02: ['leverage'],
    m03: ['nonstop'],
    m16: ['hands'],
    m23: ['tokens'],
    m33: ['book'],
    m34: ['multi_day'],
    m35: ['leverage'],
    m36: ['sleep'],
    m37: ['model_shifts'],
    m38: ['milestones'],
    m39: ['record_board'],
    m40: ['first_day'],
    m41: ['checkup'],
    m42: ['multi_day'],
    m43: ['titles'],
    m44: ['ticker'],
  };
  const DEFAULT_MIN_DAYS = {
    m34: 2,
    m37: 7,
    m42: 7,
  };
  function register(id, render, meta) {
    if (!ID.test(id) || typeof render !== 'function') throw new Error('母题要写成 mNN，并给一个 render(view, opts)');
    const reqs = meta && Array.isArray(meta.requires) ? meta.requires.slice() : (DEFAULT_REQUIRES[id] || []).slice();
    const minDays = meta && Number.isFinite(Number(meta.minDays)) ? Number(meta.minDays) : (DEFAULT_MIN_DAYS[id] || 0);
    const series = (meta && typeof meta.series === 'string' && meta.series) || DEFAULT_SERIES[id] || '';
    motifs[id] = {
      render,
      palettes: (meta && meta.palettes) || [],
      heroFamilies: (meta && meta.heroFamilies) || [],
      requires: reqs,
      minDays,
      series,
    };
  }
  // 入口统一门控：网页与飞书出图共用，缺关键指标或单日抽到多日日历时判定不合格，避免退回工时或编造数据。
  function isRequirementMet(req, view) {
    if (!view || !view.metrics) return false;
    if (!has(view, req)) return false;
    const m = view.metrics;
    switch (req) {
      case 'book':
        return Boolean(m.book && Number(m.book.days || 0) >= 2 && Number(m.book.rounds || 0) > 0);
      case 'leverage':
        return Number(m.owner_inputs || 0) >= 3 && Number(m.minutes_per_input || 0) > 0;
      case 'nonstop':
        return Boolean(m.nonstop && Number(m.nonstop.hours || 0) >= (view.period === 'daily' ? 6 : 12));
      case 'sleep':
        return Boolean(
          (m.sleep && Number(m.sleep.ai_hours || 0) > 0)
          || (Array.isArray(m.sleeps) && m.sleeps.some(s => s && Number(s.ai_hours || 0) > 0)),
        );
      case 'hands':
        return Boolean(m.hands && Number(m.hands.commands || 0) > 0);
      case 'tokens':
        return Boolean(m.tokens && Number(m.tokens.input || 0) > 0);
      case 'multi_day': {
        const daysArr = (view.series && view.series.days) || [];
        return view.period !== 'daily' && Number(m.days || 0) >= 2 && daysArr.length >= 2;
      }
      case 'model_shifts': {
        const ms = m.model_shifts;
        const mDays = view.series && view.series.models && view.series.models.days;
        return Boolean(
          ms && Array.isArray(mDays) && mDays.length >= 2
          && ((Array.isArray(ms.swaps) && ms.swaps.length > 0) || ms.week_shift || ms.current),
        );
      }
      case 'milestones':
        return Array.isArray(m.milestones) && m.milestones.length > 0;
      case 'record_board':
        return Boolean(
          (has(view, 'record_wall') && Array.isArray(m.record_wall) && m.record_wall.length > 0)
          || (has(view, 'records') && Array.isArray(m.records) && m.records.length > 0)
          || (has(view, 'near_records') && Array.isArray(m.near_records) && m.near_records.length > 0),
        );
      case 'first_day':
        return Boolean(m.first_day && m.first_day.date);
      case 'checkup': {
        if (Number(m.done || 0) < 10 && Number(m.created || 0) < 10) return false;
        const hasAgree = has(view, 'agree') && m.agree && Number(m.agree.counted || 0) >= 3;
        const psVal = m.pass_streak
          ? Number((view.period === 'all' ? m.pass_streak.record : m.pass_streak.best_in_period) || 0)
          : 0;
        const hasPass = has(view, 'pass_streak') && psVal >= 10;
        const hasSleep = has(view, 'sleep') && m.sleep && Number(m.sleep.ai_hours || 0) >= 1;
        if (!hasAgree && !hasPass && !hasSleep) return false;
        let rows = (hasAgree ? 1 : 0) + (hasPass ? 1 : 0) + (hasSleep ? 1 : 0);
        if (has(view, 'reply') && m.reply && Number(m.reply.count || 0) >= 3) rows += 1;
        if (has(view, 'night_hours') && Number(m.night_hours || 0) > 0) rows += 1;
        if (has(view, 'deep_think_share') && Number(m.deep_think_share || 0) > 0) rows += 1;
        if (has(view, 'leverage') && Number(m.owner_inputs || 0) >= 3 && Number(m.minutes_per_input || 0) > 0) rows += 1;
        return rows >= 3;
      }
      case 'titles':
        return Array.isArray(view.titles) && view.titles.length >= 1;
      case 'ticker':
        return Boolean(
          (has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null)
          || (has(view, 'tokens') && m.tokens && Number(m.tokens.input || 0) > 0),
        );
      default:
        return true;
    }
  }
  function isEligible(id, view) {
    if (typeof id !== 'string' || !hasOwn(motifs, id)) return false;
    const entry = motifs[id];
    if (!view || !view.metrics) return true;
    if (entry.minDays > 1) {
      const daysArr = (view.series && view.series.days) || [];
      if (view.period === 'daily' || Number(view.metrics.days || 0) < entry.minDays || daysArr.length < entry.minDays) {
        return false;
      }
    }
    for (const req of entry.requires || []) {
      if (!isRequirementMet(req, view)) return false;
    }
    return true;
  }
  // 这一期实际用哪套画：只查自有属性（防原型链穿透），未注册回落 FALLBACK；已注册但不满足 requires/minDays 时确定性改画同系列合格母题或 FALLBACK。
  const RETIRED_IDS = new Set(['m20', 'm22']);
  function resolve(view) {
    const id = view && view.draw ? view.draw.motif : '';
    if (typeof id !== 'string' || !hasOwn(motifs, id)) return FALLBACK;
    if (isEligible(id, view)) return id;
    const targetSeries = motifs[id].series || (view && view.draw && view.draw.series) || '';
    const allIds = Object.keys(motifs).filter(k => !RETIRED_IDS.has(k)).sort();
    const sameSeries = targetSeries
      ? allIds.filter(k => k !== id && motifs[k].series === targetSeries && isEligible(k, view))
      : [];
    const pool = sameSeries.length ? sameSeries : allIds.filter(k => k !== id && isEligible(k, view));
    if (!pool.length) return FALLBACK;
    const rnd = deco(view, `${id}-fallback`);
    return pool[Math.min(Math.floor(rnd() * pool.length), pool.length - 1)];
  }
  const DEFAULT_HERO_FAMILIES = {
    m01: ['hours'], m02: ['leverage'], m03: ['continuous'], m04: ['hours'],
    m05: ['hours'], m06: ['hours'], m07: ['hours'], m08: ['hours'],
    m09: ['hours'], m10: ['hours'], m11: ['hours'], m12: ['hours'],
    m13: ['hours'], m14: ['model'], m15: ['parallel'], m16: ['hands'],
    m17: ['pass'], m18: ['ask'], m19: ['night'], m20: ['hours'],
    m21: ['hours'], m22: ['hours'], m23: ['scale', 'model'], m24: ['field'],
    m25: ['hours'], m26: ['hours'], m27: ['hours'], m28: ['hours'],
    m29: ['hours'], m30: ['hours'], m31: ['hours'], m32: ['hours'],
    m33: ['book'], m34: ['hours'], m35: ['leverage'], m36: ['night'],
    m37: ['model'], m38: ['milestone'], m39: ['record'], m40: ['career', 'model'],
    m41: ['ask', 'pass'], m42: ['continuous'], m43: [], m44: ['change', 'scale'],
  };
  const RECORE_IDS = new Set([
    'm01', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14',
    'm21', 'm25', 'm26', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32',
  ]);
  function resolveHeroFamilies(id, entry, view) {
    const base = entry.heroFamilies && entry.heroFamilies.length
      ? entry.heroFamilies.slice()
      : (DEFAULT_HERO_FAMILIES[id] || []).slice();
    if (!view || !view.metrics) return base;
    const m = view.metrics;
    if (id === 'm02' && !(has(view, 'leverage') && Number(m.owner_inputs || 0) >= 3 && Number(m.minutes_per_input || 0) > 0)) return ['hours'];
    if (id === 'm03' && !(has(view, 'nonstop') && m.nonstop && Number(m.nonstop.hours || 0) >= (view.period === 'daily' ? 6 : 12))) return ['hours'];
    if (id === 'm16' && !(has(view, 'hands') && m.hands && Number(m.hands.commands || 0) > 0)) return ['pass', 'hours'];
    if (id === 'm23' && !(has(view, 'tokens') && m.tokens && Number(m.tokens.input || 0) > 0)) return ['hours'];
    if (id === 'm44' && !(has(view, 'wow') && m.wow && m.wow.hours && m.wow.hours.change != null)) return ['scale'];
    if (id === 'm43') {
      const tf = Array.isArray(view.titles) ? view.titles.map(t => t && t.family).filter(Boolean) : [];
      return Array.from(new Set(tf));
    }
    if (id === 'm18') {
      const sh = storyHero(view);
      if (sh && sh.family) return [sh.family];
      return m.done > 0 ? ['pass'] : ['hours'];
    }
    if (RECORE_IDS.has(id)) {
      const sh = storyHero(view);
      if (sh && sh.family && !base.includes(sh.family)) return base.concat([sh.family]);
    }
    return base;
  }
  function renderMotif(view, opts) {
    let safeView = sanitizeViewForPrivacy(view);
    const id = resolve(safeView), entry = motifs[id];
    const maxVar = Math.max(entry.palettes.length - 1, 0);
    const rawVar = safeView && safeView.draw ? Number(safeView.draw.variant) : 0;
    const variant = Number.isFinite(rawVar) ? Math.max(0, Math.min(Math.trunc(rawVar), maxVar)) : 0;
    const heroFamilies = resolveHeroFamilies(id, entry, safeView);
    if (safeView && heroFamilies.length) {
      const heroSet = toFamilySet(heroFamilies);
      const p = safeView.copy && safeView.copy.poster;
      if (p && p.title) {
        if (familiesCollide(posterFamilies(p), heroSet)) {
          const clean = dedupCopy(safeView, heroFamilies);
          safeView = Object.assign({}, safeView, {
            copy: Object.assign({}, safeView.copy, {
              poster: Object.assign({}, p, {title: clean.title, sub: clean.sub, family: clean.family}),
            }),
          });
        }
      } else {
        // 服务端过渡期 copy.poster 为 null 时，也对退回的主角看点/默认标题做同图家族去重
        const fallbackTitle = headline(safeView);
        const fallbackSub = subline(safeView);
        const st = activeStory(safeView);
        const ff = new Set();
        if (st && st.family) ff.add(st.family);
        inferFamilies(`${fallbackTitle} ${fallbackSub}`).forEach(x => ff.add(x));
        if (familiesCollide(ff, heroSet)) {
          const clean = dedupCopy(safeView, heroFamilies);
          safeView = Object.assign({}, safeView, {
            copy: Object.assign({}, safeView.copy || {}, {
              poster: {id: '', title: clean.title, sub: clean.sub, family: clean.family},
            }),
          });
        }
      }
    }
    return entry.render(safeView, Object.assign({
      width: W,
      height: H,
      kit,
      palette: entry.palettes[variant],
      variant,
      heroFamilies,
    }, opts || {}));
  }
  const info = id => (typeof id === 'string' && hasOwn(motifs, id)
    ? {
        palettes: motifs[id].palettes.slice(),
        heroFamilies: motifs[id].heroFamilies.slice(),
        requires: motifs[id].requires.slice(),
        minDays: motifs[id].minDays,
        series: motifs[id].series,
      }
    : null);
  const registered = () => Object.keys(motifs).sort();

  root.CoveyReport = {
    W, H, FALLBACK, kit, register, registerCopyBank, isEligible, resolve, renderMotif, info, registered,
  };
})(typeof window !== 'undefined' ? window : globalThis);
