/** 设置类条目的读（sync_state 里 Covey 推来的一行一个）：用量、主目录文件、设置、记忆、版本与更新、额度、周期任务、整理专项的建议 */
import { sql } from 'drizzle-orm';
import type {
  HomeFiles,
  HomeFilesResponse,
  MainMemoryData,
  MainMemoryResponse,
  MemoryKeyResponse,
  PluginDetailData,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexData,
  PluginIndexResponse,
  QuotaData,
  QuotaResponse,
  SchedulesData,
  SchedulesResponse,
  SettingsResponse,
  TidyResponse,
  UpgradeData,
  UpgradeResponse,
  UsageDetailResponse,
  UsageResponse,
} from '@shared/api.interface';
import { usageDetailFromSnapshot, usageFromSnapshot } from '@shared/usage';
import type { Executes } from './workbench.guard';
import { quotaOf } from './workbench.quota';
import { schedulesOf } from './workbench.schedules';
import { upgradeOf } from './workbench.upgrade';
import { asRows, obj, str } from './workbench.util';
import { canHold, pressureNow, waitFor } from './workbench.wake';

/** 跨实例场景下 /api/plugins/dirty 长轮询的数据库兜底检查间隔（同实例由 wake('plugin_dirty') 毫秒唤醒） */
const PLUGIN_DIRTY_STEP_MS = 500;

export interface PluginDirtySnapshot {
  rev: string;
  index_rev: string;
  dirty_revs: Record<string, number>;
  at: string;
}

/** 从 plugin:index 快照提取全部工作台入口的 dirty_rev 映射与稳定签名 */
export function extractPluginDirty(idx: PluginIndexResponse | null): PluginDirtySnapshot {
  const dirtyRevs: Record<string, number> = {};
  const items = Array.isArray(idx?.data?.items) ? idx.data.items : [];
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const pid = str((item as { id?: unknown }).id);
    if (!pid) continue;
    const entries = (item as { workbench?: unknown }).workbench;
    if (!Array.isArray(entries)) continue;
    for (const entry of entries) {
      if (!entry || typeof entry !== 'object') continue;
      const rec = entry as { entry_id?: unknown; id?: unknown; dirty_rev?: unknown };
      const eid = str(rec.entry_id ?? rec.id);
      const rawRev = rec.dirty_rev;
      if (eid && typeof rawRev === 'number' && Number.isFinite(rawRev) && rawRev > 0) {
        dirtyRevs[`${pid}/${eid}`] = Math.floor(rawRev);
      }
    }
  }
  const indexRev = idx?.rev ?? '';
  const keys = Object.keys(dirtyRevs).sort();
  const dirtySig = keys.map((k) => `${k}=${dirtyRevs[k]}`).join(';');
  const rev = dirtySig ? `d:${dirtySig}` : indexRev ? `i:${indexRev}` : '';
  return { rev, index_rev: indexRev, dirty_revs: dirtyRevs, at: idx?.at ?? '' };
}

/** 设置类条目的读：门面类（workbench.query.service.ts）转过来 */
export class SettingsReads {
  private readonly db: Executes;

  constructor(db: Executes) {
    this.db = db;
  }

  /** v15：本周用量快照（sync_state name='usage'）的 data；没有是 null */
  private usageSnapshot(): Promise<Record<string, unknown> | null> {
    return this.snapshotData('usage');
  }

  /** v26：用量页：Covey 推的按天用量；没收到过、或 Covey 还不推按天的是 null */
  async usage(): Promise<UsageResponse | null> {
    const u: Record<string, unknown> | null = await this.usageSnapshot();
    return u ? usageFromSnapshot(u) : null;
  }

  /** v51：用量页的用量明细（每天按话题、按模型拆开）；Covey 还没推过是 null */
  async usageDetail(): Promise<UsageDetailResponse | null> {
    const u: Record<string, unknown> | null = await this.snapshotData('usage_detail');
    return u ? usageDetailFromSnapshot(u) : null;
  }

  /** v52：主目录的文件（设置条目 key home_files：AGENTS.md 全文、快照、仓库预览）；Covey 没推过是 null */
  async homeFiles(): Promise<HomeFilesResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'home_files'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as HomeFiles, at: str(o.at) };
  }

  /** v7：设置快照；没收到过是 null */
  async settings(): Promise<SettingsResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = 'settings'`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data) return null;
    return { rev: str(o.rev), data: o.data as SettingsResponse['data'], at: str(o.at) };
  }

  /** v37：主记忆（设置条目 key memory）；Covey 还没推过是 null */
  async memory(): Promise<MainMemoryResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'memory'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data) return null;
    return { rev: str(o.rev), data: o.data as MainMemoryData, at: str(o.at) };
  }

  /** v43：记忆中心的一键（memory:index、memory:global…，键已由调用方按 MEMORY_KEY_RE 核过）；Covey 没推过、或 data 不是对象是 null */
  async memoryKey(name: string): Promise<MemoryKeyResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data, at: str(o.at) };
  }

  /** v39：版本与更新（设置条目 key upgrade）；Covey 没推过、或形状不对是 null */
  async upgrade(): Promise<UpgradeResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'upgrade'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: UpgradeData | undefined = upgradeOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v42：账号与额度（设置条目 key quota）；Covey 没推过、或形状不对是 null */
  async quota(): Promise<QuotaResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'quota'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: QuotaData | undefined = quotaOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v48：周期任务（设置条目 key schedules）；Covey 没推过、或形状不对是 null */
  async schedules(): Promise<SchedulesResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'schedules'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const data: SchedulesData | undefined = schedulesOf(o.data);
    return data ? { rev: str(o.rev), data, at: str(o.at) } : null;
  }

  /** v80：插件中心全局紧凑索引（sync_state name='plugin:index'）；未推过或形状不对返回 null */
  async pluginsIndex(): Promise<PluginIndexResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${'plugin:index'}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as PluginIndexData, at: str(o.at) };
  }

  /** 长轮询插件工作台脏版本（复用 wake('plugin_dirty')，内存吃紧或挂起满额自动降级短回） */
  async pluginsDirty(
    since = '',
    waitMs = 0,
    aborted: () => boolean = () => false,
  ): Promise<PluginDirtyResponse> {
    let latest = extractPluginDirty(await this.pluginsIndex());
    if (!since || latest.rev !== since) {
      return {
        ...latest,
        changed: Boolean(since && latest.rev !== since),
        waited: false,
        degraded: pressureNow() !== 'ok',
      };
    }
    if (waitMs <= 0 || !canHold('plugin_dirty')) {
      return {
        ...latest,
        changed: false,
        waited: false,
        degraded: waitMs > 0 ? !canHold('plugin_dirty') : pressureNow() !== 'ok',
      };
    }
    return waitFor<PluginDirtyResponse>(
      'plugin_dirty',
      waitMs,
      PLUGIN_DIRTY_STEP_MS,
      async () => {
        latest = extractPluginDirty(await this.pluginsIndex());
        if (latest.rev !== since) {
          return { ...latest, changed: true, waited: true, degraded: false };
        }
        return null;
      },
      () => ({ ...latest, changed: false, waited: true, degraded: pressureNow() !== 'ok' }),
      aborted,
    );
  }

  /** v80：单插件 5 段式详情（sync_state name='plugin:item:<id>'，id 已由调用方经 PLUGIN_ID_RE 校验） */
  async pluginDetail(id: string): Promise<PluginDetailResponse | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${`plugin:item:${id}`}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    if (!o.data || typeof o.data !== 'object' || Array.isArray(o.data)) return null;
    return { rev: str(o.rev), data: o.data as PluginDetailData, at: str(o.at) };
  }

  /** v16：整理专项的建议；没收到过是 null */
  async tidy(): Promise<TidyResponse> {
    const d: Record<string, unknown> | null = await this.snapshotData('tidy');
    return d && Array.isArray(d.proposals) ? (d as unknown as TidyResponse) : null;
  }

  private async snapshotData(name: string): Promise<Record<string, unknown> | null> {
    const res = await this.db.execute(sql`select value from sync_state where name = ${name}`);
    const v = asRows<{ value: unknown }>(res)[0]?.value;
    const o: Record<string, unknown> = obj(typeof v === 'string' ? JSON.parse(v) : v);
    const d: Record<string, unknown> = obj(o.data);
    return Object.keys(d).length ? d : null;
  }
}
