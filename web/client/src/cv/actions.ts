/** 双端共用操作清单与可见性单信源：桌面侧栏（Sidebar / SideMenu）与手机端（SwitcherSheet / 页头 ⋯ / 话题列表行尾）
 *  全部从此文件读取动作声明、权限判定与基础执行逻辑，确保两端操作对等不漂移。
 *  静态规则 web/scripts/phone-rules.test.mjs 会逐条校验 ACTIONS 中每项必须声明 phone 或 desktopOnly。 */
import { useSyncExternalStore } from 'react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic, TopicCustody } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { topicAllows } from './groups';
import { selectProjectStatus } from './topicSelectors';
import { canDo } from './webOps';

export type ActionTargetKind = 'topic' | 'project' | 'butler';

export interface ActionDef {
  id: string;
  target: ActionTargetKind;
  label: string;
  desktop: string;
  phone?: string;
  desktopOnly?: string;
}

/** 全站话题、专项与管家动作清单：新增动作必须登记在此，并明确给出手机入口或仅限桌面的理由 */
export const ACTIONS: readonly ActionDef[] = [
  { id: 'topic.rename', target: 'topic', label: '改名', desktop: '侧栏悬停 / 右键 / 双击 / 页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.pin', target: 'topic', label: '置顶', desktop: '侧栏悬停 / 右键 / 页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.move', target: 'topic', label: '归入或移出专项', desktop: '侧栏右键 / 拖拽', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.autonomy', target: 'topic', label: '话题托管设置', desktop: '话题页头 / 页头 ⋯', phone: '话题页头图标 / 页头 ⋯ 面板' },
  { id: 'topic.custody', target: 'topic', label: '交回负责人托管 / 我来接管', desktop: '话题页头 / 页头 ⋯ / 分屏 ⋯', phone: '页头下提示条 / 页头 ⋯ 面板' },
  { id: 'topic.openProject', target: 'topic', label: '在专项里看', desktop: '话题页头', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.copyLink', target: 'topic', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 话题列表行尾 / 页头 ⋯' },
  { id: 'topic.share', target: 'topic', label: '分享对话', desktop: '回复尾栏', phone: '回复尾栏 ⋯ 面板' },
  { id: 'topic.branch', target: 'topic', label: '带上下文另开话题', desktop: '话题页头 ⋯ / 回答尾行 ⋯', phone: '页头 ⋯ 面板 / 回答尾行 ⋯ 面板' },
  { id: 'topic.stop', target: 'topic', label: '停止当前轮', desktop: '输入框停止钮', phone: '输入框停止钮' },
  { id: 'topic.openTab', target: 'topic', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
  { id: 'project.newTopic', target: 'project', label: '新建话题', desktop: '侧栏 + / 右键 / 页头', phone: '切换面板 + / 长按菜单 / 页头 ⋯' },
  { id: 'project.rename', target: 'project', label: '改名', desktop: '侧栏悬停 / 右键 / 双击 / 页头', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.avatar', target: 'project', label: '更换头像', desktop: '侧栏右键 / 页头头像', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.copyLink', target: 'project', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'project.status', target: 'project', label: '继续 / 收尾 / 停止', desktop: '专项页头 ⋯', phone: '专项页头 ⋯ 面板' },
  { id: 'project.autonomy', target: 'project', label: '专项托管设置', desktop: '专项页头 / 页头 ⋯', phone: '专项页头 ⋯ 面板' },
  { id: 'project.scope', target: 'project', label: '只看此组', desktop: '侧栏右键', desktopOnly: '手机切换面板已支持原地展开与底部 @ 筛选' },
  { id: 'project.openTab', target: 'project', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
  { id: 'butler.newTopic', target: 'butler', label: '新建话题', desktop: '侧栏 + / 右键', phone: '切换面板 + / 长按菜单 / 页头 ⋯' },
  { id: 'butler.copyLink', target: 'butler', label: '复制链接', desktop: '侧栏右键', phone: '切换面板长按 / 页头 ⋯' },
  { id: 'butler.scope', target: 'butler', label: '只看此组', desktop: '侧栏右键', desktopOnly: '手机切换面板已支持原地展开与底部 @ 筛选' },
  { id: 'butler.openTab', target: 'butler', label: '在新标签页打开', desktop: '侧栏右键', desktopOnly: '手机内置浏览器单窗口直达，不另开标签页' },
];

export interface ActionCaps {
  canRename: boolean;
  canPin: boolean;
  canMove: boolean;
  canProjectRename: boolean;
  canProjectAvatar: boolean;
  canLaunch: boolean;
  canProjectNew: boolean;
}

export interface TopicActionFlags {
  rename: boolean;
  pin: boolean;
  move: boolean;
  moveOut: boolean;
  moveTargets: SnapshotProject[];
  openProject: boolean;
  copyLink: boolean;
}

export interface ProjectActionFlags {
  newTopic: boolean;
  rename: boolean;
  avatar: boolean;
  copyLink: boolean;
}

export interface ButlerActionFlags {
  newTopic: boolean;
  copyLink: boolean;
}

/** 当前后端配置下允许执行的操作能力集合（单次订阅 settings，避免调用方重复新建多个 QueryObserver） */
export function useActionCaps(): ActionCaps {
  const settingsData = useSettings().data?.data;
  const ops: readonly string[] | undefined = settingsData?.ops;
  const launchCfg = settingsData?.launch;
  return {
    canRename: canDo(ops, 'topic_rename'),
    canPin: canDo(ops, 'topic_pin'),
    canMove: canDo(ops, 'topic_move'),
    canProjectRename: canDo(ops, 'project_rename'),
    canProjectAvatar: canDo(ops, 'project_avatar'),
    canLaunch: Boolean(launchCfg),
    canProjectNew: Boolean(launchCfg && launchCfg.supports_project),
  };
}

/** 话题可执行动作的唯一判定入口（桌面与手机共用） */
export function topicActionFlags(
  t: SnapshotTopic,
  caps: ActionCaps,
  projects: readonly SnapshotProject[],
  maxMoveTargets?: number,
): TopicActionFlags {
  const isTopic: boolean = t.kind === 'topic';
  const sourceProject: SnapshotProject | undefined = t.project_key
    ? projects.find((p: SnapshotProject) => p.key === t.project_key)
    : undefined;
  const sourceEnded: boolean = Boolean(sourceProject && !selectProjectStatus(sourceProject).canCreateTopic);
  const move: boolean = caps.canMove && isTopic && !t.chat && !t.outside && !sourceEnded && topicAllows(t, 'topic_move');
  const eligibleTargets: SnapshotProject[] = move
    ? projects.filter((p: SnapshotProject) => p.key !== t.project_key && selectProjectStatus(p).canCreateTopic)
    : [];
  const moveTargets: SnapshotProject[] = typeof maxMoveTargets === 'number' && Number.isFinite(maxMoveTargets)
    ? eligibleTargets.slice(0, Math.max(0, maxMoveTargets))
    : eligibleTargets;
  return {
    rename: caps.canRename && isTopic && topicAllows(t, 'topic_rename'),
    pin: caps.canPin && isTopic && topicAllows(t, 'topic_pin'),
    move,
    moveOut: move && Boolean(t.project_key),
    moveTargets,
    openProject: Boolean(t.project_key),
    copyLink: true,
  };
}

/** 子话题由谁跟进（v113 custody）：负责人托管时可「我来接管」，用户亲自跟进时可「交回负责人托管」 */
export interface TopicCustodyFlags {
  /** 当前托管态；不能切换（独立话题、普通分组、已结束专项、群聊话题、旧 Covey 没推 custody）时为 null */
  custody: TopicCustody | null;
  handBack: boolean;
  takeOver: boolean;
  /** 交回暂时做不了的原因（专项停住了）：按钮照常露出但点不了，写明为什么 */
  handBackBlocked: string;
}

export const CUSTODY_HANDBACK_PAUSED = '专项停住了，先恢复专项再交回负责人';

/** 交回负责人托管 / 我来接管的唯一判定入口（桌面页头、⋯ 菜单、分屏 ⋯ 与手机提示条、⋯ 面板共用）：
 *  页面认 topic_custody，且是带负责人、在做或停住专项下的普通子话题（Bridge 对每个话题的 ops 也要放行） */
export function topicCustodyFlags(
  t: SnapshotTopic | undefined,
  project: SnapshotProject | undefined,
  ops: readonly string[] | undefined,
): TopicCustodyFlags {
  const none: TopicCustodyFlags = { custody: null, handBack: false, takeOver: false, handBackBlocked: '' };
  if (!t || t.kind !== 'topic' || !t.project_key || t.chat || t.outside) return none;
  if (!project || project.key !== t.project_key || project.mode === 'group') return none;
  if (!canDo(ops, 'topic_custody') || !topicAllows(t, 'topic_custody')) return none;
  const status = selectProjectStatus(project);
  if (status.finished || status.cancelled) return none;
  const custody: TopicCustody | undefined = t.custody;
  if (custody !== 'delegated' && custody !== 'owner_driven') return none;
  return {
    custody,
    handBack: custody === 'owner_driven',
    takeOver: custody === 'delegated',
    handBackBlocked: custody === 'owner_driven' && (status.halted || status.ownerStopped) ? CUSTODY_HANDBACK_PAUSED : '',
  };
}

/** 专项可执行动作的唯一判定入口（桌面与手机共用） */
export function projectActionFlags(p: SnapshotProject, caps: ActionCaps): ProjectActionFlags {
  const status = selectProjectStatus(p);
  return {
    newTopic: caps.canProjectNew && status.canCreateTopic,
    rename: caps.canProjectRename && status.canEditMeta,
    avatar: caps.canProjectAvatar && status.canEditMeta,
    copyLink: true,
  };
}

/** 管家可执行动作的唯一判定入口（桌面与手机共用） */
export function butlerActionFlags(caps: ActionCaps): ButlerActionFlags {
  return {
    newTopic: caps.canLaunch,
    copyLink: true,
  };
}

/** 将应用内路径拼成完整绝对链接（兼容子路径部署；不使用 import.meta.env.BASE_URL，避免托管 CDN 域名拼坏链接） */
export function buildActionHref(appPath: string, basePath: string = process.env.CLIENT_BASE_PATH || ''): string {
  const clean: string = appPath.startsWith('/') ? appPath : `/${appPath}`;
  if (typeof window === 'undefined') return clean;
  const rawBase: string = basePath.trim();
  const base: string = /^https?:\/\//iu.test(rawBase) ? '' : rawBase.replace(/\/+$/u, '');
  const prefixed: string = base ? `${base.startsWith('/') ? base : `/${base}`}${clean}` : clean;
  return new URL(prefixed, window.location.origin).toString();
}

export const topicHref = (key: string): string => buildActionHref(`/topics/${encodeURIComponent(key)}`);
export const projectHref = (key: string): string => buildActionHref(`/projects/${encodeURIComponent(key)}`);
export const butlerHref = (): string => buildActionHref('/butler');
export const activityHref = (): string => buildActionHref('/activity');

/** 复制链接并弹出统一提示 */
export function copyActionLink(href: string): void {
  if (!href) return;
  if (!navigator.clipboard?.writeText) {
    toast.error('当前浏览器不支持自动复制');
    return;
  }
  void navigator.clipboard.writeText(href).then(
    () => toast.message('已复制链接'),
    () => toast.error('没复制成'),
  );
}

/* ---------- 手机端共用操作面板外部 store（挂载在 Shell.tsx，供 SwitcherSheet 与列表行调用） ---------- */

export type PhoneActionTarget =
  | { kind: 'topic'; topic: SnapshotTopic }
  | { kind: 'project'; project: SnapshotProject }
  | { kind: 'butler' };

let phoneActionTarget: PhoneActionTarget | null = null;
const phoneActionSubs = new Set<() => void>();

const emitPhoneAction = (): void => {
  phoneActionSubs.forEach((fn: () => void) => fn());
};

export function openPhoneAction(target: PhoneActionTarget): void {
  phoneActionTarget = target;
  emitPhoneAction();
}

export function closePhoneAction(): void {
  if (!phoneActionTarget) return;
  phoneActionTarget = null;
  emitPhoneAction();
}

export function usePhoneActionTarget(): PhoneActionTarget | null {
  return useSyncExternalStore(
    (cb: () => void) => {
      phoneActionSubs.add(cb);
      return () => phoneActionSubs.delete(cb);
    },
    () => phoneActionTarget,
  );
}
