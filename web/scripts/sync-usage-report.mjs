#!/usr/bin/env node
/**
 * 同步用量战报的共享资产：唯一准源在 covey/assets/usage_report/（v1 兼容三件 + v2 全量母题、文案库与注册表），
 * 镜像到 web/client/src/cv/usage-report/ 供前端打包、类型检查、单测与独立打包部署共用。
 *
 * 用法（在 web/ 下）：
 *   node scripts/sync-usage-report.mjs          从 covey/assets/usage_report/ 同步
 *   node scripts/sync-usage-report.mjs --check  只核对逐字节一致（不一致退出 1）
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const WEB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC = path.resolve(WEB, '..', 'covey', 'assets', 'usage_report');
const DST = path.join(WEB, 'client', 'src', 'cv', 'usage-report');
const V1_FILES = ['palettes.json', 'copy.json', 'poster.js'];
const V2_ROOT_FILES = ['motifs.json', 'copy_bank.json', 'registry.js'];
const MOTIF_RE = /^m\d{2}\.js$/u;
const checkOnly = process.argv.includes('--check');

function collectV2Motifs(baseDir) {
  const dir = path.join(baseDir, 'v2', 'motifs');
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir)
    .filter((name) => MOTIF_RE.test(name))
    .sort()
    .map((name) => path.posix.join('v2', 'motifs', name));
}

function collectFiles(baseDir) {
  return [
    ...V1_FILES,
    ...V2_ROOT_FILES.map((name) => path.posix.join('v2', name)),
    ...collectV2Motifs(baseDir),
  ];
}

if (!fs.existsSync(SRC)) {
  const expected = collectFiles(DST);
  const missing = expected.filter((f) => !fs.existsSync(path.join(DST, f)));
  if (missing.length > 0 || collectV2Motifs(DST).length === 0) {
    console.error(`[sync-usage-report] 缺少共享资产：${missing.join(', ') || 'v2/motifs/*.js'}`);
    process.exit(1);
  }
  process.exit(0);
}

const files = collectFiles(SRC);

if (checkOnly) {
  const diffs = [];
  for (const rel of files) {
    const a = path.join(SRC, rel);
    const b = path.join(DST, rel);
    if (!fs.existsSync(b) || !fs.readFileSync(a).equals(fs.readFileSync(b))) diffs.push(rel);
  }
  const srcMotifs = new Set(collectV2Motifs(SRC));
  for (const rel of collectV2Motifs(DST)) {
    if (!srcMotifs.has(rel)) diffs.push(`${rel} (多余)`);
  }
  if (diffs.length > 0) {
    console.error(`[sync-usage-report] 网页镜像与 covey/assets/usage_report/ 不一致：${diffs.join(', ')}；请运行 node scripts/sync-usage-report.mjs`);
    process.exit(1);
  }
  process.exit(0);
}

let copied = 0;
for (const rel of files) {
  const from = path.join(SRC, rel);
  const to = path.join(DST, rel);
  fs.mkdirSync(path.dirname(to), { recursive: true });
  const raw = fs.readFileSync(from);
  if (fs.existsSync(to) && fs.readFileSync(to).equals(raw)) continue;
  fs.writeFileSync(to, raw);
  copied += 1;
}
const srcMotifs = new Set(collectV2Motifs(SRC));
for (const rel of collectV2Motifs(DST)) {
  if (!srcMotifs.has(rel)) {
    fs.unlinkSync(path.join(DST, rel));
    copied += 1;
  }
}
if (copied > 0) console.log(`[sync-usage-report] 已同步 ${copied} 个文件到 ${path.relative(WEB, DST)}`);
