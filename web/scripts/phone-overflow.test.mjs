// 手机上整页不左右拖（T1093）：看板的代发草稿在手机上竖排又允许换列，每条按整行宽度排、省略号失效，整页被撑宽能左右拖。
// 这里在样式表上查两件事：竖排的 flex 盒子在哪种屏宽下都不会同时允许换列；手机一级页竖着滚的滚动区横向一律不滚（兜底）。
// 真浏览器里量的是 scripts/web_shots.py --stability（手机各页滚动区的 scrollWidth）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

const CV = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

/** 选择器的优先级 [id, 类/属性/伪类, 元素]：:is()/:not()/:has() 取参数里最高的，:where() 算 0（够这里比较用） */
export function specificity(sel) {
  let s = sel;
  const extra = [0, 0, 0];
  const add = (v) => { for (let i = 0; i < 3; i += 1) extra[i] += v[i]; };
  // 先把带参数的伪类拿掉（从里往外）
  for (;;) {
    const m = /:(is|not|has|where|matches)\(([^()]*)\)/u.exec(s);
    if (!m) break;
    if (m[1] !== 'where') {
      const best = m[2].split(',').map((x) => specificity(x.trim())).sort((a, b) => cmp(b, a))[0] ?? [0, 0, 0];
      add(best);
    }
    s = s.slice(0, m.index) + ' ' + s.slice(m.index + m[0].length);
  }
  s = s.replace(/::?(before|after|placeholder|selection|marker|-webkit-[\w-]+)/gu, ' x ');
  const ids = (s.match(/#[\w-]+/gu) || []).length;
  const cls = (s.match(/\.[\w-]+|\[[^\]]*\]|:[\w-]+/gu) || []).length;
  const els = (s.replace(/[.#][\w-]+|\[[^\]]*\]|:[\w-]+/gu, ' ').match(/(^|[\s>+~])[a-z][\w-]*/giu) || []).length;
  return [ids + extra[0], cls + extra[1], els + extra[2]];
}
const cmp = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];

/** 嵌套写法（.cv{ & .x{} }）展开成完整选择器 */
function fullSelectors(rule) {
  let sels = rule.selectors;
  for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
    if (p.type !== 'rule') continue;
    sels = p.selectors.flatMap((ps) => sels.map((s) => (s.includes('&') ? s.replaceAll('&', ps) : `${ps} ${s}`)));
  }
  return sels;
}

/** 规则在哪种屏宽下生效：phone（.cv.m、max-width）、desktop（:not(.m)、min-width）、all */
function where(sel, rule) {
  for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
    if (p.type === 'atrule' && p.name === 'media') {
      if (/max-width/u.test(p.params)) return 'phone';
      if (/min-width/u.test(p.params)) return 'desktop';
    }
  }
  if (/\.cv\.m\b|\.m\s*\.main|^\.m\b/u.test(sel)) return 'phone';
  if (/:not\(\.m\)/u.test(sel)) return 'desktop';
  return 'all';
}
const overlap = (a, b) => a === 'all' || b === 'all' || a === b;

/** 选择器最后一段里的第一个类：认它是给哪种盒子写的 */
const target = (sel) => {
  const last = sel.trim().split(/\s*[>+~]\s*|\s+/u).pop() || '';
  return (/\.([\w-]+)/u.exec(last.replace(/:(is|not|has|where)\([^()]*\)/gu, '')) || [])[1] || '';
};

/** 一份样式表里每条规则对每个盒子写了什么：{box, sel, ctx, spec, order, dir, wrap} */
export function flexEntries(files) {
  const out = [];
  let order = 0;
  for (const [name, css] of files) {
    postcss.parse(css).walkRules((rule) => {
      if (rule.parent?.type === 'atrule' && /keyframes/u.test(rule.parent.name)) return;
      const d = {};
      rule.each((n) => { if (n.type === 'decl') d[n.prop] = n.value.trim(); });
      const flow = d['flex-flow'] || '';
      const dir = d['flex-direction'] || (/(row|column)(-reverse)?/u.exec(flow) || [])[0] || '';
      const wrap = d['flex-wrap'] || (/\b(nowrap|wrap-reverse|wrap)\b/u.exec(flow) || [])[0] || '';
      order += 1;
      if (!dir && !wrap) return;
      for (const sel of fullSelectors(rule)) {
        const box = target(sel);
        if (box) out.push({ box, sel: `${name}: ${sel}`, ctx: where(sel, rule), spec: specificity(sel), order, dir, wrap });
      }
    });
  }
  return out;
}

/** 竖排又允许换列的盒子：对每条写了竖排的规则，在它生效的屏宽下按优先级和先后取胜出的方向和换行 */
export function columnWraps(files) {
  const all = flexEntries(files);
  const bad = new Set();
  const wins = (list, key) => list.filter((e) => e[key]).sort((a, b) => cmp(b.spec, a.spec) || b.order - a.order)[0];
  for (const c of all.filter((e) => /column/u.test(e.dir))) {
    const same = all.filter((e) => e.box === c.box && overlap(e.ctx, c.ctx));
    // 只看这条竖排规则生效时也生效的那些：比它窄的屏宽（phone 下看 all 和 phone）
    const live = same.filter((e) => e.ctx === 'all' || e.ctx === c.ctx || c.ctx === 'all');
    for (const ctx of c.ctx === 'all' ? ['phone', 'desktop'] : [c.ctx]) {
      const here = live.filter((e) => overlap(e.ctx, ctx));
      const dir = wins(here, 'dir');
      const wrap = wins(here, 'wrap');
      if (dir && /column/u.test(dir.dir) && wrap && /^wrap/u.test(wrap.wrap)) bad.add(`${c.box}（${ctx}）：竖排 ${dir.sel}，换列 ${wrap.sel}`);
    }
  }
  return [...bad];
}

const sheets = () => fs.readdirSync(CV).filter((f) => f.endsWith('.css')).sort().map((f) => [f, fs.readFileSync(path.join(CV, f), 'utf8')]);

test('优先级：类、元素、:is() 取最高、:where() 不算', () => {
  assert.deepEqual(specificity('.cv .a'), [0, 2, 0]);
  assert.deepEqual(specificity('.cv.m .v34-row .v34-drafts'), [0, 4, 0]);
  assert.deepEqual(specificity('.cv.m :is(.a,.b .c){x:y}'.split('{')[0]), [0, 4, 0]);
  assert.deepEqual(specificity(':where(.a) span'), [0, 0, 1]);
});

test('查得出看板代发草稿那种写法：基础规则竖排，手机上更具体的一条加了 flex-wrap:wrap', () => {
  const css = '.cv .v34-drafts{display:flex;flex-direction:column}\n.cv.m .v34-row .v34-drafts{flex:1 1 100%;flex-wrap:wrap}';
  const bad = columnWraps([['v34.css', css]]);
  assert.equal(bad.length, 1);
  assert.match(bad[0], /^v34-drafts（phone）/u);
});

test('查得出工作空间路径编辑那种写法：电脑上横排可换行，手机媒体查询里改竖排却没关掉换行', () => {
  const css = '.cv .rp-edit{display:flex;flex-wrap:wrap}\n@media (max-width:640px){.cv .rp-edit{flex-direction:column}}';
  assert.equal(columnWraps([['repos.css', css]]).length, 1);
  const fixed = '.cv .rp-edit{display:flex;flex-wrap:wrap}\n@media (max-width:640px){.cv .rp-edit{flex-direction:column;flex-wrap:nowrap}}';
  assert.deepEqual(columnWraps([['repos.css', fixed]]), []);
});

test('横排换行、竖排不换行、换行规则只在电脑上：都不算', () => {
  const css = ['.a{display:flex;flex-wrap:wrap}', '.b{display:flex;flex-direction:column}', '.cv:not(.m) .b{flex-wrap:wrap;flex-direction:row}',
    '.c{display:flex;flex-direction:column}', '@media (min-width:1024px){.c{flex-wrap:wrap;flex-direction:row}}'].join('\n');
  assert.deepEqual(columnWraps([['x.css', css]]), []);
});

test('网页的样式表里没有竖排又允许换列的 flex 盒子', () => {
  assert.deepEqual(columnWraps(sheets()), []);
});

test('手机上各页竖着滚的滚动区（MScreen 的内容区，和还没换成它的看板、话题、专项一览、对话、专项简报、规矩与文件、专项记忆、没有负责人时的话题列表）横向一律不滚', () => {
  // 手机端重构第 2 批起这条约定在 m/primitives.css 的 phone 层（以前在 mobile.css 第 8 节）
  const css = fs.readFileSync(path.join(CV, 'm', 'primitives.css'), 'utf8');
  const held = new Set();
  postcss.parse(css).walkRules((rule) => {
    let hidden = false;
    rule.each((n) => { if (n.type === 'decl' && n.prop === 'overflow-x' && n.value.trim() === 'hidden') hidden = true; });
    if (!hidden) return;
    for (const sel of rule.selectors) {
      if (!/^\.cv\.m\b/u.test(sel.trim())) continue;
      for (const m of sel.matchAll(/\.([\w-]+)|\[(data-mscroll)\]/gu)) held.add(m[1] || m[2]);
    }
  });
  for (const box of ['data-mscroll', 'nb-scroll', 'tl-page', 'pl-page', 'feed', 'bo-page', 'a-prmob', 'pm-scroll', 'scroll']) assert.ok(held.has(box), `${box} 在手机上没有 overflow-x:hidden`);
});
