<p align="center">
  <img src="docs/media/brand/covey-mark.svg" width="76" alt="Covey">
</p>

<h1 align="center">Covey</h1>

<p align="center">
  <sub>一个人，带一支编程 Agent 队伍</sub><br>
  <b>别再自己当调度员：把派活、跟进、盯进度和记规矩交给队伍，你只管提需求和拍板。</b><br>
  开源自托管 · 网页工作台 + 飞书双入口 · Claude Code · Codex · Antigravity · DeepSeek Harness · ACP
</p>

<p align="center">
  <a href="https://github.com/ericxk/covey/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ericxk/covey/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue.svg"></a>
  <a href="https://github.com/ericxk/covey/tags"><img alt="版本" src="https://img.shields.io/github/v/tag/ericxk/covey?label=version"></a>
</p>

<p align="center">
  <a href="#快速开始"><b>快速开始</b></a> ·
  <a href="https://ericxk.github.io/covey/">在线演示</a> ·
  <a href="#架构与运转方式">架构</a> ·
  <a href="#文档">文档</a> ·
  <b>中文</b> | <a href="README.en.md">English</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/10-web-board.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/10-web-board-light.png">
    <img src="docs/media/screenshots/10-web-board-light.png" width="900" alt="Covey 网页工作台看板：要你处理的一键拍板收件箱、专项树、有结果没看、在做，右栏是最近交付、Covey 定时回看、多机状态和额度">
  </picture>
</p>

<p align="center">
  <sub>自托管网页工作台装上演示数据后实拍，不含真实信息。想点着走一遍飞书里的三步流程：<a href="https://ericxk.github.io/covey/">在线演示</a>，或在检出里打开本地 <a href="docs/demo/index.html">三步演示页</a>。</sub>
</p>

同时跑好几个编程 Agent 以后，卡住你的往往不是模型，而是你自己：开一堆终端、切目录切分支、记住哪个会话做到哪、在会话之间抄上下文、隔一会儿看它停没停、同样的话反复交代。你从工程师变成了调度员。

**Covey** 把调度交给一支有明确分工的队伍，直接跑在你自己的开发机上。你在网页工作台或飞书私聊里说一句话，**管家**接住分派；跨几天、需要几条线互相配合的事交给**专项负责人**拆活盯到底；每个**话题**从统一的**主目录**出发，在独立会话和独立进程里各干各的；你定过的规矩留在**记忆**里跟着每一轮走；要等外部结果的活自己**到点回来看**；真正影响线上、删文件或花钱的事，才发一张问题卡等你拍板。

> Covey 本义是“一群鹌鹑”。你不用同时盯着七八个终端窗口，只要带好这一群各自干活的 Agent。

## 为什么是 Covey

- **管家 + 专项负责人：单线直接做完，多线有人盯到底** — 私聊和大厅里只跟管家说话：能答的直接答，要查要改的补全完成标准开成话题。默认话题优先，普通单线事由一个话题自己做完；跨几天、需要多条线配合的事建**专项**，交给严格只读、不写代码的负责人拆活、派发、跟进和收尾，在飞书里发 `/p` 或活跃专项斜杠就能直达负责人。
- **网页工作台 + 飞书双入口：电脑上看全貌，出门拿手机拍板** — 两端读写同一份记录。电脑上打开网页工作台，在看板、大厅、专项页、话题页、记忆页、工作空间页和周期任务页里看长文、翻改动和管全局；手机上在飞书里收提醒点问题卡，或把网页加到主屏幕当 PWA 用。部署、删除、花钱、对外发送、占机器五类事一律先发问题卡等你本人确认，没有默认同意。
- **从统一主目录出发，告别开工前选目录** — 新话题不再开工前锁死单个工作区，一律从部署**主目录**启动，通过**常用路径**（`repos.md`）认识本机和远端的仓库与目录。改代码用 `covey repo use <仓库> --write` 按话题拉独立 worktree、不动主检出，只读查阅复用共享只读 worktree；未登记的目录只进观测记录不悄悄收录，纯外部调研话题自动屏蔽本地路径。
- **有来源、要审核、会自己长的记忆** — 统一收成**规矩、资料、决定**三类，分**全局、专项、话题**三层，冲突听范围小的：全局规矩每轮必带，全局资料由管家和负责人派活时按需挑带，放不下的用 `covey memory search` 查。写入通道锁定来源，自动学和负责人记的不能放行高危五类事；推断全局和放行授权一律先进**待审核**等你点头。平时说“以后、别再、记住”会在轮末自动记下，每周还会提炼反复说的偏好与整理建议，每天按规则收起久未用的资料和决定。
- **自动定时回看、条件回看与周期任务：交出去就能走开** — 等 CI、训练或部署出结果时，话题约好**到点回来看**就结束本轮释放并发，到点自动再查、没变化不打扰。**周期任务**支持“工作日 09:00”“每天 09:00 起每 2 小时”等中文规则，交给管家按需分派；开了 `COVEY_REVISIT_CHECKS=1`（开发中）还能给回看和周期任务配不经模型的条件命令，结果满足或变化就提前叫醒。
- **多设备通道与常驻监控节点：一个入口调动多台机器** — 开了 `COVEY_DEVICES=1`（开发中）后，话题留在主目录，经免密 SSH 和单文件小程序用 `covey device` 跨机读写、跑命令和托管后台任务，远端免装 Harness，全程受七道防护约束，Codex 还能把可写设备直接挂成执行环境。配合按需开启的**常驻监控节点**（`COVEY_NODE_LISTEN`，TLS 主动连回不开端口），在网页「工作空间」里把多机监控曲线和常用路径合一管理。
- **多引擎不绑死厂商，重启升级不中断** — 核心接入 **Claude Code、Codex、Antigravity、DeepSeek Harness（dsh）** 和按需开启的 **ACP 通用协议**，前 4 个都能当管家和负责人，话题中途还能换引擎接着聊。每轮在独立进程里跑，机器人重启升级都不中断；撞上限流、临时故障或请求停滞自动重试恢复，支持多账号额度池接力。

<table>
<tr>
<td width="64%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/11-web-project-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/11-web-project.png">
  <img src="docs/media/screenshots/11-web-project.png" width="100%" alt="网页专项页：负责人对话、话题树与独立模型配置">
</picture>
<br><sub><b>专项与负责人</b>：拆活、派发、跟进都在专项页里，和负责人对话随时可切模型</sub>
</td>
<td width="18%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/13-web-phone.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/13-web-phone-light.png">
  <img src="docs/media/screenshots/13-web-phone-light.png" width="100%" alt="手机端网页看板：要你处理的收件箱、一键拍板与底部导航">
</picture>
<br><sub><b>手机看板</b>：PWA 全屏，一键拍板</sub>
</td>
<td width="18%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/14-web-phone-topic-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/14-web-phone-topic-light.png">
  <img src="docs/media/screenshots/14-web-phone-topic-light.png" width="100%" alt="手机端话题页：话题规矩与问题卡一键作答">
</picture>
<br><sub><b>手机话题</b>：规矩和选择题随身看</sub>
</td>
</tr>
</table>

<table>
<tr>
<td width="50%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/15-web-memory-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/15-web-memory-light.png">
  <img src="docs/media/screenshots/15-web-memory-light.png" width="100%" alt="网页一页式记忆页：展开的待审核建议、全局长期规矩与工作资料、来源标识和话题规矩">
</picture>
<br><sub><b>分层记忆</b>：推断全局、高危放行和重复整理都在待审核里逐条把关</sub>
</td>
<td width="50%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/16-web-workspace-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/16-web-workspace-light.png">
  <img src="docs/media/screenshots/16-web-workspace-light.png" width="100%" alt="网页工作空间页：本机与远端训练机监控趋势图、可写与只读切换以及各机常用路径">
</picture>
<br><sub><b>工作空间与多设备</b>：本机、远端机器监控趋势图与各机常用路径合一管理</sub>
</td>
</tr>
</table>

更多界面：[大厅（浅色](docs/media/screenshots/12-web-hall-light.png) · [深色）](docs/media/screenshots/12-web-hall.png) · [周期任务与条件触发（浅色](docs/media/screenshots/17-web-schedules-light.png) · [深色）](docs/media/screenshots/17-web-schedules-dark.png) · [飞书卡片一览](#飞书卡片与交互演示) · [在线三步演示](https://ericxk.github.io/covey/)（本地 [demo/index.html](docs/demo/index.html)）

## 快速开始

前提：Linux 或 macOS，Python 3.10+，Node.js 和 npm（没有 `lark-cli` 时安装器用 npm 补装）；本机已装好并登录 Claude Code、Codex 或 Antigravity 里的任一个；一个飞书账号（手机扫码即可）。

```bash
git clone https://github.com/ericxk/covey.git && cd covey
./install --web      # 终端出二维码时用飞书手机端扫一次；不装网页工作台可省略 --web
```

安装器靠手机扫码走完建应用、补权限、配事件和斜杠命令、建主目录与后台服务托管，并等你在飞书私聊里发出第一句话、拿到回答才结束。常用选项：

| 选项 | 做什么 |
| --- | --- |
| `--web` | 在本机自托管网页工作台（需 Node 22+ 和 npm；不传时满足条件也会在终端问一次） |
| `--web-public ADDR` | 网页工作台开启公网 HTTPS 直连，`ADDR` 为 IP、域名或 `auto`（隐含 `--web`） |
| `--workdir DIR` | 接管已有目录作为主目录（不改动原目录文件）；不传则新建 `<数据根>/home` |
| `--showcase` | 演示套餐：在默认开启项外再打开多参与者协作与项目简报（`COVEY_COLLAB=1`，开发中） |
| `--no-import` | 跳过新装后的首次导入（默认只读扫描本机近 90 天 Claude Code / Codex 会话建历史检索和常用路径） |

- **没有 Claude Code 也能装**：管家和负责人自动切到本机调通的 Codex 或 Antigravity，见[安装 · 没有 Claude Code 时](docs/install.md#没有-claude-code-时)。
- **飞书全栈应用平台部署**：飞书企业开通了能建全栈应用的平台时，一条命令即可把网页工作台部署到你自己的应用里，网址、HTTPS、飞书登录和私聊顶栏「工作台」标签自动配齐，见 [web/README.md](web/README.md#部署)。
- **装好以后的第一句话与日常用法**：先看一页纸的[五分钟上手](docs/quickstart.md)，再看[使用指南 · 第一次使用](docs/usage.md#第一次使用)。

## 架构与运转方式

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/brand/workflow-zh-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/brand/workflow-zh-light.svg">
    <img src="docs/media/brand/workflow-zh-light.svg" width="900" alt="Covey 整体架构：网页工作台与飞书双入口，中间是 Covey Bridge 的管家、专项负责人、话题与记忆/主目录/定时回看基础能力，底层是多 Harness、多设备通道与常驻监控节点">
  </picture>
</p>

| 这一层 | 管什么 | 替你省掉的 |
| --- | --- | --- |
| 管家 | 私聊和大厅里的统一入口：快答、把一句话补成带完成标准的任务说明派给话题，或交给正在做的线 | 开终端、翻目录、把一句话扩成提示词 |
| 专项负责人 | 跨几天、多条线配合的事：只读拆活、派给成员话题、跟进和汇总收尾，可独立选引擎和模型 | 记住谁做到哪、下一步该派谁、反复盯进度 |
| 话题 | 每件事独立会话、每轮独立进程，从主目录出发按需建 worktree，中途可换引擎不断上下文 | 在会话之间抄上下文、重启重来、分支互相改乱 |
| 记忆 | 规矩、资料、决定三类 × 全局、专项、话题三层，锁定来源、待审核把关、自动学习与每日整理 | 同样的话说第二遍、担心自动总结越权放行 |
| 回看与周期 | 到点回来看、可选条件回看，以及中文规则周期任务（可选条件触发），没变化不打扰 | 设闹钟盯 CI / 训练、手动重复派巡检 |

### 和常见做法不一样在哪

多数工具在做“让单个 Agent 更强”，或者“方便远程操控一个终端”。Covey 做的是让一个人带一支分工明确、有边界的 Agent 队伍。

| | 常见做法 | Covey |
| --- | --- | --- |
| 调度与多线 | 聊天遥控器多是一对一转发；多开面板能并行跑，但拆活、交接和盯盘仍靠人脑 | 管家接话派单，跨天多线交给只读负责人拆活、跟进和收尾 |
| 入口与场景 | 要么绑死电脑端编辑器，要么另装独立客户端 | 网页工作台负责电脑上看全貌与管理，飞书负责提醒、移动端拍板和群内协作，读写同一份记录 |
| 工作目录 | 开工前先选定单个项目目录，跨仓库任务得手动切会话 | 统一从主目录出发，靠常用路径索引全机与远端仓库，写代码按话题自动拉独立 worktree |
| 拍板与安全 | 每次调工具都弹审批（离开就卡住），或为省事干脆全放行 | 五类高危操作收成问题卡等你本人确认，无默认同意；能撤回的小事按规矩做完并写清怎么改回 |
| 记忆治理 | 手写规则文件，或自动记下却不分来源与效力 | 分范围、锁来源、分效力：自动学和负责人记的放行不了高危事，推断全局先进待审核 |
| 引擎与跨机 | 各家 CLI 各管各的，换模型要重开；跨机常需每台装一套 Agent | 一个入口驱动五类引擎且中途可换；设备通道从主目录跨机执行（远端免装），配合常驻节点监控 |

---

## 进阶与参考

### 飞书卡片与交互演示

<details>
<summary><b>展开查看飞书交互动图与 6 张核心卡片（任务卡、问题卡、答案卡、停住了、换配置、看板）</b></summary>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/demo/flow-zh-dark.gif">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/demo/flow-zh-light.gif">
    <img src="docs/media/demo/flow-zh-light.gif" width="640" alt="飞书交互演示：私聊说一句话，管家开出话题，答完一道选择题，拿到答案和产物">
  </picture>
</p>

<sub>卡片示意由 Covey 的真实卡片 JSON 和演示数据渲染，实际样式以飞书客户端为准。可直接在浏览器体验 <a href="https://ericxk.github.io/covey/">在线三步演示</a> 或本地 <a href="docs/demo/index.html">docs/demo/index.html</a>。</sub>

<table>
<tr>
<td width="33%"><img src="docs/media/screenshots/02-task-card.png" width="100%" alt="任务卡：状态、输入输出、执行过程，随时补充、换配置、停止或打开网页"><br><sub>任务卡：实时进度、随时补充、换配置或直达网页</sub></td>
<td width="33%"><img src="docs/media/screenshots/06-question-card.png" width="100%" alt="问题卡：选项是按钮，点一个就交，无默认同意"><br><sub>问题卡：点一个选项就提交，没有默认答案</sub></td>
<td width="33%"><img src="docs/media/screenshots/03-answer-card.png" width="100%" alt="答案卡：结论、产物和改动、输入输出"><br><sub>答案卡：结论、产物、改动摘要与消耗</sub></td>
</tr>
<tr>
<td width="33%"><img src="docs/media/screenshots/07-stopped-card.png" width="100%" alt="停住了的回带卡：用人话写明原因与下一步，额度用完可直接换个模型"><br><sub>停住了：说清原因和下一步，额度用完一键换模型</sub></td>
<td width="33%"><img src="docs/media/screenshots/08-switch-card.png" width="100%" alt="换配置卡：从 Claude Code 换到 Codex，改过的行标蓝"><br><sub>换配置：中途换 Harness 或模型不断上下文</sub></td>
<td width="33%"><img src="docs/media/screenshots/09-board.png" width="100%" alt="飞书看板卡：要你处理几件事、等你、停住了、有结果没看、专项"><br><sub>看板卡：菜单一键看全局，先处理哪件一眼清楚</sub></td>
</tr>
</table>

</details>

<details>
<summary><b>默认开着什么、按需开关速查与日常升级</b></summary>

- **默认已开**：管家（含同时做几件事与合并回带）、专项与负责人、话题优先、整理专项（只提议）、`/p` 与活跃专项动态斜杠、主目录与常用路径、到点回来看、周期任务（中文定时规则）、记忆（含记忆自己长与每日整理）、看板、手上的事、早晚汇总、撤回和编辑消息联动、执行中补充、多账号额度池监控（配来源即生效）、限流与临时故障自动恢复。
- **按需开启（默认关）**：网页工作台（`COVEY_WEB=1` 或 `./install --web`）、常驻监控节点（`COVEY_NODE_LISTEN`）、ACP 通用引擎（`harnesses.json` 配 `acp_agents`）、专项问题分流（`COVEY_PROJECT_TRIAGE=1`）、直答话题 `/agent`（`COVEY_AGENT_COMMAND=1`）、回答图解与智能 UI（`COVEY_FIGURES=1` / `COVEY_UI=1`）、代答与代发（需带发送器的扩展）、本机实时通道（`COVEY_LIVE_CHANNEL=1`）与定时自动升级（`COVEY_AUTO_UPGRADE`）。
- **开发中（默认关）**：多设备通道与 Codex 原生快路（`COVEY_DEVICES=1`）、条件回看与条件触发周期任务（`COVEY_REVISIT_CHECKS=1`）、多参与者协作与项目简报/目标检查表（`COVEY_COLLAB=1`，`./install --showcase` 开启）、仓库出口检查（`COVEY_REPO_CHECK=1` / `COVEY_REPO_GUARD=1`）。全部开关说明见[配置 · 开关速查](docs/configuration.md#开关速查)。
- **日常升级**：在检出里跑 `scripts/upgrade.sh --dry-run` 预检后再执行 `scripts/upgrade.sh`（也可在网页设置「更新」页一键升级）。升级按固定 release 部署，重启只要几秒，在跑的任务进程不中断并由新进程自动接管。不要在服务运行的目录直接 `git pull`，详见[升级与部署 · 日常升级](docs/deploy.md#日常升级)。

</details>

<details>
<summary><b>扩展机制与安全边界</b></summary>

- **扩展机制**：核心不按名字引用内置 Harness 之外的任何东西。扩展是带 `manifest` 模块的独立包，放入运行代码的 `extensions/`（或发布时通过 `scripts/deploy_bridge.sh --ext-repo` 拼入），可按清单注册额外 Harness、供应商、模型网关、菜单项和钩子；使用 `python3 -B bin/covey_plugins.py list|enable|disable` 管理，详见[扩展的装和卸](docs/operations.md#扩展的装和卸)与[架构 · 扩展](docs/architecture.md#扩展)。
- **安全与权限边界**：机器人默认只服务部署者本人；群聊把机器人拉进你在的群并 @ 后启用，开放群内群成员触发的任务以部署者本机权限与额度运行，只在可信群启用；所有凭据与个人路径只留在本地数据根，不进仓库；遇到模型官方安全拒绝立即停止，不绕过重试，见 [SECURITY.md](SECURITY.md) 与[官方拒绝与停止](docs/policy-stop.md)。

</details>

## 文档

**上手与核心功能**

| 文档 | 内容 |
| --- | --- |
| [安装](docs/install.md) | `./install` 的前提、扫码流程、全部选项、网页工作台、首次导入与常见问题 |
| [五分钟上手](docs/quickstart.md) | 一页纸掌握第一句话、日常操作与常见问答（管家被问用法时也先读它） |
| [使用指南](docs/usage.md) | 主目录与常用路径、worktree、到点/条件回看、周期任务、补充、换配置、看板、群聊 |
| [管家](docs/butler.md) | 管家工作原理、派活与回带、外部话题、分层记忆、记忆自己长与每日整理 |
| [专项](docs/projects.md) | 专项与负责人、只读边界、话题优先、项目简报与目标检查表、问题分流、整理专项 |
| [网页工作台](docs/web.md) | 一键部署到飞书全栈应用平台与本机自托管、公网 HTTPS、全部页面能力与数据约定 |
| [排障](docs/troubleshooting.md) | 按现象定位：安装、无响应、服务、卡片、模型限流、任务恢复、飞书应用 |

<details>
<summary><b>更多文档：配置、运维、架构与开发参考</b></summary>

- **配置与运维**：[配置与全部开关](docs/configuration.md) · [Harness 与 ACP / 多设备](docs/harnesses.md) · [账号与额度](docs/quota.md) · [使用参考](docs/reference.md) · [代答与代发](docs/proxy.md) · [运维指南](docs/operations.md) · [升级与部署](docs/deploy.md) · [飞书应用配置](docs/feishu-app.md) · [手工安装](docs/manual-install.md) · [改名与兼容](docs/compat.md) · [已下线功能与旧配置](docs/legacy.md) · [官方拒绝与停止](docs/policy-stop.md) · [本机运行锁与实时通道](docs/runtime-locks.md)
- **架构与开发**：[架构与开发说明](docs/architecture.md) · [管家的实现细节](docs/butler-internals.md) · [卡片与事件](docs/cards.md) · [界面规范](docs/ui.md) · [测试与验收](docs/testing.md) · [名词表](docs/glossary.md) · [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

</details>

## 参与与许可

欢迎提 Issue 和 Pull Request，开发约定与校验步骤见 [CONTRIBUTING.md](CONTRIBUTING.md)。本项目基于 [MIT License](LICENSE) 开源。
