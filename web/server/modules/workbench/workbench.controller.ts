import { BadRequestException, Body, ConflictException, Controller, ForbiddenException, Get, GoneException, Inject, Logger, NotFoundException, Optional, Param, Post, Put, Query, Req, Res, ServiceUnavailableException } from '@nestjs/common';
import type { Request, Response } from 'express';
import { NeedLogin } from '@lark-apaas/fullstack-nestjs-core';
import { normalizeSearchFilters } from '@shared/search';
import type {
  LocateResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ReportResponse,
  RoomReadRequest,
  RoomReadResponse,
  RoomRoleFilter,
  RoomScopeKind,
  SearchHit,
  SearchResult,
  SettingsResponse,
  StepsFetchResult,
  TidyResponse,
  TopicByNumberResponse,
  TopicLedgerResponse,
  StatsResponse,
  UsageDetailResponse,
  UsageReportResponse,
  HomeFilesResponse,
  UsageResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse,
  MainMemoryResponse,
  UpgradeResponse,
  QuotaResponse,
  SchedulesResponse,
  BrowserResponse,
  MemoryKeyResponse,
  PanelEventsPollResponse,
  PanelSnapshotResponse,
} from '@shared/api.interface';
import {
  CATALOG_PAGE_DEFAULT, CATALOG_PAGE_MOST, MEMORY_KEY_RE, PANEL_POLL_EVENTS, PANEL_POLL_WAIT_SECONDS, PANEL_SNAPSHOT_EVENTS, PLUGIN_ID_RE,
  ROOM_LIMIT_MAX, ROOM_ROLES, ROOM_SCOPES, TURNS_LIMIT_MAX,
  type TopicCatalogPage,
} from '@shared/api.interface';
import { catalogCursor } from './workbench.catalog';
import { contentDisposition, inlineMediaMime, parseByteRange, planPartSlices, type ByteRange, type PartSlice } from './workbench.download';
import { memory } from './workbench.guard';
import { WorkbenchImagesService } from './workbench.images.service';
import { imageTiming } from './workbench.images.read';
import { panelRouteOf, type PanelRoute, type PanelStreamMode } from './workbench.panels';
import { isPluginHeavyReadAction, isPluginReadAction } from './workbench.plugins';
import { WorkbenchQueryService } from './workbench.query.service';
import { PANEL_STREAM } from './workbench.tokens';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { acquireHold, pressureNow, waitSeconds } from './workbench.wake';
import { etagMatches, forgetBody, respond, timed } from './workbench.respond';
import { noteTab, servedBuild, stampBuild } from './workbench.webbuild';
import { WEB_BUILD_HEADER, staleRefusal } from '@shared/webBuild';
import { intParam, numParam, str } from './workbench.util';

/** 页面问回执最多挂多久（秒） */
const OUTBOX_WAIT_MAX = 8;
/** 插件工作台脏通知长轮询最多挂多久（秒） */
const PLUGIN_DIRTY_WAIT_MAX = 15;
/** v110：面板的 SSE 一条连接最长多久（毫秒），到点优雅断开、页面带 Last-Event-ID 重连；没事件时多久发一次保活注释 */
const PANEL_STREAM_MS = 5 * 60_000;
const PANEL_PING_MS = 15_000;
const BUNDLE_SHA_RE = /^[0-9a-f]{64}$/u;

/** 面板路由里的话题、插件、面板，和 after_seq（非负整数，不合法当 0） */
function panelRoute(topic: string, plugin: string, panel: string): PanelRoute {
  const route: PanelRoute | null = panelRouteOf(topic, plugin, panel);
  if (!route || !route.topic_key) throw new BadRequestException('话题、插件或面板不合法');
  return route;
}
const seqParam = (raw: unknown): number => intParam(raw, 0, Number.MAX_SAFE_INTEGER) ?? 0;
function turnParam(raw: unknown): string {
  if (raw === undefined || raw === '') return '';
  if (typeof raw !== 'string' || raw.length > 128 || raw.includes('\0')) throw new BadRequestException('turn 参数不合法');
  return raw;
}
/** 异步鉴权期间或流循环中客户端已断开连接（含 res.closed / res.destroyed 但 writableEnded 仍为 false 的情况） */
const connGone = (req: Request, res: Response): boolean => Boolean(req.destroyed || res.destroyed || res.closed || res.writableEnded);

/** 用户的妙搭 user_id 放环境变量 COVEY_OWNER_USER_ID；没配就谁都不放行 */
function mustBeOwner(req: Request): void {
  const owner: string = process.env.COVEY_OWNER_USER_ID ?? '';
  const uid: string = String(req.userContext?.userId ?? '');
  if (!owner || uid !== owner) throw new ForbiddenException('只有主人能用');
}

/** 查询参数是 1、true 算开 */
const flag = (v: unknown): boolean => v === '1' || v === 'true';

/*
 * 大响应（快照、轮次、大厅、统计、专项报告、用量明细、主目录文件）不 return 给 Nest：workbench.respond.ts 的 respond 序列化一次、
 * res.end 写出，平台日志拦截器拿到的是 undefined，不再把几 MB 的返回值整个 JSON.stringify 一遍（T1082）。
 * 响应头 Server-Timing 带 gate（库查询排队）、db（跑库）、app（整个处理）三段；内容不带“此刻”的几个给弱 ETag，没变回 304。
 */

@Controller('api')
@NeedLogin()
export class WorkbenchController {
  private readonly logger = new Logger(WorkbenchController.name);

  constructor(
    private readonly svc: WorkbenchQueryService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    @Optional() @Inject(PANEL_STREAM) private readonly panelStream?: PanelStreamMode,
  ) {}

  /** v110：插件面板的实时增量这台服务怎么给：自托管 SSE，妙搭长轮询（workbench.tokens.ts PANEL_STREAM） */
  private panelMode(): PanelStreamMode {
    return this.panelStream === 'sse' ? 'sse' : 'long_poll';
  }

  /** 当前登录的人：页面左下角头像用。没有名字就是 null，页面画中性图标。
   *  id（T992）：登录身份的编号，页面只拿它算哈希、给首屏本地快照的键分身份（cv/snapCache.ts）；旧服务端没有，页面就只认名字 */
  @Get('me')
  me(@Req() req: Request): { name: string | null; id?: string } {
    mustBeOwner(req);
    const name: string = String(req.userContext?.userName ?? '').trim();
    const id: string = String(req.userContext?.userId ?? '').trim();
    return { name: name || null, ...(id ? { id } : {}) };
  }

  /** v7：设置页的快照；Covey 还没推过就是 null */
  @Get('settings')
  settings(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<SettingsResponse | null>(req, res, () => this.svc.settings(), { etag: true });
  }

  /** v52：主目录的文件（AGENTS.md 全文和自己的约定、快照、操作记录、仓库 AGENTS.md 的预览）；Covey 还没推过就是 null。
   *  工作空间页打开时才取；设置快照的 home 块只有元数据 */
  @Get('home-files')
  homeFiles(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<HomeFilesResponse | null>(req, res, () => this.svc.homeFiles(), { etag: true });
  }

  /** v37：主记忆（全局和各工作区的原则、知识条目、候选）；Covey 还没推过就是 null。
   *  v43：带 ?key=memory:index（或 MEMORY_KEY_RE 认的别的 memory:* 键）取记忆中心那一键，没推过是 null；不认的键 400 */
  @Get('memory')
  memory(@Req() req: Request, @Res() res: Response, @Query('key') key?: string): Promise<void> {
    mustBeOwner(req);
    if (key === undefined || key === '') {
      return respond<MainMemoryResponse | null>(req, res, () => this.svc.memory(), { etag: true });
    }
    const k: string = String(key);
    if (!MEMORY_KEY_RE.test(k)) throw new BadRequestException('key 要是 memory:* 记忆键（memory:index、memory:global、memory:p:<专项 id>…）');
    return respond<MemoryKeyResponse | null>(req, res, () => this.svc.memoryKey(k), { etag: true });
  }

  /** v39：版本与更新（现网和最新的 release、更新内容、上次升级的结果）；Covey 没推过就是 null */
  @Get('upgrade')
  upgrade(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UpgradeResponse | null>(req, res, () => this.svc.upgrade(), { etag: true });
  }

  /** v42：账号与额度（每个来源的号、两个窗口的剩余和时刻）；Covey 没推过就是 null */
  @Get('quota')
  quota(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<QuotaResponse | null>(req, res, () => this.svc.quota(), { etag: true });
  }

  /** v48：周期任务（规则、交给谁、下一次、最近几次）；Covey 没推过就是 null */
  @Get('schedules')
  schedules(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<SchedulesResponse | null>(req, res, () => this.svc.schedules(), { etag: true });
  }

  /** v94：网页签（常驻浏览器的页面、驾驶权四态、直连实时通道的端口和一次性令牌、看进度的最新一帧）；Covey 没推过就是 null */
  @Get('browser')
  browser(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<BrowserResponse | null>(req, res, () => this.svc.browser(), { etag: true });
  }

  /** v80：插件中心全局紧凑索引（sync_state plugin:index），带弱 ETag/304 并经 respond 绕过日志拦截器 */
  @Get('plugins/index')
  pluginsIndex(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<PluginIndexResponse | null>(req, res, () => this.svc.pluginsIndex(), { etag: true });
  }

  /** 插件工作台脏通知长轮询（GET /api/plugins/dirty?wait=15&since=<rev>）：内存吃紧时自动降级短回 */
  @Get('plugins/dirty')
  pluginsDirty(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('wait') wait?: string,
    @Query('since') since?: string,
  ): Promise<PluginDirtyResponse> {
    mustBeOwner(req);
    res.setHeader('Cache-Control', 'no-store');
    let closed = false;
    res.once('close', () => { closed = true; });
    const sinceStr: string = typeof since === 'string' ? since.slice(0, 512) : '';
    return this.svc.pluginsDirty(sinceStr, waitSeconds(wait, PLUGIN_DIRTY_WAIT_MAX) * 1000, () => closed);
  }

  /**
   * v110：一个面板装配好的单包（Covey 推的 panel_bundles）。包在 JSON 里给：直接在浏览器打开这个地址只看到 JSON，不会把插件的 HTML
   * 当成本站的页面跑；再叠 CSP sandbox 和 nosniff。带 v（页面从 panel_refs 拿的 sha256）且对得上时按版本长缓存；
   * 对不上回 409 和当前的 sha256（页面重拉话题再来），没有回 404。
   */
  @Get('plugins/:pluginId/panels/:panelId/bundle')
  async panelBundle(
    @Req() req: Request,
    @Res() res: Response,
    @Param('pluginId') pluginId: string,
    @Param('panelId') panelId: string,
    @Query('v') v?: unknown,
  ): Promise<void> {
    mustBeOwner(req);
    if (!panelRouteOf('', pluginId, panelId)) throw new BadRequestException('插件或面板不合法');
    let want = '';
    if (v !== undefined && v !== '') {
      if (typeof v !== 'string' || !BUNDLE_SHA_RE.test(v)) throw new BadRequestException('v 要是 64 位十六进制 sha256');
      want = v;
    }
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Content-Security-Policy', "default-src 'none'; sandbox; frame-ancestors 'none'");
    const bundle = await this.svc.panelBundle(pluginId, panelId);
    if (!bundle) {
      res.setHeader('Cache-Control', 'no-store');
      throw new NotFoundException('这个面板还没有单包');
    }
    if (want && want !== bundle.sha256) {
      res.setHeader('Cache-Control', 'no-store');
      res.status(409).json({ message: '面板单包已经换了版本', sha256: bundle.sha256 });
      return;
    }
    const tag = `"${bundle.sha256}"`;
    res.setHeader('ETag', tag);
    res.setHeader('Cache-Control', want ? 'private, max-age=31536000, immutable' : 'private, no-cache');
    if (etagMatches(req.headers['if-none-match'], tag)) {
      res.status(304).end();
      return;
    }
    return respond(req, res, () => Promise.resolve(bundle));
  }

  /** v110：面板的快照：冷打开、切话题、重连补洞；默认回放最近 PANEL_SNAPSHOT_EVENTS 条，带 turn 时优先给这一轮的 */
  @Get('topics/:topicKey/panels/:pluginId/:panelId/snapshot')
  panelSnapshot(
    @Req() req: Request,
    @Res() res: Response,
    @Param('topicKey') topicKey: string,
    @Param('pluginId') pluginId: string,
    @Param('panelId') panelId: string,
    @Query('turn') turn?: string,
    @Query('limit') limit?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const route: PanelRoute = panelRoute(topicKey, pluginId, panelId);
    const theTurn: string = turnParam(turn);
    const cap: number = intParam(limit, 1, PANEL_POLL_EVENTS) ?? PANEL_SNAPSHOT_EVENTS;
    return respond<PanelSnapshotResponse>(req, res, () => this.svc.panelSnapshot(route, theTurn, cap, this.panelMode()), { etag: true });
  }

  /** v110：面板的长轮询（妙搭默认，自托管高压时的退路）：after_seq 之后有事件马上回，没有最多挂 wait 秒（不超过 15） */
  @Get('topics/:topicKey/panels/:pluginId/:panelId/events')
  panelEvents(
    @Req() req: Request,
    @Res() res: Response,
    @Param('topicKey') topicKey: string,
    @Param('pluginId') pluginId: string,
    @Param('panelId') panelId: string,
    @Query('after_seq') afterSeq?: string,
    @Query('turn') turn?: string,
    @Query('wait') wait?: string,
    @Query('limit') limit?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const route: PanelRoute = panelRoute(topicKey, pluginId, panelId);
    const theTurn: string = turnParam(turn);
    if (connGone(req, res)) return;
    res.setHeader('Cache-Control', 'no-store');
    const ac = new AbortController();
    res.once('close', () => {
      ac.abort();
    });
    if (connGone(req, res)) {
      ac.abort();
      return;
    }
    const cap: number = intParam(limit, 1, PANEL_POLL_EVENTS) ?? PANEL_POLL_EVENTS;
    const waitMs: number = waitSeconds(wait, PANEL_POLL_WAIT_SECONDS) * 1000;
    return respond<PanelEventsPollResponse>(req, res, async () => {
      const got: PanelEventsPollResponse | null = await this.svc.panelPoll(
        route, seqParam(afterSeq), theTurn, cap, waitMs, () => ac.signal.aborted || connGone(req, res), false, ac.signal,
      );
      if (!got) throw new NotFoundException('这个话题没有这个面板');
      return got;
    });
  }

  /**
   * v110：面板的实时增量（自托管）：text/event-stream，每条 `id: <seq>`、`event: panel_event`，断线带 Last-Event-ID 续上；没事件时
   * 每 15 秒一行保活注释，一条连接最长 5 分钟。妙搭（没有 SSE 能力）或挂不住（槽满、内存吃紧）回 409 {fallback: 'long_poll'}，
   * 连着时挂不住了发一条 fallback 事件再断开；after_seq 对不上（要重拉快照）发 reset 事件再断开。
   */
  @Get('topics/:topicKey/panels/:pluginId/:panelId/stream')
  async panelStreamEvents(
    @Req() req: Request,
    @Res() res: Response,
    @Param('topicKey') topicKey: string,
    @Param('pluginId') pluginId: string,
    @Param('panelId') panelId: string,
    @Query('after_seq') afterSeq?: string,
    @Query('turn') turn?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const route: PanelRoute = panelRoute(topicKey, pluginId, panelId);
    const theTurn: string = turnParam(turn);
    if (connGone(req, res)) return;
    const release: (() => void) | null = this.panelMode() === 'sse' ? acquireHold('panel_event') : null;
    if (!release) {
      res.status(409).setHeader('Cache-Control', 'no-store');
      res.setHeader('X-Content-Type-Options', 'nosniff');
      res.json({ fallback: 'long_poll' });
      return;
    }
    try {
      let cursor: number = Math.max(seqParam(afterSeq), seqParam(req.headers['last-event-id']));
      const ac = new AbortController();
      res.once('close', () => {
        ac.abort();
      });
      if (connGone(req, res)) {
        ac.abort();
        return;
      }
      res.status(200);
      res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
      res.setHeader('Cache-Control', 'no-cache, no-transform');
      res.setHeader('X-Accel-Buffering', 'no');
      res.flushHeaders();
      if (!ac.signal.aborted && !connGone(req, res)) res.write('retry: 3000\n\n');
      const end: number = Date.now() + PANEL_STREAM_MS;
      while (!ac.signal.aborted && !connGone(req, res) && Date.now() < end) {
        const left: number = Math.min(PANEL_PING_MS, end - Date.now());
        if (left <= 0) break;
        const got: PanelEventsPollResponse | null = await this.svc.panelPoll(
          route, cursor, theTurn, PANEL_POLL_EVENTS, left, () => ac.signal.aborted || connGone(req, res), true, ac.signal,
        );
        if (ac.signal.aborted || connGone(req, res)) break;
        if (!got) {
          res.write('event: gone\ndata: {}\n\n');
          break;
        }
        if (got.reset) {
          res.write(`event: reset\ndata: ${JSON.stringify({ last_seq: got.last_seq })}\n\n`);
          break;
        }
        for (const ev of got.events) {
          if (ac.signal.aborted || connGone(req, res)) break;
          res.write(`id: ${ev.seq}\nevent: panel_event\ndata: ${JSON.stringify(ev)}\n\n`);
          cursor = Math.max(cursor, ev.seq);
        }
        if (ac.signal.aborted || connGone(req, res)) break;
        if (!got.waited || pressureNow() !== 'ok') {
          res.write('event: fallback\ndata: {"fallback":"long_poll"}\n\n');
          break;
        }
        if (!got.events.length) res.write(': ping\n\n');
      }
    } catch (e) {
      this.logger.warn(`面板 SSE 流异常断开（${route.topic_key.slice(0, 16)} ${route.plugin_id}:${route.panel_id}）：${String((e as Error)?.message ?? e).slice(0, 200)}`);
    } finally {
      release();
      if (!res.writableEnded && !res.destroyed) res.end();
    }
  }

  /** v80：单插件 5 段式详情（sync_state plugin:item:<id>），经 PLUGIN_ID_RE 校验并带弱 ETag/304 */
  @Get('plugins/:id')
  pluginDetail(@Req() req: Request, @Res() res: Response, @Param('id') id: string): Promise<void> {
    mustBeOwner(req);
    if (!PLUGIN_ID_RE.test(id)) throw new BadRequestException('插件 id 不合法');
    return respond<PluginDetailResponse | null>(req, res, () => this.svc.pluginDetail(id), { etag: true });
  }

  /** v16：整理专项的建议；Covey 还没推过就是 null */
  @Get('tidy')
  tidy(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<TidyResponse | null>(req, res, () => this.svc.tidy(), { etag: true });
  }

  /** v98：编号总账：从 T1 到最新号每个号去了哪一行，只有个数；Covey 还没推过就是 null */
  @Get('ledger')
  ledger(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<TopicLedgerResponse>(req, res, () => this.svc.ledger(), { etag: true });
  }

  /** K1（T1082）：pinc=1（和 since 一起）专项也只回改过的；compact=1 专项不带 memory、library（K1b 给条数）；rev=<data_rev> 没变只回 unchanged；
   *  K7（二期）：khash、qhash 是上一份的 keys_hash、questions_hash，带 since 且对上了不发 keys、questions。都可不带 */
  @Get('snapshot')
  snapshot(
    @Req() req: Request,
    @Res() res: Response,
    @Query('since') since?: string,
    @Query('pinc') pinc?: string,
    @Query('compact') compact?: string,
    @Query('rev') rev?: string,
    @Query('khash') khash?: string,
    @Query('qhash') qhash?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const hash = (v: unknown): string | null => (typeof v === 'string' && /^[0-9a-f]{1,64}$/u.test(v) ? v : null);
    const opts = { pinc: flag(pinc), compact: flag(compact), rev: typeof rev === 'string' ? rev.slice(0, 64) : null, khash: hash(khash), qhash: hash(qhash) };
    // 这一版网页的构建时刻：页面每几秒取一次快照，拿它认出自己是不是发版前打开、没刷新的旧页面（shared/webBuild.ts）；
    // 页面也带来自己的构建时刻，记下还在用的旧构建标签页，Covey 从 /sync 的应答里知道（v92，workbench.webbuild.ts noteTab）
    stampBuild(res);
    noteTab(req.headers[WEB_BUILD_HEADER.toLowerCase()]);
    return respond(req, res, () => this.svc.snapshotFor(since ? String(since) : null, opts));
  }

  /** v115：按 T 号反查话题（依次命中近期 topics、全量 topic_catalog 与历史 topic_archive，供 /topics/num/:number 与老话题芯片按需跳转） */
  @Get('topics/by-number/:number')
  topicByNumber(
    @Req() req: Request,
    @Res() res: Response,
    @Param('number') numberRaw: string,
  ): Promise<void> {
    mustBeOwner(req);
    const raw: string = typeof numberRaw === 'string' ? numberRaw : '';
    if (!/^[1-9]\d{0,5}$/u.test(raw)) {
      throw new BadRequestException('话题号要是 1 到 999999 的整数');
    }
    return respond<TopicByNumberResponse>(req, res, () => this.svc.topicByNumber(Number(raw)));
  }

  /** K2（T1082）：不带 after 时 limit（1..200）取最近几轮、before（seq）往前翻，响应带 has_more */
  @Get('topics/:key/turns')
  turns(
    @Req() req: Request,
    @Res() res: Response,
    @Param('key') key: string,
    @Query('after') after?: string,
    @Query('since') since?: string,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const n: number = after === undefined || after === '' ? NaN : Number(after);
    // before 越界（seq 是 integer）当没带，不让库报错成 500
    const page = { limit: intParam(limit, 1, TURNS_LIMIT_MAX), before: intParam(before, 0, 2147483647) };
    return respond(req, res, () => this.svc.turns(key, Number.isFinite(n) ? n : null, since ? String(since) : null, page));
  }

  /** 单轮执行步骤与进展说明按需直查（大厅已完成轮次折叠后展开时按主键读库） */
  @Get('turns/:key/steps')
  turnSteps(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    if (!key || key.length > 160) throw new BadRequestException('turn key 不合法');
    return respond<StepsFetchResult>(req, res, () => this.svc.turnSteps(key), { etag: true });
  }

  /** 分房时间线查询（数据约定 v83）：scope=butler|lead|activity，兼容未传 scope 的旧客户端（# compat(v83)） */
  @Get('room')
  room(
    @Req() req: Request,
    @Res() res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
    @Query('project') project?: string,
    @Query('scope') scope?: string,
    @Query('role') role?: string,
    @Query('unread_only') unreadOnly?: string,
  ): Promise<void> {
    mustBeOwner(req);
    // before 是秒，限在 0 到 1e11（公元 5000 年）之间，越界当没带
    const b: number | null = numParam(before);
    const page = { limit: intParam(limit, 1, ROOM_LIMIT_MAX), before: b !== null && b >= 0 && b < 1e11 ? b : null };
    if (project !== undefined && (typeof project !== 'string' || !project || project.length > 128)) throw new BadRequestException('project 不对');
    let parsedScope: RoomScopeKind | undefined;
    if (scope !== undefined && scope !== '') {
      if (typeof scope !== 'string' || !(ROOM_SCOPES as readonly string[]).includes(scope)) {
        throw new BadRequestException('scope 只能是 butler、lead 或 activity');
      }
      parsedScope = scope as RoomScopeKind;
    }
    if (parsedScope === 'lead' && !project) throw new BadRequestException('scope=lead 必须传 project');
    let parsedRole: RoomRoleFilter | undefined;
    if (role !== undefined && role !== '') {
      if (typeof role !== 'string' || !(ROOM_ROLES as readonly string[]).includes(role)) {
        throw new BadRequestException('role 只能是 all、butler、lead 或 topic');
      }
      parsedRole = role as RoomRoleFilter;
    }
    const opts = {
      ...(parsedScope ? { scope: parsedScope } : {}),
      ...(parsedRole ? { role: parsedRole } : {}),
      ...(flag(unreadOnly) ? { unreadOnly: true } : {}),
    };
    return respond(req, res, () => this.svc.room(after ? String(after) : null, page, project ?? null, opts), {
      etag: true,
      etagIgnore: ['cursor'],
    });
  }

  /** v83：跨端分房已读水位单调防回退写入（支持单条与最多 20 项批量） */
  @Put('room/read')
  roomRead(@Req() req: Request, @Body() body: RoomReadRequest): Promise<RoomReadResponse> {
    mustBeOwner(req);
    return this.svc.markRoomRead(body);
  }

  @Get('stats')
  stats(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<StatsResponse>(req, res, () => this.svc.stats(), { etag: true });
  }

  /** v26：用量页的按天用量；Covey 还没推过是 null */
  @Get('usage')
  usage(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageResponse | null>(req, res, () => this.svc.usage(), { etag: true });
  }

  /** v51：用量页的用量明细（每天按话题、按模型拆开，网页自己按选的日子加）；Covey 还没推过是 null */
  @Get('usage/detail')
  usageDetail(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageDetailResponse | null>(req, res, () => this.svc.usageDetail(), { etag: true });
  }

  /** v99：用量战报，六期的脱敏快照和成稿（网页工坊切周期、出图都读它）；Covey 还没推过是 null */
  @Get('usage/report')
  usageReport(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageReportResponse | null>(req, res, () => this.svc.usageReport(), { etag: true });
  }

  @Get('projects/:key/report')
  report(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    return respond<ReportResponse>(req, res, () => this.svc.report(key), { etag: true });
  }

  /**
   * v103：话题索引（全部话题）的一页：最后活动新的在前，limit 1..CATALOG_PAGE_MOST，before 是上一页的 next，project 只列这个专项的；
   * older=1 只列不在近期话题里的更早行（第一页的 total 是更早数），number=N 按号直查（不分页）。两个都是可选的，不带照旧
   */
  @Get('catalog')
  catalog(
    @Req() req: Request,
    @Res() res: Response,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
    @Query('project') project?: string,
    @Query('older') older?: string,
    @Query('number') number?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const cursor = before === undefined || before === '' ? null : catalogCursor(String(before));
    if (before !== undefined && before !== '' && !cursor) throw new BadRequestException('before 要是上一页给的 next');
    if (project !== undefined && (typeof project !== 'string' || project.length > 128)) throw new BadRequestException('project 不对');
    // 这两个只认原样的写法：重复给（数组）、older[]=1、0x0C、1e1、前面带空格、补零都不算，免得和页面以为的不一样
    if (older !== undefined && !(typeof older === 'string' && /^[01]?$/u.test(older))) throw new BadRequestException('older 只能是 1 或 0');
    const numberText: string = typeof number === 'string' ? number : '';
    // 话题号最多 6 位，同 shared/search.ts 的拆词
    if (number !== undefined && number !== '' && !/^[1-9]\d{0,5}$/u.test(numberText)) throw new BadRequestException('number 要是话题号（1 到 999999 的整数）');
    const exact: number | null = numberText === '' ? null : Number(numberText);
    const page = {
      limit: intParam(limit, 1, CATALOG_PAGE_MOST) ?? CATALOG_PAGE_DEFAULT,
      before: exact === null ? cursor : null,
      project: project || null,
      older: older === '1',
      number: exact,
    };
    return respond<TopicCatalogPage>(req, res, () => this.svc.catalog(page));
  }

  /** v68+：带 v=2 是按会话聚合的统一全库搜索（支持 scope/layer/status/time/after/desk 筛选与 offset/limit 翻页）；不带的旧页面照旧拿平铺的 SearchHit[] */
  @Get('search')
  search(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('q') q?: string,
    @Query('limit') limit?: string,
    @Query('v') v?: string,
    @Query('scope') scope?: string,
    @Query('layer') layer?: string,
    @Query('status') status?: string,
    @Query('time') time?: string,
    @Query('after') after?: string,
    @Query('desk') desk?: string,
    @Query('offset') offset?: string,
  ): Promise<SearchHit[] | SearchResult> {
    mustBeOwner(req);
    const text: string = String(q ?? '');
    if (v !== '2') return timed(res, () => this.svc.searchLegacy(text, Number(limit) || 30));
    let closed = false;
    res.once('close', () => { closed = true; });
    const limNum: number | undefined = limit !== undefined && /^\d+$/u.test(limit.trim())
      ? Math.min(Math.max(Number(limit.trim()), 1), 100)
      : undefined;
    const offNum: number | undefined = offset !== undefined && /^\d+$/u.test(offset.trim())
      ? Math.min(Number(offset.trim()), 2000)
      : undefined;
    const filters = normalizeSearchFilters({ scope, layer, status, time, after, desk });
    return timed(res, () =>
      this.svc.search(text, () => closed, {
        ...filters,
        limit: limNum,
        offset: offNum,
      }),
    );
  }

  /** v31：记忆的“查看原文”：那道题或那条消息在哪个话题的哪一轮 */
  @Get('locate')
  locate(@Req() req: Request, @Query('message_id') messageId?: string, @Query('question') question?: string): Promise<LocateResponse> {
    mustBeOwner(req);
    const mid: string = String(messageId ?? '').slice(0, 160);
    const q: string = String(question ?? '').slice(0, 160);
    if (!mid && !q) throw new NotFoundException('要 message_id 或 question');
    return this.svc.locate(mid, q);
  }

  /** 专项页（记忆、文件与简报详情全量）：自己写出并附弱 ETag，平台日志拦截器不再整个序列化 */
  @Get('projects/:key')
  project(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    return respond<ProjectDetailResponse>(req, res, () => this.svc.project(key), { etag: true });
  }

  /** v19：一轮的图片。只有用户；浏览器只在本机缓存（private），id 是内容哈希所以不变（immutable）。
   *  过期了 410，网页上没有 404，文件存储这会儿取不到 503（页面照这三种分别写“已过期”“没加载出来”并稍后再取）；出错的回答不缓存 */
  @Get('images/:id')
  async image(
    @Req() req: Request,
    @Res() res: Response,
    @Param('id') id: string,
    @Query('v') v?: string,
    @Query('wait') wait?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const t0: bigint = process.hrtime.bigint();
    res.setHeader('Cache-Control', 'no-store');
    const want: 'thumb' | 'full' = v === 'full' ? 'full' : 'thumb';
    const waitMs: number = want === 'full' ? waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000 : 0;
    let closed = false;
    if (waitMs > 0) res.once('close', () => { closed = true; });
    const found = waitMs > 0
      ? await this.images.getWait(id, want, waitMs, () => closed)
      : await this.images.get(id, want);
    if (found === 'expired') throw new GoneException('图片已过期');
    if (!found) throw new NotFoundException('网页上没有这张图');
    res.setHeader('Content-Type', found.mime);
    res.setHeader('Content-Length', String(found.data.length));
    res.setHeader('X-Image-Variant', found.variant);
    res.setHeader('Server-Timing', imageTiming(t0, found.source));
    // 请求 full 但原图尚未异步补传完、回退返回 thumb 时绝不下发 immutable 强缓存，避免浏览器锁死在缩略图
    const isFullFallback: boolean = want === 'full' && found.variant === 'thumb';
    res.setHeader('Cache-Control', isFullFallback ? 'no-store' : 'private, max-age=604800, immutable');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Content-Security-Policy', "default-src 'none'; sandbox");
    res.setHeader('Content-Disposition', 'inline');
    res.end(found.data);
  }

  /** v20：输入框附件，先开一个上传 */
  @Post('uploads')
  uploadStart(@Req() req: Request, @Body() body: UploadStartRequest): Promise<UploadStartResponse> {
    mustBeOwner(req);
    return this.uploads.start(body);
  }

  /** v20：传第 n 段（原始字节 ≤ 512 KiB，base64） */
  @Post('uploads/:id/parts')
  uploadPart(@Req() req: Request, @Param('id') id: string, @Body() body: UploadPartRequest): Promise<{ ok: true }> {
    mustBeOwner(req);
    // 一段 base64 最多几 MB：交给服务后从 req 上拿掉，平台日志拦截器不再整个序列化（T1082）
    forgetBody(req);
    return this.uploads.part(id, body);
  }

  /** v20：段齐了，收尾 */
  @Post('uploads/:id/done')
  uploadDone(@Req() req: Request, @Param('id') id: string): Promise<UploadDoneResponse> {
    mustBeOwner(req);
    return this.uploads.done(id);
  }

  /** v87：下载聊天插件推送的普通文件（强制 attachment + nosniff + sandbox 防 XSS，逐片写出避免峰值翻倍）。
   *  v93：带 inline=1、类型是能在页面里播放的语音视频（INLINE_MEDIA_MIMES）且不超过 INLINE_MEDIA_MAX_BYTES 的按内联给，
   *  支持单段 Range（206，不可满足的 416）；别的情况完全照旧：attachment、octet-stream、不认 Range */
  @Get('uploads/:id/download')
  async uploadDownload(
    @Req() req: Request,
    @Res() res: Response,
    @Param('id') id: string,
    @Query('inline') inline?: string,
  ): Promise<void> {
    mustBeOwner(req);
    res.setHeader('Cache-Control', 'no-store');
    const meta = await this.uploads.openDownload(id);
    const mime: string | null = inline === '1' ? inlineMediaMime(meta.mime, meta.size) : null;
    const range: ByteRange | 'full' | 'unsatisfiable' = mime ? parseByteRange(req.headers.range, meta.size) : 'full';
    if (range === 'unsatisfiable') {
      res.status(416);
      res.setHeader('Content-Range', `bytes */${meta.size}`);
      res.setHeader('Accept-Ranges', 'bytes');
      res.end();
      return;
    }
    // 响应头等第一段读出来再写：取不到时 Nest 还能回一个正常的错误，不会写出半个文件
    const writeHead = (status: number, length: number): void => {
      res.status(status);
      res.setHeader('Content-Type', mime ?? 'application/octet-stream');
      res.setHeader('Content-Length', String(length));
      res.setHeader('Content-Disposition', contentDisposition(mime ? 'inline' : 'attachment', meta.name));
      if (mime) res.setHeader('Accept-Ranges', 'bytes');
      res.setHeader('Cache-Control', 'private, max-age=3600, no-transform');
      res.setHeader('X-Content-Type-Options', 'nosniff');
      res.setHeader('Content-Security-Policy', "default-src 'none'; sandbox");
    };
    if (range === 'full') {
      const first: Buffer = meta.parts > 0 ? await this.uploads.readPartBuffer(id, 0) : Buffer.alloc(0);
      writeHead(200, meta.size);
      if (first.length) res.write(first);
      for (let n = 1; n < meta.parts; n += 1) res.write(await this.uploads.readPartBuffer(id, n));
      res.end();
      return;
    }
    // Range：只读和这段重叠的那几段，逐段读出、切片后写出，不把整个文件读进内存
    const slices: PartSlice[] = planPartSlices(await this.uploads.partSizes(id), meta.size, range);
    const sliceOf = async (s: PartSlice): Promise<Buffer> => {
      const buf: Buffer = await this.uploads.readPartBuffer(id, s.n);
      if (buf.length === s.bytes) return buf.subarray(s.from, s.to);
      // 存下的这段和库里记的长度对不上：不切出错位的字节。头已写出时只能断开连接，错误由 Nest 记日志
      if (res.headersSent) res.destroy();
      throw new Error(`附件第 ${s.n} 段读出 ${buf.length} 字节，和记下的 ${s.bytes} 字节对不上`);
    };
    const head: Buffer = await sliceOf(slices[0]);
    writeHead(206, range.end - range.start + 1);
    res.setHeader('Content-Range', `bytes ${range.start}-${range.end}/${meta.size}`);
    res.write(head);
    for (const s of slices.slice(1)) res.write(await sliceOf(s));
    res.end();
  }

  /** K5（T1082）：Covey 回执随带了条目时，响应带 patched；v70 steps_fetch 随带最大 2 MiB 步骤 data，走 respond() 流式写出避免平台日志拦截器二次序列化 */
  @Get('outbox/:opId')
  outboxStatus(@Req() req: Request, @Res() res: Response, @Param('opId') opId: string, @Query('wait') wait?: string): Promise<void> {
    mustBeOwner(req);
    // wait（秒，可选，≤8）：还没有回执就挂着等；页面断开了就不再等
    let closed = false;
    res.once('close', () => { closed = true; });
    return respond<OutboxStatus>(req, res, () => this.svc.outboxStatus(opId, waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000, () => closed));
  }

  @Post('outbox')
  outbox(
    @Req() req: Request,
    @Res() res: Response,
    @Body() body: OutboxRequest,
    @Query('wait') wait?: string,
  ): Promise<void> {
    // plugin_op 可能携带明文密钥或 PIN 码，im_assist 带着聊天原文：先剥离 req.body 防止平台日志拦截器落盘
    if (body?.kind === 'plugin_op' || body?.kind === 'im_assist') forgetBody(req);
    mustBeOwner(req);
    stampBuild(res);
    const action: string = body?.kind === 'plugin_op'
      ? str((body.payload as Record<string, unknown> | undefined)?.action).trim()
      : '';
    if (body?.kind === 'plugin_op' && memory.pressure() === 'critical') {
      if (isPluginHeavyReadAction(action)) {
        res.setHeader('Retry-After', '5');
        throw new ServiceUnavailableException('服务端内存紧张，稍后再试');
      }
    }
    // 没刷新的旧页面发来的话不收：它按旧的规则算交给谁，修过的串台会再出现
    const stale: string = body?.kind === 'say' ? staleRefusal(req.headers[WEB_BUILD_HEADER.toLowerCase()], servedBuild()) : '';
    if (stale) throw new ConflictException(stale);
    // 只读 plugin_op 和 v105 的搜更早的对话可以带 wait：建单后原地等回执，一跳直返
    const waitMs: number = (body?.kind === 'plugin_op' && isPluginReadAction(action)) || body?.kind === 'history_search'
      ? waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000
      : 0;
    let closed = false;
    if (waitMs > 0) res.once('close', () => { closed = true; });
    return respond<OutboxResponse>(
      req,
      res,
      () => (waitMs > 0 ? this.svc.addOutboxAndWait(body, waitMs, () => closed) : this.svc.addOutbox(body)),
      { status: 201 },
    );
  }
}
