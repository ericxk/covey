// 专项页的标题栏 ⋯ 菜单和时间轴页的精简（T971，用户 11-29 定）：收尾、停止收进 ⋯，不再单独占一行；时间轴页去掉六块折线磁贴，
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
  // 电脑在页签旁、手机在标题行右边（Head 的 right），护栏停住时不画操作菜单（手机可改名时只留改名入口）
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} \/>[\s\S]*?\{halted \? null : <ProjectMenu key=\{p\.key\} p=\{p\} onRename=\{startRename\} \/>\}/u);
  assert.match(page, /<ProjectMenu key=\{p\.key\} p=\{p\} onRename=\{startRename\} \/>/u);
  assert.match(page, /<ProjectTitleEdit p=\{p\}/u);
  assert.match(page, /\{halted \? <HaltBar key=\{p\.key\} p=\{p\} \/> : null\}/u);
  assert.match(page, /import '\.\/projectmenu\.css';/u);
});

test('⋯ 菜单：点外面、按 Esc 收起；里面是收尾、停止（停止先问一句）；能不能点、回执和那一行按钮同一份逻辑；一颗都不能点时不画', () => {
  // ⋯ 菜单搬进了 ProjectOps.tsx（T1171），是那个文件最后一个声明：切到文件末尾（原来切到 V34Bits.tsx 里它后面的定时回看那段）
  const bits = src('ProjectOps.tsx');
  const menu = bits.slice(bits.indexOf('export const ProjectMenu'));
  assert.ok(menu.length > 200);
  assert.match(menu, /useProjectOps\(p, false, false\)/u);
  assert.match(menu, /useFloatingPop\(/u);
  const popHook = src('useFloatingPop.ts');
  assert.match(popHook, /document\.addEventListener\('pointerdown', away, true\)/u);
  assert.match(popHook, /contains\(target\)/u);
  assert.match(popHook, /e\.key === 'Escape'/u);
  assert.match(popHook, /document\.removeEventListener\('keydown', esc\)/u);
  assert.match(menu, /aria-haspopup="menu"/u);
  assert.match(menu, /aria-expanded=\{open\}/u);
  assert.match(menu, /role="menu"/u);
  assert.match(menu, /<b>收尾<\/b>/u);
  assert.match(menu, /<b>停止<\/b>/u);
  assert.match(menu, /onClick=\{\(\) => o\.setAsking\(true\)\}/u); // 停止不直接停
  assert.match(menu, /<StopConfirm p=\{p\} o=\{o\} \/>/u);
  assert.match(menu, /data-testid="project-menu-rename"/u);
  assert.match(menu, /if \(!o\.mayFinish && !o\.mayStop && !o\.mayAgain && !o\.said && !onRename\) return null;/u);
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

test('复盘 · 时间轴直接在简报里（主人 11-29：时间轴和明细都不要再点一下才出来）：没有六块磁贴；标题行是复盘摘要；token 花在哪、预计 vs 实际用时直接展开；没有话题时收成一行', () => {
  const rep = src('ProjectReport.tsx');
  assert.doesNotMatch(rep, /<Tile\b|rtiles|DurValue|label=\{<>/u);
  assert.doesNotMatch(rep, /更多明细|setMore|BackToBrief|返回简报|export default/u);
  assert.match(rep, /export const ProjectTimeline: React\.FC/u);
  // 时间用简报传进来的 now（30 秒一跳），不另起 5 秒的；metrics 包进 useMemo；两块明细上下叠放
  assert.match(rep, /rep: ReportResponse \| undefined; now: number \}> = \(\{ p, topics, lead, rep, now \}\)/u);
  assert.doesNotMatch(rep, /useTick\(5000\)/u);
  assert.match(rep, /const m: ProjectMetrics = useMemo\(\(\) => metrics\(rep, p, topics\), \[rep, p, topics\]\);/u);
  assert.match(rep, /gridTemplateColumns: 'minmax\(0,1fr\)'/u);
  assert.match(rep, /<section className="bo-tl" id=\{TIMELINE_ID\} aria-label="复盘 · 时间轴">/u);
  const tl = rep.slice(rep.indexOf('export const ProjectTimeline'));
  // 标题行：复盘 · 时间轴 + 已历时、找你几次（负责人代答几次）、返工、最长一次等你（哪个话题）+ 等你最久的几次
  for (const w of ['复盘 · 时间轴', '已历时', '找你 <b>{retro.asked}</b> 次', '负责人代答', '返工 <b>{retro.rework}</b>', '最长一次等你', '等你最久的几次 ›']) assert.ok(tl.includes(w), w);
  assert.match(tl, /const retro: Retro \| null = rep \? retroOf\(model\) : null;/u);
  // 摘要在时间轴卡片前面，两块明细在时间轴后面直接画（不包在开关里）
  assert.ok(tl.indexOf('rpt-sum') < tl.indexOf('<b>时间轴</b>'));
  assert.ok(tl.indexOf('<b>时间轴</b>') < tl.indexOf('<TokenTable model='));
  assert.match(tl, /\{rep && model\.rounds\.length \? \(\s*<div className="rgrid bo-tl-more"[^>]*>\s*<TokenTable model=\{model\} desktop=\{desktop\} overs=\{overs\} \/>\s*\{noTopics \? null : <PlanVsActual model=\{model\} sum=\{sum\} \/>\}/u);
  // 没有话题：一行说明，不画空的时间轴卡片
  assert.match(tl, /noTopics \? \(\s*<p className="bo-muted bo-tl-empty">还没有话题/u);
});

test('复盘摘要的数：和简报复盘条同一个 retroOf；开张至今按 waited 写到分钟', () => {
  const lane = (label, lead, waits) => ({ label, lead, waits: waits.map(([s, e]) => ({ s, e, open: false })) });
  const r = O.retroOf({ lanes: [lane('T675', false, [[0, 28 * H]]), lane('负责人', true, [[0, 2 * H]])], questions: [1, 2, 3, 4], leadAnswered: 2, reworks: [1] });
  assert.deepEqual([r.asked, r.byLead, r.rework, r.longest[0]], [4, 2, 1, { sec: 28 * H, who: 'T675' }]);
  assert.equal(O.waited(6 * 86400 + 30 * 60), '6 天');
  assert.equal(O.waited(28 * H), '1 天 4 小时');
});

test('专项页顶部已有对话/简报/记忆页签栏时，二级栏不再重复渲染“查看简报 ›”', () => {
  const page = src('ProjectPage.tsx');
  assert.doesNotMatch(page, /查看简报/u);
  assert.match(page, /前往管家 ›/u);
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} \/>/u);
  assert.match(page, /<ProjectTabs base=\{base\} view=\{view\} mobile \/>/u);
});
