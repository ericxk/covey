// 插件组件单测的 Vite 模块加载：只替换网络与无关重组件，目标组件和会话逻辑用真实源码。
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const MOCK_PATHS = [
  '@client/src/hooks/use-plugins',
  '@client/src/hooks/use-workbench',
  '@client/src/cv/sendOp',
  '@client/src/cv/imChat',
  '@/components/ui/portal',
  '@client/src/cv/settings/PluginSettingsPage',
  '@client/src/cv/settings/PluginSettingsControls',
  '@client/src/cv/settings/PluginLogsDrawer',
];
const MOCK_ID = '/scripts/plugin-auth-test-mock.mjs';

/** 组件测试不启动 HTTP 服务；只借 Vite 的 TSX 转换、路径别名和模块缓存。 */
export async function loadPluginComponents() {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const server = await createServer({
    configFile: false,
    root,
    server: { middlewareMode: true, watch: null },
    appType: 'custom',
    logLevel: 'silent',
    resolve: { alias: [
      { find: '@client', replacement: path.join(root, 'client') },
      { find: '@shared', replacement: path.join(root, 'shared') },
      { find: '@', replacement: path.join(root, 'client/src') },
    ] },
    plugins: [{
      name: 'plugin-auth-test-isolation',
      enforce: 'post',
      transform(code, id) {
        if (!id.includes('/client/src/cv/settings/Plugin')) return null;
        let out = code;
        for (const source of MOCK_PATHS) out = out.replaceAll(`"${source}"`, JSON.stringify(MOCK_ID));
        for (const source of ['../imChat', '../sendOp', './PluginLogsDrawer', './PluginSettingsControls', './PluginSettingsPage']) {
          out = out.replaceAll(`"${source}"`, JSON.stringify(MOCK_ID));
        }
        return { code: out, map: null };
      },
      load(id) {
        if (id.endsWith('.css')) return 'export default {};';
        return null;
      },
    }],
  });
  const [{ PluginDetail }, { PluginAuthDialog }] = await Promise.all([
    server.ssrLoadModule('/client/src/cv/settings/PluginDetail.tsx'),
    server.ssrLoadModule('/client/src/cv/settings/PluginModals.tsx'),
  ]);
  return { PluginDetail, PluginAuthDialog, close: () => server.close() };
}
