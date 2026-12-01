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
import { isCompactSnap, markCompactSnap, subscribeCompactSnap } from '../client/src/lib/compactSnap.ts';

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
  assert.match(shell, /<KeepAlivePool specs=\{desktop \? KEEP_DESKTOP : KEEP_PHONE\} location=\{loc\} how=\{how\} fallback=\{<Outlet \/>\} \/>/u);
  assert.match(shell, /<NavProgress \/>/u);
  assert.match(read('cv/TopicsPage.tsx'), /<VirtualRows/u);
  assert.match(read('lib/virtual.tsx'), /useVirtualizer/u);
  // 二期：不再用 <Activity>（display:none 拆排版树、切回来 layout effect 全部重挂），改隐藏 class + 冻结挡板 + 两帧解冻
  const ka = read('lib/keepAlive.tsx');
  assert.doesNotMatch(ka, /<Activity/u);
  assert.match(ka, /className=\{active \? 'kp' : 'kp kp-off'\}/u);
  assert.doesNotMatch(ka, /inert=/u, 'inert 往下传，切页时整页重算样式');
  assert.match(ka, /<FreezeGate open=\{live\}>/u);
  assert.match(ka, /requestAnimationFrame\(\(\) => startTransition\(\(\) => setLive\(true\)\)\)/u, '露出来下一帧才解冻');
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

test('保活冻结挡板（T1081 二期）：没放开时父组件重画一律挡住；藏着的页取数、计时据 usePaneActive 停', async () => {
  const src = read('lib/keepAlive.tsx');
  assert.match(src, /export const frozen = \(_prev: \{ open: boolean \}, next: \{ open: boolean \}\): boolean => !next\.open;/u);
  const frozen = (_p, n) => !n.open; // 同上（.tsx 不能直接在 node 里导入）
  assert.equal(frozen({ open: true }, { open: false }), true, '藏起来：挡住重画');
  assert.equal(frozen({ open: false }, { open: false }), true);
  assert.equal(frozen({ open: false }, { open: true }), false, '解冻那一下放进去');
  const wb = read('hooks/use-workbench.ts');
  assert.match(wb, /enabled: enabled && !!key && live,/u, '话题轮次藏着时不轮询');
  assert.match(wb, /enabled: enabled && live,/u, '大厅藏着时不轮询');
  assert.match(wb, /\.\.\.quietWhenHidden\(live\),/u, '快照藏着时不收通知');
  assert.match(wb, /const AUX = \{ staleTime: 30_000, refetchOnWindowFocus: false \} as const;/u);
  assert.equal((wb.match(/\.\.\.useAux\(\)/gu) ?? []).length, 6, '设置、整理、记忆索引、版本、额度、周期任务都 30 秒新鲜');
  assert.match(read('cv/ui.tsx'), /if \(!live\) return undefined;/u, '计时藏着时停');
  const css = read('cv/snappy.css');
  assert.match(css, /\.cv \.kp\.kp-off\{content-visibility:hidden;position:absolute;inset:0;z-index:-1;contain:strict\}/u);
  assert.doesNotMatch(css, /\.kp-off \*/u, '不用通配符停动画（切页时整页重算样式）');
});

test('二期接线：专项详情补齐 compact=1；主题不经外壳重画；编辑器第一次点进才挂；去掉遮罩、毛玻璃和常驻动画', () => {
  const wb = read('hooks/use-workbench.ts');
  assert.match(wb, /const compact: boolean = useCompactSnap\(\);\n {2}return useQuery<ProjectDetailResponse>\(\{ queryKey: projectKey\(key\), queryFn: \(\) => fetchProject\(key\), enabled: enabled && !!key && compact,/u, '精简快照时进专项页取 \/api\/projects\/:key；订阅精简标记，冷启晚置位也会取（T1089 回归 A）');
  assert.match(read('cv/ProjectRail.tsx'), /const \{ p, loading \} = useProjectFull\(snapP\);/u);
  assert.match(read('cv/ProjectRail.tsx'), /loading \? <RailWait title="文件" \/>/u, '加载中不误闪“暂无文件”');
  assert.match(read('cv/ProjectBriefOne.tsx'), /p\.library_count \?\? p\.library\?\.length \?\? 0/u);
  assert.match(read('cv/ProjectBriefOne.tsx'), /p\.memory_count \?\? p\.memory\?\.length \?\? 0/u);
  const store = read('cv/store.ts');
  assert.match(store, /document\.querySelectorAll\('\.cv'\)\.forEach\(\(el: Element\) => el\.classList\.toggle\('light', v\)\)/u);
  assert.match(store, /el\.classList\.toggle\('light', v\)\);\n {4}applyChrome\(v\);/u, '顶栏配色同一下换（分到两帧后整页要再重算、重画一遍）');
  assert.doesNotMatch(store, /getAnimations/u, '不把过渡逐个走完（会拖慢下一下点击）');
  const shell = read('cv/Shell.tsx');
  assert.doesNotMatch(shell, /useUi\(\)|noTr|no-tr/u, '外壳不订阅主题，也没有 .no-tr');
  assert.doesNotMatch(read('cv/snappy.css'), /no-tr/u);
  assert.match(shell, /\$\{booting \? ' cv-boot' : ''\}/u, '冷启静默期');
  const comp = read('cv/Composer.tsx');
  assert.doesNotMatch(comp, /whenIdle\(\(\) => \{\s*if \(document\.activeElement/u, '不再空闲时自动挂编辑器');
  assert.match(comp, /onFocus=\{mode === 'lite' && wantRich \? upgradeNow : undefined\}/u);
  assert.doesNotMatch(read('cv/reading.css'), /mask-image\s*:/u);
  assert.doesNotMatch(read('cv/v2.css'), /mask-image\s*:/u);
  assert.doesNotMatch(read('cv/night.css'), /backdrop-filter:blur\(12px\)/u);
  assert.doesNotMatch(read('cv/covey.css'), /\.sync\{[^}]*animation/u);
  assert.match(read('cv/Board.tsx'), /\{\.\.\.intentButton\(where, open\)\}>去回答</u);
});

test('常驻转圈用长周期：一周期 120 秒转 100 圈（看上去仍 1.2 秒一圈），不再每 1.2 秒回主线程派一次周期事件', () => {
  for (const f of ['cv/covey.css', 'cv/unify.css', 'cv/layout-a.css', 'cv/session.css']) {
    assert.doesNotMatch(read(f), /animation:\s*(?:sx-)?spin\s+1\.2s\s+linear\s+infinite/u, f);
  }
  assert.match(read('cv/covey.css'), /@keyframes spin-l\{to\{transform:rotate\(36000deg\)\}\}/u);
  assert.match(read('cv/unify.css'), /animation:spin-l 120s linear infinite/u);
});

test('精简快照标记可订阅（T1089 回归 A）：冷启时页面先挂上、标记后置位，订阅的组件马上收到通知去取专项详情；只通知一次；退订后不再收到', () => {
  assert.equal(isCompactSnap(), false, '还没取到快照');
  let n = 0;
  let seen = null;
  const off = subscribeCompactSnap(() => {
    n += 1;
    seen = isCompactSnap();
  });
  markCompactSnap();
  assert.equal(n, 1, '置位时通知');
  assert.equal(seen, true, '通知时已经是 true（useSyncExternalStore 读到新值、重画、enabled 变真）');
  markCompactSnap();
  assert.equal(n, 1, '已经置位：不再通知（首份线上快照和本地缓存一样时也不白重画）');
  off();
  assert.equal(isCompactSnap(), true);
  const wb = read('hooks/use-workbench.ts');
  assert.match(wb, /export const useCompactSnap = \(\): boolean => useSyncExternalStore\(subscribeCompactSnap, isCompactSnap, isCompactSnap\);/u);
  assert.doesNotMatch(wb, /let compactSnap\b/u, '不再有不可订阅的模块变量');
  assert.match(read('cv/Shell.tsx'), /window\.setTimeout\(end, bootQuietLeft\(fetched, bootAt\.current, Date\.now\(\)\)\)/u, '冷启静默期最多 3 秒（离线冷启兜底）');
});
