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

/** 拆出函数伪类括号内按顶层逗号分隔的分支（支持嵌套括号如 :has(:focus-visible)） */
function splitTopLevelCommas(argStr) {
  const parts = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < argStr.length; i += 1) {
    const ch = argStr[i];
    if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ',' && depth === 0) {
      parts.push(argStr.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(argStr.slice(start));
  return parts;
}

/**
 * 判断选择器是否“仅在悬停态生效”：
 * - :not(:hover) 属于非悬停态，不包进 @media (hover:hover)；
 * - :is(:hover, .menu-open) / :where(:hover, :focus-visible) 含非悬停分支，整条包进 hover:hover 会让触屏宽屏设备失去 .menu-open 样式，故不包。
 */
function isPureHoverSelector(sel) {
  if (!sel.includes(':hover')) return false;
  let i = 0;
  let hasPureHover = false;
  while (i < sel.length) {
    if (sel.startsWith(':hover', i)) {
      hasPureHover = true;
      i += 6;
      continue;
    }
    const fnMatch = /^:(not|is|where)\(/u.exec(sel.slice(i));
    if (fnMatch) {
      const fnName = fnMatch[1];
      const openIdx = i + fnMatch[0].length - 1;
      let depth = 1;
      let j = openIdx + 1;
      while (j < sel.length && depth > 0) {
        if (sel[j] === '(') depth += 1;
        else if (sel[j] === ')') depth -= 1;
        j += 1;
      }
      const inner = sel.slice(openIdx + 1, j - 1);
      if (inner.includes(':hover')) {
        if (fnName === 'not') {
          return false;
        }
        const branches = splitTopLevelCommas(inner);
        if (branches.every((b) => isPureHoverSelector(b))) {
          hasPureHover = true;
        } else {
          return false;
        }
      }
      i = j;
      continue;
    }
    i += 1;
  }
  return hasPureHover;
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
      if (!rule.selectors.some(isPureHoverSelector)) return;
      todo.push(rule);
    });
    for (const rule of todo) {
      const hover = rule.selectors.filter(isPureHoverSelector);
      const rest = rule.selectors.filter((s) => !isPureHoverSelector(s));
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
hoverOnly.isPureHoverSelector = isPureHoverSelector;

module.exports = hoverOnly;
