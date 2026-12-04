/* 前后端共享的类型和 Covey ↔ 网页的数据约定。字段名照 docs/web.md「数据契约」（snake_case 保持不变）；
 * 发件箱操作、同步条目类型、设置 what、memory_edit 的动作和几项上限由 tests/test_overhaul_contract.py 和 Python 一侧对照。 */

/** 这份网页（服务端和页面同一个构建）实现到的数据约定版本，同 docs/web.md「数据约定的版本」表的最新一行。
 * 服务端在 /openapi/sync/upsert、/openapi/sync/inbox 的响应里带上 contract（T1165，版本握手的第一步）：Covey 读到就记下对面是哪一版，
 * 退役旧约定的兼容分支前先看在用的网页都到了哪一版；旧服务端没有这个键，Covey 当它是不知道版本的旧网页。数据约定升版本时这里一起改 */
export const CONTRACT_VERSION = 66;

/** memory_fix（v31）已下线：Covey 早就不认（T908），网页也不再发（T1161），服务端按不认识的 kind 拒收；upgrade（v39）：检查更新、全部更新，见 UpgradePayload；quota_refresh（v42）：账号与额度的「刷新」，不带 topic_key、project_key，payload 空；topic_pin（v59）：网页侧栏的「置顶」，见 TopicPinPayload；topic_rename（v60）：给话题改名，见 TopicRenamePayload；v43：记忆中心与仓库（`memory:*` 键、MemoryEditPayloadV43、repos_* 设置操作、启动与换配置的 repos），全是可选字段，旧 Covey 不推新键时与 v42 行为相同 ；v66：project_create（网页新建专项，见 ProjectCreatePayload）、lead_profile_set（改负责人资料，要 project_key，见 LeadProfileSetPayload）、讨论组的 discuss_create / discuss_update / discuss_remove / discuss_say / discuss_reassign / discuss_stop（见 DiscussionCreatePayload 等；kind 列是 varchar(16)，所以是 discuss_ 前缀） */
export const OUTBOX_KINDS = ['say', 'answer', 'stop', 'reopen', 'seen', 'forget', 'tidy', 'tidy_decide', 'settings', 'dismiss', 'launch', 'switch', 'recover', 'project_finish', 'project_stop', 'memory_undo', 'revisit_cancel', 'memory_edit', 'upgrade', 'quota_refresh', 'schedule_save', 'schedule_remove', 'topic_pin', 'topic_rename', 'project_create', 'lead_profile_set', 'discuss_create', 'discuss_update', 'discuss_remove', 'discuss_say', 'discuss_reassign', 'discuss_stop'] as const;
export type OutboxKind = (typeof OUTBOX_KINDS)[number];
export const isOutboxKind = (v: string): v is OutboxKind =>
  (OUTBOX_KINDS as readonly string[]).includes(v);

/** collab（v31）：一次协作（多参与者的往返），见 CollabView。
 * login（自托管，T653）：用户在飞书对一个网页登录请求点了允许或拒绝，key 是请求 id，data 是 `{decision: 'approved' | 'denied', decided_at}`；妙搭模式没有这张表，收到就跳过 */
export const SYNC_TYPES = ['project', 'topic', 'turn', 'question', 'settings', 'collab', 'login'] as const;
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
  /** 传到云空间后的链接（https） */
  link?: string;
  /** v32：传上去的字节数 */
  size?: number;
  /** v32：没传上的原因 */
  error?: string;
  /** v32：还在往云空间传 */
  uploading?: boolean;
}

/** v32：服务端收下一轮的产物时只留认得的字段：文件名（必有，200 字内）、云空间链接（只认 https）、大小、没传上的原因、在传；最多 50 个 */
export function artifactsOf(v: unknown): ArtifactItem[] {
  const out: ArtifactItem[] = [];
  for (const x of Array.isArray(v) ? v.slice(0, 50) : []) {
    const o: Record<string, unknown> = x && typeof x === 'object' && !Array.isArray(x) ? (x as Record<string, unknown>) : {};
    const name: string = typeof o.name === 'string' ? o.name.trim().slice(0, 200) : '';
    if (!name) continue;
    const item: ArtifactItem = { name };
    if (typeof o.link === 'string' && /^https:\/\/[^\s]+$/u.test(o.link) && o.link.length <= 2000) item.link = o.link;
    if (typeof o.size === 'number' && Number.isFinite(o.size) && o.size >= 0) item.size = Math.round(o.size);
    if (typeof o.error === 'string' && o.error.trim()) item.error = o.error.trim().slice(0, 300);
    if (o.uploading === true) item.uploading = true;
    out.push(item);
  }
  return out;
}
export interface QuestionOption {
  label: string;
  description?: string;
}
export interface QuestionItem {
  id: string;
  header?: string;
  question: string;
  options: QuestionOption[];
  multiple?: boolean;
  /** 题目下面那行“背景”（Covey v20） */
  context?: string;
}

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
  /** 点了“不处理”、话题下一轮还没带走：还能撤销（这时 state 不是 open） */
  restorable?: boolean;
  closed_at?: number | null;
  /** 什么时候问的（秒，Covey v9）：大厅按它把问题排进时间线 */
  asked_at?: number | null;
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
  memory: MemoryItem[];
  library: LibraryItem[];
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
export interface StartedTopic {
  key: string;
  number: number;
  title: string;
  harness?: string;
}
/** v23：管家交给了谁。kind=topic 是话题（how：start 开的、send 转的、fork 分叉的），kind=lead 是专项的负责人（title 是专项名） */
export interface HandedTarget {
  key: string;
  kind: 'topic' | 'lead';
  number: number;
  title: string;
  project_key: string;
  how: string;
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
export interface TopicProgress {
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
/** v33：网页发 recover 操作能做的（和任务卡上同名按钮是同一个调用）；stop_auto_retry 只在排着自动重试时有 */
export const RECOVER_ACTIONS = ['continue', 'retry', 'diagnose', 'split', 'stop_auto_retry'] as const;
export type RecoverAction = (typeof RECOVER_ACTIONS)[number];
/** 一颗按钮在网页上怎么做（v33 failure.how）：recover 发 recover 操作、switch 打开同页的换配置、feishu 只有飞书能做 */
export const FAILURE_HOWS = ['recover', 'switch', 'feishu'] as const;
export type FailureHow = (typeof FAILURE_HOWS)[number];
/** 按钮的 key：没成功的一轮能做的，加上排着自动重试时的“停止自动重试” */
export type FailureButton = FailureAction | 'stop_auto_retry';
/** v33：排好的自动重试（只在排着时有）：几点重试（秒）、第几次、一共几次（限流那条有进展就重新数，为 null）、为什么、现在就跑它的是哪个 action */
export interface TurnAutoRetry {
  state: 'pending';
  at: number | null;
  attempt: number | null;
  total: number | null;
  kind: string;
  now: 'retry' | 'continue';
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

/** v7：用户那一轮是谁说的（你、专项负责人、管家）；v61：群里的话题里同事说的是 member，名字在 by_name */
export type TurnBy = 'owner' | 'lead' | 'butler' | 'member';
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

export interface TurnView {
  /** v58：在跑的这一轮已请求停止、还没停下（同话题 progress.stopping）：这一轮的“在做”写成“正在停…” */
  stopping?: boolean;
  /** v31 新增，可选：这一轮属于哪次协作、是汇总方还是协助方 */
  collab?: TurnCollab;
  /** v31 新增，可选：这一轮用户那句话的消息 id（记忆的“查看原文”按它找） */
  message_id?: string;
  /** v27 新增，可选：这一轮用的 Harness、供应商、模型、思考、工作区 */
  ran_with?: TurnRanWith;
  /** v19 新增，可选：这一轮的图 */
  images?: TurnImage[];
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
  /** v4 新增，可选 */
  answers?: TurnAnswer[];
  failure?: TurnFailure;
  /** v3 新增，都可选 */
  steps?: StepView[];
  plan?: PlanItem[];
  usage?: TokenUsage;
  seconds?: number;
  speed?: number;
  context?: ContextUse;
  notes?: TurnNote[];
  started_topics?: StartedTopic[];
  /** v23：管家这一轮把你的话交给了谁（开的、转的话题，转给的负责人） */
  handed?: HandedTarget[];
  /** v23：普通话题这一轮的结论发到私聊顶层的时刻（秒） */
  relayed_at?: number;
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
}
/** K5：回执随带的条目只给 type 和 key（正文已经落库，页面按它取增量）；data_rev 是写完这些条目之后的快照版本（见 SnapshotResponse.data_rev） */
export interface OutboxPatched {
  items: SyncRef[];
  data_rev?: string;
}

/** K4（T1082）：请求头 X-Covey-Intent，告诉服务端这次取数为什么发：user 是点了按钮、进了页面（先排），poll 是定时轮询（默认），
 *  prefetch 是预取（库忙时让路）。不带等于 poll；POST /api/outbox、GET /api/outbox/:opId 不看它，总是先排 */
export const INTENT_HEADER = 'X-Covey-Intent';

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
  /** v40：负责人的目标检查表（「进度」标签）；旧 Covey、负责人还没写时没有 */
  checklist?: ChecklistItem[];
  /** v40：负责人记的里程碑和收尾，最新 10 条，旧的在前 */
  milestones?: ProjectNote[];
  /** v40：决定日志，最新 10 条，旧的在前 */
  decisions?: ProjectNote[];
  /** v41：负责人写的背景（≤300 字）；没写就没有这个键 */
  background?: string;
  /** v41：动作（含 dropped，网页不画 dropped）；没写就没有这个键 */
  actions?: BriefAction[];
  /** v41：没处理的协作缺口；没有就没有这个键 */
  gaps?: ProjectGap[];
  /** K1b（T1082 二期）：快照带 compact=1 时才有：专项记忆的真实条数（这时 memory 是空数组）。旧服务端没有，页面退回 memory.length */
  memory_count?: number;
  /** K1b：快照带 compact=1 时才有：专项文件的真实份数（这时 library 是空数组）。旧服务端没有，页面退回 library.length */
  library_count?: number;
  /** v66：负责人资料（用户给的原样，没给是空串和 false）；旧 Covey 没有 */
  lead_profile?: LeadProfile;
}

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

export interface SnapshotTopic {
  /** v43：同 TopicBrief；workspace 保留只读，旧话题显示用 */
  repos?: TopicRepo[];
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
   * “要你处理”里的停住了和侧栏红点按它算，和看板一致；2026-12-03 起关了飞书 Pin 的 Covey 也推，更早的不推时退回看 tone */
  board?: string;
  /** v13：成员话题什么时候进的专项（秒）。专项报告只算它进来以后结束的轮次，和专项卡的 token 同一个口径；没有就从专项开始算 */
  joined_at?: number;
  /** v20：话题现在的配置（只有 kind=topic、Covey 读得到模型目录时才有）。有它且设置里有 launch 时，输入框下的配置栏能点开换配置。
   * v36 起专项负责人（kind=lead）也带：同一个面板只列 bridge_tools 的模型、不画工作区和运行方式（负责人留在它读的地方） */
  config?: TopicConfig;
  /** v34：Covey 的定时回看（开了到点回来看、有预约才有）：几点（秒）、看什么；v35 起带 set_at（取消时核对）和 running（Covey 正在回看） */
  revisit?: TopicRevisit;
  /** v34：等你在飞书卡上确认的代发草稿（开了代发、有草稿才有）；网页只读，确认和发送都在飞书原卡上 */
  owner_send?: OwnerSendDraft[];
  /** v47 会话体检：管家（kind=butler）和负责人（kind=lead）的会话离压缩或新开还有多远；跑过一轮才有（covey app/web/web_session.py） */
  session?: SessionHealth;
  /** v59：用户在网页侧栏「置顶」了它（秒，什么时候置顶的；置顶区按它从早到晚排）。只有普通话题（kind=topic）有，没置顶不带 */
  pinned_at?: number;
  /** v60：title 是用户起的名字（网页改名、跟管家说“T12 改名 …”）；没有就是自动的标题（开头那句话或管家起的） */
  title_custom?: boolean;
  /** v61：群里 @ 机器人开的话题在哪个群（私聊的话题没有）。key 是群 id 的短哈希，分组、筛选用；原始群 id 只在 open_url 里 */
  chat?: TopicChat;
  /** v61：群里的话题谁开的（第一个任务记下的发送者；老话题没记就不带） */
  started_by?: TopicStarter;
  /** v61：网页对这个话题能做的操作（发件 kind）；没有这个键＝都能做（私聊的话题）。群里的话题现在只有 seen、topic_pin，
   * 不在里面的按钮不画，输入框换成一行“群里的话题现在在网页上只能看…”，Covey 收到照样回 failed */
  ops?: string[];
  /** v62：它跑的 Harness 的名字，Covey 取 Harness 声明的 title（卡片上写的同一个）；旧 Covey 不推时网页按 harness 认（lib.ts harnessName） */
  harness_title?: string;
  /** v62：它的 Harness 在它下一轮的配置（模型、所在设备）下能做什么，HARNESS_ACTIONS 里的键，Covey 按门控表（core/gates.py actions）算；
   * 网页按它决定交互，不按 Harness 名字猜。没有这个键是旧 Covey：照旧不提示 */
  actions?: HarnessAction[];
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

/** v47：下一轮对会话做什么。what 是 compact（压缩）、rebuild（新开会话）或 none；when 是 now（正在压）、idle（空闲时后台压）、
 * before_turn（下一轮开头）、after_turn（这一轮还在做，结束时再定）或空串。code 见 docs/web.md「会话体检」 */
export interface SessionNext {
  code: string;
  what: 'compact' | 'rebuild' | 'none';
  when: 'now' | 'idle' | 'before_turn' | 'after_turn' | '';
  /** code=model：换前、换后的模型名 */
  before?: string;
  after?: string;
}

/** v47 会话体检。mode=compact（管家：上下文到 threshold 后压缩，0 是不压）、rebuild（负责人：上一轮超过 threshold 就新开会话） */
export interface SessionHealth {
  mode: 'compact' | 'rebuild';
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
  /** 负责人：空闲这么多秒，下一轮就新开 */
  idle_reset?: number;
  next: SessionNext;
}

export interface RunningNow {
  step_label: string;
  step_kind: string;
  /** 检查点里正在做的那一步（plan 里 state=doing 的标题），没有就空 */
  plan_doing?: string;
  plan_done: number;
  plan_total: number;
  started_at: number | null;
}

export interface SnapshotResponse {
  synced_at: string | null;
  butler_key: string | null;
  projects: SnapshotProject[];
  topics: SnapshotTopic[];
  questions: QuestionView[];
  /** v34：Covey 算好的要你处理（settings 类条目 asks，和话题同一步推来）；旧 Covey 没有，网页自己数 */
  asks?: SettingsAsks;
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

/* ---- v3：统计与报告 ---- */
export interface StatsResponse {
  /** 看板右栏「最近交付」（T973）：近 24 小时做完过的普通话题。T1165 起统计只回这一项：以前的近 24 小时 token、工作时长、等你、
   * 动态和本周用量页面早就不画了，服务端不再算 */
  deliveries: Deliveries;
}
/** 一个话题近 24 小时最近做完的一轮：head 是正文开头（≤400 字，页面取第一句），commit 是交付写的第一个提交，deployed 是交付里写了上线 */
export interface DeliveryItem {
  topic_key: string;
  number: number | null;
  title: string;
  at: number;
  head: string;
  artifacts: number;
  commit: string;
  deployed: boolean;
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
  data: Record<string, unknown>;
}
export interface SyncDeleted {
  type: SyncType;
  key: string;
}
/** K5：一条同步条目的类型和 key（不带内容） */
export type SyncRef = SyncDeleted;
/** v19：Covey 传一张图的一份（POST /openapi/sync/image）；data 是 base64，解出来不超过 760 KB（v44：不超过服务端 limits.image_bytes） */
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
/** v19：POST /openapi/sync/images/have，哪些图两份都有了 */
export interface ImageHaveRequest {
  ids: string[];
}
export interface ImageHaveResponse {
  have: string[];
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
  /** 请求带了 wait 时才有：这个服务端认 wait（不管这次有没有真的等）。旧服务端没有，不带 wait 的旧 Covey 看到的和以前一样 */
  waited?: true;
  /** K6（T1082）：请求带了 skip 时才有：这个服务端认 skip（这次跳过了几条取了几条不论）。旧服务端不认 skip、也没有这个键，
   *  Covey 看到在途的 seq 又回来了就照旧短退避 */
  skipping?: true;
  /** 这个网页实现到的数据约定版本（CONTRACT_VERSION，T1165）；旧服务端没有 */
  contract?: number;
}
/** K6：GET /openapi/sync/inbox?skip=<seq,seq,…> 最多带几个 seq（多了的不认） */
export const INBOX_SKIP_MAX = 64;
export interface AckResult {
  seq?: number;
  op_id: string;
  state: 'done' | 'failed';
  message?: string;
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
export interface SettingsConfigMain extends SettingsConfigSection {
  on: boolean;
}
export interface SettingsConfigPage {
  summary: string;
  topic: SettingsConfigTopic;
  main?: SettingsConfigMain;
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
  title: string;
  note?: string;
  rows: SettingsExtensionRow[];
}
/** 后台活最近一次的一行：每个功能一行，只有原因码和说法，没有原话 */
export interface SettingsAssistRecent {
  /** track（分流）、tidy（整理专项，含整理时补话题要点）、learn（记忆自己长）；旧版 Covey 还可能有 backfill 和已下线的几项（T898） */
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
}
export interface SettingsConfigAssist extends SettingsConfigSection {
  /** 现在实际用的（“现在：轻的判断用 Codex · gpt-6-luna，整理用 …”），或用不了的原因 */
  words: string;
  recent: SettingsAssistRecent[];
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
  contacts: SettingsProxyContact[];
}
/* ---- v17：开新话题（settings.launch；页面用 outbox kind=launch 发，payload = LaunchPayload） ---- */
export interface LaunchModel {
  key: string;
  harness: string;
  harness_title: string;
  provider: string;
  provider_title: string;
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
}

/* ---- v20：话题页换配置（outbox kind=switch，payload = SwitchPayload）、输入框附件 ---- */
/** 话题现在的配置：和开新话题同一套键（model 是 launch.models[].key；键不在目录里时网页要你重选模型） */
export type TopicConfig = LaunchPreselect;
/** outbox kind=switch 的 payload：同飞书 🔁 换配置的“确认更换” */
export type SwitchPayload = LaunchPreselect;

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
/** outbox kind=say 的 payload；有附件时 text 可以为空。
 * v31：to 是点到的参与者（管家、负责人、话题的 key，按点的顺序；网页不从正文里的 @ 或 T 号猜）；integrator 是用户选的汇总方
 * （to 里的一位或当前话题，只在和 route 的默认不同时带）；quote 是结构化引用。交给谁、谁汇总由 Covey 按 core/collab.py 的 route 定 */
export interface SayPayload {
  text: string;
  files?: SayFile[];
  /** 大厅发的（不是话题页） */
  room?: boolean;
  to?: string[];
  integrator?: string;
  quote?: SayQuote;
}
/** outbox kind=stop 的 payload（v31）：带 collab 时只停这次协作排队和在跑的咨询轮，不停接收方别的工作 */
export interface StopPayload {
  collab?: string;
  /** 专项页负责人的对话发的停止（T1130）：页面自己用，回执后连大厅一起取；Covey 不认这个键，照旧停 */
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
  /** v66：讨论组、接力、群里点名负责人的开关和认领路由的轻模型；旧 Covey 不推 */
  discussions?: DiscussionSwitches;
  /** v34：要你处理的权威计数 */
  asks?: SettingsAsks;
  tabs: SettingsTab[];
  feishu: string;
  /** v34：这个 Covey 认的网页操作；有 project_finish、project_stop、memory_undo 才画收尾、停止和记忆的「不对」，有 revisit_cancel（v35）才画定时回看的「取消」，有 upgrade（v39）才画「版本与更新」，有 quota_refresh（v42）才画「账号与额度」 */
  ops?: string[];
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
] as const;
export type SettingsWhat = (typeof SETTINGS_WHATS)[number];
/** 设置操作的整个 payload：what 加上它自己的那几样（前端发件处拿它约束形状，T1171） */
export type SettingsOp<W extends SettingsWhat, P = Record<never, never>> = { what: W } & P;
/** v15：proxy 的 op；add（T1001）：按邮箱加白名单；login（T1001）：在网页上扫码登录 */
export const PROXY_OPS = ['enable', 'disable', 'add', 'login', 'row', 'pause', 'resume', 'remove'] as const;
/** 同步条目 type=settings 的 key；settings 是设置快照，usage 是本周用量（v15），tidy 是整理专项的建议（v16），asks 是要你处理（v34），
 * memory 是主记忆（v37），upgrade 是版本与更新（v39），quota 是账号与额度（v42），schedules 是周期任务（v48），usage_detail 是用量明细（v51），
 * home_files 是主目录的文件（v52：AGENTS.md 全文、快照、仓库预览，不进设置快照），discussions 是讨论组列表（v66，见 DiscussionsData） */
export const SETTINGS_KEYS = ['settings', 'usage', 'tidy', 'asks', 'memory', 'upgrade', 'quota', 'schedules', 'usage_detail', 'home_files', 'discussions'] as const;
/** v43 记忆中心的键（≤41 字符，sync_state.name 是 varchar(64)）：
 *  memory:index    小键（侧栏角标只轮询它）：总数、待审核数、各范围摘要与每键 rev（v45 起没有体检、导入摘要、配额）
 *  memory:global   全局条目 + 待审核列表 + 最近 100 条变更记录
 *  memory:topics   活跃话题（近 30 天有记忆）的话题范围条目汇总
 *  memory:p:<专项 id>  一个专项的条目（专项 id 同 core/projects.py 的 [0-9a-z]{6,32}）
 *  memory:import:<页>、memory:previews  v45 起不再推（Bridge 会对旧的发 SyncDeleted）；正则仍认，否则删不掉库里的旧行
 *  旧键 memory（v37 形状）继续推给旧网页。每键的值 ≤256 KB，带 rev。 */
export const MEMORY_KEY_RE = /^memory:(index|global|previews|topics|p:[0-9a-z]{6,32}|import:\d{1,3})$/;
/** v66：一个讨论组的时间线（DiscussionView），键是 discussion:<讨论组 id>（16 位十六进制，core/discussions.py） */
export const DISCUSSION_KEY_RE = /^discussion:[0-9a-f]{16}$/;
export const isSettingsKey = (v: string): boolean =>
  (SETTINGS_KEYS as readonly string[]).includes(v) || MEMORY_KEY_RE.test(v) || DISCUSSION_KEY_RE.test(v);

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
export interface TopicRevisit {
  /** 约好的时刻（秒） */
  at: number;
  /** 到点要看什么（一句话） */
  what: string;
  /** v35：这条预约是几点约下的（秒，带小数）；「取消」带上它，Covey 只取消同一条，换了新的不误删。旧 Covey 没有，就不画「取消」 */
  set_at?: number;
  /** v35：Covey 已经排出回看那一轮、正在回看（这时取消不了） */
  running?: boolean;
}
export interface OwnerSendDraft {
  id: string;
  /** 发给谁（名字或群名，给人看的） */
  to: string;
  /** 草稿的状态：waiting 等你确认，sending 在发，failed 没发出去 */
  state: string;
  /** 正文开头（给人认出是哪条，全文只在飞书卡上） */
  preview: string;
  created_at: number | null;
  /** 打开飞书里那张草稿卡的链接（拿得到才有） */
  link?: string;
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
/** 上一次从网页点的升级：done 全好；partial Bridge 升好了、网页没更新上；failed 没升成。tail 是升级输出最后几行 */
export interface UpgradeLast {
  state: 'done' | 'partial' | 'failed' | string;
  message: string;
  at: number;
  release?: string;
  log?: string;
  tail?: string[];
}
export interface UpgradeData {
  /** Bridge 现在跑的 release */
  live: string;
  /** 升级会部署的 release；没查过、查不到是空串 */
  latest: string;
  /** 升级会换东西（Bridge 或网页） */
  available: boolean;
  /** Bridge 会换 */
  bridge: boolean;
  /** null：没有网页工作台 */
  web: UpgradeWeb | null;
  /** 新提交数（两个库合计） */
  count: number;
  /** 最新的至多 20 个，新的在前 */
  changes: UpgradeChange[];
  /** 上次检查的时刻，秒；0 没查过 */
  checked_at: number;
  checking: boolean;
  /** 上次查失败的原因 */
  error: string;
  /** 现在不能升级的原因；空串能升级 */
  blocked: string;
  running: UpgradeRunning | null;
  last: UpgradeLast | null;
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

/* ---- v66：负责人资料、网页新建专项、讨论组（docs/web.md「数据约定 v66」，Covey 的 app/web/web_discussions.py） ---- */

/** 负责人资料（core/projects.py LeadProfile）：名字、头像、人设、职责一句话、常驻。没给的是空串和 false */
export interface LeadProfile {
  name: string;
  /** 内置头像名（G-1 这类，同 SnapshotProject.avatar 的取值）或飞书图片 key（img_ 开头，网页画不了，退回专项自己的头像） */
  avatar: string;
  persona: string;
  scope: string;
  /** 常驻：闲着不收起、腾位置不收它、整理专项不合并它 */
  standing: boolean;
}
/** 上限同 core/projects.py：名字 20、人设 1500、职责 200 个字；名字里不能有「」和换行 */
export const LEAD_PROFILE_LIMITS = { name: 20, persona: 1500, scope: 200 } as const;
/** 头像的形状（core/projects.py AVATAR_RE）；是不是真有这个内置头像由 Covey 核对 */
export const LEAD_AVATAR_RE = /^[0-9A-Za-z_-]{1,120}$/;

/** project_create（不带 topic_key、project_key）：name 必填（≤40 字），goal 可空（≤2000 字），profile 是负责人资料的任意几项 */
export interface ProjectCreatePayload {
  name: string;
  goal?: string;
  profile?: Partial<LeadProfile>;
}
export const PROJECT_CREATE_LIMITS = { name: 40, goal: 2000 } as const;

/** lead_profile_set（要 project_key）：只改带上的几项；文字给空串＝恢复默认 */
export interface LeadProfileSetPayload {
  profile: Partial<LeadProfile>;
}

/** 讨论组的成员 key：专项 id（[0-9a-z]{6,32}）或 butler（管家） */
export const DISCUSSION_MEMBER_RE = /^(butler|[0-9a-z]{6,32})$/;
export const DISCUSSION_ID_RE = /^[0-9a-f]{16}$/;
export const DISCUSSION_LIMITS = { members: 8, title: 60, text: 20000 } as const;
export const DISCUSSION_STATES = ['active', 'stopped'] as const;
export type DiscussionState = (typeof DISCUSSION_STATES)[number];

/** discuss_create：members 按加入顺序；host 是牵头人（不给就是第一位负责人） */
export interface DiscussionCreatePayload {
  title?: string;
  members: string[];
  host?: string;
}
/** discuss_update：只做带上的几项，按 title、members、host、state 的顺序 */
export interface DiscussionUpdatePayload {
  discussion: string;
  title?: string;
  members?: string[];
  host?: string;
  /** stopped＝暂停（连同它的接力），active＝恢复 */
  state?: DiscussionState;
}
export interface DiscussionRemovePayload {
  discussion: string;
}
/** discuss_say：不 @ 也行（规则 → 认领路由 → 牵头人）；mentions 按点的顺序，几位就依次接手；quote 引用讨论组里的一条消息 */
export interface DiscussionSayPayload {
  discussion: string;
  text: string;
  mentions?: string[];
  quote?: { message_id: string };
  /** 同 say 的 files（先传到网页，Covey 取走放进讨论组的目录，在话后面列出来） */
  files?: SayFile[];
}
/** discuss_reassign：一键改派 */
export interface DiscussionReassignPayload {
  discussion: string;
  message_id: string;
  member: string;
}
/** discuss_stop：一键停止。讨论组的带 discussion；大厅的带 room: true */
export interface DiscussionStopPayload {
  discussion?: string;
  room?: boolean;
}

/** 讨论组里的一位成员 */
export interface DiscussionMember {
  key: string;
  kind: 'lead' | 'butler';
  /** 负责人资料的名字，没起就是专项名；管家是“管家” */
  name: string;
  /** 内置头像名；管家是 butler */
  avatar: string;
  scope: string;
  standing: boolean;
  /** 专项名（管家是空串） */
  project: string;
}

/** 接力的一段（core/baton.py Leg） */
export interface BatonLeg {
  member: string;
  state: 'queued' | 'ended' | 'failed' | 'expired' | 'skipped';
  /** 第二段起是转交（hop） */
  hop: boolean;
  queued_at: number;
  ended_at: number;
  reason: string;
}
/** 一条接力（core/baton.py Chain）：一条消息点到的几位依次接手 */
export interface BatonChain {
  id: string;
  root: string;
  /** 它回答的那条消息的 id（时间线里那一行的 message_id） */
  message_id: string;
  state: 'waiting' | 'running' | 'paused' | 'done' | 'stopped';
  reason: string;
  order: string[];
  legs: BatonLeg[];
  at: number;
}
/** 一轮（core/discussion_rounds.py Round）：硬上限是程序数的，到了就暂停，用户回一句接着来 */
export interface DiscussionRound {
  number: number;
  root: string;
  state: 'open' | 'paused' | 'stopped';
  hops: number;
  total: number;
  speaks: { member: string; times: number }[];
  /** paused：hops、member_limit、round_limit；stopped：谁停的 */
  reason: string;
  at: number;
  limits: { hops: number; per_member: number; per_round: number };
}
/** 一条消息由谁接（core/discussion_claim.py Decision） */
export interface DiscussionClaim {
  message_id: string;
  /** 按顺序接手的成员；空数组＝谁都不用回 */
  members: string[];
  /** 哪一层定的：rule 规则、router 认领路由、fallback 交给牵头人、reassigned 用户改派 */
  by: 'rule' | 'router' | 'fallback' | 'reassigned';
  rule: string;
  reason: string;
  /** 路由给的把握（0~1）；没问模型是 null */
  confidence: number | null;
  /** 路由没给结果的原因码（超时、被拒…），给了是空串 */
  code: string;
  at: number;
  /** 改派之前的几次决定 */
  previous: { members: string[]; by: string; reason: string; confidence: number | null; at: number }[];
}
/** 时间线的一行：按时间合并的用户消息、群成员消息、成员回复和 Bridge 的话 */
export interface DiscussionLine {
  seq: number;
  message_id: string;
  at: number;
  speaker: 'owner' | 'person' | 'member' | 'bot';
  /** member：成员 key；owner、person：发的人的 id；bot：空串 */
  who: string;
  name: string;
  /** member 才有：成员的内置头像名 */
  avatar: string;
  text: string;
  /** owner、person 的消息：由谁接 */
  claim?: DiscussionClaim;
  /** owner、person 的消息：回答它的那条接力的 id（见 DiscussionView.chains） */
  chain?: string;
  /** member 的回复：是哪条接力的第几段 */
  leg?: { chain: string; index: number; hop: boolean; state: string };
}
export interface DiscussionSummary {
  id: string;
  title: string;
  state: DiscussionState;
  /** 牵头人的成员 key */
  host: string;
  members: DiscussionMember[];
  created_at: number;
  updated_at: number;
  last: { name: string; speaker: string; text: string; at: number } | null;
  /** 现在排在最前的接力（在跑、在等或暂停的）；没有是 null */
  baton: BatonChain | null;
  round: DiscussionRound;
}
/** 设置条目 discussions */
export interface DiscussionsData {
  /** COVEY_DISCUSSIONS 开着 */
  on: boolean;
  /** COVEY_BATON 开着：大厅里同时 @ 几位负责人时依次接手 */
  baton: boolean;
  /** 能拉进讨论组的：管家和开着的专项 */
  candidates: DiscussionMember[];
  items: DiscussionSummary[];
  /** 大厅（私聊里的网页大厅）的接力 */
  room: { chains: BatonChain[]; round: DiscussionRound | null };
  limits: { members: number; title: number; baton: number };
}
/** 设置条目 discussion:<id> */
export interface DiscussionView {
  discussion: DiscussionSummary;
  /** 最新的若干条，旧的在前；更早的条数在 omitted */
  timeline: DiscussionLine[];
  omitted: number;
  chains: BatonChain[];
  round: DiscussionRound;
}
/** SettingsData.discussions：开关和认领路由的轻模型。轻模型是服务的环境变量，网页只读（editable 恒为 false） */
export interface DiscussionSwitches {
  on: boolean;
  baton: boolean;
  lead_mentions: boolean;
  claim_model: { env: string; set: string; models: Record<string, string>; editable: boolean };
}
export interface DiscussionsResponse {
  rev: string;
  data: DiscussionsData;
  at: string;
}
export interface DiscussionResponse {
  rev: string;
  data: DiscussionView;
  at: string;
}
