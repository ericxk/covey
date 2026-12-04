// 负责人资料（client/src/cv/leadProfile.ts，数据约定 v66）：名字头像怎么显示、新建专项和改资料的表单校验与 payload，
// 内置头像和 Covey 的 POOL 一致；大厅、成员菜单、工作标签统一读资料里的名字。跑：npm run test:lead-profile
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as L from '../client/src/cv/leadProfile.ts';
import * as R from '../client/src/cv/room.ts';
import * as C from '../client/src/cv/collab.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const profile = (extra = {}) => ({ name: '', avatar: '', persona: '', scope: '', standing: false, ...extra });
const project = (extra = {}) => ({
  key: 'p1', title: '网页工作台', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead1', started_at: 100, topic_keys: [], memory: [], library: [],
  updated_at: 500, counts: { topics: 0, waiting: 0, running: 0 }, avatar: 'G-1', ...extra,
});

test('内置头像是 20 个，和 covey/core/avatars.py 的 POOL 一样（不在仓库里跑时跳过核对）', () => {
  assert.equal(L.LEAD_AVATARS.length, 20);
  assert.equal(new Set(L.LEAD_AVATARS).size, 20);
  const py = join(WEB, '..', 'covey', 'core', 'avatars.py');
  if (!existsSync(py)) return;
  const pool = /POOL = \(([\s\S]*?)\)\n/u.exec(readFileSync(py, 'utf8'))?.[1] ?? '';
  assert.deepEqual([...pool.matchAll(/"([^"]+)"/gu)].map((m) => m[1]), [...L.LEAD_AVATARS]);
});

test('显示名：起了名字用名字，没起（或旧 Covey 没有资料）照旧；常驻', () => {
  assert.equal(L.leadLabel(project()), '网页工作台');
  assert.equal(L.leadLabel(project({ lead_profile: profile() })), '网页工作台');
  assert.equal(L.leadLabel(project({ lead_profile: profile({ name: ' 小林 ' }) })), '小林');
  assert.equal(L.hasOwnName(project({ lead_profile: profile({ name: '小林' }) })), true);
  assert.equal(L.hasOwnName(project()), false);
  assert.equal(L.isStanding(project({ lead_profile: profile({ standing: true }) })), true);
  assert.equal(R.leadCall(project()), '网页工作台 负责人');
  assert.equal(R.leadCall(project({ lead_profile: profile({ name: '小林' }) })), '小林');
});

test('大厅、成员菜单、@ 胶囊读负责人资料里的名字和头像', () => {
  const snap = {
    butler_key: 'b0', synced_at: null,
    projects: [project({ lead_profile: profile({ name: '小林', avatar: 'sea-whale' }), avatar: 'sea-whale' }), project({ key: 'p2', title: '网关', lead_topic_key: 'lead2', avatar: 'G-2' })],
    topics: [], questions: [],
  };
  assert.deepEqual(R.members(snap).map((m) => m.name), ['管家', '小林', '网关 负责人']);
  assert.deepEqual(C.candidates(snap).slice(1, 3).map((c) => [c.name, c.avatar]), [['小林', 'sea-whale'], ['网关 负责人', 'G-2']]);
  assert.deepEqual(C.mentionInfo('lead1', snap, 'b0'), { key: 'lead1', kind: 'lead', label: '小林', avatar: 'sea-whale' });
  assert.equal(C.nameOf('lead2', snap, 'b0'), '网关 负责人');
  assert.equal(R.speaker({ topic_key: 'lead1' }, snap, 'b0').name, '小林');
});

test('改资料的表单从现在的资料起；头像没选过时是专项现在的头像', () => {
  assert.deepEqual(L.formOf(project()), { name: '', avatar: 'G-1', scope: '', persona: '', standing: false });
  assert.deepEqual(L.formOf(project({ lead_profile: profile({ name: '小林', avatar: 'M-2', scope: '前端', standing: true }) })),
    { name: '小林', avatar: 'M-2', scope: '前端', persona: '', standing: true });
});

test('校验：名字 20、职责 200、人设 1500 个字，名字不能有「」和换行；专项名必填 40、目标 2000', () => {
  assert.deepEqual(L.profileErrors(L.EMPTY_PROFILE), {});
  assert.match(L.profileErrors({ ...L.EMPTY_PROFILE, name: '「小林」' }).name, /「」/u);
  assert.match(L.profileErrors({ ...L.EMPTY_PROFILE, name: '小\n林' }).name, /换行/u);
  assert.match(L.profileErrors({ ...L.EMPTY_PROFILE, name: '名'.repeat(21) }).name, /最多 20/u);
  assert.equal(L.profileErrors({ ...L.EMPTY_PROFILE, name: '名'.repeat(20) }).name, undefined);
  assert.match(L.profileErrors({ ...L.EMPTY_PROFILE, scope: 's'.repeat(201) }).scope, /最多 200/u);
  assert.match(L.profileErrors({ ...L.EMPTY_PROFILE, persona: 'p'.repeat(1501) }).persona, /最多 1500/u);
  // emoji 按一个字算
  assert.equal(L.profileErrors({ ...L.EMPTY_PROFILE, name: '🙂'.repeat(20) }).name, undefined);
  const form = { ...L.EMPTY_PROFILE, project: '', goal: '' };
  assert.match(L.createErrors(form).project, /要填/u);
  assert.match(L.createErrors({ ...form, project: 'x'.repeat(41) }).project, /最多 40/u);
  assert.match(L.createErrors({ ...form, project: 'a', goal: 'g'.repeat(2001) }).goal, /最多 2000/u);
  assert.deepEqual(L.createErrors({ ...form, project: '网关' }), {});
});

test('payload：新建只带填了的几项（常驻打开才带）；改资料只带改了的，清空发空串＝恢复默认，没改是 null', () => {
  assert.deepEqual(L.createPayload({ ...L.EMPTY_PROFILE, project: '  网关  稳定 ', goal: '' }), { name: '网关 稳定' });
  assert.deepEqual(L.createPayload({ name: ' 小 网 ', avatar: 'G-3', scope: ' 管网关\n稳定 ', persona: ' 先查再改 ', standing: true, project: '网关', goal: ' 做稳 ' }), {
    name: '网关', goal: '做稳', profile: { name: '小 网', avatar: 'G-3', scope: '管网关 稳定', persona: '先查再改', standing: true },
  });
  const before = L.formOf(project({ lead_profile: profile({ name: '小林', avatar: 'M-2', scope: '前端' }) }));
  assert.equal(L.profileChanges(before, { ...before, name: ' 小林 ' }), null);
  assert.deepEqual(L.profileChanges(before, { ...before, name: '', standing: true }), { name: '', standing: true });
  assert.deepEqual(L.profileChanges(before, { ...before, avatar: 'sea-whale', scope: '前端和验收' }), { avatar: 'sea-whale', scope: '前端和验收' });
});

test('页面接线：专项页有「资料」，侧栏有「新建负责人」，按钮按 Covey 认的操作画', () => {
  const read = (n) => readFileSync(join(WEB, 'client', 'src', 'cv', n), 'utf8');
  const dlg = read('LeadProfileDialog.tsx');
  assert.match(dlg, /canDo\(ops, 'lead_profile_set'\)/u);
  assert.match(dlg, /kind: 'project_create'/u);
  assert.match(dlg, /kind: 'lead_profile_set', project_key: p\.key/u);
  // 400 原样写服务端的中文说明
  assert.match(dlg, /r\.phase === 'unsent' \? r\.message/u);
  assert.match(read('ProjectPage.tsx'), /<LeadProfileButton p=\{p\} \/>/u);
  assert.match(read('Sidebar.tsx'), /canDo\(settingsData\?\.ops, 'project_create'\)/u);
});
