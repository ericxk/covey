// 「记忆」的「路径与设备」一段（T985：设置页的「常用路径」「设备」两页并进来）的纯函数：两段怎么认、旧地址跳到哪（带着原来的参数）、
// 主目录一行、常用设备收不收成一行、常用路径每行的标签，以及记忆页搜索和 ⌘K 搜索里的常用路径命中。
// 「记忆」整体在设置页左侧目录里（配置下面），地址收在 /settings/memory 下；以前的 /memory、/memory/<页签> 和设置页的旧页签都跳过来。
// 不碰 DOM、只引类型：测试直接导入（scripts/paths-devices.test.mjs）。数据还是设置条目里的 repos、nodes，一个字段都没加。
import type { SettingsData, SettingsDeviceRow, SettingsNodesPage, SettingsRepoItem, SettingsReposPage, SettingsTab } from '@shared/api.interface';

/** 「记忆」的地址：设置页的一类（/settings/memory），路径与设备是它下面一段（/settings/memory/paths） */
export const MEMORY_TO = '/settings/memory';
export const PATHS_TO = '/settings/memory/paths';
/** 记忆的两段：规矩与资料（默认）、路径与设备 */
export type Seg = 'memory' | 'paths';
export const SEGS: { key: Seg; label: string; to: string }[] = [
  { key: 'memory', label: '规矩与资料', to: MEMORY_TO },
  { key: 'paths', label: '路径与设备', to: PATHS_TO },
];
export const DEVICES_AT = 'devices';
/** 记忆下面一级地址里认作「路径与设备」的：paths，和直接写旧页签名的 repos、devices、nodes */
const PATH_TABS: Set<string> = new Set(['paths', 'repos', 'devices', 'nodes']);
export const segOf = (tab: string | undefined): Seg => (tab && PATH_TABS.has(tab) ? 'paths' : 'memory');

/** 设置页搬走的两个页签（「常用路径」repos、「设备」nodes），设置页不再画 */
export const MOVED_TABS: Set<string> = new Set(['repos', 'nodes']);
export const settingsTabsLeft = (tabs: SettingsTab[]): SettingsTab[] => tabs.filter((t: SettingsTab) => !MOVED_TABS.has(t.key));

/** 设置页的旧地址该跳到哪：/settings/repos（仓库模式下的 /settings/workspace 也是）去「路径与设备」，/settings/nodes、/settings/devices
 *  去它的「常用设备」；别的返回 null（不跳）。reposMode：Covey 推了 repos（旧 Covey 的「工作区」页照旧留在设置里） */
export function movedTo(tab: string | undefined, reposMode: boolean): string | null {
  if (tab === 'repos' || (tab === 'workspace' && reposMode)) return PATHS_TO;
  if (tab === 'nodes' || tab === 'devices') return `${PATHS_TO}?at=${DEVICES_AT}`;
  return null;
}

/** 以前的记忆页 /memory、/memory/<页签> 该跳到哪：路径与设备的几个（paths、repos、devices、nodes）去 /settings/memory/paths（设备的两个
 *  再滚到常用设备），别的页签（review、log 这些）原样接在 /settings/memory 后面，没有页签就是 /settings/memory */
export function memoryMoved(tab: string | undefined): string {
  if (tab === 'devices' || tab === 'nodes') return `${PATHS_TO}?at=${DEVICES_AT}`;
  if (segOf(tab) === 'paths') return PATHS_TO;
  return tab ? `${MEMORY_TO}/${encodeURIComponent(tab)}` : MEMORY_TO;
}

/** 跳转不丢参数：目标自带的参数（如 at=devices）在前，原地址的参数全都带上（同名的以原地址为准）。search 是 location.search */
export function withSearch(target: string, search: string): { pathname: string; search: string } {
  const i: number = target.indexOf('?');
  const pathname: string = i < 0 ? target : target.slice(0, i);
  const q = new URLSearchParams(i < 0 ? '' : target.slice(i + 1));
  new URLSearchParams(search).forEach((v: string, k: string) => q.set(k, v));
  const out: string = q.toString();
  return { pathname, search: out ? `?${out}` : '' };
}

/** 有没有「路径与设备」可看：Covey 推了常用路径或设备（含出错的条目：错误画在段里） */
export const hasPaths = (data: Pick<SettingsData, 'repos' | 'nodes'> | null | undefined): boolean =>
  !!data && ((data.repos !== undefined && data.repos !== null) || (data.nodes !== undefined && data.nodes !== null));

/** 链接里指到的那一条：?path=<名字> 是常用路径，?device=<别名> 是设备，?at=devices 滚到常用设备 */
export interface PathsLink { path: string; device: string; at: string }
export function parsePathsLink(query: { get: (k: string) => string | null }): PathsLink {
  const cut = (v: string | null, n: number): string => (v ?? '').trim().slice(0, n);
  return { path: cut(query.get('path'), 64), device: cut(query.get('device'), 24), at: cut(query.get('at'), 16) };
}
export const pathHref = (name: string): string => `${PATHS_TO}?path=${encodeURIComponent(name)}`;
export const deviceHref = (alias: string): string => `${PATHS_TO}?device=${encodeURIComponent(alias)}`;

/** …/tail；空的不写 */
export function tailText(tail: string | undefined): string {
  const t: string = (tail ?? '').trim().replace(/^(?:…|\.\.\.)?\/*/u, '');
  return t ? `…/${t}` : '';
}
/** 段顶那一行：主目录 …/xx（没推主目录是空串） */
export const homeLine = (p: Pick<SettingsReposPage, 'home'> | null | undefined): string => tailText(p?.home?.tail);

/* ---------- 常用设备 ---------- */
/** 远端的机器（不是 Covey 自己这台） */
export const remoteRows = (p: Pick<SettingsNodesPage, 'rows'> | null | undefined): SettingsDeviceRow[] => (p?.rows ?? []).filter((r: SettingsDeviceRow) => !r.local);
/** 正在加（体检中、没加上）或正在装监控的 */
export const pendingJoins = (p: Pick<SettingsNodesPage, 'adding' | 'joins'> | null | undefined): number =>
  [...(p?.adding ?? []), ...(p?.joins ?? [])].filter((j) => j.state !== 'done').length;
/** 常用设备收成一行「＋ 添加远端设备」：没开多设备（没推设备页）、或一台远端机器都没有、也没有在加的；devices.json 读不出来时不收（要看到错） */
export function devicesFolded(p: SettingsNodesPage | null | undefined): boolean {
  if (!p) return true;
  if (p.error) return false;
  if (Array.isArray(p.rows)) return !remoteRows(p).length && !pendingJoins(p);
  return !(p.items ?? []).some((n) => !n.local) && !pendingJoins(p);
}
/** 收起那一行点开后能不能真加：开着多设备（v46 can_add_device），或旧 Covey 的节点页能加节点 */
export const canAddDevice = (p: SettingsNodesPage | null | undefined): boolean => !!p && (Array.isArray(p.rows) ? !!p.can_add_device : p.can_add !== false);
/** 加不了时那一行说明 */
export const NO_DEVICES = '多设备没开：服务清单里加 COVEY_DEVICES=1 后重新注册，再回来添加。';

/* ---------- 常用路径 ---------- */
export type RepoKind = NonNullable<SettingsRepoItem['kind']>;
export const kindOf = (it: Pick<SettingsRepoItem, 'kind'>): RepoKind => (it.kind === 'dir' ? 'dir' : 'git');
export const KIND_WORD: Record<RepoKind, string> = { git: '仓库', dir: '目录' };
/** 状态的叫法：可用、只读、已冻结 */
export const STATUS_WORD: Record<SettingsRepoItem['status'], string> = { active: '可用', readonly: '只读', frozen: '已冻结' };
/** 所在设备的叫法：本机，或设备名单里的名字（名单里没有就写别名） */
export function placeWord(it: Pick<SettingsRepoItem, 'device'>, devices: SettingsReposPage['devices']): string {
  const dv: string = it.device ?? '';
  if (!dv) return '本机';
  return (devices ?? []).find((d) => d.alias === dv)?.title || dv;
}
/** 要不要每行都写在哪台：有设备（能加路径的设备，或有路径在设备上）才写，全在本机就不写“本机” */
export const showPlace = (p: Pick<SettingsReposPage, 'items' | 'devices'>): boolean => !!(p.devices ?? []).length || p.items.some((it) => !!it.device);
/** 一行的标签：在哪（要写时）、类型、状态 */
export function rowTags(it: SettingsRepoItem, p: Pick<SettingsReposPage, 'items' | 'devices'>): { text: string; tone: 'running' | 'queued' | 'result' | 'stopped' }[] {
  const out: { text: string; tone: 'running' | 'queued' | 'result' | 'stopped' }[] = [];
  if (showPlace(p)) out.push({ text: placeWord(it, p.devices), tone: 'running' });
  out.push({ text: KIND_WORD[kindOf(it)], tone: 'queued' });
  out.push({ text: STATUS_WORD[it.status] ?? it.status, tone: it.status === 'active' ? 'result' : it.status === 'frozen' ? 'stopped' : 'queued' });
  return out;
}

/* ---------- 搜索：记忆页的搜索框和 ⌘K 一起搜常用路径 ---------- */
export interface PathHit {
  name: string;
  /** 灰字：在哪 · 类型 · 用途或路径尾巴 */
  line: string;
}
/** 名字、用途、路径尾巴、所在设备里有这个词的常用路径；名字开头一样的在前，最多 n 条 */
export function searchPaths(p: Pick<SettingsReposPage, 'items' | 'devices'> | null | undefined, query: string, n = 8): PathHit[] {
  const q: string = query.trim().toLowerCase();
  if (!q || !p) return [];
  const scored: [number, SettingsRepoItem][] = [];
  for (const it of p.items ?? []) {
    const name: string = it.name.toLowerCase();
    const place: string = it.device ? `${it.device} ${placeWord(it, p.devices)}`.toLowerCase() : '';
    const s: number = name === q ? 0 : name.startsWith(q) ? 1 : name.includes(q) ? 2
      : `${it.note ?? ''}\n${it.tail ?? ''}\n${place}`.toLowerCase().includes(q) ? 3 : -1;
    if (s >= 0) scored.push([s, it]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name));
  return scored.slice(0, n).map(([, it]) => ({
    name: it.name,
    line: [showPlace(p) ? placeWord(it, p.devices) : '', KIND_WORD[kindOf(it)], it.note || tailText(it.tail)].filter(Boolean).join(' · '),
  }));
}

/** 设置条目里的常用路径页：推了、不是错误条目才算 */
export function reposOf(data: Pick<SettingsData, 'repos'> | null | undefined): SettingsReposPage | null {
  const p: unknown = data?.repos;
  return p && typeof p === 'object' && Array.isArray((p as SettingsReposPage).items) ? (p as SettingsReposPage) : null;
}
/** 设置条目里的设备页 */
export function nodesOf(data: Pick<SettingsData, 'nodes'> | null | undefined): SettingsNodesPage | null {
  const p: unknown = data?.nodes;
  return p && typeof p === 'object' && Array.isArray((p as SettingsNodesPage).items) ? (p as SettingsNodesPage) : null;
}
/** 错误条目（这一块 Covey 没读出来，只有 error、没有 items）的原因；不是错误条目是空串 */
export function errorOf(page: unknown): string {
  if (!page || typeof page !== 'object' || Array.isArray((page as { items?: unknown }).items)) return '';
  const e: unknown = (page as { error?: unknown }).error;
  return typeof e === 'string' ? e : '';
}
