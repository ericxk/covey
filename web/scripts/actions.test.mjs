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

const workTabs = loadTsModule(path.join(CV, 'workTabs.ts'), {
  react: { useSyncExternalStore: () => [] },
});

const actionsMod = loadTsModule(path.join(CV, 'actions.ts'), {
  react: { useSyncExternalStore: () => null },
  sonner: { toast: { message: () => {}, error: () => {} } },
  './topicSelectors': {
    selectProjectStatus: (p) => ({
      canEditMeta: p.status !== '已取消',
      canCreateTopic: p.status !== '做完' && p.status !== '已取消',
    }),
  },
  '@client/src/hooks/use-workbench': { useSettings: () => ({ data: undefined }) },
  './groups': { topicAllows: (t, op) => !t.chat?.left && !(t.actions && !t.actions.includes(op)) },
  './PinBits': { useCanPin: () => true },
  './TitleEdit': {
    useCanProjectAvatar: () => true,
    useCanProjectRename: () => true,
    useCanRename: () => true,
    useCanTopicMove: () => true,
  },
});

const tabBarMod = loadTsModule(path.join(CV, 'TabBar.tsx'), {
  react: { default: {}, useEffect: () => {}, useMemo: (f) => f(), useRef: () => ({ current: null }), useState: (v) => [v, () => {}] },
  'react-router-dom': { useLocation: () => ({ pathname: '/', search: '' }) },
  'lucide-react': { PanelLeft: () => null },
  '@client/src/hooks/use-workbench': {
    useSettings: () => ({ data: undefined }),
    useSnapshot: () => ({ data: undefined }),
    useSnapshotLive: () => true,
    useTidy: () => ({ data: undefined }),
  },
  './projectData': {
    askCounts: (a) => ({ waiting: a.waiting.length, stopped: a.stopped.length, stuck: a.stuck.length }),
    asks: () => ({ waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }),
    leadOf: () => undefined,
  },
  './ui': { useTick: () => 0 },
  './m/switcherStore': { toggleSwitcher: () => {}, useSwitcherOpen: () => false },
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

test('workTabs.ts：手机首开默认落管家 /butler，再次打开恢复上次停留路由，明确停在看板保留 /', () => {
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', null), '/butler');
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/topics/abc'), '/topics/abc');
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/projects/p1/brief'), '/projects/p1/brief');
  assert.equal(workTabs.resolvePhoneBootRoute('/', '', '', '/'), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/', '?board=1', '', null), null);
  assert.equal(workTabs.resolvePhoneBootRoute('/topics/abc', '', '', null), null);
  assert.equal(workTabs.isRestorableWorkPath('/settings/general'), false);
  assert.equal(workTabs.isRestorableWorkPath('/new'), false);
  assert.equal(workTabs.isRestorableWorkPath('/butler'), true);
  assert.equal(workTabs.isRestorableWorkPath('/'), true);
});

test('TabBar.tsx：准确区分对话页与非对话浏览页，角标按 waiting+stopped / stuck 降级', () => {
  assert.equal(tabBarMod.isPhoneChatRoute('/butler'), true);
  assert.equal(tabBarMod.isPhoneChatRoute('/butler', { hasButler: false }), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/topics/abc'), true);
  assert.equal(tabBarMod.isPhoneChatRoute('/topics/abc', { search: '?fetch=1', hasTopic: () => false }), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/topics/abc', { search: '?fetch=1', hasTopic: () => true }), true);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1'), true);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1/chat'), true);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1', { hasProjectLead: () => false }), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1/brief'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1/memory'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects/p1/rail'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/topics'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/projects'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/settings'), false);
  assert.equal(tabBarMod.isPhoneChatRoute('/settings/quota'), false);

  assert.deepEqual(tabBarMod.computeSwitchBadge(2, 1, 3), { count: 3, dotOnly: false, text: '3' });
  assert.deepEqual(tabBarMod.computeSwitchBadge(105, 0, 0), { count: 105, dotOnly: false, text: '99+' });
  assert.deepEqual(tabBarMod.computeSwitchBadge(0, 0, 2), { count: 0, dotOnly: true, text: '' });
  assert.deepEqual(tabBarMod.computeSwitchBadge(0, 0, 0), { count: 0, dotOnly: false, text: '' });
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
      './PinBits': { useCanPin: () => true },
      './TitleEdit': {
        useCanProjectAvatar: () => true,
        useCanProjectRename: () => true,
        useCanRename: () => true,
        useCanTopicMove: () => true,
      },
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
