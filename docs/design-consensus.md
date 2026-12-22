# Covey 设计共识与防漂移检查

这份共识给所有改动 `covey`（以及扩展和插件）的协作者和开发代理共用。它只写六条最容易导致“这里好使、那里不好使”的硬规则；每一条都绑死**唯一入口模块**和**自动检查**，不靠口头自觉。

---

## 六条设计共识

### 1. 一项判定只写一份，先找唯一入口再动手
- **怎么判**：任何被两个及以上入口（管家、负责人、普通话题、辅助模型、网页、飞书、运维诊断）用到的判定或状态派生，必须在 `covey/core/` 或公共 `covey/app/` 模块提供唯一入口；调用方只读结果，不各自重算一遍。
- **典型范围与唯一入口**：
  - 谁被服务：`app/access.py`（已有）
  - 辅助模型出口：`app/assist.py`（已有）
  - 记忆写入：`core/memory_gate.py`（已有）
  - 状态视觉词表：`core/look.py`（已有）
  - 等用户的账与交付阶段：`app/panels/owner_ledger.py`、`core/delivery_state.py`（已有）
  - 话题目标解析：`app/target_resolver.py`（已有）
  - 模型归谁：`core/model_route.py` 的 `resolve_route`（已有；`core/providers.py`、`core/same_account.py` 是它读的表）
  - 现在能不能接活：`app/availability.py` 的 `evaluate`（已有）
  - 网关插件变了，清掉留着的旧答案：`app/launch_models.py` 的 `on_gateway_plugins_changed`（已有）
  - 角色识别、能力检查与模型/预算绑定：`core/butler.py` + `core/gates.py` + `core/defaults.py`（后续统一）
  - 失败分类与恢复计划：`core/result.py` + `core/failure.py` + `core/recovery.py`（后续统一）
- **自动检查**：
  - 已有：`tests/test_structure.py` 的 `AssistExitTest`、`MemoryWriteTest`、`StateWriteTest`、`CardLimitsAndDirectWriteTest`、`ModelRouteSingleSourceTest`（模型归属只问 `resolve_route`）、`AvailabilityEntryTest`（`app/` 里能不能接活只问 `evaluate`）、`PluginCacheInvalidationTest`（网关插件的缓存只经一个入口清）、`tests/test_look.py`、`tests/test_model_route.py`、`web/scripts/view-raw-state-guard.test.mjs`。
  - 待补：禁止重复档位/Harness 名录、统一写侧入口等只减不增 AST 检查（新增拷贝直接报错）。

### 2. 全员默认一致，不做功能开关和两套配置
- **怎么判**：成熟功能直接默认对所有部署生效，不拆“本机默认”和“同事配置”两套行为；个人偏好收进网页设置，团队定制走扩展或插件能力槽；只有机器路径、端口、代理、凭据、限额等运行参数才能进环境变量。
- **唯一入口**：`core/env.py`（环境变量读写）+ `tests/golden/concepts.json`（`env_categories` 白名单与概念清单）+ `core/plugin_manifest.py`（插件能力槽）。
- **自动检查**：
  - 已有：`tests/test_structure.py` 的 `InventoryTest`、`ConceptFreezeTest`、`PluginSpecSyncTest`（未归类环境变量直接拦截，`legacy_test_only` 只减不增）。
  - 待补：`scripts/concepts.py` 收紧对静态扩展旧钩子（`core/extensions.py`）的新增检查，新扩展能力默认走插件能力槽。

### 3. 四类角色共用同一套配置与能力规则，缺插件或已下线直接拒发
- **怎么判**：管家、负责人、普通话题（含网页话题、直答 `/agent`、群聊、共创支线）和辅助模型，在 Harness 能力检查、模型预设展开（`run_choice`）、思考预算归一化（`core/budgets.py`）与备用切换上共用同一套规则。遇到外部网关插件缺失、供应商已下线或模型不可用时**必须明确拒发并说清原因**，绝不把未知前缀回落成原生账号，也不静默切回原生默认模型。
- **唯一入口**：`core/gates.py`（能力检查，负责人须同时满足工具与只读约束）、`core/butler.py`（显式传状态目录的角色识别）、`core/budgets.py` + `core/defaults.py`（预算与重预算上限）、`core/roster.py`（Harness 展示名）。
- **自动检查**：
  - 已有：`tests/test_matrix.py` 的 `RowsTest`、`ButlerRowTest`、`LeadRowTest`、`TopicRowTest`、`WebRowTest`、`ExternalRowTest`；`tests/test_availability_matrix.py` 的跨入口可用性矩阵（管家、负责人、普通话题、辅助模型、设置页与网页 5 个入口 × 5 类场景，做不到的格子写进 `KNOWN_GAPS`，现在是空的）；`tests/test_structure.py` 的 `NoSilentJudgeFallbackTest`（辅助模型不静默回退，新 Harness 要登记）。
  - 待补：在 `tests/test_matrix.py` 补齐角色配置行、直答行与共创支线行；在 `tests/test_structure.py` 补齐统一备用接口检查。

### 4. 网页和飞书共用后端状态与操作入口，界面层只管展示
- **怎么判**：读侧的专项状态、话题色调、受阻态、恢复按钮列表与模型展示名由后端一次算清并输出结构化字段（界面不靠中文词反向猜状态，也不靠前端正则猜模型和通道）；写侧的停止、恢复、换配置、专项收尾、答题等前置校验与副作用由统一后端入口完成，渠道和网页只负责收参数与渲染。
- **唯一入口**：`core/look.py`、`core/projects.py`（专项状态视图），以及后续抽出的统一话题视图、恢复计划与写侧命令入口。
- **自动检查**：
  - 已有：`tests/test_look.py`、`tests/test_ui_rules.py`（视觉与文案）、`web/scripts/cross-view-consistency.test.mjs`、`web/scripts/view-raw-state-guard.test.mjs`、`CardWriteTest`、`CardActionTableTest`。
  - 待补：在 `tests/test_matrix.py` 补齐双端读写对拍测试（同一份状态驱动飞书与网页，刻意差异必须显式登记）；在 `tests/test_structure.py` 补齐禁止中文状态反解与前端猜模型检查。

### 5. 错误码、熔断与恢复动作共用一套口径，分清“真用不了”和“临时抖动”
- **怎么判**：一套统一错误码（`core/result.py` 的 `ERROR_CODES`）贯穿任务结算、恢复卡、网页报错、辅助模型熔断、自动重试、故障切换和运维诊断；明确区分“真用不了”（缺插件、下线模型、凭据或登录失效、账号池整组耗尽、网关额度锁定）与“临时抖动”（单次限流、临时 5xx），不让不同子系统按各自私抄的词表互相打架。
- **唯一入口**：`core/result.py`（统一错误码与默认文案单表）、`core/failure_rules.py`（共享错误分类规则）、`core/failure.py`（原因与下一步解释）、`core/recovery.py`（恢复动作入口）。
- **自动检查**：
  - 已有：`tests/test_status_matrix.py`、`tests/test_structure.py` 的 `MidStateTest`。
  - 待补：错误码词表完整同步检查（核对各文案表无遗漏、无未登记伪码）与运维诊断 Harness 全覆盖检查。

### 6. 修“这里好使、那里不好使”必须走完三步
- **怎么判**：排查到某入口报错而另一入口正常时，不允许只在报错处打单点补丁并复制一段判断逻辑。必须在同一批或紧随的治本改动里完成三步：
  1. **搜副本并合到一处**：先查清同类判定散落在哪几个模块，合并进唯一入口；
  2. **补全跨入口回归测试**：覆盖管家、负责人、普通话题、辅助模型与设置页，并在改前验证新测试必败（`scripts/test_map.py prove`）；
  3. **加结构检查锁死回退**：在 `tests/test_structure.py` 补上 AST 扫描或只减不增白名单，确保后续新代码再写一份副本时直接过不了合入检查。
- **自动检查**：`scripts/land.py` 批量合入固定执行词表/隐私/文案检查、`scripts/privacy_check.py --since`、`scripts/code_taste_check.py --strict`、扩展冒烟与全量测试（内含 `test_structure` 与 `test_matrix`）；CI（`.github/workflows/ci.yml`）另执行 `pyflakes`、`code_taste_check.py --strict`、`privacy_check.py` 与文档链接检查。概念清单没有单独的 CI 步骤，由全量测试里 `test_structure` 的 `ConceptFreezeTest` 核对；本地改了概念时手动跑 `scripts/concepts.py --check`。
