// 跨专项直连对象标签：后端字段白名单、折叠留痕、移交/插话展开与真实回答组件渲染。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import postcss from 'postcss';
import ts from 'typescript';
import { crossProjectLabel } from '../client/src/cv/crossProject.ts';
import { saidLabel } from '../client/src/cv/topicText.ts';
import { crossProjectOf } from '../server/modules/workbench/workbench.shapes.ts';
import { turnView } from '../server/modules/workbench/workbench.snapshot.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '../client/src');

function loadTsx(rel, stubs = {}) {
  const source = fs.readFileSync(path.join(SRC, rel), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React, esModuleInterop: true },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    if (id.endsWith('.css')) return {};
    return new Proxy({}, { get(_t, prop) {
      if (prop === '__esModule') return true;
      if (prop === 'default') return () => null;
      return () => null;
    } });
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports;
}

const baseTurn = (extra = {}) => ({
  key: 'lead-b:2', seq: 2, role: 'agent', status: 'done', body: '结论：接口按现有契约返回，不改其他通知策略。',
  job_id: '42', started_at: 1700000000, ended_at: 1700000045, artifacts: [], ...extra,
});
const ask = (extra = {}) => ({ kind: 'ask', source_project_name: 'Covey 产品与体验', source_project_id: 'p-source',
  owner_present: false, internal: true, returned: true, ...extra });

test('对象标签只读结构化字段：内部征询、等待拍板、插话和移交各说各的，并拆分主体与去向状态防孤立折行', () => {
  const doneAsk = crossProjectLabel(baseTurn({ cross_project: ask() }));
  assert.equal(doneAsk.summary, '来自「Covey 产品与体验」征询 → 已交回');
  assert.equal(doneAsk.lead, '来自「Covey 产品与体验」征询');
  assert.equal(doneAsk.status, '已交回');
  assert.equal(crossProjectLabel(baseTurn({ cross_project: ask({ returned: false }) })).summary, '来自「Covey 产品与体验」征询 → 正在答复');
  assert.equal(crossProjectLabel(baseTurn({ status: 'waiting_user', cross_project: ask({ returned: false }) })).summary,
    '来自「Covey 产品与体验」征询 → 等你拍板');
  const interrupted = crossProjectLabel(baseTurn({ cross_project: ask({ owner_present: true, internal: false }) }));
  assert.equal(interrupted.summary, '答复「Covey 产品与体验」征询 · 你已插话');
  assert.equal(interrupted.status, undefined);
  assert.equal(interrupted.internal, false);
  const handover = crossProjectLabel(baseTurn({ cross_project: { kind: 'handover', source_project_name: '算力配额', owner_present: false } }));
  assert.equal(handover.summary, '接手「算力配额」移交');
  assert.equal(handover.status, undefined);
  assert.equal(handover.internal, false);
  assert.equal(crossProjectLabel(baseTurn()), null);
});

test('跨专项来信气泡标题标明「跨专项来信 · 来源专项名」，普通负责人转话维持「负责人说」', () => {
  assert.equal(
    saidLabel({ by: 'lead', role: 'owner', body: '↪ 征询', cross_project: ask() }, false),
    '跨专项来信 · Covey 产品与体验',
  );
  assert.equal(
    saidLabel({ by: 'lead', role: 'owner', body: '↪ 移交', cross_project: { kind: 'handover', source_project_name: '算力配额', owner_present: false } }, false),
    '跨专项来信 · 算力配额',
  );
  assert.equal(
    saidLabel({ by: 'lead', role: 'owner', body: '请排查这个接口' }, false),
    '负责人说',
  );
});

test('网页服务端白名单透传并拦截脏字段，turnView 不丢对象标签', () => {
  assert.deepEqual(crossProjectOf(ask({ extra: 'drop' })), ask());
  assert.equal(crossProjectOf(ask({ kind: 'unknown' })), undefined);
  assert.equal(crossProjectOf(ask({ owner_present: 'no' })), undefined);
  const view = turnView({ ...baseTurn(), data: { ...baseTurn(), cross_project: ask() } });
  assert.deepEqual(view.cross_project, ask());
  assert.equal(turnView({ ...baseTurn(), data: baseTurn() }).cross_project, undefined);
});

test('真实 AgentTurn：内部征询默认折叠且拆分状态防孤立折行，展开后气泡内不再重复渲染来源首行；移交和插话展开正文且保留对象行', () => {
  const makeMod = (foldOpen = false) => loadTsx('cv/chatTurn.tsx', {
    react: { ...React, default: React },
    'react-router-dom': { Link: ({ children }) => React.createElement('a', null, children) },
    'lucide-react': new Proxy({}, { get: (_t, prop) => prop === '__esModule' ? true : () => null }),
    '@/components/ui/logic': { AUTO_FOLD_MS: 2600, prefersReducedMotion: () => true },
    '@/components/ui/motion': { Fold: ({ children }) => React.createElement('div', null, children) },
    '@client/src/hooks/use-breakpoint': { useIsDesktop: () => true },
    '@client/src/data/pendingOps': { hasActiveStopForTurn: () => false },
    '@client/src/hooks/use-workbench': { useSnapshotLive: () => true, useWebOps: () => undefined },
    './foldMemory': { useFold: (key, initial) => [key.startsWith('cross|') ? foldOpen : initial, () => {}] },
    './ReplyVariant': { useReplyVariant: (t) => ({ activeBody: t.body, hasDual: false, setShowPlain: () => {} }), ReplyVariantBar: () => null },
    './answerBrief': { answerBrief: () => null, routeBreaks: (s) => s },
    './Md': { Md: ({ body }) => React.createElement('div', { 'data-testid': 'answer-body' }, body) },
    './canvasCtx': { TurnCanvasCtx: React.createContext(null) },
    './ui': { useTick: () => 0, Pill: () => null },
    './format': { shortWhen: () => '15:24', fmtDur: () => '' },
    './lib': { turnStats: () => null },
    './topicText': { isAnswerBody: () => false, shownText: (t) => t.body, quotePreview: () => null, saidLabel },
    './topicSelectors': { isFailedTurn: () => false, isOutboxFailed: () => false },
    './topicSlot': { isHlMatch: () => false },
    './recallState': { isStoppedTemplateTurn: () => false },
    '@client/src/lib/conv-store': { useLocalImages: () => [] },
    './crossProject': { crossProjectLabel },
  });
  const mod = makeMod(false);
  const collapsed = renderToStaticMarkup(React.createElement(mod.AgentTurn, {
    turn: baseTurn({ cross_project: ask() }), who: '负责人', hl: false, collapsed: true,
  }));
  assert.match(collapsed, /cross-project-fold/u);
  assert.match(collapsed, /aria-expanded="false"/u);
  assert.match(collapsed, /class="cross-turn-lead">来自「Covey 产品与体验」征询<\/span>/u);
  assert.match(collapsed, /class="cross-turn-status short">→ 已交回<\/span>/u);
  assert.doesNotMatch(collapsed, /answer-body/u);

  const expandedMod = makeMod(true);
  const expanded = renderToStaticMarkup(React.createElement(expandedMod.AgentTurn, {
    turn: baseTurn({ cross_project: ask() }), who: '负责人', hl: false, collapsed: true,
  }));
  assert.match(expanded, /aria-expanded="true"/u);
  assert.match(expanded, /answer-body/u);
  assert.doesNotMatch(expanded, /data-testid="cross-project-source"/u, '折叠条展开后气泡首行不得重复渲染来源句');

  const ownerHtml = renderToStaticMarkup(React.createElement(mod.OwnerBubble, {
    o: { ...baseTurn({ role: 'owner', by: 'lead', body: '投递对象怎么标？', cross_project: ask() }) },
  }));
  assert.match(ownerHtml, /跨专项来信 · Covey 产品与体验/u);
  assert.doesNotMatch(ownerHtml, /负责人说/u);

  for (const cross of [ask({ owner_present: true, internal: false }), { kind: 'handover', source_project_name: '算力配额', owner_present: false }]) {
    const html = renderToStaticMarkup(React.createElement(mod.AgentTurn, {
      turn: baseTurn({ cross_project: cross }), who: '负责人', hl: false, collapsed: Boolean(cross.internal),
    }));
    assert.match(html, /cross-project-source/u);
    assert.match(html, /answer-body/u);
    assert.doesNotMatch(html, /同步进展/u);
  }
});

test('折叠控件可点、手机 44px、长对象名换行且深浅色只用语义令牌', () => {
  const css = fs.readFileSync(path.join(SRC, 'cv/cross-turn.css'), 'utf8');
  const root = postcss.parse(css);
  let desktop = false; let phone = false; let wrapping = false;
  root.walkRules((rule) => {
    const layer = rule.parent?.type === 'atrule' ? rule.parent.params : '';
    if (rule.selector === '.cv .cross-turn-toggle' && layer === 'ui') desktop = true;
    if (rule.selector === '.cv.m .cross-turn-toggle' && layer === 'phone' && rule.nodes.some((d) => d.prop === 'min-height' && d.value === 'var(--hit)')) phone = true;
    if (rule.selector === '.cv .cross-turn-summary' && rule.nodes.some((d) => d.prop === 'overflow-wrap' && d.value === 'anywhere')) wrapping = true;
  });
  assert.ok(desktop && phone && wrapping);
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u);
  const chat = fs.readFileSync(path.join(SRC, 'cv/chatTurn.tsx'), 'utf8');
  assert.match(chat, /onClick=\{\(\) => setCrossOpen\(!crossOpen\)\}/u);
  assert.match(chat, /aria-expanded=\{crossOpen\}/u);
  assert.match(fs.readFileSync(path.join(SRC, 'cv/Conversation.tsx'), 'utf8'), /collapsed=\{Boolean\(ag\.cross_project\?\.internal\)\}/u);
});
