/**
 * 悬停样式只给有鼠标的设备（T1002）：构建时把写了 `:hover` 的规则包进 `@media (hover:hover)`。
 *
 * 触屏没有悬停：手指点一下，浏览器把被点的那行当成“悬停”，底色、描边一直留着，直到点别处（“粘住”），
 * 看着像网页。样式表里 158 行带 `:hover`，逐个改容易漏、新写的又会忘，所以在构建时统一包。
 *
 * - 一条规则里既有悬停又有别的选择器（`.a:hover, .a:focus-visible`）：悬停的拆出来包，别的原样留着。
 * - 靠悬停“露出来”的（opacity:1、display 非 none、visibility:visible、pointer-events:auto）不强包，
 *   但按钮轻微变淡（opacity < 1 如 0.9）照常包进 hover:hover；同时导出 findBareHoverReveals 供 phone-rules 门禁拦住新增触屏悬停隐藏。
 * - 已经写在 `@media (hover:hover)` 或 `(hover:none)` 里的不动。
 */
'use strict';

function insideHoverMedia(node) {
  for (let p = node.parent; p; p = p.parent) {
    if (p.type === 'atrule' && p.name === 'media' && /hover\s*:/u.test(p.params)) return true;
  }
  return false;
}

function isRevealDecl(decl) {
  const prop = decl.prop.toLowerCase();
  const val = decl.value.trim().toLowerCase();
  if (prop === 'opacity') {
    const n = Number.parseFloat(val);
    return Number.isFinite(n) && n >= 1;
  }
  if (prop === 'display') return val !== 'none';
  if (prop === 'visibility') return val === 'visible';
  if (prop === 'pointer-events') return val === 'auto';
  return false;
}

function reveals(rule) {
  let found = false;
  rule.each((child) => {
    if (child.type === 'decl' && isRevealDecl(child)) found = true;
  });
  return found;
}

function fullSelectors(rule) {
  let sels = rule.selectors;
  for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
    if (p.type !== 'rule') continue;
    sels = p.selectors.flatMap((ps) => sels.map((s) => (s.includes('&') ? s.replaceAll('&', ps) : `${ps} ${s}`)));
  }
  return sels;
}

function isDesktopOnlyMedia(node) {
  for (let p = node.parent; p; p = p.parent) {
    if (p.type !== 'atrule' || p.name !== 'media') continue;
    const min = /min-width\s*:\s*([\d.]+)px/u.exec(p.params) || /width\s*>=?\s*([\d.]+)px/u.exec(p.params);
    if (min && Number(min[1]) >= 768) return true;
    if (/\(hover\s*:\s*hover\)|\(pointer\s*:\s*fine\)/u.test(p.params)) return true;
  }
  return false;
}

/** 找出裸写在 @media (hover:...) 外、在手机/触屏也会命中的 :hover 显隐规则，供静态门禁使用 */
function findBareHoverReveals(root) {
  const out = [];
  root.walkRules((rule) => {
    if (!rule.selector.includes(':hover')) return;
    if (rule.parent && rule.parent.type === 'atrule' && /keyframes$/u.test(rule.parent.name)) return;
    if (insideHoverMedia(rule) || isDesktopOnlyMedia(rule) || !reveals(rule)) return;
    const hoverSels = fullSelectors(rule).filter((s) => s.includes(':hover') && !/:not\(\.m\)|\.cv\.narrow\b/u.test(s));
    if (!hoverSels.length) return;
    const props = [];
    rule.each((child) => {
      if (child.type === 'decl' && isRevealDecl(child)) props.push(`${child.prop}:${child.value.trim()}`);
    });
    out.push({ rule, selectors: hoverSels, props });
  });
  return out;
}

/** 跳过引号字符串，返回结束引号后的索引 */
function skipQuoted(str, start) {
  const quote = str[start];
  for (let i = start + 1; i < str.length; i += 1) {
    if (str[i] === '\\') { i += 1; continue; }
    if (str[i] === quote) return i + 1;
  }
  return str.length;
}

/** 拆出函数伪类括号内按顶层逗号分隔的分支（支持嵌套括号如 :has(:focus-visible)） */
function splitTopLevelCommas(argStr) {
  const parts = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < argStr.length; i += 1) {
    const ch = argStr[i];
    if (ch === '"' || ch === "'") { i = skipQuoted(argStr, i) - 1; continue; }
    if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ',' && depth === 0) {
      parts.push(argStr.slice(start, i).trim());
      start = i + 1;
    }
  }
  parts.push(argStr.slice(start).trim());
  return parts.filter(Boolean);
}

/** 把拆分后的分支列表拼回函数伪类，或在单分支且不改语义/优先级时精简解包 */
function formatFnBranches(fnName, branches, prefix) {
  if (fnName === 'where' || fnName === 'has' || branches.length > 1) {
    return `:${fnName}(${branches.join(', ')})`;
  }
  const single = branches[0];
  let depth = 0;
  let hasCombinator = false;
  for (let i = 0; i < single.length; i += 1) {
    const ch = single[i];
    if (ch === '"' || ch === "'") { i = skipQuoted(single, i) - 1; continue; }
    if (ch === '(' || ch === '[') depth += 1;
    else if (ch === ')' || ch === ']') depth = Math.max(0, depth - 1);
    else if (depth === 0 && /[\s>+~]/u.test(ch)) { hasCombinator = true; break; }
  }
  if (!hasCombinator && (/^[:.#[]/u.test(single) || prefix === '' || /[\s>+~]$/u.test(prefix))) {
    return single;
  }
  return `:is(${single})`;
}

/**
 * 把单个选择器按是否依赖 :hover 拆成 { hover, rest }：
 * - 裸 :hover（含 `.btn:hover:not(:disabled)`）整条归入 hover；
 * - :not(:hover) 属于非悬停态，原样留在 rest；
 * - :is(:hover, :focus-visible) / :is(:hover, :has(:focus-visible), .menu-open) / :where(...) / :has(...)
 *   把悬停分支拆进 hover、非悬停分支留在 rest，既防止触屏按钮粘住悬停底色，也保住键盘焦点与 .menu-open 等状态。
 */
function splitHoverSelector(sel) {
  const s = sel.trim();
  if (!s.includes(':hover')) return { hover: [], rest: [s] };

  let firstSplit = null;
  let i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === '"' || ch === "'") { i = skipQuoted(s, i); continue; }
    if (s.startsWith(':hover', i) && !/[a-zA-Z0-9_-]/u.test(s[i + 6] || '')) {
      return { hover: [s], rest: [] };
    }
    const fnMatch = /^:(not|is|where|has)\(/u.exec(s.slice(i));
    if (fnMatch) {
      const fnName = fnMatch[1];
      const openIdx = i + fnMatch[0].length - 1;
      let depth = 1;
      let j = openIdx + 1;
      while (j < s.length && depth > 0) {
        if (s[j] === '"' || s[j] === "'") { j = skipQuoted(s, j); continue; }
        if (s[j] === '(') depth += 1;
        else if (s[j] === ')') depth -= 1;
        j += 1;
      }
      if (depth > 0) break;
      const inner = s.slice(openIdx + 1, j - 1);
      if (fnName !== 'not' && inner.includes(':hover')) {
        const hoverBranches = [];
        const restBranches = [];
        for (const b of splitTopLevelCommas(inner)) {
          const part = splitHoverSelector(b);
          hoverBranches.push(...part.hover);
          restBranches.push(...part.rest);
        }
        if (hoverBranches.length > 0) {
          if (restBranches.length === 0) return { hover: [s], rest: [] };
          if (!firstSplit) {
            firstSplit = { fnName, start: i, end: j, hoverBranches, restBranches };
          }
        }
      }
      i = j;
      continue;
    }
    i += 1;
  }

  if (!firstSplit) return { hover: [], rest: [s] };

  const prefix = s.slice(0, firstSplit.start);
  const suffix = s.slice(firstSplit.end);
  const hoverPart = prefix + formatFnBranches(firstSplit.fnName, firstSplit.hoverBranches, prefix) + suffix;
  const restPart = prefix + formatFnBranches(firstSplit.fnName, firstSplit.restBranches, prefix) + suffix;
  const restSplit = splitHoverSelector(restPart);
  return { hover: [hoverPart, ...restSplit.hover], rest: restSplit.rest };
}

/** @type {import('postcss').PluginCreator<void>} */
const hoverOnly = () => ({
  postcssPlugin: 'covey-hover-only',
  OnceExit(root, { AtRule }) {
    const todo = [];
    root.walkRules((rule) => {
      if (!rule.selector.includes(':hover')) return;
      if (rule.parent && rule.parent.type === 'atrule' && /keyframes$/u.test(rule.parent.name)) return;
      if (insideHoverMedia(rule) || reveals(rule)) return;
      const hover = [];
      const rest = [];
      for (const sel of rule.selectors) {
        const part = splitHoverSelector(sel);
        hover.push(...part.hover);
        rest.push(...part.rest);
      }
      if (!hover.length) return;
      todo.push({ rule, hover, rest });
    });
    for (const { rule, hover, rest } of todo) {
      const media = new AtRule({ name: 'media', params: '(hover:hover)' });
      if (rest.length) {
        const copy = rule.clone({ selectors: hover });
        rule.selectors = rest;
        media.append(copy);
        rule.after(media);
      } else {
        rule.replaceWith(media);
        media.append(rule);
      }
    }
  },
});
hoverOnly.postcss = true;
hoverOnly.findBareHoverReveals = findBareHoverReveals;
hoverOnly.splitHoverSelector = splitHoverSelector;

module.exports = hoverOnly;
