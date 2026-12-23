# 已冻结：不要在这里加功能

这一版页面（直连服务用的那套新界面原型）已经冻结：不加功能、不改样式、不补接口，只修会让构建或测试变红的问题。

网页继续用 `web/client` 那一套，由直连服务按现有接口的样子把数据给它，所以不再需要另写一套界面。直连服务要按什么样子回答，见 `docs/testing.md` 的「网页接口约定对照台」。

代码先不删。等直连服务把写操作也接全、现有页面在它上面验收通过，再把下面这些一起收掉。漏一处就会有东西变红，第一条漏了部署会停下来：

- `scripts/deploy_bridge.sh` 的 `ensure_web_v2_dist`：每次部署都用发布包里的这个目录构建页面，构建不出来就不往下走。它的测试在 `tests/test_tooling_scripts.py`。
- 直连服务默认挂的页面目录：`covey/service/hub_host.py`、`covey/hub/version.py` 里的 `dist-v2`，改成现有页面的构建产物。
- 接口类型的对照：`tests/test_hub_foundation.py` 拿 `src/shared/protocol.ts` 核对 `covey/hub/protocol.py`，`covey/hub/http_proto.py` 的说明也指着它。
- 构建配置：`web/vite.v2.config.ts`、`web/tsconfig.v2.json`，`web/package.json` 里的 `dev:v2`、`build:v2`、`type:check:v2`、`test:v2`。
- 检查：`web/scripts/lint.js`、`web/eslint.config.js`、`web/.stylelintrc.js` 里管它的几段，`web/.gitignore` 的 `dist-v2/`。
- 打包时排除它的几行：`web/deploy/` 下两种部署各自的打包脚本和测试。
- 端到端验收：`scripts/page_e2e.py` 的 `--target v2`，和 `tests/test_page_e2e.py` 里对应的用例。
