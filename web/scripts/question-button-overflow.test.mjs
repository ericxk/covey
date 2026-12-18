// 问题卡长选项提交按钮防溢出回归单测：
// 覆盖 40–80 字中文与无空格长英文/URL 选项的数据保真、首页/看板手机与桌面快速答题提交按钮、
// 对话内单选/多选/多题问题卡选项与提交行，以及全站基础胶囊按钮 .cv .btn 的防溢出约束。
// 跑：npm run test:question-button-overflow
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import * as QF from '../client/src/cv/questionForm.ts';
import { isRecommended, withoutRecommended } from '../client/src/cv/recommended.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', 'client', 'src');
const readSrc = (...parts) => readFileSync(join(SRC, ...parts), 'utf8');

function cssDecls(rel, selector) {
  const out = {};
  postcss.parse(readSrc(...rel.split('/'))).walkRules((rule) => {
    const matched = rule.selectors.some((s) => s.replace(/\s+/gu, ' ').trim() === selector);
    if (!matched) return;
    rule.walkDecls((decl) => {
      out[decl.prop] = decl.value.trim();
    });
  });
  return out;
}

const REAL_LONG_ZH = '原地热扩至 6 台 8×H20，前两榜完结缩回 3 台收尾 ProgramBench（推荐）';
const ULTRA_LONG_ZH = '优先保留当前主干上的三榜基线与全部验证日志，并在两小时内完成六台高配节点原地扩容、灰度复核指标回传与尾榜自动缩容回收后再合入发布流程（推荐）';
const LONG_UNBROKEN_URL = 'https://internal.example.com/deployments/20261218/long-unbroken-artifact-hash-abcdef0123456789/verify';
const LONG_UNBROKEN_TOKEN = 'DEPLOY_PIPELINE_CANARY_CLUSTER_ROLLBACK_CHECKPOINT_20261218_UNBROKEN_IDENTIFIER_V2';

test('40–80 字中文与无空格长英文/URL 选项：去推荐标与单选/多选提交载荷完整保真不静默截尾', () => {
  assert.equal(isRecommended(REAL_LONG_ZH), true);
  assert.equal(isRecommended(ULTRA_LONG_ZH), true);
  assert.equal(isRecommended(LONG_UNBROKEN_URL), false);

  const cleanReal = withoutRecommended(REAL_LONG_ZH);
  const cleanUltra = withoutRecommended(ULTRA_LONG_ZH);
  assert.equal(cleanReal, '原地热扩至 6 台 8×H20，前两榜完结缩回 3 台收尾 ProgramBench');
  assert.ok(Array.from(cleanReal).length >= 35 && Array.from(cleanReal).length <= 45);
  assert.ok(Array.from(cleanUltra).length >= 65 && Array.from(cleanUltra).length <= 80);
  assert.equal(withoutRecommended(LONG_UNBROKEN_URL), LONG_UNBROKEN_URL);
  assert.ok(LONG_UNBROKEN_URL.length >= 80 && !/\s/u.test(LONG_UNBROKEN_URL));
  assert.ok(LONG_UNBROKEN_TOKEN.length >= 75 && !/\s/u.test(LONG_UNBROKEN_TOKEN));

  // 单选问题卡：提交载荷保留原始完整选项值（截断只发生在视觉层）
  const singleQ = {
    token: 'tok-long-single',
    topic_key: 't-long-1',
    state: 'open',
    questions: [{
      id: 'plan',
      header: '算力方案',
      question: '按哪种算力方案继续跑？',
      multiple: false,
      options: [
        { label: REAL_LONG_ZH },
        { label: ULTRA_LONG_ZH },
        { label: LONG_UNBROKEN_URL },
      ],
    }],
  };
  for (const label of [REAL_LONG_ZH, ULTRA_LONG_ZH, LONG_UNBROKEN_URL]) {
    const choiceOf = () => ({ ...QF.NONE_CHOICE, picked: [label] });
    assert.equal(QF.isQuestionFormComplete(singleQ.questions, choiceOf, ''), true);
    const payload = QF.buildAnswerSubmitPayload(singleQ, choiceOf, '');
    assert.deepEqual(payload, {
      token: 'tok-long-single',
      answers: { plan: label },
      note: '',
    });
  }

  // 多选问题卡：同时勾选 80 字中文与无空格长英文/URL 选项，提交载荷按数组原样透传
  const multiSelectQ = {
    token: 'tok-long-multi',
    topic_key: 't-long-2',
    state: 'open',
    questions: [{
      id: 'targets',
      header: '验证项',
      question: '要同时勾选哪些极端验证项？',
      multiple: true,
      options: [
        { label: ULTRA_LONG_ZH },
        { label: LONG_UNBROKEN_URL },
        { label: LONG_UNBROKEN_TOKEN },
      ],
    }],
  };
  const pickedAll = [ULTRA_LONG_ZH, LONG_UNBROKEN_URL, LONG_UNBROKEN_TOKEN];
  const multiChoiceOf = () => ({ ...QF.NONE_CHOICE, picked: pickedAll });
  assert.equal(QF.isQuestionFormComplete(multiSelectQ.questions, multiChoiceOf, ''), true);
  assert.deepEqual(QF.buildAnswerSubmitPayload(multiSelectQ, multiChoiceOf, ''), {
    token: 'tok-long-multi',
    answers: { targets: pickedAll },
    note: '',
  });
});

test('Board.tsx 与 Question.tsx 结构守卫：问题卡按钮文本均包进内层 span、带完整 title，看上下文带 short 防折行', () => {
  const board = readSrc('cv', 'Board.tsx');
  assert.match(
    board,
    /className="btn pri nb-msub"[\s\S]*?title=\{`提交所选：\$\{cleanLabel\(pickedOpt\)\}`\}[\s\S]*?<span className="nb-msub-tx">提交所选：\{cleanLabel\(pickedOpt\)\}<\/span>/u,
    '手机首页/看板快速答题提交按钮 .nb-msub 必须用内层 .nb-msub-tx span 承接单行省略，绝不能把长文本裸放在居中 flex 按钮里',
  );
  assert.match(
    board,
    /className="btn pri nb-mmain"[\s\S]*?<span>按推荐确认<\/span>/u,
    '手机快速确认按钮 .nb-mmain 文本须包进内层 span',
  );
  assert.match(
    board,
    /className="btn sm pri"[\s\S]*?data-testid="board-rec-confirm"[\s\S]*?title=\{`按推荐确认：\$\{cleanLabel\(recOpt\)\}`\}[\s\S]*?<span className="nb-opt-tx">按推荐确认：\{cleanLabel\(recOpt\)\}<\/span>/u,
    '桌面看板快速按推荐确认按钮须包进 .nb-opt-tx span 并保留完整 title',
  );
  assert.match(
    board,
    /className="btn sm" title=\{cleanLabel\(o\)\} disabled=\{quickLocked\} onClick=\{\(\) => answer\(o\.label\)\}>\s*<span className="nb-opt-tx">\{cleanLabel\(o\)\}<\/span>/u,
    '桌面看板快速普通选项按钮须包进 .nb-opt-tx span 并保留完整 title',
  );
  assert.doesNotMatch(
    board,
    /className="nb-ctx-link"(?!\s)/u,
    '看上下文链接须统一带 short 类防窄屏折行或被挤压',
  );
  const ctxMatches = board.match(/className="nb-ctx-link short"/gu) ?? [];
  assert.ok(ctxMatches.length >= 6, '手机与桌面看板各处「看上下文 ›」均应带 nb-ctx-link short');

  const question = readSrc('cv', 'Question.tsx');
  assert.match(
    question,
    /data-testid="question-submit-btn"[\s\S]*?<span>提交回答<\/span>/u,
    '对话内问题卡提交按钮须将文案包进内层 span',
  );
  assert.match(
    question,
    /data-testid="question-skip-all"[\s\S]*?<span>跳过题目，只发补充说明<\/span>/u,
    '多题跳过按钮须将文案包进内层 span',
  );
  assert.match(
    question,
    /className=\{`btn sm q-lesser-btn\$\{on \? ' is-on' : ''\}`\}[\s\S]*?<span>\{label\}<\/span>/u,
    '都不合适自己写 / 不回答此题按钮文案须包进内层 span',
  );
});

test('CSS 防溢出守卫：全站 .btn、手机 .nb-msub/.nb-mopt、桌面 .nb-opts 与对话 .qc/.opt/.qf 严格锁边界', () => {
  // 1. 全站胶囊按钮底座：防撑破父容器但不全局裁剪 ::after 热区
  const baseBtn = cssDecls('cv/base-shell.css', '.cv .btn');
  assert.equal(baseBtn['max-width'], '100%');
  assert.equal(baseBtn['min-width'], '0');
  assert.equal(baseBtn['box-sizing'], 'border-box');
  assert.equal(baseBtn.overflow, undefined, '全局 .cv .btn 不写 overflow: hidden，避免裁剪小尺寸按钮的 ::after 44px 触控扩区');

  const baseBtnSpan = cssDecls('cv/base-shell.css', '.cv .btn > span');
  assert.equal(baseBtnSpan['min-width'], '0');
  assert.equal(baseBtnSpan['max-width'], '100%');
  assert.equal(baseBtnSpan.overflow, 'hidden');
  assert.equal(baseBtnSpan['text-overflow'], 'ellipsis');

  const baseBtnSvg = cssDecls('cv/base-shell.css', '.cv .btn svg');
  assert.equal(baseBtnSvg.flex, 'none');

  // 2. 手机首页/看板问题卡 .nb-mact / .nb-mopt / .nb-msub / .nb-msub-tx
  const mAct = cssDecls('cv/m/board-settings.css', '.cv.m .nb-mact');
  assert.equal(mAct['min-width'], '0');
  assert.equal(mAct['max-width'], '100%');

  const mOpt = cssDecls('cv/m/board-settings.css', '.cv.m .nb-mopt');
  assert.equal(mOpt['min-width'], '0');
  assert.equal(mOpt['max-width'], '100%');
  assert.equal(mOpt['box-sizing'], 'border-box');

  const mOptLabel = cssDecls('cv/m/board-settings.css', '.cv.m .nb-mopt .nb-mol');
  assert.equal(mOptLabel['min-width'], '0');
  assert.equal(mOptLabel['overflow-wrap'], 'anywhere');

  const mSub = cssDecls('cv/m/board-settings.css', '.cv.m .nb-msub');
  assert.equal(mSub.width, '100%');
  assert.equal(mSub['max-width'], '100%');
  assert.equal(mSub['min-width'], '0');
  assert.equal(mSub.height, 'var(--hit)');
  assert.equal(mSub.overflow, 'hidden');

  const mSubTx = cssDecls('cv/m/board-settings.css', '.cv.m .nb-msub-tx');
  assert.equal(mSubTx.display, 'block');
  assert.equal(mSubTx['min-width'], '0');
  assert.equal(mSubTx['max-width'], '100%');
  assert.equal(mSubTx.overflow, 'hidden');
  assert.equal(mSubTx['white-space'], 'nowrap');
  assert.equal(mSubTx['text-overflow'], 'ellipsis');
  assert.equal(mSubTx['line-height'], 'var(--lh-ui)');

  const mActsBtn = cssDecls('cv/m/board-settings.css', '.cv.m .nb-mact .nb-btns .btn');
  assert.equal(mActsBtn['max-width'], '100%');
  assert.equal(mActsBtn['min-width'], '0');
  assert.equal(mActsBtn.overflow, 'hidden');

  const mProj = cssDecls('cv/m/mobile-v4.css', '.cv.m .nb-mact .nb-mproj');
  assert.equal(mProj['white-space'], 'nowrap');
  assert.equal(mProj.overflow, 'hidden');
  assert.equal(mProj['text-overflow'], 'ellipsis');
  assert.equal(mProj['min-width'], '0');

  const mTitle = cssDecls('cv/m/mobile-v4.css', '.cv.m .nb-mtitle');
  assert.equal(mTitle['min-width'], '0');
  assert.equal(mTitle['overflow-wrap'], 'anywhere');

  // 3. 桌面看板快速选项与问题正文：多行换行舒适行高、14px 圆角防裁字、长 URL 断行
  const clamp2 = cssDecls('cv/board-v4.css', '.cv .nb-clamp2');
  assert.equal(clamp2['min-width'], '0');
  assert.equal(clamp2['overflow-wrap'], 'anywhere');

  const dOptsBtn = cssDecls('cv/board-v4.css', '.cv .nb-opts .btn');
  assert.equal(dOptsBtn['min-width'], '0');
  assert.equal(dOptsBtn['max-width'], '100%');
  assert.equal(dOptsBtn['white-space'], 'normal');
  assert.equal(dOptsBtn['overflow-wrap'], 'anywhere');
  assert.equal(dOptsBtn['line-height'], 'var(--lh-sub)');
  assert.equal(dOptsBtn['border-radius'], 'var(--ui-r-card)');

  const dOptsBtnSpan = cssDecls('cv/board-v4.css', '.cv .nb-opts .btn > span');
  assert.equal(dOptsBtnSpan['min-width'], '0');
  assert.equal(dOptsBtnSpan['max-width'], '100%');
  assert.equal(dOptsBtnSpan['white-space'], 'normal');
  assert.equal(dOptsBtnSpan['overflow-wrap'], 'anywhere');

  // 4. 对话内问题卡（桌面 + 手机）：题干、选项正文/描述断长 URL，提交按钮严格限宽
  const qt = cssDecls('cv/chat-v4.css', '.cv .qt');
  assert.equal(qt['min-width'], '0');
  assert.equal(qt['overflow-wrap'], 'anywhere');

  const optBody = cssDecls('cv/chat-v4.css', '.cv .q-opt-body');
  assert.equal(optBody['min-width'], '0');
  assert.equal(optBody['overflow-wrap'], 'anywhere');

  const optDesc = cssDecls('cv/chat-v4.css', '.cv .q-opt-desc');
  assert.equal(optDesc['min-width'], '0');
  assert.equal(optDesc['overflow-wrap'], 'anywhere');

  const qfBtn = cssDecls('cv/chat-v4.css', '.cv .qf .btn');
  assert.equal(qfBtn['max-width'], '100%');
  assert.equal(qfBtn['min-width'], '0');

  const mQfPri = cssDecls('cv/m/conversation.css', '.cv.m .qc .qf .qf-m-pri');
  assert.equal(mQfPri.flex, '1 1 0%');
  assert.equal(mQfPri['min-width'], '0');
  assert.equal(mQfPri['max-width'], '100%');
  assert.equal(mQfPri.overflow, 'hidden');

  // 5. 改动涉及的 CSS 全部落在 @layer 内且不含裸十六进制色值
  for (const rel of [
    'cv/base-shell.css',
    'cv/board-v4.css',
    'cv/chat-v4.css',
    'cv/autonomy.css',
    'cv/m/board-settings.css',
    'cv/m/mobile-v4.css',
    'cv/m/conversation.css',
  ]) {
    const root = postcss.parse(readSrc(...rel.split('/')));
    root.each((node) => {
      if (node.type === 'comment') return;
      assert.equal(node.type, 'atrule', `${rel} 顶层规则必须进 @layer`);
      assert.equal(node.name, 'layer', `${rel} 顶层 at-rule 必须为 @layer`);
    });
    root.walkDecls((decl) => {
      const cleaned = decl.value.replace(/url\([^)]*\)/gu, '');
      assert.doesNotMatch(cleaned, /#[0-9a-f]{3,8}\b/iu, `${rel} 禁止裸十六进制色值：${decl.prop}: ${decl.value}`);
    });
  }
});
