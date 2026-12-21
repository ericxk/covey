/** 双端共用操作清单（cv/actions.ts）、手机首开与路由恢复（workTabs.ts）、方向 B 双态切换圆钮（TabBar.tsx）纯函数与对等单测。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CV = path.resolve(HERE, '../client/src/cv');

function loadTsModule(filePath, stubs = {}) {
  const src = fs.readFileSync(filePath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    throw new Error(`未提供 stub 的依赖：${id}`);
  };
  const fn = new Function('require', 'module', 'exports', 'importMeta', outputText.replace(/import\.meta/gu, 'importMeta'));
  fn(fakeRequire, mod, mod.exports, { env: { BASE_URL: '/' } });
  return mod.exports;
}

const docRoute = loadTsModule(path.join(CV, 'docRoute.ts'));
const workTabs = loadTsModule(path.join(CV, 'workTabs.ts'), {
  react: { useSyncExternalStore: () => [] },
  './docRoute': docRoute,
});

const actionsMod = loadTsModule(path.join(CV, 'actions.ts'), {
  react: { useSyncExternalStore: () => null },
  sonner: { toast: { message: () => {}, error: () => {} } },
  './topicSelectors': {
    selectProjectStatus: (p) => ({
      canEditMeta: p.status !== '已取消',
      canCreateTopic: p.status !== '做完' && p.status !== '已取消',
      finished: p.status === '做完',
      cancelled: p.status === '已取消',
      halted: p.status === '停住' && p.status_reason !== '主人停止',
      ownerStopped: p.status === '停住' && p.status_reason === '主人停止',
    }),
  },
  '@client/src/hooks/use-workbench': { useSettings: () => ({ data: undefined }) },
  './groups': {
    topicAllows: (t, op) => !t?.chat?.left && !(t?.ops && !t.ops.includes(op)) && !(t?.actions && !t.actions.includes(op)),
  },
  './webOps': {
    canDo: (ops, op) => !ops || ops.includes(op),
  },
});

const tabBarMod = loadTsModule(path.join(CV, 'TabBar.tsx'), {
  react: { default: {}, useMemo: (f) => f() },
  'react-router-dom': { Link: () => null, useLocation: () => ({ pathname: '/', search: '' }) },
  'lucide-react': { Home: () => null, FolderKanban: () => null },
  '@client/src/hooks/use-workbench': {
    useSnapshot: () => ({ data: undefined }),
    useSnapshotLive: () => true,
  },
  '@client/src/lib/navIntent': { useNavOn: () => false },
  './mobileLobby': {
    computeMobileBoardCounts: () => ({ lobbyUnread: 0, actTotal: 0 }),
  },
  './ui': { useTick: () => 0 },
  './m/lobby-history.css': {},
});

test('actions.ts：话题动作权限矩阵覆盖普通话题、归属专项、群聊与退群话题', () => {
  const caps = {
    canRename: true,
    canPin: true,
    canMove: true,
    canProjectRename: true,
    canProjectAvatar: true,
    canLaunch: true,
    canProjectNew: true,
  };
  const projects = [
    { key: 'p1', title: '专项一', status: '在做' },
    { key: 'p2', title: '专项二', status: '等你' },
    { key: 'p3', title: '已完结', status: '做完' },
    { key: 'p4', title: '已取消', status: '已取消' },
  ];

  const loose = actionsMod.topicActionFlags({ key: 't1', kind: 'topic', title: '独立话题' }, caps, projects);
  assert.equal(loose.rename, true);
  assert.equal(loose.pin, true);
  assert.equal(loose.move, true);
  assert.equal(loose.moveOut, false);
  assert.deepEqual(loose.moveTargets.map((p) => p.key), ['p1', 'p2']);

  const inProj = actionsMod.topicActionFlags({ key: 't2', kind: 'topic', project_key: 'p1', title: '专项话题' }, caps, projects);
  assert.equal(inProj.moveOut, true);
  assert.equal(inProj.openProject, true);
  assert.deepEqual(inProj.moveTargets.map((p) => p.key), ['p2']);

  const groupTopic = actionsMod.topicActionFlags({ key: 't3', kind: 'topic', chat: { key: 'c1', name: '群' } }, caps, projects);
  assert.equal(groupTopic.move, false);
  assert.equal(groupTopic.rename, true);
  assert.equal(groupTopic.pin, true);

  const leftGroup = actionsMod.topicActionFlags({ key: 't4', kind: 'topic', chat: { key: 'c2', left: true } }, caps, projects);
  assert.equal(leftGroup.pin, false);
  assert.equal(leftGroup.move, false);

  const outsideTopic = actionsMod.topicActionFlags(
    { key: 't5', kind: 'topic', outside: { title: '外部群' }, ops: ['seen', 'stop'] },
    caps,
    projects,
  );
  assert.equal(outsideTopic.rename, false, '旧版外部直答话题按 ops 隐藏重命名');
  assert.equal(outsideTopic.pin, false, '旧版外部直答话题按 ops 隐藏置顶');
  assert.equal(outsideTopic.move, false, '旧版外部直答话题禁止移动进专项');

  const outsideV106 = actionsMod.topicActionFlags(
    {
      key: 't6',
      kind: 'topic',
      outside: { title: '外部群', chat_type: 'group', can_reply_external: true },
      ops: ['seen', 'stop', 'say', 'topic_pin', 'topic_rename'],
    },
    caps,
    projects,
  );
  assert.equal(outsideV106.rename, true, 'v106 外部直答话题放开改名');
  assert.equal(outsideV106.pin, true, 'v106 外部直答话题放开置顶');
  assert.equal(outsideV106.move, false, 'v106 外部直答话题仍禁止移入专项');
  assert.equal(outsideV106.moveOut, false);
  assert.deepEqual(outsideV106.moveTargets, []);
});

test('actions.ts：专项与管家动作遵循状态与权限限制', () => {
  const caps = {
    canRename: true,
    canPin: true,
    canMove: true,
    canProjectRename: true,
    canProjectAvatar: true,
    canLaunch: true,
    canProjectNew: true,
  };
  const live = actionsMod.projectActionFlags({ key: 'p1', title: '进行中', status: '在做' }, caps);
  assert.deepEqual(live, { newTopic: true, rename: true, avatar: true, copyLink: true });

  const done = actionsMod.projectActionFlags({ key: 'p2', title: '已做完', status: '做完' }, caps);
  assert.deepEqual(done, { newTopic: false, rename: true, avatar: true, copyLink: true });

  const cancelled = actionsMod.projectActionFlags({ key: 'p3', title: '已取消', status: '已取消' }, caps);
  assert.deepEqual(cancelled, { newTopic: false, rename: false, avatar: false, copyLink: true });

  assert.deepEqual(actionsMod.butlerActionFlags(caps), { newTopic: true, copyLink: true });
  assert.deepEqual(actionsMod.butlerActionFlags({ ...caps, canLaunch: false }), { newTopic: false, copyLink: true });
});

test('workTabs.ts：手机首开直接停留首页 /，旧书签 /lobby 兼容跳 /，深链不劫持', () => {
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', null), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/topics/abc'), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/lobby', '', '', null), '/');
  assert.equal(workTabs.resolvePhoneBootRoute('/lobby', '?f=waiting', '#top', null), '/?f=waiting#top');
  assert.equal(workTabs.resolvePhoneBootRoute('/topics/abc', '', '', null), null);
  assert.equal(workTabs.isRestorableWorkPath('/settings/general'), false);
  assert.equal(workTabs.isRestorableWorkPath('/new'), false);
  assert.equal(workTabs.isRestorableWorkPath('/projects'), true);
  assert.equal(workTabs.isRestorableWorkPath('/butler'), true);
  assert.equal(workTabs.isRestorableWorkPath('/'), true);
});

test('TabBar.tsx：两标签底栏角标格式化（首页唯一待处理角标：0 隐藏、1–99 原样、超 99 写 99+）', () => {
  assert.deepEqual(tabBarMod.computeTabBadges(3), { homeAct: 3, homeText: '3' });
  assert.deepEqual(tabBarMod.computeTabBadges(105), { homeAct: 105, homeText: '99+' });
  assert.deepEqual(tabBarMod.computeTabBadges(0), { homeAct: 0, homeText: '' });
  assert.deepEqual(tabBarMod.computeTabBadges(-2), { homeAct: 0, homeText: '' });
});

test('actions.ts：buildActionHref 始终基于当前页面 origin 与 CLIENT_BASE_PATH，不被 CDN 绝对 BASE_URL 污染', () => {
  const prevWindow = globalThis.window;
  const prevBasePath = process.env.CLIENT_BASE_PATH;
  try {
    globalThis.window = { location: { origin: 'https://app.example.com' } };
    // 托管构建（BASE_URL 指向静态 CDN，CLIENT_BASE_PATH 为挂载子路径）
    process.env.CLIENT_BASE_PATH = '/app/app_demo';
    const cdnActions = loadTsModule(path.join(CV, 'actions.ts'), {
      react: { useSyncExternalStore: () => null },
      sonner: { toast: { message: () => {}, error: () => {} } },
      './topicSelectors': { selectProjectStatus: () => ({ canEditMeta: true, canCreateTopic: true }) },
      '@client/src/hooks/use-workbench': { useSettings: () => ({ data: undefined }) },
      './groups': { topicAllows: () => true },
      './webOps': { canDo: () => true },
    });
    assert.equal(cdnActions.buildActionHref('/topics/t1'), 'https://app.example.com/app/app_demo/topics/t1');
    assert.equal(cdnActions.buildActionHref('/butler'), 'https://app.example.com/app/app_demo/butler');

    // 自托管根路径部署
    process.env.CLIENT_BASE_PATH = '/';
    assert.equal(cdnActions.buildActionHref('/topics/t1'), 'https://app.example.com/topics/t1');

    // 即使 CLIENT_BASE_PATH 意外为完整绝对地址（如静态 CDN），也忽略之并直接拼回当前页面 origin 根路径
    process.env.CLIENT_BASE_PATH = 'https://cdn.example.com/static/app_demo/';
    assert.equal(cdnActions.buildActionHref('/projects/p1'), 'https://app.example.com/projects/p1');
  } finally {
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
    if (prevBasePath === undefined) delete process.env.CLIENT_BASE_PATH;
    else process.env.CLIENT_BASE_PATH = prevBasePath;
  }
});

test('workTabs.ts：isWorkPathValid 正确识别已删除的话题与专项，避免冷启恢复落入无效页面', () => {
  const topics = new Set(['t1']);
  const projects = new Set(['p1']);
  assert.equal(workTabs.isWorkPathValid('/', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/butler', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/butler', topics, projects, undefined, false), false);
  assert.equal(workTabs.isWorkPathValid('/topics/t1', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/topics/gone', topics, projects, undefined, true), false);
  assert.equal(workTabs.isWorkPathValid('/topics/gone', topics, projects, new Set(['gone']), true), true);
  assert.equal(workTabs.isWorkPathValid('/projects/p1/brief', topics, projects, undefined, true), true);
  assert.equal(workTabs.isWorkPathValid('/projects/gone', topics, projects, undefined, true), false);
});

test('actions.ts：默认不截断超过 6 个目标专项，且已结束专项内的话题禁止移出但收起/停住专项仍允许调整归属', () => {
  const caps = {
    canRename: true,
    canPin: true,
    canMove: true,
    canProjectRename: true,
    canProjectAvatar: true,
    canLaunch: true,
    canProjectNew: true,
  };
  const projects = [
    ...Array.from({ length: 12 }, (_, i) => ({
      key: `p-${i + 1}`,
      title: `活跃专项 ${i + 1}`,
      status: i % 2 === 0 ? '在做' : '等你',
    })),
    { key: 'p-paused', title: '暂停专项', status: '停住' },
    { key: 'p-folded', title: '收起专项', status: '收起' },
    { key: 'p-done', title: '已做完专项', status: '做完' },
    { key: 'p-cancel', title: '已取消专项', status: '已取消' },
  ];

  // 独立话题默认拿到全部 14 个可承接专项（不再被 6 个硬截断）
  const loose = actionsMod.topicActionFlags({ key: 't-loose', kind: 'topic', title: '独立' }, caps, projects);
  assert.equal(loose.move, true);
  assert.equal(loose.moveOut, false);
  assert.equal(loose.moveTargets.length, 14, '默认不应按 6 个截断可选目标专项');
  assert.equal(loose.moveTargets.some((p) => p.key === 'p-done' || p.key === 'p-cancel'), false);
  assert.equal(loose.moveTargets.some((p) => p.key === 'p-folded'), true, '收起专项在后端属 PAUSED，仍允许归入');

  // 显式传入 maxMoveTargets 时仍尊重上限
  const capped = actionsMod.topicActionFlags({ key: 't-loose', kind: 'topic', title: '独立' }, caps, projects, 4);
  assert.equal(capped.moveTargets.length, 4);

  // 已做完与已取消专项内的话题禁止移出或跨专项移动
  const inDone = actionsMod.topicActionFlags({ key: 't-done', kind: 'topic', project_key: 'p-done', title: '历史话题' }, caps, projects);
  assert.equal(inDone.move, false);
  assert.equal(inDone.moveOut, false);
  assert.deepEqual(inDone.moveTargets, []);

  const inCancel = actionsMod.topicActionFlags({ key: 't-cancel', kind: 'topic', project_key: 'p-cancel', title: '取消话题' }, caps, projects);
  assert.equal(inCancel.move, false);
  assert.equal(inCancel.moveOut, false);
  assert.deepEqual(inCancel.moveTargets, []);

  // 收起与停住专项内的话题照常允许移出与换专项（与后端 project_members.py 口径一致）
  const inFolded = actionsMod.topicActionFlags({ key: 't-folded', kind: 'topic', project_key: 'p-folded', title: '收起话题' }, caps, projects);
  assert.equal(inFolded.move, true);
  assert.equal(inFolded.moveOut, true);
  assert.equal(inFolded.moveTargets.length, 13);
});

test('actions.ts：交回负责人托管 / 我来接管只在带负责人、在做或停住专项下的普通子话题露出', () => {
  const ops = ['topic_custody'];
  const proj = { key: 'p1', title: '专项一', status: '在做', mode: 'project' };
  const member = (custody, extra = {}) => ({ key: 't1', kind: 'topic', project_key: 'p1', custody, ...extra });
  const none = { custody: null, handBack: false, takeOver: false, handBackBlocked: '' };

  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), proj, ops),
    { custody: 'owner_driven', handBack: true, takeOver: false, handBackBlocked: '' });
  assert.deepEqual(actionsMod.topicCustodyFlags(member('delegated'), proj, ops),
    { custody: 'delegated', handBack: false, takeOver: true, handBackBlocked: '' });
  for (const status of ['等你', '收起']) {
    assert.equal(actionsMod.topicCustodyFlags(member('owner_driven'), { ...proj, status }, ops).handBack, true, status);
  }

  // 专项停住了：接管照常，交回露出但点不了，写明原因（Bridge 也会拒：先恢复专项再交回）
  const halted = { ...proj, status: '停住', status_reason: '额度用完' };
  assert.equal(actionsMod.topicCustodyFlags(member('owner_driven'), halted, ops).handBackBlocked, actionsMod.CUSTODY_HANDBACK_PAUSED);
  assert.equal(actionsMod.topicCustodyFlags(member('delegated'), halted, ops).takeOver, true);
  const ownerStopped = { ...proj, status: '停住', status_reason: '主人停止' };
  assert.equal(actionsMod.topicCustodyFlags(member('owner_driven'), ownerStopped, ops).handBackBlocked, actionsMod.CUSTODY_HANDBACK_PAUSED);

  // 都不露：页面不认 topic_custody、Bridge 对这个话题不放行、普通分组、已结束专项、专项不匹配、群聊或外部话题、负责人自己、旧 Covey 没推 custody
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), proj, ['say']), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven', { ops: ['say'] }), proj, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), { ...proj, mode: 'group' }, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), { ...proj, status: '做完' }, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('delegated'), { ...proj, status: '已取消' }, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), { ...proj, key: 'p2' }, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven'), undefined, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven', { chat: { key: 'c1' } }), proj, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven', { outside: { title: '外部群' } }), proj, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member('owner_driven', { kind: 'lead' }), proj, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags(member(undefined), proj, ops), none);
  assert.deepEqual(actionsMod.topicCustodyFlags({ key: 't9', kind: 'topic', custody: 'owner_driven' }, proj, ops), none, '独立话题');
  assert.deepEqual(actionsMod.topicCustodyFlags(undefined, proj, ops), none);

  const entry = actionsMod.ACTIONS.find((a) => a.id === 'topic.custody');
  assert.ok(entry?.phone && entry.desktop, '交回 / 接管两端都有入口');
});

test('交回负责人托管 / 我来接管：话题页头、⋯ 菜单、分屏 ⋯ 和手机提示条、⋯ 面板都从 topicCustodyFlags 判、发 topic_custody', () => {
  const read = (name) => fs.readFileSync(path.join(CV, name), 'utf8');
  const custody = read('TopicCustody.tsx');
  assert.match(custody, /kind: 'topic_custody'/u);
  assert.match(custody, /sendCustody\(qc, topicKey, 'owner_driven'\)/u, '我来接管可逆，点了直接发');
  const modal = read('CustodyHandBack.tsx');
  assert.match(modal, /sendCustody\(qc, topicKey, 'delegated', clean\)/u, '交回带可选附言');
  assert.doesNotMatch(modal, /maxLength=/u, '不用原生 maxLength：它按 UTF-16 单元、在去首尾空白前截，emoji 和超长附言会被悄悄截掉');
  assert.match(modal, /Array\.from\(clean\)\.length/u, '附言按去首尾空白后的字符数算，和服务端、Bridge 同一口径');
  assert.match(modal, /disabled=\{sending \|\| tooLong\}/u, '超长只禁用提交，原文不动');
  assert.match(modal, /托管设置/u, '确认框说清和自动推进的托管设置不是一回事');
  const page = read('TopicPage.tsx');
  assert.match(page, /topicCustodyFlags\(t, topicProject, webOps\)/u);
  assert.match(page, /data-fold="custody"/u);
  assert.match(page, /<CustodyPhoneStrip flags=\{custody\}/u);
  assert.match(page, /topic-more-custody-handback/u);
  assert.match(page, /topic-more-custody-takeover/u);
  const more = read('TopicHeadMore.tsx');
  assert.match(more, /folded\.has\('custody'\) && custody\.handBack/u, '页头窄了交回收进 ⋯');
  assert.match(more, /custody\.takeOver \?/u, '负责人托管时 ⋯ 里有我来接管');
  const split = read('SplitPaneMoreMenu.tsx');
  assert.match(split, /topicCustodyFlags\(/u);
  for (const src of [page, more, split]) assert.doesNotMatch(src, /kind: 'topic_custody'/u, '发件只在 TopicCustody.tsx 一处');
});
