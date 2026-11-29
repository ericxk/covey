// 专项页的标题栏 ⋯ 菜单和时间轴页的精简（T971，主人 11-29 定）：收尾、停止收进 ⋯，不再单独占一行；时间轴页去掉六块折线磁贴，
// 顶上一行复盘摘要（口径同简报底部的复盘条），token 花在哪、预计 vs 实际用时收进默认折叠的「更多明细」。跑：npm run test:projectpage
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as O from '../client/src/cv/briefOne.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (name) => readFileSync(join(CV, name), 'utf8');
const H = 3600;

test('收尾、停止收进标题栏的 ⋯：专项页不再画单独一行的按钮（ProjectOps wrap），护栏停住的专项照旧是停住条', () => {
  const page = src('ProjectPage.tsx');
  assert.doesNotMatch(page, /<ProjectOps [^>]*wrap \/>/u);
  // 电脑在页签旁、手机在标题行右边（Head 的 right），护栏停住时不画 ⋯（停住条上已有继续、收尾）
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} \/>\s*\{halted \? null : <ProjectMenu key=\{p\.key\} p=\{p\} \/>\}/u);
  assert.match(page, /\) : halted \? undefined : \(\s*<ProjectMenu key=\{p\.key\} p=\{p\} \/>/u);
  assert.match(page, /\{halted \? <HaltBar key=\{p\.key\} p=\{p\} \/> : null\}/u);
  assert.match(page, /import '\.\/projectmenu\.css';/u);
});

test('⋯ 菜单：点外面、按 Esc 收起；里面是收尾、停止（停止先问一句）；能不能点、回执和那一行按钮同一份逻辑；一颗都不能点时不画', () => {
  const bits = src('V34Bits.tsx');
  const menu = bits.slice(bits.indexOf('export const ProjectMenu'), bits.indexOf('/* 页面上取消办好的定时回看'));
  assert.ok(menu.length > 200);
  assert.match(menu, /useProjectOps\(p, false, false\)/u);
  assert.match(menu, /document\.addEventListener\('pointerdown', onDown\)/u);
  assert.match(menu, /!box\.current\.contains\(e\.target as Node\)/u);
  assert.match(menu, /e\.key === 'Escape'/u);
  assert.match(menu, /document\.removeEventListener\('keydown', onKey\)/u);
  assert.match(menu, /aria-haspopup="menu"/u);
  assert.match(menu, /aria-expanded=\{open\}/u);
  assert.match(menu, /role="menu"/u);
  assert.match(menu, /<b>收尾<\/b>/u);
  assert.match(menu, /<b>停止<\/b>/u);
  assert.match(menu, /onClick=\{\(\) => o\.setAsking\(true\)\}/u); // 停止不直接停
  assert.match(menu, /<StopConfirm p=\{p\} o=\{o\} \/>/u);
  assert.match(menu, /if \(!o\.mayFinish && !o\.mayStop && !o\.mayAgain && !o\.said\) return null;/u);
  // 菜单收着时办完的，回执用 toast 说
  assert.match(menu, /if \(openNow\.current\) return;/u);
  // 一行按钮（看板的护栏停住卡、停住条）和 ⋯ 用同一个 useProjectOps：条件只写一处
  const ops = bits.slice(bits.indexOf('export const ProjectOps'), bits.indexOf('export const ProjectMenu'));
  assert.match(ops, /useProjectOps\(p, finishOnly, toastDone\)/u);
  assert.equal((bits.match(/canDo\(ops, 'project_finish'\) && canFinish\(p\)/gu) || []).length, 1);
  assert.match(bits, /确认停止/u);
  const css = src('projectmenu.css');
  assert.match(css, /\.cv \.pj-pop\{[^}]*max-width:calc\(100vw - 24px\)/u); // 手机上不超出屏幕
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,6}\b/u); // 颜色都走主题变量
});

test('时间轴页：六块折线磁贴去掉了；顶上一行复盘摘要；token 花在哪、预计 vs 实际用时收进默认折叠的「更多明细」', () => {
  const rep = src('ProjectReport.tsx');
  assert.doesNotMatch(rep, /<Tile\b|rtiles|DurValue|label=\{<>/u);
  assert.match(rep, /<RetroSummary r=\{retro\} age=\{start \? Math\.max\(60, now - start\) : null\} \/>/u);
  assert.match(rep, /const retro: Retro \| null = retroOf\(model\);/u);
  // 摘要在时间轴卡片前面
  assert.ok(rep.indexOf('<RetroSummary r=') < rep.indexOf('<b>时间轴</b>'));
  assert.match(rep, /const \[more, setMore\] = useState<boolean>\(false\);/u);
  assert.match(rep, /aria-expanded=\{more\}/u);
  assert.match(rep, /更多明细（\{noTopics \? 'token 花在哪' : 'token 花在哪 · 预计 vs 实际用时'\}）/u);
  // 两块只在点开以后画
  const fold = rep.slice(rep.indexOf('{more ? ('));
  assert.ok(fold.indexOf('<TokenTable ') > 0 && fold.indexOf('<PlanVsActual ') > 0);
  assert.ok(rep.indexOf('{more ? (') < rep.indexOf('<TokenTable model='));
  // 摘要的几样和简报的复盘条一样：开张至今、找你几次（负责人代答几次）、返工、最长一次等你（哪个话题）
  const sum = rep.slice(rep.indexOf('const RetroSummary'), rep.indexOf('const BackToBrief'));
  for (const w of ['开张至今', '找你 <b>{r.asked}</b> 次', '负责人代答', '返工 <b>{r.rework}</b>', '最长一次等你']) assert.ok(sum.includes(w), w);
});

test('复盘摘要的数：和简报复盘条同一个 retroOf；开张至今按 waited 写到分钟', () => {
  const lane = (label, lead, waits) => ({ label, lead, waits: waits.map(([s, e]) => ({ s, e, open: false })) });
  const r = O.retroOf({ lanes: [lane('T675', false, [[0, 28 * H]]), lane('负责人', true, [[0, 2 * H]])], questions: [1, 2, 3, 4], leadAnswered: 2, reworks: [1] });
  assert.deepEqual([r.asked, r.byLead, r.rework, r.longest[0]], [4, 2, 1, { sec: 28 * H, who: 'T675' }]);
  assert.equal(O.waited(6 * 86400 + 30 * 60), '6 天');
  assert.equal(O.waited(28 * H), '1 天 4 小时');
});
