// 自托管服务端和网页接口约定的标准答案对得上（../docs/testing.md「网页接口约定对照台」）。起真服务、喂样本、逐个接口比都在
// scripts/web_contract.py 里，这里只负责在构建出服务端以后跑它：npm run test:selfhost-api。
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

const REPO = new URL('../../', import.meta.url).pathname;

test('网页接口约定：现用服务端的回答和标准答案一致', () => {
  const done = spawnSync('python3', ['-B', 'scripts/web_contract.py', 'check', '--target', 'old'], { cwd: REPO, encoding: 'utf8', timeout: 300000 });
  assert.equal(done.status, 0, `${done.stdout}\n${done.stderr}\n改了旧接口或样本就重录：python3 -B scripts/web_contract.py record`);
});
