// 更早话题与外部直答话题自动载入（topic_fetch）状态机单测：覆盖自动载入、离线提示、总超时保护、标题提示与快照裁剪豁免。
// 跑：npm run test:archive-fetch
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as AF from '../client/src/cv/archiveFetchState.ts';
import * as K from '../client/src/cv/opTrack.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

test('打开更早话题直接自动载入：无手动取回按钮，不出现回执/同步/本机/保留 7 天说法，支持旧版降级', () => {
  const checking = AF.resolveArchiveFetchView({
    opsReady: false,
    able: false,
    origin: 'direct',
    state: { requested: true, startedAt: null, doneAt: null, result: null },
    now: 1000,
  });
  assert.equal(checking.stage, 'checking');
  assert.equal(checking.title, '正在载入对话…');
  assert.equal(checking.primaryAction, null);
  assert.equal(checking.busy, true);
  assert.equal(checking.showBoardLink, true);
  assert.equal(checking.showSearchLink, false);

  const unsupported = AF.resolveArchiveFetchView({
    opsReady: true,
    able: false,
    origin: 'direct',
    state: { requested: true, startedAt: null, doneAt: null, result: null },
    now: 1000,
  });
  assert.equal(unsupported.stage, 'unsupported');
  assert.equal(unsupported.primaryAction, null);
  assert.match(unsupported.detail, /升级 Covey/u);

  const requesting = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: false, startedAt: 1000, doneAt: null, result: null },
    now: 2000,
  });
  assert.equal(requesting.stage, 'requesting');
  assert.equal(requesting.title, '正在载入对话…');
  assert.equal(requesting.primaryAction, null);
  assert.equal(requesting.busy, true);
  assert.doesNotMatch(`${requesting.title} ${requesting.detail}`, /取回|回执|同步|本机|保留 7 天|超过 30 天|归档/u);
});

test('机器离线/超时、请求未发出与载入失败严格区分，且均不含旧术语', () => {
  const receiptTimeout = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'timeout', message: '' } },
    now: 31_000,
  });
  assert.equal(receiptTimeout.stage, 'receipt_timeout');
  assert.equal(receiptTimeout.tone, 'warn');
  assert.equal(receiptTimeout.title, '运行 Covey 的机器现在连不上，对话暂时打不开');
  assert.doesNotMatch(receiptTimeout.detail, /请求没发出去|开发机|回执|取回|本机/u);
  assert.equal(receiptTimeout.primaryAction, 'retry');
  assert.equal(receiptTimeout.primaryLabel, '再试一次');
  assert.equal(receiptTimeout.showBoardLink, true);
  assert.equal(receiptTimeout.showSearchLink, false);

  const unsent = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'unsent', message: 'Network Error' } },
    now: 2000,
  });
  assert.equal(unsent.stage, 'unsent');
  assert.equal(unsent.tone, 'error');
  assert.equal(unsent.title, '暂时连不上网页服务');
  assert.match(unsent.detail, /Network Error/u);
  assert.equal(unsent.primaryAction, 'retry');

  const failed = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 1000, doneAt: null, result: { phase: 'failed', message: '找不到这个话题的记录' } },
    now: 2000,
  });
  assert.equal(failed.stage, 'failed');
  assert.equal(failed.title, '对话暂时打不开');
  assert.match(failed.detail, /找不到这个话题的记录/u);
  assert.equal(failed.primaryAction, 'retry');
});

test('done 阶段总超时保护：窗口内显示正在载入对话，超时显示机器连不上并允许重试', () => {
  const syncing = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 0, doneAt: 1000, result: { phase: 'done', message: '' } },
    now: 6000,
  });
  assert.equal(syncing.stage, 'syncing');
  assert.equal(syncing.title, '正在载入对话…');
  assert.equal(syncing.busy, true);
  assert.equal(syncing.primaryAction, null);
  assert.doesNotMatch(`${syncing.title} ${syncing.detail}`, /回执|同步|本机|保留 7 天|取回/u);

  assert.equal(AF.remainingSyncTimeoutMs(0, 1000, 26_000), 0);
  const timedOut = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 0, doneAt: 1000, result: { phase: 'done', message: '' } },
    now: 26_000,
  });
  assert.equal(timedOut.stage, 'sync_timeout');
  assert.equal(timedOut.busy, false);
  assert.equal(timedOut.title, '运行 Covey 的机器现在连不上，对话暂时打不开');
  assert.equal(timedOut.primaryAction, 'retry');

  // 第 28 秒才收到 done：总超时硬上限 45 秒约束剩余窗口为 17 秒
  assert.equal(AF.remainingSyncTimeoutMs(0, 28_000, 28_000), 17_000);
  assert.equal(AF.remainingSyncTimeoutMs(0, 28_000, 45_000), 0);
  const totalCapped = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'chat',
    state: { requested: true, startedAt: 0, doneAt: 28_000, result: { phase: 'done', message: '' } },
    now: 45_000,
  });
  assert.equal(totalCapped.stage, 'sync_timeout');
  assert.equal(totalCapped.title, '运行 Covey 的机器现在连不上，对话暂时打不开');

  // 请求阶段极端失联兜底：超过总超时上限自动停止加载
  const stuckReq = AF.resolveArchiveFetchView({
    opsReady: true,
    able: true,
    origin: 'direct',
    state: { requested: true, startedAt: 0, doneAt: null, result: null },
    now: AF.ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
  });
  assert.equal(stuckReq.stage, 'receipt_timeout');
  assert.equal(stuckReq.primaryAction, 'retry');
  assert.doesNotMatch(stuckReq.detail, /开发机/u);
});

test('路由提示解析、dataset 透传、页签标题格式化（无归档/未同步说法）与记忆缓存', () => {
  assert.deepEqual(AF.parseTopicHint({ topicHint: { number: 128, title: '  更早话题标题  ' } }), { number: 128, title: '更早话题标题' });
  assert.deepEqual(AF.parseTopicHint({ topicHint: { number: -1, title: '仅标题' } }), { number: null, title: '仅标题' });
  assert.equal(AF.parseTopicHint(null), null);
  assert.equal(AF.parseTopicHint({ topicHint: {} }), null);

  assert.deepEqual(
    AF.parseTopicHintFromDataset({ topicNumber: '142', topicTitle: '  排查演练  ' }),
    { number: 142, title: '排查演练' },
  );
  assert.deepEqual(
    AF.parseTopicHintFromDataset({ topicNumber: '0', topicTitle: '无编号话题' }),
    { number: null, title: '无编号话题' },
  );
  assert.equal(AF.parseTopicHintFromDataset({}), null);

  assert.equal(AF.formatUnsyncedTabTitle({ number: 142, title: '排查演练' }), 'T142 排查演练');
  assert.equal(AF.formatUnsyncedTabTitle({ number: 142, title: '' }), 'T142');
  assert.equal(AF.formatUnsyncedTabTitle({ number: null, title: '排查演练' }), '排查演练');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'direct'), '话题');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'search'), '话题');
  assert.equal(AF.formatUnsyncedTabTitle(null, 'chat'), '直答话题');

  AF.clearRememberedTopicHints();
  AF.rememberTopicHint('b2c3d4e5', { number: 142, title: '排查演练' });
  assert.deepEqual(AF.readTopicHint('b2c3d4e5'), { number: 142, title: '排查演练' });
  assert.equal(AF.readTopicHint('unknown'), null);
  AF.clearRememberedTopicHints();

  const preserved = AF.collectPreservedTopicKeys('/topics/t-old', new Set(['t-split-old']), new Set(['t-fetching']));
  assert.deepEqual([...preserved].sort(), ['t-fetching', 't-old', 't-split-old']);

  const fromBoard = AF.collectPreservedTopicKeys('/', new Set(), new Set());
  assert.equal(fromBoard.size, 0);
});

test('opTrack 的 topic_fetch 计划只跟轻量快照、入库后补拉轮次并设长跟取窗口', () => {
  const plan = K.pullPlan({ kind: 'topic_fetch', topic_key: 't-old', payload: {} });
  assert.deepEqual(plan.all.map(K.pullId), ['snapshot']);
  assert.deepEqual(plan.follow.map(K.pullId), ['snapshot']);
  assert.deepEqual((plan.done ?? []).map(K.pullId), ['turns:t-old']);
  assert.equal(K.settleMs('topic_fetch'), 20_000);

  const exp = K.expectation({ op_id: 'op1', kind: 'topic_fetch', topic_key: 't-old', payload: {} }, new Set());
  assert.ok(exp);
  assert.equal(exp({ snap: { topics: [{ key: 't-other' }], questions: [] } }), false);
  assert.equal(exp({ snap: { topics: [{ key: 't-old' }], questions: [] } }), true);
});

test('关键接入检查：点开老话题自动载入、无手动取回按钮、页签友好标题与返回看板清签', () => {
  const topicSrc = read('cv/TopicPage.tsx');
  assert.doesNotMatch(topicSrc, /<Navigate\s+to="\/"\s+replace/u);
  assert.doesNotMatch(topicSrc, /<PaneRedirect\s+to="\/"\s+replace/u);
  assert.ok(topicSrc.includes('clearTopicFetchSession('), 'TopicPage 话题落库后须同步清理载入会话');
  assert.doesNotMatch(topicSrc, /auto=\{false\}/u, '老话题点开自动载入，不再停在手动按钮');

  const arfSrc = read('cv/ArchiveFetch.tsx');
  assert.ok(arfSrc.includes('setWorkTabTitle('), 'ArchiveFetch 须设置友好页签标题避免裸露十六进制 key');
  assert.ok(arfSrc.includes('closePaneTab('), 'ArchiveFetch 点返回看板后须清理页签');
  assert.ok(arfSrc.includes('usePaneActive('), 'ArchiveFetch 须只在可见窗格登记挂载豁免');
  assert.doesNotMatch(arfSrc, /archive-fetch-btn|取回话题/u, '移除手动取回话题按钮');

  const shellSrc = read('cv/Shell.tsx');
  assert.ok(shellSrc.includes('collectPreservedTopicKeys('));
  assert.ok(shellSrc.includes('parseTopicHintFromDataset('), 'Shell Alt+点击分屏须透传编号与标题');

  const turnsSrc = read('hooks/use-turns.ts');
  assert.ok(turnsSrc.includes('isNotFoundError('));
});
