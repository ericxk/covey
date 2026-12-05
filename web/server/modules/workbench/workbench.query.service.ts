/**
 * 页面侧全部读写的门面：控制器只认它（workbench.controller.ts）。各块在自己的文件里，这里转过去：
 * 快照和话题轮次 workbench.snapshot.ts，大厅 workbench.room.ts，统计和报告 workbench.stats.ts，发件箱 workbench.outbox.ts
 * （形状校验 workbench.outbox-check.ts），设置类条目 workbench.settings-read.ts，搜索 workbench.search.ts。这里自己只留旧的大厅、专项、话题接口和定位原文。
 */
import { Injectable, Inject, NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  artifactsOf,
  type HomeFilesResponse,
  type HomeResponse,
  type LibraryItem,
  type LocateResponse,
  type MainMemoryResponse,
  type MemoryItem,
  type MemoryKeyResponse,
  type OutboxRequest,
  type OutboxResponse,
  type OutboxStatus,
  type ProjectBrief,
  type ProjectDetailResponse,
  type QuotaResponse,
  type ReportResponse,
  type RoomResponse,
  type SchedulesResponse,
  type SearchHit,
  type SearchResult,
  type SettingsResponse,
  type SnapshotReply,
  type StatsResponse,
  type TidyResponse,
  type TopicBrief,
  type TopicDetailResponse,
  type TopicKind,
  type TurnsResponse,
  type TurnView,
  type UpgradeResponse,
  type UsageDetailResponse,
  type UsageResponse,
  type WaitingItem,
} from '@shared/api.interface';
import { countProjectTopics, resolveTopicView } from '@shared/topicView';
import type { Executes } from './workbench.guard';
import { OutboxStore, outboxOf } from './workbench.outbox';
import { RoomReads } from './workbench.room';
import { SearchReads } from './workbench.search';
import { SettingsReads } from './workbench.settings-read';
import {
  LATEST_OWN, questionView, SnapshotReads, type PageOptions, type ProjectRow, type QuestionRow, type SnapshotOptions, type TurnRow,
} from './workbench.snapshot';
import { reposOf, topicViewOf } from './workbench.shapes';
import { StatsReads } from './workbench.stats';
import { WB_DB } from './workbench.tokens';
import { arr, asRows, num, obj, oneLine, str } from './workbench.util';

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
  private readonly snaps: SnapshotReads;
  private readonly rooms: RoomReads;
  private readonly figures: StatsReads;
  private readonly outbox: OutboxStore;
  private readonly entries: SettingsReads;
  private readonly finder: SearchReads;

  constructor(@Inject(WB_DB) private readonly db: Executes) {
    this.snaps = new SnapshotReads(db);
    this.rooms = new RoomReads(db);
    this.figures = new StatsReads(db);
    this.outbox = new OutboxStore(db);
    this.entries = new SettingsReads(db);
    this.finder = new SearchReads(db);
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

  async home(): Promise<HomeResponse> {
    const topicRows = asRows<TopicRow>(
      await this.db.execute(sql`${TOPIC_SELECT} order by t.updated_at desc`),
    );
    const questionRows = asRows<QuestionRow>(
      await this.db.execute(sql`select key, topic_key, turn_key, state, data from questions where state = 'open'`),
    );
    const projectRows = asRows<ProjectRow>(
      await this.db.execute(sql`select key, title, status, updated_at, data from projects order by updated_at desc`),
    );
    const briefs: TopicBrief[] = topicRows.map((r: TopicRow) => this.brief(r));
    const byKey = new Map<string, TopicBrief>(briefs.map((b: TopicBrief) => [b.key, b]));
    const openKeys = new Set<string>(questionRows.map((q: QuestionRow) => q.topic_key));
    const viewInputOf = (r: TopicRow) => ({
      key: r.key,
      project_key: r.project_key,
      kind: str(r.data?.kind) || 'topic',
      state: r.state,
      unseen: r.unseen,
      tone: str(r.data?.tone) || null,
      board: typeof r.data?.board === 'string' ? r.data.board : null,
      view: topicViewOf(r.data?.view),
      latest_status: r.latest_status,
      updated_at: num(r.updated_at),
    });
    const viewInputs = topicRows.map(viewInputOf);
    const viewByKey = new Map(viewInputs.map((x) => [x.key, resolveTopicView(x, { hasOpenQuestion: openKeys.has(x.key) })]));
    const waiting: WaitingItem[] = [];
    const seen = new Set<string>();
    for (const q of questionRows) {
      const topic: TopicBrief | undefined = byKey.get(q.topic_key);
      if (!topic) continue;
      seen.add(topic.key);
      waiting.push({ topic, question: questionView(q) });
    }
    for (const b of briefs) {
      if (viewByKey.get(b.key)?.tone === 'waiting' && !seen.has(b.key)) waiting.push({ topic: b, question: null });
    }
    const projects: ProjectBrief[] = projectRows.map((p: ProjectRow): ProjectBrief => {
      const c = countProjectTopics(viewInputs, p.key, openKeys);
      return {
        key: p.key,
        title: p.title,
        status: p.status,
        status_reason: str(p.data?.status_reason),
        goal: str(p.data?.goal),
        topic_count: c.topics,
        waiting_count: c.waiting,
        running_count: c.running,
        updated_at: num(p.updated_at),
      };
    });
    const running: TopicBrief[] = briefs.filter((b: TopicBrief) => viewByKey.get(b.key)?.group === 'running');
    const unseen: TopicBrief[] = briefs.filter((b: TopicBrief) => viewByKey.get(b.key)?.unread_result === true);
    const shown = new Set<string>([...waiting.map((w: WaitingItem) => w.topic.key), ...running.map((b: TopicBrief) => b.key), ...unseen.map((b: TopicBrief) => b.key)]);
    const loose: TopicBrief[] = briefs.filter((b: TopicBrief) => !b.project_key && !shown.has(b.key));
    return {
      waiting,
      running,
      unseen,
      projects,
      loose,
      synced_at: await this.syncedAt(),
    };
  }

  /** 专项页（compact=1 的快照不带记忆和文件时由它补）。T1082 二期：四条查询并行发，不再一条等一条 */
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
    return {
      key: p.key,
      title: p.title,
      goal: str(d.goal),
      status: p.status,
      status_reason: str(d.status_reason),
      lead_topic_key: str(d.lead_topic_key) || null,
      memory: arr<MemoryItem>(d.memory),
      library: arr<LibraryItem>(d.library),
      updated_at: num(p.updated_at),
      topics: topicRows.map((r: TopicRow) => this.brief(r)),
      outbox,
      synced_at: syncedAt,
    };
  }

  async topic(key: string): Promise<TopicDetailResponse> {
    const res = await this.db.execute(sql`${TOPIC_SELECT} where t.key = ${key}`);
    const t: TopicRow | undefined = asRows<TopicRow>(res)[0];
    if (!t) throw new NotFoundException('没有这个话题');
    const turnRows = asRows<TurnRow>(
      await this.db.execute(
        sql`select key, seq, role, status, body, data from turns where topic_key = ${key} order by seq asc`,
      ),
    );
    const qRow: QuestionRow | undefined = asRows<QuestionRow>(
      await this.db.execute(
        sql`select key, topic_key, turn_key, state, data from questions
          where topic_key = ${key} and (state = 'open' or data->>'restorable' = 'true') order by _created_at desc limit 1`,
      ),
    )[0];
    let projectTitle: string | null = null;
    if (t.project_key) {
      const pr = asRows<{ title: string }>(
        await this.db.execute(sql`select title from projects where key = ${t.project_key}`),
      )[0];
      projectTitle = pr?.title ?? null;
    }
    const turns: TurnView[] = turnRows.map((r: TurnRow): TurnView => {
      const d: Record<string, unknown> = obj(r.data);
      const messageId: string = typeof d.message_id === 'string' && d.message_id && d.message_id.length <= 160 ? d.message_id : '';
      const sourceOp: string = typeof d.source_op === 'string' && d.source_op && d.source_op.length <= 128 ? d.source_op : '';
      return {
        key: r.key,
        seq: r.seq,
        role: r.role,
        status: r.status,
        body: r.body,
        job_id: str(d.job_id) || null,
        started_at: typeof d.started_at === 'number' ? d.started_at : null,
        ended_at: typeof d.ended_at === 'number' ? d.ended_at : null,
        artifacts: artifactsOf(d.artifacts),
        ...(messageId ? { message_id: messageId } : {}),
        ...(sourceOp ? { source_op: sourceOp } : {}),
      };
    });
    return {
      topic: this.brief(t),
      workspace: str(t.data?.workspace),
      project_title: projectTitle,
      turns,
      question: qRow ? questionView(qRow) : null,
      outbox: await outboxOf(this.db, 'topic_key', key, 20),
      synced_at: await this.syncedAt(),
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

  /** v68：按会话聚合的搜索（workbench.search.ts）；aborted 为真时不再起后面的查询 */
  search(q: string, aborted: () => boolean = () => false): Promise<SearchResult> {
    return this.finder.search(q, aborted);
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

  room(after: string | null, page: PageOptions = {}, project: string | null = null): Promise<RoomResponse> {
    return this.rooms.room(after, page, project);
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

  outboxStatus(opId: string, waitMs = 0, aborted: () => boolean = () => false): Promise<OutboxStatus> {
    return this.outbox.outboxStatus(opId, waitMs, aborted);
  }

  usage(): Promise<UsageResponse | null> {
    return this.entries.usage();
  }

  usageDetail(): Promise<UsageDetailResponse | null> {
    return this.entries.usageDetail();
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

  tidy(): Promise<TidyResponse> {
    return this.entries.tidy();
  }
}
