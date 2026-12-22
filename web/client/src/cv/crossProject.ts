import type { CrossProjectKind, TurnView } from '@shared/api.interface';

export interface CrossProjectLabel {
  /** 默认折叠的一行：谁在跟哪个专项做什么、结果去了哪里 */
  summary: string;
  /** 折叠条主体文案（不含尾部去向状态），用于窄屏弹性排版防止状态孤立折行 */
  lead: string;
  /** 内部征询的去向状态（已交回 / 等你拍板 / 正在答复） */
  status?: string;
  /** 来源/去向专项，不从回复正文猜 */
  project: string;
  kind: CrossProjectKind;
  internal: boolean;
  returned: boolean;
}

/** 跨专项直连轮次的唯一展示口径：内部征询折叠；移交或用户插话正常展开并标来源。 */
export function crossProjectLabel(turn: Pick<TurnView, 'cross_project' | 'status'>): CrossProjectLabel | null {
  const cross = turn.cross_project;
  if (!cross) return null;
  const project = cross.source_project_name || '来源专项';
  const kind = cross.kind;
  const returned = cross.returned === true;
  if (kind === 'handover') {
    const lead = `接手「${project}」移交`;
    return { summary: lead, lead, project, kind, internal: false, returned: true };
  }
  if (cross.owner_present) {
    const lead = `答复「${project}」征询 · 你已插话`;
    return { summary: lead, lead, project, kind, internal: false, returned };
  }
  const destination = returned ? '已交回' : turn.status === 'waiting_user' ? '等你拍板' : '正在答复';
  const lead = `来自「${project}」征询`;
  return { summary: `${lead} → ${destination}`, lead, status: destination, project, kind, internal: true, returned };
}
