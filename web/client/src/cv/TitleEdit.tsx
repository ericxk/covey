/** 话题改名（v60，T1173；主人选的样张 B：点标题就地改）：话题页页头的标题点一下变成输入框，回车保存、Esc 取消、点别处也保存，
 *  清空保存就恢复成自动的标题（开头那句话或管家起的）。改的是 Covey 那边记的名字（topic_rename，core/topics.py set_topic_title），
 *  卡片、看板、网页和管家都用它；先在网页上显示新名字（opTrack.optimisticTopic），没办成退回并说原因。
 *  Bridge 不认 topic_rename（设置的 ops 里没有）时只画标题、点不动。 */
import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { TOPIC_TITLE_MAX, type SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { sendOp } from './sendOp';
import { canDo } from './webOps';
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

/** 这个部署能不能改名：Bridge 认 topic_rename（v60） */
export function useCanRename(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_rename');
}

const clean = (s: string): string => s.split(/\s+/u).filter(Boolean).join(' ');

function rename(qc: QueryClient, t: SnapshotTopic, title: string): void {
  const mark: RenameIntent = { title, t: Date.now() };
  putRename(t.key, mark);
  void sendOp({ op_id: newOpId(), kind: 'topic_rename', topic_key: t.key, payload: { title } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase !== 'done' && renames.get(t.key) === mark) putRename(t.key, null);
    if (r.phase === 'done') {
      if (!title) toast.message('已恢复成自动的标题');
      return;
    }
    if (r.phase === 'timeout') toast.message('改名还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || '没改成');
  });
}

/** 改名的输入框（页头和侧栏右键「改名」共用）：回车保存、Esc 取消、失焦也保存；清空保存是恢复成自动的标题。onDone 收起它 */
export const RenameInput: React.FC<{ t: SnapshotTopic; onDone: () => void; hint?: boolean }> = ({ t, onDone, hint }) => {
  const qc: QueryClient = useQueryClient();
  const [text, setText] = useState<string>(t.title);
  const box = useRef<HTMLInputElement>(null);
  const done = useRef<boolean>(false);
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
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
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

/** 页头里的标题：能改名时点一下（或键盘回车）变成输入框 */
export const TitleEdit: React.FC<{ t: SnapshotTopic }> = ({ t }) => {
  const can: boolean = useCanRename() && t.kind === 'topic';
  const [editing, setEditing] = useState<boolean>(false);
  if (!can) return <>{t.title}</>;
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
      {t.title}
    </span>
  );
};
