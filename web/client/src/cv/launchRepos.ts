/**
 * 去工作区（v43）的纯函数：新旧两代 Covey 的判定、payload 清洗、话题用到的仓库怎么写。
 * 不碰 DOM、只引类型：防回归 scripts/launch-repos.test.mjs。
 * 判定：LaunchData.workspaces 存在 = 旧 Covey（面板、联动、payload 一字不变）；不存在 = 新 Covey（没有工作区、运行方式）。
 * D2Y4T 起新话题不选执行设备，T985 起网页开新话题、换配置也不再选仓库：话题一律从主目录开工，用到哪个仓库由 Covey 在后台记下
 * （改代码时自动建本话题的 worktree），所以新 Covey 的 payload 一律不带 device、repos（哪怕选择里还留着较旧面板选过的）。
 * Covey 那头照收带 repos 的旧请求（app/web/web_launch.py、app/web/web_switch.py），旧网页发来的不会出错。
 */
import type { LaunchData, LaunchPayload, SayFile } from '@shared/api.interface';
import { clipBranchExcerpt, type BranchLaunchContext } from './branchContext';

type WithPlace = { workspace?: string; run_mode?: string; device?: string; repos?: unknown };

// compat(旧的新话题面板，L3)：推 workspaces、run_modes 的旧 Covey 照旧多工作区、运行方式两行；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
/** 新 Covey：不推 workspaces */
export const isRepoMode = (d: LaunchData): boolean => !d.workspaces;

/** 话题用到的仓库（Covey 记下的，只读显示）：“仓库 a、b”，最多列 2 个，多了写“仓库 a、b 等 N 个”；没有是空串 */
export function repoLabel(repos: readonly { name: string }[] | undefined): string {
  const names: string[] = (repos ?? []).map((r) => r.name);
  if (!names.length) return '';
  return `仓库 ${names.slice(0, 2).join('、')}${names.length > 2 ? ` 等 ${names.length} 个` : ''}`;
}

/** 输入框配置栏的地点前缀：负责人不展示；去工作区模式仅在话题实际关联仓库时写“仓库 a、b”，
 *  未关联仓库时不回退拼出“主目录 x”；旧版工作区模式无仓库时照旧写“工作区 x” */
export function configWhere(
  all: LaunchData | undefined,
  repos: readonly { name: string }[] | undefined,
  workspace: string,
  lead = false,
): string {
  if (lead) return '';
  const repo: string = repoLabel(repos);
  if (repo) return repo;
  if (all && !isRepoMode(all) && workspace) return `工作区 ${workspace}`;
  return '';
}

/** 新 Covey 的 payload 清洗：删掉 workspace、run_mode、device、repos（不留空串、不留 undefined 键） */
export function cleanRepoPayload<T extends WithPlace>(p: T): T {
  const out: T = { ...p };
  delete out.workspace;
  delete out.run_mode;
  delete out.device;
  delete out.repos;
  return out;
}

/** 开新话题的 payload：旧 Covey 一字不变（含 run_mode: 设备上只能 direct），新 Covey 走清洗（从主目录开工）；
 *  仅当显式指定非空 projectKey 且后端支持（或目标为无需专项开关的普通分组）时才带 project_key；
 *  带上下文另开时仅在 from_topic 非空时附加 from_topic / from_seq / excerpt，不污染普通开新话题的键集合 */
export function launchPayload(
  d: LaunchData,
  sel: Omit<LaunchPayload, 'text'>,
  text: string,
  files: SayFile[],
  onDevice: boolean,
  projectKey?: string | null,
  branch?: BranchLaunchContext | null,
  allowGroupProject = false,
): LaunchPayload {
  const fromTopic: string = branch?.from_topic?.trim() ?? '';
  const fromSeq: number | undefined = fromTopic && typeof branch?.from_seq === 'number' && Number.isInteger(branch.from_seq) && branch.from_seq >= 1
    ? branch.from_seq
    : undefined;
  const excerpt: string = fromTopic ? clipBranchExcerpt(branch?.excerpt) : '';
  const canProject: boolean = Boolean(projectKey && (d.supports_project === true || allowGroupProject));
  const extra = {
    ...(files.length ? { files } : {}),
    ...(canProject ? { project_key: projectKey as string } : {}),
    ...(fromTopic ? { from_topic: fromTopic } : {}),
    ...(fromSeq !== undefined ? { from_seq: fromSeq } : {}),
    ...(excerpt ? { excerpt } : {}),
  };
  if (isRepoMode(d)) return cleanRepoPayload({ ...sel, text, ...extra });
  return { ...sel, text, run_mode: onDevice ? 'direct' : sel.run_mode, ...extra };
}

/** 换配置的 payload：都不带 device 和只读的 pending_switch；新 Covey 再清洗（不带 repos：Covey 当作仓库没改，话题照旧用它记下的） */
export function switchPayload<T extends WithPlace>(d: LaunchData, cur: T): Record<string, unknown> {
  const { device: _device, pending_switch: _pending, ...rest } = cur as T & { pending_switch?: unknown };
  void _device;
  void _pending;
  if (!isRepoMode(d)) return { ...rest };
  return cleanRepoPayload(rest as T);
}
