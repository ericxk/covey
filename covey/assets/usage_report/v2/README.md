# 用量战报 v2：数据接口与模板注册约定

这个目录是飞书 `/report` 出图和网页战报共用的一份：后端算好一期数据（下称“一期数据”，`view`），模板把它画成一张 600 × 820 的 SVG。Bridge 出图时把 `registry.js`、`motifs/*.js` 和一期数据放进同一页，用无头 Chromium 按 2 倍截成 1200 × 1640 的 PNG；网页用同样的脚本和数据，所以两边画出来是同一张。

| 文件 | 内容 |
| --- | --- |
| `motifs.json` | 44 套视觉母题的元数据（42 套在役、4 个系列各 11 套；含新图 `m33`–`m44`，`m20`/`m22` 已标记 `retired` 移出抽签池），每套含 5 周期分化权重、必需指标门控（`requires`/`minDays`）、看点映射（`stories`）与主体家族（`hero_families`） |
| `copy_bank.json` | 5 周期文案库（96 条图上短句、60 条分享短句，按五期指标和看点挑选）、14 天不重复、辅助模型短评提示词与检查规则 |
| `registry.js` | 模板注册表 `CoveyReport` 和模板共用的小工具 `kit`（入口统一隐藏姓名脱敏、aux 起始日标注、同图家族去重与长周期序列聚合） |
| `motifs/mNN.js` | 每套母题一个文件，44 套母题（`m01.js`–`m44.js`）全部落地（其中 `m20`/`m22` 移出抽签池、保留文件兼容历史直接渲染）；若遇到未注册母题 id 仍按 `m01` 代画 |

后端代码：基础数在 `covey/app/panels/report_data.py` 的 `figures`，逐日记录在 `covey/app/panels/report_days.py`，v2.2 12 组新看点在 `covey/app/panels/report_points.py` 的 `extend`，一期数据由 `covey/app/panels/report_view.py` 的 `build` 合成，抽签在 `covey/core/report_motifs.py`，文案和过头说法过滤在 `covey/core/report_copy.py`，出图和 `/report` 在 `covey/app/panels/usage_report.py`。

## 一期数据从哪来

Bridge 每 15 分钟重算一次，写进 `<状态目录>/usage-report/latest.json`，网页工作台的 `usage_report` 设置条目原样推它（`GET /api/usage/report` 读）：

```text
{
  "v": 2,
  "generated_at": 1765590000,
  "views": {
    "daily": 一期数据, "daily_live": 一期数据, "weekly_7d": 一期数据,
    "rolling_30d": 一期数据, "rolling_90d": 一期数据, "all": 一期数据
  },
  "periods": {...}            // v1 六期，只给还没换到 v2 的战报工坊；网页换完后后端删掉
}
```

- `daily`：日报的收版，即最近一个完整的、工时至少 1 小时的一天（往回最多看 7 天，周一早上看到的是上周五，不是没活的周日）。
- `daily_live`：今天到现在的实时日报；今天还不到 1 小时时就是收版，`fallback` 写着原因。
- `weekly_7d`：到现在为止的近 7 天；刚用不满 7 天的从第一天有记录的那天算起，抬头就写“近 3 天周报”。

## 一期数据的字段

```text
{
  "v": 2,
  "period": "daily" | "weekly_7d" | "rolling_30d" | "rolling_90d" | "all",
  "span_days": 1 | 7 | 30 | 90 | null,
  "actual_days": 59,
  "first_date": "2026-10-17",
  "coverage": {"leverage": {"share": 0.77, "since": "2026-11-26", "level": "aux"}, ...},
  "stories": [{"key": "book", "family": "book", "shape": "span", "role": "main", "score": 54, "since": null, "values": {}, "text": {"title": "…", "sub": "…"}, "anon": {"title": "…", "sub": "…"}}],
  "story": "book",
  "titles": [{"key": "serial", "name": "连载作者", "family": "book", "ratio": 1.57, "text": "…", "anon": "…"}],
  "mode": "complete" | "live",        // live：最后一天还没过完
  "fallback": "",                     // 想看今天实时却退回收版时的一句说明
  "date_key": "2026-12-12",           // 抽签和缓存用的日期：日报是那一天，周报是最后一天
  "since": "2026-12-06", "until": "2026-12-12",
  "partial": false, "cutoff": "24:00",  // 没过完时 cutoff 是 HH:MM
  "label": "日报 · 2026.12.12",        // 抬头，周报如“近 7 天周报 · 12.06–12.12*”
  "footnote": "",                     // 没过完时如“* 12.12 截至 14:30”
  "generated_at": 1765590000,
  "owner": {"name": "张三", "seed": "3dc2bb2aaf76", "hidden": false,
            "seal": {"shape": "round" | "square" | "grid", "grid": ["01110", ...]}},
  "metrics": {...},                   // 见下
  "hidden": ["night_hours", ...],     // 降级藏起来、图上不提的几项
  "no_interrupt": true,               // 这一期有活、一张问题卡都没有：可以写“全程没打扰”
  "series": {"hourly": [24 个数], "days": [...], "matrix": [[24 个数], ...]},
  "draw": {"seed": 123456789, "nonce": 0, "motif": "m07", "name": "杂志封面特刊",
           "series": "print", "series_name": "经典平面与印刷海报", "variant": 1},
  "copy": {"poster": {"id": "p12", "title": "…", "sub": "…"} | null,
           "caption": {"id": "s34", "voice": "睡后收菜", "text": "…"} | null,
           "quip": {"text": "…", "at": 1765590000} | null}
}
```

`metrics` 的 v2.1 基础字段全是大白话统计量，v2.2 在保持 `"v": 2` 和全部 v2.1 字段不变的前提下，追加 12 组实测看点字段（不含话题号、标题、原话、路径和黑话标签；前端模板遇到缺字段时优雅回退 v2.1）：

### v2.1 基础字段

| 键 | 意思 |
| --- | --- |
| `hours`、`workdays` | AI 累计干活小时（几个同时跑的各算各的），折合工作日（8 小时一天），都留一位小数 |
| `peak`、`peak_at` | 最多同时开动几个；第一次到这个数的时刻，日报 `14:32`，周报 `周三 14:32` |
| `night_hours`、`night_days` | 0–7 点凌晨累计的小时数；周报里有凌晨活动的天数 |
| `created`、`done`、`stopped`、`settled`、`pass_rate` | 新开轮次、做完、停住了、做完加停住；一次跑通率 = 做完 ÷（做完 + 停住了），用户主动停的不算，没有可算的是 null |
| `questions`、`ask_every` | 问题卡张数；每几轮问 1 次（没问过是 null，看 `no_interrupt`） |
| `tools`、`top_tool` | 各工具（Claude Code、Codex、Antigravity、其他引擎）按工时的占比，多的在前；主力工具是工时最多的那家，最多的是“其他引擎”时不提 |
| `streak` | 到这一期最后一天为止连跑了几天 |
| `days`、`active_days` | 这一期几天、其中有活的几天 |
| `best_day` | `{date, weekday, hours}` 工时最多的一天 |
| `weekend_hours`、`hot_hour` | 周末的工时；最忙的钟点（0–23） |

### v2.2 追加看点字段（可选，未达门槛时进入 `hidden`）

| 键 | 结构与意思 | 进入 `hidden` 的条件 |
| --- | --- | --- |
| `busy_hours`、`parallel_avg`、`over10_hours` | 钟表上至少一轮在跑的小时、工时 ÷ 钟表有活小时（平均同时在跑几个）、10 个以上同时跑的累计小时 | 分别不到 6.0 小时 / 1.0 小时 / 0.5 小时（按保留一位后的数判） |
| `topics_active` | 本期有活的话题个数 | 不到 3 个 |
| `nonstop`、`nonstop_record` | 本期最长连续运转 `{hours, from, to, ongoing}`（两轮空不到 60 秒不算停，时刻 `MM-DD HH:MM`，`ongoing` 仅在本期未过完且该段仍在转时为真）；逐日记录全历史最长 `{hours, from, to}` | `nonstop` 日报不到 6 小时、周报不到 12 小时；`nonstop_record` 逐日记录里有活的天不满 14 天 |
| `owner_inputs`、`minutes_per_input`、`rounds_per_input` | 用户亲口说的话（按来源去重、重跑不算）、每句换来的工时分钟和新开轮次 | 不到 3 句（隐藏键 `leverage`） |
| `sleep`、`sleeps` | 睡后交付 `{date, from, to, away_hours, ai_hours, done, topics}`（前一晚 18:00 后最后一句到 06:00 后第一句）；周报 `sleep` 取 AI 干得最多的一晚，`sleeps` 为本期每一晚 | 离开不到 3 小时、该段 AI 不到 1 小时或早上未发话（隐藏键 `sleep`） |
| `last_word_at`、`night_share`、`weekday_avg`、`weekend_avg` | 最晚收工时刻（22:00 以后才有）、0–7 点工时占比、近 30 天工作日与周末日均工时 | 22:00 前收工（`last_word_at`）；`night_hours` 被藏（`night_share`）；工作日或周末不满 3 天（`rhythm`） |
| `pass_streak` | `{current, best_in_period, record, record_at}` 连续跑通（停住才断、用户主动停不算断也不计数；当前不足 20 轮时 `current` 为 null） | 本期无跑通轮次（`pass_streak`） |
| `delegation` | `{lead_share, leads, dispatches, topics}` 负责人派活占工时比例、负责人数、已执行派活次数与话题数 | 无派活或占比不到两成 |
| `wow` | 周报独有 `{hours, created, inputs}`，每项 `{this, last, change}`，与再往前 7 天同一时刻段对比 | 日报、不满 7 天、记录不满 14 天或上周工时不到 10 小时 |
| `deep_think_share`、`models_by_hours`、`tokens` | 思考预算 xhigh/max/ultra 工时占比；按工时前 3 模型加“其他模型”；`{input, cache_ratio, output, untracked}` | 占比不到一半；头名是“其他模型”；无输入或未记轮超一成 |
| `reply`、`agree`、`answered_by` | 用户亲自答卡耗时 `{count, median_s, p25_s, p75_s, within5_share, fastest_s, slowest_s}`；推荐项一致 `{picked, counted}`；答卡来源 `{owner, butler, lead, auto}` | 答卡不到 5 张；计入题不到 10 道；只有用户本人作答 |
| `hands`、`fiercest` | 动手计数合计 `{commands, failed, edits, files, subagents, untracked}`（`files` 为各轮改过不同文件数相加，未跨轮去重）；命令最多一轮 `{commands, subagents, tokens}` | 命令不到 50 条或未记轮超一成；无记录或日报该轮不到 200 条 |
| `battlefield` | 主战场 `{by, rows: [{name, code, share}], unassigned, count, hardest: {days, rounds, hours}}`（按真用过仓库均摊，未登记超三成改按专项 `project`；`code` 为“仓库 A / 专项 A”，匿名态自动用代号） | 仓库与专项均未登记 |
| `records`、`near_records` | 刷新个人纪录 `[{key, value, previous, previous_date}]` 与差不到一成未破 `[{key, value, record, record_date}]`（持平不算；日报比单日 `hours/created/done/topics/peak`，周报比在本期开始前结束的滚动 7 天 `hours/created`） | 逐日记录里有活的天不满 14 天、未达最低门槛或列表为空 |

`hidden` 里可能出现：v2.1 的 `night_hours`、`peak`、`ask_every`、`pass_rate`、`streak`、`top_tool`，以及 v2.2 的 `busy_hours`、`parallel_avg`、`over10_hours`、`topics_active`、`nonstop`、`nonstop_record`、`leverage`、`sleep`、`last_word_at`、`night_share`、`rhythm`、`pass_streak`、`delegation`、`wow`、`deep_think_share`、`models_by_hours`、`tokens`、`reply`、`agree`、`answered_by`、`hands`、`fiercest`、`battlefield`、`records`、`near_records`。模板读任一指标前先经 `kit.has(view, key)` 检查，被藏起时不画那一项，不要写 0 凑数。

`series.days` 每天 `{date, weekday, hours, done, night, peak, weekend}`；`series.matrix` 是逐日逐钟点的工时（日报 1 行，周报最多 7 行），`hourly` 是各天同一钟点相加。

## 抽签和“换一张”

- 种子：`seed = FNV-1a32(owner_seed|period|date_key|nonce)`（UTF-8 字节），由它起一个 mulberry32 序列，依次取母题、配色变体、图上短句和发群配文。`kit.seed`、`kit.stream` 和后端逐位一样。
- 母题按 `motifs.json` 里这一期的权重加权，排开最近 10 次抽过的母题和眼前这张（换一张时）或上一次的系列；文案排开最近 14 天用过的，都用过了挑最久没用的，换一张、换一句时还有别的能挑就不挑回眼前这条。保底句（只有一条不到 1 小时工时门槛的那几条）只在没有别的句子能用时才出现。
- 文案只说这一期的数撑得住的话：做完 0 轮时不出带轮次数的句子；周报刚用不满 7 天时不出写“七”“一周”的句子，写“近 N 天”的按实际天数填。
- 记录在 `<状态目录>/usage-report/picks.json` 的 `draws`：飞书与后端定时汇总同一期同一天沿用；换一张、换一句各追加一条、`nonce` 加一。网页首屏直接展示服务端抽好的底稿，点「换一张」「换一句」当前在本页用同一套算法即时重抽（不写回 `picks.json`，刷新后回到服务端当日底稿）。
- 后端已有的入口：飞书 `/report 换一张`、管家工具 `usage_report_send` 的 `reroll`，Python 里 `report_view.build(..., reroll="card" | "caption")`。
- `draw.motif`、`draw.name` 是抽中的那套；它还没有模板时图上画的是 m01。界面上要说母题名，用 `CoveyReport.resolve(view)` 出来的那套（后端跟管家说的也是实际画的那套，`report_motifs.painted`）。

## 辅助模型短评

`copy.quip` 是辅助模型现写的一句发群配文。只把脱敏的几样数交出去（`copy_bank.json` 的 `input_fields_only`），回来的一句要过字数、emoji、禁用词（含感叹号）和“数字都出自给的数”几道检查，不过就不用。后台每天给日报收版预热一条；数变了的旧短评不再放进数据。配文框建议有 `quip` 时显示它，没有时显示 `caption`。Python 入口：`report_view.quip(state_dir, view, topics, manual=True)`。

## 模板怎么写

```js
(function (root) {
  'use strict';
  const PALETTES = [{name: '…', paper: '#…', ink: '#…', muted: '#…'}, ...];  // 个数 = motifs.json 的 variants
  function render(view, opts) {
    const k = opts.kit, c = opts.palette;   // opts: {width: 600, height: 820, kit, palette, variant}
    return `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="820" viewBox="0 0 600 820" data-motif="m07">…</svg>`;
  }
  root.CoveyReport.register('m07', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
```

- 文件名 `motifs/mNN.js`，和 `register` 的 id 一样；放进这个目录就同时对飞书和网页生效，不用改 Python。
- 入口 `CoveyReport.renderMotif(view, opts)` 返回 SVG 字符串，并在入口统一做三件事：① 拦截 `owner.hidden`（克隆视图将 `owner.name` 置空、`owner.seed` 换为 `'covey-anon'`，把 `battlefield.rows[*].name` 与 `stories[battlefield].values.rows[*].name` 换为代号，把 `stories`/`titles` 的 `text` 换为 `anon`，不改动原对象）；② 按母题登记的 `requires`/`minDays` 检查合格性，缺关键指标或单日抽到多日日历时确定性改画同系列合格母题或 `m01`；③ 按 `heroFamilies` 规避标题与主体撞家族（含服务端 `poster` 为 `null` 时的回退标题）。`CoveyReport.resolve(view)` 返回实际用于渲染的母题 id。
- `kit.coverageNote(view, key)` / `kit.storyNote(story)`：仅在覆盖率为 `aux` 且 `since` 非空时返回“自 MM.DD 起”，`since` 为空（如 `battlefield`）时返回空串。
- 配色：每组至少有 `paper`（底色）、`ink`（主字），`ink`、`muted` 对 `paper` 和 `band_ink` 对 `band` 都要过 WCAG 4.5:1，单测会逐套核对。
- 文字一律经 `kit.text`（会转义、按估宽缩字号）或 `kit.esc`；署名可能是空的（隐藏姓名），私章用 `kit.seal(view.owner, x, y, size, color)`。
- 辅证几行用 `kit.facts(view)`：按周期排好序、降级的已经去掉，每行 `{key, label, value}`，各套写法一致。
- 不联网、不读文件、不用 `Math.random`（要“随机”的装饰从 `kit.stream(kit.seed(view.owner.seed, view.period, view.date_key, view.draw.motif))` 取：`draw.seed` 换一句时也会变，用它画装饰会让只换配文的图也变样），不用渐变、发光、斜体中文、emoji 和标题上方的全大写英文标签；中文和数字、英文之间留空格。

## 前端接线进展与后续计划

1. （已完成）同步这个目录进网页：`web/scripts/sync-usage-report.mjs` 已同步 v1 三件和 v2 全部 39 个文件（`registry.js`、`motifs.json`、`copy_bank.json` 与 `m01.js`–`m36.js`）到 `web/client/src/cv/usage-report/`，Python 与前端单测逐字节核对。
2. （已完成）网页战报页读取 `latest.json.views`，周期胶囊支持 `daily` / `weekly_7d` / `rolling_30d` / `rolling_90d` / `all` 五档切换，日报旁“昨日收版 / 今日实时”切 `daily` / `daily_live`；右栏“隐藏姓名”经统一脱敏入口重画并同步脱敏右侧看点。
3. （当前过渡）在不改网页数据约定的前提下，网页端“换一张”与“换一句”在浏览器本地运行同源 FNV-1a32 / mulberry32 抽签（配 `localStorage` 近 10 次与同系列避重），**暂不写回服务端 `picks.json`**，刷新页面后恢复服务端当日底稿，飞书 `/report` 看到的可能是另一张；后续改协议接入 `OUTBOX_KINDS`、`covey/core/web_sync.py` 与 `covey/app/web/web_ops.py` 后再统一写回并支持手动重刷短评。
4. （后续清理）确认所有旧客户端切到 v2 后，再删掉 `latest.json` 的 `periods`、`report_data.snapshot`、`core/report_style.py` 和 v1 遗留资产。
