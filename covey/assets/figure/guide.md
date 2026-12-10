# 图解：怎么画、怎么放进回答

## 什么时候画

- 画：讲一个机制怎么运作（数据怎么流、算法每一步筛掉什么），或者一个参数怎么影响结果（改 batch size，算术强度和瓶颈怎么变）。看一眼图比读三段字快的时候才画。
- 不画：一句话、一张表、一段代码能说清的；只是为了好看；数字是编的。
- 一条回答一般最多一张。结论照样写在正文里，图只帮着看清楚，正文不说“我画了一张图”。

## 怎么写

写一个 HTML 片段文件（只写 `<div class="fig">…</div>` 和需要的 `<script>`，不写 `<html>`、`<head>`、`<body>`），放在这一轮的产物目录里：

```html
<div class="fig">
  <div class="cap">按内置字节频率表，挑出最罕见的两个字节</div>
  <div class="cells" id="w"></div>
  <div class="lane"><span class="name">起点 +3 是 U</span><div class="bits" id="u"></div></div>
  <div class="result">只对剩下的 1 个起点做完整比较</div>
</div>
<script>
  document.getElementById('w').innerHTML = [...'getUserId'].map((c, k) =>
    `<div class="cell${k === 3 || k === 7 ? ' hl' : ''}"><b class="mono">${c}</b><span class="sub">${k}</span></div>`).join('');
  document.getElementById('u').innerHTML = Array.from({length: 32}, (_, p) => `<i class="${[4, 15, 25].includes(p) ? 'on' : ''}"></i>`).join('');
</script>
```

- **响应式自适应宽度**：不把容器写死在 `320px` 像素宽（也不用超大固定像素宽）。`covey figure render` 给飞书卡片和分享长图截 320px 高清 PNG，网页工作台会把同一份源码放进隔离沙箱里自适应铺满 740px 阅读列和分屏画布，并随深浅色实时切换。
  - 需要宽屏横排、窄屏自动折行竖排时，直接用内置容器类：`.grid-2`、`.grid-3`（宽屏 2/3 列，窄屏 1 列）和 `.flow`（宽屏横排流程，窄屏竖排，配合 `.box` 和 `.arrow`）。
- 只用 Covey 给的变量和类，不自己写颜色、字号、圆角、字体：
  - 颜色变量：`--fg` 正文、`--muted` 次要字、`--surface` 图的底、`--cell` 格子和轨道、`--line` 细线、`--hl`/`--hl-soft` 要看的那一处、`--ok`/`--ok-soft` 结果、`--blue`/`--blue-soft` 输入或第二组、`--red`/`--red-soft` 出错或超限。SVG 里写 `fill="var(--fg)"` 这样，深浅色会自动同步。
  - 类：`.fig` 整张图（根元素，必须有）、`.cap` 小标题、`.note` 脚注、`.row` 横排、`.grid-2` / `.grid-3` 响应式列、`.flow` 响应式流程、`.cells` + `.cell`（`.hl`、`.ok`）一排等宽格子、`.lane` + `.bits`（`<i class="on|ok|blue">`）细格条带、`.seg` + `<span class="on">` 画出当前是哪一档、`.stats` + `.stat`（`.k` 标签、`.v` 数值、`.u` 单位）自适应指标格、`.meter`（`.track`、`.fill`、`.mark`、`.lab`）比例条、`.box`（`.hl`、`.ok`、`.blue`）框图部件、`.arrow` 箭头行、`.result` 最后一句结论、`.mono` 等宽字、`.tabular` 等宽数字。
- **可选节点互动**：给流程或架构里的关键 `.box` 加上 `data-node="节点名"`（可另带 `data-detail="简短说明"`），网页读者点中该节点后可直接一键摘录到笔记或带着上下文追问，不影响飞书静态 PNG 出图。
- 文字不小于 11px，标签写短。图里不写长段解释，那些放正文。
- 图里的数字要么用脚本按公式算出来，要么是实测的；有前提（按哪张卡、哪个规格）就用 `.note` 写一行。
- 页面不能联网、不能读本机文件，外部的库、图片、字体都加载不了；要画的东西用 HTML、CSS、SVG 或 canvas 自己画。

## 出图

```bash
covey figure render <片段.html> --caption "一句话说明这张图在说什么"
```

有几档要切换时（最多 6 档，标签最多 8 个字），加 `--vary`，图的脚本从 `window.FIG` 读当前这一档：

```bash
covey figure render batch.html --caption "batch size 和算术强度：128 仍访存受限，512 越过拐点" --vary b=1,32,128,512 --default 128
```

```js
const B = Number(window.FIG.b);   // 这一档的值；window.FIG.theme 是 light 或 dark
```

- 每档出一张 PNG，放在片段旁边；成功后命令打印一段 ```` ```figure ```` 块。
- 有警告（超出右边、字太小）先改；脚本报错时命令退出 1。
- 出完一定先看一眼 PNG（用读图片的工具打开），确认没有重叠、截断、空白，再发。

## 放进回答

把命令打印的 figure 块原样放在正文里要它出现的位置：

````
```figure
batch size 和算术强度：128 仍访存受限，512 越过拐点
1 | /abs/run/batch-1.png
32 | /abs/run/batch-32.png
128 | /abs/run/batch-128.png | 默认
512 | /abs/run/batch-512.png
```
````

- 第一行是说明，飞书预览、纯文字的地方只显示它，要能单独看懂。
- 后面每行一档：`标签 | 图片绝对路径 | 默认`；只有一张图时写一行图片路径就行。
- 只有 `covey figure render` 出的图会被传上去（它在图旁边留了校验文件，图改过就不认）；别的图片照常用 `![说明](路径)`。
- 图解放在正文顶层或折叠块里，不要放进提示框、列表或别的代码块。
- 飞书卡片上显示默认那档的 PNG 图，多档时下面一排按钮，点了换成那一档；网页工作台上优先用隔离沙箱响应式渲染并支持分屏展开、深浅色同步和节点追问，分享长图与分享页自动降级为清晰静态图。
