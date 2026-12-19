# 状态服务

状态服务是每个状态目录一个的常驻进程（`bin/covey_state.py serve`，代码在 `covey/state/`），一个人独占打开 `<状态目录>/state/covey.sqlite`。以后任务记录这类要并发读写的状态改由它来读写，别的进程都通过它的 socket 问它，不再各自去碰网络盘上的文件。

现在这一版只有基础服务：服务起得来、能换版本、出事时自己记下原因，Manager、Bridge、`covey doctor` 和部署脚本都认识它；**还没有任何记录走它**，`state/mode.json` 一直是 `file`，Bridge 和任务进程照旧读写文件。它没在运行、起不来或者损坏，都不影响收消息和跑任务。

## 为什么是一个独占进程

网络盘（NFS）上的 SQLite 只许一个进程独占打开。`covey/state/db.py` 按这个顺序设：

1. `locking_mode=EXCLUSIVE`：在读任何东西之前设，WAL 的索引留在这个进程的内存里，网络盘上不生成 `-shm` 文件；
2. `journal_mode=WAL`；
3. `synchronous=FULL`：回了“写好了”的提交，机器断电也还在；
4. `wal_autocheckpoint=0`：不让某次写顺手做一次大 checkpoint，服务自己每 30 秒或 WAL 满 4 MiB 时做一次小步的 `PASSIVE`，空闲 60 秒且 WAL 文件超过 16 MiB 时做一次 `TRUNCATE` 把盘还回去。

第一次写拿到排他锁之后，同一台机器或别的机器上的第二个进程，甚至同一进程的第二个连接，都只会得到 `database is locked`。所以读写都得走服务。

用 `immutable=1` 打开活库来“只读看一眼”是错的：它跳过 WAL，上次 checkpoint 之后写的东西都看不到。要看库里有什么，问服务（`covey state status`），或者先停服务再打开。

## 文件在哪

状态目录的盘上，`<状态目录>/state/` 下：

| 文件 | 谁写 | 是什么 |
| --- | --- | --- |
| `covey.sqlite`、`covey.sqlite-wal` | 服务 | 库和它的 WAL。现在只有 `meta` 表：表版本、`generation`（建库时生成，换库才变）、`epoch`（每启动一次加一） |
| `state.log`（`.1` 到 `.3`） | 服务 | 服务的日志，超过 4 MiB 自己轮转，跟拉起它的是哪个版本无关 |
| `mode.json` | 服务（缺了时建成 `file`） | 记录归文件还是归库：`{"mode": "file"或"db", "flip_hold", "mode_epoch"}`。**模式只有这一个来源**，服务和每个客户端都照它 |
| `meta.json` | 服务 | 表版本和 `generation`，给拉起方在启动旧代码之前看一眼（见下文退出码 77） |
| `service.json` | 服务 | 正在运行的那个服务的进程号、socket、锁目录、版本，给 `covey state status` 找它 |
| `stopped.json` | `covey state stop` | 停用标记：有它时谁都不拉起 |
| `corrupt.json` | 服务 | 库损坏标记：有它时谁都不拉起，要人来处理 |

本机的盘上，服务的锁目录（`COVEY_LOCK_ROOT` 的值；没设时用 `/tmp/covey-state-<uid>`，`0700`，只属于本用户）里：

| 文件 | 是什么 |
| --- | --- |
| `state-<key>.sock` | 服务的 socket，`0600`。`<key>` 是状态目录规范路径的 SHA-256 前 24 位，和 Manager 给服务清单起名用的一样 |
| `state-<key>.exit.json` | 服务每次非零退出前自己写下的退出码、时间和原因，留最近 10 次 |
| `state-<key>.corrupt` | 状态目录的盘写不进去时，库损坏标记写在这里 |

socket 路径超过 100 字节时服务拒绝启动（socket 地址最长 104 到 108 字节），换个短一点的锁目录。不走 `/proc/self/fd` 绕。单实例锁在 Linux 上是抽象 socket `lark-bridge-<uid>-statedb-<key>`，进程一退出内核就收回，不留文件；没有抽象 socket 的系统（macOS）上用锁目录里 `state-<key>.instance` 的 `flock`。

`state/` 不进每日备份（`covey/core/backup.py` 的 `NOT_BACKED_UP`）：网络盘上正在写的 SQLite 不能整个打包，库的备份以后单独做。

## 谁拉起它

只有三个地方会拉起或替换它（自动拉起和换版在 `covey/service/state_host.py`，手动拉起在 `covey/state/cli.py`）：

- **Manager**：每 5 秒看一遍每份要运行的服务清单（`service/manager.py` 的 `ensure_state`）。在 Manager 自己的循环上最多花 1 秒 ping 一下，拉起和替换放到线程里做，不卡 Manager；
- **Bridge**：只在 Manager 下运行（有 `COVEY_MANAGED`）、服务清单跑的是某个 release 的 `bin/covey_bridge.py` 时，每 5 秒也看一次（`state_host.watch`）。这是给还不认识状态服务的旧 Manager 补位的；手工跑的 Bridge 和测试里的 Bridge 不管它；
- **`covey state start`**：人手动拉（位于 `covey/state/cli.py`）。

自动拉起时用的是服务清单里那份 release 的代码和 Python（Manager 常常比 Bridge 旧，照样拉 Bridge 那份），在独立会话里运行，工作目录 `/`，环境只带 `PATH`、`HOME`、`USER`、`LANG`、`LC_ALL`、`TZ`，输出追加到 `state/state.log`；手动执行 `covey state start` 时用当前这份 release 的代码启动并继承当前 shell 的环境变量（服务代码本身不读环境变量）。Manager 或 Bridge 退出时服务继续运行，下一个 Manager 按 socket 找到它。每个拉起的进程都有一个线程等它退出，不留僵尸进程。

拉起之前先看要不要拉（`state_host.hold`）：

- 有停用标记或损坏标记：不拉；
- `meta.json` 说表版本比这个 release 的代码新：不拉；
- 最近 10 分钟里服务自己写下的退出：最后一次是 73（盘满）就等 60 秒；75（锁丢了）立刻重拉，但 30 秒内连续 3 次就按 1、2、5、10、30 秒退避；其他非零退出码按连续次数退避 1、2、5、10、30 秒。
- 这个拉起方上次拉起的进程还在运行（在等单实例或库的锁）：不拉第二个，运行 60 秒还不应答就在日志里说一句。

有锁目录时，拉起方先按其他锁目录一样建好并检查它（`covey/core/file_lock.py` 的 `open_root`：只属于本用户、`0700`、上级目录别人写不了），锁目录和拉起方自己的不一致就不拉，在日志里说一句。客户端从不碰锁目录。

## 换版本

`covey/state/version.py` 的 `SERVICE_VERSION` 是个只升不降的整数。拉起方按文本读 release 里这份文件（不 import），只在“运行中的版本 < release 的版本 ≤ 拉起方自己代码的版本”且服务不忙时替换：新 release 部署时还没重启的旧 Bridge 读到新服务清单，不去替换，留给新的来。

替换的顺序：

1. 让旧服务排空（`drain`）：它不再接新连接，做完手上的请求，关 socket 但**不删 socket 文件**，关库，放开单实例锁，退出；
2. 拉起方等它不再应答，再拉起新的；
3. 新服务等单实例锁（最多 15 秒）和库的锁（最多 10 秒），在同一目录下绑一个临时 socket、改成 `0600`、开始监听，再用 `os.replace` 盖到 `state-<key>.sock` 上。

整个过程里那个路径上一直有 socket 文件：客户端要么连到旧的、要么连到新的，或者在两者之间连不上而重试，不会看到“没有这个文件”。

协议版本单独算：`CLIENT_PROTO` 是这个 release 的客户端说的协议，服务回答 `PROTO_MIN` 到 `PROTO_MAX` 之间的。新客户端要新协议时先扩 `PROTO_MAX`；收窄 `PROTO_MIN` 要写一行 `# compat:` 说清到什么时候。

## 退出码和它自己写下的原因

服务常常不是拉起方的子进程（独立会话、被别的版本拉起），拉起方看不到它的退出码，所以每次非零退出前服务自己把原因写进锁目录的 `state-<key>.exit.json`，拉起方、`covey state status` 和 `covey doctor` 都读这个文件。

| 退出码 | 意思 | 之后 |
| --- | --- | --- |
| 0 | 排空了（`drain`、SIGTERM、`covey state stop`、状态目录没了），有停用标记，或者另一个服务已经占着单实例 | 不记；没被停用时下一轮照常拉起 |
| 75 | 锁或盘丢了（`disk I/O error`、NFS 服务端收回了租约、`EIO`、`ESTALE`） | 立刻重拉；30 秒内连续 3 次后退避 |
| 76 | 库损坏（`malformed`、`file is not a database`） | 写 `corrupt.json`（写不进时写锁目录里的 `state-<key>.corrupt`），谁都不再拉起，**不自动恢复**，见下文 |
| 77 | 表版本比这份代码新 | 什么都不写进库就走；拉起方看到 `meta.json` 也不会再用旧代码拉 |
| 73 | 盘满（`database or disk is full`、`ENOSPC`、`EDQUOT`） | `state.log` 单独记一行 `the disk is full`（腾出空间前不再起）；拉起方从这次退出起等 60 秒再试 |
| 1 | 别的：库被另一个进程占着超过 10 秒、socket 绑不上、锁目录不合格 | 退避重拉 |

一个请求出了不信任这个库的错误时，不在同一个连接上重试（缓存可能已经过时），直接按上表退出，交给拉起方重新打开。

## 协议

socket 上一帧是 4 字节大端长度加那么多字节的 UTF-8 JSON 对象，一帧最多 8 MiB，宣称更长的帧不读、直接断开（`covey/state/wire.py`）。

- 请求 `{"id", "op", "args"}`，回答 `{"id", "ok", "result"或"error": {"code", "message"}, "epoch", "generation", "mode"}`，同一连接上按请求的顺序回答；
- 连上先 `hello`（`{"proto_min", "proto_max", "role", "release", "pid"}`），回答双方都会的最高协议；`ping` 不用握手，任何版本的拉起方都能问；
- 现在的操作：`ping`、`hello`、`status`（走库线程）、`drain`；
- 错误码只看 `code`（`bad_request`、`unknown_op`、`proto_unsupported`、`not_found`、`conflict`、`mode_changed`、`too_large`、`busy`、`corrupt`、`internal`），不按 `message` 分支；
- 一次回答里的列表按行数（默认 500）和 4 MiB 两道截断（`wire.page`），说明有没有截掉；
- 读写库的请求都在一个库线程上按到达顺序做，超过 1 秒的记一次慢请求；最多同时 256 个连接。

## 客户端

`covey/state/client.py` 只用标准库：Bridge、任务进程、命令和扩展的隔离解释器都能用。

- `Client` 每个线程一个连接，不会读到别的线程的回答；请求超时或连接出错时把这个线程的连接关掉，下次重连（迟到的回答不会被当成下一个请求的）；
- 调用方给了 `wait` 时，连不上或服务回 `busy` 按 50 毫秒起、翻倍到 2 秒的间隔重试；请求只在服务里排队，客户端自己不排；
- 回答里的 `epoch` 变了说明换了一个服务进程（`epoch_changed`）；
- 客户端只连给它的那个 socket 路径，不拉起服务、不碰任何锁：在 Harness 的沙箱里锁目录的上级目录看不出属主、`covey/core/file_lock.py` 会拒绝，客户端照样连得上。

## 命令

`covey state …` 就是 `bin/covey_state.py …`（`covey/state/cli.py`），每个命令都要 `--state-dir <状态目录>`：

- `covey state status [--json]`：服务在运行时说它自己的情况（进程号、版本、模式、第几次启动、库和 WAL 多大、几个连接），没运行时说为什么（停用了、库损坏、最近几次退出）。在运行时退出码 0，否则 1；`--json` 给脚本用；
- `covey state stop`：写停用标记并让服务排空，等它不再应答；停用后 Manager 和 Bridge 都不再拉起；
- `covey state start`：去掉停用标记，没有服务应答时用这份代码拉起一个，等它应答。库损坏过时拒绝。

`--lock-root` 是服务用的锁目录（`COVEY_LOCK_ROOT` 的值，空串表示没有）；不给时用运行中的服务在 `service.json` 里记下的，那里也没有就用 `/tmp/covey-state-<uid>`。手动 `start` 时最好带上服务清单里的锁目录，不然 socket 和 Manager 找的不在一处。

## 部署

- `scripts/deploy_bridge.sh` 的前置检查 `pre.state_mode`：`state/mode.json` 说记录归库（`db`），或者该文件损坏、不是 64 KiB 以内的普通文件（含悬空软链接、命名管道等）、写了未知模式时，一律按需要库模式处理；只要目标提交里 `covey/state/version.py` 的顶层唯一整数常量 `CLIENT_PROTO` 小于 2 或无法按 AST 解析，就会拦下，`--allow-rollback` 也不放；现在模式恒为 `file`（或缺省），不会拦。
- 部署后 `post.state_service` 记下 `bin/covey_state.py status --json` 的结果，只记录、不判失败，也不进 `covey_doctor --runtime-only` 的结论。
- `covey doctor` 每个服务多一行 `state_service`：在运行时是它的进程号、版本、`epoch`，release 里有更新的版本时多一个 `behind`；没运行时是 socket、停用和损坏标记、最近 3 次退出。这一行只是说明，不会让服务变成 degraded，也不影响运行时状态。
- 内存看门狗不杀它（`service/memguard.py` 的 `GROUP_PROTECTED_CMD_PATTERNS` 里有 `covey_state.py`）。看门狗用的是启用时写下的配置，**部署后要跑一次 `python3 -B bin/covey_memguard.py enable`** 让白名单生效。
- 本机的 Manager 还是旧版本时，由新 Bridge 拉起状态服务；本机 Manager 升级一次之后由 Manager 来管。
- 换锁目录（`scripts/lock_root_switch.py`）停服时，在 Bridge 停下之后让状态服务也排空（不写停用标记），服务恢复运行后由 Manager 或 Bridge 在新锁目录里重新拉起。

## 出事了怎么办

- **库损坏（76）**：不自动恢复、不自动拉起，`covey state status` 和 `covey doctor` 里都能看到损坏标记。现在库里只有 `meta` 表，没有别的数据：先 `covey state stop`，把 `state/covey.sqlite`、`covey.sqlite-wal` 挪到别处留着排查，删掉 `state/corrupt.json`（锁目录里有 `state-<key>.corrupt` 也删掉），再 `covey state start`，会建一个新库（`generation` 变了）。以后库里有记录了，恢复要用库的备份，步骤到时写在这里。
- **盘满（73）**：腾出状态目录所在盘的空间，拉起方 60 秒后自己再试；急的话 `covey state start`。
- **锁一再丢（75）**：多半是网络盘不稳或者有别的机器在开同一个库。看 `state/state.log` 和 `covey state status` 里的最近几次退出。
- **表比代码新（77）**：有更新的 release 用过这个库，部署那个或更新的 release，不要用旧代码硬开。
- **socket 路径太长**：换一个短一点的 `COVEY_LOCK_ROOT`。

## 改它的代码

- `covey/state/` 只 import 标准库和它自己，不 import `covey.core` 等任何别的包，也不读环境变量（要用的都作为参数传进来）；`covey/state/__init__.py` 保持空文件。`tests/test_structure.py` 的 `StateServiceTest` 和 `LAYERS` 守着这几条。
- `version.SOURCES` 里的文件（服务本身的代码）改了，就把 `SERVICE_VERSION` 加一，在 `tests/golden/state_service.json` 的 `versions` 里加一行新版本的摘要，测试会告诉你填什么。`client.py` 和 `cli.py` 不算服务代码，改它们不用升版本。
- 不加给用户的环境变量开关：大家默认都一样。
