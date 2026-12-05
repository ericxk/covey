/** 话题改名（v60，T1173；用户选的样张 B：点标题就地改）：话题页页头的标题点一下变成输入框，回车保存、Esc 取消、点别处也保存，
 *  清空保存就恢复成自动的标题（开头那句话或管家起的）。改的是 Covey 那边记的名字（topic_rename，core/topics.py set_topic_title），
 *  卡片、看板、网页和管家都用它；先在网页上显示新名字（opTrack.optimisticTopic），没办成退回并说原因。
 *  Bridge 不认 topic_rename（设置的 ops 里没有）时只画标题、点不动。 */
import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { PROJECT_AVATARS, PROJECT_TITLE_MAX, TOPIC_TITLE_MAX, type ProjectAvatarName, type SnapshotProject, type SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSettings, useTurns } from '@client/src/hooks/use-workbench';
import { sendOp } from './sendOp';
import { canDo } from './webOps';
import { topicDisplayTitle } from './topicText';
import { RENAME_MS, type RenameIntent } from '@client/src/data/topicRename';

/** 刚改的名字（侧栏叠到冻住的快照上画，data/topicRename.ts）：没办成就去掉 */
let renames: ReadonlyMap<string, RenameIntent> = new Map();
const renameListeners = new Set<() => void>();
function putRename(key: string, v: RenameIntent | null): void {
  const next = new Map(renames);
  if (v) next.set(key, v);
  else next.delete(key);
  renames = next;
  renameListeners.forEach((l: () => void) => l());
}
export const useRenameIntents = (): ReadonlyMap<string, RenameIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      renameListeners.add(cb);
      return () => renameListeners.delete(cb);
    },
    () => renames,
  );

/** 刚改的专项名（侧栏、顶部标签栏与专项页头同步立即显示，失败时清除并回滚） */
let projRenames: ReadonlyMap<string, RenameIntent> = new Map();
const projRenameListeners = new Set<() => void>();
function putProjectRename(key: string, v: RenameIntent | null): void {
  const next = new Map(projRenames);
  if (v) next.set(key, v);
  else next.delete(key);
  projRenames = next;
  projRenameListeners.forEach((l: () => void) => l());
}
export const useProjectRenameIntents = (): ReadonlyMap<string, RenameIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      projRenameListeners.add(cb);
      return () => projRenameListeners.delete(cb);
    },
    () => projRenames,
  );

export function withProjectRenameIntents<T extends Pick<SnapshotProject, 'key' | 'title'>>(
  list: readonly T[],
  intents: ReadonlyMap<string, RenameIntent>,
  now: number,
): readonly T[] {
  if (!intents.size) return list;
  let changed = false;
  const out = list.map((p: T) => {
    const it: RenameIntent | undefined = intents.get(p.key);
    if (!it || now - it.t > RENAME_MS || !it.title || p.title === it.title) return p;
    changed = true;
    return { ...p, title: it.title };
  });
  return changed ? out : list;
}

/** 刚调整归属的话题（侧栏冻住快照时同样即时挪到新专项或独立话题区，失败时回滚） */
export interface MoveIntent {
  projectKey: string | null;
  t: number;
}
let topicMoves: ReadonlyMap<string, MoveIntent> = new Map();
const topicMoveListeners = new Set<() => void>();
function putTopicMove(key: string, v: MoveIntent | null): void {
  const next = new Map(topicMoves);
  if (v) next.set(key, v);
  else next.delete(key);
  topicMoves = next;
  topicMoveListeners.forEach((l: () => void) => l());
}
export const useTopicMoveIntents = (): ReadonlyMap<string, MoveIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      topicMoveListeners.add(cb);
      return () => topicMoveListeners.delete(cb);
    },
    () => topicMoves,
  );

export function withTopicMoveIntents<T extends Pick<SnapshotTopic, 'key' | 'project_key'>>(
  list: readonly T[],
  intents: ReadonlyMap<string, MoveIntent>,
  now: number,
): readonly T[] {
  if (!intents.size) return list;
  let changed = false;
  const out = list.map((t: T) => {
    const it: MoveIntent | undefined = intents.get(t.key);
    if (!it || now - it.t > RENAME_MS || (t.project_key || null) === it.projectKey) return t;
    changed = true;
    return { ...t, project_key: it.projectKey };
  });
  return changed ? out : list;
}

/** 刚换的专项头像（侧栏、专项页头、看板与对话实时同步显示，失败时清除并回滚） */
export interface AvatarIntent {
  avatar: ProjectAvatarName;
  t: number;
}
let projAvatars: ReadonlyMap<string, AvatarIntent> = new Map();
const projAvatarListeners = new Set<() => void>();
function putProjectAvatar(key: string, v: AvatarIntent | null): void {
  const next = new Map(projAvatars);
  if (v) next.set(key, v);
  else next.delete(key);
  projAvatars = next;
  projAvatarListeners.forEach((l: () => void) => l());
}
export const useProjectAvatarIntents = (): ReadonlyMap<string, AvatarIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      projAvatarListeners.add(cb);
      return () => projAvatarListeners.delete(cb);
    },
    () => projAvatars,
  );

export function withProjectAvatarIntents<T extends Pick<SnapshotProject, 'key' | 'avatar' | 'status'>>(
  list: readonly T[],
  intents: ReadonlyMap<string, AvatarIntent>,
  now: number,
): readonly T[] {
  const needFallback: boolean = list.some((p: T) => !p.avatar);
  if (!intents.size && !needFallback) return list;
  const activeUsed = new Set<string>();
  for (const p of list) {
    const it: AvatarIntent | undefined = intents.get(p.key);
    const av: string | undefined = it && now - it.t <= RENAME_MS ? it.avatar : p.avatar;
    if (av && p.status !== '做完' && p.status !== '收起' && p.status !== '已取消') activeUsed.add(av);
  }
  let changed = false;
  const out = list.map((p: T) => {
    const it: AvatarIntent | undefined = intents.get(p.key);
    if (it && now - it.t <= RENAME_MS && it.avatar && p.avatar !== it.avatar) {
      changed = true;
      return { ...p, avatar: it.avatar };
    }
    if (!p.avatar) {
      // 老快照未带 avatar 时按活跃专项避让兜底，尽量不和进行中专项撞头像
      let h = 0;
      for (let i = 0; i < p.key.length; i += 1) h = (h * 31 + p.key.charCodeAt(i)) >>> 0;
      const start: number = h % PROJECT_AVATARS.length;
      let chosen: ProjectAvatarName = PROJECT_AVATARS[start];
      for (let step = 0; step < PROJECT_AVATARS.length; step += 1) {
        const cand: ProjectAvatarName = PROJECT_AVATARS[(start + step) % PROJECT_AVATARS.length];
        if (!activeUsed.has(cand)) {
          chosen = cand;
          break;
        }
      }
      if (p.status !== '做完' && p.status !== '收起' && p.status !== '已取消') activeUsed.add(chosen);
      changed = true;
      return { ...p, avatar: chosen };
    }
    return p;
  });
  return changed ? out : list;
}

/** 这个部署能不能改名：Bridge 认 topic_rename（v60） */
export function useCanRename(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_rename');
}

/** 这个部署能不能给专项改名：Bridge 认 project_rename（v66） */
export function useCanProjectRename(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'project_rename');
}

/** 这个部署能不能跨专项移动话题归属：Bridge 认 topic_move（v66） */
export function useCanTopicMove(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_move');
}

/** 这个部署能不能更换专项负责人头像：Bridge 认 project_avatar（v66） */
export function useCanProjectAvatar(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'project_avatar');
}

const clean = (s: string): string => s.split(/\s+/u).filter(Boolean).join(' ');

function rename(qc: QueryClient, t: SnapshotTopic, title: string): void {
  const prevMark: RenameIntent | null = renames.get(t.key) ?? null;
  const mark: RenameIntent = { title, t: Date.now() };
  putRename(t.key, mark);
  void sendOp({ op_id: newOpId(), kind: 'topic_rename', topic_key: t.key, payload: { title } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase !== 'done' && renames.get(t.key) === mark) putRename(t.key, prevMark);
    if (r.phase === 'done') {
      if (!title) toast.message('已恢复成自动的标题');
      return;
    }
    if (r.phase === 'timeout') toast.message('改名还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || '没改成');
  });
}

export function renameProject(qc: QueryClient, p: SnapshotProject, title: string): void {
  const cleaned: string = clean(title);
  if (!cleaned) {
    toast.error('专项名字不能为空');
    return;
  }
  if (cleaned === p.title) return;
  const prevMark: RenameIntent | null = projRenames.get(p.key) ?? null;
  const mark: RenameIntent = { title: cleaned, t: Date.now() };
  putProjectRename(p.key, mark);
  void sendOp({ op_id: newOpId(), kind: 'project_rename', project_key: p.key, payload: { title: cleaned } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase !== 'done' && projRenames.get(p.key) === mark) putProjectRename(p.key, prevMark);
    if (r.phase === 'done') return;
    if (r.phase === 'timeout') toast.message('专项改名还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || '专项改名没成功');
  });
}

export function changeProjectAvatar(qc: QueryClient, p: SnapshotProject, avatar: ProjectAvatarName): void {
  if (p.avatar === avatar) return;
  const prevMark: AvatarIntent | null = projAvatars.get(p.key) ?? null;
  const mark: AvatarIntent = { avatar, t: Date.now() };
  putProjectAvatar(p.key, mark);
  void sendOp({ op_id: newOpId(), kind: 'project_avatar', project_key: p.key, payload: { avatar } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase !== 'done' && projAvatars.get(p.key) === mark) putProjectAvatar(p.key, prevMark);
    if (r.phase === 'done') {
      toast.success('已更换专项头像');
      return;
    }
    if (r.phase === 'timeout') toast.message('更换头像还在发件箱里，Covey 收到后会生效');
    else toast.error(r.message || '更换头像没成功');
  });
}

export function moveTopicToProject(qc: QueryClient, t: SnapshotTopic, targetProjectKey: string | null, targetTitle?: string): void {
  if (t.kind !== 'topic') {
    toast.error('管家和负责人主话题不能移动归属');
    return;
  }
  if (t.chat) {
    toast.error('群里的话题不能归入专项');
    return;
  }
  const curKey: string | null = t.project_key || null;
  const nextKey: string | null = targetProjectKey || null;
  if (curKey === nextKey) return;
  const prevMark: MoveIntent | null = topicMoves.get(t.key) ?? null;
  const mark: MoveIntent = { projectKey: nextKey, t: Date.now() };
  putTopicMove(t.key, mark);
  void sendOp({ op_id: newOpId(), kind: 'topic_move', topic_key: t.key, payload: { project_key: nextKey } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase !== 'done' && topicMoves.get(t.key) === mark) putTopicMove(t.key, prevMark);
    if (r.phase === 'done') {
      toast.success(nextKey ? `已归入专项「${targetTitle || '目标专项'}」` : '已移出专项');
      return;
    }
    if (r.phase === 'timeout') toast.message('归属调整还在发件箱里，Covey 收到后会生效');
    else toast.error(r.message || '调整归属没成功');
  });
}

/** 专项就地改名输入框（侧栏与专项页头共用）：回车保存、Esc 取消、失焦保存，空名自动取消并提示 */
export const ProjectRenameInput: React.FC<{ p: SnapshotProject; onDone: () => void; hint?: boolean }> = ({ p, onDone, hint }) => {
  const qc: QueryClient = useQueryClient();
  const [text, setText] = useState<string>(p.title);
  const box = useRef<HTMLInputElement>(null);
  const done = useRef<boolean>(false);
  const composing = useRef<boolean>(false);
  useEffect(() => {
    box.current?.focus();
    box.current?.select();
  }, []);
  const finish = (save: boolean): void => {
    if (done.current) return;
    done.current = true;
    onDone();
    if (!save) return;
    const next: string = clean(text);
    if (!next) {
      toast.error('专项名字不能为空');
      return;
    }
    if (next === p.title) return;
    renameProject(qc, p, next);
  };
  return (
    <span className="rn-edit" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
      <input
        ref={box}
        className="rn-input"
        value={text}
        maxLength={PROJECT_TITLE_MAX}
        aria-label="专项名字"
        placeholder="输入专项名称"
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (composing.current || e.keyCode === 229 || e.nativeEvent.isComposing) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            finish(true);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            finish(false);
          }
        }}
        onBlur={() => finish(true)}
      />
      {hint ? <span className="rn-hint">回车保存 · Esc 取消</span> : null}
    </span>
  );
};

/** 改名的输入框（页头和侧栏右键「改名」共用）：回车保存、Esc 取消、失焦也保存；清空保存是恢复成自动的标题。onDone 收起它 */
export const RenameInput: React.FC<{ t: SnapshotTopic; onDone: () => void; hint?: boolean }> = ({ t, onDone, hint }) => {
  const qc: QueryClient = useQueryClient();
  const [text, setText] = useState<string>(t.title);
  const box = useRef<HTMLInputElement>(null);
  const done = useRef<boolean>(false);
  const composing = useRef<boolean>(false);
  useEffect(() => {
    box.current?.focus();
    box.current?.select();
  }, []);
  const finish = (save: boolean): void => {
    if (done.current) return;  // 回车保存以后输入框失焦，不再保存一次
    done.current = true;
    onDone();
    if (!save) return;
    const next: string = clean(text);
    if (!next) {
      if (t.title_custom) rename(qc, t, '');  // 清空：恢复成自动的标题；本来就是自动的就什么也不做
      return;
    }
    if (next === t.title) return;
    rename(qc, t, next);
  };
  return (
    <span className="rn-edit" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
      <input
        ref={box}
        className="rn-input"
        value={text}
        maxLength={TOPIC_TITLE_MAX}
        aria-label="话题名字"
        placeholder="清空保存就恢复自动的标题"
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (composing.current || e.keyCode === 229 || e.nativeEvent.isComposing) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            finish(true);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            finish(false);
          }
        }}
        onBlur={() => finish(true)}
      />
      {hint ? <span className="rn-hint">回车保存 · Esc 取消 · 清空恢复自动标题</span> : null}
    </span>
  );
};

/** 专项页头里的标题：电脑上点一下直接改名，手机上也可由 ⋯ 菜单「改名」进入行内输入框 */
export const ProjectTitleEdit: React.FC<{
  p: SnapshotProject;
  editing?: boolean;
  onEditingChange?: (v: boolean) => void;
  tapToEdit?: boolean;
}> = ({ p, editing: extEditing, onEditingChange, tapToEdit = true }) => {
  const can: boolean = useCanProjectRename() && p.status !== '已取消';
  const [innerEditing, setInnerEditing] = useState<boolean>(false);
  const editing: boolean = extEditing ?? innerEditing;
  const setEditing = (v: boolean): void => {
    setInnerEditing(v);
    onEditingChange?.(v);
  };
  if (!can) return <>{p.title}</>;
  if (editing) return <ProjectRenameInput p={p} onDone={() => setEditing(false)} hint={tapToEdit} />;
  if (!tapToEdit) return <>{p.title}</>;
  return (
    <span
      className="rn-name"
      role="button"
      tabIndex={0}
      title="点一下改名"
      onClick={(e: React.MouseEvent) => {
        e.stopPropagation();
        setEditing(true);
      }}
      onKeyDown={(e: React.KeyboardEvent) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          e.stopPropagation();
          setEditing(true);
        }
      }}
    >
      {p.title}
    </span>
  );
};

/** 页头里的标题：能改名时点一下（或键盘回车）变成输入框 */
export const TitleEdit: React.FC<{ t: SnapshotTopic }> = ({ t }) => {
  const can: boolean = useCanRename() && t.kind === 'topic';
  const [editing, setEditing] = useState<boolean>(false);
  const { data: turnsData } = useTurns(t.key, !t.title);
  const shown: string = topicDisplayTitle(t, turnsData?.turns ?? []);
  if (!can) return <>{shown || '未命名话题'}</>;
  if (editing) return <RenameInput t={t} onDone={() => setEditing(false)} hint />;
  return (
    <span
      className="rn-name"
      role="button"
      tabIndex={0}
      title={t.title_custom ? '点一下改名（这是你起的名字，清空保存就恢复自动的标题）' : '点一下改名'}
      onClick={() => setEditing(true)}
      onKeyDown={(e: React.KeyboardEvent) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          setEditing(true);
        }
      }}
    >
      {shown || <span className="rn-empty">未命名话题</span>}
    </span>
  );
};
