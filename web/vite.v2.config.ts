import path from 'node:path';
import autoprefixer from 'autoprefixer';
import tailwindcss from '@tailwindcss/postcss';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const V2_ROOT = path.resolve(__dirname, 'v2');
const V2_SRC = path.resolve(V2_ROOT, 'src');
const V2_OUT_DIR = path.resolve(__dirname, 'dist-v2');

// Covey 2.0 frontend build in plain subdirectory web/v2/:
// explicitly overrides css.postcss so Vite does not inherit root postcss.config.js and its legacy 11-layer plugins.
export default defineConfig({
  root: V2_ROOT,
  publicDir: path.resolve(V2_ROOT, 'public'),
  base: '/',
  plugins: [react()],
  css: {
    postcss: {
      plugins: [tailwindcss({ base: V2_ROOT }), autoprefixer()],
    },
  },
  resolve: {
    alias: {
      '@v2': V2_SRC,
    },
  },
  build: {
    outDir: V2_OUT_DIR,
    emptyOutDir: true,
    sourcemap: false,
  },
});
