# formal：核心状态机的 Lean 模型

这里是 Covey 几个最容易出隐蔽边界问题的状态机的 Lean 4 模型。模型只描述代码里的决策规则，不验证 Python 源码本身；它和代码之间靠 `tests/test_formal_*.py` 绑在一起。

| 模型 | 对应代码 | 证明了什么 | 怎么和代码对齐 |
| --- | --- | --- | --- |
| `CoveyFormal/Inbound.lean` | `covey/core/inbound_ledger.py` 的 `classify` | 有任务记录、有去向或已处理完的消息不会再被路由；只有没提交过、也没有活着的进程拿着时才接管标记 | 决策表逐格对拍；hypothesis 让两个进程按任意顺序投递、路由、抛错、死掉、同 pid 重启，检查同一时刻最多一个在路由、副作用只做一次 |
| `CoveyFormal/Scheduler.lean` | `covey/core/scheduler.py` 的 `memory_eligible`、`dispatch_pass` | 一次派发不会让同一话题跑两个任务、不超过槽位、普通话题不占保留给管家和负责人的槽位；普通任务只在同话题没有更早的任务、没有排着的回答时开跑 | 2808 种排队情形逐个对拍；hypothesis 跑更长的队列检查同样几条规则 |
| `CoveyFormal/JobStatus.lean` | `covey/core/statuses.py` 的 `JOB_TRANSITIONS`、`merge_job_record` | 已结束的任务只会因安全守卫、投递失败后续接、投递修复改状态，且不会回到排队或运行中 | 转换表对拍；把五万多种晚到的写入逐个合并进各种任务记录，检查同样两条 |

`CoveyFormal/Explore.lean` 是几个模型共用的小规模穷举：从初始状态出发走遍有限步内能到的状态，找最短的违反不变式的路径。

## 用法

工具链版本写在 `lean-toolchain`，只用 Lean 核心库，不依赖 Mathlib。

```bash
cd formal
lake build                                  # 编译模型，检查全部证明
lake exe export ../tests/golden/formal      # 重新导出对拍用例
xz -9e -f ../tests/golden/formal/scheduler_dispatch.json
```

改了模型或代码里对应的规则，两边要一起改：先改模型、过证明，再导出用例，最后让 `tests/test_formal_*.py` 通过。证明里不留 `sorry`，不加自定义公理，不用 `native_decide`。

## 模型找到的、写进测试的结论

- 入站消息：路由时如果副作用既没有和任务记录一起写下，也没有按消息 id 去重，路由抛错后 `release_if_uncommitted` 删掉标记，重试会把副作用再做一次（`tests/test_formal_inbound.py` 的 `ModelCounterexampleTest`）。所以每条路由都要么建任务记录，要么让副作用按消息 id 去重。
- 任务状态：投递修复只把状态改回这一轮结束时的样子，不改回排队或运行中（`merge_job_record` 里的 `not in RUNNING`）。
