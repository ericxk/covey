// Node 24 测试加载钩子：解析 @v2/* 路径别名与无后缀 .ts / index.ts 相对导入。
import { registerHooks } from 'node:module';
import { statSync } from 'node:fs';

const v2SrcRoot = new URL('../src/', import.meta.url);
const TRY_EXTS = ['', '.ts', '/index.ts'];

function isFile(url) {
  try {
    return statSync(url).isFile();
  } catch {
    return false;
  }
}

function findTarget(baseHref) {
  for (const ext of TRY_EXTS) {
    const candidate = new URL(baseHref + ext);
    if (isFile(candidate)) return candidate.href;
  }
  return null;
}

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === '@v2' || specifier.startsWith('@v2/')) {
      const sub = specifier === '@v2' ? '' : specifier.slice(4);
      const hit = findTarget(new URL(sub, v2SrcRoot).href);
      if (hit) return next(hit, context);
    }
    if (
      /^\.\.?\//u.test(specifier) &&
      context.parentURL?.endsWith('.ts') &&
      !/\.[cm]?[jt]sx?$/u.test(specifier)
    ) {
      const hit = findTarget(new URL(specifier, context.parentURL).href);
      if (hit) return next(hit, context);
    }
    return next(specifier, context);
  },
});
