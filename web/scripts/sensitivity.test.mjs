// 点了就有反馈、主线程让路（T1081 灵敏度根治）：预取队列、导航去向、编号表、草稿、轻输入框的 @、接线。纯函数和小仓库，不起浏览器。
// 跑：npm run test:sensitivity
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createPrefetchQueue } from '../client/src/lib/prefetchQueue.ts';
import { topicSig, syncTopicIndex, useTopicIndexStore } from '../client/src/lib/topicIndex.ts';
import * as N from '../client/src/lib/navIntent.ts';
import { fromLite, liteText, mentionsIn, mentionToken, plainMentions } from '../client/src/cv/mention.ts';
import { Lru } from '../client/src/lib/lru.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');
const tick = () => new Promise((r) => setTimeout(r, 0));

test('预取队列：同时最多 2 个在路上，其余排队；同一个 key 不重复加；取消时只留要去的那个', async () => {
  const q = createPrefetchQueue(2);
  const started = [];
  const aborted = [];
  const done = {};
  const job = (key) => ({
    key,
    run: (signal) => {
      started.push(key);
      signal.addEventListener('abort', () => aborted.push(key));
      return new Promise((r) => { done[key] = r; });
    },
  });
  for (const k of ['a', 'b', 'c', 'd']) q.add(job(k));
  q.add(job('a'));
  assert.deepEqual(started, ['a', 'b']);
  assert.deepEqual(q.size(), { waiting: 2, running: 2 });
  done.a();
  await tick();
  await tick();
  assert.deepEqual(started, ['a', 'b', 'c'], '一个回来了，排着的接上');
  q.abort('c');
  assert.deepEqual(aborted, ['b'], '在路上的除了要去的都取消');
  assert.deepEqual(q.size(), { waiting: 0, running: 1 });
  assert.equal(q.has('c'), true);
  assert.equal(q.has('d'), false, '排着的取消了');
});

test('编号表：只认普通话题的“编号:key”；签名不变不换表（Markdown 不重画），新编号出现才换', () => {
  const t = (key, number, kind = 'topic') => ({ key, number, kind });
  const a = [t('x', 2), t('y', 1), t('m', null), t('b', 9, 'butler')];
  assert.equal(topicSig(a).sig, '1:y,2:x');
  syncTopicIndex(a);
  const first = useTopicIndexStore.getState();
  assert.equal(first.byNumber.get(2), 'x');
  syncTopicIndex([t('y', 1), t('x', 2)]);
  assert.equal(useTopicIndexStore.getState(), first, '顺序变了、对象换了，签名一样：同一张表');
  syncTopicIndex([t('y', 1), t('x', 2), t('z', 3)]);
  assert.notEqual(useTopicIndexStore.getState(), first);
  assert.equal(useTopicIndexStore.getState().byNumber.get(3), 'z');
});

test('导航去向：按下就记下去哪（被点的那项马上亮），点了确认，到了或去了别处清掉；手指滑走（在滚）清掉', () => {
  const seen = [];
  const off = N.onIntent((to) => seen.push(to));
  N.intendDown('/butler?x=1');
  assert.deepEqual([N.useNavIntentStore.getState().to, N.useNavIntentStore.getState().phase], ['/butler', 'down']);
  N.settleIntent('/');
  assert.equal(N.useNavIntentStore.getState().to, '/butler', '还没点，路由没变：不清');
  N.intendGo('/butler');
  assert.deepEqual(seen, ['/butler'], '点了才通知（预取让路）');
  N.settleIntent('/butler');
  assert.equal(N.useNavIntentStore.getState().to, null);
  const p = N.intentProps('/topics/a');
  p.onPointerDown({ button: 0 });
  assert.equal(N.useNavIntentStore.getState().to, '/topics/a');
  p.onPointerCancel();
  assert.equal(N.useNavIntentStore.getState().to, null, '手指滑走是在滚动，不是点');
  p.onPointerDown({ button: 0 });
  p.onClick({ metaKey: true });
  assert.equal(N.useNavIntentStore.getState().to, null, '⌘ 点是新标签页打开，这一页不动');
  p.onPointerDown({ button: 2 });
  assert.equal(N.useNavIntentStore.getState().to, null, '右键不算');
  off();
  N.clearIntent();
});

test('轻输入框的 @：草稿里的记号显示成“@名字”，改过的字认得的“@名字”换回记号；删掉一个字就不再是胶囊；长名字先认', () => {
  const md = `看看 ${mentionToken('k586', 'T586')} 和 ${mentionToken('kb', '管家')} 怎么说`;
  const shown = liteText(md);
  assert.equal(shown, '看看 @T586 和 @管家 怎么说');
  assert.equal(shown, plainMentions(md));
  const known = mentionsIn(md);
  assert.equal(fromLite(shown, known), md, '原样往返');
  assert.equal(fromLite(`${shown}，再问 @T586`, known), `${md}，再问 ${mentionToken('k586', 'T586')}`, '又打了一次同一位');
  assert.equal(mentionsIn(fromLite('看看 @T58 和 @管家 怎么说', known)).map((m) => m.key).join(','), 'kb', '删掉一个字：移出这一位');
  assert.equal(mentionsIn(fromLite('@T5867 你好', known)).length, 0, '后面紧跟数字的不是它');
  const two = [{ key: 'a', label: 'T58' }, { key: 'b', label: 'T586' }];
  assert.equal(mentionsIn(fromLite('@T586 好', two))[0].key, 'b', '长名字先认');
  assert.equal(fromLite('`@T586` 代码里不动', two), '`@T586` 代码里不动');
});

test('Markdown 渲染缓存：LRU 读到的挪到最后，超了从最旧的删', () => {
  const l = new Lru(2);
  l.set('a', 1);
  l.set('b', 2);
  assert.equal(l.get('a'), 1);
  l.set('c', 3);
  assert.equal(l.get('b'), undefined, 'b 最久没用');
  assert.equal(l.get('a'), 1);
  assert.equal(l.size, 2);
});

test('接线：Markdown 不订阅快照；同步时刻、游标不进快照缓存；导航不走过渡；保活池、虚拟列表、按需分包、触屏不预取', () => {
  const md = read('cv/Md.tsx');
  assert.doesNotMatch(md, /useTopicByNumber|useSnapshot/u, 'Md 读编号表小仓库，不订阅整份快照');
  assert.match(md, /const cache = new Lru<string, Cached>\(MD_CACHE\);/u);
  const wb = read('hooks/use-workbench.ts');
  assert.match(wb, /return \{ \.\.\.data, synced_at: null \};/u, '快照缓存里不放同步时刻');
  // 游标挂在落进缓存的那份数据对象上（取回来的结果被撤回时游标不前进，结构共享沿用旧对象时游标跟过去）
  assert.match(wb, /return withCursor\(mergeTurnsInc\(/u, '轮次游标不进缓存的数据');
  assert.match(wb, /return withCursor\(mergeRoomInc\(/u, '大厅游标不进缓存的数据');
  assert.equal((wb.match(/structuralSharing: keepCursor/gu) ?? []).length, 3, '话题、大厅、预取都让游标跟着进缓存的对象走');
  assert.doesNotMatch(wb, /turnsCursor|roomCursor/u);
  assert.match(wb, /\{ limit: ROOM_FIRST, intent: 'user' \}/u, '大厅首屏只取最近一段（K3）');
  assert.match(wb, /limit: o\.limit \?\? TURNS_FIRST/u, '话题首屏只取最近一段（K2）');
  for (const f of ['index.tsx', 'selfhost/main.tsx']) assert.match(read(f), /useTransitions=\{false\}/u, f);
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /<KeepAlivePool specs=\{KEEP\} location=\{loc\} how=\{how\} fallback=\{<Outlet \/>\} \/>/u);
  assert.match(shell, /<NavProgress \/>/u);
  assert.match(read('cv/TopicsPage.tsx'), /<VirtualRows/u);
  assert.match(read('lib/virtual.tsx'), /useVirtualizer/u);
  assert.match(read('lib/keepAlive.tsx'), /<Activity mode=\{active \? 'visible' : 'hidden'\}>/u);
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /useTurns\(topicKey, !room \|\| !!room\.lead\)/u, '大厅不再另取管家的 200 轮');
  assert.doesNotMatch(conv, /useState<\{ key: string; text: string \}>/u, '草稿不在对话组件的 state 里');
  assert.match(conv, /<PendingList /u);
  assert.match(conv, /<QuestionSlot /u);
  assert.match(read('cv/Composer.tsx'), /afterSend\(\(\) => addPending\(/u, '发话先发请求，下一个任务再画气泡');
  assert.match(read('cv/Question.tsx'), /afterSend\(/u, '答题先发请求');
  for (const f of ['cv/Shell.tsx', 'cv/Board.tsx', 'cv/StatusGroups.tsx', 'cv/TopicsPage.tsx', 'cv/Search.tsx']) {
    assert.doesNotMatch(read(f), /onTouchStart=\{[^}]*prefetchTurns/u, `${f}：手机滑过列表不预取`);
  }
  assert.match(read('cv/pages.tsx'), /export const ButlerPage = page\(\(\) => import\('\.\/ButlerPage'\)\);/u, '各页按需加载');
  assert.match(read('cv/Composer.tsx'), /const RichLazy = React\.lazy/u, '编辑器按需加载');
  assert.doesNotMatch(read('cv/Conversation.tsx'), /from '\.\/MentionNode'/u, '对话页不静态引入 TipTap');
});
