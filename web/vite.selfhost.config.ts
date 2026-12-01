// 自托管前端构建：不用 @lark-apaas 的 Vite 预设；把代码里用到的 @lark-apaas/client-toolkit 换成 client/src/selfhost/ 下的垫片。
// 页面不引入任何妙搭监控、埋点、水印脚本。输出到 dist-selfhost/client（index.html + assets）。
import path from 'path';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { webBuildMeta } from './vite-web-build';

/** 稳定的第三方分块（T1081，同 vite.config.ts 的 vendorChunk；不从那边导入，免得自托管构建去加载妙搭预设） */
const VENDOR: readonly [string, RegExp][] = [
  ['vendor-react', /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|@tanstack[\\/]react-query|@tanstack[\\/]query-core|zustand|use-sync-external-store)[\\/]/u],
  ['vendor-tiptap', /[\\/]node_modules[\\/](@tiptap[\\/][^\\/]+|prosemirror-[^\\/]+|orderedmap|rope-sequence|w3c-keyname|linkifyjs|marked)[\\/]/u],
  ['vendor-markdown', /[\\/]node_modules[\\/](react-markdown|remark-[^\\/]+|unified|micromark[^\\/]*|mdast-[^\\/]+|hast-[^\\/]+|unist-[^\\/]+|vfile[^\\/]*|property-information|space-separated-tokens|comma-separated-tokens|decode-named-character-reference|character-entities[^\\/]*|html-url-attributes|devlop|bail|trough|is-plain-obj|ccount|zwitch|longest-streak|markdown-table|estree-util-[^\\/]+|style-to-js|style-to-object|inline-style-parser|trim-lines|extend)[\\/]/u],
];
const vendorChunk = (id: string): string | undefined => VENDOR.find(([, re]) => re.test(id))?.[0];

const shim = (name: string): string => path.resolve(__dirname, 'client/src/selfhost', name);

export default defineConfig({
  root: path.resolve(__dirname, 'client/selfhost'),
  publicDir: path.resolve(__dirname, 'client/public'),
  base: '/',
  plugins: [react(), webBuildMeta()],
  define: {
    __SELFHOST__: 'true',
    'process.env.CLIENT_BASE_PATH': JSON.stringify('/'),
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  resolve: {
    alias: [
      { find: '@client', replacement: path.resolve(__dirname, 'client') },
      { find: '@shared', replacement: path.resolve(__dirname, 'shared') },
      { find: /^@lark-apaas\/client-toolkit\/utils\/getAxiosForBackend$/u, replacement: shim('getAxiosForBackend.ts') },
      { find: /^@lark-apaas\/client-toolkit\/logger$/u, replacement: shim('logger.ts') },
      { find: /^@lark-apaas\/client-toolkit\/components\/AppContainer$/u, replacement: shim('AppContainer.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/components\/ErrorRender$/u, replacement: shim('ErrorRender.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/components\/NotFoundRender$/u, replacement: shim('NotFoundRender.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/lib\/index\.css$/u, replacement: shim('toolkit.css') },
      { find: /^@\//u, replacement: `${path.resolve(__dirname, 'client/src')}/` },
    ],
  },
  build: {
    outDir: path.resolve(__dirname, 'dist-selfhost/client'),
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 2500,
    // 同妙搭构建的稳定第三方分块
    rollupOptions: {
      output: { manualChunks: vendorChunk },
    },
  },
});
