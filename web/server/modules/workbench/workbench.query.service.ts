/**
 * 页面侧全部读写的门面：控制器只认它（workbench.controller.ts）。各块在自己的文件里，这里转过去：
 * 快照和话题轮次 workbench.snapshot.ts，大厅 workbench.room.ts，统计和报告 workbench.stats.ts，发件箱 workbench.outbox.ts
 * （形状校验 workbench.outbox-check.ts），设置类条目 workbench.settings-read.ts，搜索 workbench.search.ts。这里自己只留专项详情和定位原文。
 */
import { Injectable, Inject, Optional, NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import type {
  BriefAction,
  ChecklistItem,
  HomeFilesResponse,
  LibraryItem,
  LocateResponse,
  MainMemoryResponse,
  MemoryItem,
  MemoryKeyResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PluginDetailResponse,
  PanelBundleResponse,
  PanelEventsPollResponse,
  PanelSnapshotResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ProjectGap,
  ProjectNote,
  QuotaResponse,
  ReportResponse,
  RoomReadResponse,
  SchedulesResponse,
  BrowserResponse,
  SearchHit,
  SearchResult,
  SettingsResponse,
  SnapshotReply,
  StatsResponse,
  StepsFetchResult,
  TidyResponse,
  TopicByNumberResponse,
  TopicCatalogPage,
  TopicLedgerResponse,
  TopicBrief,
  TopicKind,
  TurnsResponse,
  UpgradeResponse,
  UsageDetailResponse,
  UsageReportResponse,
  UsageResponse,
} from '@shared/api.interface';
import type { Executes } from './workbench.guard';
import { OutboxStore, outboxOf } from './workbench.outbox';
import { PanelStore, type PanelRoute, type PanelStreamMode } from './workbench.panels';
import { RoomReads, type RoomQueryOptions, type ServerRoomResponse } from './workbench.room';
import { RoomReadStore } from './workbench.room-read';
import type { CatalogPageOptions } from './workbench.catalog';
import { SearchReads, type SearchQueryOptions } from './workbench.search';
import { SettingsReads } from './workbench.settings-read';
import {
  LATEST_OWN, SnapshotReads, type PageOptions, type ProjectRow, type SnapshotOptions,
} from './workbench.snapshot';
import { actionsOf, backgroundOf, checklistOf, gapsOf, leadAttentionOf, projectNotesOf, reposOf } from './workbench.shapes';
import { StatsReads } from './workbench.stats';
import { WB_DB } from './workbench.tokens';
import { arr, asRows, finite, num, obj, oneLine, safeJson, str } from './workbench.util';

interface TopicRow {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  state: string;
  unseen: boolean;
  updated_at: number;
  data: Record<string, unknown>;
  latest: string | null;
  latest_role: string | null;
  latest_status: string | null;
}


const TOPIC_SELECT = sql`select t.key, t.number, t.title, t.project_key, t.state, t.unseen, t.updated_at, t.data,
  l.body as latest, l.role as latest_role, l.status as latest_status
  from topics t left join lateral (
    ${LATEST_OWN(`(coalesce(nullif(u.data->>'display', ''), u.body) || '') as body, u.role, u.status`)}
  ) l on true`;

@Injectable()
export class WorkbenchQueryService {
  private readonly roomReadStore: RoomReadStore;
  private readonly snaps: SnapshotReads;
  private readonly rooms: RoomReads;
  private readonly figures: StatsReads;
  private readonly outbox: OutboxStore;
  private readonly entries: SettingsReads;
  private readonly finder: SearchReads;
  /** v110：插件面板的事件和单包（panel_events、panel_bundles） */
  private readonly panels: PanelStore;

  constructor(@Inject(WB_DB) private readonly db: Executes, @Optional() @Inject(PanelStore) panels?: PanelStore) {
    this.roomReadStore = new RoomReadStore(db);
    this.snaps = new SnapshotReads(db, this.roomReadStore);
    this.rooms = new RoomReads(db, this.roomReadStore);
    this.figures = new StatsReads(db);
    this.outbox = new OutboxStore(db);
    this.entries = new SettingsReads(db);
    this.finder = new SearchReads(db);
    this.panels = panels ?? new PanelStore(db);
  }

  private brief(r: TopicRow): TopicBrief {
    const kind: string = str(r.data?.kind);
    const repos = !kind || kind === 'topic' ? reposOf(r.data?.repos) : undefined;
    return {
      key: r.key,
      number: r.number,
      title: r.title,
      project_key: r.project_key,
      state: r.state,
      unseen: r.unseen,
      updated_at: num(r.updated_at),
      harness: str(r.data?.harness),
      model: str(r.data?.model),
      ...(str(r.data?.model_name) ? { model_name: str(r.data?.model_name) } : {}),
      ...(repos ? { repos } : {}),
      latest: oneLine(r.latest ?? ''),
      latest_role: r.latest_role ?? '',
      latest_status: r.latest_status ?? '',
    };
  }

  private async syncedAt(): Promise<string | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = 'last_sync'`);
    const row = asRows<{ value: Record<string, unknown> }>(res)[0];
    return row ? str(row.value?.at) || null : null;
  }

  /** 专项页（compact=1 的快照不带记忆和文件时由它补）：四条查询并行发 */
  async project(key: string): Promise<ProjectDetailResponse> {
    const [res, topicRes, outbox, syncedAt] = await Promise.all([
      this.db.execute(sql`select key, title, status, updated_at, data from projects where key = ${key}`),
      this.db.execute(sql`${TOPIC_SELECT} where t.project_key = ${key} order by t.number asc nulls last`),
      outboxOf(this.db, 'project_key', key, 10),
      this.syncedAt(),
    ]);
    const p: ProjectRow | undefined = asRows<ProjectRow>(res)[0];
    if (!p) throw new NotFoundException('没有这个专项');
    const topicRows = asRows<TopicRow>(topicRes);
    const d: Record<string, unknown> = obj(p.data);
    const checklist: ChecklistItem[] | undefined = checklistOf(d.checklist);
    const milestones: ProjectNote[] | undefined = projectNotesOf(d.milestones);
    const decisions: ProjectNote[] | undefined = projectNotesOf(d.decisions);
    const background: string | undefined = backgroundOf(d.background);
    const actions: BriefAction[] | undefined = actionsOf(d.actions);
    const gaps: ProjectGap[] | undefined = gapsOf(d.gaps);
    const topicKeys: string[] = arr<string>(d.topic_keys);
    const leadAttention = d.mode === 'group' ? undefined : leadAttentionOf(d.lead_attention);
    const delegatedCount = d.mode === 'group' ? undefined : finite(d.delegated_count);
    const ownerDrivenCount = d.mode === 'group' ? undefined : finite(d.owner_driven_count);
    return {
      key: p.key,
      title: p.title,
      goal: str(d.goal),
      status: p.status,
      status_reason: str(d.status_reason),
      lead_topic_key: str(d.lead_topic_key) || null,
      // v112：分组（mode=group，没有负责人）和降级前有过负责人（has_former_lead），与快照里的专项条目同一个口径
      ...(d.mode === 'group' || d.mode === 'project' ? { mode: d.mode } : {}),
      ...(d.has_former_lead === true ? { has_former_lead: true } : {}),
      // v113：驱动专项未读的负责人动作与托管/亲管子话题数（仅 mode !== 'group'）
      ...(leadAttention !== undefined ? { lead_attention: leadAttention } : {}),
      ...(delegatedCount !== undefined && delegatedCount >= 0 ? { delegated_count: Math.floor(delegatedCount) } : {}),
      ...(ownerDrivenCount !== undefined && ownerDrivenCount >= 0 ? { owner_driven_count: Math.floor(ownerDrivenCount) } : {}),
      memory: arr<MemoryItem>(d.memory),
      library: arr<LibraryItem>(d.library),
      ...(topicKeys.length ? { topic_keys: topicKeys } : {}),
      ...(checklist ? { checklist } : {}),
      ...(milestones ? { milestones } : {}),
      ...(decisions ? { decisions } : {}),
      ...(background ? { background } : {}),
      ...(actions ? { actions } : {}),
      ...(gaps ? { gaps } : {}),
      updated_at: num(p.updated_at),
      topics: topicRows.map((r: TopicRow) => this.brief(r)),
      outbox,
      synced_at: syncedAt,
    };
  }

  /** v31：记忆的“查看原文”：一道题（question 是它的 token）或一条消息（message_id）在哪个话题的哪一轮。
   * 消息先按一轮带的 message_id 找；网页发的（web-<op_id>）退回发件箱，只知道话题。找不到 404 */
  async locate(messageId: string, question: string): Promise<LocateResponse> {
    let topicKey = '';
    let seq: number | null = null;
    let turnKey: string | null = null;
    if (question) {
      const row = asRows<{ topic_key: string; turn_key: string | null; seq: number | null }>(await this.db.execute(sql`select q.topic_key, q.turn_key,
          u.seq from questions q left join turns u on u.key = q.turn_key where q.key = ${question} limit 1`))[0];
      if (row) [topicKey, seq, turnKey] = [row.topic_key, row.seq ?? null, row.turn_key ?? null];
    }
    if (!topicKey && messageId) {
      const row = asRows<{ topic_key: string; seq: number; key: string }>(await this.db.execute(sql`select topic_key, seq, key from turns
          where data->>'message_id' = ${messageId} order by seq asc limit 1`))[0];
      if (row) [topicKey, seq, turnKey] = [row.topic_key, row.seq, row.key];
      else if (messageId.startsWith('web-')) {
        const op = asRows<{ topic_key: string | null }>(await this.db.execute(sql`select topic_key from outbox where op_id = ${messageId.slice(4)}`))[0];
        topicKey = op?.topic_key ?? '';
      }
    }
    const t = topicKey
      ? asRows<{ kind: string; project_key: string | null }>(await this.db.execute(sql`select coalesce(nullif(data->>'kind', ''), 'topic') as kind,
          project_key from topics where key = ${topicKey}`))[0]
      : undefined;
    if (!t) throw new NotFoundException('网页上找不到原文（可能太早，或只在飞书里）');
    const kind: TopicKind = t.kind === 'butler' ? 'butler' : t.kind === 'lead' ? 'lead' : 'topic';
    return { topic_key: topicKey, kind, project_key: t.project_key || null, seq, turn_key: turnKey };
  }

  /** v115：按 T 号反查话题（依次命中 topics 近期表、topic_catalog 全量索引与历史 topic_archive 回退） */
  async topicByNumber(number: number): Promise<TopicByNumberResponse> {
    if (!Number.isInteger(number) || number < 1 || number > 999_999) {
      return { found: false, number };
    }
    const live = asRows<{ key: string; number: number; title: string; project_key: string | null; kind: string }>(
      await this.db.execute(sql`select key, number, title, project_key, coalesce(nullif(data->>'kind', ''), 'topic') as kind
        from topics where number = ${number} order by updated_at desc, key desc limit 1`),
    )[0];
    if (live && str(live.key)) {
      const kind: TopicKind = live.kind === 'butler' ? 'butler' : live.kind === 'lead' ? 'lead' : 'topic';
      return {
        found: true,
        key: str(live.key),
        number: num(live.number, number),
        title: str(live.title),
        project_key: live.project_key ? str(live.project_key) : null,
        kind,
        in_board: true,
        source: 'topics',
      };
    }
    const cat = await this.finder.catalog.findByNumber(number);
    if (cat && cat.key) {
      return {
        found: true,
        key: cat.key,
        number: cat.number ?? number,
        title: cat.title,
        project_key: cat.project_key,
        kind: 'topic',
        in_board: false,
        source: 'catalog',
      };
    }
    const archRow = asRows<{ value: unknown }>(
      await this.db.execute(sql`select value from sync_state where name = 'topic_archive' limit 1`),
    )[0];
    if (archRow) {
      const value: Record<string, unknown> = obj(typeof archRow.value === 'string' ? safeJson(archRow.value) : archRow.value);
      for (const raw of arr<unknown>(obj(value.data).topics)) {
        const item: Record<string, unknown> = obj(raw);
        if (num(item.number) === number && str(item.key)) {
          return {
            found: true,
            key: str(item.key),
            number,
            title: str(item.title),
            project_key: str(item.project_key) || null,
            kind: 'topic',
            in_board: false,
            source: 'archive',
          };
        }
      }
    }
    return { found: false, number };
  }

  /** v103：话题索引的一页（workbench.catalog.ts），全部话题按最后活动新的在前 */
  catalog(opts: CatalogPageOptions): Promise<TopicCatalogPage> {
    return this.finder.catalog.page(opts);
  }

  /** v68+：按会话聚合的统一全库搜索（workbench.search.ts）；支持结构化筛选与翻页，aborted 为真时不再起后面的查询 */
  search(q: string, aborted: () => boolean = () => false, opts?: SearchQueryOptions): Promise<SearchResult> {
    return this.finder.search(q, aborted, opts);
  }

  /** 旧页面（不带 v=2）的平铺结果 */
  searchLegacy(q: string, limit: number): Promise<SearchHit[]> {
    return this.finder.legacy(q, limit);
  }

  /* ---- 转给各块 ---- */

  snapshotFor(sinceRaw: string | null = null, opts: SnapshotOptions = {}): Promise<SnapshotReply> {
    return this.snaps.snapshotFor(sinceRaw, opts);
  }

  turns(key: string, after: number | null, sinceRaw: string | null = null, page: PageOptions = {}): Promise<TurnsResponse> {
    return this.snaps.turns(key, after, sinceRaw, page);
  }

  turnSteps(key: string): Promise<StepsFetchResult> {
    return this.snaps.turnSteps(key);
  }

  room(
    after: string | null,
    page: PageOptions = {},
    project: string | null = null,
    opts: RoomQueryOptions = {},
  ): Promise<ServerRoomResponse> {
    return this.rooms.room(after, page, project, opts);
  }

  markRoomRead(body: unknown): Promise<RoomReadResponse> {
    return this.roomReadStore.upsert(body);
  }

  stats(): Promise<StatsResponse> {
    return this.figures.stats();
  }

  report(key: string): Promise<ReportResponse> {
    return this.figures.report(key);
  }

  addOutbox(req: OutboxRequest): Promise<OutboxResponse> {
    return this.outbox.addOutbox(req);
  }

  addOutboxAndWait(req: OutboxRequest, waitMs = 0, aborted: () => boolean = () => false): Promise<OutboxResponse> {
    return this.outbox.addOutboxAndWait(req, waitMs, aborted);
  }

  outboxStatus(opId: string, waitMs = 0, aborted: () => boolean = () => false): Promise<OutboxStatus> {
    return this.outbox.outboxStatus(opId, waitMs, aborted);
  }

  usage(): Promise<UsageResponse | null> {
    return this.entries.usage();
  }

  usageDetail(): Promise<UsageDetailResponse | null> {
    return this.entries.usageDetail();
  }

  usageReport(): Promise<UsageReportResponse | null> {
    return this.entries.usageReport();
  }

  homeFiles(): Promise<HomeFilesResponse | null> {
    return this.entries.homeFiles();
  }

  settings(): Promise<SettingsResponse | null> {
    return this.entries.settings();
  }

  memory(): Promise<MainMemoryResponse | null> {
    return this.entries.memory();
  }

  memoryKey(name: string): Promise<MemoryKeyResponse | null> {
    return this.entries.memoryKey(name);
  }

  upgrade(): Promise<UpgradeResponse | null> {
    return this.entries.upgrade();
  }

  quota(): Promise<QuotaResponse | null> {
    return this.entries.quota();
  }

  schedules(): Promise<SchedulesResponse | null> {
    return this.entries.schedules();
  }

  /** v94：网页签（常驻浏览器的页面、驾驶权、直连令牌、看进度的最新一帧） */
  browser(): Promise<BrowserResponse | null> {
    return this.entries.browser();
  }

  pluginsIndex(): Promise<PluginIndexResponse | null> {
    return this.entries.pluginsIndex();
  }

  pluginsDirty(since = '', waitMs = 0, aborted: () => boolean = () => false): Promise<PluginDirtyResponse> {
    return this.entries.pluginsDirty(since, waitMs, aborted);
  }

  /** v110：插件面板的快照（话题上没有这个面板、库里也没它的事件，或表没建：404） */
  async panelSnapshot(r: PanelRoute, turn: string, limit: number, mode: PanelStreamMode): Promise<PanelSnapshotResponse> {
    const got: PanelSnapshotResponse | null = await this.panels.snapshot(r, turn, limit, mode);
    if (!got) throw new NotFoundException('这个话题没有这个面板');
    return got;
  }

  /** v110：插件面板的增量（长轮询；SSE 一轮一轮调它）；表没建或话题/面板已不存在回 null */
  panelPoll(
    r: PanelRoute,
    after: number,
    turn: string,
    limit: number,
    waitMs: number,
    aborted: () => boolean,
    alreadyHeld = false,
    signal?: AbortSignal,
  ): Promise<PanelEventsPollResponse | null> {
    return this.panels.poll(r, after, turn, limit, waitMs, aborted, alreadyHeld, signal);
  }

  /** v110：一个面板当前的单包；没有回 null */
  panelBundle(plugin: string, panel: string): Promise<PanelBundleResponse | null> {
    return this.panels.bundle(plugin, panel);
  }

  pluginDetail(id: string): Promise<PluginDetailResponse | null> {
    return this.entries.pluginDetail(id);
  }

  tidy(): Promise<TidyResponse> {
    return this.entries.tidy();
  }

  ledger(): Promise<TopicLedgerResponse> {
    return this.entries.ledger();
  }
}
