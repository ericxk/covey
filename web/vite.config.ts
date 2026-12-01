import path from 'path';
import { defineConfig } from '@lark-apaas/coding-preset-vite-react';
import { webBuildMeta } from './vite-web-build';

/**
 * 稳定的第三方分块（T1081）：React 和路由、编辑器（TipTap）、Markdown 渲染各一块。页面代码改了、发新版时这几块的文件名（hash）不变，
 * 浏览器缓存接着用，不用重下；编辑器那块只有用到富文本时才下载。妙搭预设自己的几块（toolkit、radix、dataloom）照旧。
 * 自托管构建（vite.selfhost.config.ts）用同一份规则。
 */
const VENDOR: readonly [string, RegExp][] = [
  ['vendor-react', /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|@tanstack[\\/]react-query|@tanstack[\\/]query-core|zustand|use-sync-external-store)[\\/]/u],
  ['vendor-tiptap', /[\\/]node_modules[\\/](@tiptap[\\/][^\\/]+|prosemirror-[^\\/]+|orderedmap|rope-sequence|w3c-keyname|linkifyjs|marked)[\\/]/u],
  ['vendor-markdown', /[\\/]node_modules[\\/](react-markdown|remark-[^\\/]+|unified|micromark[^\\/]*|mdast-[^\\/]+|hast-[^\\/]+|unist-[^\\/]+|vfile[^\\/]*|property-information|space-separated-tokens|comma-separated-tokens|decode-named-character-reference|character-entities[^\\/]*|html-url-attributes|devlop|bail|trough|is-plain-obj|ccount|zwitch|longest-streak|markdown-table|estree-util-[^\\/]+|style-to-js|style-to-object|inline-style-parser|trim-lines|extend)[\\/]/u],
];

function vendorChunk(id: string): string | undefined {
  if (id.includes('@lark-apaas/client-toolkit-lite')) return 'toolkit';
  if (id.includes('@radix-ui')) return 'radix';
  if (id.includes('@data-loom')) return 'dataloom';
  for (const [name, re] of VENDOR) if (re.test(id)) return name;
  return undefined;
}

export default defineConfig({
  // 构建时刻写进页面，认出没刷新的旧页面（shared/webBuild.ts）
  plugins: [webBuildMeta()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'client/src'),
    },
  },
  build: {
    rollupOptions: {
      output: { manualChunks: vendorChunk },
    },
  },
});
