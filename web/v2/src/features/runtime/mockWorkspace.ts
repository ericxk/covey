/**
 * Mock API 与 EntityStore / optimisticOps 桥接引擎：
 * - 全部写操作统一走 executeOptimisticOp(store, client, req)；
 * - 当后端尚未实现 /api/v1/ops（404/501）或显式处于 mock 模式时，自动在本地模拟回执与 delta 收口；
 * - 当服务端或测试桩显式返回 400/409 等业务错误时，原样回滚乐观叠加层。
 */
import type {
  HubOpRequest,
  HubOpResponse,
  ProjectEntity,
  QuestionEntity,
  TopicEntity,
  TurnEntity,
  WsEntityType,
} from '@v2/shared';
import { HubRequestError, type HubClient } from '@v2/net';
import {
  executeOptimisticOp,
  type EntityStore,
  type OptimisticPatch,
} from '@v2/store';
import {
  buildFallbackProjectDetail,
  buildFallbackQuestionDetail,
  buildFallbackTopicTurns,
  createDemoBootstrapPayload,
  createInitialMockSeeds,
  type MockSeedBundle,
} from './mockSeeds';
import type {
  BranchSessionDetail,
  ButlerQueuedBubble,
  ButlerTrackInfo,
  ConversationTurnDetail,
  ProjectDetail,
  QuestionDetail,
  SessionHealthInfo,
  TopicExtraDetail,
  WatcherItem,
} from './types';

export const MAX_ACTIVE_PROJECTS = 50 as const;

export interface MockWorkspaceOptions {
  /** 测试或离线演示时直接走本地 Mock 回执，不发真实 fetch。 */
  mockOnly?: boolean;
  nowSec?: () => number;
}

export class MockWorkspaceEngine {
  private readonly store: EntityStore;
  private readonly hubClient?: Pick<HubClient, 'sendOp'>;
  private readonly mockOnly: boolean;
  private readonly nowSec: () => number;
  private readonly listeners = new Set<() => void>();
  private version = 0;
  private seeds: MockSeedBundle;
  private nextLocalNumber = 120;
  private nextLocalId = 1;

  constructor(
    store: EntityStore,
    hubClient?: Pick<HubClient, 'sendOp'>,
    options?: MockWorkspaceOptions,
  ) {
    this.store = store;
    this.hubClient = hubClient;
    this.mockOnly = Boolean(options?.mockOnly);
    this.nowSec = options?.nowSec ?? (() => Math.floor(Date.now() / 1000));
    this.seeds = createInitialMockSeeds(this.nowSec());
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getVersion = (): number => this.version;

  private notify(): void {
    this.version += 1;
    for (const fn of this.listeners) {
      fn();
    }
  }

  /** 将内置演示数据载入空 EntityStore（仅在演示或单测显式调用）。 */
  loadDemoBootstrap(): void {
    const now = this.nowSec();
    this.seeds = createInitialMockSeeds(now);
    this.store.applyBootstrap(createDemoBootstrapPayload(now));
    this.store.setConnState('live');
    this.notify();
  }

  // ── 只读详情查询（自动合并 EntityStore 权威数据与确定性回退） ──────────────

  getTopicTurns(topicId: string): readonly ConversationTurnDetail[] {
    const seeded = this.seeds.turnsByTopic[topicId];
    if (seeded) return seeded;
    const topic = this.store.getEntity('topic', topicId);
    if (!topic) return [];
    const fallback = buildFallbackTopicTurns(topic);
    this.seeds.turnsByTopic[topicId] = fallback;
    return fallback;
  }

  getQuestionDetail(questionId: string): QuestionDetail | null {
    const seeded = this.seeds.questionsById[questionId];
    if (seeded) return seeded;
    const q = this.store.getEntity('question', questionId);
    if (!q) return null;
    const built = buildFallbackQuestionDetail(q, (id) => this.store.getEntity('topic', id));
    this.seeds.questionsById[questionId] = built;
    return built;
  }

  getProjectDetail(projectId: string): ProjectDetail | null {
    const seeded = this.seeds.projectsById[projectId];
    if (seeded) return seeded;
    const proj = this.store.getEntity('project', projectId);
    if (!proj) return null;
    const childTopics = this.store
      .getProjectTopicIds(projectId)
      .map((tid) => this.store.getEntity('topic', tid))
      .filter((t): t is TopicEntity => Boolean(t));
    const built = buildFallbackProjectDetail(proj, childTopics);
    this.seeds.projectsById[projectId] = built;
    return built;
  }

  getTopicExtra(topicId: string): TopicExtraDetail {
    const existing = this.seeds.topicExtras[topicId];
    if (existing) return existing;
    const topic = this.store.getEntity('topic', topicId);
    const created: TopicExtraDetail = {
      topicId,
      canBranch: true,
      idleSinceSec: topic?.updated_at ?? this.nowSec(),
      steps: [],
      pendingBranchNotes: [],
    };
    this.seeds.topicExtras[topicId] = created;
    return created;
  }

  getButlerTracks(): readonly ButlerTrackInfo[] {
    return this.seeds.butlerTracks;
  }

  getButlerQueued(): readonly ButlerQueuedBubble[] {
    return this.seeds.butlerQueued;
  }

  getWatchers(topicId?: string | null): readonly WatcherItem[] {
    if (!topicId || topicId === 'global' || topicId === 'butler') {
      return this.seeds.watchers;
    }
    return this.seeds.watchers.filter((w) => !w.topicId || w.topicId === topicId);
  }

  getSessionHealth(scopeKey: string): SessionHealthInfo {
    return this.seeds.sessionHealthByScope[scopeKey] ?? this.seeds.sessionHealthByScope.global;
  }

  getBranchForOrigin(originTopicId: string): BranchSessionDetail | null {
    return this.seeds.branchesByOrigin[originTopicId] ?? null;
  }

  getBranchById(branchId: string): BranchSessionDetail | null {
    for (const item of Object.values(this.seeds.branchesByOrigin)) {
      if (item.id === branchId) return item;
    }
    return null;
  }

  countActiveProjects(): number {
    let count = 0;
    for (const pid of this.store.getProjectIds()) {
      const p = this.store.getEntity('project', pid);
      if (p && p.mode === 'project' && p.status === 'active') count += 1;
    }
    return count;
  }

  // ── 统一幂等写通道：经 optimisticOps 提交，必要时走 Mock delta 收口 ─────────

  private applyLocalDelta(
    entity: WsEntityType,
    id: string,
    op: 'upsert' | 'delete',
    patch?: Record<string, unknown>,
  ): { generation: string; seq: number } {
    const cursor = this.store.getCursorMeta();
    const generation = cursor.generation || 'gen-v2-demo';
    const nextSeq = cursor.seq + 1;
    const raw = this.store.getRawEntity(entity, id);
    const nextRev = (raw?.rev ?? 0) + 1;
    this.store.applyDelta({
      t: 'delta',
      generation,
      seq: nextSeq,
      entity,
      id,
      op,
      rev: nextRev,
      patch,
    });
    this.store.flush();
    return { generation, seq: nextSeq };
  }

  private createOpAdapter(onMockApply: () => { generation: string; seq: number; result?: Record<string, unknown> }): Pick<HubClient, 'sendOp'> {
    return {
      sendOp: async (req: HubOpRequest, opId?: string, signal?: AbortSignal): Promise<HubOpResponse> => {
        const resolvedOpId = opId || `op_${Date.now()}_${this.nextLocalId++}`;
        if (!this.mockOnly && this.hubClient) {
          try {
            const res = await this.hubClient.sendOp(req, resolvedOpId, signal);
            // 服务端成功接单后同步刷新本地视图补充状态；未带 result 时承接本地模拟回执
            const applied = onMockApply();
            return {
              ...res,
              result: res.result ?? applied.result,
            };
          } catch (err) {
            // 仅在 M2-P2 尚未接通（404 / 501 / 服务不可用）时转本地 Mock；400/409/403 原样抛出触发回滚
            const shouldFallback =
              err instanceof HubRequestError
                ? err.status === 404 || err.status === 501 || err.code === 'hub_unavailable'
                : true;
            if (!shouldFallback) throw err;
          }
        }
        const applied = onMockApply();
        return {
          op_id: resolvedOpId,
          ok: true,
          generation: applied.generation,
          seq: applied.seq,
          result: applied.result,
        };
      },
    };
  }

  async runOp(
    req: HubOpRequest,
    onMockApply: () => { generation: string; seq: number; result?: Record<string, unknown> },
    patch?: OptimisticPatch,
  ): Promise<HubOpResponse> {
    const adapter = this.createOpAdapter(onMockApply);
    const res = await executeOptimisticOp(this.store, adapter, req, patch ? { patch } : undefined);
    this.notify();
    return res;
  }

  private currentCursor(): { generation: string; seq: number } {
    const c = this.store.getCursorMeta();
    return { generation: c.generation || 'gen-v2-demo', seq: c.seq };
  }

  // ── 核心业务动作（全部经 runOp → optimisticOps） ────────────────────────────

  async launchTopic(input: { title: string; prompt?: string; projectId?: string | null }): Promise<string> {
    const now = this.nowSec();
    const num = this.nextLocalNumber++;
    const topicId = `t_${num}`;
    const title = input.title.trim() || `新话题 T${num}`;

    await this.runOp(
      {
        kind: 'launch',
        target: { project_id: input.projectId ?? null },
        payload: { title, prompt: input.prompt ?? '' },
      },
      () => {
        const cur = this.applyLocalDelta('topic', topicId, 'upsert', {
          id: topicId,
          number: num,
          title,
          tone: input.prompt?.trim() ? 'running' : 'idle',
          project_id: input.projectId ?? null,
          custody: 'owner',
          pinned_at: null,
          unread: false,
          dismissed: false,
          updated_at: now,
          summary: input.prompt?.trim() || '新话题已就绪，可直接开始对话。',
        });
        this.applyLocalDelta('topic_desk', topicId, 'upsert', {
          id: `desk_${topicId}`,
          topic_id: topicId,
          in_desk: true,
          custody: 'owner',
          unread: false,
          closed: false,
          updated_at: now,
        });
        this.seeds.turnsByTopic[topicId] = input.prompt?.trim()
          ? [
              {
                id: `msg_${topicId}_u1`,
                jobKey: `job_${topicId}_1`,
                jobId: `${6000 + num}`,
                topicId,
                role: 'owner',
                track: 0,
                status: 'done',
                text: input.prompt.trim(),
                createdAt: now,
                startedAt: now,
              },
              {
                id: `msg_${topicId}_a1`,
                jobKey: `job_${topicId}_1`,
                jobId: `${6000 + num}`,
                topicId,
                role: 'agent',
                track: 0,
                status: 'running',
                replyQuote: { speaker: 'owner', timeLabel: '刚刚', excerpt: input.prompt.trim().slice(0, 24) },
                text: '',
                createdAt: now,
                startedAt: now,
                liveState: {
                  stage: 'waiting_model',
                  stage_since: now,
                  started_at: now,
                  last_activity_at: now,
                  quiet_warn_seconds: 180,
                  auto_stop_seconds: 600,
                },
                steps: [],
              },
            ]
          : [];
        this.seeds.topicExtras[topicId] = {
          topicId,
          canBranch: true,
          idleSinceSec: now,
          steps: [],
          pendingBranchNotes: [],
        };
        return { ...cur, result: { topic_id: topicId, number: num } };
      },
    );
    return topicId;
  }

  async togglePin(topicId: string, pinned: boolean): Promise<void> {
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'topic_pin',
        target: { topic_id: topicId },
        payload: { pinned },
      },
      () =>
        this.applyLocalDelta('topic', topicId, 'upsert', {
          pinned_at: pinned ? now : null,
        }),
    );
  }

  async setTopicRead(topicId: string, unread: boolean): Promise<void> {
    await this.runOp(
      {
        kind: unread ? 'mark_unseen' : 'seen',
        target: { topic_id: topicId },
        payload: {},
      },
      () =>
        this.applyLocalDelta('topic', topicId, 'upsert', {
          unread,
        }),
    );
  }

  async setTopicDesk(topicId: string, inDesk: boolean, closedBy: 'owner' | 'auto' = 'owner'): Promise<void> {
    const now = this.nowSec();
    const extra = this.getTopicExtra(topicId);
    await this.runOp(
      {
        kind: 'topic_desk',
        target: { topic_id: topicId },
        payload: { in_desk: inDesk, closed: !inDesk },
      },
      () => {
        extra.deskClosedBy = inDesk ? undefined : closedBy;
        return this.applyLocalDelta('topic_desk', topicId, 'upsert', {
          topic_id: topicId,
          in_desk: inDesk,
          closed: !inDesk,
          updated_at: now,
        });
      },
    );
  }

  async setTopicCustody(topicId: string, custody: 'owner' | 'lead', note?: string): Promise<void> {
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'topic_custody',
        target: { topic_id: topicId },
        payload: { custody, ...(note ? { note: note.slice(0, 500) } : {}) },
      },
      () => {
        const c1 = this.applyLocalDelta('topic', topicId, 'upsert', {
          custody,
          updated_at: now,
        });
        this.applyLocalDelta('topic_desk', topicId, 'upsert', {
          topic_id: topicId,
          custody,
          in_desk: custody === 'owner',
          closed: false,
          updated_at: now,
        });
        return c1;
      },
    );
  }

  async renameTopic(topicId: string, title: string): Promise<void> {
    const clean = title.trim();
    if (!clean) return;
    await this.runOp(
      {
        kind: 'topic_rename',
        target: { topic_id: topicId },
        payload: { title: clean },
      },
      () => this.applyLocalDelta('topic', topicId, 'upsert', { title: clean }),
    );
  }

  async moveTopicToProject(topicId: string, projectId: string | null): Promise<void> {
    await this.runOp(
      {
        kind: 'topic_move',
        target: { topic_id: topicId, project_id: projectId },
        payload: { project_id: projectId },
      },
      () => this.applyLocalDelta('topic', topicId, 'upsert', { project_id: projectId }),
    );
  }

  /** 定向按 target_job_id 单路停止（绝不误停管家其他并行支线或其他话题）。 */
  async stopRunByJobId(topicId: string, jobId: string, jobKey?: string): Promise<void> {
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'stop',
        target: { topic_id: topicId, job_id: jobId },
        payload: { target_job_id: jobId, ...(jobKey ? { job_key: jobKey } : {}) },
      },
      () => {
        // 1) 仅停命中的管家支线
        for (const tr of this.seeds.butlerTracks) {
          if (tr.jobId === jobId || (jobKey && tr.jobKey === jobKey)) {
            tr.status = 'stopped';
            tr.liveState = { ...tr.liveState, stage: 'settling', stage_since: now };
          }
        }
        // 2) 仅停命中的对话轮
        const list = this.seeds.turnsByTopic[topicId];
        if (list) {
          for (const turn of list) {
            if (turn.jobId === jobId || (jobKey && turn.jobKey === jobKey)) {
              turn.status = 'cancelled';
              turn.liveState = null;
            }
          }
        }
        // 3) 仅更新命中的 EntityStore turn 行
        for (const runId of this.store.getActiveRunIds()) {
          const run = this.store.getEntity('turn', runId) as TurnEntity | undefined;
          if (run && (run.id === jobId || run.job_key === jobKey || run.job_key === jobId)) {
            return this.applyLocalDelta('turn', run.id, 'upsert', {
              status: 'cancelled',
              finished_at: now,
              live_state: null,
            });
          }
        }
        return this.currentCursor();
      },
    );
  }

  async sendMessage(
    topicId: string,
    text: string,
    opts?: { switchToOwner?: boolean; track?: number },
  ): Promise<void> {
    const clean = text.trim();
    if (!clean) return;
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'say',
        target: { topic_id: topicId },
        payload: { text: clean, ...(opts?.track !== undefined ? { track: opts.track } : {}) },
      },
      () => {
        const turns = this.seeds.turnsByTopic[topicId] ?? [];
        const newJobNum = 7000 + this.nextLocalId++;
        const jobKey = `job_${topicId}_${newJobNum}`;
        const extra = this.seeds.topicExtras[topicId];
        const attachedNoteCount = extra?.pendingBranchNotes.length ?? 0;

        turns.push({
          id: `u_${newJobNum}`,
          jobKey,
          jobId: String(newJobNum),
          topicId,
          role: 'owner',
          track: opts?.track ?? 0,
          status: 'done',
          text:
            attachedNoteCount > 0
              ? `${clean}\n（已自动附带 ${attachedNoteCount} 条共创背景）`
              : clean,
          createdAt: now,
          startedAt: now,
        });
        turns.push({
          id: `a_${newJobNum}`,
          jobKey,
          jobId: String(newJobNum),
          topicId,
          role: 'agent',
          track: opts?.track ?? 0,
          status: 'done',
          replyQuote: { speaker: 'owner', timeLabel: '刚刚', excerpt: clean.slice(0, 24) },
          text: `收到，已按你的要求「${clean.slice(0, 40)}${clean.length > 40 ? '…' : ''}」记录并推进。`,
          createdAt: now + 1,
          startedAt: now,
        });
        this.seeds.turnsByTopic[topicId] = [...turns];
        if (extra && attachedNoteCount > 0) {
          extra.pendingBranchNotes = [];
        }

        if (topicId === 'butler') {
          return this.currentCursor();
        }
        const existingTopic = this.store.getEntity('topic', topicId);
        if (existingTopic) {
          const nextCustody = opts?.switchToOwner ? 'owner' : existingTopic.custody;
          const cur = this.applyLocalDelta('topic', topicId, 'upsert', {
            custody: nextCustody,
            updated_at: now,
            unread: false,
          });
          this.applyLocalDelta('topic_desk', topicId, 'upsert', {
            topic_id: topicId,
            in_desk: true,
            closed: false,
            custody: nextCustody,
            updated_at: now,
          });
          return cur;
        }
        return this.currentCursor();
      },
    );
  }

  async answerQuestion(
    questionId: string,
    optionId: string,
    note?: string,
  ): Promise<void> {
    const now = this.nowSec();
    const detail = this.getQuestionDetail(questionId);
    const qEntity = this.store.getEntity('question', questionId) as QuestionEntity | undefined;
    await this.runOp(
      {
        kind: 'answer',
        target: { topic_id: qEntity?.topic_id ?? detail?.topicId ?? null, project_id: qEntity?.project_id ?? detail?.projectId ?? null },
        payload: { question_id: questionId, option_id: optionId, note: note ?? '' },
      },
      () => {
        if (detail) {
          detail.answeredOptionId = optionId;
          detail.answeredNote = note?.trim() || undefined;
          detail.answeredAt = now;
        }
        if (qEntity) {
          const cur = this.applyLocalDelta('question', questionId, 'upsert', {
            status: 'answered',
          });
          if (qEntity.project_id) {
            const proj = this.store.getEntity('project', qEntity.project_id);
            if (proj) {
              this.applyLocalDelta('project', proj.id, 'upsert', {
                pending_count: Math.max(0, proj.pending_count - 1),
                tone: proj.running_count > 0 ? 'running' : 'idle',
              });
            }
          }
          return cur;
        }
        return this.currentCursor();
      },
    );
  }

  async undoQuestionAnswer(questionId: string): Promise<void> {
    const detail = this.getQuestionDetail(questionId);
    const qEntity = this.store.getEntity('question', questionId);
    await this.runOp(
      {
        kind: 'answer',
        target: { topic_id: qEntity?.topic_id ?? detail?.topicId ?? null },
        payload: { question_id: questionId, undo: true },
      },
      () => {
        if (detail) {
          detail.answeredOptionId = undefined;
          detail.answeredNote = undefined;
          detail.answeredAt = undefined;
        }
        if (qEntity) {
          const cur = this.applyLocalDelta('question', questionId, 'upsert', {
            status: 'open',
          });
          if (qEntity.project_id) {
            const proj = this.store.getEntity('project', qEntity.project_id);
            if (proj) {
              this.applyLocalDelta('project', proj.id, 'upsert', {
                pending_count: proj.pending_count + 1,
                tone: 'waiting',
              });
            }
          }
          return cur;
        }
        return this.currentCursor();
      },
    );
  }

  async editButlerQueueItem(itemId: string, nextText: string | null): Promise<void> {
    await this.runOp(
      {
        kind: 'queue_edit',
        target: { topic_id: 'butler' },
        payload: nextText === null ? { item_id: itemId, action: 'withdraw' } : { item_id: itemId, action: 'edit', text: nextText.trim() },
      },
      () => {
        if (nextText === null) {
          this.seeds.butlerQueued = this.seeds.butlerQueued
            .filter((item) => item.id !== itemId)
            .map((item, idx) => ({ ...item, order: idx + 1 }));
        } else {
          const clean = nextText.trim();
          if (clean) {
            this.seeds.butlerQueued = this.seeds.butlerQueued.map((item) =>
              item.id === itemId ? { ...item, text: clean } : item,
            );
          }
        }
        return this.currentCursor();
      },
    );
  }

  async createGroup(input: {
    title: string;
    avatarColor: string;
    avatarIcon: string;
    topicIds: readonly string[];
  }): Promise<string> {
    const cleanTitle = input.title.trim();
    if (!cleanTitle) throw new Error('请输入分组名称');
    const now = this.nowSec();
    const id = `g_${this.nextLocalId++}`;
    await this.runOp(
      {
        kind: 'group_op',
        target: {},
        payload: {
          action: 'group_create',
          title: cleanTitle,
          avatar_color: input.avatarColor,
          avatar_icon: input.avatarIcon,
          topic_ids: input.topicIds,
        },
      },
      () => {
        const cur = this.applyLocalDelta('project', id, 'upsert', {
          id,
          title: cleanTitle,
          mode: 'group',
          status: 'active',
          tone: 'idle',
          pending_count: 0,
          running_count: 0,
          updated_at: now,
        });
        for (const tid of input.topicIds) {
          this.applyLocalDelta('topic', tid, 'upsert', { project_id: id });
        }
        this.seeds.projectsById[id] = {
          projectId: id,
          avatarColor: input.avatarColor,
          avatarIcon: input.avatarIcon,
          background: '手动建立的纯归类分组，不启用负责人，零额外模型消耗，话题不会 3 天自动沉降。',
          goal: '按主题整理关联话题，随时可一键开启负责人转为专项。',
          doneGoals: 0,
          totalGoals: Math.max(1, input.topicIds.length),
          actions: [],
          railTopicNumbers: [],
          deliverables: [],
          dispatchCluster: [],
          autoHandledNotes: [],
          tokenBreakdown: [],
        };
        return { ...cur, result: { project_id: id } };
      },
    );
    return id;
  }

  async upgradeGroupToProject(
    projectId: string,
    mode: 'silent' | 'tidy_now' = 'silent',
  ): Promise<void> {
    const activeCount = this.countActiveProjects();
    if (activeCount >= MAX_ACTIVE_PROJECTS) {
      throw new Error(`活跃专项已达上限（${activeCount}/${MAX_ACTIVE_PROJECTS}），请先收起或降级已有专项后再开启负责人。`);
    }
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        payload: { action: 'group_upgrade', mode },
      },
      () =>
        this.applyLocalDelta('project', projectId, 'upsert', {
          mode: 'project',
          status: 'active',
          lead_attention:
            mode === 'tidy_now'
              ? '负责人已就绪并开始梳理组内话题'
              : '负责人已静默就绪（零启动消耗）',
          updated_at: this.nowSec(),
        }),
    );
  }

  /** 降级为手动分组：按拍板不放 7 天撤销条，随时可一键开启负责人升回，同步将组内托管子线转为我在手。 */
  async downgradeProjectToGroup(projectId: string): Promise<void> {
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        payload: { action: 'group_downgrade' },
      },
      () => {
        const childIds = this.store.getProjectTopicIds(projectId);
        for (const tid of childIds) {
          const t = this.store.getEntity('topic', tid);
          if (t?.custody === 'lead') {
            this.applyLocalDelta('topic', tid, 'upsert', { custody: 'owner', updated_at: now });
            this.applyLocalDelta('topic_desk', tid, 'upsert', {
              topic_id: tid,
              in_desk: true,
              custody: 'owner',
              closed: false,
              updated_at: now,
            });
          }
        }
        return this.applyLocalDelta('project', projectId, 'upsert', {
          mode: 'group',
          lead_attention: null,
          pending_count: 0,
          updated_at: now,
        });
      },
    );
  }

  /** 解散分组：绝不删任何话题与对话，组内话题安全退回独立话题。 */
  async dissolveGroup(projectId: string): Promise<void> {
    const proj = this.store.getEntity('project', projectId) as ProjectEntity | undefined;
    if (!proj) return;
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        payload: { action: 'group_dissolve' },
      },
      () => {
        const childIds = this.store.getProjectTopicIds(projectId);
        for (const tid of childIds) {
          this.applyLocalDelta('topic', tid, 'upsert', { project_id: null, custody: 'owner' });
        }
        delete this.seeds.projectsById[projectId];
        return this.applyLocalDelta('project', projectId, 'delete');
      },
    );
  }

  async renameProject(projectId: string, title: string): Promise<void> {
    const clean = title.trim();
    if (!clean) return;
    await this.runOp(
      {
        kind: 'project_update',
        target: { project_id: projectId },
        payload: { title: clean },
      },
      () => this.applyLocalDelta('project', projectId, 'upsert', { title: clean }),
    );
  }

  // ── 共创静默分支三件套 ───────────────────────────────────────────────────

  openOrCreateBranch(originTopicId: string, excerpt?: string): BranchSessionDetail {
    const existing = this.seeds.branchesByOrigin[originTopicId];
    if (existing && existing.state === 'exploring') {
      if (excerpt && !existing.excerpt) {
        existing.excerpt = excerpt;
        this.notify();
      }
      return existing;
    }
    const topic = this.store.getEntity('topic', originTopicId);
    const now = this.nowSec();
    const created: BranchSessionDetail = {
      id: `branch_${originTopicId}_${this.nextLocalId++}`,
      originTopicId,
      originNumber: topic?.number ?? null,
      originTitle: topic?.title ?? '原话题',
      state: 'exploring',
      quiet: true,
      excerpt: excerpt ?? topic?.summary ?? '',
      createdAt: now,
      updatedAt: now,
      turns: [],
    };
    this.seeds.branchesByOrigin[originTopicId] = created;
    this.notify();
    return created;
  }

  async sendBranchMessage(originTopicId: string, text: string): Promise<void> {
    const clean = text.trim();
    if (!clean) return;
    const existing = this.seeds.branchesByOrigin[originTopicId];
    if (existing?.state === 'discarded') {
      throw new Error('该共创支线已舍弃，不能继续发送消息');
    }
    const branch = existing ?? this.openOrCreateBranch(originTopicId);
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'say',
        target: { topic_id: branch.id },
        payload: { text: clean, delivery_mode: 'branch_quiet' },
      },
      () => {
        const idx = this.nextLocalId++;
        branch.turns = [
          ...branch.turns,
          {
            id: `bu_${idx}`,
            jobKey: `job_br_${idx}`,
            jobId: String(8000 + idx),
            topicId: branch.id,
            role: 'owner',
            track: 0,
            status: 'done',
            text: clean,
            createdAt: now,
            startedAt: now,
          },
          {
            id: `ba_${idx}`,
            jobKey: `job_br_${idx}`,
            jobId: String(8000 + idx),
            topicId: branch.id,
            role: 'agent',
            track: 0,
            status: 'done',
            replyQuote: { speaker: 'owner', timeLabel: '刚刚', excerpt: clean.slice(0, 24) },
            text: `已在静默共创中推演「${clean.slice(0, 48)}${clean.length > 48 ? '…' : ''}」：结论不会打扰飞书与原话题主线，确认满意后点下方「提炼并回」即可带回原话题。`,
            createdAt: now + 1,
            startedAt: now,
          },
        ];
        branch.updatedAt = now + 1;
        return this.currentCursor();
      },
    );
  }

  async distillBranch(originTopicId: string): Promise<{ text: string; fallback: boolean; rounds: number }> {
    const branch = this.seeds.branchesByOrigin[originTopicId];
    if (!branch || branch.state === 'discarded') {
      throw new Error('已舍弃的共创支线不支持提炼');
    }
    const res = await this.runOp(
      {
        kind: 'branch_distill',
        target: { topic_id: branch.id },
        payload: { origin_topic_id: originTopicId },
      },
      () => {
        const lines = branch.turns
          .filter((t) => t.role === 'agent')
          .map((t) => t.text.trim())
          .filter(Boolean);
        const text =
          lines.length > 0
            ? `共创提炼结论（来自静默共创）：\n${lines[lines.length - 1]}`
            : `共创提炼结论：围绕「${branch.originTitle}」完成边界核对，建议先按当前最小改动方案推进。`;
        return {
          ...this.currentCursor(),
          result: { ok: true, text, fallback: false, rounds: Math.max(1, Math.ceil(branch.turns.length / 2)) },
        };
      },
    );
    const result = res.result ?? {};
    return {
      text: typeof result.text === 'string' ? result.text : '',
      fallback: Boolean(result.fallback),
      rounds: typeof result.rounds === 'number' ? result.rounds : 1,
    };
  }

  async mergeBranch(
    originTopicId: string,
    text: string,
    mode: 'next_turn' | 'immediate',
  ): Promise<void> {
    const clean = text.trim();
    if (!clean) throw new Error('并回内容不能为空');
    const branch = this.seeds.branchesByOrigin[originTopicId];
    if (!branch || branch.state === 'discarded') {
      throw new Error('已舍弃的共创支线不能并回');
    }
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'branch_merge',
        target: { topic_id: originTopicId },
        payload: { branch_id: branch.id, text: clean, mode },
      },
      () => {
        branch.state = 'merged';
        branch.mergedAt = now;
        branch.mergeMode = mode;
        branch.updatedAt = now;

        const extra = this.getTopicExtra(originTopicId);
        if (mode === 'next_turn') {
          extra.pendingBranchNotes = [
            ...extra.pendingBranchNotes,
            {
              id: `pbn_${this.nextLocalId++}`,
              kind: 'merge',
              sourceTopicId: branch.id,
              sourceNumber: branch.originNumber,
              sourceTitle: `共创：${branch.originTitle}`,
              preview: clean.slice(0, 96) + (clean.length > 96 ? '…' : ''),
              text: clean,
              at: now,
            },
          ];
          return this.currentCursor();
        }
        // immediate 模式直接写入原话题对话流
        const turns = this.seeds.turnsByTopic[originTopicId] ?? [];
        const idNum = this.nextLocalId++;
        this.seeds.turnsByTopic[originTopicId] = [
          ...turns,
          {
            id: `bm_${idNum}`,
            jobKey: `job_bm_${idNum}`,
            jobId: String(8500 + idNum),
            topicId: originTopicId,
            role: 'owner',
            track: 0,
            status: 'done',
            text: `【共创结论立即继续】\n${clean}`,
            createdAt: now,
            startedAt: now,
          },
        ];
        return this.applyLocalDelta('topic', originTopicId, 'upsert', { updated_at: now });
      },
    );
  }

  async discardBranch(originTopicId: string, reason?: string): Promise<void> {
    const branch = this.seeds.branchesByOrigin[originTopicId];
    if (!branch) return;
    const cleanReason = reason?.trim().slice(0, 300) || undefined;
    const now = this.nowSec();
    await this.runOp(
      {
        kind: 'branch_discard',
        target: { topic_id: branch.id },
        payload: { origin_topic_id: originTopicId, ...(cleanReason ? { reason: cleanReason } : {}) },
      },
      () => {
        // 终态不可复活，且二次舍弃不覆写首次不采纳原因
        if (branch.state !== 'discarded') {
          branch.state = 'discarded';
          branch.discardReason = cleanReason;
          branch.updatedAt = now;
          if (cleanReason) {
            const extra = this.getTopicExtra(originTopicId);
            extra.pendingBranchNotes = [
              ...extra.pendingBranchNotes,
              {
                id: `pbn_d_${this.nextLocalId++}`,
                kind: 'discard_reason',
                sourceTopicId: branch.id,
                sourceNumber: branch.originNumber,
                sourceTitle: `已舍弃共创：${branch.originTitle}`,
                preview: `不采纳原因：${cleanReason}`,
                text: cleanReason,
                at: now,
              },
            ];
          }
        }
        return this.currentCursor();
      },
    );
  }

  // ── 守候项与模型配置操作 ─────────────────────────────────────────────────

  async cancelWatcher(watcherId: string, kind: 'bg' | 'revisit'): Promise<void> {
    await this.runOp(
      {
        kind: kind === 'bg' ? 'bg_stop' : 'revisit_cancel',
        target: {},
        payload: { id: watcherId },
      },
      () => {
        this.seeds.watchers = this.seeds.watchers.filter((w) => w.id !== watcherId);
        return this.currentCursor();
      },
    );
  }

  async revertFailover(scopeKey: string): Promise<void> {
    const health = this.seeds.sessionHealthByScope[scopeKey];
    if (!health?.failover?.active) return;
    await this.runOp(
      {
        kind: 'switch',
        target: { topic_id: scopeKey === 'butler' ? 'butler' : scopeKey },
        payload: { action: 'revert_failover', model: health.failover.fromModel },
      },
      () => {
        const target = this.seeds.sessionHealthByScope[scopeKey];
        if (target?.failover) {
          target.model = target.failover.fromModel;
          target.failover = { ...target.failover, active: false };
        }
        return this.currentCursor();
      },
    );
  }

  async restoreFollowGlobalConfig(scopeKey: string): Promise<void> {
    await this.runOp(
      {
        kind: 'switch',
        target: { topic_id: scopeKey },
        payload: { action: 'follow_global' },
      },
      () => {
        const cur = this.seeds.sessionHealthByScope[scopeKey];
        const globalCfg = this.seeds.sessionHealthByScope.global;
        if (cur && globalCfg) {
          this.seeds.sessionHealthByScope[scopeKey] = {
            ...cur,
            harness: globalCfg.harness,
            provider: globalCfg.provider,
            model: globalCfg.model,
            thinking: globalCfg.thinking,
            configScope: 'follow_global',
          };
        }
        return this.currentCursor();
      },
    );
  }
}
