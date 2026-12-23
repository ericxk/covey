/* 前后端共享的类型和 Covey ↔ 网页的数据约定。字段名照 docs/web.md「数据约定」（snake_case 保持不变）；
 * 发件箱操作、同步条目类型、设置 what、memory_edit 的动作和几项上限由 tests/test_overhaul_contract.py 和 Python 一侧对照。 */
import type { SearchDeskState, SearchLayer, SearchStatus, SearchTimeRange } from './search';

/** 这份网页（服务端和页面同一个构建）实现到的数据约定版本，同 docs/web.md「数据约定的版本」表的最新一行。
 * 服务端在 /openapi/sync/upsert、/openapi/sync/inbox 的响应里带上 contract（T1165，版本握手的第一步）：Covey 读到就记下对面是哪一版，
 * 退役旧约定的兼容分支前先看在用的网页都到了哪一版；旧服务端没有这个键，Covey 当它是不知道版本的旧网页。数据约定升版本时这里一起改 */
export const CONTRACT_VERSION = 116;

/** memory_fix（v31）已下线：Covey 早就不认，网页也不再发，服务端按不认识的 kind 拒收；upgrade（v39）：检查更新、全部更新，见 UpgradePayload；quota_refresh（v42）：账号与额度的「刷新」，不带 topic_key、project_key，payload 空；quota_account（v109）：账号与额度的手动切号、停用恢复、锁定只用、回到自动与单号探测，不带 topic_key、project_key，见 QuotaAccountPayload；topic_pin（v59）：网页侧栏的「置顶」，见 TopicPinPayload；topic_rename（v60）：给话题改名，见 TopicRenamePayload；topic_move（v66）：跨专项调整话题归属或移出专项，见 TopicMovePayload；project_rename（v66）：给专项改名，见 ProjectRenamePayload；project_avatar（v66）：更换专项负责人头像，见 ProjectAvatarPayload；topic_fetch（v68）：把超过 30 天、网页上已经没有的话题取回网页，要 topic_key、payload 空；steps_fetch（v70）：按需拉取某一轮的完整执行步骤与进展说明（通过回执 data 一次性返回，不膨胀常规同步库）；share_doc（v73）：把勾选的对话正文导出为飞书云文档并通过回执 data 返回文档链接；queue_edit（v75）：原地修改未开始排队任务的正文并保留排序与附件；bg_stop（v77）：停掉话题的受管本机长命令（payload 只有 bg_id），拒绝停外部 watch 进程；owner_send_act（v79）：在网页上直接确认代发草稿（发送/改后发送、不发送、选收件人、先问一句），见 OwnerSendActPayload；plugin_op（v80/v81）：插件中心管理与工作台通用 App/聊天插件读写透传动作，见 PluginOpPayload；note_op（v82）：旁栏精读笔记读写与飞书云文档创建/绑定/追加/覆盖校验，见 NoteOpPayload；artifact_fetch（v88）：按需打开一轮的某个产物（payload 是 job_id、key 或旧轮次的 name、mode），Covey 按任务自己的产物清单反查文件、经回执 data 返回 ArtifactFetchResult，见 ArtifactFetchPayload；im_assist（v93）：聊天区的只读 AI 辅助（群或话题摘要、帮拟回复草稿），payload 是页面手上已有的几条消息正文，Covey 用辅助模型答一次、经回执 data 返回 ImAssistResult，不写任何记录、不调插件写接口，见 ImAssistPayload；browser_op（v94）：网页签对话题页面的操作（看进度续约、接管、交还附言、回答确认、点击按键整段发字），要 topic_key，见 BrowserOpPayload；topic_autonomy（v102）：话题单独的托管设置，要 topic_key，见 TopicAutonomyPayload；project_autonomy（v102）：专项单独的托管设置，要 project_key，见 ProjectAutonomyPayload；group_create、group_upgrade、group_downgrade、group_dissolve（v112）：分组的新建、开启负责人、降为分组和解散，见 GroupCreatePayload、GroupUpgradePayload；sidebar_prefs（v112）：侧栏偏好（手排和话题排序）跨设备同步的一次改动，不带 topic_key、project_key，见 SidebarPrefsPayload；usage_report_dm（v104）：把网页画好的用量战报图发到用户和机器人的飞书私聊（不发群），不带 topic_key、project_key，见 UsageReportDmPayload；history_search（v105）：搜更早的对话，Covey 在本机的任务记录和老对话全文索引里按正文搜，经回执 data 返回按话题聚合的 HistorySearchResult，不带 topic_key、project_key（专项写在 payload 里），见 HistorySearchPayload；v106：插件会话里开的直答话题（带 outside）也能 say、answer、switch、recover、queue_edit、topic_pin、topic_rename、topic_autonomy、note_op、share_doc、revisit_cancel、bg_stop、owner_send_act、browser_op，say 多 reply_external，见 SayPayload；v43：记忆中心与仓库（`memory:*` 键、MemoryEditPayloadV43、repos_* 设置操作、启动与换配置的 repos），全是可选字段，旧 Covey 不推新键时与 v42 行为相同 */
export const OUTBOX_KINDS = ['say', 'answer', 'stop', 'reopen', 'seen', 'forget', 'tidy', 'tidy_decide', 'settings', 'dismiss', 'launch', 'switch', 'recover', 'project_finish', 'project_stop', 'memory_undo', 'revisit_cancel', 'bg_stop', 'memory_edit', 'upgrade', 'quota_refresh', 'quota_account', 'schedule_save', 'schedule_remove', 'topic_pin', 'topic_rename', 'topic_move', 'project_rename', 'project_avatar', 'topic_fetch', 'steps_fetch', 'share_doc', 'queue_edit', 'owner_send_act', 'plugin_op', 'note_op', 'artifact_fetch', 'im_assist', 'browser_op', 'topic_autonomy', 'project_autonomy', 'usage_report_dm', 'history_search', 'group_create', 'group_upgrade', 'group_downgrade', 'group_dissolve', 'sidebar_prefs', 'topic_desk', 'mark_unseen', 'topic_custody', 'branch_distill', 'branch_merge', 'branch_discard'] as const;
export type OutboxKind = (typeof OUTBOX_KINDS)[number];
export const isOutboxKind = (v: string): v is OutboxKind =>
  (OUTBOX_KINDS as readonly string[]).includes(v);

/** collab（v31）：一次协作（多参与者的往返），见 CollabView。
 * login（自托管，T653）：用户在飞书对一个网页登录请求点了允许或拒绝，key 是请求 id，data 是 `{decision: 'approved' | 'denied', decided_at}`；妙搭模式没有这张表，收到就跳过。
 * catalog（v103）：话题索引的一行，key 是话题 key，data 见 TopicCatalogRow（不带 key）；存进 topic_catalog 表，不进快照；表还没建时跳过。
 * panel_event（v110）：插件面板的一条事件（key 是 `<话题>:<插件>:<面板>:<seq>`，data 见 PanelEvent，存进 panel_events 表）或一个面板的
 * 装配好的单包（key 是 `bundle:<插件>:<面板>`，data 见 PanelBundleData，存进 panel_bundles 表）；都不进快照，表还没建时跳过并回 panel_events_missing */
export const SYNC_TYPES = ['project', 'topic', 'turn', 'question', 'settings', 'collab', 'login', 'catalog', 'panel_event'] as const;
export type SyncType = (typeof SYNC_TYPES)[number];
export const isSyncType = (v: string): v is SyncType =>
  (SYNC_TYPES as readonly string[]).includes(v);

/** 三层记忆（v31，docs/web.md 协作与三层记忆）：rule 长期约定、decision 当前决定、history 历史记录 */
export const MEMORY_LAYERS = ['rule', 'decision', 'history'] as const;
export type MemoryLayer = (typeof MEMORY_LAYERS)[number];
/** 一条记忆现在还算不算数：active 有效、done 做完、superseded 被替代（带 superseded_by）、void 作废 */
export const MEMORY_VALID = ['active', 'done', 'superseded', 'void'] as const;
export type MemoryValid = (typeof MEMORY_VALID)[number];
/** 来源方（Covey core/turn_source.py 的 PARTIES）；level 只由 Bridge 按真实入口写：owner 是用户原话且出处是 Bridge 收进来的，其余 agent */
export type MemoryParty = 'owner' | 'butler' | 'lead' | 'topic' | 'bridge';
/** 一条记忆的出处：旧数据只有 at（记下的时刻）；v31（Covey app/web/web_collect.py memory_row）知道的另带 message_id（那条消息）
 * 或 question（那道题的记录）和它的 item、index，topic 和它的 topic_number，job，用户的原话 quote */
export interface MemoryOrigin {
  topic_number?: number;
  at?: number | string;
  message_id?: string;
  question?: string;
  item?: string;
  index?: number;
  topic?: string;
  seq?: number;
  job?: string;
  quote?: string;
  chat?: string;
}
/** 适用范围和条件：Covey 推的是一句话（空串是没写）；也认分开写的几项（范围、什么时候、例外） */
export type MemoryApplies = string | { scope?: string; when?: string; except?: string; [k: string]: unknown };
/** 一轮带它的那一段（Covey core/memory.py 的 PARTS）：用户的话在它那一层（rule 长期约定、decision 当前决定），别人记的是 reference 待核对参考；历史记录和风格行没有 */
export type MemoryPart = 'rule' | 'decision' | 'reference';
export interface MemoryItem {
  id?: string;
  said_by?: string;
  origin?: MemoryOrigin;
  text: string;
  kind?: string;
  source?: string;
  at?: number | string;
  /** v31，都可选：没有 layer 的是旧数据，面板照旧画。layer 风格行也是 rule（kind 是 style） */
  layer?: MemoryLayer | string;
  asserted_by?: MemoryParty | string;
  recorded_by?: MemoryParty | string;
  level?: 'owner' | 'agent' | string;
  applies?: MemoryApplies;
  valid?: MemoryValid | string;
  superseded_by?: string;
  /** owner 或 lead（said_by 跟着它） */
  by?: string;
  part?: MemoryPart | string | null;
  /** project:<专项>:<id>，和任务记录的 memory_ids 一样 */
  ref?: string;
  /** 专项的话题下一轮带不带它 */
  carried?: boolean;
}
export interface LibraryItem {
  /** v88：资料库里这一条自己的编号（core/project_library.py），稳定不变；旧 Covey 不推 */
  id?: string;
  topic_number?: number;
  kind?: string;
  size?: number;
  name: string;
  link?: string;
  at?: number | string;
}
/** 一轮的一个产物（Covey 数据约定 v32，和飞书答案卡的「产物」同一份）：只有文件名，没有本机路径 */
export interface ArtifactItem {
  name: string;
  /** v88：产物编号（24 位十六进制，Covey 按记录的路径算的摘要），artifact_fetch 按它找文件；旧 Covey 推的、v88 以前同步的轮次没有，只能按 name 找 */
  key?: string;
  /** 传到云空间后的链接（https） */
  link?: string;
  /** v32：传上去的字节数；v88：本机还没传上去的普通文件也带（Covey 看一眼文件大小） */
  size?: number;
  /** v32：没传上的原因（本机路径只留最后一段） */
  error?: string;
  /** v32：还在往云空间传 */
  uploading?: boolean;
}

/** v88：产物编号的样子（core/checkpoint.py artifact_key） */
export const ARTIFACT_KEY_RE = /^[0-9a-f]{24}$/u;

/** v89/v90：回答内图解的交互画布上限（与 core/web_sync.py CANVAS_* 一致） */
export const TURN_CANVAS_MAX = 4;
export const TURN_CANVAS_HTML_MAX_BYTES = 48 * 1024;
export const TURN_CANVAS_TOTAL_MAX_BYTES = 64 * 1024;

export interface TurnCanvasState {
  label: string;
  value: string;
}

export type NativeCanvasTone = 'neutral' | 'blue' | 'ok' | 'warn' | 'red';

export interface NativeKvItem {
  k: string;
  v: string;
}

export interface NativeFlowNode {
  id: string;
  title: string;
  sub?: string;
  tone: NativeCanvasTone;
  tag?: string;
  items?: NativeKvItem[];
  detail?: string;
  meta?: NativeKvItem[];
}

export interface NativeFlowStage {
  title: string;
  nodes: NativeFlowNode[];
}

export interface NativeFlowView {
  label: string;
  stages: NativeFlowStage[];
  note?: string;
}

export interface NativeFlowSpec {
  kind: 'flow';
  caption: string;
  subtitle?: string;
  note?: string;
  views: NativeFlowView[];
}

export interface NativeChartKpi {
  label: string;
  value: string;
  unit?: string;
  delta?: string;
  tone: NativeCanvasTone;
}

export interface NativeChartRefLine {
  label: string;
  value: number;
  tone: NativeCanvasTone;
  dashed: boolean;
  y_axis?: 1;
}

export interface NativeChartSeries {
  name: string;
  type: 'bar' | 'line' | 'area' | 'scatter';
  data: (number | null)[];
  tone?: NativeCanvasTone;
  stack?: string;
  dashed?: boolean;
  smooth?: boolean;
  y_axis?: 1;
}

export interface NativeChartView {
  label: string;
  x: string[];
  series: NativeChartSeries[];
  kpis?: NativeChartKpi[];
  lines?: NativeChartRefLine[];
  note?: string;
}

export interface NativeChartSpec {
  kind: 'chart';
  caption: string;
  subtitle?: string;
  note?: string;
  x_label?: string;
  y_label?: string;
  y_unit?: string;
  y2_label?: string;
  y2_unit?: string;
  views: NativeChartView[];
}

export interface NativeTableBarSeg {
  label: string;
  value: number;
  tone: NativeCanvasTone;
}

export interface NativeTableColumn {
  key: string;
  label: string;
  type: 'text' | 'number' | 'badge' | 'bar';
  align: 'left' | 'right' | 'center';
  sortable: boolean;
  unit?: string;
  warn_above?: number;
  red_above?: number;
  hide_mobile?: boolean;
}

export interface NativeTableRow {
  id: string;
  cells: Record<string, string | number | NativeTableBarSeg[]>;
  tone?: NativeCanvasTone;
  detail?: string;
  meta?: NativeKvItem[];
}

export interface NativeTableView {
  label: string;
  columns: NativeTableColumn[];
  rows: NativeTableRow[];
  default_sort?: { col: string; dir: 'asc' | 'desc' };
  filter_col?: string;
  bar_legend?: { label: string; tone: NativeCanvasTone }[];
  note?: string;
}

export interface NativeTableSpec {
  kind: 'table';
  caption: string;
  subtitle?: string;
  note?: string;
  views: NativeTableView[];
}

export type NativeCanvasSpec = NativeFlowSpec | NativeChartSpec | NativeTableSpec;
export type TurnCanvasKind = 'sandbox' | 'native';

/** v89/v90：回答内图解画布（v89 隔离沙箱 HTML + v90 原生宽屏结构化视图，飞书与分享降级为同步 PNG） */
export interface TurnCanvas {
  id: string;
  /** 画布车道：'native' 走前端原生组件（零 iframe、零模型代码），缺省或 'sandbox' 走隔离沙箱 */
  kind?: TurnCanvasKind;
  /** 关联 ```figure 块中默认档位的同步图片编号（img:<image_id>），旧网页忽略 canvases 仍照常画 PNG */
  image_id?: string;
  caption: string;
  html?: string;
  spec?: NativeCanvasSpec;
  vary_name?: string;
  states?: TurnCanvasState[];
  pick?: number;
  theme?: 'light' | 'dark';
}

const CANVAS_VARY_RE = /^[A-Za-z_][A-Za-z0-9_]{0,31}$/u;
const CANVAS_IMAGE_ID_RE = /^[0-9a-f]{8,64}$/iu;
const CANVAS_WHOLE_PAGE_RE = /<\s*(!doctype|html|head|body)\b/iu;
const NATIVE_TONE_SET = new Set<NativeCanvasTone>(['neutral', 'blue', 'ok', 'warn', 'red']);
const NATIVE_CHART_TYPES = new Set<NativeChartSeries['type']>(['bar', 'line', 'area', 'scatter']);
const NATIVE_COL_TYPES = new Set<NativeTableColumn['type']>(['text', 'number', 'badge', 'bar']);

const UTF8_ENCODER = new TextEncoder();

function utf8ByteLength(s: string): number {
  return UTF8_ENCODER.encode(s).length;
}

function trimWithEllipsis(raw: unknown, maxLen: number, singleLine = true): string {
  if (typeof raw !== 'string') return '';
  const cleaned: string = singleLine ? raw.replace(/\s+/gu, ' ').trim() : raw.trim();
  const chars: string[] = Array.from(cleaned);
  if (chars.length <= maxLen) return cleaned;
  return maxLen > 1 ? `${chars.slice(0, maxLen - 1).join('')}…` : '…';
}

function toneOf(raw: unknown): NativeCanvasTone {
  const s = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  return NATIVE_TONE_SET.has(s as NativeCanvasTone) ? (s as NativeCanvasTone) : 'neutral';
}

function finiteNum(raw: unknown): number | null {
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

/** 校验键值列表：超上限返回 null（拒绝静默截断），非数组或空数组返回 undefined */
function kvListOf(raw: unknown, limit: number, kMax: number, vMax: number): NativeKvItem[] | undefined | null {
  if (!Array.isArray(raw) || !raw.length) return undefined;
  if (raw.length > limit) return null;
  const out: NativeKvItem[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const o = item as Record<string, unknown>;
    const k = trimWithEllipsis(o.k, kMax);
    const v = trimWithEllipsis(o.v, vMax);
    if (k || v) out.push({ k, v });
  }
  return out.length ? out : undefined;
}

/** 视图内节点/行 ID 补齐与去重：不抢占显式 ID，重复项补 -2/-3 且保持 <= 40 码点 */
function assignUniqueIds(items: { id: string }[], prefix: string): void {
  const reserved = new Set<string>();
  for (const it of items) {
    if (it.id) reserved.add(it.id);
  }
  const used = new Set<string>();
  let autoN = 1;
  for (const it of items) {
    const base = it.id;
    let cand = base;
    if (!base) {
      while (used.has(`${prefix}${autoN}`) || reserved.has(`${prefix}${autoN}`)) {
        autoN += 1;
      }
      cand = `${prefix}${autoN}`;
      autoN += 1;
    } else if (used.has(cand)) {
      const baseChars = Array.from(base);
      let suffixN = 2;
      while (true) {
        const suffix = `-${suffixN}`;
        const trimmed =
          baseChars.length + suffix.length > 40
            ? baseChars.slice(0, 40 - suffix.length).join('')
            : base;
        cand = `${trimmed}${suffix}`;
        if (!used.has(cand) && !reserved.has(cand)) break;
        suffixN += 1;
      }
    }
    used.add(cand);
    it.id = cand;
  }
}

/** v90：服务端与前端共用的原生宽屏图解规格白名单校验（纯数据，不收 HTML/脚本） */
export function nativeSpecOf(raw: unknown): NativeCanvasSpec | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  const kind = o.kind;
  const caption = trimWithEllipsis(o.caption, 200);
  if (!caption) return null;
  const subtitle = trimWithEllipsis(o.subtitle, 240) || undefined;
  const note = trimWithEllipsis(o.note, 300) || undefined;
  if (!Array.isArray(o.views) || !o.views.length || o.views.length > 6) return null;
  const rawViews = o.views;

  if (kind === 'flow') {
    const views: NativeFlowView[] = [];
    for (const rv of rawViews) {
      if (!rv || typeof rv !== 'object' || Array.isArray(rv)) return null;
      const vo = rv as Record<string, unknown>;
      if (!Array.isArray(vo.stages) || !vo.stages.length || vo.stages.length > 6) return null;
      const rawStages = vo.stages;
      const stages: NativeFlowStage[] = [];
      const allNodes: NativeFlowNode[] = [];
      let totalNodes = 0;
      for (const rs of rawStages) {
        if (!rs || typeof rs !== 'object' || Array.isArray(rs)) return null;
        const so = rs as Record<string, unknown>;
        const title = trimWithEllipsis(so.title, 60);
        if (!title || !Array.isArray(so.nodes) || !so.nodes.length || so.nodes.length > 8) return null;
        const rawNodes = so.nodes;
        const nodes: NativeFlowNode[] = [];
        for (const rn of rawNodes) {
          if (!rn || typeof rn !== 'object' || Array.isArray(rn)) return null;
          const no = rn as Record<string, unknown>;
          totalNodes += 1;
          if (totalNodes > 32) return null;
          const nTitle = trimWithEllipsis(no.title, 80);
          if (!nTitle) return null;
          const node: NativeFlowNode = {
            id: trimWithEllipsis(no.id, 40),
            title: nTitle,
            tone: toneOf(no.tone),
          };
          const sub = trimWithEllipsis(no.sub, 160);
          if (sub) node.sub = sub;
          const tag = trimWithEllipsis(no.tag, 24);
          if (tag) node.tag = tag;
          const items = kvListOf(no.items, 8, 40, 100);
          if (items === null) return null;
          if (items) node.items = items;
          const detail = trimWithEllipsis(no.detail, 600, false);
          if (detail) node.detail = detail;
          const meta = kvListOf(no.meta, 6, 40, 160);
          if (meta === null) return null;
          if (meta) node.meta = meta;
          nodes.push(node);
          allNodes.push(node);
        }
        stages.push({ title, nodes });
      }
      assignUniqueIds(allNodes, 'n');
      const vNote = trimWithEllipsis(vo.note, 300) || undefined;
      views.push({ label: trimWithEllipsis(vo.label, 16), stages, ...(vNote ? { note: vNote } : {}) });
    }
    return {
      kind: 'flow',
      caption,
      ...(subtitle ? { subtitle } : {}),
      ...(note ? { note } : {}),
      views,
    };
  }

  if (kind === 'chart') {
    const views: NativeChartView[] = [];
    for (const rv of rawViews) {
      if (!rv || typeof rv !== 'object' || Array.isArray(rv)) return null;
      const vo = rv as Record<string, unknown>;
      if (!Array.isArray(vo.x) || !vo.x.length || vo.x.length > 120) return null;
      if (!Array.isArray(vo.series) || !vo.series.length || vo.series.length > 8) return null;
      const rawX = vo.x;
      const rawSeries = vo.series;
      const x: string[] = rawX.map((pt: unknown) => trimWithEllipsis(String(pt ?? ''), 32));
      const series: NativeChartSeries[] = [];
      for (const rs of rawSeries) {
        if (!rs || typeof rs !== 'object' || Array.isArray(rs)) return null;
        const so = rs as Record<string, unknown>;
        const name = trimWithEllipsis(so.name, 48);
        const sType = typeof so.type === 'string' ? so.type.trim().toLowerCase() : 'line';
        if (!name || !NATIVE_CHART_TYPES.has(sType as NativeChartSeries['type'])) return null;
        if (!Array.isArray(so.data) || so.data.length !== x.length) return null;
        const data: (number | null)[] = [];
        for (const p of so.data) {
          if (p === null) data.push(null);
          else {
            const num = finiteNum(p);
            if (num === null) return null;
            data.push(num);
          }
        }
        const sItem: NativeChartSeries = {
          name,
          type: sType as NativeChartSeries['type'],
          data,
        };
        if (so.tone !== undefined) sItem.tone = toneOf(so.tone);
        const stack = trimWithEllipsis(so.stack, 24);
        if (stack) sItem.stack = stack;
        if (so.dashed === true) sItem.dashed = true;
        if (so.smooth === true) sItem.smooth = true;
        if (so.y_axis === 1) sItem.y_axis = 1;
        series.push(sItem);
      }
      const kpis: NativeChartKpi[] = [];
      if (Array.isArray(vo.kpis)) {
        if (vo.kpis.length > 6) return null;
        for (const rk of vo.kpis) {
          if (!rk || typeof rk !== 'object' || Array.isArray(rk)) continue;
          const ko = rk as Record<string, unknown>;
          const label = trimWithEllipsis(ko.label, 40);
          const value = trimWithEllipsis(ko.value, 40);
          if (!label || !value) continue;
          const kpi: NativeChartKpi = { label, value, tone: toneOf(ko.tone) };
          const unit = trimWithEllipsis(ko.unit, 20);
          if (unit) kpi.unit = unit;
          const delta = trimWithEllipsis(ko.delta, 40);
          if (delta) kpi.delta = delta;
          kpis.push(kpi);
        }
      }
      const lines: NativeChartRefLine[] = [];
      if (Array.isArray(vo.lines)) {
        if (vo.lines.length > 4) return null;
        for (const rl of vo.lines) {
          if (!rl || typeof rl !== 'object' || Array.isArray(rl)) continue;
          const lo = rl as Record<string, unknown>;
          const num = finiteNum(lo.value);
          if (num === null) continue;
          const line: NativeChartRefLine = {
            label: trimWithEllipsis(lo.label, 48) || String(num),
            value: num,
            tone: toneOf(lo.tone),
            dashed: lo.dashed !== false,
          };
          if (lo.y_axis === 1) line.y_axis = 1;
          lines.push(line);
        }
      }
      const vNote = trimWithEllipsis(vo.note, 300) || undefined;
      views.push({
        label: trimWithEllipsis(vo.label, 16),
        x,
        series,
        ...(kpis.length ? { kpis } : {}),
        ...(lines.length ? { lines } : {}),
        ...(vNote ? { note: vNote } : {}),
      });
    }
    const xLabel = trimWithEllipsis(o.x_label, 32) || undefined;
    const yLabel = trimWithEllipsis(o.y_label, 32) || undefined;
    const yUnit = trimWithEllipsis(o.y_unit, 32) || undefined;
    const y2Label = trimWithEllipsis(o.y2_label, 32) || undefined;
    const y2Unit = trimWithEllipsis(o.y2_unit, 32) || undefined;
    return {
      kind: 'chart',
      caption,
      ...(subtitle ? { subtitle } : {}),
      ...(note ? { note } : {}),
      ...(xLabel ? { x_label: xLabel } : {}),
      ...(yLabel ? { y_label: yLabel } : {}),
      ...(yUnit ? { y_unit: yUnit } : {}),
      ...(y2Label ? { y2_label: y2Label } : {}),
      ...(y2Unit ? { y2_unit: y2Unit } : {}),
      views,
    };
  }

  if (kind === 'table') {
    const views: NativeTableView[] = [];
    for (const rv of rawViews) {
      if (!rv || typeof rv !== 'object' || Array.isArray(rv)) return null;
      const vo = rv as Record<string, unknown>;
      if (!Array.isArray(vo.columns) || !vo.columns.length || vo.columns.length > 10) return null;
      if (!Array.isArray(vo.rows) || !vo.rows.length || vo.rows.length > 100) return null;
      const rawCols = vo.columns;
      const rawRows = vo.rows;
      const columns: NativeTableColumn[] = [];
      const colKeys = new Set<string>();
      for (const rc of rawCols) {
        if (!rc || typeof rc !== 'object' || Array.isArray(rc)) return null;
        const co = rc as Record<string, unknown>;
        const key = trimWithEllipsis(co.key, 32);
        const label = trimWithEllipsis(co.label, 40);
        const cType = typeof co.type === 'string' ? co.type.trim().toLowerCase() : 'text';
        if (!key || !label || colKeys.has(key) || !NATIVE_COL_TYPES.has(cType as NativeTableColumn['type'])) return null;
        colKeys.add(key);
        const rawAlign = typeof co.align === 'string' ? co.align.trim().toLowerCase() : '';
        const align: NativeTableColumn['align'] =
          rawAlign === 'right' || rawAlign === 'center' || rawAlign === 'left'
            ? rawAlign
            : cType === 'number'
              ? 'right'
              : 'left';
        const col: NativeTableColumn = {
          key,
          label,
          type: cType as NativeTableColumn['type'],
          align,
          sortable: co.sortable !== false,
        };
        const unit = trimWithEllipsis(co.unit, 20);
        if (unit) col.unit = unit;
        const warnAbove = finiteNum(co.warn_above);
        if (warnAbove !== null) col.warn_above = warnAbove;
        const redAbove = finiteNum(co.red_above);
        if (redAbove !== null) col.red_above = redAbove;
        if (co.hide_mobile === true) col.hide_mobile = true;
        columns.push(col);
      }
      const rows: NativeTableRow[] = [];
      for (let rIdx = 0; rIdx < rawRows.length; rIdx += 1) {
        const rr = rawRows[rIdx];
        if (!rr || typeof rr !== 'object' || Array.isArray(rr)) return null;
        const ro = rr as Record<string, unknown>;
        const rawCells = ro.cells && typeof ro.cells === 'object' && !Array.isArray(ro.cells) ? (ro.cells as Record<string, unknown>) : null;
        if (!rawCells) return null;
        const cells: Record<string, string | number | NativeTableBarSeg[]> = {};
        for (const col of columns) {
          const val = rawCells[col.key];
          if (val === undefined || val === null) continue;
          if (col.type === 'number') {
            const num = finiteNum(val);
            if (num === null) return null;
            cells[col.key] = num;
          } else if (col.type === 'bar') {
            if (!Array.isArray(val)) continue;
            if (val.length > 6) return null;
            const segs: NativeTableBarSeg[] = [];
            for (const rs of val) {
              if (!rs || typeof rs !== 'object' || Array.isArray(rs)) continue;
              const so = rs as Record<string, unknown>;
              const num = finiteNum(so.value);
              if (num === null || num < 0) continue;
              segs.push({ label: trimWithEllipsis(so.label, 32), value: num, tone: toneOf(so.tone) });
            }
            if (segs.length) cells[col.key] = segs;
          } else {
            cells[col.key] = trimWithEllipsis(String(val), 160);
          }
        }
        const rowOut: NativeTableRow = {
          id: trimWithEllipsis(ro.id, 40),
          cells,
        };
        if (ro.tone !== undefined) rowOut.tone = toneOf(ro.tone);
        const detail = trimWithEllipsis(ro.detail, 600, false);
        if (detail) rowOut.detail = detail;
        const meta = kvListOf(ro.meta, 6, 40, 160);
        if (meta === null) return null;
        if (meta) rowOut.meta = meta;
        rows.push(rowOut);
      }
      assignUniqueIds(rows, 'r');
      let defaultSort: { col: string; dir: 'asc' | 'desc' } | undefined;
      if (vo.default_sort && typeof vo.default_sort === 'object' && !Array.isArray(vo.default_sort)) {
        const ds = vo.default_sort as Record<string, unknown>;
        const col = trimWithEllipsis(ds.col, 32);
        if (colKeys.has(col)) {
          defaultSort = { col, dir: ds.dir === 'asc' ? 'asc' : 'desc' };
        }
      }
      const rawFilter = trimWithEllipsis(vo.filter_col, 32);
      const filterCol = colKeys.has(rawFilter) ? rawFilter : undefined;
      const barLegend: { label: string; tone: NativeCanvasTone }[] = [];
      if (Array.isArray(vo.bar_legend)) {
        if (vo.bar_legend.length > 6) return null;
        for (const bl of vo.bar_legend) {
          if (!bl || typeof bl !== 'object' || Array.isArray(bl)) continue;
          const bo = bl as Record<string, unknown>;
          const lb = trimWithEllipsis(bo.label, 32);
          if (lb) barLegend.push({ label: lb, tone: toneOf(bo.tone) });
        }
      }
      const vNote = trimWithEllipsis(vo.note, 300) || undefined;
      views.push({
        label: trimWithEllipsis(vo.label, 16),
        columns,
        rows,
        ...(defaultSort ? { default_sort: defaultSort } : {}),
        ...(filterCol ? { filter_col: filterCol } : {}),
        ...(barLegend.length ? { bar_legend: barLegend } : {}),
        ...(vNote ? { note: vNote } : {}),
      });
    }
    return {
      kind: 'table',
      caption,
      ...(subtitle ? { subtitle } : {}),
      ...(note ? { note } : {}),
      views,
    };
  }

  return null;
}

/** v89/v90：服务端接收与吐出一轮的交互画布时只留认得的字段并严格卡体积与单轮上限 */
export function canvasesOf(v: unknown): TurnCanvas[] | undefined {
  if (!Array.isArray(v) || !v.length) return undefined;
  const out: TurnCanvas[] = [];
  let totalBytes = 0;
  for (const x of v.slice(0, TURN_CANVAS_MAX)) {
    const o: Record<string, unknown> = x && typeof x === 'object' && !Array.isArray(x) ? (x as Record<string, unknown>) : {};
    const rawId: string = trimWithEllipsis(o.id, 32);
    const id: string = rawId || `c${out.length}`;
    const caption: string = trimWithEllipsis(o.caption, 200);
    const isNative: boolean = o.kind === 'native';

    let item: TurnCanvas;
    let payloadBytes: number;
    if (isNative) {
      const spec = nativeSpecOf(o.spec);
      if (!spec) continue;
      payloadBytes = utf8ByteLength(JSON.stringify(spec));
      if (payloadBytes > TURN_CANVAS_HTML_MAX_BYTES || totalBytes + payloadBytes > TURN_CANVAS_TOTAL_MAX_BYTES) continue;
      item = { id, kind: 'native', caption: caption || spec.caption, spec };
    } else {
      const html: string = typeof o.html === 'string' ? o.html : '';
      if (!html.trim() || CANVAS_WHOLE_PAGE_RE.test(html)) continue;
      payloadBytes = utf8ByteLength(html);
      if (payloadBytes > TURN_CANVAS_HTML_MAX_BYTES || totalBytes + payloadBytes > TURN_CANVAS_TOTAL_MAX_BYTES) continue;
      item = { id, kind: 'sandbox', caption, html };
      if (typeof o.vary_name === 'string' && CANVAS_VARY_RE.test(o.vary_name.trim())) {
        item.vary_name = o.vary_name.trim();
      }
    }
    if (typeof o.image_id === 'string' && CANVAS_IMAGE_ID_RE.test(o.image_id.trim())) {
      item.image_id = o.image_id.trim().toLowerCase();
    }
    if (Array.isArray(o.states) && o.states.length) {
      const states: TurnCanvasState[] = [];
      for (const s of o.states.slice(0, 6)) {
        const so = s && typeof s === 'object' && !Array.isArray(s) ? (s as Record<string, unknown>) : {};
        const label = trimWithEllipsis(so.label, 16);
        const value = trimWithEllipsis(so.value, 40) || label;
        states.push({ label, value });
      }
      if (states.length) item.states = states;
    }
    if (typeof o.pick === 'number' && Number.isInteger(o.pick) && o.pick >= 0 && o.pick < Math.max(1, item.states?.length ?? 1)) {
      item.pick = o.pick;
    }
    if (o.theme === 'light' || o.theme === 'dark') {
      item.theme = o.theme;
    }
    totalBytes += payloadBytes;
    out.push(item);
  }
  return out.length ? out : undefined;
}

/** v32：服务端收下一轮的产物时只留认得的字段：文件名（必有，200 字内）、产物编号（v88，24 位十六进制）、云空间链接（只认 https）、大小、没传上的原因、在传；最多 50 个 */
export function artifactsOf(v: unknown): ArtifactItem[] {
  const out: ArtifactItem[] = [];
  for (const x of Array.isArray(v) ? v.slice(0, 50) : []) {
    const o: Record<string, unknown> = x && typeof x === 'object' && !Array.isArray(x) ? (x as Record<string, unknown>) : {};
    const name: string = typeof o.name === 'string' ? o.name.trim().slice(0, 200) : '';
    if (!name) continue;
    const item: ArtifactItem = { name };
    if (typeof o.key === 'string' && ARTIFACT_KEY_RE.test(o.key)) item.key = o.key;
    if (typeof o.link === 'string' && /^https:\/\/[^\s]+$/u.test(o.link) && o.link.length <= 2000) item.link = o.link;
    if (typeof o.size === 'number' && Number.isFinite(o.size) && o.size >= 0) item.size = Math.round(o.size);
    if (typeof o.error === 'string' && o.error.trim()) item.error = o.error.trim().slice(0, 300);
    if (o.uploading === true) item.uploading = true;
    out.push(item);
  }
  return out;
}
export type QuestionKind = 'deploy' | 'delete' | 'spend' | 'send' | 'occupy' | 'decision' | 'blocked' | 'other' | 'owner_asked';

/** v111：问题卡单个选项附带的视觉样张（图片走受鉴权 /api/images/:id，卡片 JSON 走安全文本预览，绝不含本机路径） */
export interface QuestionOptionSample {
  kind: 'image' | 'card' | 'note';
  /** 受鉴权图片通道 ID（16–64 位十六进制） */
  image_id?: string;
  w?: number;
  h?: number;
  name?: string;
  caption?: string;
  source?: 'local' | 'device';
  /** 样张仍在后台异步上传中，页面非阻塞展示占位 */
  pending?: boolean;
  /** 样张缓存已清理或已过期 */
  gone?: boolean;
  /** 不可展示原因或同步失败提示 */
  note?: string;
  /** CardKit JSON 样张文本预览标题与正文行 */
  title?: string;
  lines?: string[];
  elements_count?: number;
}

/** v111：紧凑决策包摘要，缺哪项就不下发、不占空间：高价值决策卡（decision / owner_asked）下发各项，其他题只下发写明的 cost */
export interface QuestionDecisionPack {
  /** 摘要背景（最多 240 字，保留段落换行，行首缩进与连续水平空白已压平） */
  background?: string;
  /** 仅在存在 background 且背景被截断或显式 background 之外另有独立 context 时由后端下发的完整展开文本（最多 2000 字、超出加“…”，同样保留段落换行并压平行首缩进）；手机端摘要区发生两行截断溢出时也会触发「展开全文」 */
  expanded_background?: string;
  evidence?: string;
  cost?: string;
  plan_url?: string;
  plan_title?: string;
}

export interface QuestionOption {
  label: string;
  description?: string;
  /** v111：该选项附带的原生视觉样张 */
  sample?: QuestionOptionSample;
}
export interface QuestionItem {
  id: string;
  header?: string;
  question: string;
  options: QuestionOption[];
  multiple?: boolean;
  /** 题目下面那行“背景”（Covey v20） */
  context?: string;
  /** v108：是否属于必须用户本人确认的题（五类一档高危、审批元数据、owner_asked 或敏感题）；false 时才允许按推荐代填 */
  must_owner?: boolean;
  /** v111：问题分类 */
  kind?: QuestionKind;
  /** v111：紧凑决策包摘要；decision / owner_asked 以外的题只有 cost */
  decision_pack?: QuestionDecisionPack;
}

/** v113：问题卡转交用户的说明（仅 triage.state === 'escalated' 时出现） */
export interface QuestionEscalationInfo {
  by: 'lead' | 'timeout' | 'owner' | 'error';
  why?: string;
  context?: string;
  recommend?: string;
  if_not?: string;
}

/** v113：专项页内联弹出问题卡所需的整卡级上下文（与 v111 题级 decision_pack、选项级 sample 互不覆盖） */
export interface QuestionInlineContext {
  custody: TopicCustody;
  project_mode?: ProjectMode;
  topic_title: string;
  topic_gist?: string;
  prev_summary?: string;
  recent_decisions?: string[];
  escalation?: QuestionEscalationInfo;
  jump: {
    topic_key: string;
    topic_number: number;
    turn_key: string;
  };
}

/** 问题卡总背景导语长度上限（与 Covey web_pairing.py 保持一致） */
export const QUESTION_SUMMARY_MAX_CHARS = 300;
/** 问题卡多来源话题数组上限（与 Covey web_pairing.py MAX_SOURCE_TOPICS 保持一致） */
export const QUESTION_SOURCE_TOPICS_MAX = 6;

/** v115：问题卡关联来源话题条目（由后端按五级优先级解析产出，问题关闭后仍保留供溯源） */
export interface QuestionSourceRef {
  topic_key: string;
  number: number;
  title: string;
  custody?: TopicCustody | '';
  /** 第五级由正文 T 号推断得出的来源标记 */
  inferred?: boolean;
  /** 静默唤醒且唯一触发来源未显式传入时由后端自动关联的标记 */
  auto_linked?: boolean;
}

/** 按 T 号反查话题响应（GET /api/topics/by-number/:number）：依次查近期 topics、全量 topic_catalog 与历史 topic_archive */
export interface TopicByNumberFound {
  found: true;
  key: string;
  number: number;
  title: string;
  project_key: string | null;
  kind: TopicKind;
  /** 是否已在近期 topics 表中（false 表示更早话题，打开后走自动按需载入） */
  in_board: boolean;
  source: 'topics' | 'catalog' | 'archive';
}
export interface TopicByNumberMissing {
  found: false;
  number: number;
}
export type TopicByNumberResponse = TopicByNumberFound | TopicByNumberMissing;

/** 一个 open 的问题（key 即问题 token） */
export interface QuestionView {
  token: string;
  topic_key: string;
  turn_key: string | null;
  questions: QuestionItem[];
  state: string;
  answer: unknown;
  /** “不处理”能不能点（Covey v20，同飞书问题卡；v29 去掉了先问一句） */
  extras?: boolean;
  /** 常规低风险单题（>= 2 个选项且不含五类高危）是否允许一键「交给你定」 */
  delegatable?: boolean;
  /** 自动推进倒计时触发时间戳（epoch 秒）；未计划自动推进时为 null/未提供 */
  auto_advance_at?: number | null;
  /** 盖章时的托管来源：night 是周期托管时段（含旧的夜间托管），busy 是临时窗（忙碌托管）；旧后端未下发时缺省 */
  auto_advance_mode?: AutoAdvanceMode;
  /** 盖章时的托管程度（light 轻度 / standard 标准 / trust 信任；v101，旧卡按标准）；旧后端未下发时缺省 */
  auto_advance_level?: AutonomyLevel;
  /** 盖章时的时段名（如「工作日夜间」「午休」，临时窗是「忙碌托管」；v101）；旧后端未下发时缺省 */
  auto_advance_label?: string;
  /** 自动推进提示文案（倒计时或已暂停时提供） */
  auto_advance_hint?: string;
  /** 本题是否正在等待自动推进，可点「先等我」取消 */
  auto_advance_holdable?: boolean;
  /** 问题关闭方式（owner / night_auto / set_aside / lead 等）；旧后端未下发时缺省 */
  closed_by?: string;
  /** 点了“不处理”、话题下一轮还没带走：还能撤销（这时 state 不是 open） */
  restorable?: boolean;
  closed_at?: number | null;
  /** 什么时候问的（秒，Covey v9）：大厅按它把问题排进时间线 */
  asked_at?: number | null;
  /** 所属专项（由 Covey 随问题同步下发，旧后端可能省略） */
  project_key?: string;
  /** 所属话题的 T 号（负责人与管家无 T 号时省略） */
  topic_number?: number;
  /** v115：整卡级总背景导语（多题共享，保留段落换行，限 300 字） */
  summary?: string;
  /** 引发这道问题的来源子话题（如子话题转交负责人提问时的 topic_key），供横条与问题卡直达前文说明 */
  source_topic_key?: string;
  /** v115：按五级优先级解析出的来源话题列表（上限 6 条，关闭后仍保留供复盘直达） */
  source_topics?: QuestionSourceRef[];
  /** v115：超出来源上限而省略的条数（仅大于 0 时存在） */
  source_topics_omitted?: number;
  /** 自动推进（夜间托管或忙碌托管）替你选过的题才有：现在走到哪、还能不能「停下来」「改选」，和设置页「近期自动推进」同一份判断；旧 Covey 不推 */
  auto_control?: AutoControl;
  /** v113：整卡级内联上下文（供专项页弹出问题卡时展示前情摘要、决定、转交说明与直达链接） */
  inline_context?: QuestionInlineContext;
  /** Bridge 读盘起始时刻分配的单调版本号（防旧数据覆写新数据，老版本推送为 0 或省略） */
  ver?: number;
}

/** 自动推进了的问题卡现在走到哪：改选过、停下来了，或看它接着做的那一轮（在做、已做完、已停住）；那一轮的记录不在手边时是 advanced（已自动推进） */
export type AutoControlState = 'running' | 'done' | 'stopped' | 'overridden' | 'failed' | 'advanced';

/** 自动推进了的问题卡的状态和反悔按钮（Covey core/night_auto_advance.py 的 controls）：
 *  「停下来」发 answer 操作 {token, stop_auto: true}，「改选」发 {token, override_auto: true}（停掉接着做的那一轮，再发一张不自动推进的新卡） */
export interface AutoControl {
  state: AutoControlState;
  /** 在做、已做完、已停下来、已改选、已停住、已自动推进 */
  state_label: string;
  /** 接着做的那一轮还在跑或不确定已经结束，也没点过停下来或改选 */
  can_stop: boolean;
  /** 还没改选过 */
  can_override: boolean;
  /** 点停下来、改选的时刻（epoch 秒） */
  stopped_at?: number;
  overridden_at?: number;
  /** 改选后新发的问题卡 token */
  override_token?: string;
}

export interface TopicBrief {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  harness: string;
  model: string;
  /** v7：Covey 给的可读模型名（Opus 5.5） */
  model_name?: string;
  /** v43：这个话题用的仓库 */
  repos?: TopicRepo[];
  /** 最新一轮的一句摘要 */
  latest: string;
  latest_role: string;
  latest_status: string;
}

export interface WaitingItem {
  topic: TopicBrief;
  question: QuestionView | null;
}

export interface ProjectBrief {
  key: string;
  title: string;
  status: string;
  status_reason: string;
  goal: string;
  topic_count: number;
  waiting_count: number;
  running_count: number;
  updated_at: number;
}

export interface HomeResponse {
  waiting: WaitingItem[];
  running: TopicBrief[];
  unseen: TopicBrief[];
  projects: ProjectBrief[];
  /** 不属于任何专项、也没出现在上面三栏的话题（契约外追加） */
  loose: TopicBrief[];
  synced_at: string | null;
}

export interface OutboxView {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  state: string;
  message: string;
  created_at: string;
}

export interface ProjectDetailResponse {
  key: string;
  title: string;
  goal: string;
  status: string;
  status_reason: string;
  lead_topic_key: string | null;
  /** v112：同 SnapshotProject 的 mode、has_former_lead */
  mode?: ProjectMode;
  has_former_lead?: boolean;
  /** v113：驱动专项未读的最近一次负责人动作及托管/亲管子话题计数（仅 mode === 'project'） */
  lead_attention?: LeadAttentionInfo | null;
  delegated_count?: number;
  owner_driven_count?: number;
  memory: MemoryItem[];
  library: LibraryItem[];
  topic_keys?: string[];
  checklist?: ChecklistItem[];
  milestones?: ProjectNote[];
  decisions?: ProjectNote[];
  background?: string;
  actions?: BriefAction[];
  gaps?: ProjectGap[];
  updated_at: number;
  topics: TopicBrief[];
  outbox: OutboxView[];
  synced_at: string | null;
}

export interface StepView {
  id?: string;
  kind: string;
  label: string;
  /** 点开一行时显示：模型说了目的的那一步的命令，或被截断的完整名字（Covey contract v18，旧版没有） */
  detail?: string;
  started_at: number | null;
  ended_at: number | null;
  status: string;
}
/** v69：一轮执行过程中的中文进展说明（带精确时间戳 at，用于将 steps 按因果交织挂到对应进展章节下） */
export interface TurnProgressNote {
  id: string;
  at: number | null;
  text: string;
}
/** v70：按需拉取某一轮完整执行过程的结果（经 steps_fetch 回执 data 返回，不落 turns 常规同步表） */
export interface StepsFetchResult {
  steps: StepView[];
  total_steps: number;
  progress_notes?: TurnProgressNote[];
  /** 为 false 时表示受单次传输上限保护仅返回最新部分 */
  complete?: boolean;
}
/* ---- v88：按需打开一轮的产物（app/web/web_artifacts.py、app/web/web_ops.py artifact_fetch） ---- */
/** preview：按文件内容自动挑（小文本全文、大 .log 取末尾、别的大文本取开头、图片看图、别的二进制给下载）；head / tail：大文本要开头或末尾；download：整个文件给下载 */
export const ARTIFACT_FETCH_MODES = ['preview', 'head', 'tail', 'download'] as const;
export type ArtifactFetchMode = (typeof ARTIFACT_FETCH_MODES)[number];
/** 打不开时的原因：too_large 超过 20 MB、is_dir 是目录、not_found 文件不在了或这一轮的产物里找不到、denied 配置或凭据文件和软链、unreadable 读不了（设备不在线、不是普通文件） */
export const ARTIFACT_FALLBACK_REASONS = ['too_large', 'is_dir', 'not_found', 'denied', 'unreadable'] as const;
export type ArtifactFallbackReason = (typeof ARTIFACT_FALLBACK_REASONS)[number];
/** 文本最多返回多少字节（超过的标 truncated，slice 说是开头还是末尾） */
export const ARTIFACT_TEXT_MAX_BYTES = 512 * 1024;
/** 图片、下载最大多少字节（和上传附件同一个上限） */
export const ARTIFACT_FILE_MAX_BYTES = 20 * 1024 * 1024;
/** artifact_fetch 的 payload：要 topic_key、不带 project_key；key 和 name 二选一（name 只给没有 key 的旧轮次用，同名不止一个时 Covey 回找不到） */
export interface ArtifactFetchPayload {
  job_id: string;
  key?: string;
  name?: string;
  mode?: ArtifactFetchMode;
}
interface ArtifactFetchBase {
  /** 产物编号；按 name 找到的也带上，页面以后按它找 */
  key: string;
  name: string;
  /** 小写扩展名，带点（.md、.log），没有是空串 */
  ext: string;
  /** 文件的字节数；找不到、打不开时可能没有 */
  size?: number;
}
/** 文本：UTF-8，最多 ARTIFACT_TEXT_MAX_BYTES；truncated 时 slice 说是开头（head）还是末尾（tail），shown_bytes 是这段的字节数。.svg 一律按源码文本给 */
export interface ArtifactFetchText extends ArtifactFetchBase {
  kind: 'text';
  text: string;
  encoding: 'utf-8';
  truncated: boolean;
  slice: 'full' | 'head' | 'tail';
  shown_bytes: number;
}
/** 图片：已经送到网页，按 /api/images/:id 取 */
export interface ArtifactFetchImage extends ArtifactFetchBase {
  kind: 'image';
  image_id: string;
  w: number;
  h: number;
  mime: string;
}
/** 文件：已经送到网页的上传区（留 7 天），按 /api/uploads/:id/download 下载 */
export interface ArtifactFetchFile extends ArtifactFetchBase {
  kind: 'file';
  file_id: string;
  mime: string;
}
/** 打不开：原因和一句给人看的话，页面退回云空间链接 */
export interface ArtifactFetchFallback extends ArtifactFetchBase {
  kind: 'fallback';
  reason: ArtifactFallbackReason;
  message: string;
}
export type ArtifactFetchResult = ArtifactFetchText | ArtifactFetchImage | ArtifactFetchFile | ArtifactFetchFallback;

/* ---- v93：聊天区的只读 AI 辅助（app/web/web_im_assist.py、app/web/web_ops.py im_assist） ---- */
/** summary：把一段群聊或一个话题压成要点；draft：替使用者拟一条回复草稿（只回草稿文字，页面只能填进输入框，不会替他发） */
export const IM_ASSIST_MODES = ['summary', 'draft'] as const;
export type ImAssistMode = (typeof IM_ASSIST_MODES)[number];
/** 一次最多带几条消息、每条正文最多几个字、整个 payload 最多多少字节 */
export const IM_ASSIST_MESSAGES_MAX = 200;
export const IM_ASSIST_TEXT_MAX_CHARS = 2000;
export const IM_ASSIST_PAYLOAD_MAX_BYTES = 64 * 1024;
/** draft 的一句意图（如“委婉推到下周三”）最多几个字 */
export const IM_ASSIST_INTENT_MAX_CHARS = 200;
/** 没答出来的原因：off 没问模型（辅助模型设成了不用模型，或选的那个现在用不了）；failed 问了但这次没答出来（超时、拒答、出错、回答是空的） */
export const IM_ASSIST_ERROR_CODES = ['off', 'failed'] as const;
export type ImAssistErrorCode = (typeof IM_ASSIST_ERROR_CODES)[number];
/** 页面手上的一条消息：发件人显示名（最多 80 字）、纯文本正文（最多 IM_ASSIST_TEXT_MAX_CHARS 字，图片、卡片写成页面上的摘要字样）、发送时间（秒） */
export interface ImAssistMessage {
  sender: string;
  text: string;
  at?: number;
  msg_id?: string;
  /** 使用者自己发的 */
  is_self?: boolean;
}
/** im_assist 的 payload：不带 topic_key、project_key。messages 按从旧到新排，至少 1 条；
 *  draft 时 reply_to_msg_id 指 messages 里要回的那条（不给就回最后一条别人发的），intent 是使用者想怎么回 */
export interface ImAssistPayload {
  mode: ImAssistMode;
  messages: ImAssistMessage[];
  /** 会话或话题的名字，最多 120 字 */
  chat_title?: string;
  chat_kind?: 'dm' | 'group' | 'topic';
  reply_to_msg_id?: string;
  intent?: string;
}
/** im_assist 回执 data：ok 时 text 是摘要（短 Markdown：要点、还没定的、和你有关的）或回复草稿（纯文本，最多 8000 字）；
 *  ms 是模型用了多久 */
export interface ImAssistResult {
  ok: boolean;
  mode: ImAssistMode;
  text?: string;
  ms?: number;
  /** 正文太多、只看了最新的一部分时为 true，used 是看了几条 */
  truncated?: boolean;
  used?: number;
  error_code?: ImAssistErrorCode;
  error_text?: string;
}

/* ---- v105：搜更早的对话（发件 history_search；Covey 的 app/web/web_history_search.py，网页服务端 workbench.history-search.ts） ---- */
/** 一次最多回几个话题（默认、上限）、每个话题带最新的几轮（同 SEARCH_TURNS_SHOWN） */
export const HISTORY_SEARCH_LIMIT = 20;
export const HISTORY_SEARCH_LIMIT_MOST = 50;
export const HISTORY_SEARCH_HITS_SHOWN = 3;
/** 不是话题号的词里，最长的那个至少几个字（放开单字词，短词归档扫描由服务端时间与行数预算保护；只写 T 号的仍走按号直查） */
export const HISTORY_SEARCH_WORD_CHARS = 1;
export const HISTORY_SEARCH_OFFSET_MOST = 500;
/** 网页服务端：发出多久还没被 Covey 取走就作废（毫秒）；取走以后多久还没回执算超时；同样的搜索多久之内复用上一次的结果 */
export const HISTORY_SEARCH_EXPIRE_MS = 15_000;
export const HISTORY_SEARCH_RUN_MS = 45_000;
export const HISTORY_SEARCH_REUSE_MS = 30_000;
/** Covey 这么久既没来取件、也没推过数据，就当它不在线（毫秒），同页面上“3 分钟没同步”的提示 */
export const HISTORY_SEARCH_OFFLINE_MS = 180_000;
/** archive：按月归档的老轮次这次搜没搜。searched 搜了；building 本机的老对话全文索引还在建（这次只搜了任务目录里的）；
 *  unavailable 这台机器上没有这个索引（状态目录在网络盘又没设本机运行锁目录、SQLite 不带 trigram、没开管家），archive_note 写原因；
 *  none 还没有归档过的轮次，没什么可漏的 */
export const HISTORY_SEARCH_ARCHIVE = ['searched', 'building', 'unavailable', 'none'] as const;
export type HistorySearchArchive = (typeof HISTORY_SEARCH_ARCHIVE)[number];
/** 没搜成（state 是 failed）时网页服务端写的原因：offline Covey 好一阵没连上网页，没发出去；expired 15 秒内没被取走；
 *  timeout 取走了但 45 秒还没回执 */
export const HISTORY_SEARCH_STOPS = ['offline', 'expired', 'timeout'] as const;
export type HistorySearchStop = (typeof HISTORY_SEARCH_STOPS)[number];
/** history_search 的 payload：不带 topic_key、project_key。query 照 ⌘K 输入框原样给（shared/search.ts 拆词，空格分开的几个词都要中，
 *  T12、#12 只认话题号；控制字符和不成对的代理码点回 400），服务端存的是拆好再用空格连起来的词；project_key 只搜这个专项的话题和它的负责人；
 *  scope='butler' 仅看管家与私聊独立话题；layer/status/time/after/desk 为可选结构化筛选；limit/offset 控制单页与翻页 */
export interface HistorySearchPayload {
  query: string;
  project_key?: string;
  limit?: number;
  scope?: 'all' | 'butler';
  layer?: SearchLayer;
  status?: SearchStatus;
  time?: SearchTimeRange;
  after?: number;
  desk?: SearchDeskState;
  offset?: number;
}
/** 命中的一轮（一条任务记录：用户的话和这一轮的结果、检查点、状态行）。job_id 是任务编号，同网页库里 Agent 那一轮 data.job_id
 *  （没有像样编号的老记录是空串：照常显示，只是对不上网页库、不带 seq）；
 *  turn 是话题里的第几轮（按任务编号数，1 起，含已归档的）；where 是命中的字段（用户的话、结果、检查点阶段……），role 是 owner（用户的话、
 *  用户的回答）或 agent；snippet 是命中处前后一段（前 40 字、共 120 字，截了带“…”）；at 是这一轮的时间（秒）；archived 是已按月归档的 */
export interface HistorySearchHit {
  job_id: string;
  turn: number;
  role: 'owner' | 'agent';
  where: string;
  snippet: string;
  at: number;
  archived: boolean;
  /** 网页服务端补的：网页库里有这一轮（Agent 那一轮，同 topic_key、job_id）时它的 seq，页面据此去掉和近期结果重复的、点开直接跳过去；没有就不带 */
  seq?: number;
}
/** 一个话题一组（同 SearchGroup 的排法）：kind 是 butler 时是大厅管家，lead 时是专项负责人，标题写“专项名 · 负责人”；chat 是群话题的群 key（私聊是空串）；
 *  count 是这个话题命中的轮数，hits 是其中最新的至多 HISTORY_SEARCH_HITS_SHOWN 轮，at 是最新那一轮的时间（秒） */
export interface HistorySearchGroup {
  topic_key: string;
  number: number | null;
  title: string;
  kind: 'topic' | 'lead' | 'butler';
  project_key: string | null;
  chat: string;
  count: number;
  at: number;
  hits: HistorySearchHit[];
  /** 网页服务端补的：网页库里有这个话题的完整条目（近期快照里有它）；为假的点开时照更早的话题自动载入 */
  on_page?: boolean;
}
/** history_search 回执 data（state 是 done）：terms 是认下的词（页面拿它高亮）；groups 按最新命中的话题在前，最多 limit 个；total 是命中的轮数，
 *  more 是话题多于当前页或归档短词扫描触达预算；archive 见 HISTORY_SEARCH_ARCHIVE，不是 searched 时 archive_note 是给人看的一句原因；ms 是 Covey 搜了多久 */
export interface HistorySearchResult {
  terms: string[];
  groups: HistorySearchGroup[];
  total: number;
  more: boolean;
  archive: HistorySearchArchive;
  archive_note: string;
  ms: number;
  offset?: number;
  truncated?: boolean;
}
/** history_search 没搜成（state 是 failed）时网页服务端写进 data 的：为什么（HISTORY_SEARCH_STOPS），Covey 最近一次来取件或推数据的时刻（秒，
 *  不知道是 null）；message 是给人看的一句。Covey 自己回的 failed（词不对、不是使用者、旧版 Covey 不认）不带 data */
export interface HistorySearchStopped {
  stopped: HistorySearchStop;
  last_seen: number | null;
}

/** v71：把选中对话导出为飞书云文档的结果（经 share_doc 回执 data 返回） */
export interface ShareDocResult {
  url: string;
  title: string;
  token?: string;
}
export interface ShareDocPayload {
  title: string;
  markdown: string;
}
export interface PlanItem {
  title: string;
  state: string;
}
export interface TokenUsage {
  input?: number;
  output?: number;
  cache_read?: number;
  total?: number;
}
export interface TurnNote {
  /** remembered / voided / undone / skipped_ask / reference；v45 多 superseded（收起了）、pending（待审核） */
  kind: string;
  text: string;
  scope?: string;
  entry_id?: string;
}
/** v68：负责人被 Bridge 叫醒、没对外汇报的一轮：why 是为什么醒（“收件箱有新回执”），text 是它写的调度记录（最多 1200 字，多了带省略号） */
export interface TurnWake {
  why: string;
  text: string;
}
export interface StartedTopic {
  key: string;
  number: number;
  title: string;
  harness?: string;
}
/** v23：管家交给了谁。kind=topic 是话题（how：start 开的、send 转的、fork 分叉的），kind=lead 是专项的负责人（title 是专项名）。
 *  跨专项转交追踪到下游负责人轮次时，kind=lead 另带可选的 turn_state、state、summary、turn_job_id、turn_job_key 与 anchor。 */
export interface HandedTarget {
  key: string;
  kind: 'topic' | 'lead';
  number: number;
  title: string;
  project_key: string;
  how: string;
  /** 下游负责人轮次状态（仅 kind=lead 且追踪到下游轮次时带） */
  turn_state?: TurnHandoverPhase;
  /** 下游状态中文短词（排队中 / 处理中 / 等你确认 / 已回复 / 未完成） */
  state?: string;
  /** 下游负责人回复前两行摘要（至多 160 字） */
  summary?: string;
  /** 下游负责人任务编号（正整数规范化字符串） */
  turn_job_id?: string;
  /** 下游负责人任务键（无数字任务号时可用于定位） */
  turn_job_key?: string;
  /** 目标专项轮次相对路径（如 /projects/<pid>/chat?job=<id>） */
  anchor?: string;
}
export interface ContextUse {
  used: number;
  limit: number;
}

/* ---- v4：话题要点、进度、问题卡的回答、没做成的一轮（都可选，拿不到就不画） ---- */
export interface TopicGist {
  essence?: string;
  goal?: string;
  involves?: string;
  related?: number[];
  changed?: string;
  updated_at?: number;
}
/** 首包长静默停在哪一步（Bridge core/first_output.py）：准备环境、排队、上游重试、后端启动、请求已发没返回、模型在思考 */
export const SILENCE_STAGES = ['preparing', 'queued', 'retrying', 'starting', 'waiting', 'thinking'] as const;
export type SilenceStage = (typeof SILENCE_STAGES)[number];
/** 首包长静默的原因与自救（可选）：在跑的一轮快满或已满 3 分钟没有任何输出时才有，页面到 since 起满 3 分钟才画 */
export interface TopicSilence {
  job_id: number | null;
  /** 从几时起没有动静（秒）；重试、排队按它们开始的时刻算 */
  since: number;
  stage: SilenceStage;
  /** 运行栏上的短句，如“上游报错，重试中” */
  label: string;
  /** 看诊断里的整句 */
  words: string;
  /** 这一步换个模型帮不帮得上；准备环境、模型在思考时为 false */
  switchable: boolean;
  /** 重试了几次和上游原话，或前面还排着几个 */
  detail?: string;
  /** 这条线路最近一次报错：错误码、人话、时刻（HH:MM） */
  code?: string;
  code_words?: string;
  code_at?: string;
  /** 这一轮跑的线路（Harness · 模型） */
  route?: string;
  /** 点「切备用重试」会切到的模型；没有可切的时是 backup_why */
  backup?: string;
  backup_why?: string;
  /** 已经点过「切备用重试」，正在停下这一轮 */
  switching?: boolean;
}
export interface TopicProgress {
  /** 当前运行任务号（正整数或 null；旧版 Bridge 缺此字段时为 undefined） */
  job_id?: number | null;
  /** 当前运行任务收到首个模型输出的时刻（秒）；未收到或旧快照省略 */
  first_output?: number | null;
  /** 当前运行任务是否已有真实执行步骤或轨迹事件；旧快照省略 */
  has_steps?: boolean;
  /** 检查点的阶段那句话 */
  phase?: string;
  plan_done?: number;
  plan_total?: number;
  last_activity_at?: number | null;
  /** 最后一步的人话，如“在跑测试” */
  last_activity?: string;
  /** 估不出来时为 null */
  eta_seconds?: number | null;
  /** 超过 Covey 设的分钟数（COVEY_PROGRESS_STUCK_MINUTES）没有动静；最新一步是还在跑的命令时不算 */
  maybe_stuck?: boolean;
  /** 当前这步比此前平均每步慢时才有（docs/web.md 进度）：第几步、几时开始、已做几秒、此前平均每步几秒；否则为 null */
  slow_step?: TopicSlowStep | null;
  /** 最新一步是还在跑的命令时才有：几时开始、已跑几秒（到分钟）、是否已跑满卡住的分钟数 */
  command?: TopicCommand;
  /** v41：检查点里的下一步，≤120 字（专项「简报」里 session 行的“下一步”） */
  next_step?: string;
  /** v41：检查点 requires_user 时的 question，≤160 字：话题在等用户答什么 */
  waiting?: string;
  /** v58：已请求停止、任务还没停下（记录是 cancel_requested）：网页把“在做”写成“正在停…”；停下后这一轮不再推 progress */
  stopping?: boolean;
  /** 首包长静默的原因与自救；有输出、没到时候或旧版 Covey 时没有 */
  silence?: TopicSilence;
}
export interface TopicSlowStep {
  number: number;
  since: number | null;
  seconds: number;
  usual: number | null;
}
export interface TopicCommand {
  since: number | null;
  seconds: number;
  long: boolean;
}
export interface TurnAnswer {
  question: string;
  choice: string;
}
export const FAILURE_ACTIONS = ['continue', 'retry', 'diagnose', 'split', 'switch_model'] as const;
export type FailureAction = (typeof FAILURE_ACTIONS)[number];
/** v33：网页发 recover 操作能做的（和任务卡上同名按钮是同一个调用）；stop_auto_retry 只在排着自动重试时有；backup 用于干活话题换用备用模型接着做 */
export const RECOVER_ACTIONS = ['continue', 'retry', 'diagnose', 'split', 'stop_auto_retry', 'backup'] as const;
export type RecoverAction = (typeof RECOVER_ACTIONS)[number];
/** 一颗按钮在网页上怎么做（failure.how）：recover 发 recover 操作、switch 打开同页的换配置、settings 跳网页设置「模型」页（管家模型）、feishu 只有飞书能做 */
export const FAILURE_HOWS = ['recover', 'switch', 'settings', 'feishu'] as const;
export type FailureHow = (typeof FAILURE_HOWS)[number];
/** 按钮的 key：没成功的一轮能做的，加上排着自动重试时的“停止自动重试”与干活话题备用池的“用备用模型接着做” */
export type FailureButton = FailureAction | 'stop_auto_retry' | 'backup';
/** 干活话题备用池给这一轮的备用模型建议（不进 failure.actions，旧网页不会多画按钮） */
export interface TurnFailureBackup {
  harness: string;
  model: string;
  effort: string;
  label: string;
  action: 'backup';
}
/** v33：排好的自动重试（只在排着时有）：几点重试（秒）、第几次、一共几次（限流那条有进展就重新数，为 null）、为什么、现在就跑它的是哪个 action */
export interface TurnAutoRetry {
  state: 'pending';
  at: number | null;
  attempt: number | null;
  total: number | null;
  kind: string;
  now: 'retry' | 'continue' | null;
}
export interface TurnFailure {
  title: string;
  detail?: string;
  actions: FailureAction[];
  /** v33：按钮上的字（和任务卡一样：continue 是“检查并继续”，结果没发出去时是“重新投递结果”；retry 是“现在重试”） */
  labels?: Partial<Record<FailureButton, string>>;
  /** v33：每颗按钮怎么做 */
  how?: Partial<Record<FailureButton, FailureHow>>;
  /** v33：排着的自动重试；有它时只画“现在重试”“停止自动重试”和 actions 里别的，不另画 continue/retry */
  auto_retry?: TurnAutoRetry;
  /** 干活话题备用池的备用模型建议：有它时将“用备用模型接着做”作为主按钮，发 recover {job_id, action: 'backup'} */
  backup?: TurnFailureBackup;
}
/** v33：recover 操作的 payload（topic_key 是那一轮所在的话题、管家或负责人） */
export interface RecoverPayload {
  job_id: string;
  action: RecoverAction;
}

/* ---- v31：多参与者协作（docs/web.md 协作与三层记忆；规则在 Covey core/collab.py，网页一侧的移植在 shared/collab.ts） ---- */
/** 一轮属于哪次协作：汇总方交结论的那一轮是 integrator，协助方答咨询的那一轮（和它的回执行）是 helper */
export interface TurnCollab {
  key: string;
  role: 'integrator' | 'helper';
}
/** 一条证据：一句话，或带出处（话题的哪一轮、链接） */
export interface CollabEvidence {
  text: string;
  link?: string;
  topic_key?: string;
  seq?: number;
}
/** 协助方的答复：正文、证据、出处话题的哪一轮、核查时刻（秒） */
export interface CollabReply {
  text: string;
  evidence: CollabEvidence[];
  topic_key?: string;
  seq?: number;
  at?: number;
}
/** 一次咨询（number 1）或澄清（number 2）：谁问谁、状态（core/collab.py 的 ASK_TRANSITIONS）、问的话、答复 */
export interface CollabAsk {
  id: string;
  from: string;
  to: string;
  number: number;
  state: string;
  text: string;
  reply: CollabReply | null;
  /** 未接手、失败、到期、已取消时的原因（Covey collab_records.view 的 reason）；没有是空串 */
  reason: string;
  /** Covey 给的状态词（ASK_WORDS 的词），没有时网页自己按 state 取 */
  words?: string;
  /** 已结束（取消、到期）后才到的答复：只留档，不唤醒 */
  late?: { text: string; at?: number } | null;
}
/** 根请求：用户发起这次协作的那句话（消息 id；网页发的是 web-<op_id>），可另带任务键 */
export interface CollabRoot {
  message_id?: string;
  job?: string;
}
/** 协作条目（type=collab）：一次协作只有一个汇总方，其余是协助方；state 是 open、done、cancelled */
export interface CollabView {
  key: string;
  root: CollabRoot;
  integrator: string;
  helpers: string[];
  state: string;
  goal_rev?: string;
  created_at: number;
  updated_at: number;
  asks: CollabAsk[];
}

/** v7：用户那一轮是谁说的（你、专项负责人、管家）；v61：群里的话题里同事说的是 member，名字在 by_name；夜间自动推进是 auto */
export type TurnBy = 'owner' | 'lead' | 'butler' | 'member' | 'auto';
/** v19：一轮带的一张图。id 是内容哈希，图从 /api/images/:id 取（要登录、只有用户）；sent 用户发的，shown 任务推给用户看的（show_images，带 note）；gone 是网页上已过期 */
export interface TurnImage {
  id: string;
  w?: number;
  h?: number;
  kind?: 'sent' | 'shown';
  note?: string;
  gone?: boolean;
}

/** v27：这一轮用的什么配置（启动卡上的叫法），网页写在回答下面 */
export interface TurnRanWith {
  harness?: string;
  provider?: string;
  model?: string;
  effort?: string;
  workspace?: string;
}

/** 一轮附带的引用、转发卡片或合并转发内容（可选，旧快照省略） */
export interface TurnQuote {
  label?: string;
  text: string;
}

export const TURN_HANDOVER_PHASES = ['queued', 'running', 'waiting_user', 'done', 'failed'] as const;
export type TurnHandoverPhase = typeof TURN_HANDOVER_PHASES[number];

/** 跨专项转交下游负责人状态中文短词（与后端 TARGET_STATE_WORDS 一一对应） */
export const HANDED_LEAD_STATE_WORDS: Readonly<Record<TurnHandoverPhase, string>> = {
  queued: '排队中',
  running: '处理中',
  waiting_user: '等你确认',
  done: '已回复',
  failed: '未完成',
};

const SAFE_LEAD_ANCHOR_RE = /^\/projects\/([A-Za-z0-9_.~%-]+)(?:\/chat)?(?:\?[A-Za-z0-9_.~%&=-]+)?$/u;

/** 校验跨专项转交回执 anchor：解码 /projects/ 后首段并要求严格等于当前 project_key 且非 . / ..，拦截编码路径穿越与跨专项错指 */
export function isSafeLeadProjectAnchor(rawAnchor: string, projectKey: string): boolean {
  const pk: string = projectKey.trim();
  if (!pk || pk === '.' || pk === '..') return false;
  if (!rawAnchor || rawAnchor.length > 320 || rawAnchor.includes('..')) return false;
  const m: RegExpExecArray | null = SAFE_LEAD_ANCHOR_RE.exec(rawAnchor);
  if (!m) return false;
  try {
    const decoded: string = decodeURIComponent(m[1]);
    return Boolean(decoded) && decoded !== '.' && decoded !== '..' && decoded === pk;
  } catch {
    return false;
  }
}

export interface TurnHandover {
  target: 'butler' | 'lead';
  phase: TurnHandoverPhase;
}

/** v78：一轮是谁起的（Covey 记录里的轮次来源）。owner 本人说的不带；老任务按消息 id 推断，推不出也不带 */
export const TURN_SOURCES = ['handover', 'relay', 'lead', 'wake', 'answer', 'answer_for', 'schedule', 'bridge_wake', 'collab_ask', 'collab_reply'] as const;
export type TurnSource = typeof TURN_SOURCES[number];
/** v78：事件行（role 是 event）的小类：负责人调度、负责人派出了、成员话题做完了、转交回执、协助方回执 */
export const TURN_EVENTS = ['wake', 'dispatch', 'member_end', 'handover', 'collab_helper'] as const;
export type TurnEvent = typeof TURN_EVENTS[number];
/** 自动拉起轮次的细分来源：长命令结束、长命令超时巡检、定时回看、条件回看、周期任务、负责人唤醒 */
export const AUTO_WAKE_KINDS = ['bg_exit', 'bg_timeout', 'revisit_due', 'revisit_check', 'schedule', 'lead_wake'] as const;
export type AutoWakeKind = (typeof AUTO_WAKE_KINDS)[number];
export interface TurnAutoWake {
  kind: AutoWakeKind;
  /** 单行简明触发摘要（去掉内部前缀与模型指令，<=120 字） */
  summary?: string;
  /** 可展开查看的原触发详情（<=600 字） */
  detail?: string;
}

/** v83：持久化房间级转交引用，替代易过期的 main-thread/opened/ 供前端精确配对与去重 */
export const HANDOFF_REF_KINDS = ['dispatch', 'project_send', 'ask_butler', 'ask_lead'] as const;
export type HandoffRefKind = typeof HANDOFF_REF_KINDS[number];
export interface TurnHandoffRef {
  kind: HandoffRefKind;
  from_room: string;
  to_room: string;
  from_job_key?: string;
  source_message_id?: string;
}

/** v83：跨端分房已读水位白名单正则与类型（纯管家、全部动态、方向负责人） */
export const ROOM_KEY_RE = /^(butler|activity|lead:[A-Za-z0-9_-]{1,128})$/u;
export const ROOM_SCOPES = ['butler', 'lead', 'activity'] as const;
export type RoomScopeKind = typeof ROOM_SCOPES[number];
export const ROOM_ROLES = ['all', 'butler', 'lead', 'topic'] as const;
export type RoomRoleFilter = typeof ROOM_ROLES[number];

export interface RoomReadMark {
  key: string;
  at: number;
}

export interface RoomReadUpsertItem {
  room_key: string;
  turn_key: string;
  read_at: number;
}

export type RoomReadRequest = RoomReadUpsertItem | { items: RoomReadUpsertItem[] };

export interface RoomReadItemResponse {
  room_key: string;
  turn_key: string;
  read_at: number;
}

export type RoomReadResponse = RoomReadItemResponse | { items: RoomReadItemResponse[] };

export const CROSS_PROJECT_KINDS = ['ask', 'handover'] as const;
export type CrossProjectKind = (typeof CROSS_PROJECT_KINDS)[number];
export interface TurnCrossProject {
  kind: CrossProjectKind;
  source_project_name: string;
  source_project_id?: string;
  owner_present: boolean;
  internal?: boolean;
  returned?: boolean;
}

export interface TurnView {
  /** v116：跨专项直连的来源专项、动作、用户是否插话与是否交回；网页不靠正文猜对象 */
  cross_project?: TurnCrossProject;
  /** v78：这一轮是谁起的（你说的那一行和回答都带）；没有就是你自己说的，或旧数据 */
  source?: TurnSource;
  /** v78：Covey 自己起的这一轮（周期任务、到点回来看和长命令的叫醒、叫醒负责人），不是你刚说的话 */
  auto?: boolean;
  /** 结构化自动拉起元数据（长命令结束/超时、定时/条件回看、周期任务、负责人唤醒及触发摘要/详情） */
  auto_wake?: TurnAutoWake;
  /** v78：事件行的小类（只在 role 是 event 的行上） */
  event?: TurnEvent;
  /** v78：管家同时做几件事时，这一行来自其余几路的哪一路（1–4），并在管家的对话里；track_seq 是它在那一路里的第几条。
   *  这种行的 seq 是它前面管家自己有几条（和管家的行同号），排序和配对要先看路 */
  track?: number;
  track_seq?: number;
  /** v58：在跑的这一轮已请求停止、还没停下（同话题 progress.stopping）：这一轮的“在做”写成“正在停…” */
  stopping?: boolean;
  /** v31 新增，可选：这一轮属于哪次协作、是汇总方还是协助方 */
  collab?: TurnCollab;
  /** v31 新增，可选：这一轮用户那句话的消息 id（记忆的“查看原文”按它找，网页发件为 web-<op_id>） */
  message_id?: string;
  /** 网页发件/补充对应的稳定 op_id，供前端精确对账回收乐观气泡 */
  source_op?: string;
  /** v110：这句话是用户在插件面板的确认栏里点「确认发送」发出的（say 带 panel_origin），气泡上标“来自面板「…」” */
  panel_origin?: TurnPanelOrigin;
  /** v27 新增，可选：这一轮用的 Harness、供应商、模型、思考、工作区 */
  ran_with?: TurnRanWith;
  /** v19 新增，可选：这一轮的图 */
  images?: TurnImage[];
  /** v89 新增，可选：回答内图解的交互画布源码（网页端隔离沙箱渲染） */
  canvases?: TurnCanvas[];
  /** v97 新增，可选：改写过的长回复在飞书上发出去的大白话简版（不带飞书的灰字尾注，最多 64 KiB）；有它时 body 是完整原稿 */
  plain_body?: string;
  /** v19：用户对上一条消息的编辑，改后的全文已经放在原消息那一行（display、edited），这一行不再单画 */
  merged?: boolean;
  /** v7 新增，可选：谁说的；via 是把你的原话转来的一方 */
  by?: TurnBy;
  /** v61：by 是 member 时同事的名字（不知道时为空串，网页写“群成员”） */
  by_name?: string;
  via?: 'lead' | 'butler';
  /** v7：去掉内部前缀、给人看的正文（和 body 不同时才有）；edited 是你编辑过的消息；note 是答题时选项之外写的字 */
  display?: string;
  edited?: boolean;
  note?: string;
  /** 附带的引用消息、转发卡片或合并转发原文（可选，旧快照省略） */
  quote?: TurnQuote;
  /** v4 新增，可选 */
  answers?: TurnAnswer[];
  /** v100 新增，可选：回答问题卡时随回答带的附件摘要行（如“附件：图片 1 张、文件 1 个”），画在答题表下面，图片本身仍在 images；
   *  只传附件没写字时答案就是这一行，不再另给 */
  attachments?: string[];
  failure?: TurnFailure;
  /** v3 新增，都可选 */
  steps?: StepView[];
  /** v66 新增，可选：步骤超过 80 步截断时的真实总步数；未截断或旧快照省略，前端回退 steps.length */
  total_steps?: number;
  /** 运行轮次收到首个模型输出的时刻（秒，来自后端 timings.first_output）；未收到或旧快照省略 */
  first_output?: number | null;
  /** 运行轮次最近一次真实活动时刻（秒，来自后端任务记录与轨迹）；无或旧快照省略 */
  last_activity_at?: number | null;
  /** 运行轮次是否已有真实执行步骤或轨迹事件（即使明细未下发或已全部结束）；旧快照省略 */
  has_steps?: boolean;
  /** 列表接口在已完成轮次省略 steps 明细时的轻量步骤计数（总步数、工具步数、思考步数） */
  steps_count?: number;
  tool_steps?: number;
  think_steps?: number;
  /** v69 新增，可选：一轮执行过程中的带时间戳中文进展说明；旧快照或无进展说明时省略 */
  progress_notes?: TurnProgressNote[];
  /** 列表接口在已完成轮次省略 progress_notes 明细时的条数 */
  progress_notes_count?: number;
  plan?: PlanItem[];
  usage?: TokenUsage;
  seconds?: number;
  speed?: number;
  context?: ContextUse;
  notes?: TurnNote[];
  started_topics?: StartedTopic[];
  /** v68：负责人没对外汇报的一轮唤醒（role 是 event）：body 是一行摘要，这里是为什么醒、调度记录原文（展开才看） */
  wake?: TurnWake;
  /** 转交管家或本专项负责人后的状态与回复回执（role 是 event）：指明接收方与阶段，供普通话题和负责人对话页一致展示 */
  handover?: TurnHandover;
  /** v23：管家这一轮把你的话交给了谁（开的、转的话题，转给的负责人） */
  handed?: HandedTarget[];
  /** v23：普通话题这一轮的结论发到私聊顶层的时刻（秒） */
  relayed_at?: number;
  /** 可选，版本不升：专项的话题由负责人接着推的一轮（负责人派的、替你答题后续跑的、到点回来看叫醒的，或你答了这几种轮问的题），
   *  正常做完、没留问题卡时带，是飞书答案卡最后那行灰字的原话：“已交回「专项名」负责人续推，无需你操作”（最多 120 字）。
   *  你自己在话题里说的、留了问题卡或没做完的、带 failure 的、普通话题和停住的专项、管家和负责人的轮次都不带；旧 Covey 不推 */
  handed_back?: string;
  /** v83：轮次确定性归属主房（butler | lead:<pid> | topic:<tid>） */
  home_room?: string;
  /** v83：轮次落盘冻结的专项编号（独立话题与管家为空串） */
  turn_project_key?: string;
  /** v83：与飞书提醒解耦的网页语义可见域（butler | lead:<pid> | activity） */
  feed_scopes?: string[];
  /** v83：统一时间线排序时间戳（秒） */
  room_at?: number;
  /** v83：持久化转交引用（不依赖 7 天清理的 opened/） */
  handoff_ref?: TurnHandoffRef;
  /** v83：负责人语义汇报因飞书已回带而被跳过发卡，但网页负责人房照常显示正文 */
  feishu_deduped?: boolean;
  /** 大厅（/api/room）：这一轮属于哪个话题（管家、负责人或普通话题） */
  topic_key?: string;
  key: string;
  seq: number;
  role: string;
  status: string;
  body: string;
  job_id: string | null;
  started_at: number | null;
  ended_at: number | null;
  artifacts: ArtifactItem[];
  /** v34：这一轮检查点里的完成标准（{item, state: 满足|没满足|没查, evidence}），没有就不带 */
  criteria?: TurnCriterion[];
  /** v34：这一轮检查点里的交付（提交号、部署到哪、怎么验的），没有就不带 */
  delivery?: TurnDelivery;
  /** v43：这一轮带了几条记忆（used 是标题，codes 是短码），没有就不带 */
  memory?: TurnMemory;
  /** Bridge 读盘起始时刻分配的单调版本号（防旧数据覆写新数据） */
  ver?: number;
}

export interface TopicDetailResponse {
  topic: TopicBrief;
  workspace: string;
  project_title: string | null;
  turns: TurnView[];
  question: QuestionView | null;
  outbox: OutboxView[];
  synced_at: string | null;
}

export interface OutboxRequest {
  op_id: string;
  kind: OutboxKind;
  topic_key?: string;
  project_key?: string;
  payload: Record<string, unknown>;
}
export interface OutboxResponse {
  seq: number;
  op_id: string;
  state: string;
  /** 回执字段：只读 plugin_op、history_search（v105）走 POST /api/outbox?wait=N 一跳直返时，或 steps_fetch、artifact_fetch、history_search
   *  复用到已回执的旧单时附带；history_search 因 Covey 不在线当场没发出去时也带（state 是 failed）。旧服务端、超时未落定或复用到在途旧单时不带 */
  message?: string;
  patched?: OutboxPatched;
  data?: OutboxStatus['data'];
  picked_at?: string;
  waited?: boolean;
}
/** 按 op_id 读一条发件的结果（看板「整理」这种不属于话题的动作用） */
export interface OutboxStatus {
  op_id: string;
  kind: string;
  state: string;
  message: string;
  created_at: string;
  /** K5（T1082）：Covey 回执时随带写进库的条目（POST /openapi/sync/ack 的 items）。有它就说明这条操作改到的数据回执前已经在库里：
   *  页面按 items 取一次增量（快照 ?since=、那个话题的轮次），不用再等 Covey 下一次推送；旧服务端、回执没带条目时没有这个键 */
  patched?: OutboxPatched;
  /** v70/v71/v80/v82/v88/v93/v105/v114：按需拉取或导出操作（steps_fetch、share_doc、plugin_op、note_op、artifact_fetch、im_assist、history_search、branch_distill）随回执一次性返回的结果数据，常规列表接口不带此字段 */
  data?: StepsFetchResult | ShareDocResult | PluginOpResultData | NoteOpResult | ArtifactFetchResult | ImAssistResult | HistorySearchResult | HistorySearchStopped | BranchDistillResult;
  /** v105：history_search 被 Covey 取走的时刻（ISO）。还是 new 而有它，说明 Covey 在搜，页面接着等；还没取走、别的发件都没有 */
  picked_at?: string;
}
/** K5：回执随带的条目只给 type 和 key（正文已经落库，页面按它取增量）；data_rev 是写完这些条目之后的快照版本（见 SnapshotResponse.data_rev） */
export interface OutboxPatched {
  items: SyncRef[];
  data_rev?: string;
}

/** K4：请求头 X-Covey-Intent，告诉服务端这次取数为什么发：user 是点了按钮、进了页面（先排），poll 是定时轮询（默认），
 *  prefetch 是预取（库忙时让路）。不带等于 poll；POST /api/outbox、GET /api/outbox/:opId 不看它，总是先排 */
export const INTENT_HEADER = 'X-Covey-Intent';
/** v80：服务端内存水位高时的降级响应头（high / critical），页面据此把轮询退避并暂停日志自动刷新 */
export const DEGRADED_HEADER = 'X-Covey-Degraded';

/* ---- v1：快照、增量 turns、搜索 ---- */
export type TopicKind = 'topic' | 'butler' | 'lead';

export interface SnapshotProject {
  key: string;
  /** Bridge 分配的固定头像名，与飞书卡片相同；旧数据可能没有。 */
  avatar?: string;
  title: string;
  goal: string;
  status: string;
  status_reason: string;
  lead_topic_key: string | null;
  started_at: number | null;
  topic_keys: string[];
  memory: MemoryItem[];
  /** v31：专项记忆的版本（8 位十六进制，增删一条就变；负责人的状态包末尾那行“专项记忆版本”是同一个值） */
  memory_version?: string;
  library: LibraryItem[];
  updated_at: number;
  counts: { topics: number; waiting: number; running: number };
  /** v40：负责人的目标检查表（「进度」标签）；旧 Covey、负责人还没写时没有。服务端至多留 300 条：没满足的全留，满足的按做完时刻从新到旧 */
  checklist?: ChecklistItem[];
  /** v40：负责人记的里程碑和收尾，最新 10 条，旧的在前 */
  milestones?: ProjectNote[];
  /** v40：决定日志，最新 10 条，旧的在前 */
  decisions?: ProjectNote[];
  /** v41：负责人写的背景（≤300 字）；没写就没有这个键 */
  background?: string;
  /** v41：动作（含 dropped，网页不画 dropped）；没写就没有这个键。服务端至多留 150 个：没标 dropped 的全留，其余按做完或改动时刻从新到旧 */
  actions?: BriefAction[];
  /** v41：没处理的协作缺口；没有就没有这个键 */
  gaps?: ProjectGap[];
  /** K1b（T1082 二期）：快照带 compact=1 时才有：专项记忆的真实条数（这时 memory 是空数组）。旧服务端没有，页面退回 memory.length */
  memory_count?: number;
  /** K1b：快照带 compact=1 时才有：专项文件的真实份数（这时 library 是空数组）。旧服务端没有，页面退回 library.length */
  library_count?: number;
  /** v82：专项总记轻摘要（仅存在非空 note.md 或已关联飞书文档时写入） */
  note_meta?: NoteMeta;
  /** v102：专项自己的托管设置（inherit 是没单设、跟随全局）；旧 Covey 不推 */
  autonomy?: AutonomyOverrideMode;
  /** v102：专项里没单设的话题现在按哪一档托管（project_id 只在专项单设时有）；旧 Covey 不推 */
  effective_autonomy?: EffectiveAutonomy;
  /** 专项在 topic_catalog 里且不在近期 topics 表中的更早话题数（单次 GROUP BY 聚合，旧库或表未建时省略） */
  older_topic_count?: number;
  /** Bridge 读盘起始时刻分配的单调版本号（防旧数据覆写新数据） */
  ver?: number;
  /** v112：group 是分组（用户自己建的归类，没有负责人，lead_topic_key 为空，不耗模型）；project 是带负责人的专项。旧 Covey 不推，当 project */
  mode?: ProjectMode;
  /** v112：从专项降成分组时留着原来负责人的对话，再开启负责人会接着用它；旧 Covey 不推 */
  has_former_lead?: boolean;
  /** v113：驱动专项未读的最近一次负责人面向用户动作（汇报 / 受阻 / 验收 / 用户在场直答） */
  lead_attention?: LeadAttentionInfo | null;
  /** v113：当前专项下由负责人后台托管的子话题数 */
  delegated_count?: number;
  /** v113：当前专项下由用户亲自跟进的子话题数 */
  owner_driven_count?: number;
}

/** v113：工作台一期在手态、结案来源、托管态与负责人提醒类型 */
export const DESK_STATES = ['open', 'closed', 'ephemeral'] as const;
export type DeskState = (typeof DESK_STATES)[number];
export const DESK_CLOSED_BYS = ['owner', 'auto'] as const;
export type DeskClosedBy = (typeof DESK_CLOSED_BYS)[number];
export const TOPIC_CUSTODIES = ['delegated', 'owner_driven'] as const;
export type TopicCustody = (typeof TOPIC_CUSTODIES)[number];
export const LEAD_ATTENTION_KINDS = ['report', 'blocked', 'finish', 'reply'] as const;
export type LeadAttentionKind = (typeof LEAD_ATTENTION_KINDS)[number];
export interface LeadAttentionInfo {
  at: number;
  kind: LeadAttentionKind;
}
/** v113：调整话题在手态（发件 kind=topic_desk，要 topic_key、不带 project_key） */
export interface TopicDeskPayload {
  state: 'open' | 'closed';
}
/** v113：显式切换带负责人专项子话题的托管态（发件 kind=topic_custody，要 topic_key、不带 project_key；note 仅交回托管时可带，最多 500 字） */
export const TOPIC_CUSTODY_NOTE_MAX = 500;
export interface TopicCustodyPayload {
  custody: TopicCustody;
  note?: string;
}

/** v112：专项条目的 mode */
export const PROJECT_MODES = ['project', 'group'] as const;
export type ProjectMode = (typeof PROJECT_MODES)[number];
/** v112：group_create 一次最多放进新分组的话题数（Covey app/web/web_group_ops.py GROUP_TOPICS_MAX） */
export const GROUP_TOPICS_MAX = 20;
/** v112：新建分组（发件 kind=group_create，不带 topic_key、project_key）。name 非空、最多 PROJECT_TITLE_MAX 字；topic_keys 是要放进去的话题；
 * avatar 来自 PROJECT_AVATARS。不要负责人、不发飞书卡、不耗模型 */
export interface GroupCreatePayload {
  name: string;
  topic_keys?: string[];
  avatar?: ProjectAvatarName;
}
/** v112：给分组开启负责人（发件 kind=group_upgrade，要 project_key、不带 topic_key）。goal 最多 PROJECT_GOAL_MAX 字；lead 是负责人用的
 * Harness、模型和思考预算（不填跟管家的设置）；填了 goal 或 wake=true 才让负责人先跑一轮，否则就绪后等你发第一句话 */
export interface GroupUpgradePayload {
  goal?: string;
  /** 不带或 null：按管家的设置选；带了 harness 就不能是空白 */
  lead?: { harness: string; model?: string; effort?: string } | null;
  wake?: boolean;
  /** v113：可选，为 true 时把组里原有成员一并交由负责人托管；缺省 false 保留用户亲管 */
  delegate_members?: boolean;
}
export const PROJECT_GOAL_MAX = 2000;
/** group_downgrade（降为分组）、group_dissolve（解散分组，只对分组）：要 project_key、不带 topic_key，payload 空 */

/** v41：动作的状态只有 open、dropped（Covey core/project_actions.py）；做完、在做、等你这些是网页按条目和话题算的，不存 */
export const ACTION_STATES = ['open', 'dropped'] as const;
export type ActionStoredState = (typeof ACTION_STATES)[number];
/** v41：负责人拆出的一个动作。items 是检查表条目 id；topics 是话题 key（也认 T 号）；title ≤30 字，note ≤80 字（负责人那一句现状）；
 * at 是动作最后改动的时刻（秒） */
export interface BriefAction {
  id: string;
  title: string;
  note: string;
  items: string[];
  topics: string[];
  state: ActionStoredState;
  at: number;
  /** 可选（版本不升，旧 Covey 不推）：交付完成的时刻（秒）：条目都满足且至少一条是 done（或已归档到 checklist-archive.jsonl，
   * 只归档 done 的，网页拿不到它们）时才带，取 done 条目的 done_at 最大的，都没有完成时刻时用动作的 at。没做完的、条目全是
   * dropped 的（用户放弃了，没交付）不带。dropped 的动作带它就是做完后才标的，可以当做完画 */
  done_at?: number;
  /** 可选（版本不升，旧 Covey 不推）：核心主线（Covey core/project_actions.py）。track 只在标成主线时带 'mainline'（普通动作不带）；
   * next_step 是负责人写的下一步（≤120 字）、paused_reason 是有意停下的原因（≤80 字），写了才带；mainline 只在主线没做完时带 */
  track?: 'mainline';
  next_step?: string;
  paused_reason?: string;
  mainline?: MainlineFacts;
}
/** 没做完的主线现在怎样（Covey app/web/web_collect.py mainline_wire，按推送那一刻算）：running 是它在跑的话题数，last_at 是它最后一次动的
 * 时刻（秒），stall_at 是从哪一刻起算断档（0：现在不会断档：有话题在跑、有意暂停或在等你），页面拿它和自己的时钟比；leftovers 是断档时
 * 它停在哪的话题（新的在前）：undeployed 有提交没部署（合进待部署或停在分支），ended 结束后没人接 */
export interface MainlineFacts {
  running: number;
  last_at: number;
  stall_at: number;
  leftovers: MainlineLeftover[];
}
export interface MainlineLeftover {
  topic: string;
  kind: 'undeployed' | 'ended';
  at: number;
}
/** v41：一条没处理的协作缺口：thread 是报缺口的话题（key 或 T 号），text ≤200 字 */
export interface ProjectGap {
  id: string;
  thread: string;
  text: string;
  at: number;
}

/** 目标检查表的状态（Covey core/project_checklist.py STATES）：open 没满足、done 满足、blocked 卡住、dropped 不做了 */
export const CHECKLIST_STATES = ['open', 'done', 'blocked', 'dropped'] as const;
export type ChecklistState = (typeof CHECKLIST_STATES)[number];
/** v40：目标检查表的一条（docs/web.md 专项条目）。topic 是交付话题的 key（还没派是空串）；needs 是它等的条目 id；
 * at 是条目最后改动的时刻（秒），不是完成时刻 */
export interface ChecklistItem {
  id: string;
  criterion: string;
  topic: string;
  needs: string[];
  evidence: string;
  gap: string;
  state: ChecklistState;
  at: number;
  /** v41，都可选（旧 Covey 不推）：title 是 ≤24 字的短标题；waiting_on 写过才有，'owner' 是下一步在用户手上、空串是写过“不在用户手上”
   * （没有这个键就退回按缺口文字推断）；done_at 是转成 done 的时刻（秒，非 0 才有）；topics 是参与这一条的几个话题（key 或 T 号，
   * 不含 topic 自己时 topic 仍是主要的那个） */
  title?: string;
  waiting_on?: string;
  done_at?: number;
  topics?: string[];
  /** T971：下一步转到用户手上的时刻（秒，非 0 才有；负责人再改这一条也不变），“已等多久”从它算；旧 Covey 不推时用 at */
  waiting_since?: number;
}
/** v40：专项记录里的一条进展或决定：kind 是 milestone、finish（里程碑），决定日志里多是 note */
export interface ProjectNote {
  id: string;
  at: number;
  kind: string;
  text: string;
}

/** 统一话题视图的四大分组：要你处理（act）、在做含排队（running）、有结果没看（result）、静默背景（calm） */
export type TopicViewGroup = 'act' | 'running' | 'result' | 'calm';

/** Covey 同步层统一派生的话题视图（服务端计数与前端各视图直读，消除多处各自推导） */
export interface TopicView {
  tone: string;
  raw_tone?: string;
  group: TopicViewGroup;
  pressing: boolean;
  live: boolean;
  unread_result: boolean;
  sort_key: number;
}

/** 结果收件箱的层（Covey 的 core/delivery_state.py）：decide 待拍板（等你）、error 报错停住（停住了、可能卡住）、
 * live 已生效可用、shipping 排队上线中 */
export type DeliveryLayer = 'decide' | 'error' | 'live' | 'shipping';
/** 话题的交付状态：结果落在收件箱的哪一层，最新一次交付的提交走到哪了。只是展示用的分层，tone、view 和未读数照旧；
 * 在做、排队、空闲和用户自己停的话题没有它，旧 Covey 不推 */
export interface DeliveryState {
  layer: DeliveryLayer | string;
  /** 这一层的词：待拍板、报错停住、已生效可用、排队上线中 */
  label: string;
  /** doc：最新的交付没写提交（报告、分析，做完就能用）；code：写了提交或部署 */
  kind: 'doc' | 'code' | string;
  /** code 才有（等你、停住的话题在提交量出来之前没有）：交付进度的阶段（core/delivery_pipeline.py：live、bridge_live、releasing、
   * queued_release、held、landed、landing、queued_land、unlanded 还没合入），这台机器跟不到的提交按话题自己写的：committed 已提交待部署、claimed 写了部署 */
  stage?: string;
  /** 行内短标签：已生效、自动测试中、排队测试、排队合入、网页待审批、待上线、已提交待部署… */
  phase?: string;
  /** 一句话：交付进度的原话（自动上线中：带扩展核心测试），或话题写的部署 */
  detail?: string;
  /** true：本机文件和本地 git 量出来的；false：照话题自己写的 */
  measured?: boolean;
  /** 上线停住了：自动上线暂停或停在某一步、合入没成 */
  held?: boolean;
  /** 最新交付的提交（12 位，最多 3 个），没列出的有几个 */
  commits?: string[];
  commits_more?: number;
}

/** 干活话题已切到备用模型状态里的一侧模型路由 */
export interface TopicWorkerFailoverRoute {
  harness: string;
  model: string;
  effort?: string;
  label: string;
}

/** 话题条目上的干活话题备用池激活态：话题当前在用备用模型时才带，切回或换配置后清除 */
export interface TopicWorkerFailover {
  from: TopicWorkerFailoverRoute;
  to: TopicWorkerFailoverRoute;
  reason: string;
  reason_words: string;
  auto: boolean;
  at: number | null;
  job_id: number | string | null;
}

/** 支线话题的来源元数据（仅普通话题、由「带上下文另开话题」创建时透出，旧数据不带） */
export const BRANCH_TOPIC_KEY_RE = /^[0-9a-f]{16,128}$/u;
export interface TopicBranchOrigin {
  key: string;
  number: number | null;
  title: string;
  /** 来自管家对话（butler）或专项负责人对话（lead）时才带；不带就是普通话题 */
  kind?: Exclude<TopicKind, 'topic'>;
  /** 来自负责人对话时，它的专项 */
  project_key?: string;
}

/** 网页带上下文另开话题时附带摘录的最大字数（与 Bridge web_launch.EXCERPT_CHARS 一致） */
export const BRANCH_EXCERPT_MAX = 4000;

/** 从管家或负责人对话另开时带最近多少轮（与 Bridge switch_handoff.LONG_SOURCE_ROUNDS 一致） */
export const BRANCH_LONG_SOURCE_ROUNDS = 100;

/** 共创支线状态与并回模式常量（协议 v114 可选能力，向后兼容） */
export const BRANCH_STATES = ['exploring', 'merged', 'discarded'] as const;
export type TopicBranchState = (typeof BRANCH_STATES)[number];
export const BRANCH_MERGE_MODES = ['next_turn', 'immediate'] as const;
export type BranchMergeMode = (typeof BRANCH_MERGE_MODES)[number];
export const BRANCH_MERGE_TEXT_MAX = 4000;
export const BRANCH_DISCARD_REASON_MAX = 300;
export const BRANCH_DISTILL_TEXT_MAX = 2000;

/** 支线自身当前状态（exploring 探索中 / merged 已并回 / discarded 已舍弃），旧 Covey 不推 */
export interface TopicBranchMeta {
  state: TopicBranchState;
  updated_at?: number;
  mode?: BranchMergeMode;
  discard_reason?: string;
}

/** 挂在原话题下一轮背景里的待注入支线结论或舍弃参考（原话题发下一条消息时自动带上） */
export interface PendingBranchNote {
  id: string;
  kind: 'merge' | 'discard_reason';
  source_key: string;
  source_number: number | null;
  source_title: string;
  preview: string;
  text: string;
  at: number;
}

/** branch_distill：按需提炼支线结论草稿（只读），payload 可空或带 job_id/seq */
export interface BranchDistillPayload {
  job_id?: number;
  seq?: number;
}

/** branch_distill 回执 data：可编辑的 300–600 字支线结论草稿（辅助模型不可用时自动退回规则初稿） */
export interface BranchDistillResult {
  ok: boolean;
  text: string;
  fallback?: boolean;
  fallback_reason?: string;
  rounds?: number;
  chars?: number;
  ms?: number;
}

/** branch_merge：把编辑好的支线结论并回原话题（next_turn 附入下一轮背景 / immediate 立即排队继续） */
export interface BranchMergePayload {
  text: string;
  mode: BranchMergeMode;
  reuse_images?: string[];
}

/** branch_discard：一键舍弃支线并归档收起，可选附一句不采纳原因给原话题参考 */
export interface BranchDiscardPayload {
  reason?: string;
}

export interface SnapshotTopic {
  /** v43：同 TopicBrief；workspace 保留只读，旧话题显示用 */
  repos?: TopicRepo[];
  workspace?: string;
  /** 带上下文另开话题的来源话题（key、T 编号与标题）；普通非支线话题不带 */
  branched_from?: TopicBranchOrigin;
  /** 支线话题状态（exploring / merged / discarded）；普通非支线话题与旧 Covey 不带 */
  branch?: TopicBranchMeta;
  /** 原话题待注入下一轮背景的支线结论或舍弃参考；无待注入项或旧 Covey 不带 */
  pending_branch_notes?: PendingBranchNote[];
  key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  harness: string;
  model: string;
  /** v7：Covey 给的可读模型名（Opus 5.5） */
  model_name?: string;
  /** 模型不是 Harness 自带账号的时，它的供应商在模型名里的写法（Antigravity · Flux · Gemini 4 Neon 的 Flux），和设置、启动卡一个叫法；
   * 自带的不带。model_name 去掉了 flux/ 这样的路由前缀，没有它网页会把跑在 Flux 上的话题写成自带的。旧 Covey 不推 */
  provider_name?: string;
  /** 最新一轮一句话，≤120 字 */
  latest: string;
  latest_role: string;
  /** v3：已有几轮、第一轮开始、上下文、在跑那一轮此刻的样子 */
  round: number;
  started_at: number | null;
  context: ContextUse | null;
  running: RunningNow | null;
  /** v4，可选 */
  gist?: TopicGist;
  progress?: TopicProgress;
  /** 最新一轮的 status 和它的 failure（看板“停住”用） */
  latest_status?: string;
  latest_failure?: TurnFailure;
  /** 最新一轮的 key（“先放着”记的是它） */
  latest_key?: string;
  /** 最新一轮的任务号（v33 recover 要它：看板上的「检查并继续」直接点，不用先进话题） */
  latest_job_id?: string;
  /** v5：状态词表的 key（covey core/look.py STATES：waiting、stopped、stuck、result、running、queued、done、cancelled、idle）。
   * 网页按它上色、取词；旧 Bridge 推的数据没有它，退回看 state */
  tone?: string;
  /** v6：它在 Covey 看板上的哪一组（同 tone 的 key；空串＝不在看板上：看过 12 小时的结果、点了“不管了”的）。
   * “要你处理”里的停住了和侧栏红点按它算，和看板一致；关了飞书 Pin 的 Covey 也推，更早的不推时退回看 tone */
  board?: string;
  /** 统一派生视图（Covey 同步层按同一口径产出，服务端与前端直读；旧数据没有时由 shared/topicView.ts 同口径回退派生） */
  view?: TopicView;
  /** 结果收件箱的层和交付走到哪了（只有普通话题，有才带；shared/deliveries.ts 的 deliveryStateOf 整形） */
  delivery_state?: DeliveryState;
  /** 干活话题当前已切到备用模型（切回或换过别的配置后消失），供话题顶栏黄条与一键切回使用；自己选过配置的负责人（kind=lead）也带 */
  worker_failover?: TopicWorkerFailover;
  /** v13：成员话题什么时候进的专项（秒）。专项报告只算它进来以后结束的轮次，和专项卡的 token 同一个口径；没有就从专项开始算 */
  joined_at?: number;
  /** v20：话题现在的配置（只有 kind=topic、Covey 读得到模型目录时才有）。有它且设置里有 launch 时，输入框下的配置栏能点开换配置。
   * v36 起专项负责人（kind=lead）也带：同一个面板只列 bridge_tools 的模型、不画工作区和运行方式（负责人留在它读的地方）；
   * v112 起管家（kind=butler）也带，和设置里管家的配置是同一份，config.source 说它来自哪一层 */
  config?: TopicConfig;
  /** v34：Covey 的定时回看（开了到点回来看、有预约才有）：几点（秒）、看什么；v35 起带 set_at（取消时核对）和 running（Covey 正在回看） */
  revisit?: TopicRevisit;
  /** v77：本机长命令（covey bg）活跃列表，带纯 os.stat 日志活跃度与 can_stop（外部 watch 恒为 false） */
  bg_commands?: TopicBgCommand[];
  /** 绑定到本话题或近期驱动过本话题的周期任务轻量摘要 */
  bound_schedules?: TopicBoundSchedule[];
  /** v34 / v79：等你确认的代发草稿（开了代发、有草稿才有）；v79 补齐网页确认所需完整字段，并配合 settings.ops 里的 owner_send_act 支持在网页直接操作 */
  owner_send?: OwnerSendDraft[];
  /** v47 会话状态：管家（kind=butler）和负责人（kind=lead）的会话离压缩或新开还有多远；跑过一轮才有（covey app/web/web_session.py） */
  session?: SessionHealth;
  /** v59：用户在网页侧栏「置顶」了它（秒，什么时候置顶的；置顶区按它从早到晚排）。只有普通话题（kind=topic）有，没置顶不带 */
  pinned_at?: number;
  /** v60：title 是用户起的名字（网页改名、跟管家说“T12 改名 …”）；没有就是自动的标题（开头那句话或管家起的） */
  title_custom?: boolean;
  /** v102：话题自己的托管设置（inherit 是没单设、跟随专项或全局）。只有普通话题（kind=topic）有；旧 Covey 不推 */
  autonomy?: AutonomyOverrideMode;
  /** v102：话题现在按哪一档托管、由哪一层定的，不托管时写原因。只有普通话题有；旧 Covey 不推 */
  effective_autonomy?: EffectiveAutonomy;
  /** v61：群里 @ 机器人开的话题在哪个群（私聊的话题没有）。key 是群 id 的短哈希，分组、筛选用；原始群 id 只在 open_url 里 */
  chat?: TopicChat;
  /** v61：群里的话题谁开的（第一个任务记下的发送者；老话题没记就不带） */
  started_by?: TopicStarter;
  /** v61：网页对这个话题能做的操作（发件 kind）；没有这个键＝都能做（私聊的话题）。群里的话题现在只有 seen、topic_pin，
   * 不在里面的按钮不画，输入框换成一行“群里的话题现在在网页上只能看…”，Covey 收到照样回 failed。
   * v95：插件会话里开的直答话题（带 outside）只有 topic_fetch、seen、steps_fetch、artifact_fetch、stop：只能看和停。
   * v106：它们还多 say、answer、switch、recover、queue_edit、topic_pin、topic_rename、topic_autonomy、note_op、share_doc、revisit_cancel、
   * bg_stop、owner_send_act（回复留网页的轮次写的代发草稿只在网页上）、browser_op（网页签），同私聊的话题一样接着说；没有 topic_move
   * （不移进专项）和多人协作 */
  ops?: string[];
  /** v95：在别人私聊或群里用 /agent 开的直答话题（从聊天区那条消息下的状态取回的），见 TopicOutside */
  outside?: TopicOutside;
  /** 这个角色在网页上怎么表现（管家、负责人、普通话题都带；旧 Covey 不推），见 TopicCaps */
  caps?: TopicCaps;
  /** 正在用备用模型时有：备用池（普通话题、单独换过配置的负责人）和备用调度模型（管家、跟随设置的负责人）同一个形状 */
  failover?: TopicFailover;
  /** v62：它跑的 Harness 的名字，Covey 取 Harness 声明的 title（卡片上写的同一个）；旧 Covey 不推时网页按 harness 认（lib.ts harnessName） */
  harness_title?: string;
  /** v62：它的 Harness 在它下一轮的配置（模型、所在设备）下能做什么，HARNESS_ACTIONS 里的键，Covey 按门控表（core/gates.py actions）算；
   * 网页按它决定交互，不按 Harness 名字猜。没有这个键是旧 Covey：照旧不提示 */
  actions?: HarnessAction[];
  /** v72：排在当前运行任务后面、尚未开始的待执行消息（按入队顺序，最多前 20 条）；空闲或没有排队时不带 */
  queued_jobs?: QueuedJobView[];
  /** v72：实际排队总数超过 queued_jobs 展示上限时给出真实总条数，避免静默截断 */
  queued_total?: number;
  /** v82：话题精读笔记轻摘要（仅存在非空 note.md 或已关联飞书文档时写入） */
  note_meta?: NoteMeta;
  /** v110：这个话题能打开的插件面板（绑定在它上面且插件开着的），新的在前，最多 PANEL_REFS_MAX 个；没有就不带 */
  panel_refs?: PanelRefSummary[];
  /** 话题最近产出产物文件名轻汇总（最多 8 个），供本地秒搜与侧栏筛选覆盖产物线索 */
  search_artifacts?: string[];
  /** 话题最近提交短号轻汇总（最多 8 个，不受 delivery_state 3 天窗口限制），供本地秒搜覆盖提交号线索 */
  search_commits?: string[];
  /** 精简快照下的轻量仓库名列表（最多 8 个，仅仓库名，不含大对象详情），供侧栏与 ⌘K 秒搜仓库 */
  search_repos?: string[];
  /** v113：仅普通非代答话题下发，经过 3 天自动沉降计算后的有效在手态 */
  desk_state?: DeskState;
  /** v113：仅 desk_state === 'closed' 时下发，结案或自动沉降时间（epoch 秒） */
  desk_closed_at?: number | null;
  /** v113：仅 desk_state === 'closed' 时下发，手动结案（owner）或 3 天自动沉降（auto） */
  desk_closed_by?: DeskClosedBy;
  /** v113：仅手动标为未读且尚未读清时为 true（普通话题与负责人均可携带） */
  manual_unseen?: boolean;
  /** v113：仅普通话题下发，独立与普通分组恒为 owner_driven；带负责人专项子话题为 delegated 或 owner_driven */
  custody?: TopicCustody;
  /** v113：最近一次托管态切换时间（epoch 秒） */
  custody_at?: number | null;
  /** Bridge 读盘起始时刻分配的单调版本号（防旧数据覆写新数据） */
  ver?: number;
}

/** v72/v75：话题当前排在运行中任务后面的待执行消息（web_collect.py queued_jobs） */
export interface QueuedJobView {
  job_id: string;
  message_id: string;
  text: string;
  created_at: number;
  /** v75：排队正文超出同步上限被截断，前端只展示不可原地编辑以防静默丢字 */
  truncated?: true;
  /** v75：原排队消息附带的附件摘要（无本机路径），编辑正文时自动保留 */
  attachments?: string[];
  /** v75：原消息只有附件没有文字，编辑框初始为空并允许空正文保存 */
  body_empty?: true;
}

/** v62：门控表的功能（Covey core/gates.py FEATURES 的键，顺序同表；tests/test_overhaul_contract.py 对照两边）。网页现在读 steer：
 * 在做时它不在 actions 里，说的话排到下一轮，输入框明说（lib.ts steerQueues） */
export const HARNESS_ACTIONS = ['steer', 'questions', 'rewind', 'compact', 'fork', 'consult', 'butler', 'lead', 'read_only', 'handoff', 'subagents', 'ask_once', 'images', 'stop_commands', 'policy', 'quota', 'retry_rate_limited', 'retry_server_fault', 'retry_incomplete'] as const;
export type HarnessAction = (typeof HARNESS_ACTIONS)[number];

/** v61：话题所在的群。space：team 开放群、external 外部群（只服务用户）、personal 个人群；name 不知道时为空串（网页写“群聊”）；
 *  open_url 在飞书里打开这个群；left 是机器人已经不在群里 */
export interface TopicChat {
  key: string;
  space: 'team' | 'external' | 'personal';
  name: string;
  open_url?: string;
  left?: boolean;
}

/** v61：群里的话题谁开的：用户自己，或某位同事（name 不知道时为空串，网页写“群成员”） */
export interface TopicStarter {
  by: 'owner' | 'member';
  name?: string;
}

/** v59：置顶、取消置顶一个话题（发件 kind=topic_pin，要 topic_key、不带 project_key）。at 只在撤销取消置顶时带：放回原来的位置 */
/** v60：给话题改名（发件 kind=topic_rename，要 topic_key、不带 project_key）。title 空字符串＝恢复成自动的标题；最多 TOPIC_TITLE_MAX 个字 */
export interface TopicRenamePayload {
  title: string;
}
export const TOPIC_TITLE_MAX = 40;

export interface TopicPinPayload {
  pinned: boolean;
  at?: number;
}

/** v66：跨专项调整话题归属（发件 kind=topic_move，要 topic_key、不带 project_key）。project_key 为专项 id 表示归入/切入该专项，null 或空串表示移出成为独立话题 */
export interface TopicMovePayload {
  project_key: string | null;
}

/** v102：托管设置的取值：inherit 跟随上一层（话题跟随专项，专项跟随全局），manual 停托（问题卡都等你本人回），或单设一档 */
export const AUTONOMY_OVERRIDE_MODES = ['inherit', 'manual', 'light', 'standard', 'trust'] as const;
export type AutonomyOverrideMode = (typeof AUTONOMY_OVERRIDE_MODES)[number];

/** v102：话题单独的托管设置（发件 kind=topic_autonomy，要 topic_key、不带 project_key）。设成 trust 要带 confirm: true；
 *  管家、负责人、代答、已停用和直答话题不能单设 */
export interface TopicAutonomyPayload {
  mode: AutonomyOverrideMode;
  confirm?: boolean;
}

/** v102：专项单独的托管设置（发件 kind=project_autonomy，要 project_key、不带 topic_key）。管它里面没单设的话题；trust 要 confirm: true；
 *  写入不改专项的排序；已取消的专项不能设 */
export interface ProjectAutonomyPayload {
  mode: AutonomyOverrideMode;
  confirm?: boolean;
}

/** v102：一个话题（或专项里没单设的话题）的托管现状。level 空串是不托管，why 写原因；from 是哪一层定的：
 *  topic 本话题单设、project 专项单设、global 跟随全局、system 系统不托管（管家、负责人、代答、已停用、直答）。
 *  explicit 是本话题或专项自己设的档（时段只会把它往低调）；words 是现成的一句话（如“标准托管 · 跟随全局”） */
export interface EffectiveAutonomy {
  level: AutonomyLevel | '';
  from: 'topic' | 'project' | 'global' | 'system';
  explicit: boolean;
  why: string;
  project_id: string;
  words: string;
}

/** v102：config.autonomy_v2.overrides：单独设过托管的专项和话题。topics 新的在前、最多 200 条，topics_total 是总数；
 *  picked 是设了某一档的个数（「只托勾选」就托这些），exempt 是停托的个数 */
export interface AutonomyOverrides {
  projects: { id: string; name: string; mode: AutonomyOverrideMode; updated_at: number | null }[];
  topics: { id: string; mode: AutonomyOverrideMode; project_id: string; updated_at: number | null }[];
  topics_total: number;
  picked: number;
  exempt: number;
}

/** v66：给专项改名（发件 kind=project_rename，要 project_key、不带 topic_key）。title 不能为空，最多 PROJECT_TITLE_MAX 个字 */
export interface ProjectRenamePayload {
  title: string;
}

/** v66：专项负责人候选头像池（与 Covey core/avatars.py POOL 一致，由 test_overhaul_contract.py 对照） */
export const PROJECT_AVATARS = [
  'bot-cobalt', 'bot-coral', 'bot-emerald', 'bot-amber',
  'bot-violet', 'bot-saturn', 'bot-teal', 'bot-berry',
  'G-1', 'G-3', 'G-7', 'G-9',
  'sea-octopus', 'sea-puffer', 'sea-sponge',
  'meme-chill-guy', 'meme-this-is-fine', 'meme-stonks', 'meme-red-pepe',
  'meme-malou', 'meme-suanniao', 'meme-cheems', 'meme-cry-thumb',
  'meme-huh-cat', 'meme-panda-sweat', 'meme-subway-phone', 'meme-polite-cat',
  'meme-doge', 'meme-capybara', 'meme-sweat-bean', 'meme-huaji',
  'meme-nick-q', 'meme-harold', 'meme-smudge-cat', 'meme-bongo-cat',
  'meme-khaby', 'meme-marmot', 'meme-shushu', 'meme-wooden-fish',
  'meme-eat-melon', 'meme-salted-fish', 'meme-table-flip', 'meme-deal-with-it',
  'meme-loading-cat', 'meme-zundu-cat', 'meme-touch-fish', 'meme-zhenxiang',
  'meme-banana-cat', 'meme-happy-cat', 'meme-pop-cat', 'meme-side-eye-dog',
  'meme-bonk-shiba', 'meme-sad-hamster', 'meme-scream-chicken', 'meme-goose-knife',
  'meme-fire-chaos', 'meme-cool-frog', 'meme-coffee-iv', 'meme-ddl-rush',
  'meme-code-works', 'meme-cyber-incense', 'meme-clock-out', 'meme-meeting-daze',
  'meme-payday', 'meme-night-owl', 'meme-pass-pot', 'meme-move-bricks',
  'meme-galaxy-brain', 'meme-milk-tea', 'meme-panda-point', 'meme-smart-fox',
  'meme-hold-on', 'meme-red-flower', 'meme-clown', 'meme-empty-wallet',
  'meme-shock-cat', 'meme-zen-cat', 'meme-lucky-koi', 'meme-charge-duck',
] as const;
export type ProjectAvatarName = (typeof PROJECT_AVATARS)[number];

/** v66：更换专项负责人头像（发件 kind=project_avatar，要 project_key、不带 topic_key）。avatar 必须来自 PROJECT_AVATARS */
export interface ProjectAvatarPayload {
  avatar: ProjectAvatarName;
}
export const PROJECT_TITLE_MAX = 60;

/** v47：下一轮对会话做什么。what 是 compact（压缩）、rebuild（新开会话）或 none；when 是 now（正在压）、idle（空闲时后台压）、
 * before_turn（下一轮开头）、after_turn（这一轮还在做，结束时再定）或空串。code 见 docs/web.md「话题条目」里的会话状态 */
export interface SessionNext {
  code: string;
  what: 'compact' | 'rebuild' | 'none';
  when: 'now' | 'idle' | 'before_turn' | 'after_turn' | '';
  /** code=model：换前、换后的模型名 */
  before?: string;
  after?: string;
}

/** v71：上下文构成的一类估算分项（轮末由 worker 读原生会话记录归并到实测上下文总量） */
export type BreakdownKey = 'tools' | 'chat' | 'system' | 'rules' | 'thinking';

export interface SessionBreakdownItem {
  key: BreakdownKey;
  tokens: number;
  pct: number;
  /** true 表示按总上下文减去已知项的差值估算（如拿不到完整系统提示的后端） */
  residual?: boolean;
}

export interface SessionBreakdown {
  estimated: true;
  total: number;
  items: SessionBreakdownItem[];
}

/** v71：本会话已结束轮次的实测效率指标 */
export interface SessionMetrics {
  /** 上一结束轮缓存命中率（0–100，保留 1 位小数） */
  cache_hit?: number;
  /** 上一结束轮相较前一轮的上下文净变化（可正可负） */
  delta?: number;
  /** 当前会话连续轮次累计消耗 token（input + output） */
  session_total?: number;
  /** 上一结束轮带入的记忆条数 */
  memory_count?: number;
}

/** v47 / v71 会话状态。mode=compact（管家：上下文到 threshold 后压缩，0 是不压）、
 * window（普通话题与负责人：对齐模型窗口上限，交由各 CLI 原生压缩；负责人另带 idle_reset 提示 24h 空闲新开）、
 * rebuild（兼容旧版 Covey 推来的负责人快照：超 threshold 新开） */
export interface SessionHealth {
  mode: 'compact' | 'rebuild' | 'window';
  threshold: number;
  /** 这个会话跑了几轮、第一轮开始的时刻（秒） */
  turns: number;
  started_at: number | null;
  /** 为什么新开：tokens、idle、model、binding、prev_failed；空串是第一个会话或看不出来 */
  started_why: string;
  /** 这个会话压过几次（轮内、轮前、两轮之间），上一次在什么时候（秒） */
  compactions: number;
  compacted_at: number | null;
  /** 上一轮结束时的上下文（token）和结束时刻（秒）；在跑时 ended_at 为 null */
  tokens: number | null;
  ended_at: number | null;
  /** v71：上一结束轮记录的模型上下文窗口上限（token）；未报告时省略 */
  window?: number;
  /** 负责人：空闲这么多秒，下一轮就新开 */
  idle_reset?: number;
  next: SessionNext;
  /** v71：本会话实测效率指标 */
  metrics?: SessionMetrics;
  /** v71：最新结束轮的上下文构成估算 */
  breakdown?: SessionBreakdown;
}

export interface RunningNow {
  step_label: string;
  step_kind: string;
  /** 检查点里正在做的那一步（plan 里 state=doing 的标题），没有就空 */
  plan_doing?: string;
  plan_done: number;
  plan_total: number;
  started_at: number | null;
  /** 当前运行轮次任务号，供前端与 TurnView.job_id 对齐，防止跨轮串状态 */
  job_id?: string | null;
  /** 当前运行轮次收到首个模型输出的时刻（秒） */
  first_output?: number | null;
  /** 当前运行轮次最近一次真实活动时刻（秒） */
  last_activity_at?: number | null;
  /** 当前运行轮次是否已有真实执行步骤（即使此刻无 status=running 步骤） */
  has_steps?: boolean;
  /** 当前运行轮次是否已有模型输出（首包、步骤、进展、正文或用量） */
  has_output?: boolean;
}

export interface SnapshotResponse {
  synced_at: string | null;
  butler_key: string | null;
  projects: SnapshotProject[];
  topics: SnapshotTopic[];
  questions: QuestionView[];
  /** v34：Covey 算好的要你处理（settings 类条目 asks，和话题同一步推来）；旧 Covey 没有，网页自己数 */
  asks?: SettingsAsks;
  /** v112：侧栏偏好（settings 小键 sidebar）；旧 Covey、从没改过时没有，网页用本机存的 */
  sidebar?: SettingsSidebar;
  /** v38：下次取增量（?since=）用的游标：这次查询开始时数据库的时间往前留几秒。旧服务端没有 */
  cursor?: string;
  /** v38：带了 since 时为 true：topics 只有这个游标之后变过的，其余话题看 keys，要和上一份按 key 合并。没有就是整份，直接替换 */
  partial?: true;
  /** v38：partial 时现在所有话题的 key（按 updated_at 倒序，管家只留最新那个）：不在里面的话题已经没了，顺序也照它排 */
  keys?: string[];
  /** K1（T1082）：请求带 since 和 pinc=1 时为 true：projects 只有这个游标之后改过的专项（通常 0 到 1 个），其余专项按 project_keys
   *  保留上一份的（计数换成 project_counts 里的）。没带 pinc=1 的旧页面照旧拿整份专项 */
  projects_partial?: true;
  /** K1：projects_partial 时现在所有专项的 key（按 updated_at 倒序）：不在里面的专项已经没了，顺序也照它排 */
  project_keys?: string[];
  /** K1：projects_partial 时所有专项的话题计数（专项本身没改、只是话题状态变了也要刷新数字） */
  project_counts?: Record<string, ProjectCounts>;
  /** K1：projects_partial 时各专项在 topic_catalog 中的更早话题数（仅存在更早话题的专项入表；旧库无表时省略） */
  project_older_counts?: Record<string, number>;
  /** K1：请求带 compact=1 时为 true：专项的 memory、library 是空数组（没下发，不是真的空），进专项页从 /api/projects/:key 取 */
  compact?: true;
  /** K1：请求带 rev 参数（可以是空串）时才有：库里数据的版本（Covey 每推来真的改动就变）。下次带 ?rev=<它>，没变就回 SnapshotUnchanged */
  data_rev?: string;
  /** K7（T1082 二期）：请求带 pinc=1、khash 或 qhash 时才有（整份、增量都带）：现在所有话题 key 的集合哈希（16 位十六进制）。
   *  按 key 字典序算，和顺序无关：话题增删才变，几个在跑的话题 updated_at 交替变先后不变 */
  keys_hash?: string;
  /** K7：请求带 since 且 khash 和 keys_hash 一样时为 true，这时不发 keys（上一份的 key 集合照用；变过的话题照常在 topics 里，
   *  按它们的 updated_at 重新排）。topics 里有上一份没有的 key 时，页面应当不带 khash 再取一次 */
  keys_unchanged?: true;
  /** K7：同 keys_hash 的时机：开着的问题按 key 排、连同 rev 和改动时刻的集合哈希（16 位十六进制），问题开关、内容改了都变 */
  questions_hash?: string;
  /** K7：请求带 since 且 qhash 和 questions_hash 一样时为 true，这时不发 questions（上一份的照用） */
  questions_unchanged?: true;
  /** v76：增量快照携带的删除墓碑（since 之后删除的话题、专项、问题），供前端按版本删除本地记录 */
  deleted?: SyncTombstone[];
  /** v83：跨端分房已读水位映射（room_key -> {key, at}） */
  room_reads?: Record<string, RoomReadMark>;
  /** v83：按 room_read_state 实时计算并扣除原房已读的分房未读数（单房上限 100） */
  room_unread?: Record<string, number>;
}

/** K1：专项卡上的话题计数（SnapshotProject.counts 同一形状） */
export interface ProjectCounts {
  topics: number;
  waiting: number;
  running: number;
}

/** K1：请求带的 rev 和库里一样时，GET /api/snapshot 只回这几个字段：数据没变，上一份（和它的 cursor）照用；synced_at 照常刷新 */
export interface SnapshotUnchanged {
  unchanged: true;
  data_rev: string;
  synced_at: string | null;
}
/** K7（T1082 二期）：服务端真正发出来的快照：questions_unchanged 时没有 questions（keys 本来就是可选的）。
 *  页面并进上一份以后才是完整的 SnapshotResponse */
export type SnapshotWire = Omit<SnapshotResponse, 'questions'> & { questions?: QuestionView[] };
export type SnapshotReply = SnapshotWire | SnapshotUnchanged;
export const isSnapshotUnchanged = (r: SnapshotReply | null | undefined): r is SnapshotUnchanged =>
  !!r && (r as SnapshotUnchanged).unchanged === true;

/** K2、K3（T1082）：轮次和大厅一次最多取多少（limit 的上限） */
export const TURNS_LIMIT_MAX = 200;
export const ROOM_LIMIT_MAX = 200;

export interface TurnsResponse {
  topic: SnapshotTopic & { workspace: string; project_title: string | null };
  turns: TurnView[];
  question: QuestionView | null;
  outbox: OutboxView[];
  /** v31：这个话题当汇总方或协助方的协作（没有就不带）。增量取时只带还开着的和两小时内动过的，页面按 key 合并 */
  collabs?: CollabView[];
  /** v31：话题自己的记忆（Covey 推在话题条目的 memory 里；没有就不带） */
  memory?: MemoryItem[];
  /** 下次增量取数带回来的 since：这之后改过的轮次也一起回来（排在在跑那一轮前面、后来补上图的那一行）。旧服务端不带。
   *  K2：带 before 翻更早的轮次时不带（翻页不推进增量的游标） */
  cursor?: string;
  /** K2（T1082）：不带 after 取最近一段（或带 before 往前翻）时才有：比这次最早那一轮还早的轮次还有没有 */
  has_more?: boolean;
  /** 话题现在的 last_seq（Covey 推过才有）：服务端已删掉 seq 比它大的轮次，页面按它剪掉缓存里的这些行。旧服务端没有，页面照旧 */
  last_seq?: number;
  /** v76：增量轮次携带的删除墓碑（since 之后被删的轮次或问题），供前端清理本地记录 */
  deleted?: SyncTombstone[];
}

/** 大厅：管家、各负责人的对话和发到私聊的话题结论排在一条时间线上（按 room_at 排）；cursor 是增量取数的起点 */
export interface RoomResponse {
  butler_key: string | null;
  turns: TurnView[];
  /** 大厅发出的话（管家、负责人和引用转给话题的），最近的在前 */
  outbox: OutboxView[];
  cursor: string | null;
  /** v31：最近的协作（按 cursor 增量，同 turns），页面按 key 合并 */
  collabs?: CollabView[];
  /** K3（T1082）：带 limit 或 before 时才有：时间线上比这一段最早那条还早的还有没有（再带 before=<这一段最早的时刻> 往前翻） */
  has_more?: boolean;
  /** v76：大厅增量携带的轮次删除墓碑，供前端清理已删除的轮次 */
  deleted?: SyncTombstone[];
  /** 未过滤真实最大序号（专项模式为负责人最大 seq，大厅模式为管家最大 seq），供前端按水位裁剪陈旧轮次 */
  last_seq?: number;
  /** 大厅各关键话题未过滤最大序号表（topic_key -> max_seq），用于过滤事件推进后清退陈旧运行行 */
  last_seqs?: Record<string, number>;
  /** 翻页时的常规轮次时间下界（秒） */
  floor?: number;
  /** 增量（after）才有：变过的轮次比一次能回的多，较早的那些没带回来；页面另取最近一页补上，接不上就整份换 */
  truncated?: boolean;
  /** v83：当前房间服务端已读水位基准，便于独立刷新直接渲染未读分界线 */
  room_read?: RoomReadMark | null;
}

export interface SearchHit {
  topic_key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  /** 标题命中时为 null */
  seq: number | null;
  role: string | null;
  /** v7：用户那一轮是谁说的 */
  by?: string | null;
  snippet: string;
  at: number;
}

/* ---- v68：按会话聚合的搜索（GET /api/search?v=2）。不带 v=2 的旧页面照旧拿 SearchHit[] ---- */

/** 话题这一级哪里中了：号、标题、要点、专项名、群名、仓库、提交号、交付状态、产物 */
export type SearchField = 'number' | 'title' | 'gist' | 'project' | 'chat' | 'repo' | 'commit' | 'delivery' | 'artifact';
/** 一个会话里命中的一轮：最新的几轮，snippet 是命中处前后一段 */
export interface SearchTurnHit {
  seq: number;
  role: string;
  by: string | null;
  snippet: string;
  at: number;
}
/** 一个会话（话题、负责人、管家）一组：count 是这个会话里命中的轮数，hits 是最新的至多 SEARCH_TURNS_SHOWN 轮。
 *  chat 是这个会话的群聊键（私聊为空串），⌘K 限定管家时据它排除群聊，不用等近期快照；旧网页服务端没有这个字段 */
export interface SearchGroup {
  topic_key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  fields: SearchField[];
  count: number;
  hits: SearchTurnHit[];
  at: number;
  chat?: string;
  tone?: string;
  repos?: string[];
  commits?: string[];
  artifacts?: string[];
  delivery_label?: string;
}
/** 专项名或目标命中 */
export interface SearchProjectHit {
  key: string;
  title: string;
  goal: string;
  status: string;
  fields: Array<'title' | 'goal'>;
  at: number;
}
/** 网页上没有对话了的老话题里命中的（v103 起查话题索引里不在 topics 表的，旧 Covey 是历史话题目录）：打开时发 topic_fetch 取回。
 *  chat、project_key 是话题索引那一行的群聊键（私聊为空串）和专项键（没归专项是 null），⌘K 按范围筛用；
 *  旧网页服务端和退回读历史话题目录时没有这两个字段 */
export interface SearchArchiveHit {
  key: string;
  number: number | null;
  title: string;
  project: string;
  essence: string;
  at: number;
  chat?: string;
  project_key?: string | null;
}
export interface SearchResult {
  /** 认下的词（小写），页面拿它高亮 */
  terms: string[];
  groups: SearchGroup[];
  projects: SearchProjectHit[];
  archived: SearchArchiveHit[];
  /** 会话多于当前页上限、可继续翻页 */
  more: boolean;
  /** 符合条件的总会话数（分页用） */
  total_groups?: number;
  offset?: number;
  limit?: number;
  next_offset?: number | null;
  /** 单字高频查询触及轮次扫描上限（如 8,000 条）时为 true，前端给出缩小范围的温和提示 */
  truncated?: boolean;
}
export const SEARCH_GROUPS_MOST = 40;
export const SEARCH_TURNS_SHOWN = 3;
export const SEARCH_PROJECTS_MOST = 12;
export const SEARCH_ARCHIVE_MOST = 20;

/** v103：话题索引（同步类型 catalog，topic_catalog 表）：私聊和展示中的群里每个跑过任务的话题一行，近期和更早的都有，不含管家、咨询通道、
 *  代答和专项负责人。project_key 没归专项是 null；essence 是要点，最多 120 字（超了以“…”结尾）；at 是最后一个任务的时间（秒）；
 *  chat 是群话题的群 key（同快照里群的 key），私聊为空串 */
export interface TopicCatalogRow {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  essence: string;
  at: number;
  chat: string;
}
/** GET /api/catalog（v103）：话题索引按最后活动新的在前分页。next 是下一页的游标（原样放进 before），没有下一页是 null；
 *  total 只有第一页（不带 before）给：一共几行（带 project 时是这个专项的；带 older=1 时只数不在近期话题里的更早行）；
 *  catalog_total 也只有第一页给：不分近期更早一共几行（老服务端没有这个字段：页面据此知道 older=1 没被认，total 不是更早数）；
 *  带 number=N 是按号直查：rows 是这个号的行，next 为 null、total 是行数，不给 catalog_total。
 *  ready 为假是网页库里还没有 topic_catalog 表（妙搭还没跑这次的迁移），这时 rows 为空、total 为 null */
export interface TopicCatalogPage {
  rows: TopicCatalogRow[];
  next: string | null;
  total: number | null;
  catalog_total?: number | null;
  ready: boolean;
}
export const CATALOG_PAGE_DEFAULT = 50;
export const CATALOG_PAGE_MOST = 200;

/** v68：历史话题目录（settings 条目 topic_archive）：Covey 不再推的老话题，一行一个，新的在前；cut 是超出上限没放进来的个数。
 *  v103 起 Covey 只推给没到 v103 的网页（弃用预告见 docs/compat.md）；搜索先查话题索引，索引表空或没建时才读它 */
export interface TopicArchiveRow {
  key: string;
  number: number | null;
  title: string;
  project: string;
  essence: string;
  at: number;
}
export interface TopicArchive {
  topics: TopicArchiveRow[];
  cut: number;
}

/** v98：编号总账（settings 条目 topic_ledger）：从 T1 到最新号，每个号落进且只落进一行，各行加起来等于 latest。只带个数，不带话题列表。
 *  board 看板上，archive 历史话题目录里，lead 专项负责人，empty 没跑过任务的空话题，outside 别的渠道（不在看板上的群、代答、直答话题，
 *  按 outside 分），unlisted 全部记录都已归档、看板和历史目录都没列的，missing 号发出去了但没有话题（建话题中途被打断留下的空号）。
 *  old_on_board 是看板上编号以前的老话题：没有号，不在各行里 */
export const LEDGER_ROWS = ['board', 'archive', 'lead', 'empty', 'outside', 'unlisted', 'missing'] as const;
export type LedgerRow = typeof LEDGER_ROWS[number];
export const LEDGER_OUTSIDE = ['group', 'proxy', 'answer_only'] as const;
export interface TopicLedger {
  latest: number;
  rows: Record<LedgerRow, number>;
  outside: Partial<Record<typeof LEDGER_OUTSIDE[number], number>>;
  old_on_board: number;
}
/** GET /api/ledger（v98）：Covey 还没推过、或形状不对是 null */
export type TopicLedgerResponse = TopicLedger | null;

/* ---- v3：统计与报告 ---- */
export interface StatsResponse {
  /** 看板右栏「最近交付」（T973）：近 24 小时做完过的普通话题。T1165 起统计只回这一项：以前的近 24 小时 token、工作时长、等你、
   * 动态和本周用量页面早就不画了，服务端不再算 */
  deliveries: Deliveries;
}
/** 一个话题近 24 小时最近做完的一轮：head 是正文开头（≤400 字，页面取第一句），commit 是交付写的第一个提交，
 *  deployed 优先按话题 delivery_state.layer === 'live'（代码交付）判定、缺失时回退交付里写的 deployed */
export interface DeliveryItem {
  topic_key: string;
  number: number | null;
  title: string;
  at: number;
  head: string;
  artifacts: number;
  commit: string;
  deployed: boolean;
  /** 话题最新交付状态（Covey 推了才有；用于右栏展示当前阶段与顺带上线翻绿） */
  delivery_state?: DeliveryState;
}
/** items 是最近的几个（新的在前）；topics、live 按近 24 小时全部算 */
export interface Deliveries {
  items: DeliveryItem[];
  topics: number;
  live: number;
}
/** v26：用量按天，和飞书「用量」卡同一个算法（按任务开始的那天算，含子任务；token 含缓存命中），按 Covey 那台机器的本地自然日切开 */
export interface UsageFigures {
  tasks: number;
  /** 这些任务里的话题数（去重） */
  topics: number;
  tokens: number;
  input: number;
  /** 缓存命中，算在 input 里 */
  cache: number;
  output: number;
  /** 没有 token 记录的任务（如还没收到回复就停了），算进 tasks，不在 token 里 */
  untracked: number;
}
export interface UsageDay extends UsageFigures {
  /** 2026-11-21 */
  date: string;
}
export interface UsageHarness {
  title: string;
  tasks: number;
  tokens: number;
  input: number;
  cache: number;
  untracked: number;
}
/** 一段时间（最近 days 天，含今天）的合计：话题数不是每天相加，所以由 Covey 单算 */
export interface UsageSpan extends UsageFigures {
  days: number;
  since: string;
  harnesses: UsageHarness[];
}
export interface UsageResponse {
  /** Covey 算这份数的时刻（秒） */
  at: number | null;
  /** 最近 90 天，旧的在前，最后一天是今天（还没过完）；没任务的天也在 */
  days: UsageDay[];
  /** 7、30、90 天各自的合计 */
  spans: UsageSpan[];
  /** 最早一条任务记录的日期，落在这些天里才有；那之前还没有记录，不画成 0 */
  first: string | null;
}
/** v51 用量明细里的一个话题：key 是话题的 key（打开话题页）；label 是 T 号（没有是空串）；kind：topic 普通话题、butler 管家、
 * lead 专项负责人、proxy 代答；project 是它所在（或负责）的专项 id，不在专项里是空串 */
export interface UsageTopicRef {
  key: string;
  label: string;
  title: string;
  kind: 'topic' | 'butler' | 'lead' | 'proxy';
  project: string;
}
/** v51 用量明细里的一种 Harness · 模型：name 是各页的模型名（Opus 5.5），空串是这个 Harness 自己的默认模型 */
export interface UsageModelRef {
  harness: string;
  harness_title: string;
  name: string;
}
export interface UsageProjectRef {
  id: string;
  title: string;
}
/** 一天里的一个话题：[topics 的下标, 任务数, token] */
export type UsageTopicCell = [number, number, number];
/** 一天里的一种 Harness · 模型：[models 的下标, 任务数, token, 输入, 缓存命中] */
export type UsageModelCell = [number, number, number, number, number];
export interface UsageDetailDay extends UsageDay {
  t: UsageTopicCell[];
  m: UsageModelCell[];
}
/** GET /api/usage/detail（v51，sync_state name='usage_detail'）：用量页按天的数，每天带按话题、按模型的拆分；任意几天由网页自己加 */
export interface UsageDetailResponse {
  at: number | null;
  /** 最近 90 天，旧的在前，最后一天是今天 */
  days: UsageDetailDay[];
  first: string | null;
  topics: UsageTopicRef[];
  models: UsageModelRef[];
  projects: UsageProjectRef[];
}
/** v99：用量战报（sync_state name='usage_report'，GET /api/usage/report）。Covey 每 15 分钟把六期算好推上来，网页切周期不用再要；
 * 快照在源头只留白名单字段（时长、次数、比例、Token 数、引擎和模型系列名），没有话题标题、专项名、路径、人名和链接。
 * 配色和文案的共享库在 covey/assets/usage_report/（palettes.json、copy.json），海报版式是同目录的 poster.js（CoveyPoster.draw(canvas, snap, edition)），
 * 选色选词的算法以 core/report_style.py 的 pick 为准。字段见 docs/web.md 的 usage_report 条目。 */
export const USAGE_REPORT_PERIODS = ['today', 'yesterday', 'week', 'last_week', '7d', '30d'] as const;
export type UsageReportPeriod = (typeof USAGE_REPORT_PERIODS)[number];
/** 一天：hours 是这天各任务运行时长相加（小时），night 是其中零点到七点的，peak 是这天同一刻最多几个任务 */
export interface UsageReportDay {
  date: string;
  hours: number;
  tasks: number;
  done: number;
  peak: number;
  night: number;
  weekend: boolean;
}
/** 引擎或模型系列的占比（按 Token），已按名字清洗过，小于 0.2% 的并进“其他” */
export interface UsageReportShare {
  name: string;
  share: number;
}
export interface UsageReportSnap {
  v: number;
  period: UsageReportPeriod;
  /** 第一天和最后一天，本地日期 YYYY-MM-DD */
  since: string;
  until: string;
  /** 这一期还没过完（今天、本周、近 N 天）；cutoff 是截至的 HH:MM，过完了是 24:00 */
  partial: boolean;
  cutoff: string;
  generated_at: number;
  tz: string;
  days: UsageReportDay[];
  /** 24 个钟点、96 个 15 分钟各自的运行小时数（每天同一时段相加） */
  hourly: number[];
  quarter: number[];
  /** 累计运行小时（重叠的相加）；busy_hours 是至少一个任务在跑的钟上时长，parallel_hours 是两个以上叠着跑的 */
  hours: number;
  busy_hours: number;
  parallel_hours: number;
  /** 同一刻最多几个任务（扫描线精确算），peak_at 是第一次到这个数的时刻 */
  peak: number;
  peak_at: string | null;
  night_hours: number;
  night_days: number;
  /** 零点到七点用户自己发起的轮数 */
  night_owner_turns: number;
  /** success = done / settled，settled 不含用户主动停的 */
  tasks: { created: number; done: number; stopped: number; cancelled: number; open: number; settled: number; success: number | null };
  tool_steps: number;
  questions: number;
  /** 省心放手比：平均几轮问一次（created / questions），没问过是 null */
  autonomy: number | null;
  /** total = input + output（input 含缓存命中 cache）；speed 是 Token/秒；untracked 是没记 Token 的轮数 */
  tokens: { total: number; input: number; cache: number; output: number; cache_ratio: number | null; speed: number | null; untracked: number };
  engines: UsageReportShare[];
  models: UsageReportShare[];
  active_days: number;
  active_hours: number;
  /** 截到最后一天连续有运行的天数（今天还没跑时从昨天往前数） */
  streak: number;
  streak_from: string | null;
  /** 文案条件用的数（缺的是 null）和填空用的字（已排好版） */
  facts: Record<string, number | null>;
  words: Record<string, string>;
}
/** 挑中的样式：同一天同一期不变，相邻几期不撞色盘组和文案口吻 */
export interface UsageReportPick {
  date: string;
  period: string;
  palette: string;
  copy: string;
  group: string;
  voice: string;
}
export interface UsageReportPalette {
  id: string;
  group: string;
  name: string;
  mode: 'light' | 'dark';
  paper: string;
  tint: string;
  ink: string;
  muted: string;
  accent: string;
  rule: string;
}
/** 成稿：文案已按这一期的数填好 */
export interface UsageReportEdition {
  palette: UsageReportPalette;
  copy: string;
  voice: string;
  metric: string;
  title: string;
  number: string;
  unit: string;
  subtitle: string;
  note: string;
  badge: { name: string; why: string } | null;
}
/** 一期；还没有可统计工时（或一句文案都对不上）时 pick、edition 是 null */
export interface UsageReportPeriodData {
  snap: UsageReportSnap;
  pick: UsageReportPick | null;
  edition: UsageReportEdition | null;
}
/** v2.3：latest.json.views 的六份。网页 v2 工坊目前只读前三份（web/client/src/cv/usageReportV2.ts），多出来的键它不看 */
export const USAGE_REPORT_VIEW_KEYS = ['daily', 'daily_live', 'weekly_7d', 'rolling_30d', 'rolling_90d', 'all'] as const;
export type UsageReportViewKey = (typeof USAGE_REPORT_VIEW_KEYS)[number];
/** 后来才开始记的一组数在这一期里的覆盖率：九成以上 full 照用；五成到九成又找得到 since（从哪天起往后有数）的 aux，只当辅证、
 *  要标“自某日起”；别的 off，这组数已进 hidden */
export interface UsageReportCoverage {
  share: number | null;
  /** aux 也可能是 null：主战场（battlefield）看的是工时里认得出仓库或专项的占多少，不分日子。只在非空时写“自某日起” */
  since: string | null;
  level: 'full' | 'aux' | 'off';
}
/** 一条看点（covey/core/report_stories.py）：family 相同的一张图只讲一次；shape 是画法（big 一个大数、pair 两个数对照、
 *  span 一段时间、rank 排行、grid 格子、record 和纪录比）；role 是能当主角（main）还是只当辅证（aux，since 可能是 null，同 UsageReportCoverage）。
 *  text 是实数版，anon 是隐藏姓名时的版本（仓库名、专项名换成代号）；sub 可以是空串 */
export interface UsageReportStory {
  key: string;
  family: string;
  shape: 'big' | 'pair' | 'span' | 'rank' | 'grid' | 'record';
  role: 'main' | 'aux';
  score: number;
  since: string | null;
  values: Record<string, unknown>;
  text: { title: string; sub: string };
  anon: { title: string; sub: string };
}
/** 称号：依据数过了门槛才给，一期最多两个、家族不重复；text / anon 是印在称号下面的那句依据 */
export interface UsageReportTitle {
  key: string;
  name: string;
  family: string;
  ratio: number;
  text: string;
  anon: string;
}
/** v2.3 加在每份视图上的字段（都可选：v2.2 及更早的 Covey 不推）。其余字段见 web/client/src/cv/usageReportV2.ts */
export interface UsageReportView {
  period: 'daily' | 'weekly_7d' | 'rolling_30d' | 'rolling_90d' | 'all';
  label: string;
  since: string;
  until: string;
  /** 名义天数（日报 1、近 7/30/90 天，全部是 null）和实际算了几天（刚用不满时少于名义天数） */
  span_days?: number | null;
  actual_days?: number;
  /** 最早有记录的那天 */
  first_date?: string | null;
  coverage?: Record<string, UsageReportCoverage>;
  /** 排好序的看点，主角在前；story 是这一张抽中的主角（没有可讲的是 null） */
  stories?: UsageReportStory[];
  story?: string | null;
  titles?: UsageReportTitle[];
  [field: string]: unknown;
}
export interface UsageReportResponse {
  v: number;
  generated_at: number;
  periods: Record<UsageReportPeriod, UsageReportPeriodData>;
  /** v2 的各份视图（v2.3 起六份）；只推 v1 periods 的老 Covey 没有这个键 */
  views?: Partial<Record<UsageReportViewKey, UsageReportView>>;
}
/** v104：一键发到飞书的战报图上限（Covey 的 app/web/web_report_dm.py PNG_BYTES 同值），是普通附件上限 UPLOAD_MAX_BYTES 的一半 */
export const USAGE_REPORT_PNG_MAX_BYTES = 10 * 1024 * 1024;
/** v104：发件 kind=usage_report_dm（不带 topic_key、project_key）：页面把画好的战报图先经 /api/uploads 传完，
 *  files 里恰好一张 image/png、不超过 USAGE_REPORT_PNG_MAX_BYTES。Covey 核过文件头是 PNG，只发到用户和机器人的飞书私聊（不发群、不走代发），
 *  发完删掉本机的临时文件；没接飞书、还不知道私聊、飞书没回消息编号都回 failed 并写原因 */
export interface UsageReportDmPayload {
  files: [SayFile];
}
export interface ReportTurn {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  harness: string;
  seq: number;
  role: string;
  status: string;
  started_at: number | null;
  ended_at: number | null;
  seconds: number;
  usage: TokenUsage | null;
  artifacts: number;
  /** 第一个产物的名字（有产物才有） */
  artifact?: string | null;
  /** Covey 第一次估出来的这一轮总用时（秒）：开始到估的那一刻 + 当时估的剩余；没估过为 null */
  estimate_seconds?: number | null;
  /** 估过用时的轮次：回答的开头（最多 160 字），报告页取第一句说这一轮做了什么 */
  head?: string | null;
}
export interface ReportQuestion {
  topic_key: string;
  number: number | null;
  asked_at: number | null;
  answered_at: number | null;
  /** open 还在等你；held 在负责人手上；answered、cancelled 已经不等了 */
  state: string;
  /** 不再等的时刻（Covey 数据约定 v7）；还在等、或旧推送不知道时为 null */
  closed_at: number | null;
  /** 怎么不等的：owner、feedback、skipped、lead、superseded、stale、switched、rewound、lead_stop、web_stop、butler_stop、project_done、project_cancelled、project_merged、lead_closed、cancelled；还在等为空 */
  closed_by: string;
}
export interface ReportResponse {
  project_key: string;
  turns: ReportTurn[];
  questions: ReportQuestion[];
}

/* ---- openapi（Covey 一侧） ---- */
export interface SyncItem {
  type: SyncType;
  key: string;
  rev?: string;
  /** v76：Bridge 读盘起始时刻生成的单调整数版本号（毫秒时间戳 + 进程内序号）；旧版不带或为 0 */
  ver?: number;
  data: Record<string, unknown>;
}
export interface SyncDeleted {
  type: SyncType;
  key: string;
  /** v76：删除判定对应的单调版本；服务端仅删除库中版本不高于它的行 */
  ver?: number;
}
/** v76：服务端落盘并在增量快照/轮次中回传给浏览器的删除墓碑 */
export interface SyncTombstone {
  type: SyncType;
  key: string;
  ver?: number;
  topic_key?: string | null;
}
/** K5：一条同步条目的类型和 key（不带内容） */
export type SyncRef = SyncDeleted;
/** v19：Covey 传一张图的一份（POST /openapi/sync/image）；data 是 base64，解出来不超过 760 KB（v44：不超过服务端 limits.image_bytes）；
 *  同一路径亦兼容批量缩略图请求体（ImageBatchUploadRequest），让已有妙搭应用免重签密钥即生效 */
export interface ImageUploadRequest {
  id: string;
  v: 'thumb' | 'full';
  mime: string;
  w?: number;
  h?: number;
  /** 秒：消息之后 90 天，过了就删 */
  expires_at: number;
  data: string;
}
/** 批量上传缩略图（POST /openapi/sync/image 与 /openapi/sync/images/batch，单次最多 20 张、总原始字节不超过 1 MiB） */
export interface ImageBatchUploadRequest {
  items: ImageUploadRequest[];
}
export interface ImageBatchUploadResponse {
  ok: true;
  uploaded: string[];
  rejected?: Array<{ id: string; reason: string }>;
}
export type ImageOrBatchUploadRequest = ImageUploadRequest | ImageBatchUploadRequest;
export type ImageOrBatchUploadResponse = { ok: true } | ImageBatchUploadResponse;
/** v19：POST /openapi/sync/images/have，哪些图已有（v='thumb' 时仅检查缩略图，默认两份都有） */
export interface ImageHaveRequest {
  ids: string[];
  v?: 'thumb' | 'both';
  /** v91：已有的这些把过期时间延到它（秒，取两者较晚的）；不带的和以前一样只查 */
  expires_at?: number;
}
export interface ImageHaveResponse {
  have: string[];
  /** v91：请求带了 expires_at、服务端已经把 have 里的这些延到了它；旧服务端没有这个键 */
  extended?: true;
  /** v44：同 SyncUpsertResponse.limits；Covey 传图之前先问 have，所以从这里就知道一张图能多大 */
  limits?: SyncLimits;
}

export interface SyncUpsertRequest {
  items?: SyncItem[];
  deleted?: SyncDeleted[];
}
export interface SyncUpsertResponse {
  ok: boolean;
  upserted: number;
  skipped: number;
  deleted: number;
  /** v44：这个服务端此刻的收发上限和内存读数。旧服务端没有，Covey 照 1 MB 一批、700 KB 一张图的老办法 */
  limits?: SyncLimits;
  /** 这个网页实现到的数据约定版本（CONTRACT_VERSION，T1165）；旧服务端没有 */
  contract?: number;
  /** v92：这个服务带的网页是用哪个核心提交构建的（index.html 里的 covey-web-rev，部署脚本写的）；不知道是空串，旧服务端没有这个键 */
  web_rev?: string;
  /** v92：这一版网页的构建时刻（毫秒，index.html 里的 covey-web-build）；读不到是 0 */
  web_build?: number;
  /** v92：最近 3 分钟还来取快照、比这一版旧的构建有几个（没刷新的旧标签页按版本数，不是标签页数） */
  stale_tabs?: number;
  /** v103：这批带了话题索引条目或删除、但库里还没有 topic_catalog 表（妙搭还没跑迁移），这些都跳过了没写；Covey 先别当它们推到了 */
  catalog_missing?: boolean;
  /** v110：这批带了 panel_event 条目或删除、但库里还没有 panel_events / panel_bundles 表（妙搭还没跑迁移），这些都跳过了没写 */
  panel_events_missing?: boolean;
}
/** v44：服务端的上限（upsert、images/have 的响应里带）。Covey 照它放大一批和一张图；数都按字节 */
export interface SyncLimits {
  /** 请求体上限：BODY_SIZE_LIMIT，没设是代码默认 8mb（妙搭 FaaS 的硬顶是 12 MB） */
  body_bytes: number;
  /** 一份图片（/sync/image 的 data 解出来）最多多少字节 */
  image_bytes: number;
  /** 图片和附件这会儿存在哪：file 是妙搭文件存储，db 是本应用库（旧办法；文件存储用不了时退回它） */
  store: 'file' | 'db';
  /** 内存（MB）：V8 堆上限（看 NODE_OPTIONS 的 --max-old-space-size 生效没有）、此刻常驻、容器上限；读不到是 0 */
  heap_limit_mb: number;
  rss_mb: number;
  mem_limit_mb: number;
}
export interface InboxItem {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}
export interface InboxResponse {
  items: InboxItem[];
  /** 请求带了 wait 时才有：真实执行了挂起等待（或立即命中待取项）为 true，内存高压或挂起槽满早退时为 false 以通知 Bridge 退避 */
  waited?: boolean;
  /** K6（T1082）：请求带了 skip 时才有：这个服务端认 skip（这次跳过了几条取了几条不论）。旧服务端不认 skip、也没有这个键，
   *  Covey 看到在途的 seq 又回来了就照旧短退避 */
  skipping?: true;
  /** 这个网页实现到的数据约定版本（CONTRACT_VERSION，T1165）；旧服务端没有 */
  contract?: number;
  /** 发件表现在最大的 seq（空表是 0）。Covey 的 after 比它大时（库重建过、恢复过旧备份）从头取；旧服务端没有，Covey 照旧 */
  max_seq?: number;
  /** v92：同 SyncUpsertResponse 的 web_rev、web_build、stale_tabs */
  web_rev?: string;
  web_build?: number;
  stale_tabs?: number;
}
/** K6：GET /openapi/sync/inbox?skip=<seq,seq,…> 最多带几个 seq（多了的不认） */
export const INBOX_SKIP_MAX = 64;
export interface AckResult {
  seq?: number;
  op_id: string;
  state: 'done' | 'failed';
  message?: string;
  /** v91：这条发件的 kind（Covey 填）。说了不是 artifact_fetch 的，服务端不再为核对产物内容多查一次库；旧 Covey 不带，照旧查 */
  kind?: string;
  /** v70：只读按需拉取操作（如 steps_fetch）一次性返回给 GET /api/outbox/:opId 的结构化结果 */
  data?: StepsFetchResult | Record<string, unknown>;
}
export interface SyncAckRequest {
  results: AckResult[];
  /** K5（T1082）：这次操作直接改到的几条（答过的问题、改过的话题、新的一轮、设置分片…），和 upsert 的条目同一形状。
   *  服务端先把它们写进库，再记回执、叫醒挂着等回执的页面，页面拿到 done 时数据已经在库里。最多 ACK_ITEMS_MAX 条、
   *  合计 ACK_ITEMS_MAX_BYTES 字节；超了或形状不对时条目一条不写（回执照记），响应的 items_error 写原因，Covey 照旧推送兜底。
   *  旧服务端不认，Covey 照旧靠下一次推送 */
  items?: SyncItem[];
}
export interface SyncAckResponse {
  ok: boolean;
  updated: number;
  /** K5：请求带了 items 时才有：写进库的条数（rev 没变跳过的不算） */
  items_upserted?: number;
  /** K5：items 没写的原因（超了上限、形状不对、写库出错）；写了就没有这个键 */
  items_error?: string;
}
/** K5：一次回执最多随带几条、合计多少字节（JSON 序列化后的） */
export const ACK_ITEMS_MAX = 10;
export const ACK_ITEMS_MAX_BYTES = 256 * 1024;
/** v70：单条回执 data 的字节上限（JSON 序列化后，承接千步级按需拉取同时守住网关体量） */
export const ACK_DATA_MAX_BYTES = 2 * 1024 * 1024;

/* ---- v7：设置页（Covey 推一条 type=settings, key=settings；页面用 outbox kind=settings 改） ---- */
export type SettingsTone = 'green' | 'orange' | 'red' | 'neutral' | 'blue';
export interface SettingsTab {
  key: string;
  label: string;
}
export interface SettingsOption {
  value: string;
  text: string;
}
export interface SettingsRow {
  key: string;
  kind: string;
  label: string;
  current: string;
  text: string;
  options: SettingsOption[];
  editable: boolean;
  /** T970：改了以后什么时候生效（“管家下一轮起生效”）；旧 Covey 不推，页面就不写 */
  when?: string;
  /** 存着的模型已经跑不了（供应商下线，或它的网关没装、没配、已停用）时的说明，行里的 text 也已标“（已失效：原因）”；能用时不推 */
  notice?: string;
}
export interface SettingsError {
  error: string;
}
export interface SettingsTopicPage {
  summary: string;
  note: string;
  rows: SettingsRow[];
  start_note: string;
  trusted: { key: string; text: string }[] | null;
  more: SettingsRow[];
  more_note: string;
  locked: string;
}
export interface SettingsMainPage {
  summary: string;
  on: boolean;
  harness?: string;
  rows: SettingsRow[];
  more?: SettingsRow[];
  note?: string;
  locked?: string;
}
/** 配置（v22，T619）：飞书设置卡的「配置」一页，分段：新话题、管家（部署允许管家时）、专项负责人（v36，开了 COVEY_PROJECTS 时）、
 * 辅助模型、更多。网页上各段都展开 */
export interface SettingsConfigSection {
  title: string;
  rows: SettingsRow[];
  note?: string;
}
export interface SettingsConfigTopic extends SettingsConfigSection {
  /** 直接开工下线后新版 Covey 不再推（start 行、trusted、start_note）；旧数据有就照旧显示 */
  start_note?: string;
  trusted?: { key: string; text: string }[] | null;
}
/** 本机已启用但未达标而被当前角色/辅助模型下拉过滤的选项（如未通过安全校验的 ACP agent） */
export interface FilteredOption {
  harness: string;
  agent: string;
  title: string;
  missing?: string[];
  reason: string;
}
export interface SettingsConfigMain extends SettingsConfigSection {
  on: boolean;
  /** 未满足 bridge_tools 安全标准而被管家/负责人下拉过滤的已启用选项 */
  filtered_options?: FilteredOption[];
}
/** 调度备用模型当前切备状态（仅管家与专项负责人）；active=false 时表示未切备 */
export interface SettingsBackupStatus {
  active: boolean;
  at: number;
  reason_code: string;
  reason_detail: string;
  primary: { harness: string; model: string; effort: string };
  backup: { harness: string; model: string; effort: string };
  primary_label: string;
  backup_label: string;
  reset_at: number;
  remaining: string;
  reset_clock: string;
  cooldown: string;
  triggered_role: string;
  restore_kind: string;
}
export interface SettingsBackupSection extends SettingsConfigSection {
  status?: SettingsBackupStatus;
  /** 新版 Covey 将管家、负责人与普通话题收口到统一优先级列表（worker_failover.chain），仅保留激活态切回横幅 */
  unified?: boolean;
}
export type AutonomyMode = 'manual' | 'night' | 'busy';
export type AutoAdvanceMode = 'night' | 'busy';

/** 三档托管模式（严格手动 / 夜间托管 / 忙碌托管）：后端 config.autonomy 下发 */
export interface SettingsAutonomy {
  /** 当前生效托管模式（忙碌托管到期后后端已即时按回落档返回） */
  mode: AutonomyMode;
  /** 一句话状态摘要（如“严格手动”“夜间托管”“忙碌托管中，到 16:00 回到夜间托管”） */
  words: string;
  /** 忙碌托管到期时刻（epoch 秒）；非忙碌托管时为 null */
  busy_until: number | null;
  /** 忙碌托管到期后自动回落的档位；非忙碌托管时为 null */
  busy_return_mode: 'manual' | 'night' | null;
  /** 夜间托管等待分钟数 */
  night_minutes: number;
  /** 忙碌托管等待分钟数 */
  busy_wait_minutes: number;
  /** 单话题每段（一晚或一次忙碌托管）最多自动推进次数（1–3） */
  max_per_topic: number;
  /** 夜间托管生效的免打扰时段（HH:MM-HH:MM）；未开夜间免打扰时为空串 */
  window: string;
  /** 三行后端设置：bridge_main_autonomy_mode / bridge_main_busy_wait / bridge_main_auto_max_per_topic；
   *  忙碌托管开着时托管模式一行另收 option busy_extend_1h（「+1 小时」：结束时间往后挪 1 小时，最多到此刻起 12 小时；已到点结束的回 failed 并说明） */
  rows: SettingsRow[];
  /** 超时提醒一行（kind bridge_main_wait_remind，option 是 off 或 15–480 分钟，给 30、60、120）：等你的问题卡不会自动推进、超时没回就提醒一次；minutes 为 0 是关。旧 Covey 不推 */
  wait_remind?: SettingsRow & { minutes: number };
  /** 最近 7 天自动推进替你选过的题，新的在前，最多 20 条；旧 Covey 不推，读不出来时也不推 */
  recent?: AutonomyRecentItem[];
  /** 最近 7 天一共几条（recent 只放最新 20 条） */
  recent_total?: number;
}

/** 托管程度（v101）：轻度 / 标准 / 信任；信任只能在临时窗里单开，不能当默认 */
export type AutonomyLevel = 'light' | 'standard' | 'trust';
/** 托管范围（v101）：只托勾选（新配置默认）/ 全量托管排除少数（旧配置迁移过来）；第一期还没有勾选清单，只托勾选等于不推进 */
export type AutonomyScopeMode = 'allowlist' | 'all_except';

/** 一档的规则（v101）；轻度两个开关恒为 false；max_hours 只有信任档有（单话题连续自动推进的小时上限） */
export interface AutonomyLevelRule {
  wait_minutes: number;
  max_per_topic: number;
  allow_multi_q: boolean;
  allow_blocked: boolean;
  max_hours?: number;
}

/** 一条周期托管时段（v101）：days 是 1–7（周一到周日）；start/end 是 HH:MM，end 不晚于 start 就跨到次日，00:00-24:00 是全天；
 *  level 只能是 light/standard 或 null（跟默认程度）；wait_minutes 为 null 时用档位的 */
export interface AutonomySchedule {
  id: string;
  label: string;
  enabled: boolean;
  days: number[];
  start: string;
  end: string;
  level: AutonomyLevel | null;
  wait_minutes: number | null;
}

/** 临时窗（v101，旧版叫忙碌托管）：since/until 是 epoch 秒；level 可为信任（开时要 confirm） */
export interface AutonomyTempWindow {
  since: number;
  until: number;
  label: string;
  level: AutonomyLevel | null;
  wait_minutes: number | null;
}

/** 此刻生效（v101）：开着时写来源、时段名、档位、等待、上限和到几点；关着时写原因和下一段几点开始 */
export type AutonomyNow =
  | {
    on: true; source: 'temp' | 'schedule'; label: string; level: AutonomyLevel; wait_minutes: number; max_per_topic: number;
    until: number; max_hours: number; allow_multi_q: boolean; allow_blocked: boolean;
  }
  | { on: false; why: string; next_start: number | null };

/** config.autonomy_v2（v101）：托管时段和免打扰分开，多条周期时段、临时窗、全部暂停、三档程度和范围。
 *  改它发 settings 的 {what: 'autonomy', op, ...}（AUTONOMY_OPS）；过渡期 config.autonomy 照旧下发 */
export interface SettingsAutonomyV2 {
  version: 2;
  /** 全部暂停到几点（epoch 秒）；-1 是到手动恢复；0 是没暂停 */
  paused_until: number;
  default_level: 'light' | 'standard';
  scope: { default_mode: AutonomyScopeMode; retroactive_stamp: boolean };
  schedules: AutonomySchedule[];
  temp_window: AutonomyTempWindow | null;
  levels: Record<AutonomyLevel, AutonomyLevelRule>;
  /** 文件里已经写了 autonomy_v2；false 时是按旧托管模式字段推出来的（旧配置还没在新页面上改过） */
  materialized: boolean;
  paused: boolean;
  now: AutonomyNow;
  /** 时间有重叠的两条时段（按 id）；重叠处取程度低、等待长、上限小的 */
  overlaps: [string, string][];
  /** 各档可填的范围 [下限, 上限] */
  limits: Record<AutonomyLevel, Record<string, [number, number]>>;
  schedules_max: number;
  /** v102：单独设过托管的专项和话题；旧 Covey 不推 */
  overrides?: AutonomyOverrides;
}

/** 设置页「近期自动推进」的一条：状态与反悔按钮和话题页问题卡的 auto_control 同源 */
export interface AutonomyRecentItem extends AutoControl {
  token: string;
  topic_key: string;
  /** 话题 T 号；还没编号的话题没有 */
  topic_number?: number;
  /** 话题标题，过长时 Covey 已截断并带省略号 */
  title: string;
  /** 替你选的选项，多题用“ / ”隔开 */
  pick: string;
  /** 哪一档盖的：夜间托管或忙碌托管 */
  mode: AutoAdvanceMode;
  /** 托管程度（v101；旧 Covey 不推） */
  level?: AutonomyLevel;
  /** 时段名（v101；旧 Covey 不推） */
  label?: string;
  /** 自动推进的时刻（epoch 秒） */
  at: number;
}

/** 统一备用优先级列表里的单条模型路由（effort 空表示模型默认） */
export interface WorkerFailoverChainItem {
  harness: string;
  provider?: string;
  model: string;
  effort: string;
  label?: string;
  /** 这条备用模型已经跑不了时的说明（label 也已标“（已失效：原因）”，provider 为空）；能用时不推 */
  notice?: string;
  /** 管家和专项负责人用不上这一条的原因（接不了 Bridge 工具、Harness 没启用、模型已失效、和主模型同一份额度）；用得上时不推 */
  scheduler_why?: string;
}

/** 管家和专项负责人现在有没有能接手的备用：ready 条数；issue 为空就是没问题，empty 开着但一条没设，none_ready 设了都用不上 */
export interface WorkerFailoverScheduler {
  ready: number;
  issue: '' | 'empty' | 'none_ready';
  words: string;
  /** 有问题时，这台机器上可以补进去的一个模型；找不到就没有 */
  suggest?: { harness: string; model: string; effort: string; label: string };
}

/** 干活话题备用池单条规则（旧版映射表兼容：from.model 空表示该 Harness 的全部模型；to.effort 空表示模型默认） */
export interface WorkerFailoverRule {
  from: { harness: string; model: string; label?: string };
  to: { harness: string; model: string; effort: string; label?: string };
}

/** 干活话题备用池当前冷却中的线路 */
export interface WorkerFailoverResting {
  harness: string;
  model: string;
  label: string;
  code: string;
  until: number;
}

/** 干活话题备用池写操作使用的 settings row kind */
export interface WorkerFailoverKinds {
  enabled: string;
  on_refusal: string;
  rules: string;
  restore: string;
}

/** 设置页「模型」页签的受限自动备用配置（优先走统一优先级列表 chain，旧 Bridge 回落 rules） */
export interface SettingsWorkerFailover {
  title: string;
  note?: string;
  mode?: 'priority' | 'rules';
  enabled: boolean;
  on_refusal: boolean;
  chain?: WorkerFailoverChainItem[];
  max_chain?: number;
  rules: WorkerFailoverRule[];
  max_rules: number;
  kinds: WorkerFailoverKinds;
  resting: WorkerFailoverResting[];
  /** 管家和专项负责人的备用够不够用；旧版 Covey 没有 */
  scheduler?: WorkerFailoverScheduler;
}

export interface SettingsConfigPage {
  summary: string;
  topic: SettingsConfigTopic;
  main?: SettingsConfigMain;
  /** 调度备用模型（仅管家与专项负责人）：默认不设；主模型撞额度见底或持续限流时自动切备用并支持一键切回 */
  backup?: SettingsBackupSection;
  /** 独立复核：T937 下线，新版 Covey 不再推；旧版推来的页面也不画，改它的行新版回“独立复核已下线” */
  review?: SettingsConfigSection;
  /** v36：专项负责人自己的一段。T982 起新版 Covey 不再推：负责人和管家用同一套配置，main 一段的标题是“管家和负责人”（开了 COVEY_PROJECTS 时），
   * 说明在 main.note；旧版推来的照旧画，改它的行新版回“已并进管家和负责人”。单个专项的负责人仍可在它自己的配置栏换（话题条目 kind=lead 的 config） */
  lead?: SettingsConfigSection;
  /** 辅助模型（T884）：分流、整理专项、记忆自己长这些后台活都用这一套。行：key assist（kind bridge_main_assist_harness：自动、各 Harness、不用模型）；
   * T924 起点名了 Harness 再有 a_provider、a_model、a_effort（kind bridge_main_assist_provider/model/effort，同管家一段）；
   * 改行同别的段：settings 的 row，管家关着也能改；旧版 Covey 只有 assist 一行，没有这一段的更旧 */
  assist?: SettingsConfigAssist;
  more: SettingsRow[];
  more_note: string;
  locked: string;
  /** T1001：每一段换成各个 Harness 以后的行（topic、main、assist → Harness 选项 → 那一段的行），Covey 照保存时的规则算好、没写盘；
   * 网页点了 Harness 马上换上这些行，等推来的新快照再以快照为准。旧版 Covey 没有，就照旧等推送 */
  next?: Record<string, Record<string, SettingsRow[]>>;
  /** v64：扩展自己的设置各一节（如公司扩展的任意会话 /agent：触发词、Harness、模型、思考预算）；改一行发 settings 的
   * {what: 'extension', section, row, value}，由那个扩展校验和保存。旧版 Covey 没有 */
  extensions?: SettingsExtensionSection[];
  /** 提醒与汇总（早晚汇总、夜间免打扰）：写入 main-thread.json，保存即热生效 */
  reminders?: SettingsRow[];
  /** 定时自动升级（每天几点检查并更新）：写入 main-thread.json，由「更新」页签渲染 */
  auto_upgrade?: SettingsRow;
  /** 夜间自动推进（免打扰时段超时按推荐项继续）：写入 main-thread.json，保存即热生效 */
  night_auto_advance?: SettingsRow & { minutes?: number; window?: string };
  /** 三档托管模式（严格手动 / 夜间托管 / 忙碌托管）与忙碌等待、单话题上限三行设置 */
  autonomy?: SettingsAutonomy;
  /** 托管 v2（v101）：周期时段、临时窗、全部暂停、三档程度和范围；旧 Covey 不推 */
  autonomy_v2?: SettingsAutonomyV2;
  /** 干活话题备用池（普通话题限流、额度用完、上游连续出错或安全拒答时的备用模型规则与冷却状态） */
  worker_failover?: SettingsWorkerFailover;
  /** 外部脚本、环境变量或 settings.json 固定/钉死 Claude Code 模型版本时的只读提醒与解除步骤 */
  model_overrides?: SettingsModelOverrides;
  /** 本机可用 4 级模型树（Harness → 供应商 → 模型 → 思考预算），供插件 format:"model_binding" 选择器使用 */
  model_catalog?: ModelCatalogHarness[];
}

export interface SettingsModelOverrideItem {
  harness: string;
  tier: string;
  var: string;
  source: 'bridge_env' | 'manager_env' | 'shell_env' | 'claude_settings' | 'wrapper' | string;
  source_label: string;
  path?: string;
  pinned: string;
  pinned_display: string;
  native: string;
  native_display: string;
  stale: boolean;
  summary: string;
}

export interface SettingsModelOverrides {
  status: 'stale' | 'pinned';
  headline: string;
  detail: string;
  items: SettingsModelOverrideItem[];
  steps: string[];
}

export interface ModelCatalogEffort {
  value: string;
  label: string;
}
export interface ModelCatalogModel {
  id: string;
  label: string;
  default_effort?: string;
  /** 档位从低到高（Covey 的思考预算登记处 core/budgets.py） */
  efforts: ModelCatalogEffort[];
  /** 这个模型没列的档位 → 存了它时实际跑的那档（同一个登记处），只列有换算的 */
  runs?: Record<string, string>;
}
export interface ModelCatalogProvider {
  id: string;
  label: string;
  /** 是否为该 Harness 自带登录通道（前端在紧凑按钮摘要里省略自带字样） */
  own?: boolean;
  models: ModelCatalogModel[];
}
export interface ModelCatalogHarness {
  harness: string;
  label: string;
  providers: ModelCatalogProvider[];
}
/** v64：扩展设置的一行。text 是文字框（失焦或回车保存），select 在 options 里选一项（选了就保存） */
export interface SettingsExtensionRow {
  id: string;
  label: string;
  kind: 'text' | 'select';
  value: string;
  options?: { value: string; label: string }[];
  hint?: string;
}
export interface SettingsExtensionSection {
  key: string;
  /** 目标分组页签（默认 config；如任意会话 /agent 归入 proxy） */
  tab?: string;
  title: string;
  note?: string;
  rows: SettingsExtensionRow[];
  /** 可选：标准模型选择器行（Harness → 供应商 → 模型 → 思考预算），有则用 ModelPicker 统一渲染 */
  model_rows?: SettingsRow[];
  /** 可选：按 Harness 预计算的模型行，用于乐观联动预览 */
  model_next?: Record<string, SettingsRow[]>;
  /** 可选：模型生效时机说明 */
  model_when?: string;
}
/** 后台活最近一次的一行：每个功能一行，只有原因码和说法，没有原话 */
export interface SettingsAssistRecent {
  /** track（分流）、tidy（整理专项，含整理时补话题要点）、learn（记忆自己长）三项总在；其他后台项（reply_polish 白话精修、im_assist 聊天摘要与拟回复等）
   * 只在最近一次跑在现在的通道上时才有（current 为 true）；旧版 Covey 还可能有 backfill 和已下线的几项（T898） */
  feature: string;
  label: string;
  /** Harness 的名字（claude、codex、agy）；没问到谁时是空串 */
  harness: string;
  /** Harness 的显示名（Claude Code、Codex、Antigravity） */
  name: string;
  model: string;
  ok: boolean;
  /** 原因码（core/assist.py）；成功是空串 */
  code: string;
  /** 原因的说法（“登录失效或没有权限”）；成功是空串 */
  words: string;
  ms: number;
  /** 秒 */
  at: number;
  /** 用户点的（✨ 整理） */
  manual: boolean;
  /** 走的模型网关名（core/gateways.py）；原生账号是空串。旧版 Covey 没有 */
  gateway?: string;
  /** 当时跑在哪：“Claude Code · SuperRelay · kimi-k3.1-pro”（Harness · 网关 · 去前缀的模型）；没问到谁是空串。旧版 Covey 没有 */
  via?: string;
  /** 这一次跑在现在的设置所走的通道上（app/assist.py lanes_now；没调模型的行按它当时要走的通道比）；false 是切换前的设置留下的，只淡化列出、不算现在的状态。
   * 旧版 Covey 没有，当作 true */
  current?: boolean;
  /** 现在这条通道还在熔断时，熔断到几点（秒）；0 或没有是没熔断 */
  until?: number;
  /** 结构化最近一次结果（历史明细，永久保留，不随其他功能成功被洗白） */
  last_result?: AssistLastResult;
  /** 当前通道与本功能此刻生效的闸门（熔断 / 冷却 / 当日拒绝闸门 / 当前不可用），切换前旧配置恒为 none */
  current_gate?: AssistCurrentGate;
  /** 后端唯一健康出口给出的关注级别：none（正常/平静未调用/旧配置）、notice（单次超时等橙色提示）、error（红色异常）、stale（超龄旧硬错，待本功能复验） */
  attention?: AssistAttention;
}
export type AssistAttention = 'none' | 'notice' | 'error' | 'stale';
export type AssistGateKind = 'none' | 'broken' | 'cooling' | 'refusal_gate' | 'unavailable';
export interface AssistLastResult {
  ok: boolean;
  code: string;
  words: string;
  kind: string;
  ms: number;
  at: number;
  manual: boolean;
  via: string;
}
export interface AssistCurrentGate {
  kind: AssistGateKind;
  code: string;
  until: number;
  words: string;
}
export interface SettingsConfigAssist extends SettingsConfigSection {
  /** 现在实际用的（“现在：轻的判断用 Codex · gpt-6-luna，整理用 …”），或用不了的原因 */
  words: string;
  recent: SettingsAssistRecent[];
  /** 未满足 ask_once 安全标准而被辅助模型下拉过滤的已启用选项 */
  filtered_options?: FilteredOption[];
}
export interface SettingsWorkspaceItem {
  name: string;
  path: string;
  tags: { text: string; tone: SettingsTone }[];
  used: number | null;
  note?: string;
  /** v15：默认那条不能移除 */
  removable?: boolean;
}
export interface SettingsWorkspacePage {
  summary: string;
  items: SettingsWorkspaceItem[];
  notes: boolean;
  note: string;
  note_length: number;
  /** v15：目录确认不存在的有几个 */
  missing?: number;
}
export interface SettingsGroupItem {
  key: string;
  name: string;
  space: string;
  state: { text: string; tone: SettingsTone } | null;
  free: string;
  switch: 'off' | 'on' | '';
  /** v15：免@ 的当前值（没开免@ 是 null）和网页能选的（只有“关闭”“只有你”，或空） */
  free_mode?: '' | 'owner' | 'some' | 'all' | null;
  free_choices?: SettingsOption[];
  /** T970：停用、启用和免@ 什么时候生效；旧 Covey 不推 */
  when?: string;
}
export interface SettingsGroupsPage {
  summary: string;
  items: SettingsGroupItem[];
}
export type SettingsNodeDot = 'ok' | 'tight' | 'down' | 'never';
export interface SettingsNodesPage {
  summary: string;
  items: { alias: string; title: string; line: string; grey: boolean; local: boolean; dot?: SettingsNodeDot }[];
  /** v15：正在经 ssh 添加的和失败的 */
  joins?: { alias: string; state: 'joining' | 'failed' | 'done'; message: string }[];
  can_add?: boolean;
  /** v46：devices.json 和节点按别名并成一行（新页面画它；旧页面照画 items） */
  rows?: SettingsDeviceRow[];
  /** v46：页面上正在添加（先体检）的设备 */
  adding?: { alias: string; state: 'checking' | 'failed' | 'done'; message: string }[];
  /** v46：这里能不能加设备（多设备开着） */
  can_add_device?: boolean;
  /** v46：devices.json 读不出来时的原因 */
  error?: string;
}
/** v50：监控节点最新一次采样（Covey core/nodes.py 的 gauges）：百分比和字节；null 是这台没测（如旧节点在 macOS 上不测 CPU） */
export interface SettingsNodeGauges {
  /** 采样时刻（epoch 秒） */
  at: number | null;
  cpu: number | null;
  cores: number | null;
  mem: number | null;
  mem_used: number | null;
  mem_limit: number | null;
  /** 最满的那块盘 */
  disk: number | null;
  disk_path: string | null;
  disk_free: number | null;
  disk_total: number | null;
}
/** v50：一段时间的曲线：从 t0（epoch 秒）起每 step 秒一个值，三条一样长；null 是那段没有记录（节点没开、还没装） */
export interface SettingsNodeTrend {
  t0: number;
  step: number;
  cpu: (number | null)[];
  mem: (number | null)[];
  disk: (number | null)[];
}
/** v50：h1 近 1 小时（每分钟一点）、d1 近 24 小时（每 10 分钟一点）；读不出分钟记录时是 {} */
export interface SettingsNodeTrends {
  h1?: SettingsNodeTrend;
  d1?: SettingsNodeTrend;
}
/** v46：设备页的一行：一台机器（devices.json 里的、只装了监控节点的，或两者都有） */
export interface SettingsDeviceRow {
  alias: string;
  title: string;
  /** 用途，一行 */
  note: string;
  /** 可写还是只读；'' 是 devices.json 里没写 */
  access: 'write' | 'read' | '';
  /** 在 devices.json 里 */
  listed: boolean;
  /** ssh 写法（选项在前，主机在后）；没有 ssh 是 '' */
  ssh: string;
  /** 有 ssh，能去执行；false 是只能看状况 */
  runs: boolean;
  /** Covey 上次经 ssh 看它：ok 连得上，down 连不上，never 还没连过；没有 ssh 是 null */
  link: { state: 'ok' | 'down' | 'never'; text: string } | null;
  /** 监控节点的状况；没装节点是 null。v50 另带 now、trend（画监控图），旧 Covey 没有，照旧写 line */
  node: { dot: SettingsNodeDot; line: string; grey: string | boolean; now?: SettingsNodeGauges | null; trend?: SettingsNodeTrends } | null;
  /** 上次体检（或自检）：steps 3 是网页上的体检（ssh、设备端小程序、hello） */
  check: { ok: boolean; at: number; text: string; steps?: number } | null;
  /** 网页上点的体检正在跑或刚结束 */
  checking: { state: 'checking' | 'failed' | 'done'; message: string } | null;
  /** Covey 自己这台（本机的节点） */
  local: boolean;
}
export interface SettingsProxyContact {
  key: string;
  name: string;
  kind: string;
  paused: boolean;
  from?: string | null;
  /** v95：这个会话、这个人在平台上的编号，聊天区拿它认出开着代答的会话（代答中或已暂停） */
  target_chat_id?: string;
  target_open_id?: string;
  /** v95：代答拦下、还没发出去的建议回复，最新的在前，最多 3 条（held_more 是还有几条）；页面只能填进输入框，由使用者自己改了发 */
  held?: SettingsProxyHeldReply[];
  held_more?: number;
}
/** v95：代答拦下的一条建议回复（text 超过 2000 字截断加省略号），at 是秒 */
export interface SettingsProxyHeldReply {
  id: string;
  text: string;
  at: number;
  reason?: string;
}
/** v15：代答页 */
export interface SettingsProxyPage {
  summary: string;
  enabled: boolean;
  group: string;
  login_ok: boolean;
  /** T1001：代答的模型行换成各个 Harness 以后的样子（Harness 选项 → 行），网页点了马上换上 */
  next?: Record<string, SettingsRow[]>;
  /** T1001：ok 已登录；out 发送工具上次查到已退出；unknown 代答关着或还没查过（旧版 Covey 没有，只看 login_ok） */
  login?: 'ok' | 'out' | 'unknown';
  /** T1001：网页上能自己扫码登录（发送器支持把二维码交给网页）；没有就去飞书代答卡扫 */
  login_web?: boolean;
  /** T1001：网页发起的扫码登录（一小时内的那次）：starting 正在起；waiting 等扫码（image 是二维码的 PNG data URL，until 到点失效）；
   * ok 登上了；failed 没成（words 写原因） */
  qr?: { state: 'starting' | 'waiting' | 'ok' | 'failed'; at: number; until?: number; image?: string; words?: string };
  problems: string[];
  rows: SettingsRow[];
  /** 代答发前检查模式（count / hold / off）：写入 proxy/settings.json */
  reply_check?: SettingsRow;
  contacts: SettingsProxyContact[];
}
/* ---- v17：开新话题（settings.launch；页面用 outbox kind=launch 发，payload = LaunchPayload） ---- */
export interface LaunchModel {
  key: string;
  harness: string;
  harness_title: string;
  provider: string;
  provider_title: string;
  /** 供应商在模型名里的写法（Antigravity · Flux · Gemini 4 Neon 的 Flux）；Harness 自带的是空串（provider_title 写“Antigravity 自带”，模型名里不写）。旧 Covey 不推 */
  provider_name?: string;
  label: string;
  budgets: SettingsOption[];
  start_budget: string;
  work_modes: string[];
  /** 卡上对每个工作模式的叫法（Covey v16 后补的字段，旧 Covey 没有） */
  work_mode_texts?: Record<string, string>;
  /** v36：这个模型能当专项负责人（它的 Harness 能接 Bridge 工具，和管家能选的一样）。负责人的换配置只列这些；旧 Covey 没有 */
  bridge_tools?: boolean;
  /** v62：Covey 会压缩这个模型上管家的会话（它的 Harness 声明了压缩；设置卡的压缩阈值只对它有意义）；旧 Covey 没有 */
  compaction?: boolean;
}
/** v43：新 Covey 不再推 workspaces、run_modes，改推 devices 和每个话题自己的 repos；旧 Covey 照旧 */
export interface LaunchDevice {
  /** 设备别名；本机是空串（T879 起 Covey 把本机排在第一行推来，旧 Covey 只推远程设备，网页自己补本机） */
  name: string;
  /** T879：选项上的叫法（本机写“本机”，设备是 devices.json 的 title）；旧 Covey 没有，用 name */
  title?: string;
  dot: string;
  /** 这台能用的 Harness；空 = 不限（本机） */
  harnesses: string[];
  /** T879：本机那一行 */
  local?: boolean;
}
export interface LaunchWorkspace {
  name: string;
  device: string;
  harnesses: string[];
}
export interface LaunchPreselect {
  model: string;
  effort: string;
  work_mode: string;
  /** v43：可选（新 Covey 不推） */
  workspace?: string;
  /** v43：可选（新 Covey 不推） */
  run_mode?: string;
  /** v43（WEB 包加，向后兼容）：执行设备。D2Y4T 起网页不再带（launch 接口收到 device 会拒绝）。
   *  话题的 config 里（T879）是话题所在的设备（空串 = 本机，只读：换配置换不了机器）；旧 Covey 的 config 没有这个键 */
  device?: string;
}
export interface LaunchData {
  models: LaunchModel[];
  /** v43：可选（新 Covey 不推） */
  workspaces?: LaunchWorkspace[];
  /** v43：可选（新 Covey 不推） */
  run_modes?: SettingsOption[];
  /** v43：可选，设备列表（name、状态点、能用的 Harness）。D2Y4T 起新 Covey 不推、网页不画执行设备下拉；类型留着兼容较旧 Covey 的推送（换配置里只借它给设备起叫法） */
  devices?: LaunchDevice[];
  /** 是否支持开新话题时直接归属到指定专项（旧版 Covey 不推） */
  supports_project?: boolean;
  /** 是否支持带上下文另开话题（旧版 Covey 不推；保持 v112 双向兼容） */
  supports_branch?: boolean;
  /** 能从哪几种对话带上下文另开（旧版 Covey 不推，当只有普通话题） */
  branch_sources?: TopicKind[];
  /** 未满足 bridge_tools 安全标准而被管家/负责人换配置下拉过滤的已启用选项 */
  role_filtered?: FilteredOption[];
  preselect: LaunchPreselect;
}
/** v43：启动、换配置带的仓库（≤10 项）：read 只读，write 可写 */
export interface LaunchRepo {
  name: string;
  mode: 'read' | 'write';
}
export interface LaunchPayload extends LaunchPreselect {
  text: string;
  /** v43：这个话题用的仓库 */
  repos?: LaunchRepo[];
  /** v25：第一轮带的附件（同 say 的 files，传完的） */
  files?: SayFile[];
  /** 指定归属专项或分组 id（省略或空表示管家独立话题） */
  project_key?: string;
  /** 带上下文另开话题时的原话题 key（可选；后端按需导出只读对话记录并在首轮注入，不递增数据约定版本） */
  from_topic?: string;
  /** 可选锚点轮次 seq（带 from_topic 时有效） */
  from_seq?: number;
  /** 可选重点承接摘录（最多 BRANCH_EXCERPT_MAX 字，带 from_topic 时有效） */
  excerpt?: string;
}

/** 角色能力：换配置怎么换、要不要能接 Bridge 工具的模型、有没有工作模式、问题卡能不能不处理、能不能邀请协作 */
export interface TopicCaps {
  /** global_sync：改的是管家和负责人那一段设置；defer_or_force：运行中也能换（不强制等做完，强制先停）；none：不能换 */
  switch_mode: 'global_sync' | 'defer_or_force' | 'none';
  requires_bridge_tools: boolean;
  supports_work_mode: boolean;
  allow_question_aside: boolean;
  question_blocks_input: boolean;
  can_collab: boolean;
  /** 停用的原因（topic.json 的 retired），有才带 */
  readonly_reason?: string;
  /** 配置来自哪一层，同 config.source */
  config_source?: TopicConfigSource;
}

/** 配置来自哪一层：global 管家和负责人那一段设置，project 负责人单独换过的，topic 普通话题自己的 */
export type TopicConfigSource = 'global' | 'project' | 'topic';

/** 正在用的备用模型，备用池和备用调度模型同一个形状 */
export interface TopicFailover {
  /** topic：备用池；scheduler：备用调度模型 */
  scope: 'topic' | 'scheduler';
  /** 原来的和现在的模型，如「Codex · gpt-6」 */
  from: string;
  to: string;
  reason: string;
  reason_words: string;
  at?: number | null;
  /** 预计恢复的时刻（Unix 秒），不知道时为 null */
  reset_at: number | null;
  /** 设置里撤销它的那一行的 kind */
  restore_kind: string;
}

/* ---- v112：侧栏偏好（settings 小键 sidebar，发件 kind=sidebar_prefs） ---- */
/** 侧栏话题的四档排序，第一档是默认（Covey core/sidebar_store.py SORTS） */
export const SIDEBAR_SORTS = ['status', 'recent', 'number_desc', 'number_asc'] as const;
export type SidebarSort = (typeof SIDEBAR_SORTS)[number];
/** sidebar_prefs 的五种操作（Covey core/sidebar_store.py OPS） */
export const SIDEBAR_OPS = ['set_sort', 'reorder_groups', 'reorder_pins', 'reorder_bucket', 'clear_order'] as const;
/** clear_order 的范围：groups 分组和专项的手排；bucket 一个分组或专项里的话题手排（带 bucket）；all 全部手排（排序不动） */
export const SIDEBAR_CLEAR_SCOPES = ['groups', 'bucket', 'all'] as const;
/** 一次手排最多带的编号数（Covey core/sidebar_store.py KEYS_MAX） */
export const SIDEBAR_KEYS_MAX = 500;
/** 手排里的编号：分组、专项的 id 或话题的 key（Covey core/sidebar_store.py KEY_RE） */
export const SIDEBAR_KEY_RE = /^[0-9a-z]{6,128}$/u;
/** 发件 kind=sidebar_prefs 的 payload，按意图改一处，不整包覆盖：两台设备各拖一行，两处都留下。reorder_* 的 keys 是拖动后这几项的新顺序
 * ，Covey 把它们作为一段放到其中最靠前那项原来的位置，其余项不动。跨过几项拖时给从起点到落点的整段：[A,B,C,D,E] 把 A 拖到 D 后面
 * 给 [B,C,D,A]；只给 [D,A] 会得到 [D,A,B,C,E] */
export type SidebarPrefsPayload =
  | { op: 'set_sort'; sort: SidebarSort }
  | { op: 'reorder_groups'; keys: string[] }
  | { op: 'reorder_pins'; keys: string[] }
  | { op: 'reorder_bucket'; bucket: string; keys: string[] }
  | { op: 'clear_order'; scope: 'groups' | 'all' }
  | { op: 'clear_order'; scope: 'bucket'; bucket: string };
/** settings 小键 sidebar：侧栏偏好，跨设备同一份。只存手排过的编号（不在眼前的照样留着位置）；revision 每改一次加一，0 是从没改过 */
export interface SettingsSidebar {
  schema_version: number;
  topic_sort: SidebarSort;
  group_order: string[];
  pin_order: string[];
  bucket_orders: Record<string, string[]>;
  revision: number;
  updated_at: number;
}

/* ---- v20：话题页换配置（outbox kind=switch，payload = SwitchRequest）、输入框附件 ---- */
/** 负责人等这一轮结束后自动生效的换配置（运行中换引擎，或强制切换时旧的一轮还没停稳） */
export interface PendingSwitchInfo {
  /** 要换成的模型，如「Codex · gpt-6」 */
  label: string;
  /** 记下的时刻（Unix 秒）；30 分钟没生效就作废、不再推 */
  at?: number;
  /** true：已请这一轮停下（停止本轮并切换）；false：不打断，这一轮做完再换。旧 Covey 不推 */
  force?: boolean;
}
/** 话题现在的配置：和开新话题同一套键（model 是 launch.models[].key；键不在目录里时网页要你重选模型） */
export type TopicConfig = LaunchPreselect & {
  pending_switch?: PendingSwitchInfo;
  /** 配置来自哪一层（旧 Covey 不推） */
  source?: TopicConfigSource;
};
/** outbox kind=switch 的 payload：同飞书 🔁 换配置的“确认更换”。负责人运行中时 force=true 先停这一轮和排着的任务再换；
 * 不带 force：同一引擎、同一工作模式只换模型或思考预算的下一轮起生效，换引擎或工作模式的等这一轮做完自动换（config 里出 pending_switch） */
export type SwitchPayload = LaunchPreselect & {
  force?: boolean;
  follow?: false;
};
/** 只对负责人：恢复跟随管家的设置（去掉它单独换过的配置、等着生效的换配置和备用池记下的换模型），只带这一项 */
export interface SwitchFollow {
  follow: true;
}
/** outbox kind=switch 的 payload：换配置（SwitchPayload），或负责人的恢复跟随（SwitchFollow） */
export type SwitchRequest = SwitchPayload | SwitchFollow;

/** say 的 payload 里的一个附件（先经 /api/uploads 传完） */
export interface SayFile {
  id: string;
  name: string;
  mime: string;
  size: number;
}
/** v31：结构化引用，引的是哪个话题的哪一轮、属于哪次协作（大厅自己补的行没有 seq） */
export interface SayQuote {
  topic_key: string;
  seq?: number;
  collab?: string;
}
/** v72：话题运行中时的发送方式；缺省或 steer 为补充到当前轮，queue 为排到下一轮执行 */
export type SayDelivery = 'steer' | 'queue';
/** outbox kind=say 的 payload；有附件时 text 可以为空。
 * v31：to 是点到的参与者（管家、负责人、话题的 key，按点的顺序；网页不从正文里的 @ 或 T 号猜）；integrator 是用户选的汇总方
 * （to 里的一位或当前话题，只在和 route 的默认不同时带）；quote 是结构化引用。交给谁、谁汇总由 Covey 按 core/collab.py 的 route 定 */
export interface SayPayload {
  text: string;
  /** v106：只对带 outside 的直答话题有意义。缺省或 false：这一轮按用户私聊的规则跑，回复只留在网页上，不发回那个会话、不动那边消息的表情；
   * true：照那个会话自己的规则跑，做完了才把回复发回那个会话（失败、停止和要你回答的问题照旧只给你看）。对别的话题 Covey 不看它 */
  reply_external?: boolean;
  files?: SayFile[];
  /** v71：复用历史轮次已同步的图片 id，转发给负责人或话题时免重传 */
  reuse_images?: string[];
  /** 大厅发的（不是话题页） */
  room?: boolean;
  to?: string[];
  integrator?: string;
  quote?: SayQuote;
  /** v72：运行中时的发送方式；queue 表示不插进当前轮，排在当前任务后面顺序执行 */
  delivery?: SayDelivery;
  /** 向运行中任务发补充时的目标任务号；任务已结束时后端拒绝并入下一轮，旧页面不带时保持兼容 */
  target_job_id?: string;
  /** v83：显式目标房间键（butler | lead:<project> | topic:<topic_key>），供纯管家与全部动态底栏 @ 路由 */
  target_room?: string;
  /** v83：标记消息从「全部动态」发出，供三路分房归属与精确回显 */
  from_activity?: boolean;
  /** v110：插件面板经宿主确认栏发出的写动作（见 SayPanelOrigin）；要 topic_key，不能和 room、to、target_room、target_job_id、integrator、quote、files、
   * reuse_images、from_activity 一起带。话题正等问题卡回答时 Covey 一律按 queue 排到答完之后，不会当成答题 */
  panel_origin?: SayPanelOrigin;
}
/** 问题卡上一题的回答：选项原文、写的字、多选的选项原文列表，或 {skip: true}（不回答此题）。不答的题不放进来 */
export type AnswerValue = string | string[] | { skip: true };
/** v95：插件会话里开的直答话题在哪个会话。v106 多 chat_type 和 can_reply_external（旧 Covey 不推，页面当不知道：
 * 「同时发回原会话」照常能勾，发不出去时 Covey 回执里说） */
export interface TopicOutside {
  /** 那个会话的名字（最多 120 字） */
  title: string;
  /** v106：group 是群，p2p 是私聊 */
  chat_type?: 'group' | 'p2p';
  /** v106：那个会话的聊天插件此刻在线、能发文字（勾「同时发回原会话」才发得出去） */
  can_reply_external?: boolean;
}
/** outbox kind=answer 的 payload：token 是问题编号。answers 是“题目 id → AnswerValue”；note 是补充说明，带了它没答的题算不回答（v29）；
 * skip 只交补充说明、每题算没答（ask 是 v29 前的“先问一句”，按 skip 处理）；delegate 交给你定；aside、restore 是不处理和撤销（v20）；
 * hold_auto 是先等我（暂停自动推进），这四样不看别的字段。
 * v100：files、reuse_images 同 say 的（files 先经 /api/uploads 传完），随回答存进话题、交给模型；带了附件时 note 和 answers 可以都空：
 * 单题以附件摘要（“附件：图片 1 张”）作答，skip 以附件摘要作补充说明，几道题的仍要每题答或写补充说明。附件取不到时整次回答不算数，题照旧等你 */
export interface AnswerPayload {
  token: string;
  answers?: Record<string, AnswerValue>;
  note?: string;
  skip?: boolean;
  ask?: boolean;
  delegate?: boolean;
  aside?: boolean;
  restore?: boolean;
  hold_auto?: boolean;
  files?: SayFile[];
  reuse_images?: string[];
}
/** outbox kind=stop 的 payload（v31）：带 collab 时只停这次协作排队和在跑的咨询轮，不停接收方别的工作；
 * v72：带 job_id 时只撤回该任务号对应的未开始排队任务，不停止当前正在运行的一轮 */
export interface StopPayload {
  collab?: string;
  /** v72：仅撤回该未开始排队任务，不停止正在运行的主任务 */
  job_id?: string;
  /** 停止运行中任务时的目标任务号；任务已结束时后端不再误停下一轮，旧页面不带时保持兼容 */
  target_job_id?: string;
  /** 专项页负责人的对话发的停止（T1130）：页面自己用，回执后连大厅一起取；Covey 不认这个键，照旧停 */
  room?: boolean;
}
/** outbox kind=queue_edit 的 payload（v75）：原地修改未开始排队任务的正文，保留排队顺序与原附件 */
export interface QueueEditPayload {
  job_id: string;
  text: string;
  /** 专项页负责人对话发起修改时通知前端连大厅一起刷新 */
  room?: boolean;
}
/** GET /api/locate?message_id=|question=：记忆的“查看原文”找那条消息或那道题在哪个话题的哪一轮；seq 不知道是 null */
export interface LocateResponse {
  topic_key: string;
  kind: TopicKind;
  project_key: string | null;
  seq: number | null;
  turn_key: string | null;
}
/** 附件：单个文件上限、每段原始字节上限、一句话最多几个 */
export const UPLOAD_MAX_BYTES = 20 * 1024 * 1024;
export const UPLOAD_PART_BYTES = 512 * 1024;
export const UPLOAD_MAX_FILES = 9;
/** POST /api/uploads */
export interface UploadStartRequest {
  name: string;
  mime: string;
  size: number;
}
export interface UploadStartResponse {
  id: string;
  parts: number;
  /** v44：这个附件每段原始字节（最后一段可以更短）。旧服务端没有，按 UPLOAD_PART_BYTES 切 */
  part_bytes?: number;
}
/** POST /api/uploads/:id/parts：n 从 0 起，data 是 base64 */
export interface UploadPartRequest {
  n: number;
  data: string;
}
/** POST /api/uploads/:id/done */
export type UploadDoneResponse = SayFile;
/** GET /openapi/sync/upload?id= */
export interface OpenUploadInfo extends SayFile {
  parts: number;
  done: boolean;
}
/** GET /openapi/sync/upload/part?id=&n= */
export interface OpenUploadPart {
  n: number;
  data: string;
}
export const LAUNCH_RUN_MODES = ['direct', 'worktree'] as const;

export interface SettingsData {
  launch?: LaunchData;
  /** v34：要你处理的权威计数 */
  asks?: SettingsAsks;
  tabs: SettingsTab[];
  feishu: string;
  /** Bridge 当前是否启用飞书官方机器人渠道（无飞书纯网页模式下为 false；旧版 Bridge 未推送时为 undefined） */
  feishu_enabled?: boolean;
  /** v34：这个 Covey 认的网页操作；有 project_finish、project_stop、memory_undo 才画收尾、停止和记忆的「不对」，有 revisit_cancel（v35）才画定时回看的「取消」，有 upgrade（v39）才画「版本与更新」，有 quota_refresh（v42）才画「账号与额度」 */
  ops?: string[];
  /** Covey 侧当前声明的数据约定版本（core/web_sync.py CONTRACT_VERSION） */
  contract?: number;
  config?: SettingsConfigPage | SettingsError;
  /** v21 及以前：新话题、管家两页（v22 起并进 config） */
  topic?: SettingsTopicPage | SettingsError;
  main?: SettingsMainPage | SettingsError;
  workspace?: SettingsWorkspacePage | SettingsError;
  /** v43：仓库页（「工作区」页 workspace 保留给旧 Covey） */
  repos?: SettingsReposPage | SettingsError;
  groups?: SettingsGroupsPage | SettingsError;
  nodes?: SettingsNodesPage | SettingsError;
  proxy?: SettingsProxyPage | SettingsError;
  /** v52：主目录块（不是设置卡的标签）；旧 Covey 不推 */
  home?: SettingsHomePage | SettingsError;
  /** 设置页「能做什么」（只读）：同飞书设置卡这一部分的 view（covey/cards/about_panel.py）；旧 Covey 不推 */
  about?: SettingsAbout;
  /** 启用插件声明接管顶层「代答」设置页时的重定向目标 */
  proxy_redirect?: PluginProxyRedirect;
}

export interface PluginProxyRedirect {
  plugin_id: string;
  page_id: string;
  title: string;
}
/** 「能做什么」的一项可选功能 */
export interface SettingsAboutFeature {
  name: string;
  /** 分组的 key（SettingsAbout.groups 里的第一项） */
  group: string;
  /** 它能做什么，一句话 */
  good: string;
  on: boolean;
  /** 现在的样子（开着时的那一句） */
  line: string;
  /** 打开它要设的开关（服务清单里的环境变量） */
  switch: string;
}
/** 设置页「能做什么」：这台机器、能用的 Harness、用不了的和原因、按组的功能、扩展、状态目录 */
export interface SettingsAbout {
  host: string;
  harnesses: string[];
  /** 用不了的：[名字, 原因] */
  down: [string, string][];
  /** 功能分组：[key, 组名]，按这个先后画 */
  groups: [string, string][];
  features: SettingsAboutFeature[];
  extensions: string[];
  state_dir: string;
  /** 运行环境托管：重启机器后能不能自己起来，和 covey doctor 说的一样；旧服务端没有 */
  hosting?: SettingsHostingStatus;
}
/** 运行环境托管一行（app/panels/about_panel.py hosting）：ok 正常，warn 要留意，fail 没装好，unknown 没核实 */
export interface SettingsHostingStatus {
  status: 'ok' | 'warn' | 'fail' | 'unknown';
  summary: string;
  /** 下一步怎么办；正常时为空 */
  next: string;
}
/** GET /api/settings：sync_state 里 name='settings' 的那一行；没收到过是 null */
export interface SettingsResponse {
  rev: string;
  data: SettingsData;
  at: string;
}
/** outbox kind=settings 的 payload（v7） */
export const SETTINGS_WHATS = [
  'row', 'untrust', 'note', 'group',
  'free', 'workspace_add', 'workspace_remove', 'workspace_prune', 'node_add', 'node_remove', 'refresh', 'proxy',
  // v43：仓库（旧 workspace_add/remove/prune 照收，Bridge 转成 repos_*）
  'repos_set', 'repos_add', 'repos_remove', 'worktrees_prune',
  // v46：设备名单（devices.json）
  'device_add', 'device_set', 'device_remove', 'device_check',
  // v52：主目录（home.json 的模板、AGENTS.md 和 .ignore 的读写、本机仓库 AGENTS.md 的预览）
  'home_config', 'home_file_save', 'home_file_restore', 'repo_rules_peek',
  // v54：换主目录（只读检查、保存并重启、取消或收起）
  'home_check', 'home_set', 'home_switch_cancel',
  // v55：工作空间「历史」要对比时读一份快照的全文（放进 home_files.shots，不进设置快照）
  'home_snapshot_peek',
  // v57：管家、负责人规则后面「我的追加」：保存、恢复默认、换回历史里的一版（结果在 home_files.roles）
  'role_rule_save', 'role_rule_reset', 'role_rule_restore',
  // v64：扩展自己的设置一节里改一行（section、row、value）
  'extension',
  // v101：托管（op 见 AUTONOMY_OPS，取值范围由 Covey 校验）
  'autonomy',
] as const;
export type SettingsWhat = (typeof SETTINGS_WHATS)[number];
/** 设置操作的整个 payload：what 加上它自己的那几样（前端发件处拿它约束形状，T1171） */
export type SettingsOp<W extends SettingsWhat, P = Record<never, never>> = { what: W } & P;
/** settings 的 what=autonomy 的 op（v101，core/night_auto_advance.py OPS 同一份） */
export const AUTONOMY_OPS = [
  'pause', 'resume', 'temp_start', 'temp_extend', 'temp_end', 'temp_level', 'default_level', 'level_rule', 'scope',
  'schedule_save', 'schedule_remove',
] as const;
/** v15：proxy 的 op；add（T1001）：按邮箱加白名单；login（T1001）：在网页上扫码登录 */
export const PROXY_OPS = ['enable', 'disable', 'add', 'login', 'row', 'pause', 'resume', 'remove'] as const;
/** 同步条目 type=settings 的 key；settings 是设置快照，usage 是本周用量（v15），tidy 是整理专项的建议（v16），asks 是要你处理（v34），
 * memory 是主记忆（v37），upgrade 是版本与更新（v39），quota 是账号与额度（v42），schedules 是周期任务（v48），usage_detail 是用量明细（v51），
 * home_files 是主目录的文件（v52：AGENTS.md 全文、快照、仓库预览，不进设置快照），topic_archive 是历史话题目录（v68：超过 30 天、
 * 网页上已经删掉的话题，只有号、标题、专项和要点，搜索用，见 TopicArchive），browser 是网页签（v94：常驻浏览器的页面、驾驶权四态、
 * 直连实时通道的端口和令牌、看进度的最新一帧，见 BrowserData），topic_ledger 是编号总账（v98：每行几个号，见 TopicLedger），
 * usage_report 是用量战报（v99：六期的脱敏快照和成稿，见 UsageReportResponse），sidebar 是侧栏偏好（v112：跨设备的手排和话题排序，
 * 见 SettingsSidebar，随首屏快照带回） */
export const SETTINGS_KEYS = ['settings', 'usage', 'tidy', 'asks', 'memory', 'upgrade', 'quota', 'schedules', 'usage_detail', 'home_files', 'topic_archive', 'browser', 'topic_ledger', 'usage_report', 'sidebar'] as const;
/** v43 记忆中心的键（≤41 字符，sync_state.name 是 varchar(64)）：
 *  memory:index    小键（侧栏角标只轮询它）：总数、待审核数、各范围摘要与每键 rev（v45 起没有体检、导入摘要、配额）
 *  memory:global   全局条目 + 待审核列表 + 最近 100 条变更记录
 *  memory:topics   活跃话题（近 30 天有记忆）的话题范围条目汇总
 *  memory:p:<专项 id>  一个专项的条目（专项 id 同 core/projects.py 的 [0-9a-z]{6,32}）
 *  memory:import:<页>、memory:previews  v45 起不再推（Bridge 会对旧的发 SyncDeleted）；正则仍认，否则删不掉库里的旧行
 *  旧键 memory（v37 形状）继续推给旧网页。每键的值 ≤256 KB，带 rev。 */
export const MEMORY_KEY_RE = /^memory:(index|global|previews|topics|p:[0-9a-z]{6,32}|import:\d{1,3})$/;
/** v80 插件中心键（最长 "plugin:item:" + 32 = 44 字符，严守 sync_state.name varchar(64)） */
export const PLUGIN_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
export const PLUGIN_KEY_RE = /^plugin:(index|item:[a-z0-9][a-z0-9_-]{0,31})$/;
export const isSettingsKey = (v: string): boolean =>
  (SETTINGS_KEYS as readonly string[]).includes(v) || MEMORY_KEY_RE.test(v) || PLUGIN_KEY_RE.test(v);

/** v16：整理专项的建议。kind 对应的标签词、按钮字由 Covey 给（tag、verb），headline、from 也是 Covey 拼好的 */
export const TIDY_KINDS = ['split', 'create', 'leave', 'join', 'merge', 'rename', 'fold'] as const;
export type TidyKind = (typeof TIDY_KINDS)[number];
/** open 待定；done 照办了；declined 不用；failed 没做成；expired 已过时；never 以后别提议 */
export const TIDY_STATES = ['open', 'done', 'declined', 'failed', 'expired', 'never'] as const;
export type TidyState = (typeof TIDY_STATES)[number];
export interface TidyTopic {
  /** 话题 key（64 位十六进制） */
  key: string;
  /** “T566” */
  label: string;
  title: string;
}
export interface TidyProposal {
  id: string;
  /** 哪一次整理 */
  run: string;
  kind: TidyKind;
  tag: string;
  verb: string;
  headline: string;
  from: string;
  why: string;
  goal: string;
  topics: TidyTopic[];
  state: TidyState;
  /** 非 open 时的一行灰字 */
  note: string;
  /** v28：照办了以后「去专项」打开哪个专项（新建、拆出是新的那个，合并是留下的那个，其余是动到的那个）；没有、或专项没了是空串；旧版 Covey 不带 */
  project?: string;
  at: number;
}
/** 最近一次整理（T884）：在跑时带进度，失败时带原因（整理卡上的那句）和问的是哪个 Harness；只有原因码和说法，没有原话 */
export interface TidyLastRun {
  run: string;
  state: 'running' | 'done' | 'failed';
  /** 失败的说法（“Codex 登录失效或没有权限”） */
  why?: string;
  /** 原因码（core/assist.py） */
  why_code?: string;
  /** 问的 Harness（claude、codex、agy） */
  via?: string;
  model?: string;
  /** 过一会儿再试有用（超时、限流、临时故障） */
  retry: boolean;
  /** 只整理和它有关的 */
  scope?: string;
  /** scheduled、asked、settings、web、butler */
  origin: string;
  /** 秒：结束时间，没结束是开始时间 */
  at: number;
  progress: { done: number; total: number; current: string };
}
export interface TidyData {
  proposals: TidyProposal[];
  /** 正在整理时有 */
  running: { done: number; total: number } | null;
  updated_at: number;
  /** T884：最近一次整理；旧版 Covey 不带 */
  last_run?: TidyLastRun;
}
/** GET /api/tidy：sync_state 里 name='tidy' 的 data；没收到过是 null */
export type TidyResponse = TidyData | null;
/** outbox kind=tidy_decide 的 payload：不带 topic_key */
export interface TidyDecidePayload {
  proposal: string;
  choice: 'ok' | 'decline';
}

/* ---- v34：到点回来看、代发草稿、完成标准与改动、要你处理的权威计数 ---- */
export interface TopicRevisitCheckLast {
  at: number;
  found: string;
  said: string;
}
export interface TopicRevisitCheck {
  /** 检查间隔（分钟） */
  every: number;
  /** ok 退出码 0 满足；changed 结果变化满足 */
  when: 'ok' | 'changed';
  /** 精简后的检查命令文本 */
  run_text: string;
  /** 下一次检查时刻（秒） */
  next_at?: number;
  /** 已检查次数 */
  runs: number;
  /** 连续出错次数 */
  errors: number;
  /** 最近一次检查结果 */
  last?: TopicRevisitCheckLast;
}
export interface TopicRevisitHit {
  at?: number;
  why: string;
  said: string;
}
export interface TopicRevisit {
  /** 约好的时刻（秒） */
  at: number;
  /** 到点要看什么（一句话） */
  what: string;
  /** 原始回看说明（仅在 what 拼接了条件/提示尾巴时另带） */
  look?: string;
  /** 第几轮连续回看（>=1） */
  round?: number;
  /** 条件回看检查详情 */
  check?: TopicRevisitCheck;
  /** 条件回看命中或报错停止的记录 */
  hit?: TopicRevisitHit;
  /** 条件检查未生效时的说明 */
  note?: string;
  /** v35：这条预约是几点约下的（秒，带小数）；「取消」带上它，Covey 只取消同一条，换了新的不误删。旧 Covey 没有，就不画「取消」 */
  set_at?: number;
  /** v35：Covey 已经排出回看那一轮、正在回看（这时取消不了） */
  running?: boolean;
}
/* ---- v77：本机长命令（covey bg）展示与「停掉」操作 ---- */
export interface BgLogActivity {
  exists: boolean;
  size_bytes?: number;
  /** 最后写入时刻（秒），前端用当前时刻算距今多久 */
  mtime?: number;
}
export type BgCommandKind = 'managed' | 'watch';
export type BgCommandState = 'running' | 'exited' | 'abnormal' | 'stopped';
export interface TopicBgCommand {
  id: string;
  kind: BgCommandKind;
  label: string;
  command: string;
  log_path: string;
  log_activity: BgLogActivity;
  started_at: number;
  ended_at?: number;
  state: BgCommandState;
  rc?: number;
  end_reason?: string;
  /** 超时巡检提醒周期（秒，仅配置且 >0 时带） */
  timeout_hook_seconds?: number;
  /** 已触发超时巡检提醒次数 */
  hook_count?: number;
  /** 最近一次超时巡检提醒时刻（秒） */
  last_hook_at?: number;
  /** 下一次超时巡检提醒时刻（秒） */
  hook_due_at?: number;
  /** 只有 managed 且 running 为 true；外部 watch 进程恒为 false */
  can_stop: boolean;
}
export interface TopicBoundSchedule {
  id: string;
  title: string;
  rule_text: string;
  enabled: boolean;
  next_at: number | null;
  running?: boolean;
  paused_why?: string;
}
export interface BgStopPayload {
  bg_id: string;
}
/** v79：代发草稿在网页上可见的状态（兼容旧 Covey 推来的 waiting / failed） */
export const OWNER_SEND_STATES = ['drafted', 'choose', 'unsent', 'sending', 'uncertain'] as const;
export type OwnerSendState = (typeof OWNER_SEND_STATES)[number] | 'waiting' | 'failed';
/** v79：网页确认代发草稿的 4 个动作：发送（可改正文）、不发送、选收件人、先问一句 */
export const OWNER_SEND_ACTIONS = ['send', 'drop', 'pick', 'ask'] as const;
export type OwnerSendAction = (typeof OWNER_SEND_ACTIONS)[number];
/** v79：代发草稿正文上限与候选人数上限（与 Covey core/owner_send.py TEXT_LIMIT、cards/owner_send.py PICKS 对齐） */
export const OWNER_SEND_TEXT_MAX = 4000;
export const OWNER_SEND_PICKS_MAX = 5;
export interface OwnerSendRecipient {
  name?: string;
  department?: string;
  email?: string;
}
export interface OwnerSendCandidate {
  index: number;
  name: string;
  department?: string;
  email?: string;
}
export interface OwnerSendDraft {
  id: string;
  /** 发给谁（名字或群名，给人看的） */
  to: string;
  /** 草稿状态：v79 为 drafted / choose / unsent / sending / uncertain；旧版 Covey 兼容 waiting / failed */
  state: OwnerSendState | string;
  /** 正文开头（兼容老网页只读摘要） */
  preview: string;
  created_at: number | null;
  /** 打开飞书里那张草稿卡的链接（拿得到才有，兼容老网页） */
  link?: string;
  /** v79：收件会话类型（私聊或群聊） */
  to_kind?: 'p2p' | 'group';
  /** v79：已解析出的收件人详情 */
  recipient?: OwnerSendRecipient;
  /** v79：为什么以用户身份发这条消息 */
  why?: string;
  /** v79：完整正文（便于网页审阅与编辑） */
  text?: string;
  /** v79：正文校验摘要（12 位十六进制），send 时核对防覆盖 */
  digest?: string;
  /** v79：发送失败（unsent）或结果不确定（uncertain）的原因 */
  reason?: string;
  /** v79：choose 态下的多候选收件人列表 */
  candidates?: OwnerSendCandidate[];
  /** v79：正文里未填的占位符列表 */
  placeholders?: string[];
  /** v79：最近更新时刻（秒） */
  updated_at?: number | null;
  /** v95：收件会话和收件人在平台上的编号（解析出收件人后才有）：聊天区拿它和当前会话的编号比，在会话里就地提示这条草稿 */
  target_chat_id?: string;
  target_open_id?: string;
}
/** v79：outbox kind=owner_send_act 的 payload（要 topic_key、不带 project_key） */
export interface OwnerSendActPayload {
  draft_id: string;
  action: OwnerSendAction;
  /** action=send：修改后的正文（可选，省略则按草稿原文发出，≤4000 字） */
  text?: string;
  /** action=send：页面读取草稿时的 12 位正文摘要，防覆盖已被话题更新的草稿 */
  digest?: string;
  /** action=pick：choose 态下选中的候选人下标（0 起） */
  pick?: number;
  /** action=ask：先问来源话题一句的内容 */
  words?: string;
}
export interface TurnCriterion {
  item: string;
  state: string;
  evidence?: string;
}
export interface TurnDelivery {
  commit?: string;
  deployed?: string;
  verified?: string;
}
/** v34：Covey 算好的要你处理（core/board_read.py Asks.counts），网页有它就以它为准 */
export interface SettingsAsks {
  waiting: number;
  stopped: number;
  stuck: number;
  /** 算的时刻（秒） */
  at?: number;
  /** v108：按 owner_ledger 排好的等你话题键顺序，供快捷跳转复用；旧后端省略 */
  waiting_keys?: string[];
  /** v108：waiting_keys 超过 500 条上限被截断时置 true，避免静默丢项 */
  waiting_keys_truncated?: boolean;
}
/** v34：撤销刚记下的一条记忆（同答案卡上的「不对」）；topic_key 是那一轮所在的话题 */
export interface MemoryUndoPayload {
  job_id: string;
  entry_id: string;
}

/* ---------- 主记忆（v37，设置条目 key memory；Covey 的 app/web/web_memory.py view） ---------- */

/** 一条主记忆：原则、知识条目，或作为“它总结的”带进下一轮的候选 */
export interface MainMemoryEntry {
  /** principle:<id>、knowledge:<id>、candidate:<id>；改、删都用它 */
  key: string;
  kind: 'principle' | 'knowledge' | 'candidate';
  text: string;
  /** owner 你说的，lead 它总结的 */
  by: 'owner' | 'lead';
  pinned: boolean;
  /** 只有原则能标常驻 */
  pinnable: boolean;
  /** 原则、知识条目能改正文；候选不能 */
  editable: boolean;
  /** 下一轮带不带（放不下的是 false） */
  carried: boolean;
  /** 这一条占的额度（算在这一组的上限里：正文加编号、标注） */
  chars: number;
  /** 正文自己的字数（和编辑框里数的一样）；旧版 Covey 不推，页面按 text 数 */
  size?: number;
  /** 从哪句话学来的：用户的原话（自动学习才有），没有是空串 */
  quote?: string;
  /** 在哪个话题写的（T83；晚间候选转正是几个话题），说不清是空串 */
  topic?: string;
  /** 记下的时刻（秒） */
  at: number;
  /** 从哪来：网页上记的、管家记的、自动学习记的、话题 T83 里记的、设置卡里升为全局的、晚间候选里记下的；说不清是空串 */
  origin: string;
  /** 原则在网页上改过的时刻（ISO），没改过是空串 */
  edited: string;
  /** 知识条目的种类（decision、practice、pitfall、fact、question）和原因 */
  knowledge_kind?: string;
  why?: string;
}

export interface MainMemoryGroup {
  scope: 'global' | 'workspace';
  /** 全局是空串 */
  workspace: string;
  title: string;
  /** 下一轮这一组用了多少字、上限、放不下几条 */
  used: number;
  limit: number;
  left: number;
  /** 常驻的在前，再新的在前 */
  entries: MainMemoryEntry[];
}

/** 开着的候选（开了 COVEY_MEMORY_LEARN）：记下就成原则，不用就不再提 */
export interface MainMemoryCandidate {
  key: string;
  text: string;
  /** 空串是全局 */
  workspace: string;
  /** 已作为“它总结的”带进下一轮 */
  carried: boolean;
  at: number;
  /** 上次记下没成功的原因（比如这一组满了） */
  error: string;
  from: string;
}

/** 某个工作区下一轮实际带上的记忆那一段 */
export interface MainMemoryPreview {
  count: number;
  chars: number;
  left: number;
  text: string;
}

export interface MainMemoryData {
  /** false：记忆关着，页面收起这一页 */
  on: boolean;
  knowledge?: boolean;
  learn?: boolean;
  limits?: { text: number; group: number; pinned: number; global: number; workspace: number };
  kinds?: { value: string; text: string }[];
  default?: string;
  workspaces?: string[];
  groups?: MainMemoryGroup[];
  candidates?: MainMemoryCandidate[];
  previews?: Record<string, MainMemoryPreview>;
}

export interface MainMemoryResponse {
  rev: string;
  data: MainMemoryData;
  at: string;
}

/** outbox kind=memory_edit 的 payload（v37）：不带 topic_key、project_key */
export interface MemoryEditPayload {
  action: 'add' | 'edit' | 'pin' | 'unpin' | 'delete' | 'keep' | 'drop';
  key?: string;
  what?: 'principle' | 'knowledge';
  scope?: 'global' | 'workspace';
  workspace?: string;
  text?: string;
  /** 改之前看到的正文：Covey 核对，对不上就不覆盖 */
  base?: string;
  knowledge_kind?: string;
  why?: string;
}

/* v39：版本与更新（设置条目 key upgrade）。只有配了升级器的 Covey 才推，同时 settings.ops 里才有 upgrade */
/** 网页工作台：kind 是怎么部署的；current 已是 latest 那一版；manual 不是部署脚本建的，升级不动它 */
export interface UpgradeWeb {
  kind: 'selfhost' | 'miaoda' | string;
  current: boolean;
  manual: boolean;
}
/** 一个新提交：repo 是仓库目录名（covey、covey-internal），at 秒 */
export interface UpgradeChange {
  repo: string;
  sha: string;
  subject: string;
  at: number;
}
/** 正在跑的升级：started_at 秒，log 是升级输出的文件（Covey 那台机器上的路径） */
export interface UpgradeRunning {
  op_id: string;
  started_at: number;
  log: string;
}
/** 正式版本条目（v71）：版本标签、发布日期、摘要标题、中文亮点与升级注意 */
export interface UpgradeRelease {
  version: string;
  date: string;
  title: string;
  highlights: string[];
  breaking?: string[];
}
/** 结构化拦下项：状态检查或预检未通过时逐条展示在网页上 */
export interface UpgradeBlocker {
  code: string;
  title: string;
  detail?: string;
  action?: string;
}
/** 上一次从网页点的升级：done 全好；partial Bridge 升好了、网页没更新上；failed 没升成。tail 是升级输出最后几行 */
export interface UpgradeLast {
  state: 'done' | 'partial' | 'failed' | string;
  message: string;
  at: number;
  release?: string;
  version?: string;
  log?: string;
  tail?: string[];
  blockers?: UpgradeBlocker[];
}
export interface UpgradeData {
  /** Bridge 现在跑的 release */
  live: string;
  /** 升级会部署的 release；没查过、查不到是空串 */
  latest: string;
  /** v71：现网语义化版本号（如 v0.2.0 或 v0.2.0+dev.7512d750）；旧 Covey 或无标签时省略/空串 */
  live_version?: string;
  /** v71：目标语义化版本号（如 v0.3.0） */
  latest_version?: string;
  /** v71：当前更新通道（stable 正式版 / master 或 main 开发版） */
  channel?: string;
  /** v71：本次升级跨越的正式版本发布说明（最新在前，至多 8 条） */
  releases?: UpgradeRelease[];
  /** 升级会换东西（Bridge 或网页） */
  available: boolean;
  /** Bridge 会换 */
  bridge: boolean;
  /** null：没有网页工作台 */
  web: UpgradeWeb | null;
  /** 新提交数（两个库合计） */
  count: number;
  /** 全量核心改动数（在 changes 截断为 20 条前统计）；旧版 Bridge 未推送时省略 */
  core_count?: number;
  /** 全量扩展改动数（在 changes 截断为 20 条前统计）；旧版 Bridge 未推送时省略 */
  ext_count?: number;
  /** 全量网页工作台改动数（在 changes 截断为 20 条前统计）；旧版 Bridge 未推送时省略 */
  web_count?: number;
  /** 最新的至多 20 个，新的在前 */
  changes: UpgradeChange[];
  /** 上次检查的时刻，秒；0 没查过 */
  checked_at: number;
  checking: boolean;
  /** 上次查失败的原因 */
  error: string;
  /** 现在不能升级的原因；空串能升级 */
  blocked: string;
  /** 结构化拦下项列表；有值时网页按清单渲染 */
  blockers?: UpgradeBlocker[];
  running: UpgradeRunning | null;
  last: UpgradeLast | null;
  /** v92：交付进度（Covey 的 core/delivery_pipeline.py）；旧 Covey 没有 */
  pipeline?: DeliveryPipeline;
}
/* v92：交付进度。改动从合入到本机 Bridge 和网页生效走到哪一步，Bridge 和网页是不是同一版；Covey 只读本机文件和本地 git 算出来，
 * 维护者（跑自动上线的机器）的段是 land、test、bridge、web、soak，同事机是 ready、bridge、web。整份不超过 PIPELINE_MAX_BYTES */
export const PIPELINE_MAX_BYTES = 16 * 1024;
/** 一段的状态：idle 没有动静、waiting 排着、doing 在做、done 做完、failed 停住、skipped 不适用 */
export type PipelineState = 'idle' | 'waiting' | 'doing' | 'done' | 'failed' | 'skipped';
/** 自动上线一轮里的一步（test 段的 steps） */
export interface PipelineStep {
  key: string;
  label: string;
  state: PipelineState | string;
  detail: string;
}
export interface PipelineStage {
  key: 'land' | 'test' | 'bridge' | 'web' | 'soak' | 'ready' | string;
  label: string;
  state: PipelineState | string;
  detail: string;
  /** land：整批测试中的分支 */
  batch?: string[];
  /** test：带扩展核心测试是「按改动选测」还是「全量」，为什么；这一轮跳过了什么；这一轮的目标核心提交；每一步 */
  scope?: string;
  scope_why?: string;
  skipped?: { what: string; why: string }[];
  skipped_more?: number;
  core?: string;
  steps?: PipelineStep[];
  /** bridge：现网 release */
  release?: string;
  /** soak：现网从什么时候跑起（秒）、跑满几小时到什么时候可以切 stable */
  since?: number;
  ends_at?: number;
  hours?: number;
}
/** Bridge 和网页的五种关系（加上还不知道）：已对齐、发布中、待妙搭审批、网页滞后、需刷新旧标签页 */
export type AlignState = 'aligned' | 'publishing' | 'approval' | 'web_behind' | 'stale_tabs' | 'unknown';
export interface PipelineAlign {
  state: AlignState | string;
  label: string;
  detail: string;
  /** 比的两个提交（12 位）：Bridge 跑的核心、网页构建用的核心（不知道是空串） */
  bridge: string;
  web: string;
  stale_tabs?: number;
  approval_url?: string;
}
/** 排队等自动上线的一批 */
export interface PipelineQueued {
  commit: string;
  batch: string;
  at: string;
}
/** 最近合入的一份：交上来的提交 handed、合进主干后的 commit（都是 12 位），它现在到哪了（stage、words） */
export interface PipelineLanded {
  name: string;
  handed: string;
  commit: string;
  state: string;
  stage?: string;
  words?: string;
}
export interface DeliveryPipeline {
  v: number;
  role: 'maintainer' | 'member' | string;
  live: { core: string; ext: string; release: string };
  stages: PipelineStage[];
  align: PipelineAlign | null;
  queue?: PipelineQueued[];
  queue_more?: number;
  landed?: PipelineLanded[];
  landed_more?: number;
}
/** GET /api/upgrade：sync_state 里 name='upgrade' 的那一行；Covey 没推过是 null */
export interface UpgradeResponse {
  rev: string;
  data: UpgradeData;
  at: string;
}
/** outbox kind=upgrade 的 payload（v39）：不带 topic_key、project_key。check 马上查一次；run 查过再在独立进程里开始升级 */
export const UPGRADE_ACTIONS = ['check', 'run'] as const;
export type UpgradeAction = (typeof UPGRADE_ACTIONS)[number];
export interface UpgradePayload {
  action: UpgradeAction;
}

/* v42：账号与额度（设置条目 key quota）。Covey 有额度来源（<状态目录>/quota/ 里有快照）才推，同时 settings.ops 里才有 quota_refresh；
 * 来源都没了推一次 sources: []，页面收起这一页。Covey 的 app/web/web_quota.py 的 view 是它的出处 */
export const QUOTA_STATES = ['ok', 'spent', 'cooling', 'paused', 'login_required', 'expired', 'unknown'] as const;
export type QuotaState = (typeof QUOTA_STATES)[number];
export const QUOTA_KINDS = ['agy', 'gateway', 'command', 'url'] as const;
export type QuotaKind = (typeof QUOTA_KINDS)[number];
/** v84：来源最近一次读取的结果 */
export const QUOTA_STATUSES = ['ok', 'degraded', 'error'] as const;
export type QuotaStatus = (typeof QUOTA_STATUSES)[number];
/** v109：账号池当前的选号模式（自动、手动指定、锁定只用） */
export const QUOTA_MODES = ['auto', 'manual', 'locked'] as const;
export type QuotaMode = (typeof QUOTA_MODES)[number];
/** v109：账号池支持的手动操作（设为在用、停用、恢复、只用这个号、回到自动、单号查额度） */
export const QUOTA_ACTIONS = ['use', 'pause', 'resume', 'only', 'auto', 'probe'] as const;
export type QuotaAction = (typeof QUOTA_ACTIONS)[number];
/** v109：自动选号规则（重置时间最近、按名单顺序） */
export const QUOTA_SWITCH_RULES = ['reset', 'order'] as const;
export type QuotaSwitchRule = (typeof QUOTA_SWITCH_RULES)[number];
/** v109：某一组手动指定的记录 */
export interface QuotaManual {
  to: string;
  at: number;
  move: boolean;
}
/** v109：某一组最近一次换号的记录 */
export interface QuotaSwitch {
  at: number;
  from: string;
  to: string;
  why: string;
}
/** v109：发件 quota_account 的载荷（不带 topic_key、project_key） */
export interface QuotaAccountPayload {
  source: string;
  action: QuotaAction;
  /** action 为 use / pause / resume / only / probe 时必填；auto 时不传 */
  name?: string;
  /** 仅 action 为 use 时可选：要切换的模型组列表（不传默认全部组） */
  groups?: string[];
  /** 仅 action 为 use 时可选：true 交接强切（默认），false 平滑切换 */
  move?: boolean;
}
/** 一个额度窗口：kind 5h、7d、day 各是表里的一列（来源有哪几种画哪几列），other 不画；left 是剩下的比例 0~1，读不到是 null（不是 0）；时刻都是秒 */
export interface QuotaWindow {
  kind: '5h' | '7d' | 'day' | 'other';
  label: string;
  left: number | null;
  resets_at?: number;
  checked_at?: number;
  ceiling?: number;
}
/** 一个号的一个模型池：agy 是 Gemini、Claude/GPT（key gemini、3p），别的来源一个号一个池（key、label 是空串） */
export interface QuotaPool {
  key: string;
  label: string;
  /** 这一池现在在用这个号（agy 一次只用一个号，每池各有一个） */
  active: boolean;
  /** v109：这一池是否手动指定到这个号 */
  pinned?: boolean;
  /** v109：这一池当前挂着的话题数（按 sessions.json 与话题会话指针统计） */
  topics?: number;
  state: QuotaState;
  available_at: number | null;
  windows: QuotaWindow[];
}
export interface QuotaAccount {
  /** 来源给的名字 */
  name: string;
  /** 这个号登录的邮箱（agy 从自己的日志读；唯一不脱敏的文字）；没有就显示 name */
  login?: string;
  state: QuotaState;
  available_at: number | null;
  /** v109：任一模型组被手动指定到这个号 */
  pinned?: boolean;
  /** v109：这个号各模型组当前共挂着的话题数 */
  topics?: number;
  /** v109：这个号最近一次查 /usage 的时刻（秒，用于 2 分钟单号探测冷却展示） */
  probed_at?: number;
  pools: QuotaPool[];
}
export interface QuotaSource {
  id: string;
  kind: QuotaKind;
  title: string;
  /** 来源给的 https 链接，池主才有，页面上写“运维台↗” */
  link?: string;
  collected_at: number;
  ttl: number;
  /** 读数比这更早的数字变灰（秒） */
  stale_after: number;
  read_at: number;
  /** 上次读没成功，数字是更早的 */
  failing: boolean;
  /** 上次没读到时来源说的原因（“连不上：URLError”“HTTP 404”），读到了是空串；旧 Covey 不给 */
  why: string;
  /** v84：最近一次读取的结果：ok 正常；degraded 来源只给了一部分或只给了提醒（表里的数可能是上次的）；error 没读到（同 failing）。
   * 旧 Covey 不给时服务端按 failing 补 */
  status?: QuotaStatus;
  /** v84：来源附带的提醒（令牌快到期、可以激活重置卡、去控制台看），组名下一行灰字；没有是空串 */
  warning?: string;
  /** v84：表里的数是更早一次读到的，这次读取降级或失败时留下来的；数字变灰 */
  stale?: boolean;
  usable: number;
  total: number;
  next_available_at: number | null;
  /** 整体见底：能用的号每个都有一个窗口剩不到 20%，或一个都不能用 */
  low: boolean;
  /** 一个能用的号都没有、有的会自己恢复 */
  dry: boolean;
  /** 页面默认展开（Harness 的账号池，各管各的来源，或外接来源里有号要重新登录、用完） */
  expand: boolean;
  /** 这些号能不能互相顶替：false 是各管各的额度（比如每个模型一份每日额度），页面不算平均、组名旁写“N 项”；旧 Covey 不给，当 true */
  pooled?: boolean;
  /** v62：一个 Harness 自己的账号池（Covey app/account_pools.py，现在是 Antigravity 的 Google 账号）：一个号用完 Harness 自己换下一个。
   * 页面一直展开、不能折起，组名旁写“N 个号 · 用完自动切换”，用完的号不标红点（要重新登录的照标），画 5 小时和周两列。
   * 别的来源没有这个键；旧 Covey 不给时按 kind 为 agy 认（quota.ts rotatesOf） */
  rotates?: boolean;
  /** v109：账号池当前选号模式（auto / manual / locked）；只读来源不带 */
  mode?: QuotaMode;
  /** v109：这个来源支持的手动操作列表；页面据此绘制操作菜单，网关等只读来源不带或为空 */
  actions?: QuotaAction[];
  /** v109：mode 为 locked 时锁定的账号别名 */
  only?: string;
  /** v109：各模型组的手动指定记录（key 为组名，如 gemini / 3p） */
  manual?: Record<string, QuotaManual>;
  /** v109：各模型组最近一次换号记录（key 为组名，如 gemini / 3p） */
  switched?: Record<string, QuotaSwitch>;
  /** v109：自动切号规则（reset 重置时间最近 / order 名单顺序） */
  switch_rule?: QuotaSwitchRule;
  /** 要重新登录的号的显示名 */
  relogin: string[];
  accounts: QuotaAccount[];
}
export interface QuotaRefresh {
  /** 最近一次「刷新」开始的时刻，0 没点过 */
  at: number;
  busy: boolean;
  cooldown: number;
}
export interface QuotaData {
  /** 这条生成的时刻，不算进 rev */
  at: number;
  read_at: number;
  relogin: { source: string; name: string }[];
  sources: QuotaSource[];
  refresh: QuotaRefresh;
}
/** GET /api/quota：sync_state 里 name='quota' 的那一行；Covey 没推过是 null */
export interface QuotaResponse {
  rev: string;
  data: QuotaData;
  at: string;
}

/* ===== v48：周期任务（docs/web.md 数据约定 v48）。到点 Covey 自己发起一轮交给管家，由管家判断自己答、开话题、交给已有话题或专项负责人；
 * 规则的中文写法和下一次时刻在 shared/schedules.ts（两边一样算），旧 Covey 不推 schedules、ops 里没有 schedule_save 时页面不画入口 ===== */

/** 规则的种类：每天、工作日（周一到周五）、每周几、每天从 at 起每隔几小时；v63 加 check：条件满足时（每隔几分钟跑一次检查命令） */
export const SCHEDULE_EVERY = ['day', 'workday', 'week', 'hours', 'check'] as const;
export type ScheduleEvery = (typeof SCHEDULE_EVERY)[number];
/** 一条规则：时间一律按 UTC+8；days 只有 week 有（1 周一 … 7 周日，升序），别的是 []；hours 只有 hours 有（1–12），别的是 0；
 * check 的 at 是空串、minutes 是检查间隔（1–1440 分钟） */
export interface ScheduleRule {
  every: ScheduleEvery;
  /** HH:MM，两位数补零；check 是空串 */
  at: string;
  days: number[];
  hours: number;
  /** v63：只有 check 有 */
  minutes?: number;
}
/** v63：条件满足时的检查命令。run 是参数列表（不经 shell），run_text 是它照 shell 写法拼成的一行；when：ok 退出码 0 算满足，
 * changed 结果变了算满足；last 是最近一次检查（还没查过是 null） */
export interface ScheduleCheck {
  run: string[];
  run_text: string;
  when: 'ok' | 'changed';
  cwd: string;
  /** 连着出错几次（到 3 次 Covey 停用它） */
  errors: number;
  last: { at: number; found: 'met' | 'not' | 'error'; said: string } | null;
}
/** 一次到点的结果：queued 排上了还没开始、running 在跑或等你回答、done 做完了、failed 没做成、stopped 已停止、skipped 没排（why 写原因） */
export const SCHEDULE_RUN_STATES = ['queued', 'running', 'done', 'failed', 'stopped', 'skipped'] as const;
export type ScheduleRunState = (typeof SCHEDULE_RUN_STATES)[number];
export interface ScheduleRun {
  /** 本该跑的时刻（秒） */
  at: number;
  /** 真正排出去的时刻；没排是 null */
  fired_at: number | null;
  state: ScheduleRunState;
  why: string;
  /** 补跑：本该那时跑，Covey 停着 */
  late: boolean;
  /** 那之前还错过几次没补（停机期间只补最近一次） */
  missed: number;
  /** 那一轮在哪个话题（管家的是管家话题的 key）；没排是空串 */
  topic_key: string;
}
/** 旧约定（T991 第一版）的交给谁：Covey 现在总推管家，页面不画；留着让旧数据照样认 */
export interface ScheduleTarget {
  key: string;
  label: string;
  gone?: boolean;
}
export interface ScheduleItem {
  id: string;
  title: string;
  /** 要做的事和背景：到点那一轮只看得到它 */
  prompt: string;
  /** 旧约定留下的，页面不画（到点都交管家判断） */
  target?: ScheduleTarget;
  /** 形状不对时是 null（页面照写 rule_text，编辑时从默认规则起） */
  rule: ScheduleRule | null;
  rule_text: string;
  /** v63：条件满足时的检查命令（rule.every 是 check 才有） */
  check?: ScheduleCheck;
  enabled: boolean;
  /** 静默运行：不发到点提醒与常规完成通知，仅异常、待答问题或检查点显式提醒时通知飞书（旧记录缺省视为 false） */
  quiet?: boolean;
  /** 不是用户停的原因，用户停的是空串 */
  paused_why: string;
  /** 下一次（秒）；停着是 null */
  next_at: number | null;
  /** 上一次排出去的那一轮（或管家从它交出去的那一轮）还没结束 */
  running: boolean;
  created_at: number;
  updated_at: number;
  /** web、butler */
  created_by: string;
  /** 最近几次，新的在前 */
  runs: ScheduleRun[];
}
export interface ScheduleLimits {
  title: number;
  prompt: number;
  count: number;
  hours_max: number;
  /** v63：Covey 开着条件检查（COVEY_REVISIT_CHECKS），表单能选“条件满足时” */
  check?: boolean;
}
/** settings 条目 schedules：on 为 false（COVEY_SCHEDULES=0）时页面不画入口。一条都没有、也从没推过时 Covey 不推这个条目，
 * 页面照空列表画（limits 用 shared/schedules.ts 的 SCHEDULE_LIMITS）。表单不问交给谁：到点由管家判断 */
export interface SchedulesData {
  on: boolean;
  limits: ScheduleLimits;
  /** 开着的按下一次先后，停着的在后 */
  items: ScheduleItem[];
}
/** GET /api/schedules：sync_state 里 name='schedules' 的那一行；Covey 没推过是 null（页面当一条都没有） */
export interface SchedulesResponse {
  rev: string;
  data: SchedulesData;
  at: string;
}

/* ===== v94：网页签（docs/web.md 数据约定 v94，docs/browser.md 网页签） ===== */
/** 网页签的驾驶权四态：你在看、它在操作、请你接手、你在操作 */
export const BROWSER_CONTROLS = ['watching', 'agent', 'need_human', 'human'] as const;
export type BrowserControl = (typeof BROWSER_CONTROLS)[number];
/** 页面上等用户的请求：handoff 请人接手（扫码、验证码），confirm 改数据前确认（提交、发送、审批） */
export interface BrowserRequest {
  id: string;
  kind: 'handoff' | 'confirm';
  reason: string;
}
/** 看进度的最新一帧：图片按编号经 GET /api/images/:id?v=thumb 取（JPEG，约 10 分钟后过期，不属于任何一轮，不进分享导出）；
 * w、h 是页面的 CSS 尺寸，点击坐标按它换算 */
export interface BrowserFrame {
  image_id: string;
  w: number;
  h: number;
  at: number;
}
/** 一个话题在常驻浏览器里的页面 */
export interface BrowserSession {
  topic_key: string;
  url: string;
  title: string;
  control: BrowserControl;
  /** 底层的驾驶权：free 没人、harness、human */
  drive: 'free' | 'harness' | 'human';
  requests: BrowserRequest[];
  /** 最早的那个等用户的请求，没有是 null */
  request: BrowserRequest | null;
  /** 用户拿着页面闲置太久，提醒过一次；returns_in 是还剩几秒自动还回 */
  warned: boolean;
  returns_in: number | null;
  /** 直连实时通道的一次性令牌：ws://127.0.0.1:<port>/live?ticket=<ticket>，用过一次或过期就作废；连上后通道自己发下一次重连用的令牌 */
  ticket: string;
  ticket_expires_at: number;
  /** 此刻连着直连实时通道的网页签个数 */
  viewers: number;
  /** 有网页签在看进度（browser_op watch 续约中），frame 会跟着页面变化更新 */
  watched: boolean;
  frame: BrowserFrame | null;
}
export interface BrowserLive {
  /** 开发机上只听 127.0.0.1 的端口；0 是没在监听 */
  port: number;
  on: boolean;
  /** 开发机的主机名，ssh 是一行可复制的端口转发命令（主机名换成你 ssh 配置里的别名也行） */
  host: string;
  ssh: string;
  /** 令牌认的网页来源（网页地址和同步地址） */
  origins: string[];
}
export interface BrowserData {
  /** 常驻浏览器在不在跑 */
  on: boolean;
  sessions: BrowserSession[];
  live: BrowserLive | null;
}
/** GET /api/browser：sync_state 里 name='browser' 的那一行；Covey 没推过是 null */
export interface BrowserResponse {
  rev: string;
  data: BrowserData;
  at: string;
}
/** browser_op 的 payload（v94）：watch 看进度续约（约 60 秒，页面开着网页签时每 30 秒发一次）；takeover 接管；release 交还（note 附言，
 * 随请人接手的结果回给 Harness）；answer 回答确认或接手请求（decision：确认请求 approve/deny，接手请求 done/deny）；input 送一串事件
 * （click、move、down、up、wheel、key、keydown、keyup、text 整段文字、cmd 编辑命令 selectAll/undo/redo/delete、go、back、forward、reload、
 * resize），takeover: true 时先接管 */
export const BROWSER_OP_ACTIONS = ['watch', 'takeover', 'release', 'answer', 'input'] as const;
export const BROWSER_INPUTS = ['click', 'move', 'down', 'up', 'wheel', 'key', 'keydown', 'keyup', 'text', 'cmd', 'go', 'back', 'forward', 'reload', 'resize'] as const;
export interface BrowserOpPayload {
  action: (typeof BROWSER_OP_ACTIONS)[number];
  note?: string;
  request?: string;
  decision?: 'approve' | 'deny' | 'done';
  events?: Array<Record<string, unknown> & { type: (typeof BROWSER_INPUTS)[number] }>;
  takeover?: boolean;
}

/* ===== v43：记忆中心与仓库（docs/web.md 数据约定 v43）。全部可选，旧 Covey 不推新键时网页行为与 v42 相同 =====
 * v45 变化：memory:index 去掉 health、imports、scopes[].rules；不再推 memory:previews、memory:import:<页>；条目去掉 carried_next；
 * memory_edit 去掉 import、ignore；TurnNote.kind 多 superseded、pending。 */

/** v43：记忆中心的类型。键见 MEMORY_KEY_RE */
export const MEMORY_KINDS = ['rule', 'decision', 'note'] as const;
export type MemoryKind = (typeof MEMORY_KINDS)[number];
export const MEMORY_SCOPES = ['global', 'project', 'topic'] as const;
export type MemoryScope = (typeof MEMORY_SCOPES)[number];
export const MEMORY_STATUS = ['active', 'pending', 'done', 'archived', 'void'] as const;
export type MemoryStatus = (typeof MEMORY_STATUS)[number];
export const MEMORY_BY = ['owner', 'lead', 'butler', 'learn', 'import', 'bridge', 'web'] as const;
export type MemoryBy = (typeof MEMORY_BY)[number];
/** 待审核的类型：learn（推断全局、放行类）、conflict（回滚冲突）、migrate（旧版迁移）、path（整理记忆给常用路径的建议，T994）、
 *  env（v53，AGENTS.md 建议：像本机环境说明的全局一条，见 MemoryReviewEnv）；旧 Covey 留下的别的类型按已过期算、不再推 */
export const MEMORY_REVIEW_TYPES = ['learn', 'conflict', 'migrate', 'path', 'env', 'archive'] as const;
export type MemoryReviewType = (typeof MEMORY_REVIEW_TYPES)[number];

export interface MemoryEntryOrigin {
  at: number;
  topic_key?: string; topic_number?: number; quote?: string;
  message_id?: string; question?: string; file?: string; harness?: string;
}
export interface MemoryEntry {
  key: string;              // ref：global:<id> / project:<pid>:<id> / topic:<tid>:<id> / decision:<pid|tid>:<id>
  code: string;             // 短码：R/D/N + 4~6 位 base32
  kind: MemoryKind;
  scope: MemoryScope;
  project_key?: string;
  topic_key?: string;
  topic_number?: number;
  title: string;            // ≤40 字
  text: string;             // rule/note ≤200 字，decision ≤600 字
  why?: string;
  status: MemoryStatus;
  said: 'owner' | 'summary';
  by: MemoryBy;
  origin: MemoryEntryOrigin;
  repos?: string[];
  device?: string;
  over_cap?: boolean;       // 规矩超出所在范围的名额：下一轮只带标题
  superseded_by?: string;
  edited?: boolean;
  rev: string;              // 条目 rev，memory_edit 的 base 用它做乐观锁
}
/** migrate：pending 里“迁移时带过来的”还没处理的条数（Bridge 新增，旧的没有这个字段就当 0）；它们不算待办，不进侧栏角标。
 *  workspace（v53，只在 memory:index.counts）：pending 里归「工作空间」的条数（path 常用路径建议 + env AGENTS.md 建议），
 *  记忆自己的角标 = pending − migrate − workspace；旧 Covey 没有就当 0 */
export interface MemoryCounts { rule: number; decision: number; note: number; pending: number; migrate?: number; workspace?: number }
export interface MemoryScopeSummary {
  key: string;              // 'global' | 'topics' | 'p:<专项 id>'
  title: string;
  counts: MemoryCounts;
  rev: string;
}
export interface MemoryReviewItem {
  key: string;
  type: MemoryReviewType;
  title: string; text: string; quote?: string;
  from?: { topic_key?: string; topic_number?: number };
  suggest: { kind: MemoryKind; scope: MemoryScope; project_key?: string; grant?: string };  // grant：放行类，涉及要用户点头的哪类事
  conflict_with?: string;
  items?: MemoryEntry[];    // 推断全局：先在原处照做的那一条；迁移项：带过来的那一条；archive（v56）：建议收起的那几条
  /** type 是 archive 且为重复或相反时：留下的那一条完整条目；旧记录或过时类不带 */
  keep?: MemoryEntry;
  /** type 是 archive 时：不含内部短码的单独理由句；旧记录不带（回退读 text） */
  why?: string;
  created_at: number;
  /** type 是 path 时（T994）：要对哪个常用路径做什么；旧 Covey 不推 */
  path?: MemoryReviewPath;
  /** type 是 env 时（v53）：AGENTS.md 建议从哪来、为什么像本机环境、写进去的那一行、要替掉的全局条目；旧 Covey 不推 */
  env?: MemoryReviewEnv;
}
/** AGENTS.md 建议（v53，Covey core/memory_gate.py local_env）：像本机环境说明（路径、工具装在哪、环境变量、端口）的全局一条，不进记忆，
 *  等用户在工作空间里写进主目录的 AGENTS.md。source：learn 记忆自己长、collect 一轮的检查点、butler 管家的 memory_save、tidy 整理记忆
 *  （这条本来在全局记忆里，采纳后那条作废）。line 是写进去的那一行（追加在「自己的约定」末尾，接管的主目录追加在文件末尾）；
 *  topic 是出处话题的 T 号。采纳：memory_edit accept 带 to: 'agents' 和 base（看预览时 AGENTS.md 的 sha，home_files.agents.sha），
 *  text 可改；「改记进记忆」：accept 带 to: 'memory'（可带 kind）；不要：reject。全部采纳不含它 */
export interface MemoryReviewEnv {
  source: 'learn' | 'collect' | 'butler' | 'tidy';
  line: string;
  why?: string;
  topic?: string;
}
/** 整理记忆给常用路径的一条建议：add 记进常用路径（几个话题用过、或写过它），note 补用途描述，remove 失效（missing）或久未用（idle）
 *  的去掉。note 是建议写成的用途（add、note），采纳前能改（accept 带 text） */
export interface MemoryReviewPath {
  op: 'add' | 'note' | 'remove';
  name: string; path: string; kind: 'git' | 'dir'; note: string;
  device?: string; topics?: number; reason?: 'missing' | 'idle';
}
export interface MemoryLogItem {
  at: number; who: string; action: string; refs: string[]; title: string;
  because?: { topic_number?: number; quote?: string };
  undo_token?: string;
  /** 整理记忆整批收起时随带当前条目快照，供网页「记录」展开逐条查看与单条放回；旧 Covey 不推 */
  items?: MemoryEntry[];
}
/** memory:index（小键） */
export interface MemoryIndex {
  on: boolean;
  version: number;          // v45 起是 45；老 Covey 还是 43
  counts: MemoryCounts;     // counts.pending 就是侧栏角标
  scopes: MemoryScopeSummary[];
  revs: Record<string, string>;   // 每个 memory:* 键 → rev；网页据此决定拉哪些键
  /** batch：一次 memory_edit batch 最多几处（T1000，记忆画布）；旧 Covey 没有，网页就一处一处发 */
  limits: { title: number; text: number; decision_text: number; batch?: number };
  /** ⌘K 搜记忆的精简标题表：[code, title, key, kind, scope]，≤2000 条，标题已截到 40 字；kind 是后加的，旧 Covey 只有前三项；
   *  scope 是 v53 加的（MemoryTitleScope：短码在哪一页打开），旧 Covey 没有就按 key 推 */
  titles: ([string, string, string] | [string, string, string, MemoryKind] | [string, string, string, MemoryKind, MemoryTitleScope])[];
}
/** ⌘K 标题表一行的范围（v53）：global 全局、topics 话题（都在设置的「记忆」）、p:<专项 id>（那个专项页的「记忆」） */
export type MemoryTitleScope = 'global' | 'topics' | `p:${string}`;
/** memory:global */
export interface MemoryGlobalData { key: 'global'; entries: MemoryEntry[]; review: MemoryReviewItem[]; log: MemoryLogItem[] }
/** memory:p:<专项 id> */
export interface MemoryProjectData { key: string; title: string; entries: MemoryEntry[] }
/** memory:topics */
export interface MemoryTopicsData {
  topics: { topic_key: string; topic_number?: number; title: string; project_key?: string; entries: MemoryEntry[] }[];
}
/** v43：memory_edit 的新 payload（带 v: 43；没有 v 的是 v37 的 MemoryEditPayload） */
export const MEMORY_EDIT_ACTIONS_V43 = [
  'add', 'edit', 'move', 'archive', 'restore', 'void', 'accept', 'reject', 'accept_all', 'reject_all',
  'keep_left', 'keep_right', 'keep_both', 'promote', 'undo', 'batch',
] as const;
/** batch 里每一处的动作（T1000 记忆画布）：记、改、删（软作废）、挪（可同时改类别和正文）、确认是你定的 */
export const MEMORY_BATCH_ACTIONS = ['add', 'edit', 'void', 'move', 'confirm'] as const;
/** batch 的一处：add 带 kind（rule、note）、scope 和 project_key/topic_key、text（不带 title，Covey 按正文起）；
 *  edit、void、move、confirm 带 key 和 base（条目 rev，逐条乐观锁）；edit 带 text 和/或 kind（只带 text 时标题跟着重起，来源、谁定的不变）；
 *  move 带去处，可同时带 kind、text；confirm: true 是顺带确认成你定的（只在用户明确这么做时带） */
export interface MemoryBatchOp {
  action: (typeof MEMORY_BATCH_ACTIONS)[number];
  key?: string; base?: string;
  kind?: 'rule' | 'note'; text?: string; title?: string; why?: string;
  scope?: MemoryScope; project_key?: string; topic_key?: string;
  confirm?: boolean;
}
export interface MemoryEditPayloadV43 {
  v: 43;
  action: (typeof MEMORY_EDIT_ACTIONS_V43)[number];
  keys: string[];           // 条目 ref / 待审核 key；accept_all/reject_all 可为空数组（= 当前全部待审核）
  title?: string;           // ≤40
  text?: string;            // ≤200；kind=decision 时 ≤600
  why?: string;             // ≤200
  kind?: MemoryKind; scope?: MemoryScope; project_key?: string; topic_key?: string;
  repos?: string[];         // ≤10 个，每个 ≤64
  undo_token?: string;      // ≤64
  base?: string;            // 条目 rev（乐观锁，不是正文）；采纳 AGENTS.md 建议（to: 'agents'）时是看预览时 AGENTS.md 的 sha
  /** v53：只在 accept 一条 AGENTS.md 建议（type env）时带：agents 写进主目录 AGENTS.md（要 base；text 可改，≤600 字），
   *  memory 改记进全局记忆（kind 可选 rule、note；整理记忆提的、原条目还在的就留在记忆里不动）；不带当 agents */
  to?: 'agents' | 'memory';
  /** action 是 batch 时：有序的改动，1–100 处（index.limits.batch）；先全量校验再落盘，一处不行整批不存，整批共用一个撤销码 */
  ops?: MemoryBatchOp[];
}

/** v43：话题带的仓库（话题条目 repos；workspace 保留只读，旧话题显示用） */
export interface TopicRepo { name: string; mode: 'read' | 'write'; worktree_tail?: string; branch?: string; rules_read: boolean }
/** v43：一轮带了几条记忆。used 是模型说用到的（code 可能是空串：旧 Bridge 只发标题），codes 是这一轮带入的全部短码；两个列表不按下标对应 */
export interface TurnMemoryUsed { code: string; title: string }
export interface TurnMemory { count: number; used: TurnMemoryUsed[]; codes: string[] }
export interface SettingsRepoItem {
  name: string; tail: string; note: string; status: 'active' | 'readonly' | 'frozen';
  write_mode: 'worktree' | 'inplace'; branch: string; rules: string[]; last_used?: number; live_topics: number;
  /** v46：git 是仓库，dir 是普通目录（原地改）；旧 Covey 不推，当 git */
  kind?: 'git' | 'dir';
  /** v46：在哪台设备上（devices.json 的别名）；本机是 ''，旧 Covey 不推 */
  device?: string;
}
export interface SettingsReposPage {
  home: { tail: string };
  items: SettingsRepoItem[];
  worktrees: { total: number; prunable: { repo: string; branch: string; tail: string; topic_number?: number; ended_at?: number }[] };
  /** v46：能在上面加路径的设备（devices.json 里有 ssh 的）；多设备没开是空 */
  devices?: { alias: string; title: string; access: 'write' | 'read' | '' }[];
}
// SettingsData.repos?: SettingsReposPage | SettingsError;（「工作区」页 workspace 保留给旧 Covey）

/* ---- v52：主目录（设置快照的 home 块 + 设置条目 home_files；Covey core/home_files.py） ---- */
/** home.json 里网页能改的几项；configured 是 home.json 在不在（接管的主目录没有时，话题不写产物目录） */
export interface HomeConfig {
  runs_template: string;
  sessions_template: string;
  cache_env: boolean;
  run_scope: 'topic_day' | 'turn';
  configured: boolean;
}
/** AGENTS.md 的标准段：version 是开始标记里的版本（旧标记没有版本是 0），intact 是标记恰好一对、能跟着升级，latest 是这个 Covey 的版本 */
export interface HomeRules { version: number; intact: boolean; latest?: number }
/** CLAUDE.md 和 AGENTS.md 的关系：same 逐字相同，symlink 是软链接，differs 不一样，absent 没有 */
export type HomeClaude = 'same' | 'symlink' | 'differs' | 'absent';
export interface HomeAgentsMeta {
  size: number; mtime: number; sha: string; rules: HomeRules | null; own_lines: number; claude: HomeClaude;
  /** 不是 UTF-8 文本时有：网页上改不了 */
  error?: string;
}
export const HOME_SWITCH_STATES = ['checked', 'queued', 'waiting', 'preparing', 'restarting', 'verifying', 'done', 'rolled_back', 'cancelled', 'timeout', 'failed'] as const;
export type HomeSwitchState = (typeof HOME_SWITCH_STATES)[number];
/** home_check 的结果（Covey core/home.py check_home）：items 按规则顺序，words 是没通过的原因；facts 只看第一层 */
export interface HomeCheck {
  ok: boolean;
  items: { key: string; ok: boolean; words: string }[];
  facts: { exists: boolean; empty: boolean; entries: number; agents: boolean; claude: boolean; seeded: boolean; git: boolean; free: number | null };
}
/** 主目录换到哪一步（v54；v52、v53 一直是 null）。checked 是 home_check 的结果（60 秒内有效）；waiting 是还在等的、重启会打断的事；
 * since 是这次切换记下的时刻，at 是最近一次换状态的时刻；error 是没换成（failed、rolled_back、timeout）或取消的原因 */
export interface HomeSwitch {
  id: string;
  state: HomeSwitchState;
  from: string; to: string; mode: 'seed' | 'adopt'; waiting: string[]; since: number; error: string;
  at?: number;
  add_rules?: boolean;
  check?: HomeCheck;
}
/** 设置快照 data.home：只放元数据，AGENTS.md 全文在 home_files */
export interface SettingsHomePage {
  path: string;
  /** seeded 是 Covey 新建，adopted 是接管 */
  kind: 'seeded' | 'adopted';
  /** 所在盘剩多少字节；读不到是 null */
  free: { bytes: number } | null;
  config: HomeConfig;
  /** 没有 AGENTS.md 是 null */
  agents: HomeAgentsMeta | null;
  /** .ignore 全文（最多 200 行，lines 是总行数）；没有是 null */
  ignore: { sha: string; text: string; lines: number } | null;
  /** .skills 下有 SKILL.md 的目录，最多两层、60 项；desc 是 description 的前 30 个字 */
  skills: { name: string; desc: string; depth: 1 | 2 }[];
  switch: HomeSwitch | null;
  /** edit：主目录在、Covey 能写（网页能改文件）；switch：能在网页上换主目录（v54：Covey 服务托管、清单里有 --workdir 时为 true） */
  can: { switch: boolean; edit: boolean };
}
export const HOME_FILES = ['AGENTS.md', '.ignore'] as const;
export type HomeFile = (typeof HOME_FILES)[number];
export interface HomeSnapshot { name: string; at: number; size: number }
/** log.jsonl 的一行：op 是 save 或 restore，snapshot 是写前存的那一份（没存是空串），claude 是 CLAUDE.md 之后的样子 */
export interface HomeFileLog {
  at: number; file: HomeFile; from_sha: string; to_sha: string; by: 'web'; op: 'save' | 'restore';
  snapshot: string; claude: HomeClaude | ''; added: number; removed: number; from_snapshot?: string;
}
/** 上一次保存或换回的结果（op 是那次操作的 op_id）：conflict 时 sha 是磁盘上的，磁盘全文在 agents（AGENTS.md）或设置快照的 home.ignore（.ignore） */
export interface HomeFileResult {
  op: string; file: string; ok: boolean; conflict: boolean; sha: string; claude: HomeClaude | ''; message: string; at: number;
}
/** 设置条目 home_files（GET /api/home-files）：内容哈希变了才推 */
export interface HomeFiles {
  /** own 是标准段后面「自己的约定」，标记不是恰好一对时是 null；没有 AGENTS.md 时 agents 是 null */
  agents?: { sha: string; text: string; own: string | null; error?: string } | null;
  snapshots?: Partial<Record<HomeFile, HomeSnapshot[]>>;
  history?: HomeFileLog[];
  /** repo_rules_peek 读过的本机仓库（常用路径的名字 → 前 60 行），最多 20 个 */
  peek?: Record<string, { file: string; sha: string; head: string; lines: number; at: number; cut?: boolean }>;
  /** v55：home_snapshot_peek 读过的快照全文（键是 "<文件>/<快照名>"），最多 3 份，Covey 重启就清空；旧 Covey 没有 */
  shots?: Record<string, HomeShot>;
  result?: HomeFileResult;
  /** v57：管家、负责人的规则和「我的追加」，以及每种角色一轮带多少字；旧 Covey 没有 */
  roles?: RoleRules;
}
/** v57：有「我的追加」的两种角色 */
export const RULE_ROLES = ['butler', 'lead'] as const;
export type RuleRole = (typeof RULE_ROLES)[number];
/** v57：一个角色的规则。default 是随 Covey 版本的默认规则（只读）；added 是用户追加的（sha 是正文的 sha256，没有追加是空串；
 * said 是这一轮实际多带的字数，含标题行，没有是 0；head 是有追加时正文之外多带的字数，页面算草稿字数用）；
 * history 是每次改之前存的一份，最新在前，最多 20 份 */
export interface RoleRuleBlock {
  default: { text: string; chars: number };
  added: { text: string; chars: number; sha: string; said: number; head: number };
  history: { name: string; at: number; chars: number; text: string }[];
}
/** v57：一轮规则里的一层。kind：covey 是 Covey 定的（只读），home 是主目录 AGENTS.md，role 是角色默认规则（只读），mine 是我的追加，
 * memory 是记忆里的规矩；chars 读不到是 null */
export type RuleLayerKind = 'covey' | 'home' | 'role' | 'mine' | 'memory';
export interface RuleLayer { key: string; label: string; kind: RuleLayerKind; chars: number | null; note: string }
/** v57：管家、负责人、话题的一轮各带多少字（约数：不含用户这条消息这类每轮不同的，left_out 写着） */
export interface RuleTurn { role: RuleRole | 'topic'; label: string; total: number; layers: RuleLayer[]; left_out: string }
export interface RoleRules { limit: number; butler: RoleRuleBlock; lead: RoleRuleBlock; turns: RuleTurn[] }
/** v55：一份快照的全文（最多 256 KB，cut 是还有没读的） */
export interface HomeShot { file: HomeFile; name: string; sha: string; text: string; size: number; at: number; cut?: boolean }
export interface HomeFilesResponse {
  rev: string;
  data: HomeFiles;
  at: string;
}
/** settings 的 v52 payload（what 之外的字段） */
export interface HomeConfigPayload { runs_template?: string; sessions_template?: string; cache_env?: boolean; run_scope?: 'topic_day' | 'turn' }
/** base_sha 是打开时的哈希（文件不存在是空串）；Covey 新建的主目录的 AGENTS.md 只带 own，接管的带 text（整份），.ignore 带 text */
export interface HomeFileSavePayload { file: HomeFile; base_sha: string; own?: string; text?: string }
export interface HomeFileRestorePayload { file: HomeFile; snapshot: string; base_sha: string }
export interface RepoRulesPeekPayload { name: string }
/** settings 的 v55 payload：读一份快照的全文（历史里对比用），什么都不改 */
export interface HomeSnapshotPeekPayload { file: HomeFile; snapshot: string }
/** settings 的 v57 payload：base_sha 是页面读到的追加的 sha256（没有追加是空串），磁盘上的不一样就不写；text 空串等于清空；
 * name 是 roles.<角色>.history 里的一份 */
export interface RoleRuleSavePayload { role: RuleRole; text: string; base_sha: string }
export interface RoleRuleResetPayload { role: RuleRole; base_sha: string }
export interface RoleRuleRestorePayload { role: RuleRole; name: string; base_sha: string }
/** settings 的 v54 payload：home_check 只读检查一个路径；home_set 记下切换（seed 是 Covey 新建，adopt 是接管；add_rules 只对接管有用：
 * 在 AGENTS.md 开头加 Covey 标准段，加之前先存快照；config 是顺手改的产物目录设置），回执后 Covey 等到没有会被打断的任务再重启；
 * home_switch_cancel 取消还在排队或等待的切换，对已结束的切换是收起横幅 */
export interface HomeCheckPayload { path: string }
export interface HomeSetPayload { path: string; mode: 'seed' | 'adopt'; add_rules?: boolean; config?: HomeConfigPayload }
export interface HomeSwitchCancelPayload { id: string }
/** v43（WEB 包加）：GET /api/memory?key=<memory:* 键> 的响应，sync_state 里那一行（rev 是 Covey 给的内容哈希）；没推过是 null */
export interface MemoryKeyResponse<T = unknown> {
  rev: string;
  data: T;
  at: string;
}

/* ---- v80：网页设置「插件中心」紧凑状态快照与按需回执协议 ---- */
export const PLUGIN_RUN_STATUSES = [
  'running', 'stopped', 'starting', 'needs_setup', 'disabled', 'error', 'error_paused', 'incompatible',
] as const;
export type PluginRunStatus = (typeof PLUGIN_RUN_STATUSES)[number];

export const PLUGIN_AUTH_STATES = [
  'none', 'signed_in', 'signed_out', 'pending', 'expired', 'error', 'unknown',
] as const;
export type PluginAuthState = (typeof PLUGIN_AUTH_STATES)[number];

export type PluginSource = 'builtin' | 'official' | 'private' | 'local';
export type PluginCapability = 'channel' | 'connector' | 'declarative' | 'core_hook' | 'environment_adapter' | 'acp_agent' | 'quota_source' | 'workbench' | 'model_gateway' | 'background_monitor';
export type PluginCategory = 'channel' | 'connector' | 'tool' | 'agent';
export type PluginUpgradeState = 'available' | 'needs_permission' | 'waiting_idle' | 'skipped' | 'failed';

export const PLUGIN_WORKBENCH_TEMPLATES = [
  'im_chat', 'inbox_source', 'external_link', 'list_detail', 'dashboard',
] as const;
export type PluginWorkbenchTemplate = (typeof PLUGIN_WORKBENCH_TEMPLATES)[number];

export const PLUGIN_WORKBENCH_ICONS = [
  'message-square', 'message-circle', 'mail', 'calendar', 'check-square', 'bell', 'rss', 'inbox',
  'code', 'git-pull-request', 'activity', 'file-text', 'users', 'wrench', 'compass', 'layout-grid',
  'globe', 'terminal', 'database', 'folder', 'bookmark', 'search', 'clock', 'external-link',
] as const;
export type PluginWorkbenchIcon = (typeof PLUGIN_WORKBENCH_ICONS)[number];

export type PluginWorkbenchBadgeTone = 'neutral' | 'accent' | 'wait' | 'fail';

export interface PluginWorkbenchBadge {
  text?: string;
  tone?: PluginWorkbenchBadgeTone;
}

export interface PluginDirtyLogItem {
  rev: number;
  chats?: string[];
  all?: boolean;
}

export interface PluginWorkbenchEntry {
  entry_id: string;
  title: string;
  short_title: string;
  icon: PluginWorkbenchIcon;
  template: PluginWorkbenchTemplate;
  badge_mode?: 'none' | 'dot' | 'count' | 'dot_or_count';
  capabilities: Record<string, boolean>;
  open_external_label?: string;
  external_url?: string;
  description?: string;
  badge?: PluginWorkbenchBadge;
  dirty_rev?: number;
  badge_rev?: number;
  dirty_log?: PluginDirtyLogItem[];
}

export interface PluginSettingsPageEntry {
  id: string;
  title: string;
  icon: PluginWorkbenchIcon;
  description?: string;
  replaces?: '' | 'proxy';
  route?: string;
}

export interface PluginConfirmOffMeta {
  text: string;
  confirm_label?: string;
  cancel_label?: string;
}

export interface PluginModelBinding {
  harness?: string;
  provider?: string;
  model?: string;
  effort?: string;
}

export interface PluginSettingsFieldItem {
  key: string;
  label: string;
  description?: string;
  type: 'boolean' | 'model_binding' | 'select' | 'text' | 'status';
  value?: unknown;
  action_id?: string;
  options?: Array<{ value: string; label: string }>;
  placeholder?: string;
  confirm_off?: PluginConfirmOffMeta;
  tone?: 'done' | 'run' | 'wait' | 'fail' | 'stop';
  status_text?: string;
  /** status 行可带的链接：https，或本机回环地址（只在网页也从本机打开时能点，见 plugins.ts statusLinkHref） */
  link_url?: string;
  /** status 行可带的一键复制命令文本：前端以等宽自动折行盒展示并配复制按钮 */
  copy_text?: string;
  /** status 行复制按钮文案（默认「复制命令」） */
  copy_label?: string;
  button_label?: string;
  button_action_id?: string;
  disabled?: boolean;
}

export interface PluginRemoteListAddOption {
  key: string;
  label: string;
  default?: boolean;
}

export interface PluginRemoteListItem {
  id: string;
  title: string;
  subtitle?: string;
  badge?: string;
  paused?: boolean;
  can_pause?: boolean;
  can_remove?: boolean;
  remove_confirm?: string;
}

export interface PluginRemoteListCandidate {
  id: string;
  title: string;
  subtitle?: string;
  badge?: string;
  added?: boolean;
  payload?: Record<string, unknown>;
}

export interface PluginManagedListField {
  name: string;
  label: string;
  type?: 'text' | 'select';
  placeholder?: string;
  required?: boolean;
  value?: string;
  options?: Array<{ value: string; label: string }>;
}

export interface PluginManagedListAddSpec {
  action_id: string;
  submit_label?: string;
  fields: PluginManagedListField[];
}

export interface PluginManagedListAction {
  action_id: string;
  label: string;
  danger?: boolean;
  confirm_text?: string;
  submit_label?: string;
  fields?: PluginManagedListField[];
}

export interface PluginManagedListItem {
  id: string;
  title: string;
  subtitle?: string;
  badge?: string;
  tone?: 'ok' | 'done' | 'run' | 'wait' | 'warn' | 'fail' | 'stop';
  link_url?: string;
  link_label?: string;
  actions?: PluginManagedListAction[];
}

export interface PluginSettingsSection {
  id: string;
  kind: 'notice' | 'fields' | 'remote_list' | 'managed_list';
  title?: string;
  description?: string;
  tone?: 'info' | 'warn' | 'fail';
  text?: string;
  fields?: PluginSettingsFieldItem[];
  search_placeholder?: string;
  empty_text?: string;
  search_action_id?: string;
  add_action_id?: string;
  pause_action_id?: string;
  resume_action_id?: string;
  remove_action_id?: string;
  add_options?: PluginRemoteListAddOption[];
  add?: PluginManagedListAddSpec;
  items?: Array<PluginRemoteListItem & PluginManagedListItem>;
  truncated?: boolean;
  omitted_count?: number;
}

export interface PluginSettingsViewData {
  ok?: boolean;
  title?: string;
  summary?: string;
  rev?: string;
  sections?: PluginSettingsSection[];
  error_code?: string;
  error_text?: string;
  reauth_hint?: string;
  missing_scopes?: string[];
}

export interface PluginIndexItem {
  id: string;
  name: string;
  summary: string;
  version: string;
  previous_version?: string;
  source: PluginSource;
  market_id?: string;
  capabilities: PluginCapability[];
  enabled: boolean;
  status: PluginRunStatus;
  status_note?: string;
  auth_state: PluginAuthState;
  auth_account?: string;
  upgradable_to?: string;
  upgrade_state?: PluginUpgradeState;
  attention: boolean;
  /** 待处理时为什么（如“账号登录已过期”），行内直接写出来 */
  attention_note?: string;
  unofficial?: boolean;
  has_inbox?: boolean;
  workbench?: PluginWorkbenchEntry[];
  settings_pages?: PluginSettingsPageEntry[];
  updated_at: number;
}

export interface PluginMarketSourceMeta {
  id: string;
  name: string;
  kind: 'official' | 'private';
  signature: 'verified' | 'unsigned' | 'invalid' | 'missing' | 'key_changed';
  quarantined: boolean;
  count: number;
  synced_at: number;
  error?: string;
}

export interface PluginActiveOpStep {
  key: 'download' | 'verify' | 'unpack' | 'check' | 'install' | 'start' | 'stop' | 'remove';
  state: 'pending' | 'running' | 'done' | 'failed' | 'skipped';
  done_bytes?: number;
  total_bytes?: number;
  cached?: boolean;
  error?: string;
}

export interface PluginActiveOp {
  op_run_id: string;
  plugin_id: string;
  kind: 'install' | 'upgrade' | 'rollback' | 'uninstall';
  state: 'running' | 'needs_consent' | 'succeeded' | 'failed' | 'canceled';
  steps: PluginActiveOpStep[];
  next?: 'auth';
  retryable?: boolean;
  updated_at: number;
}

export interface PluginIndexData {
  v: 80 | 81;
  attention_count: number;
  global_auto_upgrade: boolean;
  items: PluginIndexItem[];
  markets: PluginMarketSourceMeta[];
  active_ops: PluginActiveOp[];
  rev: string;
}

export interface PluginIndexResponse {
  rev: string;
  data: PluginIndexData;
  at: string;
}

export interface PluginAuthTrack {
  track_id: string;
  label: string;
  optional?: boolean;
  unofficial?: boolean;
  state: PluginAuthState;
  account?: string;
  hint?: string;
  /** 这一步登录按钮上的字（如“扫码登录”“去授权”），不填用“登录” */
  login_label?: string;
  can_login: boolean;
  can_logout: boolean;
}

/** 详情页上一行：把几个配置项写成一行摘要，点「修改」就地展开改（清单 contributes.detail_rows） */
export interface PluginDetailRow {
  id: string;
  title: string;
  description?: string;
  /** 配置字段路径：顶层键或“分组.键” */
  fields: string[];
}

export interface PluginConfigFieldSchema {
  type: 'string' | 'number' | 'integer' | 'boolean' | 'array' | 'object';
  title?: string;
  description?: string;
  default?: unknown;
  format?: 'email' | 'uri' | 'model' | 'model_binding' | string;
  multiline?: boolean;
  min_length?: number;
  max_length?: number;
  pattern?: string;
  enum?: string[];
  enum_labels?: Record<string, string>;
  oneOf?: Array<{ const: string; title: string }>;
  minimum?: number;
  maximum?: number;
  items?: { type?: 'string'; enum?: string[]; enum_labels?: Record<string, string> };
  properties?: Record<string, PluginConfigFieldSchema>;
  required?: string[];
  clears_secrets?: string[];
  readonly?: boolean;
  placeholder?: string;
  confirm_off?: PluginConfirmOffMeta;
}

export interface PluginConfigSchema {
  type?: 'object';
  properties: Record<string, PluginConfigFieldSchema>;
  required?: string[];
  order?: string[];
}

export interface PluginSecretMeta {
  name: string;
  title: string;
  description?: string;
  required?: boolean;
  set: boolean;
  hint?: string;
  bound_url_field?: string;
}

export interface PluginPermissionItem {
  key: string;
  title: string;
  detail: string;
}

export interface PluginDetailData {
  v: 80 | 81;
  id: string;
  name?: string;
  summary?: string;
  enabled: boolean;
  can_toggle: boolean;
  toggle_disabled_reason?: string;
  status: PluginRunStatus;
  status_note?: string;
  attention?: boolean;
  attention_note?: string;
  error?: string;
  crash_count_10m?: number;
  pid_alive?: boolean;
  uptime_sec?: number;
  has_inbox?: boolean;
  workbench?: PluginWorkbenchEntry[];
  settings_pages?: PluginSettingsPageEntry[];
  /** 账号轨道清单：单轨一行，多轨逐行显示各自状态与登录、退出操作 */
  auth_tracks?: PluginAuthTrack[];
  auth_title?: string;
  /** 单个账号内声明的操作步骤种类；弹窗据此与当前 challenge 画通用步骤条，不拿账号轨道数当步数 */
  auth_steps?: string[];
  detail_rows?: PluginDetailRow[];
  channel_notice?: string;
  config_schema?: PluginConfigSchema;
  config_values: Record<string, unknown>;
  secrets: PluginSecretMeta[];
  meta: {
    version: string;
    publisher: string;
    source: PluginSource;
    market_name?: string;
    runtime_kind: 'process' | 'declarative' | 'builtin';
    capabilities: PluginCapability[];
    homepage?: string;
    unofficial_protocol?: boolean;
    risk_summary?: string;
    provides?: PluginPermissionItem[];
    permissions: PluginPermissionItem[];
  };
  updates: {
    can_update: boolean;
    update_disabled_reason?: string;
    auto_upgrade: boolean;
    auto_upgrade_paused?: 'disabled' | 'market_removed' | 'global_off';
    available_version?: string;
    upgrade_state?: PluginUpgradeState;
    previous_version?: string;
    can_rollback: boolean;
    rollback_disabled_reason?: string;
    last_note?: { kind: 'upgraded' | 'rolled_back' | 'needs_permission' | 'failed'; text: string; at: number };
  };
  danger: {
    can_uninstall: boolean;
    uninstall_disabled_reason?: string;
    has_data_dir: boolean;
    data_size_hint?: string;
  };
  rev: string;
}

export interface PluginDetailResponse {
  rev: string;
  data: PluginDetailData;
  at: string;
}

export interface PluginDirtyResponse {
  rev: string;
  index_rev: string;
  dirty_revs: Record<string, number>;
  /** 自 since 以来精准变更的会话 ID 列表；旧服务端不返回，日志截断或全量刷新时配合 full_refresh=true */
  chat_ids?: string[];
  chat_ids_by_entry?: Record<string, string[]>;
  badge_changed?: boolean;
  badge_revs?: Record<string, number>;
  full_refresh?: boolean;
  changed: boolean;
  waited: boolean;
  degraded?: boolean;
  at: string;
}

export const PLUGIN_READ_ACTIONS = [
  'catalog_fetch', 'logs_fetch', 'inbox_fetch', 'auth_poll', 'preview_status',
  'im_chats', 'im_contacts_search', 'im_chats_search', 'im_search', 'im_open_dm',
  'im_messages', 'im_threads', 'im_thread_messages', 'im_members', 'im_media', 'im_avatars',
  'im_merge_forward', 'im_emojis', 'im_read_state', 'im_link_preview', 'im_emoji_catalog', 'im_chat_info', 'im_user_profile',
  'im_chat_resources', 'workbench_view', 'panel_call',
] as const;
export const PLUGIN_WRITE_ACTIONS = [
  'preview', 'preview_cancel', 'install', 'upgrade', 'rollback', 'uninstall',
  'toggle', 'restart', 'config_save', 'secret_set', 'secret_clear',
  'auth_start', 'auth_submit', 'auth_cancel', 'auth_logout', 'check_updates', 'market_sync', 'auto_upgrade_set',
  'im_send', 'im_reply', 'im_mark_read', 'im_forward', 'im_recall', 'im_edit', 'im_set_pin', 'im_set_mute', 'workbench_action',
] as const;
export const PLUGIN_OP_ACTIONS = [...PLUGIN_READ_ACTIONS, ...PLUGIN_WRITE_ACTIONS] as const;
export type PluginOpAction = (typeof PLUGIN_OP_ACTIONS)[number];

/** 内存进入 CRITICAL（>= 85%）时需返回 503 让路的只读重拉取动作 */
export const PLUGIN_HEAVY_READ_ACTIONS = [
  'catalog_fetch', 'logs_fetch', 'inbox_fetch',
  'im_chats', 'im_contacts_search', 'im_chats_search', 'im_search', 'im_messages', 'im_threads', 'im_thread_messages',
  'im_members', 'im_media', 'im_avatars', 'im_merge_forward', 'im_emojis', 'im_read_state',
  'im_link_preview', 'im_emoji_catalog', 'im_chat_info', 'im_user_profile', 'im_chat_resources', 'workbench_view', 'panel_call',
] as const;
/** 支持 2 秒同参在途与短时完成读去重缓存的动作（v110 的 panel_call 不在里面：去重只比 payload、不比 topic_key，两个话题同参会串） */
export const PLUGIN_READ_DEDUPE_ACTIONS = [
  'im_chats', 'im_contacts_search', 'im_chats_search', 'im_search', 'im_open_dm',
  'im_messages', 'im_threads', 'im_thread_messages', 'im_members', 'im_media', 'im_avatars',
  'im_merge_forward', 'im_emojis', 'im_read_state', 'im_link_preview', 'im_emoji_catalog', 'im_chat_info', 'im_user_profile',
  'im_chat_resources', 'workbench_view',
] as const;
/** 敏感回执（_data 60 秒强擦）动作 */
export const PLUGIN_SENSITIVE_DATA_ACTIONS = ['auth_start', 'auth_poll', 'auth_submit', 'secret_set'] as const;

/** v86 会话列表筛选：未读、@我 要插件在能力里声明 filter_unread、filter_mention 才会出现 */
export const PLUGIN_IM_CHAT_FILTERS = ['all', 'dm', 'group', 'unread', 'mention'] as const;
export type PluginImChatFilter = (typeof PLUGIN_IM_CHAT_FILTERS)[number];
/** v86 im_avatars 一次最多换几个头像 */
export const PLUGIN_IM_AVATAR_KEYS_MAX = 20;
/** im_emojis 一次最多换几个表情图（插件声明 emoji_assets） */
export const PLUGIN_IM_EMOJI_KEYS_MAX = 64;
/** im_read_state 一次最多查几条消息的已读人数（插件声明 message_read_state） */
export const PLUGIN_IM_READ_STATE_MSGS_MAX = 50;
/** im_forward 一次最多转几条消息、转给几个会话、附言多长（插件声明 forward_message） */
export const PLUGIN_IM_FORWARD_MSGS_MAX = 50;
export const PLUGIN_IM_FORWARD_TARGETS_MAX = 10;
export const PLUGIN_IM_FORWARD_COMMENT_MAX_CHARS = 1000;
/** im_forward：single 逐条转，merge 合成一条合并转发 */
export const PLUGIN_IM_FORWARD_MODES = ['single', 'merge'] as const;
export type PluginImForwardMode = (typeof PLUGIN_IM_FORWARD_MODES)[number];
/** v93 im_media 的 kind：image、sticker 是图，file 普通文件，audio 语音，media 视频（后三种都送进 /api/uploads，按 /api/uploads/:id/download 取） */
export const PLUGIN_IM_MEDIA_KINDS = ['image', 'sticker', 'file', 'audio', 'media'] as const;
export type PluginImMediaKind = (typeof PLUGIN_IM_MEDIA_KINDS)[number];
/** v93 im_link_preview 一次最多换几条链接的标题和预览卡（插件声明 link_preview），每条链接最多多长 */
export const PLUGIN_IM_LINK_PREVIEW_MAX = 50;
export const PLUGIN_IM_LINK_URL_MAX_CHARS = 2048;
/** v95 im_send / im_reply / im_edit 的正文格式：plain 照原样发（默认，不带就是它），markdown 是轻量 Markdown（加粗、斜体、删除线、
 *  行内代码、代码块、链接），插件换成平台自己的富文本发出；入口要声明 send_markdown，没声明的 Covey 回 unsupported、一个字也不发 */
export const PLUGIN_IM_SEND_FORMATS = ['plain', 'markdown'] as const;
export type PluginImSendFormat = (typeof PLUGIN_IM_SEND_FORMATS)[number];
/** v95 im_search、im_chat_resources 按发送人筛：一次最多几个人 */
export const PLUGIN_IM_SEARCH_SENDERS_MAX = 10;
/** v95 im_search 按附件类型筛（入口声明 search_filters） */
export const PLUGIN_IM_ATTACHMENT_TYPES = ['file', 'image', 'video', 'audio', 'doc', 'link'] as const;
export type PluginImAttachmentType = (typeof PLUGIN_IM_ATTACHMENT_TYPES)[number];
/** v95 im_chat_resources 的 kind：file 文件，media 图片和视频，doc 文档，link 链接（入口声明 chat_resources）；一页最多几条 */
export const PLUGIN_IM_RESOURCE_KINDS = ['file', 'media', 'doc', 'link'] as const;
export type PluginImResourceKind = (typeof PLUGIN_IM_RESOURCE_KINDS)[number];
export const PLUGIN_IM_RESOURCES_MAX = 50;
/** v95 im_messages 带的撤回、编辑时限最长多少秒（30 天）；0 是平台不限时 */
export const PLUGIN_IM_WINDOW_MAX_SECONDS = 30 * 86400;
/** v93 一个表情回应最多带几个回应人的名字（以前是 5） */
export const PLUGIN_IM_REACTION_USERS_MAX = 20;
/** v93 GET /api/uploads/:id/download?inline=1 能在页面里直接播放的类型（不带参数的类型部分，小写）和大小上限；
 *  别的类型或更大的文件照旧按附件下载。内联时支持 Range 分段（206） */
export const INLINE_MEDIA_MIMES = [
  'audio/aac', 'audio/mp4', 'audio/mpeg', 'audio/ogg', 'audio/opus', 'audio/wav', 'audio/webm', 'audio/x-wav',
  'video/mp4', 'video/ogg', 'video/quicktime', 'video/webm',
] as const;
export const INLINE_MEDIA_MAX_BYTES = 20 * 1024 * 1024;

/** v93 im_link_preview 要换的一条链接：哪条消息里的（插件按消息带的预览信息取）、链接本身（http 或 https） */
export interface PluginImLinkPreviewItem {
  url: string;
  msg_id?: string;
}

export interface PluginImTarget {
  kind: 'contact';
  contact_id: string;
}

export interface PluginImMention {
  id: string;
  name: string;
  is_all?: boolean;
}

export type ImCardTone =
  | 'default' | 'blue' | 'cyan' | 'green' | 'yellow' | 'orange'
  | 'red' | 'pink' | 'purple' | 'indigo' | 'grey';

export type ImCardTextSize = 'xs' | 'sm' | 'md' | 'lg';
export type ImCardSpacing = 'none' | 'tight' | 'normal';
export type ImCardImageFit = 'cover' | 'contain';
export type ImCardPanelIconPosition = 'left' | 'right' | 'inline';
export type ImCardColumnsWrap = 'never' | 'narrow';
export type ImCardActionStyle = 'default' | 'primary' | 'danger' | 'text' | 'primary_text' | 'danger_text';
export type ImCardActionSize = 'xs' | 'sm' | 'md';

export interface ImCardTagWire {
  text: string;
  tone?: ImCardTone;
  solid?: boolean;
}

export interface ImCardHeaderWire {
  title: string;
  subtitle?: string;
  tone?: ImCardTone;
  tags?: ImCardTagWire[];
  open_url?: string;
}

export interface ImCardActionWire {
  label: string;
  kind?: 'button' | 'select' | 'input' | 'picker';
  style?: ImCardActionStyle;
  size?: ImCardActionSize;
  width?: 'auto' | 'fill';
  url?: string;
  disabled?: boolean;
  placeholder?: string;
  multiline?: boolean;
}

export interface ImCardFieldWire {
  markdown: string;
  short?: boolean;
}

export interface ImCardColumnWire {
  weight?: number;
  /** v95/v96：auto 按内容宽，weighted 按 weight 分，数字是像素（8..600）；不带的照 weight 分 */
  width?: 'auto' | 'weighted' | number;
  /** v95：内容横向、竖向怎么放 */
  align?: 'left' | 'center' | 'right';
  valign?: 'top' | 'center' | 'bottom';
  tone?: ImCardTone;
  padding?: ImCardSpacing;
  blocks: ImCardBlockWire[];
}

export interface ImCardTableWire {
  columns: string[];
  rows: string[][];
  page_size?: number;
}

export type ImCardBlockWire =
  | { type: 'markdown'; content: string; size?: ImCardTextSize }
  | { type: 'fields'; items: ImCardFieldWire[] }
  | { type: 'columns'; columns: ImCardColumnWire[]; gap?: ImCardSpacing; wrap?: ImCardColumnsWrap; tone?: ImCardTone }
  | {
      type: 'panel';
      title: string;
      expanded?: boolean;
      blocks: ImCardBlockWire[];
      borderless?: boolean;
      icon_position?: ImCardPanelIconPosition;
      title_size?: ImCardTextSize;
      title_tone?: ImCardTone;
    }
  | { type: 'table'; table: ImCardTableWire }
  | { type: 'divider'; spacing?: 'tight' | 'normal' }
  | { type: 'note'; content: string }
  | {
      type: 'image';
      resource_key?: string;
      alt?: string;
      aspect_ratio?: number;
      image_id?: string;
      width?: number;
      height?: number;
      fit?: ImCardImageFit;
      radius?: number | 'full';
      compact?: boolean;
      preview?: boolean;
      natural_width?: number;
      natural_height?: number;
    }
  | { type: 'file'; name: string; size_bytes?: number; summary?: string; resource_key?: string }
  | { type: 'actions'; items: ImCardActionWire[] }
  | { type: 'tags'; items: ImCardTagWire[] }
  | {
      type: 'container';
      tone?: ImCardTone;
      blocks: ImCardBlockWire[];
      border?: boolean;
      solid?: boolean;
      padding?: ImCardSpacing;
      radius?: number;
      width?: 'auto' | 'fill';
      height?: number;
      url?: string;
    }
  /** v95/v96：带颜色的文字和行内标签（富文本块同 rich_blocks，文字片段可带 tone、另有 tag 片段） */
  | { type: 'rich'; blocks: ImRichBlockWire[]; size?: ImCardTextSize }
  | { type: 'unsupported'; label: string };

export interface ImCardWire {
  header?: ImCardHeaderWire;
  blocks: ImCardBlockWire[];
  needs_source_app?: boolean;
  streaming?: boolean;
  truncated?: boolean;
  density?: 'compact' | 'normal';
  header_url?: string;
}

export interface ImSummaryCardWire {
  variant: 'link' | 'doc' | 'share_chat' | 'share_user' | 'forward';
  title: string;
  subtitle?: string;
  url?: string;
  count?: number;
  previews?: { sender: string; text: string }[];
  /** v93：文档的细分类型（如 doc、docx、sheet、bitable、wiki、slides、mindnote、file），页面按它换图标；不认识的画成普通文档 */
  doc_type?: string;
  /** v93：插件给的图标、封面图片 key，页面拿它发 im_media（kind image）换图 */
  icon_key?: string;
  cover_key?: string;
}

export interface ImReactionWire {
  /** 表情 key：插件声明 emoji_assets 时拿它调 im_emojis 换表情图 */
  key: string;
  /** v91：网页上已有的表情图编号（Covey 顺手补上，按 /api/images/:id 取），有就不用再调 im_emojis */
  image_id?: string;
  emoji: string;
  label: string;
  count: number;
  is_self?: boolean;
  /** 回应人的名字，最多 PLUGIN_IM_REACTION_USERS_MAX 个（v93 起 20 个，以前 5 个）；人数看 count */
  users?: string[];
}

export type ImRichTextMark = 'bold' | 'italic' | 'underline' | 'strikethrough' | 'code';

/** emotion 的 key 和表情回应的 key 是同一套，插件声明 emoji_assets 时可经 im_emojis 换成表情图 */
export type ImRichSpanWire =
  /** v95：tone 是这段字的颜色（ImCardTone 里除 default 的） */
  | { type: 'text'; text: string; marks?: ImRichTextMark[]; tone?: ImCardTone }
  /** v95/v96：行内的彩色小标签（solid=true 时实心彩底白字） */
  | { type: 'tag'; text: string; tone?: ImCardTone; solid?: boolean }
  | { type: 'at'; id: string; name: string; is_all?: boolean }
  | { type: 'link'; text: string; href: string; doc_title?: string; doc_type?: string }
  | { type: 'emotion'; key: string; emoji: string; label: string; image_id?: string };

export type ImRichBlockWire =
  | { type: 'paragraph'; spans: ImRichSpanWire[] }
  | { type: 'heading'; level: number; spans: ImRichSpanWire[] }
  | { type: 'quote'; spans: ImRichSpanWire[] }
  | { type: 'list_item'; ordered?: boolean; index?: number; spans: ImRichSpanWire[] }
  | { type: 'code_block'; language?: string; code: string }
  | { type: 'image'; resource_key: string; width?: number; height?: number; image_id?: string }
  | { type: 'divider' };

export interface ImMemberWire {
  id: string;
  name: string;
  kind?: 'user' | 'bot';
  subtitle?: string;
  avatar_key?: string;
  avatar_fallback?: string;
  alias?: string;
}

/** 话题根消息下面露出的最新回复，一条一行；总数看根消息的 reply_count */
export interface ImThreadPreviewWire {
  msg_id?: string;
  sender_name: string;
  avatar_key?: string;
  /** v91：网页上已有的头像编号（Covey 顺手补上） */
  avatar_image_id?: string;
  text: string;
  created_at?: number | string;
}

/** 一条消息有几个人读了、几个人没读（插件声明 message_read_state 才给） */
export interface ImReadStateWire {
  read_count: number;
  unread_count: number;
  total_count?: number;
  all_read?: boolean;
}

/** im_read_state 回包里一条消息的已读人数 */
export interface ImMessageReadStateWire extends ImReadStateWire {
  msg_id: string;
}

/** im_read_state(detail_msg_id) 回包里的一个已读或未读成员 */
export interface ImReadUserWire {
  id: string;
  name: string;
  avatar_key?: string;
}

/** im_emojis 换到的一个表情图：key → 网页图片编号（/api/images/:id） */
export interface ImEmojiAssetWire {
  key: string;
  image_id: string;
  label?: string;
}

/** im_search 回包 messages[] 里的一条消息命中 */
export interface ImSearchMessageHitWire {
  chat_id: string;
  msg_id?: string;
  snippet?: string;
  text?: string;
  sender_name?: string;
  chat_type?: 'dm' | 'group' | 'topic';
  chat_title?: string;
  chat_avatar_key?: string;
  created_at?: number | string;
  open_url?: string;
  /** 这条消息在会话里的位次：打开会话时当 im_messages 的 around_pos，跳到上下文 */
  position?: number;
  /** 命中来自插件本地缓存（local）还是平台远端搜索（remote） */
  source?: 'local' | 'remote';
  /** 旧插件给的位次和来源，含义同 position、source */
  pos?: number;
  match_source?: 'local' | 'remote';
}

/**
 * v85/v91 消息附件。图片、表情图片（kind image、sticker）带插件自己的 resource_key，网页拿它发 im_media 换图；
 * v91 起 Covey 知道网页上已有这张图的缩略图时顺手带上 image_id，网页直接按 /api/images/:id?v=thumb 取，不再发 im_media
 * （打开大图仍发 im_media variant=full）。旧 Covey 不带，照旧懒加载。
 */
export interface ImAttachmentWire {
  /** image、sticker、file，v93 起还有 audio（语音）、media（视频）；不认识的画成普通附件 */
  kind?: string;
  name?: string;
  summary?: string;
  size_bytes?: number;
  duration_sec?: number;
  width?: number;
  height?: number;
  mime?: string;
  resource_key?: string;
  image_id?: string;
  /** v93 语音：平台自带的转写文字（最多 4000 字，超出截断加省略号）；没有就不给 */
  transcript?: string;
  /** v93 视频：封面图的 key（发 im_media kind image 换图）和宽高；Covey 知道网页上已有封面时另带 cover_image_id */
  cover_key?: string;
  cover_width?: number;
  cover_height?: number;
  cover_image_id?: string;
}

export interface ImMessageWire {
  msg_id: string;
  /** 发消息的人（id、name、kind、is_self、avatar_key…）；v91 起 Covey 知道网页上已有其头像时另带 avatar_image_id */
  sender?: Record<string, unknown>;
  msg_type?: string;
  text?: string;
  mentions?: PluginImMention[];
  reply_to?: Record<string, unknown>;
  thread_id?: string;
  thread_pos?: number;
  thread_msg_type?: number;
  reply_count?: number;
  thread_preview_avatars?: string[];
  latest_reply_ts?: number | string;
  system_type?: number;
  attachments?: ImAttachmentWire[];
  card?: ImCardWire;
  summary_card?: ImSummaryCardWire;
  link_cards?: ImSummaryCardWire[];
  rich_blocks?: ImRichBlockWire[];
  reactions?: ImReactionWire[];
  is_edited?: boolean;
  created_at?: number | string;
  updated_at?: number | string;
  deleted?: boolean;
  open_url?: string;
  client_msg_id?: string;
  /** 话题根消息下最新的回复（最多 2 条） */
  thread_preview?: ImThreadPreviewWire[];
  /** 这条消息是一个话题的根消息 */
  is_thread_root?: boolean;
  /** 已读人数（插件声明 message_read_state 才有；查不到时不给） */
  read_state?: ImReadStateWire;
  /** 使用者自己发的、平台还允许改或撤回的消息，插件给 true 页面才出编辑、撤回 */
  can_edit?: boolean;
  can_recall?: boolean;
  /** v93：这条消息在会话里的位次（正整数），和 effective_read_pos、at_me_pos 比较画“以下为新消息” */
  position?: number;
  /** v95：使用者自己发的、开了直答话题（/agent …）或是它的答复的消息，Covey 叠上这个话题现在的样子 */
  covey_topic?: ImCoveyTopicWire;
}

/** v95 消息下的 Covey 话题状态：key 是话题编号（打开 /topics/<key>），number 是 T 号（0 是没有），state 是状态词
 *  （docs/glossary.md，等你、在做、做完、停住了、已停止、排队、空闲），tone 是它的颜色键（core/look.py STATES）；
 *  can_open 为 true 时页面可以发 topic_fetch 把它取回网页再打开（插件会话里开的直答话题，只能看和停） */
export interface ImCoveyTopicWire {
  key: string;
  number: number;
  state: string;
  tone: string;
  can_open: boolean;
}

/** v95 im_chat_resources 的一条：msg_id 跳回原消息；kind 是 file、image、video、audio、doc、link 之一；
 *  url 只有 http(s)；resource_key 发 im_media 取文件或图，thumb_key 是缩略图 */
export interface ImChatResourceWire {
  msg_id: string;
  kind: 'file' | 'image' | 'video' | 'audio' | 'doc' | 'link';
  title: string;
  sender_id?: string;
  sender_name?: string;
  created_at?: number;
  url?: string;
  resource_key?: string;
  thumb_key?: string;
  size_bytes?: number;
  mime?: string;
  doc_type?: string;
}

/** v93 im_messages 最新一页（整页和增量都带）的 thread_activity：比本页最新一条消息更新的、只在话题里的回复，按话题合并，
 *  最新的在前，最多 3 组；没有时是空列表，页面每次整体替换。单聊的话题没有平台话题 ID，thread_id 就是根消息 ID */
export interface ImThreadActivityWire {
  root_msg_id: string;
  thread_id: string;
  /** 根消息的第一行；根不在插件本地时取最新回复的第一行 */
  root_title: string;
  latest_msg_id?: string;
  sender_id?: string;
  sender_name?: string;
  summary?: string;
  /** 最新回复的时间（秒） */
  created_at?: number;
  /** 比本页新的回复条数、这个话题已知的回复数 */
  new_reply_count?: number;
  reply_count?: number;
}

/** v93 im_link_preview 换到的一条：哪条链接（原样）、哪条消息、预览卡（variant link 或 doc，带标题、副标题、doc_type、icon_key、cover_key） */
export interface ImLinkPreviewWire {
  url: string;
  msg_id?: string;
  card: ImSummaryCardWire;
}

/** v93 im_emoji_catalog 的一组表情：分组编号、组名和组里的表情（key 同表情回应的 key，图照旧经 im_emojis 换） */
export interface ImEmojiGroupWire {
  id: string;
  title: string;
  emojis: { key: string; label: string }[];
}

/** v93 im_chat_info：会话资料。announcement 是群公告：文字公告给 text，文档公告给 url（页面外跳，不预读） */
export interface ImChatInfoWire {
  chat_id: string;
  name?: string;
  description?: string;
  avatar_key?: string;
  member_count?: number;
  owner_id?: string;
  owner_name?: string;
  announcement?: {
    text?: string;
    url?: string;
    updated_at?: number;
    updater_name?: string;
  };
}

/** v93 im_user_profile：一个人的资料卡（只读）。can_dm 为 true 时页面可以出“发消息”（走 im_open_dm） */
export interface ImUserProfileWire {
  user_id: string;
  name: string;
  en_name?: string;
  alias?: string;
  avatar_key?: string;
  department?: string;
  job_title?: string;
  signature?: string;
  status_text?: string;
  is_bot?: boolean;
  can_dm?: boolean;
}

export interface PluginOpPayload {
  action: PluginOpAction;
  plugin_id?: string;
  entry_id?: string;
  market_id?: string;
  source?: string;
  cat?: string;
  q?: string;
  src?: 'all' | 'program' | 'hub';
  since_seq?: number;
  limit?: number;
  preview_id?: string;
  permissions_digest?: string;
  accept_unofficial_risk?: boolean;
  keep_data?: boolean;
  enabled?: boolean;
  auto_upgrade?: boolean;
  config?: Record<string, unknown>;
  check?: boolean;
  name?: string;
  value?: string;
  track_id?: string;
  session_id?: string;
  pin?: string;
  fields?: Record<string, string>;
  version?: string;
  scrubbed?: boolean;
  cursor?: string;
  filter?: PluginImChatFilter;
  since_rev?: string;
  /** 手动刷新会话列表时置为 true，绕过短期读去重与插件内存缓存 */
  force_refresh?: boolean;
  /** v86 im_chats：只拉这个文件夹里的会话（文件夹行的 folder_id） */
  folder?: string;
  /** v86 im_avatars：要换成网页图片的头像 key；im_emojis：要换成表情图的表情 key */
  keys?: string[];
  query?: string;
  include_bots?: boolean;
  include_remote?: boolean;
  only_chatted?: boolean;
  contact_id?: string;
  chat_id?: string;
  target?: PluginImTarget;
  after_msg_id?: string;
  around_pos?: number;
  after_thread_pos?: number;
  thread_id?: string;
  root_msg_id?: string;
  read_pos?: number;
  read_ts?: number;
  /** v85/v87 im_media：哪条消息的哪项资源（附件的 resource_key），image、sticker 或 file；v93 起还有 audio、media */
  msg_id?: string;
  resource_key?: string;
  /** v95 im_chat_resources 也用 kind，取值是 PluginImResourceKind */
  kind?: PluginImMediaKind | PluginImResourceKind;
  /** v91 im_media：图片要哪一档。新网页每次都带：聊天气泡发 thumb（Covey 只传缩略图），打开大图发 full（Covey 这时才传原图）。
   *  不带的当旧网页：Covey 照旧取原图、先传缩略图再在后台补传原图（旧网页的大图按气泡的编号直接取 v=full）。
   *  旧 Covey（数据约定 < 91）不认这个键、整条操作失败，网页按 Covey 的数据约定版本决定带不带 */
  variant?: 'thumb' | 'full';
  /** v91 im_media：网页按这个编号取图拿到 410/404 时带上，Covey 不再当网页有它，重新传这张图 */
  stale_image_id?: string;
  client_msg_id?: string;
  text?: string;
  topic_title?: string;
  mentions?: PluginImMention[];
  /** v87 im_send / im_reply：复用 /api/uploads 传好的附件编号（最多 9 个，允许正文为空） */
  files?: SayFile[];
  reply_to_msg_id?: string;
  in_thread?: boolean;
  sync_to_chat?: boolean;
  /** im_read_state：要查已读人数的消息；im_forward：要转发的消息（同一个 chat_id 里的） */
  msg_ids?: string[];
  /** im_read_state：查这条消息具体谁读了、谁没读（下一页带 cursor） */
  detail_msg_id?: string;
  /** im_forward：转到哪些会话 */
  target_chat_ids?: string[];
  /** im_forward：逐条转还是合并成一条转 */
  mode?: PluginImForwardMode;
  /** im_forward：随转发附的一句话 */
  comment?: string;
  /** v93 im_link_preview：要换标题和预览卡的链接（最多 PLUGIN_IM_LINK_PREVIEW_MAX 条） */
  items?: PluginImLinkPreviewItem[];
  /** v93 im_user_profile：看谁的资料卡 */
  user_id?: string;
  /** v93 im_set_pin：置顶（true）或取消置顶（false）这个会话；im_set_mute：开（true）或关（false）免打扰 */
  pinned?: boolean;
  muted?: boolean;
  /** v95 im_send / im_reply / im_edit：正文按 markdown 发（入口声明 send_markdown）；不带或 plain 照原样发 */
  format?: PluginImSendFormat;
  /** v95 im_search（入口声明 search_filters）、im_chat_resources：只要这几个人发的、这段时间里的（秒级时间戳，from 不晚于 to）；
   *  im_search 带了筛选条件时 query 可以空 */
  sender_ids?: string[];
  time_from?: number;
  time_to?: number;
  /** v95 im_search：只要带这几类附件的消息 */
  attachment_types?: PluginImAttachmentType[];
  route?: string;
  params?: Record<string, unknown>;
  state?: Record<string, unknown>;
  action_id?: string;
  client_action_id?: string;
  payload?: Record<string, unknown>;
  /** v110 panel_call：哪个面板（plugin_id 一起带）调它的哪个只读工具、带什么参数（序列化后不超过 PANEL_CALL_ARGS_MAX_BYTES）；
   *  这一个动作要带 topic_key（面板所在的话题），Covey 按话题核对绑定、把真的话题和工作区注进工具调用，不信页面给的路径 */
  panel_id?: string;
  tool?: string;
  args?: Record<string, unknown>;
}

export interface PluginCatalogItem {
  id: string;
  name: string;
  summary: string;
  version: string;
  source: 'official' | 'private';
  market_id: string;
  market_name: string;
  publisher: string;
  category: PluginCategory;
  capabilities: PluginCapability[];
  runtime_kind?: string;
  sha256?: string;
  verified?: boolean;
  unofficial?: boolean;
  risk_summary?: string;
  tags?: string[];
  homepage?: string;
  incompatible_reason?: string;
  managed_elsewhere?: boolean;
  permissions?: PluginPermissionItem[];
}

export interface PluginCatalogResult {
  markets: PluginMarketSourceMeta[];
  items: PluginCatalogItem[];
  etag?: string;
  fetched_at?: number;
}

export interface PluginPreviewResult {
  preview_id: string;
  plugin_id: string;
  name: string;
  version: string;
  from_version?: string;
  source_name?: string;
  publisher?: string;
  runtime_kind?: 'process' | 'declarative' | 'builtin';
  expires_at: number;
  permissions_digest: string;
  sha256: string;
  manifest_summary?: string;
  permissions: PluginPermissionItem[];
  added_permissions?: PluginPermissionItem[];
  rename_from?: string;
  unofficial_risk?: string;
  warnings?: string[];
}

export interface PluginLogLine {
  seq: number;
  at: string | number;
  src: 'program' | 'hub';
  text: string;
}

export interface PluginLogsResult {
  lines: PluginLogLine[];
  next_seq: number;
  kept: number;
  truncated?: boolean;
}

export interface PluginInboxItem {
  id: string;
  chat_name: string;
  sender: string;
  snippet: string;
  at: string | number;
  open_url?: string;
  unread_hint?: string;
}

export interface PluginInboxResult {
  items: PluginInboxItem[];
  fetched_at: number;
  readonly: true;
}

export interface PluginAuthField {
  name: string;
  label: string;
  kind: 'text' | 'password' | 'pin';
  placeholder?: string;
  required?: boolean;
}

/** 登录没成的原因种类：插件在 error_kind 里给，网页按种类说人话、挑下一步按钮 */
export const PLUGIN_AUTH_ERROR_KINDS = [
  'network', 'unavailable', 'tool_missing', 'cancelled', 'expired', 'policy_blocked', 'not_authorized',
] as const;
export type PluginAuthErrorKind = (typeof PLUGIN_AUTH_ERROR_KINDS)[number];

export interface PluginAuthChallenge {
  session_id: string;
  kind: 'qr' | 'device_code' | 'fields' | 'external_verify';
  status: 'preparing' | 'pending' | 'scanned' | 'need_verifycode' | 'confirmed' | 'expired' | 'blocked' | 'failed';
  done?: boolean;
  title?: string;
  interval_ms?: number;
  expires_at?: number;
  renew_count?: number;
  max_renews?: number;
  qr?: { size: number; rows: string[]; url?: string };
  device_code?: { user_code?: string; verify_url: string };
  fields?: PluginAuthField[];
  mode?: 'pin' | 'form';
  message?: string;
  error?: string;
  error_code?: string;
  error_kind?: PluginAuthErrorKind;
  remaining_attempts?: number;
  cooldown_sec?: number;
  account?: string;
  external_hint?: string;
  verify_url?: string;
}

export interface PluginOpAckResult {
  ok?: boolean;
  op_run_id?: string;
  next?: 'auth';
  status?: PluginRunStatus;
  status_note?: string;
  field_errors?: Record<string, string>;
  check_error?: string;
  cleared_secrets?: string[];
  set?: boolean;
  hint?: string;
  checked_at?: number;
  upgradable_count?: number;
  warnings?: string[];
}

export interface PluginImSendResult {
  outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
  msg_id?: string;
  msg_ids?: string[];
  sent_count?: number;
  failed_count?: number;
  chat_id?: string;
  thread_id?: string;
  reply_count?: number;
  created_at?: number | string;
  replayed?: boolean;
  retryable?: boolean;
  error_code?: string;
  error_text?: string;
  missing_scopes?: string[];
  reauth_hint?: string;
  retry_after_seconds?: number;
  message?: Record<string, unknown>;
  thread?: Record<string, unknown>;
  chat_summary?: Record<string, unknown>;
}

export interface PluginImChatsSummary {
  unread_unmuted_chats?: number;
  unread_all_chats?: number;
  mention_unmuted_chats?: number;
  mention_all_chats?: number;
  total_unmuted_unread?: number;
}

export interface ImChatWire {
  chat_id?: string;
  /** 开放平台会话编号（如 oc_...，供聊天页就地匹配代发草稿与代答联系人） */
  open_chat_id?: string;
  /** 单聊对端开放平台用户编号（如 ou_...，供聊天页就地匹配代发草稿与代答联系人） */
  peer_open_id?: string;
  [k: string]: unknown;
}

export interface ImContactWire {
  contact_id?: string;
  /** 联系人开放平台用户编号（如 ou_...，供新联系人转发与代答匹配） */
  open_id?: string;
  [k: string]: unknown;
}

export interface PluginWorkbenchRpcResult {
  ok?: boolean;
  /** 会话行（可带 last_message_in_thread 与 open_chat_id / peer_open_id） */
  chats?: ImChatWire[];
  pinned?: ImChatWire[];
  pinned_total?: number;
  summary?: PluginImChatsSummary;
  badge?: PluginWorkbenchBadge | null;
  contacts?: ImContactWire[];
  messages?: Record<string, unknown>[];
  threads?: Record<string, unknown>[];
  system_notices?: Record<string, unknown>[];
  root_message?: Record<string, unknown>;
  thread_id?: string;
  reply_count?: number;
  chat_mode?: 'default' | 'thread' | 'topic';
  stale?: boolean;
  local_read_pos?: number;
  effective_unread_count?: number;
  total_unmuted_unread?: number;
  members?: Record<string, unknown>[];
  human_count?: number;
  bot_count?: number;
  around_pos?: number;
  anchor_msg_id?: string;
  has_newer?: boolean;
  local_max_pos?: number;
  chat_id?: string;
  draft_target?: PluginImTarget;
  title?: string;
  subtitle?: string;
  has_history?: boolean;
  open_url?: string;
  not_modified?: boolean;
  cursor?: string;
  next_cursor?: string;
  has_more?: boolean;
  rev?: string;
  readonly_notice?: string;
  readonly_preserved?: boolean;
  index_delay_notice?: string;
  latest_msg_id?: string;
  total?: number;
  truncated?: boolean;
  truncated_notice?: string;
  spec?: Record<string, unknown>;
  ttl_seconds?: number;
  toast?: string;
  prefill_draft?: { target: 'butler' | 'new_topic'; text: string };
  error_code?: string;
  error_text?: string;
  missing_scopes?: string[];
  reauth_hint?: string;
  retry_after_seconds?: number;
  /** v85 im_media：图片送上网页后的编号与尺寸，按 /api/images/:id 取 */
  image_id?: string;
  w?: number;
  h?: number;
  mime?: string;
  /** v87 im_media(kind='file')：普通文件送上网页后的上传编号，按 /api/uploads/:id/download 取 */
  file_id?: string;
  name?: string;
  size?: number;
  /** v93 im_media(kind='audio' | 'media')：类型在 INLINE_MEDIA_MIMES 里、不超过 INLINE_MEDIA_MAX_BYTES 时为 true，
   *  页面按 /api/uploads/:id/download?inline=1 直接播放；不是 true 的照普通文件下载 */
  playable?: boolean;
  /** v93 im_messages：最新一页带的话题新回复（见 ImThreadActivityWire），已读位置和最新一条 @我 的位次（都是消息的 position） */
  thread_activity?: ImThreadActivityWire[];
  effective_read_pos?: number;
  at_me_pos?: number;
  /** v95 im_messages / im_thread_messages：发出后多久内还能撤回、编辑（秒，按平台现在的设置；0 是不限时）。页面到点收起撤回、
   *  编辑按钮，不再写死一天；不带的照旧看消息的 can_recall、can_edit */
  recall_window_seconds?: number;
  edit_window_seconds?: number;
  /** v95 im_chat_resources：这一页的资源（kind 是请求的类别），has_more 时带 cursor 取下一页；truncated 是这一页有几条太长没放下 */
  items?: ImChatResourceWire[];
  /** v93 im_link_preview：换到的预览卡；没换到的链接在 missing 里 */
  previews?: ImLinkPreviewWire[];
  /** v93 im_emoji_catalog：表情面板的分组 */
  groups?: ImEmojiGroupWire[];
  /** v93 im_chat_info、im_user_profile */
  chat?: ImChatInfoWire;
  profile?: ImUserProfileWire;
  /** v86 im_avatars：换到的头像（key → 网页图片编号）和没换到的 key（im_emojis 同用 missing） */
  avatars?: { key: string; image_id: string }[];
  missing?: string[];
  /** im_emojis：换到的表情图 */
  emojis?: ImEmojiAssetWire[];
  /** im_merge_forward：嵌套太深、没再展开的那层照摘要卡画 */
  depth_limited?: boolean;
  /** im_read_state：各条消息的已读人数（只回问到的消息） */
  states?: ImMessageReadStateWire[];
  /** im_read_state(detail_msg_id)：已读、未读成员，一页一页给 */
  read_users?: ImReadUserWire[];
  unread_users?: ImReadUserWire[];
  /** im_recall / im_edit 回执：哪条消息、撤回后是否已从会话里删掉、改后的消息 */
  msg_id?: string;
  deleted?: boolean;
  is_edited?: boolean;
  message?: Record<string, unknown>;
  /** 聚合搜索回落或来源标识 */
  fallback?: boolean;
  source?: 'local' | 'remote' | 'merged' | 'web';
}

/** v93 im_set_pin / im_set_mute 回执：ok 为 true 时带改完以后的状态（pinned 或 muted）；明确没改成的 ok 为 false 带原因，
 *  说不清改没改成（超时、插件崩了）的 error_code 是 uncertain，页面提示去原应用核对，不自动重试 */
export interface PluginImChatStateResult {
  ok: boolean;
  chat_id?: string;
  pinned?: boolean;
  muted?: boolean;
  error_code?: string;
  error_text?: string;
  missing_scopes?: string[];
  reauth_hint?: string;
  retry_after_seconds?: number;
}

export type PluginOpResultData =
  | PluginCatalogResult
  | PluginPreviewResult
  | PluginLogsResult
  | PluginInboxResult
  | PluginAuthChallenge
  | PluginOpAckResult
  | PluginImSendResult
  | PluginImChatStateResult
  | PluginWorkbenchRpcResult
  | PanelCallResult;

/* ---- v82：旁栏精读笔记与飞书云文档打通（core/notes.py、feishu/docs.py、app/web/web_ops.py note_op） ---- */
/** 后四个是飞书文档就是笔记本身之后的动作：doc_unbind 只解绑不删飞书里的文档；doc_fetch_view 拉精读正文；doc_comments 拉评论；
 * doc_append_excerpt 把对话里划的一段追加到文档末尾并带回跳链接。save、doc_sync 留给还在编辑本地 note.md 正文的页面 */
export const NOTE_OP_ACTIONS = ['fetch', 'save', 'doc_create', 'doc_bind', 'doc_sync', 'doc_unbind', 'doc_fetch_view', 'doc_comments', 'doc_append_excerpt'] as const;
export type NoteOpAction = (typeof NOTE_OP_ACTIONS)[number];
export const NOTE_SCOPES = ['topic', 'project'] as const;
export type NoteScope = (typeof NOTE_SCOPES)[number];
export const NOTE_SYNC_MODES = ['append', 'overwrite_check', 'overwrite_force'] as const;
export type NoteSyncMode = (typeof NOTE_SYNC_MODES)[number];
export const NOTE_CONFLICT_KINDS = ['local_rev_mismatch', 'feishu_rev_changed', 'feishu_has_comments_or_rich'] as const;
export type NoteConflictKind = (typeof NOTE_CONFLICT_KINDS)[number];
export const NOTE_MAX_BYTES = 200_000;
export const NOTE_TITLE_MAX = 100;

export interface NoteFeishuMeta {
  doc_token: string;
  doc_url: string;
  doc_type: 'docx' | 'wiki';
  doc_title?: string;
  last_revision_id?: number;
  synced_at?: number;
  pending_append?: number;
  diverged?: boolean;
}

export interface NoteMeta {
  rev: string;
  updated_at: number;
  item_count: number;
  unsent_count: number;
  feishu?: NoteFeishuMeta;
  encoding_error?: boolean;
}

export interface NoteOpPayload {
  action: NoteOpAction;
  scope: NoteScope;
  markdown?: string;
  base_rev?: string;
  force?: boolean;
  unsent_count?: number;
  last_sent_at?: number;
  title?: string;
  parent_token?: string;
  fallback_bot?: boolean;
  doc_url?: string;
  sync_mode?: NoteSyncMode;
  append_markdown?: string;
  confirm_token?: string;
  /** doc_unbind：页面看到的那份文档，笔记已换绑别的文档时拒绝解绑 */
  doc_token?: string;
  /** doc_append_excerpt：要追加的摘录（Markdown，必填，最多 NOTE_MAX_BYTES 字节） */
  excerpt?: string;
  /** doc_append_excerpt：摘录出自哪个话题（负责人房间里重编了轮次，这里给原话题）；话题笔记不给时就是它自己 */
  source_topic_key?: string;
  /** doc_append_excerpt：摘录出自原话题的第几轮（正整数），回跳链接带上 ?seq= */
  source_seq?: number;
}

export interface NoteOpConflict {
  kind: NoteConflictKind;
  remote_rev?: string | number;
  comment_count?: number;
  rich_blocks?: string[];
  message: string;
  confirm_token?: string;
}

export interface NoteOpDoc {
  url: string;
  token: string;
  title: string;
  revision_id?: number;
  mode?: 'user' | 'bot_copy';
}

/** doc_fetch_view 的精读正文：飞书 im-markdown（文档标题是首行 `# `），太长时截到前一部分并在末尾写明，truncated 为 true */
export interface NoteDocView {
  markdown: string;
  title: string;
  revision_id?: number;
  fetched_at?: number;
  truncated?: boolean;
}

export interface NoteDocReply {
  reply_id: string;
  text: string;
  created_at: number;
}

/** 一张评论卡片：text 是评论本身（第一条回复），replies 是后面的回复；more_replies 表示飞书那边还有没带回来的回复 */
export interface NoteDocComment {
  comment_id: string;
  quote: string;
  text: string;
  replies: NoteDocReply[];
  created_at: number;
  updated_at: number;
  whole: boolean;
  more_replies?: boolean;
}

/** doc_comments 的结果：未解决和已解决分开，按飞书的顺序；评论太多只读了前几页时 truncated 为 true */
export interface NoteDocComments {
  unresolved: NoteDocComment[];
  resolved: NoteDocComment[];
  truncated?: boolean;
}

export interface NoteOpResult {
  action: NoteOpAction;
  scope: NoteScope;
  markdown?: string;
  meta?: NoteMeta;
  feishu_ready?: boolean;
  feishu_hint?: string;
  conflict?: NoteOpConflict;
  doc?: NoteOpDoc;
  view?: NoteDocView;
  comments?: NoteDocComments;
}

/* ===== v110：插件面板槽（docs/web.md 数据约定 v110，docs/plugins.md 面板槽） ===== */
/** 面板 id，同插件清单 contributes.panels[].id（Covey core/plugin_manifest.py PANEL_ID_RE） */
export const PANEL_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
/** 面板写动作的名字（SayPanelOrigin.action） */
export const PANEL_ACTION_RE = /^[a-z0-9][a-z0-9_.-]{0,63}$/;
/** 面板只读直调的工具名（同 MCP 工具名，core/plugin_manifest.py MCP_TOOL_NAME_RE） */
export const PANEL_TOOL_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;
/** 一条面板事件的 data 内联上限（字节）：Covey 超过它的先经 /openapi/sync/upload 分片上传，事件只带 payload_ref */
export const PANEL_EVENT_INLINE_MAX_BYTES = 256 * 1024;
/** say 的 panel_origin.structured 序列化后的上限（字节） */
export const PANEL_STRUCTURED_MAX_BYTES = 16 * 1024;
/** 一个面板装配好的单包上限（字节，core/plugin_manifest.py PANEL_MAX_TOTAL_BYTES） */
export const PANEL_BUNDLE_MAX_BYTES = 512 * 1024;
/** panel_call 的 args 序列化后的上限（字节，app/web/web_plugins.py MAX_PANEL_CALL_ARGS_BYTES） */
export const PANEL_CALL_ARGS_MAX_BYTES = 32 * 1024;
/** 每个话题的每个面板在 panel_events 表里留最近多少条；超过 PANEL_EVENTS_KEPT_DAYS 天的也删 */
export const PANEL_EVENTS_KEPT = 200;
export const PANEL_EVENTS_KEPT_DAYS = 7;
/** 一个话题最多带几个 panel_refs */
export const PANEL_REFS_MAX = 8;
/** 一个面板最多声明几个直调只读工具（对齐 Covey core/plugin_manifest.py MAX_MCP_TOOL_DECLS） */
export const PANEL_READ_TOOLS_MAX = 64;
/** 面板摘要的字数、KPI 个数和每格字数（core/mcp_tap.py SUMMARY_*） */
export const PANEL_SUMMARY_MAX_CHARS = 200;
export const PANEL_SUMMARY_KPIS_MAX = 3;
export const PANEL_KPI_KEY_MAX_CHARS = 24;
export const PANEL_KPI_VALUE_MAX_CHARS = 40;
/** 快照默认回放几条、长轮询一次最多给几条、最多挂几秒 */
export const PANEL_SNAPSHOT_EVENTS = 32;
export const PANEL_POLL_EVENTS = 50;
export const PANEL_POLL_WAIT_SECONDS = 15;

/** 事件种类：工具的入参、结果、出错，面板状态，插件后端主动发的事件（core/mcp_tap.py、app/plugins/panel_events.py） */
export const PANEL_EVENT_KINDS = ['tool_input', 'tool_result', 'tool_error', 'panel_state', 'server_event'] as const;
export type PanelEventKind = (typeof PANEL_EVENT_KINDS)[number];
/** KPI 的色调（core/mcp_tap.py SUMMARY_TONES） */
export const PANEL_SUMMARY_TONES = ['ok', 'warn', 'bad', 'info', 'muted', 'neutral', 'blue', 'green', 'amber', 'red'] as const;
export type PanelSummaryTone = (typeof PANEL_SUMMARY_TONES)[number];

/** 超过内联上限的事件内容放在 uploads 里（32 位 hex 的上传编号，7 天后过期，和事件保留期一样长） */
export interface PanelPayloadRef {
  upload_id: string;
  bytes: number;
  sha256: string;
}

export interface PanelSummaryKpi {
  k: string;
  v: string;
  tone?: PanelSummaryTone;
}

/** 插件在工具结果的 _meta.covey_panel 或 panel.event 里给的摘要：顶栏提示和飞书链接卡直接用，宿主不解析插件自己的 JSON */
export interface PanelEventSummary {
  text?: string;
  kpis?: PanelSummaryKpi[];
  attention?: boolean;
}

/** 一条面板事件（panel_events 表的一行，也是 snapshot、events、stream 给页面的单位）。seq 按 (topic_key, plugin_id, panel_id) 递增；
 *  call_id 把同一次工具调用的 tool_input 和 tool_result / tool_error 连起来；payload 与 payload_ref 最多有一个 */
export interface PanelEvent {
  topic_key: string;
  plugin_id: string;
  panel_id: string;
  seq: number;
  kind: PanelEventKind;
  /** Unix 毫秒 */
  ts: number;
  turn_key?: string;
  job_id?: string;
  call_id?: string;
  tool?: string;
  /** call、progress、result、error、event、state */
  phase?: string;
  payload?: Record<string, unknown>;
  payload_ref?: PanelPayloadRef;
  truncated?: boolean;
  summary?: PanelEventSummary;
  /** 插件要求有新事件时自动打开面板（宿主按自己的礼仪决定开不开） */
  auto_open?: boolean;
}

/** 同步条目 panel_event 的单包（key 是 bundle:<插件>:<面板>）：装配好的单文件 HTML，sha256 是它的 UTF-8 字节的哈希 */
export interface PanelBundleData {
  sha256: string;
  bytes: number;
  version: string;
  html: string;
}

/** 话题上的面板索引（SnapshotTopic.panel_refs，每项只带这几样，不放工具 JSON） */
export interface PanelRefSummary {
  plugin_id: string;
  panel_id: string;
  title: string;
  /** 当前装配好的单包的 sha256，拿它请求 bundle?v=（换版本后跟着变） */
  bundle_sha256: string;
  /** 最近一条事件的 seq，没有事件是 0 */
  last_seq: number;
  /** 最近一条事件的时刻（毫秒），没有事件是 0 */
  updated_at: number;
  turn_key?: string;
  attention?: boolean;
  summary?: string;
  /** 面板能直调的只读工具（panel_call 的 tool，最多 PANEL_READ_TOOLS_MAX 个）：mcp 后端列出清单白名单，宿主发 panel_call 前先按它预检；
   *  plugin_rpc 后端不在清单里枚举工具，省略此字段（undefined），宿主免预检直接透传合规 tool，由插件后端按 read_only 核验 */
  read_tools?: string[];
}

/** GET /api/topics/:topicKey/panels/:pluginId/:panelId/snapshot?turn=&limit= 的响应（冷打开、切话题、重连补洞）。stream_mode 告诉页面接下来用 SSE（自托管）还是长轮询（妙搭）；
 *  backend_status 是插件中心里这个插件现在的状态（unknown：插件中心没推过） */
export interface PanelSnapshotResponse {
  topic_key: string;
  plugin_id: string;
  panel_id: string;
  last_seq: number;
  active_turn_key?: string;
  stream_mode: 'sse' | 'long_poll';
  backend_status: 'running' | 'stopped' | 'needs_setup' | 'error_paused' | 'disabled' | 'unknown';
  events: PanelEvent[];
  /** 库里还有更早的事件没给 */
  truncated: boolean;
}

/** GET /api/topics/:topicKey/panels/:pluginId/:panelId/events?after_seq=&turn=&wait=&limit= 的响应（妙搭默认、自托管高压时的长轮询；
 *  自托管优先用同一路径的 stream?after_seq=，text/event-stream，每条 id 是 seq、event 是 panel_event，支持 Last-Event-ID） */
export interface PanelEventsPollResponse {
  last_seq: number;
  events: PanelEvent[];
  /** 内存吃紧或挂着的请求满了没等就回来：页面退避后再来 */
  waited: boolean;
  /** after_seq 比库里留着的还早（或比最新的还大，Covey 那边重排过）：页面回去重拉 snapshot */
  reset?: boolean;
}

/** GET /api/plugins/:pluginId/panels/:panelId/bundle?v= 的响应：包在 JSON 里，直接在浏览器打开这个地址也不会把 HTML 当页面跑 */
export interface PanelBundleResponse {
  plugin_id: string;
  panel_id: string;
  sha256: string;
  bytes: number;
  version: string;
  html: string;
}

/** say 的 panel_origin：宿主确认栏填的，不是沙箱里的脚本直接给的。Covey 核对插件开着、面板绑在这个话题上，
 *  再把它包成 <panel_action ... confirmed="user"> 交给模型 */
export interface SayPanelOrigin {
  plugin_id: string;
  panel_id: string;
  panel_title?: string;
  action: string;
  proposal_id?: string;
  turn_key?: string;
  /** 序列化后不超过 PANEL_STRUCTURED_MAX_BYTES */
  structured?: Record<string, unknown>;
}

/** 轮次上的面板来源（TurnView.panel_origin）：panel_title 是 Covey 按插件清单写的面板名 */
export interface TurnPanelOrigin {
  plugin_id: string;
  panel_id: string;
  panel_title: string;
  action: string;
}

/** panel_call 的回执 data：ok 为 false 时 error 是哪一类（invalid 参数不对、forbidden 没权限或没绑定、timeout 超时、unavailable 插件起不来或出错） */
export interface PanelCallResult {
  ok: boolean;
  plugin_id: string;
  panel_id: string;
  tool: string;
  data?: unknown;
  error?: 'invalid' | 'forbidden' | 'timeout' | 'unavailable';
  message?: string;
}
