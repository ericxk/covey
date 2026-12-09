// 产物页内预览（16 份 LRU 缓存、路由编解码、4 类渲染解析器、入口接线与安全防线）单测。跑：npm run test:artifact-preview
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as DocRoute from '../client/src/cv/docRoute.ts';
import * as DocCache from '../client/src/cv/docCache.ts';
import * as Model from '../client/src/cv/artifactModel.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

const HEX_A = 'a1b2c3d4e5f60718293a4b5c';
const HEX_B = '11223344556677889900aabb';

test('路由与旧轮同名兜底：24 位 key 直编，缺 key 以 name: 区分且展示真实文件名', () => {
  assert.equal(DocRoute.artifactRefKey({ name: 'report.md', key: HEX_A }), HEX_A);
  assert.equal(DocRoute.artifactRefKey({ name: 'report.md' }), 'name:report.md');
  assert.deepEqual(DocRoute.parseArtifactRef(HEX_A), { by: 'key', key: HEX_A });
  assert.deepEqual(DocRoute.parseArtifactRef('name:report.md'), { by: 'name', name: 'report.md' });
  assert.deepEqual(DocRoute.parseArtifactRef('legacy.log'), { by: 'name', name: 'legacy.log' });

  const pathByName = DocRoute.artifactDocPath('topic-1', '42', DocRoute.artifactRefKey({ name: 'legacy.log' }));
  const parsed = DocRoute.parseDocRoute(pathByName);
  assert.deepEqual(parsed, {
    docKind: 'artifact',
    topicKey: 'topic-1',
    jobId: '42',
    artifactKey: 'name:legacy.log',
    key: 'artifact/topic-1/42/name:legacy.log',
  });
  const meta = DocRoute.resolveDocDisplayMeta(parsed.key, undefined);
  assert.equal(meta.title, 'legacy.log');
  assert.equal(meta.docKind, 'artifact');
});

test('能力判定：旧 Bridge 缺 artifact_fetch 自动回退原链；新 Bridge 无 link 有 key 或旧轮同名均可页内预览', () => {
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', undefined), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', ['say', 'steps_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, '12', ['artifact_fetch']), true);
  assert.equal(Model.canPreviewArtifact({ name: 'legacy.md' }, '12', ['artifact_fetch']), true);
  assert.equal(Model.canPreviewArtifact({ name: 'bad/path.md' }, '12', ['artifact_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, 'not-a-job', ['artifact_fetch']), false);
  assert.equal(Model.canPreviewArtifact({ name: 'a.md', key: HEX_A }, null, ['artifact_fetch']), false);
});

test('16 份模块级 LRU 缓存：超上限淘汰最久未用，分片与下载缓存互不覆盖，切账号同步清空', () => {
  DocCache.setNoteDocCacheScope('siteA:user1');
  DocCache.clearArtifactDocCache();

  for (let i = 0; i < 18; i += 1) {
    const k = i.toString(16).padStart(24, '0');
    DocCache.setCachedArtifactResult('t1', '7', k, {
      kind: 'text',
      key: k,
      name: `file-${i}.md`,
      ext: '.md',
      size: 100 + i,
      text: `# Heading ${i}`,
      encoding: 'utf-8',
      truncated: false,
      slice: 'full',
      shown_bytes: 12,
    });
  }
  assert.equal(DocCache.getArtifactDocCacheSize(), DocCache.ARTIFACT_DOC_LRU_MAX);
  assert.equal(DocCache.getArtifactDocCacheSize(), 16);
  assert.equal(DocCache.getCachedArtifactDoc('t1', '7', '0'.padStart(24, '0')), undefined, '最早写入的条目应被淘汰');
  assert.ok(DocCache.getCachedArtifactDoc('t1', '7', (17).toString(16).padStart(24, '0')), '最新条目应保留');

  // 文本分片缓存与下载缓存互不覆盖
  DocCache.setCachedArtifactResult('t1', '9', HEX_B, {
    kind: 'text',
    key: HEX_B,
    name: 'eval.log',
    ext: '.log',
    size: 8 * 1024 * 1024,
    text: 'tail line',
    encoding: 'utf-8',
    truncated: true,
    slice: 'tail',
    shown_bytes: 512 * 1024,
  });
  DocCache.setCachedArtifactResult('t1', '9', HEX_B, {
    kind: 'text',
    key: HEX_B,
    name: 'eval.log',
    ext: '.log',
    size: 8 * 1024 * 1024,
    text: 'head line',
    encoding: 'utf-8',
    truncated: true,
    slice: 'head',
    shown_bytes: 512 * 1024,
  });
  DocCache.setCachedArtifactDownload('t1', '9', HEX_B, {
    kind: 'file',
    key: HEX_B,
    name: 'eval.log',
    ext: '.log',
    size: 8 * 1024 * 1024,
    file_id: 'abcdef0123456789',
    mime: 'text/plain',
  });
  const afterDl = DocCache.getCachedArtifactDoc('t1', '9', HEX_B);
  assert.equal(afterDl?.result?.kind, 'text', '缓存完整下载 file_id 不得覆写正在展示的文本预览');
  assert.equal(afterDl?.downloadFile?.file_id, 'abcdef0123456789');
  const switched = DocCache.setCachedArtifactActiveSlice('t1', '9', HEX_B, 'tail');
  assert.equal(switched?.result?.kind === 'text' ? switched.result.text : '', 'tail line');

  // 切换站点/账号前缀时清空产物缓存与元数据，防止串台
  DocCache.setNoteDocCacheScope('siteA:user2');
  assert.equal(DocCache.getArtifactDocCacheSize(), 0);
  assert.equal(DocCache.getArtifactMeta(DocRoute.artifactDocKey('t1', '9', HEX_B)), undefined);
  DocCache.setNoteDocCacheScope('default');
});

test('渲染器分类与 SVG 源码安全不变量：.svg 强制走 svg-source，绝不当图片或内联 HTML', () => {
  assert.equal(Model.classifyArtifactRenderer('report.md'), 'markdown');
  assert.equal(Model.classifyArtifactRenderer('fix.patch'), 'diff');
  assert.equal(Model.classifyArtifactRenderer('change.diff'), 'diff');
  assert.equal(Model.classifyArtifactRenderer('eval_run.log'), 'log');
  assert.equal(Model.classifyArtifactRenderer('metrics.json'), 'json');
  assert.equal(Model.classifyArtifactRenderer('worker.py'), 'code');
  assert.equal(Model.classifyArtifactRenderer('diagram.svg'), 'svg-source');
  assert.equal(Model.classifyArtifactRenderer('logo.SVG', '.SVG'), 'svg-source');
  assert.equal(Model.highlightLangForExt('.svg'), 'xml');
  assert.equal(Model.highlightLangForExt('.ts'), 'typescript');
  assert.equal(Model.artifactIconKind('diagram.svg'), 'code');
});

test('Unified Diff 解析：多文件树、增删行统计、重命名、二进制与双列行号准确', () => {
  const patch = [
    'From deadbeef Mon Sep 17 00:00:00 2001',
    'Subject: [PATCH] add helper',
    '',
    'diff --git a/src/foo.ts b/src/foo.ts',
    'index 1111111..2222222 100644',
    '--- a/src/foo.ts',
    '+++ b/src/foo.ts',
    '@@ -10,3 +10,4 @@ export function foo() {',
    ' const a = 1;',
    '-const b = 2;',
    '+const b = 3;',
    '+const c = 4;',
    ' return a + b;',
    'diff --git a/src/new.py b/src/new.py',
    'new file mode 100644',
    '--- /dev/null',
    '+++ b/src/new.py',
    '@@ -0,0 +1,2 @@',
    '+print("hi")',
    '+print("ok")',
    'diff --git a/assets/icon.png b/assets/icon.png',
    'Binary files a/assets/icon.png and b/assets/icon.png differ',
  ].join('\n');

  const parsed = Model.parseUnifiedDiff(patch);
  assert.equal(parsed.files.length, 3);
  assert.equal(parsed.totalAdded, 4);
  assert.equal(parsed.totalDeleted, 1);
  assert.ok(parsed.preamble.length >= 2);

  const foo = parsed.files[0];
  assert.equal(foo.path, 'src/foo.ts');
  assert.equal(foo.status, 'modified');
  assert.equal(foo.added, 2);
  assert.equal(foo.deleted, 1);
  const delLine = foo.lines.find((l) => l.kind === 'del');
  const addLines = foo.lines.filter((l) => l.kind === 'add');
  assert.equal(delLine?.oldNum, 11);
  assert.equal(delLine?.newNum, null);
  assert.deepEqual(addLines.map((l) => l.newNum), [11, 12]);

  assert.equal(parsed.files[1].status, 'added');
  assert.equal(parsed.files[2].status, 'binary');
});

test('Log 解析与只看 ERROR 筛选：保留紧跟的 Traceback 堆栈续行，过滤无关 INFO', () => {
  const log = [
    '2026-12-10 01:00:00 INFO starting eval',
    '2026-12-10 01:00:01 WARN slow disk',
    '2026-12-10 01:00:02 ERROR task failed',
    '  File "run.py", line 42, in main',
    '    raise RuntimeError("boom")',
    'RuntimeError: boom',
    '2026-12-10 01:00:03 INFO cleanup done',
  ].join('\n');
  const parsed = Model.parseLogLines(log);
  assert.equal(parsed.lines.length, 7);
  assert.equal(parsed.errorCount, 1);
  assert.equal(parsed.warnCount, 1);
  const errOnly = Model.filterErrorLogLines(parsed.lines);
  assert.deepEqual(errOnly.map((l) => l.num), [3, 4, 5, 6]);

  // 含普通缩进源码行（非 raise/at）与 TimeoutError 结尾的多行 Python 堆栈也必须完整保留
  const pyLog = Model.parseLogLines([
    '2026-12-10 02:58:15 INFO  starting batch',
    '2026-12-10 02:58:19 ERROR [verifier] case_042 timed out',
    '  File "/workspace/eval/runner.py", line 184, in execute_case',
    '    result = sandbox.wait(timeout=15)',
    'TimeoutError: sandbox-node-2 did not respond within 15s',
    '2026-12-10 02:58:21 INFO  retrying case_042',
  ].join('\n'));
  const pyErr = Model.filterErrorLogLines(pyLog.lines);
  assert.deepEqual(pyErr.map((l) => l.num), [2, 3, 4, 5]);
});

test('JSON 解析、>512 KiB 截断区间、划词引用与降级原因文案', () => {
  const okJson = Model.tryParseJsonDocument('{"a":1,"b":[true,null]}', false, '.json');
  assert.equal(okJson.ok, true);
  assert.equal(Model.tryParseJsonDocument('{"a":1', true, '.json').ok, false);
  assert.equal(Model.tryParseJsonDocument('{"a":1}\n{"a":2}', false, '.jsonl').ok, false);

  const tailInfo = Model.formatArtifactSliceInfo({
    size: 8 * 1024 * 1024,
    shown_bytes: 512 * 1024,
    slice: 'tail',
    truncated: true,
  });
  assert.match(tailInfo.headline, /8\.0 MB/u);
  assert.match(tailInfo.headline, /末尾 512 KB/u);

  const headInfo = Model.formatArtifactSliceInfo({
    size: 2 * 1024 * 1024,
    shown_bytes: 512 * 1024,
    slice: 'head',
    truncated: true,
  });
  assert.match(headInfo.headline, /开头 512 KB/u);
  assert.match(headInfo.headline, /0 B – 512 KB/u);

  const quote = Model.buildArtifactQuoteSnippet({
    name: 'report.md',
    text: '第一行\n第二行',
    link: 'https://feishu.cn/file/abc',
  });
  assert.match(quote, /\[`report\.md`\]\(https:\/\/feishu\.cn\/file\/abc\)/u);
  assert.match(quote, /> 第一行\n> 第二行/u);

  const tooLarge = Model.describeArtifactFallback('too_large', '超过 20 MB');
  assert.equal(tooLarge.canRetry, false);
  assert.equal(tooLarge.detail, '超过 20 MB');
  assert.equal(Model.describeArtifactFallback('timeout').canRetry, true);
  assert.equal(Model.describeArtifactFallback('offline').canRetry, true);
  assert.equal(Model.describeArtifactFallback('denied').canRetry, false);
});

test('接线与安全静态防线：Conversation 回执过滤、DocTabPage 替换、入口与 SVG 安全护栏', () => {
  const conv = readCv('Conversation.tsx');
  assert.match(conv, /o\.kind !== 'artifact_fetch'/u, 'Conversation recentOps 必须过滤 artifact_fetch 防冒回执气泡');

  const docPage = readCv('DocTabPage.tsx');
  assert.match(docPage, /<ArtifactDocView\b/u, 'DocTabPage 须用 ArtifactDocView 替换占位页');
  assert.doesNotMatch(docPage, /doc-artifact-placeholder/u, 'DocTabPage 不得残留占位标记');

  const foot = readCv('AnswerFoot.tsx');
  assert.match(foot, /canPreviewArtifact\(/u, 'AnswerFoot 须按 canDo(artifact_fetch) 能力分流');
  assert.match(foot, /openArtifactPreview\(/u, 'AnswerFoot 单击须开顶部临时预览签');
  assert.match(foot, /openArtifactInSplit\(/u, 'AnswerFoot 须支持右侧分屏打开');
  assert.match(foot, /e\.metaKey \|\| e\.altKey/u, 'AnswerFoot 须支持 Cmd/Alt + 点击右侧分屏');
  assert.match(foot, /data-testid="artifact-split-btn"/u);
  assert.match(foot, /data-testid="artifact-feishu-link"/u);

  const overview = readCv('TopicOverview.tsx');
  assert.match(overview, /canPreviewArtifact\(/u, 'TopicOverview FilesPanel 须接入同一页内预览');
  assert.match(overview, /openArtifactPreview\(/u);
  assert.match(overview, /openArtifactInSplit\(/u);

  const renderers = readCv('ArtifactRenderers.tsx');
  assert.doesNotMatch(renderers, /dangerouslySetInnerHTML/u, '产物渲染器严禁使用 dangerouslySetInnerHTML');
  assert.match(renderers, /looksSvg/u, 'ArtifactImageView 须对 .svg 做纵深防线拦截');

  const css = readCv('artifacts.css');
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'artifacts.css 严禁写裸十六进制色值');
  assert.match(css, /@layer ui\s*\{/u, 'artifacts.css 样式须归入 @layer');
});
