# 状态服务

状态服务是每个状态目录一个的常驻进程（`bin/covey_state.py serve`，代码在 `covey/state/`），独占打开当前状态目录对应的 SQLite WAL 主库，其他进程统一通过本机 Unix socket 访问它，避免多进程直接并发写网络盘文件。

服务按状态目录所在盘型自动分层，不设功能开关环境变量：
- **状态目录在本地盘**：原地打开 `<状态目录>/state/covey.sqlite`（`EXCLUSIVE + WAL + FULL`、`wal_autocheckpoint=0`、`mmap_size=0`），在库线程内定时做轻量 `PASSIVE` / `TRUNCATE` checkpoint 与目录巡检；
- **状态目录在网络盘**（NFS / SMB / `virtio_pfs` / `pfuse` 等，由 `covey/state/fs.py` 自动识别）：在本机持久盘打开独占 SQLite WAL 主库（`EXCLUSIVE + WAL + NORMAL`、`wal_autocheckpoint=0`、`mmap_size=0`、`cache_size <= 128 MiB`、Python 3.12+ 开启 `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`），热路径零同步网络盘 I/O；后台以不可变纪元目录和定长双槽心跳将带链式校验和的 WAL 增量段与 Cycle 边界冻结快照异步写回 `<状态目录>/state/replica/epochs/`。

当前版本保持 `state/mode.json` 默认 `mode = "file"`、`flip_hold = False`，为后续切库准备了全部 23 张业务表 + `meta` 表与管理 RPC；每个注册服务同时托管一个走本地盘模式的本机页面库实例（目录由 `place.page_state_dir` 推导、不读环境变量、不碰网络盘，套接字由 `place.page_socket_path` 推导，启动前按 `0700` 建目录）。

## 为什么是一个独占进程与双槽无 flock 租约

网络盘上既不能允许多个进程直开同一个 SQLite 文件，也不能依赖会触发挂死或 `ENOSYS` 的网络盘 `flock`。状态服务采用两层隔离：

1. **本机单实例锁**：Linux 上使用抽象 socket `lark-bridge-<uid>-statedb-<key>`，进程退出由内核自动释放；macOS 等系统使用本机锁目录里的 `state-<key>.instance` 文件锁。
2. **网络盘不可变纪元与定长双槽心跳（`covey/state/lease.py`）**：
   - 抢占新纪元时通过 `os.link`（硬链失败回退 `O_CREAT | O_EXCL`，并在 `EEXIST` 后先用 `os.path.samestat` 识别己方 NFS 重传）原子创建不可变的 `epochs/ep-<E>.claim`；**任何清理逻辑都永不删除 `.claim` 文件**，畸形或 0 字节 `.claim` 也不删改，一律转入 60 秒单调时钟观察窗。
   - 抢占成功后立刻预分配定长 4096 字节双槽 `ep-<E>.hb.0` 与 `ep-<E>.hb.1`（实写零块并 `fsync`，不用稀疏截断），随后每 10 秒轮流原地 `os.pwrite + os.fsync` 推进单调 `hb_seq`（帧格式为 4 字节 CRC32 + 4 字节长度 + UTF-8 JSON + 零填充），常规满配额下无需分配新块或新 inode。
   - 同容器快速接管仅当 `boot_id`、`pid_ns`、`net_ns` 三者全等且 `/proc/<pid>/stat` 第 22 字段确认原进程已退出才生效，避免共享宿主机 UTS 的不同容器互相误杀；跨容器与跨主机统一使用接管方本机 `time.monotonic()` 连续观察 60 秒（缺失心跳编码为 `None` 哨兵，读错或 CRC 错立刻重置计时器）。
   - **45 秒纯内存写前检查**：心跳线程在 `pwrite + fsync` 之前记录 `t_start = time.monotonic()`，仅在 `fsync` 成功返回后刷新内存锚点；库线程每次开启写事务前执行纯内存判断 `now - last_hb_lease_start_mono < 45.0`，超时立刻自主切入只读保护态 `degraded_ro` 拒绝写入（`busy: replica_isolated`），早于他机 60 秒接管线至少 15 秒。
   - **穿透负缓存的只读恢复与退出码 78**：离开 `degraded_ro` 恢复可写前，必须向服务端原子抢占 `ep-<E+1>.claim` 穿透 NFS 目录负缓存；若撞 `EEXIST` 说明已有他机合法接管，本机立刻通过 `sqlite3.backup()` 导出完整可独立打开的孤儿库 `<local_dir>/orphaned/ep-<E>-<时间戳>.sqlite` 与 `.changes.jsonl`，并以退出码 **`78`**（`FENCED`）退出。

## WAL 链式复制、短窗口快照与先抢后播冷恢复

- **链式校验和复制（`covey/state/wal_ship.py`）**：按 32 字节 WAL 头魔数（小端 `0x377f0682` / 大端 `0x377f0683`）与每帧累计 `(cksum1, cksum2)` 逐帧校验，遇半写或脏帧立刻止步不推进偏移，聚合压缩（`gzip` level 1）写入 `epochs/ep-<E>/wal/` 并原子刷新 `ep-<E>/manifest.json`。
- **Cycle 边界截断与短窗口 `snapshot_pin`**：读 `-wal` 与执行 `PRAGMA wal_checkpoint(TRUNCATE)` 共用 `wal_rotate_lock`，锁内二次校验 `shipped_offset == wal_end` 防止覆盖未发送帧；生成快照仅在本地流式拷贝主库副本期间（通常不足 1 秒）持 `snapshot_pin` 且由 `try/finally` 保证释放，后续 `PRAGMA integrity_check`、压缩与上传全在无钉副本上进行；停机或 `drain` 时立即触发 `cancel_snapshot` 抢占中止后台快照，把全部 8 秒硬预算留给增量 WAL `flush_sync()`。
- **先抢后播冷恢复与两档满盘（`covey/state/recover.py`）**：网络盘模式下先绑本地 socket 监听（恢复期间 `ping` / `hello` / 非排空 `status` 立即应答，标明 `warm=False, recovering=True, lease_state`），再执行“观察等待 → 先抢 `ep-<E_new>.claim` 并预分配 `.hb.{0,1}` 启心跳 → 降序扫描 `< E_new` 最高合法 `manifest.json` 回放”。多 Cycle 回放每轮显式关闭连接并清理 `-wal/-shm`；全量通过 `PRAGMA integrity_check`、完成迁移与 `TRUNCATE` 后再原子替换上线，并立即写出跨纪元继承的 `ep-<E_new>/manifest.json`（所有路径相对 `epochs/`）。若连 `.claim` 也报 `EDQUOT`/`ENOSPC`，则拉回本地后以只读保护态 `unclaimed_ro` 上线，后台持续重试抢占补齐增量后再开放写入。
- **1a-1 旧库承接与自愈隔离**：若 `epochs/` 下没有合法 `manifest.json` 而网络盘上存在旧版 `state/covey.sqlite`（含可能并存的 `-wal`），自动连同 `-wal` 拷入本地合并升级到 `schema_version = 2` 并发布首份基线快照；每次网络盘成功启动幂等补写 `meta.json`（满盘记 `meta_sync_pending` 后台重试，不退出 73）并将残留旧库改名为 `.v1-archived`。网络盘模式下本机库坏库不写网络盘 `corrupt.json`，自愈次数（10 分钟最多 2 次）记在本机锁目录 `state-<key>.heal.json`。

## 文件在哪

状态目录 `<状态目录>/state/` 下：

| 文件 | 谁写 | 是什么 |
| --- | --- | --- |
| `covey.sqlite`、`covey.sqlite-wal` | 本地盘模式服务 | 本地盘模式的 SQLite 主库与 WAL（23 张业务表 + `meta` 表）；网络盘模式下主库位于 `--local-dir` 指定的本机持久盘 |
| `replica/epochs/` | 网络盘模式服务 | 不可变 `ep-<E>.claim`、预分配 4096B 双槽 `ep-<E>.hb.{0,1}` 与各纪元 `manifest.json` / `snapshots/` / `wal/` |
| `mode.json` | 服务（缺了时建成 `file`） | `{"mode": "file"或"db", "flip_hold", "mode_epoch"}`；记录归文件还是归库的唯一真相源。写入和写入前的读每次现查；网页和看板读内存副本时（`file_cache.reading()`）沿用最多 1 秒前查到的模式（`state_adapter.MODE_KEPT`），所以切换模式后要等满 1 秒，才能当作所有读都换过来了 |
| `meta.json` | 服务 | 表版本与 `generation`，给拉起方检查避免旧代码误开新表 |
| `service.json` | 服务 | 正在运行的服务进程号、socket、锁目录、本机主库目录、日志目录与版本 |
| `stopped.json` | `covey state stop` | 停用标记：有它时谁都不拉起 |
| `corrupt.json` | 本地盘模式服务 | 库损坏标记：有它时谁都不拉起，要人工处理 |

本机锁目录（`COVEY_LOCK_ROOT` 或 `/tmp/covey-state-<uid>`，`0700`）里：

| 文件 | 是什么 |
| --- | --- |
| `state-<key>.sock` | 服务监听 socket，`0600`（路径最长 100 字节） |
| `state-<key>.exit.json` | 非零退出前写下的退出码、时间和原因，留最近 10 次 |
| `state-<key>.corrupt` | 状态目录盘不可写时的本地损坏标记回退文件 |
| `state-<key>.heal.json` | 网络盘模式下本机库自愈计数（10 分钟内最多 2 次） |

## 谁拉起它与退出码退避

自动拉起和换版由 `covey/service/state_host.py` 负责（Manager 每 5 秒巡检、受管 Bridge 补位、手动使用 `covey state start`）。拉起 v2+ release 时由 `state_host.py` 只读查询本机日志与库目录并传入 `--local-dir` / `--log-dir`；`state/cli.py` 与 `state/server.py` 本身不导入上层路径模块也不读环境变量，缺省优先读 `service.json`，再回退 `place.default_local_dirs()`。换版要求服务同时满足 `not busy` 且 `warm == True`。

| 退出码 | 意思 | 之后 |
| --- | --- | --- |
| 0 | 排空退出（`drain`、SIGTERM、`covey state stop`、状态目录移除）、有停用标记或另一实例已持有单实例锁 | 不记入 `exit.json` |
| 73 | 盘满（本地盘写满或网络盘模式下本机盘剩余不足 2 GiB） | 等待 60 秒再试 |
| 75 | 本地盘锁或盘 I/O 丢失（`EIO`、`ESTALE`） | 立刻重拉；30 秒内连续 3 次按 `1/2/5/10/30` 秒退避 |
| 76 | 库损坏（`malformed`、`file is not a database` 或自愈超限） | 写损坏标记，不再自动拉起 |
| 77 | 表版本高于当前代码支持的 `SCHEMA_VERSION` | 什么都不写直接退出 |
| 78 | `FENCED`（跨机/跨容器已被新纪元合法接管） | 先导出完整孤儿库再退出；`state_host.py` 走独立长退避 **`(60, 120, 240, 300)` 秒**，不受稳态运行时间复位，不与普通失败或 75 混算 |
| 1 | 其他启动失败（锁超时、socket 绑不上等） | 按 `1/2/5/10/30` 秒退避重拉 |

## 协议与操作

socket 上每帧为 4 字节大端长度 + UTF-8 JSON 对象（上限 8 MiB，分页单帧上限 4 MiB / 500 行）。

- 握手与探活：`ping`（免握手，返回 `warm`、`recovering`、`tiered`、`lease_state`、`replica_state`，网络盘模式下另附租约纪元 `lease_epoch` 与库逻辑纪元 `epoch` 区分）、`hello`（协商 `PROTO_MIN=1 .. PROTO_MAX=3`，默认客户端保持 `CLIENT_PROTO=2` 以兼容滚动升级，需要增量订阅与错误详情的客户端可显式握手 `hello(proto_min=3, proto_max=3)`）、`drain`；
- 状态与配置：`status`（排空时先返 `busy`，非排空恢复期直接返回元信息）、`mode.reload`、`mode.flip`（网络盘模式下受 45 秒写前检查保护）；
- 数据与运维：`channel.reserve_card_seq`（仅递增 `card_sequences`，不写 `changes`）、`backup.create`（在库线程上用 sqlite `backup()` 复制同一时点的库并 `integrity_check`、算 sha256；每日备份在库模式下用它，见 `core/backup.py`）、`changes.since`（经 `covey.state.db.check_cursor` 校验代际与裁剪下界，变更流提交后通过 `change_cond` 通知监听者，并在结果里返回系统键 `last_delta_seq`）、`changes.watch`（在 `Service.answer()` 独立分派、不进入 `DATABASE_OPS`；独立并发上限 `WATCHERS_MAX=16` 超限返 `busy` 不挤占 `CLIENTS_MAX=256`；`wait_ms` 钳位 `[0, 30000]`、`limit` 钳位 `[1, 500]`；先跑短查询校验游标——`after_seq == min_changes_seq - 1` 合法衔接——并受 `wire.page()` 4 MiB 单帧约束，无新行时在连接线程等待 `change_cond`，不占库线程也不计入 `SLOW=1.0s`，被写入或退服 `drain`/`fail`/`SIGTERM` 唤醒后单帧返回；`handle_signal()` 严守无锁信号安全，由 `_serve_loop` 收尾与 `drain`/`fail` 唤醒等待者）、`kv.put`、`kv.get`、`kv.list`、`kv.delete`；
- 24 表白名单短事务读写（`covey/state/ops.py`）：`table.get`、`table.list`、`table.count`、`table.upsert`、`table.delete`、`tx.batch`（单 `BEGIN IMMEDIATE` 原子批处理）、`meta.get`、`meta.put`、`meta.next_seq`、`meta.raise_seq`、`client_op.claim`、`client_op.finish`、`topic.mark_seen`、`page_op.put`、`channel.upsert`、`channel.delete`；全部表名、列名与过滤运算符均受白名单约束，写入统一经 45 秒租约写检查并按表规则同事务追加 `changes`（`client_ops` 与 `card_sequences` 永不追加 `changes`）；写非 `quiet` 可推表（`turns`/`checkpoints`/`topics`/`questions` 与 `workflows` 的 `page_op:` 行）时同事务推进系统键 `meta.last_delta_seq`（在 `changes.since`/`changes.watch`/`status` 带出）；
- 原子页面收件与 24 小时清理：`page_op.put` 在单事务内按 `op_id` 与 `req_hash` 查重（同内容返 `duplicate=true, seq=0`、不同内容报 `conflict`），首次写入从 `meta.next_page_op` 取持久递增整数 `n` 写入 `workflows(kind='page_op', state='accepted')` 并加入客户端 `replay_safe` 白名单；后台巡检每 5 分钟清理满 24 小时的 `changes`（同步推进 `meta.min_changes_seq`）、`turn_steps` 与已结束的 `page_op`（`done`/`failed`/`expired`/`uncertain`，绝不删 `accepted`/`running`），步骤和收件直接按 SQL 删除、不写变更行；表版本保持 `SCHEMA_VERSION = 3` 不升，`db.migrate()` 与 `schema.create_tables()` 无条件幂等补齐 4 个增量索引（`turns(updated_at)`、`changes(entity_type, seq)`、`questions(updated_at)`、`workflows(kind, updated_at)`），保证回滚旧版 v3 核心可无缝重开同一库文件；
- 通用写的边界（`ops.py`）：
  - `table.delete` 必须且只能给一个非空的 `key` 或 `where`，不能清整张表；`changes`、`meta`、`card_sequences`、`client_ops` 不走通用删除。
  - `table.upsert` 不写 `client_ops`：幂等记录只经 `client_op.claim` / `client_op.finish` / `client_op.put` / `client_op.delete` 写，已完成的认领不会被覆盖，`finish` 的 `req_hash` 对不上返回 `conflict`；同一持有者重发 `claim` 拿回原认领。
  - 只带主键的 `table.upsert` 是“没有才插入”，已有行时返回 `inserted=false`，不追加 `changes`。
  - `meta.put` 不写系统键和序号键（`next_topic_number` 一类）；序号只升不降，用 `meta.next_seq` 取号、`meta.raise_seq` 抬高到至少某值。
  - 一个事务的回复超过帧预算（`RESULT_BUDGET`）时在提交前回滚，返回 `too_large`，什么也不写；事务失败时内存里的 `meta` 镜像一并恢复，`status` 和 `meta.get` 读到的一致。
- 客户端重发（`covey/state/client.py`）：请求没发出去是 `Unreachable`，可以重发；发出去了却没收到回音是 `Uncertain`（`Unreachable` 的子类），只有 `replay_safe` 的操作（读、幂等写、带持有者的认领、`page_op.put`）会自动再发一次，其余交调用方判断。上层把 `Unreachable` 与 `Refused` 合称 `state_adapter.UNAVAILABLE`，读路径按“这次没读到”处理，不当成“没有”。
- 错误码与结构化详情（`wire.CODES`）：`bad_request`、`unknown_op`、`proto_unsupported`、`not_found`、`conflict`、`mode_changed`、`cursor_expired`、`generation_changed`、`too_large`、`busy`、`corrupt`、`internal`。`error` 帧默认保持 `{"code", "message"}` 两字段；当服务端附带结构化 `detail` 时携带可选 `"detail"` 字段（`generation_changed` 与 `cursor_expired` 均附 `{"reason": "generation_changed" | "trimmed", "generation": "<cur>", "min_seq": N, "head_seq": M}`，`detail` 为空时不写该键以保持兼容）。

## 命令

`covey state <serve|status|stop|start> --state-dir <状态目录> [--lock-root <锁目录>] [--local-dir <本机库目录>] [--log-dir <日志目录>] [--wait <秒>] [--json]`

- `start` 默认等待 25 秒；若 `ping()` 显示网络盘服务正处于 60 秒观察窗（`lease_state == "observing"` 或 `recovering == True`）且未显式传 `--wait`，自动将等待上限放宽至 85 秒。
- `stop` 写 `stopped.json` 并请求排空，默认最多等 25 秒（可用 `--wait` 覆盖）。

## 改它的代码

- `covey/state/` 只能导入标准库和 `covey.state` 自身，禁止导入 `covey.core` 等任何上层包，也禁止读取环境变量；`covey/state/__init__.py` 保持空文件。`tests/test_structure.py` 的 `StateServiceTest` 与 `LAYERS` 守护这些约束。
- 修改 `version.SOURCES` 中任一服务端文件时，必须递增 `SERVICE_VERSION` 并在 `tests/golden/state_service.json` 登记新版本摘要。
- 不为状态服务新增功能开关环境变量，全员配置默认一致。
