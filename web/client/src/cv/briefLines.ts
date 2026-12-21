/* 专项「简报」与单事脉络纯函数数据层：
 * - 对齐后端 T2681 新口径：done_at > 0 认真实交付（含历史做完后标 dropped 的动作），无 done_at 的真放弃不入首屏；
 * - 等你（与看板同源、去“待负责人核对”、每事只列一次、同类暂缓聚合）；
 * - 在推（一件事一线：等你 → 卡住 → 在做 → 待核对 → 将要做全露，话题 15 分钟并行聚步 + 未完成里程碑 + 跨事前置 + 超 5 步折叠）；
 * - 做完了（24 小时 | 3 天 | 7 天窗口自动降档，默认露 8 件，交付直达）；
 * - 底部轻摘要（过滤聊天截图后的正式报告前 5 + 近期决定前 5）；
 * - 完整适配空 / 零检查表 / 短 / 中 / 超长 5 类专项。 */
import type {
  BriefAction,
  ChecklistItem,
  LibraryItem,
  ProjectNote,
  QuestionView,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
  TopicCatalogRow,
} from '@shared/api.interface';
import { type ToneKey } from './look.gen';
import { byId, cut, isMet, ownerSince, ownerTopic, ownerWaits } from './progressData';
import {
  isBlockedChecklist,
  isDoneChecklist,
  isDroppedAction,
  isDroppedChecklist,
  openQuestionKeys,
  openQuestionMap,
  selectProjectStatus,
  selectTopicView,
} from './topicSelectors';
import {
  isDoing,
  itemKind,
  itemName,
  lastWord,
  nextStepOf,
  phaseOf,
  topicRefs,
  waitsOwner,
  type ItemKind,
} from './briefData';
import { toDate } from './format';

/** 并行聚步时间窗：同一步第一个话题开工后 15 分钟内（含）并排为同一步 */
export const PARALLEL_STEP_WINDOW_SEC = 15 * 60;
/** 单事脉络串超过 5 步折叠为：首步 + “… N 步” + 末 3 步 */
export const CHAIN_COLLAPSE_THRESHOLD = 5;
export const CHAIN_TAIL_KEEP = 3;
/** 做完了板块默认直露条数 */
export const DONE_PREVIEW_LIMIT = 8;
/** 底部正式报告与近期决定各自默认展示条数 */
export const SUMMARY_TOP_LIMIT = 5;
/** 未归属活跃话题近 3 天窗口 */
export const LOOSE_TOPIC_WINDOW_SEC = 3 * 86400;

export type DoneWindow = '24h' | '3d' | '7d';

export const DONE_WINDOWS: readonly { key: DoneWindow; label: string; sec: number }[] = [
  { key: '24h', label: '24 小时', sec: 86400 },
  { key: '3d', label: '3 天', sec: 3 * 86400 },
  { key: '7d', label: '7 天', sec: 7 * 86400 },
];

export type DoingStatus = 'owner' | 'stuck' | 'doing' | 'check' | 'next';

export const DOING_ORDER: Record<DoingStatus, number> = {
  owner: 0,
  stuck: 1,
  doing: 2,
  check: 3,
  next: 4,
};

export const DOING_WORD: Record<DoingStatus, string> = {
  owner: '等你',
  stuck: '卡住',
  doing: '在做',
  check: '待核对',
  next: '将要做',
};

export const DOING_CLS: Record<DoingStatus, string> = {
  owner: 'wait',
  stuck: 'stop',
  doing: 'run',
  check: 'check',
  next: 'next',
};

export type BriefHold = 'you' | 'stop' | 'run' | 'idle' | 'done';

export interface LineTopicNode {
  kind: 'topic';
  key: string;
  number: number | null;
  title: string;
  tone: ToneKey;
  word: string;
  doing: boolean;
  waiting: boolean;
  stopped: boolean;
  startedAt: number;
  updatedAt: number;
  archived: boolean;
  phase: string;
  nextStep: string;
  lastWord: string;
  topic?: SnapshotTopic;
}

export interface LineCrossDep {
  itemId: string;
  itemName: string;
  actionId: string;
  actionTitle: string;
}

export interface LineMilestoneNode {
  kind: 'milestone';
  id: string;
  name: string;
  criterion: string;
  itemKind: ItemKind;
  evidence: string;
  gap: string;
  crossDeps: LineCrossDep[];
  item: ChecklistItem;
}

export type LineStepNode = LineTopicNode | LineMilestoneNode;

export interface LineStep {
  id: string;
  kind: 'topics' | 'milestones';
  nodes: LineStepNode[];
}

export interface CollapsedChain {
  collapsed: boolean;
  head: LineStep[];
  hiddenCount: number;
  tail: LineStep[];
}

export interface DetailBranchNode {
  id: string;
  name: string;
  criterion: string;
  itemKind: ItemKind;
  layer: number;
  needs: string[];
  topic: LineTopicNode | null;
  extraTopics: number;
  evidence: string;
  gap: string;
  crossDeps: LineCrossDep[];
}

export interface DetailBranchLayer {
  layer: number;
  nodes: DetailBranchNode[];
}

export interface DetailBranchGraph {
  layers: DetailBranchLayer[];
  edges: { from: string; to: string }[];
  hasBranches: boolean;
}

export interface WaitingEntry {
  key: string;
  kind: 'lead' | 'topic' | 'stopped' | 'item';
  what: string;
  where: string;
  actionId: string;
  actionTitle: string;
  since: number;
  topic?: SnapshotTopic;
  item?: ChecklistItem;
}

export interface WaitingGroup {
  key: string;
  grouped: boolean;
  title: string;
  sub: string;
  since: number;
  entries: WaitingEntry[];
  /** 单条时的主条目（方便渲染直达按钮） */
  primary: WaitingEntry;
}

export interface DoingLine {
  id: string;
  n: number;
  title: string;
  status: DoingStatus;
  statusWord: string;
  statusCls: string;
  note: string;
  noteAt: number;
  lastAt: number;
  steps: LineStep[];
  chain: CollapsedChain;
  topics: LineTopicNode[];
  olderTopicCount: number;
  items: ChecklistItem[];
  unmetItems: ChecklistItem[];
  crossDeps: LineCrossDep[];
  detailGraph: DetailBranchGraph;
  synthetic: boolean;
  /** 该动作仅处于等你状态且已在上方「等你」板块列出，在推区折叠成一行轻提示避免首屏重复 */
  surfacedInWaiting: boolean;
}

export interface DoneLine {
  id: string;
  n: number;
  title: string;
  doneAt: number;
  note: string;
  wasDropped: boolean;
  steps: LineStep[];
  chain: CollapsedChain;
  topics: LineTopicNode[];
  olderTopicCount: number;
  items: ChecklistItem[];
  deliverables: LibraryItem[];
  detailGraph: DetailBranchGraph;
  synthetic: boolean;
}

/** 核心主线一条现在怎样（排序也按它）：断档、等你、在推进、还没到断档、有意暂停 */
export type MainlineTone = 'stalled' | 'owner' | 'running' | 'quiet' | 'paused';

export const MAINLINE_ORDER: Record<MainlineTone, number> = { stalled: 0, owner: 1, running: 2, quiet: 3, paused: 4 };

/** 跳到这件事（主线名字、里程碑）时它是否收在「在推」的等你折叠里：只在「等你」露面的那几件，要先展开折叠才挂到页面上 */
export function inWaitingFold(doing: readonly DoingLine[], actionId: string): boolean {
  return doing.some((d: DoingLine) => d.id === actionId && d.surfacedInWaiting);
}

/** 遗留话题的说法，和负责人状态包里的同一句（Covey app/project/project_lead.py LEFT_WORDS） */
export const MAINLINE_LEFT_WORD: Record<'undeployed' | 'ended', string> = { undeployed: '有提交没部署', ended: '结束后没人接' };

export interface MainlineLeft {
  key: string;
  kind: 'undeployed' | 'ended';
  at: number;
  /** 话题在快照或更早目录里找得到才有（用来写 T 号、跳过去） */
  node: LineTopicNode | null;
}

/** 「核心主线」置顶区的一行：没做完的主线动作（Covey 推的 mainline 事实，页面只拿 stall_at 和自己的时钟比） */
export interface MainlineRow {
  id: string;
  title: string;
  tone: MainlineTone;
  running: number;
  lastAt: number;
  /** 断档了多久（秒），没断档是 0 */
  stalledFor: number;
  nextStep: string;
  paused: string;
  leftovers: MainlineLeft[];
}

/** 没做完的主线动作（Covey 只给没做完、没标 dropped 的带 mainline），断档的最先、断得久的在前，其余按 MAINLINE_ORDER、再按 id */
export function mainlineRows(
  actions: readonly BriefAction[],
  now: number,
  toNode: (ref: string) => LineTopicNode | null = () => null,
): MainlineRow[] {
  const rows: MainlineRow[] = [];
  for (const a of actions) {
    const m = a.mainline;
    if (a.track !== 'mainline' || !m || isDroppedAction(a)) continue;
    const paused: string = (a.paused_reason ?? '').trim();
    const stalledFor: number = !paused && m.stall_at > 0 && now >= m.stall_at ? Math.max(0, now - m.last_at) : 0;
    const tone: MainlineTone = paused
      ? 'paused'
      : m.running > 0
        ? 'running'
        : stalledFor > 0
          ? 'stalled'
          : m.stall_at > 0
            ? 'quiet'
            : 'owner';
    rows.push({
      id: a.id,
      title: a.title,
      tone,
      running: m.running,
      lastAt: m.last_at,
      stalledFor,
      nextStep: (a.next_step ?? '').trim(),
      paused,
      leftovers: m.leftovers.map((left) => ({ key: left.topic, kind: left.kind, at: left.at, node: toNode(left.topic) })),
    });
  }
  return rows.sort(
    (x: MainlineRow, y: MainlineRow) =>
      MAINLINE_ORDER[x.tone] - MAINLINE_ORDER[y.tone] || y.stalledFor - x.stalledFor || numOf(x.id) - numOf(y.id),
  );
}

export type DeliverableFilter = 'reports' | 'screenshots' | 'all';

export interface BriefDeliverables {
  all: LibraryItem[];
  reports: LibraryItem[];
  screenshots: LibraryItem[];
  topReports: LibraryItem[];
}

export interface BriefLinesModel {
  /** 「核心主线」置顶区：没做完的主线动作（加载中、专项已收尾时为空） */
  mainline: MainlineRow[];
  /** 其中断档的条数 */
  mainlineStalled: number;
  waiting: WaitingGroup[];
  waitingCount: number;
  doing: DoingLine[];
  /** 扣除已在「等你」列出的纯等待动作后，真正在推的动作数 */
  activeDoingCount: number;
  allDone: DoneLine[];
  done: DoneLine[];
  windowUsed: DoneWindow;
  windowCounts: Record<DoneWindow, number>;
  /** 7 天三档均为 0 但存在更早真实交付时，自动兜底展示历史交付（手动切档时不启用） */
  doneFallbackAll: boolean;
  looseTopics: SnapshotTopic[];
  deliverables: BriefDeliverables;
  decisions: ProjectNote[];
  milestones: ProjectNote[];
  /** 精简快照下专项详情尚未到达，暂不降级为零动作以免闪出错数 */
  loading: boolean;
  /** 没有任何动作拆解（但可能有话题） */
  unstructured: boolean;
  /** 纯空专项：0 动作、0 检查表、0 话题 */
  emptyProject: boolean;
  /** 专项已收尾或已取消 */
  ended: boolean;
  endedLabel: string;
  hold: BriefHold;
  headSummary: string;
  stripText: string;
}

export interface LinesOptions {
  /** 用户手动指定的「做完了」时间窗；不传则按 24h → 3d → 7d 自动降档 */
  window?: DoneWindow;
  /** 可选更早话题目录，用于补全 >30 天老话题的 T 号与标题 */
  catalog?: readonly TopicCatalogRow[];
  /** 当前数据是否实时在线（控制 stuck 等态） */
  live?: boolean;
  /** 精简快照下 /api/projects/:key 详情是否仍在拉取中 */
  detailPending?: boolean;
}

const numOf = (id: string): number => Number(id.slice(1)) || 0;
const uniq = <T>(list: readonly T[]): T[] => [...new Set(list)];
const secOf = (v: number | string | null | undefined): number => {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  const d: Date | null = toDate(v);
  return d ? d.getTime() / 1000 : 0;
};

/** 识别聊天随手截图，默认过滤出「正式报告与交付」前 5 份 */
export function isChatScreenshot(f: Pick<LibraryItem, 'name' | 'kind' | 'link'>): boolean {
  const name: string = (f.name || '').trim();
  if (!name) return false;
  if (/^web-[0-9a-f]{6,}-.*截图/iu.test(name)) return true;
  if (/^(?:截图|screenshot|screen[_ -]?shot|image|img|wx_camera|wechatimg|feishu[_ -]?img)[-_ .\d]*\.(?:png|jpe?g|webp|gif|bmp)$/iu.test(name)) {
    return true;
  }
  if (f.kind === 'image' && /(?:^|[-_ ])(?:截图|screenshot)(?:[-_ .\d]|$)/iu.test(name)) return true;
  return false;
}

/** 识别正式文档 / 报告 / 链接交付 */
export function isFormalDeliverable(f: Pick<LibraryItem, 'name' | 'kind' | 'link'>): boolean {
  if (isChatScreenshot(f)) return false;
  const name: string = (f.name || '').trim();
  const link: string = (f.link || '').trim();
  if (f.kind === 'report' || f.kind === 'link' || name === '交付') return true;
  if (/\.(?:md|markdown|pdf|docx?|pptx?|xlsx?|csv|tsv|html?|txt|json|jsonl|ya?ml)$/iu.test(name)) return true;
  if (/\.(?:md|pdf|docx?|pptx?|xlsx?|csv|html?)(\?|$)/iu.test(link)) return true;
  if (/(?:报告|方案|评审|复盘|总结|规范|文档|设计|分析|checklist|report|plan|spec)/iu.test(name)) return true;
  return f.kind !== 'image' && f.kind !== 'video';
}

/** 归类专项资料库：正式报告与交付在前，聊天截图独立收口 */
export function selectBriefDeliverables(library: readonly LibraryItem[] | undefined): BriefDeliverables {
  const all: LibraryItem[] = [...(library ?? [])]
    .map((f: LibraryItem, idx: number) => ({ f, idx }))
    .sort((a, b) => secOf(b.f.at) - secOf(a.f.at) || b.idx - a.idx)
    .map((x) => x.f);
  const screenshots: LibraryItem[] = [];
  const reports: LibraryItem[] = [];
  const otherImages: LibraryItem[] = [];
  for (const f of all) {
    if (isChatScreenshot(f)) screenshots.push(f);
    else if (isFormalDeliverable(f)) reports.push(f);
    else otherImages.push(f);
  }
  // 若正式报告不足 5 份且存在非聊天截图的正式图表（如样张/架构图），顺延补入 reports 尾部
  const orderedReports: LibraryItem[] = reports.length >= SUMMARY_TOP_LIMIT ? reports : [...reports, ...otherImages];
  return {
    all,
    reports: orderedReports,
    screenshots,
    topReports: orderedReports.slice(0, SUMMARY_TOP_LIMIT),
  };
}

/** 按步骤数计算超 5 步折叠结构：首步 + “… N 步” + 末 3 步 */
export function collapseChain(steps: readonly LineStep[]): CollapsedChain {
  if (steps.length <= CHAIN_COLLAPSE_THRESHOLD) {
    return { collapsed: false, head: [...steps], hiddenCount: 0, tail: [] };
  }
  const head: LineStep[] = steps.slice(0, 1);
  const tail: LineStep[] = steps.slice(-CHAIN_TAIL_KEEP);
  const hiddenCount: number = Math.max(0, steps.length - head.length - tail.length);
  return { collapsed: hiddenCount > 0, head, hiddenCount, tail };
}

const cmpTopicNumber = (a: LineTopicNode, b: LineTopicNode): number =>
  (a.number ?? Number.MAX_SAFE_INTEGER) - (b.number ?? Number.MAX_SAFE_INTEGER) ||
  a.key.localeCompare(b.key);

/** 按真实开工时间把话题聚成步骤：
 *  - 有 started_at 的节点按开工时间升序，与当前步首话题开工差 <= 15 分钟并排为同一步，步内按编号升序；
 *  - 缺 started_at 的节点绝不用 updated_at / row.at 替代，按话题编号升序插入且绝不参与并行并排。 */
export function groupTopicsIntoSteps(topics: readonly LineTopicNode[]): LineStep[] {
  if (!topics.length) return [];
  const known: LineTopicNode[] = topics
    .filter((n: LineTopicNode) => n.startedAt > 0)
    .sort((a: LineTopicNode, b: LineTopicNode) => a.startedAt - b.startedAt || cmpTopicNumber(a, b));
  const unknown: LineTopicNode[] = topics
    .filter((n: LineTopicNode) => n.startedAt <= 0)
    .sort(cmpTopicNumber);

  let ordered: LineTopicNode[];
  if (!known.length) {
    ordered = unknown;
  } else if (!unknown.length) {
    ordered = known;
  } else {
    const slots: LineTopicNode[][] = Array.from({ length: known.length + 1 }, () => []);
    for (const u of unknown) {
      const uNum: number = u.number ?? Number.MAX_SAFE_INTEGER;
      let insertAt = 0;
      for (let i = 0; i < known.length; i++) {
        const kNum: number = known[i].number ?? Number.MAX_SAFE_INTEGER;
        if (kNum < uNum) insertAt = i + 1;
      }
      slots[insertAt].push(u);
    }
    ordered = [];
    for (let i = 0; i < known.length; i++) {
      if (slots[i].length) ordered.push(...slots[i]);
      ordered.push(known[i]);
    }
    if (slots[known.length].length) ordered.push(...slots[known.length]);
  }

  const steps: LineStep[] = [];
  let stepStart = 0;
  for (const node of ordered) {
    const t0: number = node.startedAt > 0 ? node.startedAt : 0;
    const prev: LineStep | undefined = steps[steps.length - 1];
    if (prev && t0 > 0 && stepStart > 0 && t0 - stepStart <= PARALLEL_STEP_WINDOW_SEC) {
      prev.nodes.push(node);
    } else {
      stepStart = t0;
      steps.push({ id: `ts-${steps.length}-${node.key}`, kind: 'topics', nodes: [node] });
    }
  }
  for (const step of steps) {
    if (step.nodes.length > 1) {
      (step.nodes as LineTopicNode[]).sort(cmpTopicNumber);
    }
  }
  return steps;
}

/** ASAP 拓扑分层（防环），既用于未完成里程碑步，也用于单事展开的多分支小轨 */
function topoLayerMap(ids: readonly string[], needsOf: (id: string) => readonly string[]): Map<string, number> {
  const idSet = new Set<string>(ids);
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const visit = (id: string): number => {
    const known: number | undefined = depth.get(id);
    if (known !== undefined) return known;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    let maxNeed = -1;
    for (const dep of needsOf(id)) {
      if (idSet.has(dep) && dep !== id) {
        maxNeed = Math.max(maxNeed, visit(dep));
      }
    }
    visiting.delete(id);
    const layer: number = maxNeed + 1;
    depth.set(id, layer);
    return layer;
  };
  for (const id of ids) visit(id);
  return depth;
}

/** 构造单事展开后的细粒度分支小轨（覆盖并行分叉与下游汇流） */
function buildDetailGraph(
  items: readonly ChecklistItem[],
  resolveTopic: (ref: string) => LineTopicNode | null,
  crossDepOf: (it: ChecklistItem) => LineCrossDep[],
): DetailBranchGraph {
  const visible: ChecklistItem[] = items.filter((it: ChecklistItem) => !isDroppedChecklist(it));
  if (!visible.length) return { layers: [], edges: [], hasBranches: false };
  const byKey = new Map<string, ChecklistItem>(visible.map((it: ChecklistItem) => [it.id, it]));
  const ids: string[] = [...byKey.keys()].sort(byId);
  const layersMap: Map<string, number> = topoLayerMap(ids, (id: string) => byKey.get(id)?.needs ?? []);
  const edges: { from: string; to: string }[] = [];
  const byLayer = new Map<number, DetailBranchNode[]>();
  for (const id of ids) {
    const it: ChecklistItem = byKey.get(id) as ChecklistItem;
    const internalNeeds: string[] = (it.needs ?? []).filter((dep: string) => byKey.has(dep) && dep !== id);
    for (const dep of internalNeeds) edges.push({ from: dep, to: id });
    const refs: string[] = topicRefs(it);
    const resolved: LineTopicNode[] = refs.map(resolveTopic).filter((x): x is LineTopicNode => x !== null);
    const layer: number = layersMap.get(id) ?? 0;
    const node: DetailBranchNode = {
      id,
      name: itemName(it),
      criterion: it.criterion,
      itemKind: itemKind(it),
      layer,
      needs: internalNeeds,
      topic: resolved[0] ?? null,
      extraTopics: Math.max(0, resolved.length - 1),
      evidence: it.evidence || '',
      gap: it.gap || '',
      crossDeps: crossDepOf(it),
    };
    const arr: DetailBranchNode[] = byLayer.get(layer) ?? [];
    arr.push(node);
    byLayer.set(layer, arr);
  }
  const layers: DetailBranchLayer[] = [...byLayer.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([layer, nodes]) => ({ layer, nodes }));
  const hasBranches: boolean = visible.length >= 2 && (layers.some((l) => l.nodes.length > 1) || edges.length > 0);
  return { layers, edges, hasBranches };
}

const DEFER_PATTERN = /暂缓|待命|待定|搁置|暂停|等你决定|等待你|待确认|等拍板|等.*排期|等.*通知|待.*排期|暂不/u;

/** 为「等你」中的检查表等待项计算同类聚合键：识别暂缓待命与同动作重复等待 */
function deferGroupKey(entry: WaitingEntry): string {
  if (entry.kind !== 'item') return '';
  const gap: string = (entry.item?.gap || entry.what || '').trim();
  if (DEFER_PATTERN.test(gap)) {
    return 'defer:paused';
  }
  const normalized: string = gap.replace(/\s+/gu, ' ').slice(0, 24);
  if (normalized) return `same:${entry.actionId}:${normalized}`;
  return entry.actionId ? `act:${entry.actionId}` : '';
}

/** 聚合同类暂缓/待命项为 1 行，同时保证每件事只列一次 */
export function groupWaitingEntries(entries: readonly WaitingEntry[]): WaitingGroup[] {
  const ordered: WaitingEntry[] = [...entries].sort(
    (a: WaitingEntry, b: WaitingEntry) => (a.since || Infinity) - (b.since || Infinity) || a.key.localeCompare(b.key),
  );
  const buckets = new Map<string, WaitingEntry[]>();
  const keyOrder: string[] = [];
  for (const e of ordered) {
    const gk: string = deferGroupKey(e);
    if (!gk) {
      keyOrder.push(`single:${e.key}`);
      buckets.set(`single:${e.key}`, [e]);
      continue;
    }
    const list: WaitingEntry[] | undefined = buckets.get(gk);
    if (list) list.push(e);
    else {
      keyOrder.push(gk);
      buckets.set(gk, [e]);
    }
  }
  const out: WaitingGroup[] = [];
  for (const k of keyOrder) {
    const list: WaitingEntry[] = buckets.get(k) ?? [];
    if (!list.length) continue;
    const first: WaitingEntry = list[0];
    if (list.length === 1) {
      out.push({
        key: first.key,
        grouped: false,
        title: first.what,
        sub: first.where,
        since: first.since,
        entries: list,
        primary: first,
      });
      continue;
    }
    const since: number = list.reduce((min: number, x: WaitingEntry) => (x.since && x.since < min ? x.since : min), first.since || 0);
    const isDefer: boolean = k.startsWith('defer:');
    const actionTitles: string[] = Array.from(
      new Set(list.map((x: WaitingEntry) => x.actionTitle.trim()).filter(Boolean)),
    );
    const sameAction: string = actionTitles.length === 1 ? actionTitles[0] : '';
    const names: string[] = (
      isDefer && actionTitles.length > 1
        ? actionTitles.slice(0, 3).map((t: string) => `「${cut(t, 14)}」`)
        : list.slice(0, 2).map((x: WaitingEntry) => (x.item ? itemName(x.item) : cut(x.what, 16)))
    );
    const headTitle: string = isDefer
      ? sameAction
        ? `「${cut(sameAction, 18)}」暂缓待命 ${list.length} 项`
        : `暂缓待命 ${list.length} 项`
      : first.actionTitle
        ? `「${cut(first.actionTitle, 18)}」待你处理 ${list.length} 项`
        : `${cut(first.what, 18)}（共 ${list.length} 项）`;
    const summary: string = isDefer && actionTitles.length > 1
      ? `${names.join('、')}${actionTitles.length > 3 ? ` 等 ${actionTitles.length} 件事` : ''}`
      : `${names.join('、')}${list.length > 2 ? ` 等 ${list.length} 项` : ''}`;
    out.push({
      key: `grp:${k}`,
      grouped: true,
      title: headTitle,
      sub: summary,
      since,
      entries: list,
      primary: first,
    });
  }
  return out;
}

/** 构造在推动作的未完成里程碑步骤（按内部依赖 ASAP 分层，跨事前置标出目标动作） */
function buildUnmetMilestoneSteps(
  unmetItems: readonly ChecklistItem[],
  crossDepOf: (it: ChecklistItem) => LineCrossDep[],
): { steps: LineStep[]; crossDeps: LineCrossDep[] } {
  if (!unmetItems.length) return { steps: [], crossDeps: [] };
  const byKey = new Map<string, ChecklistItem>(unmetItems.map((it: ChecklistItem) => [it.id, it]));
  const ids: string[] = [...byKey.keys()].sort(byId);
  const depthMap: Map<string, number> = topoLayerMap(ids, (id: string) => byKey.get(id)?.needs ?? []);
  const byLayer = new Map<number, LineMilestoneNode[]>();
  const allCross: LineCrossDep[] = [];
  const seenCross = new Set<string>();
  for (const id of ids) {
    const it: ChecklistItem = byKey.get(id) as ChecklistItem;
    const crossDeps: LineCrossDep[] = crossDepOf(it);
    for (const cd of crossDeps) {
      const ck = `${cd.actionId}:${cd.itemId}`;
      if (!seenCross.has(ck)) {
        seenCross.add(ck);
        allCross.push(cd);
      }
    }
    const layer: number = depthMap.get(id) ?? 0;
    const node: LineMilestoneNode = {
      kind: 'milestone',
      id: it.id,
      name: itemName(it),
      criterion: it.criterion,
      itemKind: itemKind(it),
      evidence: it.evidence || '',
      gap: it.gap || '',
      crossDeps,
      item: it,
    };
    const bucket: LineMilestoneNode[] = byLayer.get(layer) ?? [];
    bucket.push(node);
    byLayer.set(layer, bucket);
  }
  const steps: LineStep[] = [...byLayer.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([layer, nodes]) => ({
      id: `ms-${layer}-${nodes[0].id}`,
      kind: 'milestones',
      nodes,
    }));
  return { steps, crossDeps: allCross };
}

/** 构造「一件事一线」的完整简报模型 */
export function linesOf(
  p: Pick<
    SnapshotProject,
    'key' | 'status' | 'status_reason' | 'lead_topic_key' | 'goal' | 'background' | 'checklist' | 'actions' | 'library' | 'decisions' | 'milestones' | 'older_topic_count'
  >,
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  now: number = Date.now() / 1000,
  opts: LinesOptions = {},
): BriefLinesModel {
  const live: boolean = opts.live ?? true;
  const loading: boolean = Boolean(
    opts.detailPending && p.actions === undefined && p.checklist === undefined,
  );
  const qBy: Map<string, QuestionView> = openQuestionMap(snap);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const viewOpts = { qKeys, now, live };

  const itemsById = new Map<string, ChecklistItem>((p.checklist ?? []).map((it: ChecklistItem) => [it.id, it]));
  const members: SnapshotTopic[] = snap.topics.filter(
    (t: SnapshotTopic) => t.kind === 'topic' && t.project_key === p.key,
  );
  const topicByKey = new Map<string, SnapshotTopic>();
  const topicByNumber = new Map<number, SnapshotTopic>();
  for (const t of snap.topics) {
    if (t.kind !== 'topic') continue;
    topicByKey.set(t.key, t);
    if (t.number) topicByNumber.set(t.number, t);
  }
  const catalogByKey = new Map<string, TopicCatalogRow>();
  const catalogByNumber = new Map<number, TopicCatalogRow>();
  for (const row of opts.catalog ?? []) {
    catalogByKey.set(row.key, row);
    if (row.number) catalogByNumber.set(row.number, row);
  }

  const normalizeTopicRef = (ref: string): string => {
    const trimmed: string = (ref || '').trim();
    if (!trimmed) return '';
    if (topicByKey.has(trimmed) || catalogByKey.has(trimmed)) return trimmed;
    const m: RegExpExecArray | null = /^[Tt]?(\d{1,6})$/u.exec(trimmed);
    if (m) {
      const n = Number(m[1]);
      return topicByNumber.get(n)?.key ?? catalogByNumber.get(n)?.key ?? trimmed;
    }
    return trimmed;
  };

  const toTopicNode = (ref: string): LineTopicNode | null => {
    const key: string = normalizeTopicRef(ref);
    if (!key) return null;
    const t: SnapshotTopic | undefined = topicByKey.get(key);
    if (t) {
      const v = selectTopicView(t, viewOpts);
      return {
        kind: 'topic',
        key: t.key,
        number: t.number,
        title: t.title,
        tone: v.tone,
        word: v.word,
        doing: isDoing(t),
        waiting: waitsOwner(t, qKeys),
        stopped: v.stopped || v.stuck,
        startedAt: t.started_at && t.started_at > 0 ? t.started_at : 0,
        updatedAt: t.updated_at || 0,
        archived: false,
        phase: phaseOf(t),
        nextStep: nextStepOf(t),
        lastWord: lastWord(t),
        topic: t,
      };
    }
    const row: TopicCatalogRow | undefined = catalogByKey.get(key);
    if (row) {
      return {
        kind: 'topic',
        key: row.key,
        number: row.number,
        title: row.title || (row.number ? `T${row.number}` : '更早话题'),
        tone: 'done',
        word: '做完',
        doing: false,
        waiting: false,
        stopped: false,
        startedAt: 0,
        updatedAt: row.at || 0,
        archived: true,
        phase: '',
        nextStep: '',
        lastWord: row.essence || '',
      };
    }
    return null;
  };

  // 先为所有有效动作建条目归属映射（用于跨事前置定位目标动作和等你行标明所属事项）
  const rawActions: BriefAction[] = [...(p.actions ?? [])].sort((a, b) => numOf(a.id) - numOf(b.id));
  const itemOwnerAction = new Map<string, BriefAction>();
  const topicOwnerAction = new Map<string, BriefAction>();
  for (const a of rawActions) {
    const trulyDropped: boolean = isDroppedAction(a) && !(a.done_at && a.done_at > 0);
    if (trulyDropped) continue;
    for (const cid of a.items) {
      if (!itemOwnerAction.has(cid)) itemOwnerAction.set(cid, a);
    }
    for (const ref of a.topics) {
      const tk = normalizeTopicRef(ref);
      if (tk && !topicOwnerAction.has(tk)) topicOwnerAction.set(tk, a);
    }
  }

  // 交付物按话题编号建索引，便于做完行尾直达交付
  const deliverables: BriefDeliverables = selectBriefDeliverables(p.library);
  const filesByTopicNumber = new Map<number, LibraryItem[]>();
  for (const f of deliverables.reports) {
    if (f.topic_number) {
      const arr = filesByTopicNumber.get(f.topic_number) ?? [];
      arr.push(f);
      filesByTopicNumber.set(f.topic_number, arr);
    }
  }

  const doing: DoingLine[] = [];
  const allDone: DoneLine[] = [];
  const claimedTopicKeys = new Set<string>();

  for (const a of rawActions) {
    const dropped: boolean = isDroppedAction(a);
    const hasDoneAt: boolean = typeof a.done_at === 'number' && Number.isFinite(a.done_at) && a.done_at > 0;
    // 真放弃（标了 dropped 且无 done_at）：既不进在推也不进做完了
    if (dropped && !hasDoneAt) continue;

    const items: ChecklistItem[] = a.items
      .map((cid: string) => itemsById.get(cid))
      .filter((it): it is ChecklistItem => Boolean(it));
    const unmetItems: ChecklistItem[] = items.filter((it: ChecklistItem) => !isMet(it.state));

    // 合并动作挂载的话题与条目交付/参与的话题，去重
    const rawRefs: string[] = uniq([
      ...a.topics,
      ...items.flatMap((it: ChecklistItem) => topicRefs(it)),
    ].map(normalizeTopicRef).filter(Boolean));
    const resolvedTopics: LineTopicNode[] = [];
    let olderTopicCount = 0;
    for (const rk of rawRefs) {
      const node: LineTopicNode | null = toTopicNode(rk);
      if (node) {
        resolvedTopics.push(node);
        claimedTopicKeys.add(node.key);
      } else {
        olderTopicCount += 1;
      }
    }

    const snapTopics: SnapshotTopic[] = resolvedTopics
      .map((n: LineTopicNode) => n.topic)
      .filter((t): t is SnapshotTopic => Boolean(t));
    const hasLiveTopic: boolean = resolvedTopics.some((n: LineTopicNode) => n.doing || n.waiting);
    const allItemsDropped: boolean = items.length > 0 && items.every((it: ChecklistItem) => isDroppedChecklist(it));
    const legacyDelivered: boolean = !dropped && !hasLiveTopic && items.length > 0 && unmetItems.length === 0 && items.some((it: ChecklistItem) => isDoneChecklist(it));

    // 动作没标 dropped、没活话题、也没 done_at，但条目全被标 dropped：视为真放弃，不进在推也不进做完
    if (!hasDoneAt && allItemsDropped && !hasLiveTopic) continue;

    const crossDepOf = (it: ChecklistItem): LineCrossDep[] => {
      const out: LineCrossDep[] = [];
      for (const depId of it.needs ?? []) {
        if (a.items.includes(depId)) continue;
        const depItem: ChecklistItem | undefined = itemsById.get(depId);
        if (!depItem || isMet(depItem.state)) continue;
        const targetAct: BriefAction | undefined = itemOwnerAction.get(depId);
        out.push({
          itemId: depId,
          itemName: itemName(depItem),
          actionId: targetAct?.id ?? '',
          actionTitle: targetAct?.title ?? '',
        });
      }
      return out;
    };

    const topicSteps: LineStep[] = groupTopicsIntoSteps(resolvedTopics);
    const orderedTopics: LineTopicNode[] = topicSteps.flatMap((s: LineStep) => s.nodes as LineTopicNode[]);
    const detailGraph: DetailBranchGraph = buildDetailGraph(items, toTopicNode, crossDepOf);

    // 判定进「做完了」还是「在推」：
    // 1) 标了 dropped 且有 done_at → 历史真实交付，归入「做完了」；
    // 2) 未标 dropped 且无活话题且无未满足条目且（hasDoneAt 或 legacyDelivered）→ 归入「做完了」；
    // 3) 其余未标 dropped 的动作 → 归入「在推」。
    const isFinishedDelivery: boolean =
      (dropped && hasDoneAt) ||
      (!dropped && !hasLiveTopic && unmetItems.length === 0 && (hasDoneAt || legacyDelivered));

    if (isFinishedDelivery) {
      const itemDoneMax: number = items.reduce(
        (m: number, it: ChecklistItem) => Math.max(m, it.done_at ?? (isDoneChecklist(it) ? it.at : 0)),
        0,
      );
      const topicAtMax: number = resolvedTopics.reduce((m: number, t: LineTopicNode) => Math.max(m, t.updatedAt), 0);
      const doneAt: number = hasDoneAt ? (a.done_at as number) : (itemDoneMax || topicAtMax || a.at || 0);
      const matchedFiles: LibraryItem[] = [];
      const seenFileKeys = new Set<string>();
      for (const tn of resolvedTopics) {
        if (!tn.number) continue;
        for (const f of filesByTopicNumber.get(tn.number) ?? []) {
          const fk = `${f.id ?? ''}:${f.name}:${f.link ?? ''}`;
          if (!seenFileKeys.has(fk)) {
            seenFileKeys.add(fk);
            matchedFiles.push(f);
          }
        }
      }
      allDone.push({
        id: a.id,
        n: numOf(a.id),
        title: a.title,
        doneAt,
        note: a.note || '',
        wasDropped: dropped,
        steps: topicSteps,
        chain: collapseChain(topicSteps),
        topics: orderedTopics,
        olderTopicCount,
        items,
        deliverables: matchedFiles,
        detailGraph,
        synthetic: false,
      });
      continue;
    }

    // 「在推」状态：等你 → 卡住 → 在做 → 待核对 → 将要做
    const hasOwnerItem: boolean = unmetItems.some((it: ChecklistItem) => ownerWaits(it));
    const hasOwnerTopic: boolean = resolvedTopics.some((n: LineTopicNode) => n.waiting);
    const hasBlockedItem: boolean = unmetItems.some((it: ChecklistItem) => isBlockedChecklist(it));
    const hasStoppedTopic: boolean = snapTopics.some((t: SnapshotTopic) => {
      const v = selectTopicView(t, viewOpts);
      return v.stopped || v.stuck;
    });
    const hasDoingTopic: boolean = resolvedTopics.some((n: LineTopicNode) => n.doing);

    const status: DoingStatus = hasOwnerItem || hasOwnerTopic
      ? 'owner'
      : hasBlockedItem || hasStoppedTopic
        ? 'stuck'
        : hasDoingTopic
          ? 'doing'
          : resolvedTopics.length > 0
            ? 'check'
            : 'next';

    const { steps: milestoneSteps, crossDeps } = buildUnmetMilestoneSteps(unmetItems, crossDepOf);
    const steps: LineStep[] = [...topicSteps, ...milestoneSteps];
    const lastAt: number = Math.max(
      a.at || 0,
      ...resolvedTopics.map((t: LineTopicNode) => t.updatedAt || t.startedAt || 0),
      ...items.map((it: ChecklistItem) => it.at || 0),
    );

    doing.push({
      id: a.id,
      n: numOf(a.id),
      title: a.title,
      status,
      statusWord: DOING_WORD[status],
      statusCls: DOING_CLS[status],
      note: a.note || '',
      noteAt: a.at || 0,
      lastAt,
      steps,
      chain: collapseChain(steps),
      topics: orderedTopics,
      olderTopicCount,
      items,
      unmetItems,
      crossDeps,
      detailGraph,
      synthetic: false,
      surfacedInWaiting: false,
    });
  }

  // 零动作（刚建、零检查表或负责人还没拆动作）自适应：把成员话题按活跃/完成直接投影成单事线；
  // 精简快照详情尚未到达（loading === true）时绝不走零动作退路，避免把 660 个成员话题误闪为「做完了 48 件」
  const validActionCount: number = doing.length + allDone.length;
  const unstructured: boolean = !loading && validActionCount === 0;
  if (unstructured) {
    const memberNodes: LineTopicNode[] = members
      .map((t: SnapshotTopic) => toTopicNode(t.key))
      .filter((n): n is LineTopicNode => n !== null);
    for (const node of memberNodes) {
      claimedTopicKeys.add(node.key);
      const t = node.topic as SnapshotTopic;
      const v = selectTopicView(t, viewOpts);
      const singleStep: LineStep[] = [{ id: `syn-${node.key}`, kind: 'topics', nodes: [node] }];
      const emptyGraph: DetailBranchGraph = { layers: [], edges: [], hasBranches: false };
      if (node.waiting || v.stopped || v.stuck || node.doing) {
        const status: DoingStatus = node.waiting ? 'owner' : (v.stopped || v.stuck) ? 'stuck' : 'doing';
        doing.push({
          id: `topic:${node.key}`,
          n: node.number ?? 0,
          title: node.title,
          status,
          statusWord: DOING_WORD[status],
          statusCls: DOING_CLS[status],
          note: node.nextStep || node.phase || node.lastWord || '',
          noteAt: node.updatedAt,
          lastAt: node.updatedAt,
          steps: singleStep,
          chain: collapseChain(singleStep),
          topics: [node],
          olderTopicCount: 0,
          items: [],
          unmetItems: [],
          crossDeps: [],
          detailGraph: emptyGraph,
          synthetic: true,
          surfacedInWaiting: false,
        });
      } else {
        const files: LibraryItem[] = node.number ? (filesByTopicNumber.get(node.number) ?? []) : [];
        allDone.push({
          id: `topic:${node.key}`,
          n: node.number ?? 0,
          title: node.title,
          doneAt: node.updatedAt || node.startedAt || 0,
          note: node.lastWord || '',
          wasDropped: false,
          steps: singleStep,
          chain: collapseChain(singleStep),
          topics: [node],
          olderTopicCount: 0,
          items: [],
          deliverables: files,
          detailGraph: emptyGraph,
          synthetic: true,
        });
      }
    }
    // 已加载的更早话题（如零检查表老专项，近 30 天内话题为 0）也投影入做完记录，避免空屏
    for (const row of opts.catalog ?? []) {
      if (claimedTopicKeys.has(row.key)) continue;
      const node: LineTopicNode | null = toTopicNode(row.key);
      if (!node) continue;
      claimedTopicKeys.add(row.key);
      const singleStep: LineStep[] = [{ id: `syn-${node.key}`, kind: 'topics', nodes: [node] }];
      allDone.push({
        id: `topic:${node.key}`,
        n: node.number ?? 0,
        title: node.title,
        doneAt: node.updatedAt || 0,
        note: node.lastWord || '',
        wasDropped: false,
        steps: singleStep,
        chain: collapseChain(singleStep),
        topics: [node],
        olderTopicCount: 0,
        items: [],
        deliverables: node.number ? (filesByTopicNumber.get(node.number) ?? []) : [],
        detailGraph: { layers: [], edges: [], hasBranches: false },
        synthetic: true,
      });
    }
  }

  // 在推排序：等你 → 卡住 → 在做 → 待核对 → 将要做；同级按最后动静从新到旧
  doing.sort(
    (a: DoingLine, b: DoingLine) =>
      DOING_ORDER[a.status] - DOING_ORDER[b.status] || b.lastAt - a.lastAt || a.n - b.n,
  );
  // 做完了排序：按 doneAt 从新到旧
  allDone.sort((a: DoneLine, b: DoneLine) => b.doneAt - a.doneAt || b.n - a.n);

  // 未归属活跃/近 3 天话题（有动作拆解且详情已到时才单列提示，保证在跑话题永不消失）
  const looseTopics: SnapshotTopic[] = unstructured || loading
    ? []
    : members
        .filter((t: SnapshotTopic) => {
          if (claimedTopicKeys.has(t.key)) return false;
          const v = selectTopicView(t, viewOpts);
          if (v.live || v.pressing || v.unreadResult) return true;
          return t.updated_at > 0 && now - t.updated_at <= LOOSE_TOPIC_WINDOW_SEC;
        })
        .sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at);

  // 构造「等你」板块（与看板口径一致、不含待负责人核对、每事只列一次、同类暂缓聚合）
  const waitingRaw: WaitingEntry[] = [];
  const listedTopics = new Set<string>();
  const lq: QuestionView | undefined = p.lead_topic_key ? qBy.get(p.lead_topic_key) : undefined;
  if (lq?.questions[0]) {
    waitingRaw.push({
      key: `l:${lq.token}`,
      kind: 'lead',
      what: `要你定：${lq.questions[0].question}`,
      where: '负责人在问',
      actionId: '',
      actionTitle: '',
      since: lq.asked_at ?? 0,
    });
  }
  for (const t of members) {
    if (waitsOwner(t, qKeys)) {
      listedTopics.add(t.key);
      const q: QuestionView | undefined = qBy.get(t.key);
      const act: BriefAction | undefined = topicOwnerAction.get(t.key);
      waitingRaw.push({
        key: `t:${t.key}`,
        kind: 'topic',
        what: q?.questions[0]?.question
          ? `要你定：${q.questions[0].question}`
          : (t.progress?.waiting || '').trim() || '有事等你定',
        where: act ? `「${cut(act.title, 20)}」· T${t.number}` : `T${t.number} ${cut(t.title, 20)}`,
        actionId: act?.id ?? '',
        actionTitle: act?.title ?? '',
        since: q?.asked_at ?? t.updated_at,
        topic: t,
      });
    }
  }
  for (const t of members) {
    if (listedTopics.has(t.key)) continue;
    if (selectTopicView(t, viewOpts).stopped) {
      listedTopics.add(t.key);
      const act: BriefAction | undefined = topicOwnerAction.get(t.key);
      waitingRaw.push({
        key: `s:${t.key}`,
        kind: 'stopped',
        what: '已停住，待决定继续或结束',
        where: act ? `「${cut(act.title, 20)}」· T${t.number}` : `T${t.number} ${cut(t.title, 20)}`,
        actionId: act?.id ?? '',
        actionTitle: act?.title ?? '',
        since: t.updated_at,
        topic: t,
      });
    }
  }
  for (const it of itemsById.values()) {
    if (isMet(it.state) || !ownerWaits(it)) continue;
    const boundTopic: SnapshotTopic | undefined = ownerTopic(it, snap.topics);
    // 若这条检查项绑定的话题已在问题卡或停住里列出，每事只列一次，不重复
    if (boundTopic && listedTopics.has(boundTopic.key)) continue;
    const act: BriefAction | undefined = itemOwnerAction.get(it.id);
    waitingRaw.push({
      key: `i:${it.id}`,
      kind: 'item',
      what: (it.gap || '').trim() || itemName(it),
      where: act ? `「${cut(act.title, 20)}」` : itemName(it),
      actionId: act?.id ?? '',
      actionTitle: act?.title ?? '',
      since: ownerSince(it),
      topic: boundTopic,
      item: it,
    });
  }
  const waiting: WaitingGroup[] = loading ? [] : groupWaitingEntries(waitingRaw);
  const waitingCount: number = loading ? 0 : waitingRaw.length;
  const waitingActionIds = new Set<string>(
    waitingRaw.map((w: WaitingEntry) => w.actionId).filter(Boolean),
  );
  for (const d of doing) {
    d.surfacedInWaiting =
      d.status === 'owner'
      && waitingActionIds.has(d.id)
      && !d.topics.some((t: LineTopicNode) => t.doing);
  }
  const activeDoingCount: number = doing.filter((d: DoingLine) => !d.surfacedInWaiting).length;

  // 「做完了」24h | 3d | 7d 分档与无数据自动降档
  const inWindow = (d: DoneLine, sec: number): boolean => d.doneAt > 0 && now - d.doneAt <= sec;
  const done24h: DoneLine[] = allDone.filter((d) => inWindow(d, DONE_WINDOWS[0].sec));
  const done3d: DoneLine[] = allDone.filter((d) => inWindow(d, DONE_WINDOWS[1].sec));
  const done7d: DoneLine[] = allDone.filter((d) => inWindow(d, DONE_WINDOWS[2].sec));
  const windowCounts: Record<DoneWindow, number> = {
    '24h': done24h.length,
    '3d': done3d.length,
    '7d': done7d.length,
  };
  const byWindow: Record<DoneWindow, DoneLine[]> = {
    '24h': done24h,
    '3d': done3d,
    '7d': done7d,
  };
  const autoWindow: DoneWindow =
    done24h.length > 0 ? '24h' : done3d.length > 0 ? '3d' : '7d';
  const windowUsed: DoneWindow = opts.window ?? autoWindow;
  const doneFallbackAll: boolean = !opts.window && done7d.length === 0 && allDone.length > 0;
  const done: DoneLine[] = doneFallbackAll ? allDone : byWindow[windowUsed];

  // 近期决定与里程碑（倒序取最新 5 条）
  const decisions: ProjectNote[] = [...(p.decisions ?? [])]
    .sort((a: ProjectNote, b: ProjectNote) => b.at - a.at)
    .slice(0, SUMMARY_TOP_LIMIT);
  const milestones: ProjectNote[] = [...(p.milestones ?? [])]
    .sort((a: ProjectNote, b: ProjectNote) => b.at - a.at)
    .slice(0, SUMMARY_TOP_LIMIT);

  // 专项真实状态（先读项目终态，绝不因为无检查表/无动作或详情未到误报「还没开始」）
  const projSt = selectProjectStatus(p);
  const ended: boolean = projSt.finished || projSt.cancelled || projSt.ownerStopped;
  const endedLabel: string = projSt.finished ? '已收尾' : projSt.cancelled ? '已取消' : projSt.ownerStopped ? '已停止' : '';
  const emptyProject: boolean =
    !loading
    && !ended
    && validActionCount === 0
    && members.length === 0
    && (opts.catalog?.length ?? 0) === 0
    && !(p.older_topic_count && p.older_topic_count > 0)
    && itemsById.size === 0;

  const mainline: MainlineRow[] = loading || ended ? [] : mainlineRows(rawActions, now, toTopicNode);
  const mainlineStalled: number = mainline.filter((row: MainlineRow) => row.tone === 'stalled').length;
  const hasStuck: boolean = doing.some((d) => d.status === 'stuck');
  const hasRunning: boolean = doing.some((d) => d.status === 'doing' || d.status === 'check');
  // 主线断档和卡住一样标红：头部先写“主线断档 N”，圆点不能还是蓝的或灰的
  const hold: BriefHold = loading
    ? 'idle'
    : waitingCount > 0
      ? 'you'
      : hasStuck || mainlineStalled > 0
        ? 'stop'
        : hasRunning
          ? 'run'
          : ended || (doing.length === 0 && allDone.length > 0)
            ? 'done'
            : 'idle';

  // 头部与直达条跟随实际落档时间窗（24h / 近 3 天 / 近 7 天 / 共做完），且省略为 0 的分段
  const doneWindowPrefix: string =
    windowUsed === '24h' ? '24 小时' : windowUsed === '3d' ? '近 3 天' : '近 7 天';
  const donePhrase: string = doneFallbackAll
    ? (allDone.length > 0 ? `共做完 ${allDone.length} 件` : '')
    : done.length > 0
      ? `${doneWindowPrefix}做完 ${done.length} 件`
      : '';
  const summaryParts: string[] = [];
  if (mainlineStalled > 0) summaryParts.push(`主线断档 ${mainlineStalled}`);
  if (waitingCount > 0) summaryParts.push(`等你 ${waitingCount}`);
  if (activeDoingCount > 0) summaryParts.push(`在推 ${activeDoingCount} 件`);
  if (donePhrase) summaryParts.push(donePhrase);

  const headSummary: string = loading
    ? ''
    : emptyProject
      ? '还没开始'
      : ended && waitingCount === 0 && activeDoingCount === 0
        ? `${endedLabel}${allDone.length > 0 ? ` · 共做完 ${allDone.length} 件` : ''}`
        : summaryParts.length > 0
          ? summaryParts.join(' · ')
          : '目前空闲';

  // 对话直达条：加载中、空专项、已收尾或三段全 0 时返回空串（不渲染），避免错数闪动或无意义占位
  const stripText: string =
    loading || emptyProject || ended ? '' : summaryParts.join(' · ');

  return {
    mainline,
    mainlineStalled,
    waiting,
    waitingCount,
    doing,
    activeDoingCount,
    allDone,
    done,
    windowUsed,
    windowCounts,
    doneFallbackAll,
    looseTopics,
    deliverables,
    decisions,
    milestones,
    loading,
    unstructured,
    emptyProject,
    ended,
    endedLabel,
    hold,
    headSummary,
    stripText,
  };
}
