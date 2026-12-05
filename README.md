<p align="center">
  <img src="docs/media/brand/covey-mark.svg" width="56" alt="Covey">
</p>

<h1 align="center">Covey</h1>

<p align="center">一个人，带一支编程 Agent 队伍。</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="https://ericxk.github.io/covey/">在线演示</a> ·
  <a href="#文档">文档</a> ·
  <a href="README.en.md">English</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/hero-dark.png">
    <img src="docs/media/showcase/hero-light.png" width="100%" alt="左边是电脑上的网页工作台看板，列出要你处理的事、在做的话题、定时回看和各台机器的状态；右边是手机上的话题页，一道问题卡点一下就能作答">
  </picture>
</p>

<p align="center"><sub>演示数据实拍。同一道问题：电脑上的看板里排着，手机上点一下就答。</sub></p>

同时开好几个编程 Agent 以后，最忙的反而是你：切终端、抄上下文、隔一会儿看它停没停。Covey 跑在你自己的开发机上，你在网页工作台或飞书里说一句话，管家接住，派给各自独立的话题去做。只有部署、删除、花钱这类事，它才停下来问你。

## 怎么运转

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/brand/workflow-zh-dark.svg">
    <img src="docs/media/brand/workflow-zh-light.svg" width="100%" alt="Covey 的三层：入口是网页工作台和飞书；中间是管家、专项负责人和话题，旁边是记忆和回看；底下是各家引擎、本机和远端设备">
  </picture>
</p>

## 能做什么

### 管家接话，负责人盯到底

小事管家直接派给一个话题做完。跨几天、几条线的事开成专项，交给不改代码的负责人拆活、跟进、收尾。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/project-dark.png">
  <img src="docs/media/showcase/project-light.png" width="100%" alt="网页专项页：左侧是专项和话题树，中间是和负责人的对话，负责人把专项拆成几个话题并汇报进度">
</picture>

### 一个主目录，管到每台机器

每个话题都从同一个主目录出发，按常用路径找到本机和远端的仓库，改代码时自动开独立的 worktree。远端机器不用另装 Agent，话题照样能在上面读写文件、跑命令。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/workspace-dark.png">
  <img src="docs/media/showcase/workspace-light.png" width="100%" alt="网页工作空间页：本机和远端训练机的负载趋势，下面列着每台机器上的常用路径和各自的 worktree">
</picture>

### 记忆有出处，也会自己长

你说过的“以后都这样”会被记下，并注明出自哪句话。推断出的全局规矩和放行授权先进待审核，等你点头才算数。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/memory-dark.png">
  <img src="docs/media/showcase/memory-light.png" width="100%" alt="网页记忆页：展开的待审核建议，每条带来源标记，可以采纳或不要">
</picture>

### 交出去，就能走开

等 CI 或训练结果时，话题约好时间回来看，没变化不打扰。它也能盯住一个条件，满足了就提前叫醒。周期任务直接用中文写，比如“工作日 09:00”。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/showcase/schedules-dark.png">
  <img src="docs/media/showcase/schedules-light.png" width="100%" alt="网页周期任务页：用中文写的定时规则，以及一条在条件满足时才触发的任务">
</picture>

引擎不绑一家。Claude Code、Codex、Antigravity 和 DeepSeek Harness 都能当管家和负责人，其他 Agent 可以经 ACP 接进来。话题做到一半也能换引擎，上下文接着用。每一轮都在独立进程里跑，Covey 自己重启升级也不会打断它。

## 快速开始

需要 Linux 或 macOS、Python 3.10+、Node.js 22+，本机已登录 Claude Code、Codex 或 Antigravity 中的一个，再加一个飞书账号。

```bash
git clone https://github.com/ericxk/covey.git && cd covey
./install --web
```

安装器全程只要你用飞书手机端扫一次码。它建好飞书应用、主目录和后台服务，等你在飞书私聊里发出第一句话并收到回答才结束。没装 Claude Code 也行，管家和负责人会改用本机调通的 Codex 或 Antigravity。

装好以后先看[五分钟上手](docs/quickstart.md)，其他选项见[安装](docs/install.md)。

## 飞书里的样子

不想装也能先点一遍：打开[在线演示](https://ericxk.github.io/covey/)，或在克隆下来的仓库里打开[本地演示页](docs/demo/index.html)。

<details>
<summary>展开看飞书里的动图和六张卡片</summary>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/demo/flow-zh-dark.gif">
    <img src="docs/media/demo/flow-zh-light.gif" width="640" alt="飞书私聊里说一句话，管家开出话题，答完一道选择题，拿到答案和产物">
  </picture>
</p>

<p align="center">
  <img src="docs/media/screenshots/02-task-card.png" width="32%" alt="任务卡：实时进度，随时补充、换配置或打开网页">
  <img src="docs/media/screenshots/06-question-card.png" width="32%" alt="问题卡：点一个选项就提交，没有默认答案">
  <img src="docs/media/screenshots/03-answer-card.png" width="32%" alt="答案卡：结论、产物和改动摘要">
</p>
<p align="center"><sub>任务卡 · 问题卡 · 答案卡</sub></p>

<p align="center">
  <img src="docs/media/screenshots/07-stopped-card.png" width="32%" alt="停住了：说清原因和下一步，额度用完可以一键换模型">
  <img src="docs/media/screenshots/08-switch-card.png" width="32%" alt="换配置：中途换引擎或模型，上下文不断">
  <img src="docs/media/screenshots/09-board.png" width="32%" alt="看板卡：哪些事在等你、哪些停住了、哪些有结果">
</p>
<p align="center"><sub>停住了 · 换配置 · 看板</sub></p>

<sub>卡片由真实的卡片数据和演示数据渲染，样式以飞书客户端为准。</sub>

</details>

## 安全边界

私聊里，机器人只服务部署它的人。拉进群以后，群里的人也能让它干活，用的是你的机器、凭据和额度，所以只拉进信得过的群。部署、删除、花钱、对外发送、占用机器这五类事，一律发问题卡等你本人确认，没有默认同意。凭据和个人路径只留在本机。官方安全拒绝不会被绕过：这一轮直接停下，个别类别会按 Anthropic 的建议换旧模型重试一次。详见 [SECURITY.md](SECURITY.md)。

## 文档

[五分钟上手](docs/quickstart.md) · [安装](docs/install.md) · [使用指南](docs/usage.md) · [管家](docs/butler.md) · [专项](docs/projects.md) · [网页工作台](docs/web.md) · [排障](docs/troubleshooting.md) · [名词表](docs/glossary.md) · [架构](docs/architecture.md) · [全部文档](docs/)

## 参与

欢迎提 Issue 和 Pull Request，开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。本项目基于 [MIT License](LICENSE) 开源。

<sub>Covey 的本义是“一群鹌鹑”。</sub>
