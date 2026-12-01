# 云文件系统上的本机运行锁

`COVEY_LOCK_ROOT` 把互斥锁文件显式移到本机的运行目录。所有记录、会话所有权、保存的回复、配置、日志和轮换后的日志都留在原来的持久路径。没有自动回退：不设这个变量时，Bridge 照旧对原文件用 `flock`，锁不受支持的错误也照旧抛出。

这个模式只支持**一台写入主机，上面可以有多个协作的进程**，不是分布式锁。所有碰同一份持久状态的进程都必须在这台主机上运行，看到同一个运行文件系统和同样的规范云路径，并使用完全相同的设置。各自挂载私有 `/dev/shm` 的不同容器之间不互斥；解析到不同路径的挂载别名之间也不互斥。

## 配置

在 Linux 写入主机上，用内存文件系统里只属于本用户的目录：

```bash
export COVEY_LOCK_ROOT="/dev/shm/lark-bridge-locks-$(id -u)"
```

- Bridge 以权限 `0700` 创建最后一级目录，它的上级目录必须已经存在。已有目录必须属于当前有效用户，权限正好是 `0700`。
- 运行文件必须是普通文件、只有一个硬链接、属于该用户、权限 `0600`。
- 运行目录路径或锁文件里有符号链接、上级目录可被他人写入、相对路径、空值，都拒绝。`/dev/shm` 这类带 sticky 位的共享上级目录允许。
- 设置无效时绝不回退到云上的锁。运维要自己选一个本机、`flock` 可用的内存文件系统；代码不会从目录名推断持久性或文件系统是否支持。

Manager、服务注册和管理命令、Bridge、任务进程、网页服务和后端进程都要用同一个值。Manager 的服务清单本来就会保留这个不含凭据的 `COVEY_*` 设置，Bridge 和它的任务进程从清单拿到它；管理命令（`covey_service.py` 的 `set`、`unset`、`start`、`stop`、`restart`、`launch`，`covey_plugins.py enable|disable`）在终端没设时从服务清单读（`service/manager.py` 的 `adopt_lock_root`），并带给它顺手拉起的 Manager。终端设的值和清单不同、或服务根下几份清单不一致时它们拒绝：`config.lock` 是整个服务根共用的，两个锁目录等于没有互斥。

话题里跑的 `covey repo`（建话题的 worktree 和只读 worktree、记 `runs/<任务键>/repos.json`）、`covey history` 建索引，以及换主目录、设备回收这几把锁也都经 `core/file_lock.py`，同样落在这个目录：它们从任务进程继承这个变量，Codex 的 `workspace-write` 沙箱把它列进可写目录（`backends/codex/appserver.py` 的 `lock_roots`）。Antigravity 管家的工具预算钩子（`backends/agy/budget_hook.py`，只用标准库）锁不了这个模块，由 `backends/agy/home.py` 在预算状态里写上计数在这个目录里的锁文件（`core/file_lock.py` 的 `runtime_path`），钩子锁它。没设这个变量、文件系统又不支持 `flock` 时，`covey repo use` 和建历史索引直接说要设它，不再抛 `Errno 38` 的堆栈或说成“另一个历史索引正在建”。部署锁 `<服务根>/deploy.lock` 仍在原文件上加锁（`scripts/deploy_bridge.sh` 和 `service/manager.py` 的 `deploy_lock` 共用），服务根所在的文件系统要支持 `flock`。`tests/test_runtime_locks.py` 的 `test_every_flock_locks_a_file_from_file_lock` 核对包里每处 `fcntl.flock` 都锁 `core/file_lock.py` 打开的文件，例外逐个写明原因；新加的锁照这个写法。

上述任一进程在运行时，不要改这个变量，也不要替换目录。在云上锁和运行锁之间切换前，先停下并排空所有写入方，包括旧 release 的任务进程：新旧两种锁模式混用时互不排斥。

锁文件名是原锁路径规范化后的 SHA-256 加 `.lock`。映射覆盖记录和卡片的旁路锁文件、会话状态、原生会话守卫、保存的结果、任务进程的运行锁（`runs/<任务键>/runner.lock`，见[排队与任务进程](architecture.md#排队与任务进程)）、Manager 配置、日志轮换、飞书网页服务，以及扩展后端的会话租约（见公司扩展 README 的 扩展 Harness 诊断一节）。日志轮换只移走互斥锁，复制和截断仍作用在原日志的 inode 上。

持有锁的最后一个描述符关闭时，内核释放这把锁，进程退出或被 SIGKILL 也一样。锁文件保持为空并被复用，没有常驻的打开描述符登记表。在线维护从不删除运行锁（运行锁模式下也不删旧的旁路锁文件），因为等待者可能还拿着旧 inode。**不要运行在线清理锁文件的程序。** 空文件会一直累积到重启；只有所有写入方都停下后才能手工删除。重启后目录和锁会重建，不丢持久记录。

扩展提供的托管方式的开机注册写在扩展自己的 README（「托管开机注册」一节）。
