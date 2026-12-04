<p align="center">
  <img src="docs/media/brand/covey-mark.svg" width="76" alt="Covey">
</p>

<h1 align="center">Covey</h1>

<p align="center">
  <sub>One person, a whole team of coding agents</sub><br>
  <b>Stop being the dispatcher: hand routing, follow-through, polling and rules to the team — step in only for the calls that matter.</b><br>
  Open-source, self-hosted · Web workbench + Feishu · Claude Code · Codex · Antigravity · DeepSeek Harness · ACP
</p>

<p align="center">
  <a href="https://github.com/ericxk/covey/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ericxk/covey/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue.svg"></a>
  <a href="https://github.com/ericxk/covey/tags"><img alt="version" src="https://img.shields.io/github/v/tag/ericxk/covey?label=version"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://ericxk.github.io/covey/">Live demo</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="README.md">中文</a> | <b>English</b>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/10-web-board.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/10-web-board-light.png">
    <img src="docs/media/screenshots/10-web-board-light.png" width="900" alt="Covey web workbench board: inbox of items waiting for your decision, project tree, unseen results, running topics, and right rail with recent deliveries, scheduled revisits, node health and quotas">
  </picture>
</p>

<p align="center">
  <sub>Real screenshots of the self-hosted web workbench filled with demo data (no real user data; the interface is in Chinese). Click through the three-step Feishu card flow in the <a href="https://ericxk.github.io/covey/">live demo</a> or open the local <a href="docs/demo/index.html">three-step demo page</a>.</sub>
</p>

Once several coding agents run at the same time, the bottleneck is rarely the model — it is you: opening terminals, switching repositories and branches, remembering which session owns what, copying context between them, checking whether one stalled, and repeating the same instructions. You become the dispatcher.

**Covey** hands dispatching to a layered team running on your own development machine. Say one sentence in the web workbench or a Feishu private chat: the **butler** routes and briefs the work; multi-day efforts spanning several parallel tracks go to a read-only **project lead**; every **topic** launches from one unified **home** in its own session and detached process; your standing rules live in **scoped memory**; jobs waiting on CI or training schedule **revisits** on their own; and decisions with real-world impact come back as one-tap **question cards**.

> A *covey* is a small flock of quails moving together — built for Feishu (Chinese edition of Lark) and a full companion web workbench. Most detailed docs are currently in Chinese.

## Why Covey

- **Butler + project leads: single-track speed, multi-day follow-through** — Talk to the butler in one place: quick answers happen immediately, while code or research tasks become topics with completion criteria. Topic-first is on by default so simple tasks finish directly; multi-day work spanning parallel tracks becomes a **project** led by a strictly read-only lead that splits work, dispatches topics, tracks progress and wraps up — reachable directly in Feishu via `/p` and dynamic slash commands.
- **Web workbench + Feishu: full view at your desk, one-tap calls on your phone** — Both surfaces read and write the same records. Use the web workbench on desktop for the board, room (shared lobby), project pages, topic streams, memory editor, workspace and schedules; use Feishu on mobile for alerts and one-tap question cards, or add the web workbench to your home screen as a PWA. Deploying, deleting, spending money, messaging others and reserving machines always ask you first — no default yes.
- **Unified home & repo map: no more picking directories upfront** — New topics always start from one **home** directory and discover local or remote repos through a maintained **repo map** (`repos.md`). Writing code runs `covey repo use <repo> --write` to create an isolated per-topic worktree without touching the main checkout; read-only looks reuse shared detached worktrees; unrecorded paths go to an observation record instead of sneaking into config, and external research topics skip local paths.
- **Scoped, reviewed, self-learning memory** — Unified into **rules, notes and decisions** across **global, project and topic** scopes (narrower wins): global rules travel in every turn, global notes are selectively handed out by the butler and leads, and older entries stay searchable via `covey memory search`. Write channels lock provenance so inferred or lead-recorded entries cannot authorize high-risk actions, and inferred global rules or high-risk grants wait in **review**. Saying "from now on", "never again" or "remember" records entries after the turn, weekly passes surface repeated habits and cleanup suggestions, and daily tidying archives stale notes and decisions without touching rules.
- **Automatic revisits, conditional checks & schedules: hand off and walk away** — A topic waiting on CI, training or deployment records a **revisit** and exits immediately to free its slot; Bridge wakes it on time and stays silent when nothing changed. **Schedules** accept human-readable rules routed through the butler; with `COVEY_REVISIT_CHECKS=1` (in development), revisits and schedules can also run shell-free check commands without invoking a model and wake early when the result changes.
- **Multi-device channel & always-on monitoring nodes** — With `COVEY_DEVICES=1` (in development), topics stay in your home and use `covey device` over passwordless SSH and a single-file remote shim to inspect files, run commands and supervise jobs on remote Linux hosts (no remote harness install needed), protected by seven safeguards; Codex can also mount writable devices as native execution environments. Pair with opt-in **monitoring nodes** (`COVEY_NODE_LISTEN`, outbound TLS with zero open ports) to unify live machine metrics and per-host repo maps inside Web Workspace.
- **Multi-harness, vendor-neutral, restart-proof** — Drives **Claude Code, Codex, Antigravity, DeepSeek Harness (dsh)** and opt-in **ACP** agents; the first four can all run the butler and leads, and any topic can switch harness or model mid-conversation. Every turn runs in its own detached process so restarts and upgrades never interrupt live work; rate limits, transient faults and stalled streams recover automatically, with multi-account quota pools.

<table>
<tr>
<td width="64%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/11-web-project-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/11-web-project.png">
  <img src="docs/media/screenshots/11-web-project.png" width="100%" alt="Web project page: lead conversation, topic tree and dedicated model config">
</picture>
<br><sub><b>Projects &amp; leads</b>: coordinate multi-track work with a read-only lead and dedicated model config</sub>
</td>
<td width="18%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/13-web-phone.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/13-web-phone-light.png">
  <img src="docs/media/screenshots/13-web-phone-light.png" width="100%" alt="Mobile web board with one-tap decisions and bottom tabs">
</picture>
<br><sub><b>Mobile board</b>: PWA, one-tap calls</sub>
</td>
<td width="18%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/14-web-phone-topic-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/14-web-phone-topic-light.png">
  <img src="docs/media/screenshots/14-web-phone-topic-light.png" width="100%" alt="Mobile topic view with topic rules and interactive question card">
</picture>
<br><sub><b>Mobile topic</b>: rules &amp; questions</sub>
</td>
</tr>
</table>

<table>
<tr>
<td width="50%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/15-web-memory-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/15-web-memory-light.png">
  <img src="docs/media/screenshots/15-web-memory-light.png" width="100%" alt="Web memory page: expanded review queue, global standing rules, on-demand notes, provenance tags and topic rules">
</picture>
<br><sub><b>Scoped memory</b>: inferred global rules, high-risk grants and duplicate cleanup all pass through review</sub>
</td>
<td width="50%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/screenshots/16-web-workspace-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/media/screenshots/16-web-workspace-light.png">
  <img src="docs/media/screenshots/16-web-workspace-light.png" width="100%" alt="Web workspace page: local host and remote GPU node trend charts, read/write toggles and per-machine repo maps">
</picture>
<br><sub><b>Workspace &amp; devices</b>: local machine, remote trend charts and per-host repo maps in one page</sub>
</td>
</tr>
</table>

More views: [Room (light](docs/media/screenshots/12-web-hall-light.png) · [dark)](docs/media/screenshots/12-web-hall.png) · [Schedules & conditional triggers (light](docs/media/screenshots/17-web-schedules-light.png) · [dark)](docs/media/screenshots/17-web-schedules-dark.png) · [Feishu cards](#feishu-cards-and-interactive-demo) · [Live three-step demo](https://ericxk.github.io/covey/) (local [demo/index.html](docs/demo/index.html))

## Quick start

Requirements: Linux or macOS, Python 3.10+, Node.js and npm (`./install` installs `lark-cli` via npm if missing), at least one of Claude Code, Codex or Antigravity installed and logged in on this machine, and a Feishu account (scan QR once with the mobile app).

```bash
git clone https://github.com/ericxk/covey.git && cd covey
./install --web      # scan the terminal QR once with Feishu; omit --web to skip the web workbench
```

The installer walks through QR-based app creation, permissions, events, slash commands, home directory setup and background service registration, finishing only after your first message in the private chat gets a real reply. Common options:

| Option | What it does |
| --- | --- |
| `--web` | Self-host the web workbench on this machine (requires Node 22+ and npm) |
| `--web-public ADDR` | Enable direct public HTTPS for the web workbench (`ADDR`: IP, domain or `auto`; implies `--web`) |
| `--workdir DIR` | Adopt an existing directory as home without modifying its files (defaults to `<data home>/home`) |
| `--showcase` | Showcase preset: adds multi-participant collaboration & project briefs (`COVEY_COLLAB=1`, in dev) on top of defaults |
| `--no-import` | Skip first-run local history import (by default reads the last 90 days of local Claude Code / Codex sessions read-only to build a search index and repo map) |

- **No Claude Code?** The installer automatically runs the butler and leads on whichever of Codex or Antigravity passed the probe ([install without Claude Code](docs/install.md#没有-claude-code-时)).
- **Feishu full-stack app platform**: deploy the web workbench in one command with platform-managed HTTPS, Feishu SSO and an embedded chat tab ([web/README.md](web/README.md#部署)).
- **First steps**: read the one-page [five-minute start](docs/quickstart.md) and [first use](docs/usage.md#第一次使用).

## Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/brand/workflow-en-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/brand/workflow-en-light.svg">
    <img src="docs/media/brand/workflow-en-light.svg" width="900" alt="Covey architecture: Web workbench and Feishu surfaces, Covey Bridge core with butler, project leads, topics, memory, unified home and revisits, backed by local harnesses, device channel and monitoring nodes">
  </picture>
</p>

| Layer | What it owns | What you stop doing |
| --- | --- | --- |
| Butler | Single front door in chat and room: answers quickly or writes a full brief with completion criteria to open/route topics | Opening terminals, picking folders, expanding one sentence into a prompt |
| Project lead | Multi-day, multi-track work: read-only breakdown, dispatch, follow-up and wrap-up on its own model | Remembering who is where and what needs to run next |
| Topic | One session per job, detached process per turn, isolated worktree on demand, mid-run harness/model switching | Copying context across sessions, restarting after upgrades, branch collisions |
| Memory | Rules, notes and decisions across global, project and topic scopes with channel-locked provenance and review gates | Repeating yourself or risking silent high-risk approvals |
| Revisits & schedules | Scheduled revisits, optional shell-free check wakes, and recurring schedules routed to the butler | Babysitting CI/training or manually kicking off recurring patrols |

### How it differs

Most tools focus on making one agent stronger or remotely driving one terminal. Covey is built for one person running a structured team of agents with clear boundaries.

| | Typical approach | Covey |
| --- | --- | --- |
| Orchestration | Chat remotes forward 1:1 to a session; parallel dashboards still leave splitting, hand-offs and follow-up to you | Butler routes incoming asks; read-only project leads coordinate multi-day tracks |
| Surfaces | Locked to a desktop IDE or requires installing a standalone chat app | Web workbench for full desktop clarity + Feishu for mobile alerts, cards and group collaboration on one record store |
| Workspaces | Bind each session to one directory upfront; cross-repo tasks mean juggling sessions | Unified home directory + repo map; `covey repo use --write` isolates per-topic worktrees on demand |
| Human sign-off | Per-tool-call approval prompts that stall when away, or blanket allow-all | Five high-risk classes become explicit question cards with no default yes; reversible details proceed and explain how to undo |
| Memory | Hand-edited files, or auto-saved notes without provenance or authority limits | Scoped, provenance-locked and reviewed: inferred or lead notes cannot approve high-risk actions |
| Engines & hosts | Vendor-siloed CLIs; multi-machine means deploying agents everywhere | Five harness types with mid-topic switching; safeguarded SSH device channel (no remote harness install) + outbound TLS monitoring nodes |

---

## Advanced & Reference

### Feishu cards and interactive demo

<details>
<summary><b>Expand for the Feishu animated walkthrough and six core cards (task, question, answer, stopped, switch config, board)</b></summary>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/demo/flow-en-dark.gif">
    <source media="(prefers-color-scheme: light)" srcset="docs/media/demo/flow-en-light.gif">
    <img src="docs/media/demo/flow-en-light.gif" width="640" alt="Feishu demo: one sentence in private chat, the butler opens a topic, one-tap question answer, conclusion and artifacts return">
  </picture>
</p>

<sub>Card sketches rendered from Covey's real card JSON with demo data (cards are in Chinese, as in the product). Try the <a href="https://ericxk.github.io/covey/">live three-step demo</a> or open <a href="docs/demo/index.html">docs/demo/index.html</a> locally.</sub>

<table>
<tr>
<td width="33%"><img src="docs/media/screenshots/02-task-card.png" width="100%" alt="Task card: live execution trace, steer, switch config, stop or open web"><br><sub>Task card: live trace, steer, switch config or jump to web</sub></td>
<td width="33%"><img src="docs/media/screenshots/06-question-card.png" width="100%" alt="Question card: one-tap buttons, no default answer"><br><sub>Question card: one-tap options, no silent default</sub></td>
<td width="33%"><img src="docs/media/screenshots/03-answer-card.png" width="100%" alt="Answer card: conclusion, artifacts, diff summary and usage"><br><sub>Answer card: conclusion, artifacts, changes and usage</sub></td>
</tr>
<tr>
<td width="33%"><img src="docs/media/screenshots/07-stopped-card.png" width="100%" alt="Stopped relay card: plain-language cause and next step with switch model button"><br><sub>Stopped: plain cause &amp; one-click model switch on quota limit</sub></td>
<td width="33%"><img src="docs/media/screenshots/08-switch-card.png" width="100%" alt="Switch config card: change from Claude Code to Codex mid-topic"><br><sub>Switch config: change harness or model without starting over</sub></td>
<td width="33%"><img src="docs/media/screenshots/09-board.png" width="100%" alt="Feishu board card: waiting, stopped, unseen results and projects"><br><sub>Board card: everything needing your call at a glance</sub></td>
</tr>
</table>

</details>

<details>
<summary><b>Defaults, opt-in switches &amp; daily upgrades</b></summary>

- **On by default**: butler (with parallel tracks and merged relays), projects & leads, topic-first, project tidying (proposals only), `/p` and dynamic active-project slash shortcuts, unified home & repo map, revisits, recurring schedules, memory (with self-learning and daily tidying), board, pinned overview, morning/evening digests, message recall/edit sync, mid-turn steering, multi-account quota tracking (active when sources are configured), and automatic rate-limit/fault recovery.
- **Opt-in (off by default)**: web workbench (`COVEY_WEB=1` or `./install --web`), monitoring nodes (`COVEY_NODE_LISTEN`), ACP harnesses (`acp_agents` in `harnesses.json`), project question triage (`COVEY_PROJECT_TRIAGE=1`), answer-only `/agent` topics (`COVEY_AGENT_COMMAND=1`), rich figures and interactive UI blocks (`COVEY_FIGURES=1` / `COVEY_UI=1`), proxy replies & owner-confirmed sends (requires a sender extension), local live channel (`COVEY_LIVE_CHANNEL=1`) and scheduled auto-upgrade (`COVEY_AUTO_UPGRADE`).
- **In development (off by default)**: multi-device channel & Codex native fast path (`COVEY_DEVICES=1`), conditional revisits and check-driven schedules (`COVEY_REVISIT_CHECKS=1`), multi-participant collaboration & project briefs/checklists (`COVEY_COLLAB=1`, enabled by `./install --showcase`), and repository export guards (`COVEY_REPO_CHECK=1` / `COVEY_REPO_GUARD=1`). Full list: [switches at a glance](docs/configuration.md#开关速查).
- **Daily upgrades**: run `scripts/upgrade.sh --dry-run` then `scripts/upgrade.sh` in your checkout (or upgrade from the Web Settings Updates page). Releases deploy atomically and running task processes continue uninterrupted while the new Bridge adopts them. Do not `git pull` inside the live service directory ([daily upgrades](docs/deploy.md#日常升级)).

</details>

<details>
<summary><b>Extensions &amp; security boundaries</b></summary>

- **Extensions**: the core references nothing outside the built-in harnesses. Optional features ship as separate packages with a `manifest` module under `extensions/` (bundled into fixed releases via `scripts/deploy_bridge.sh --ext-repo`), registering extra harnesses, providers, gateways, menu items and hooks. Manage with `python3 -B bin/covey_plugins.py list|enable|disable` ([operations](docs/operations.md#扩展的装和卸), [architecture](docs/architecture.md#扩展)).
- **Security**: the bot serves you alone by default; groups enabled by adding and `@`-mentioning the bot run under your local permissions and quotas, so enable only trusted groups. Credentials and local paths stay in your data home, never in the repo. Official model safety refusals halt immediately rather than retrying around them ([SECURITY.md](SECURITY.md), [policy stops](docs/policy-stop.md)).

</details>

## Documentation

All detailed docs are currently in Chinese.

**Getting started & core concepts**

| Document | Covers |
| --- | --- |
| [Install](docs/install.md) | `./install` requirements, QR flow, options, web workbench, first import & FAQ |
| [Five-minute start](docs/quickstart.md) | One-page guide to your first message, daily use & common questions |
| [Usage](docs/usage.md) | Unified home & repo map, worktrees, revisits, schedules, steering, config switch, board & groups |
| [Butler & memory](docs/butler.md) | Butler routing & relays, external topics, scoped memory, self-learning & daily tidying |
| [Projects & leads](docs/projects.md) | Projects, read-only leads, topic-first, project briefs & checklists, triage & tidying |
| [Web workbench](docs/web.md) | Feishu full-stack app platform deploy, self-hosting, public HTTPS, views & data contract |
| [Troubleshooting](docs/troubleshooting.md) | Symptom-based debugging for setup, services, cards, limits, recovery & Feishu app config |

<details>
<summary><b>More documentation: configuration, operations, architecture &amp; development</b></summary>

- **Configuration & operations**: [configuration & switches](docs/configuration.md) · [harnesses, ACP & devices](docs/harnesses.md) · [quotas](docs/quota.md) · [usage reference](docs/reference.md) · [proxy replies](docs/proxy.md) · [operations](docs/operations.md) · [upgrade & deploy](docs/deploy.md) · [Feishu app setup](docs/feishu-app.md) · [manual install](docs/manual-install.md) · [renaming & compatibility](docs/compat.md) · [retired features](docs/legacy.md) · [policy stops](docs/policy-stop.md) · [runtime locks & live channel](docs/runtime-locks.md)
- **Architecture & development**: [architecture](docs/architecture.md) · [butler internals](docs/butler-internals.md) · [cards & events](docs/cards.md) · [UI specification](docs/ui.md) · [testing & acceptance](docs/testing.md) · [glossary](docs/glossary.md) · [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

</details>

## Contributing & License

Issues and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
