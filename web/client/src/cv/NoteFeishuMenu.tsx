/**
 * 飞书云文档联动胶囊与弹层：
 * - 自动展示本机 lark-cli --as user 探测状态与当前关联文档同步态；
 * - 未登录用户态时提供清晰的一步登录命令复制、重新检测与「单次导出机器人共享副本」兜底；
 * - 已登录时支持「一键创建并关联」与「关联已有 /docx/ 或 /wiki/ 链接」（零远端写入校验）；
 * - 已关联后默认主操作为「安全追加新条目」，覆盖同步先走 overwrite_check，遇版本漂移/未解决评论/富媒体块弹出三选一护栏。
 */
import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Check,
  Cloud,
  CloudOff,
  Copy,
  ExternalLink,
  FilePlus2,
  Link2,
  RefreshCw,
  Upload,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { NoteOpConflict, NoteScope } from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { shortTime } from './format';
import { portalRoot } from './useFloatingPop';
import { formatRichBlockNames, validateFeishuDocUrl } from './noteModel';
import {
  bindFeishuNoteDoc,
  clearFeishuNoteConflict,
  createFeishuNoteDoc,
  fetchNote,
  syncFeishuNoteDoc,
  type NoteEntryState,
} from './noteStore';

const DEFAULT_LOGIN_CMD = 'lark-cli auth login --domain docs,drive,wiki';

export interface NoteFeishuMenuProps {
  scope: NoteScope;
  targetKey: string;
  entry: NoteEntryState;
  defaultTitle: string;
  readOnly?: boolean;
  mobile?: boolean;
}

type MenuTab = 'create' | 'bind';

export const NoteFeishuMenu: React.FC<NoteFeishuMenuProps> = ({
  scope,
  targetKey,
  entry,
  defaultTitle,
  readOnly = false,
  mobile = false,
}) => {
  const qc = useQueryClient();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<boolean>(false);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const [tab, setTab] = useState<MenuTab>('create');
  const [titleInput, setTitleInput] = useState<string>(defaultTitle);
  const [parentToken, setParentToken] = useState<string>('');
  const [showParent, setShowParent] = useState<boolean>(false);
  const [docUrlInput, setDocUrlInput] = useState<string>('');
  const [urlError, setUrlError] = useState<string>('');
  const [rebindMode, setRebindMode] = useState<boolean>(false);
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);

  const feishu = entry.meta?.feishu ?? null;
  const conflict: NoteOpConflict | null = entry.feishuConflict;
  const diverged: boolean = Boolean(feishu?.diverged);
  const encodingError: boolean = Boolean(entry.meta?.encoding_error);
  const pendingCount: number = diverged ? 0 : (feishu?.pending_append ?? 0);
  const actionsLocked: boolean = entry.feishuBusy || readOnly || !entry.loaded || encodingError;

  useEffect(() => {
    setTitleInput(defaultTitle);
  }, [defaultTitle, targetKey, scope]);

  useEffect(() => {
    setRebindMode(false);
    setUrlError('');
    setDocUrlInput('');
  }, [targetKey, scope]);

  // 触发冲突护栏时确保弹层处于打开态，用户不会漏看三选一确认
  useEffect(() => {
    if (conflict && !open) {
      openAtTrigger();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conflict]);

  const computePos = (): { top: number; left: number } => {
    const r = triggerRef.current?.getBoundingClientRect();
    const panelW = mobile ? Math.min(344, window.innerWidth - 24) : 332;
    if (!r) {
      return { top: 64, left: Math.max(12, window.innerWidth - panelW - 16) };
    }
    const left = Math.max(12, Math.min(r.right - panelW, window.innerWidth - panelW - 12));
    const top = Math.min(r.bottom + 8, Math.max(48, window.innerHeight - 360));
    return { top, left };
  };

  const openAtTrigger = (): void => {
    setPos(computePos());
    setOpen(true);
  };

  useEffect(() => {
    if (!open) return undefined;
    const onOutside = (e: PointerEvent): void => {
      const t = e.target as Element | null;
      if (!t) return;
      if (panelRef.current?.contains(t) || triggerRef.current?.contains(t)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    const onResize = (): void => setPos(computePos());
    document.addEventListener('pointerdown', onOutside, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('pointerdown', onOutside, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', onResize);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, mobile]);

  const statusTone: 'linked' | 'warn' | 'off' | 'idle' = conflict || diverged
    ? 'warn'
    : feishu
      ? 'linked'
      : entry.feishuReady === false
        ? 'off'
        : 'idle';

  const capsuleText: string = entry.feishuBusy
    ? '同步中…'
    : conflict
      ? '覆盖待确认'
      : feishu
        ? diverged
          ? '飞书 · 已分叉'
          : pendingCount > 0 || entry.dirty
            ? `飞书 · 待追加${pendingCount > 0 ? ` ${pendingCount}` : ''}`
            : '飞书 · 已同步'
        : entry.feishuReady === false
          ? '飞书未登录'
          : '同步飞书';

  const loginCmd: string = entry.feishuHint || DEFAULT_LOGIN_CMD;

  const handleCopyCmd = (): void => {
    void copyText(loginCmd, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('未能复制命令，请手动选中复制');
        return;
      }
      setCopiedCmd(true);
      toast.success('已复制登录命令');
      window.setTimeout(() => setCopiedCmd(false), 1800);
    });
  };

  const handleRecheck = async (): Promise<void> => {
    const next = await fetchNote(scope, targetKey, qc, { force: true, readOnly });
    if (next.feishuReady) {
      toast.success('已检测到本机飞书用户态，可直接创建或关联文档');
    } else {
      toast.message('仍未检测到飞书用户态登录，请先在终端完成授权');
    }
  };

  const handleCreate = async (fallbackBot = false): Promise<void> => {
    const res = await createFeishuNoteDoc(scope, targetKey, qc, {
      title: titleInput.trim() || defaultTitle,
      parentToken: parentToken.trim() || undefined,
      fallbackBot,
    });
    if (res.ok) {
      toast.success(res.message, res.doc?.url ? {
        action: {
          label: '打开文档',
          onClick: () => window.open(res.doc!.url, '_blank', 'noopener,noreferrer'),
        },
      } : undefined);
      setRebindMode(false);
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const handleBind = async (): Promise<void> => {
    const check = validateFeishuDocUrl(docUrlInput);
    if (check.ok === false) {
      setUrlError(check.error);
      return;
    }
    setUrlError('');
    const res = await bindFeishuNoteDoc(scope, targetKey, check.url, qc);
    if (res.ok) {
      toast.success(res.message);
      setDocUrlInput('');
      setRebindMode(false);
    } else if (res.timeout) {
      toast.message(res.message);
      setUrlError(res.message);
    } else {
      setUrlError(res.message);
    }
  };

  const handleAppend = async (): Promise<void> => {
    const res = await syncFeishuNoteDoc(scope, targetKey, 'append', qc);
    if (res.ok) {
      toast.success(res.message);
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const handleOverwriteCheck = async (): Promise<void> => {
    const res = await syncFeishuNoteDoc(scope, targetKey, 'overwrite_check', qc);
    if (res.ok) {
      toast.success(res.message);
    } else if (res.timeout) {
      toast.message(res.message);
    } else if (!res.conflict) {
      toast.error(res.message);
    }
  };

  const handleOverwriteForce = async (): Promise<void> => {
    const res = await syncFeishuNoteDoc(scope, targetKey, 'overwrite_force', qc, undefined, conflict?.confirm_token);
    if (res.ok) {
      toast.success(res.message);
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const renderBindForm = (): React.ReactNode => (
    <div className="nf-form" data-testid="note-feishu-bind-form">
      <label className="nf-lbl" htmlFor={`nf-url-${scope}-${targetKey}`}>
        飞书文档或知识库链接
      </label>
      <input
        id={`nf-url-${scope}-${targetKey}`}
        type="url"
        className="nf-input"
        data-testid="note-feishu-url-input"
        placeholder="https://example.feishu.cn/docx/..."
        value={docUrlInput}
        disabled={actionsLocked}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
          setDocUrlInput(e.target.value);
          if (urlError) setUrlError('');
        }}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void handleBind();
          }
        }}
      />
      {urlError ? <div className="nf-err" role="alert">{urlError}</div> : null}
      <div className="nf-hint">只做读取校验与绑定，不会改动原文档内容。</div>
      <div className="nf-row-end">
        {rebindMode ? (
          <button type="button" className="btn sm" onClick={() => setRebindMode(false)}>
            取消
          </button>
        ) : null}
        <button
          type="button"
          className="btn sm pri"
          data-testid="note-feishu-bind-submit"
          disabled={actionsLocked || !docUrlInput.trim()}
          onClick={() => void handleBind()}
        >
          <Link2 strokeWidth={1.6} aria-hidden="true" />
          <span>{entry.feishuBusy ? '校验中…' : '校验并关联'}</span>
        </button>
      </div>
    </div>
  );

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`nr-feishu-btn short is-${statusTone}`}
        data-testid="note-feishu-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        title={
          feishu
            ? diverged
              ? `已关联飞书文档（已分叉，需走全量覆盖校验）：${feishu.doc_title || feishu.doc_token}`
              : `已关联飞书文档：${feishu.doc_title || feishu.doc_token}`
            : '关联或同步到飞书云文档'
        }
        onClick={() => {
          if (open) setOpen(false);
          else openAtTrigger();
        }}
      >
        {conflict || diverged ? (
          <AlertTriangle strokeWidth={1.6} aria-hidden="true" />
        ) : entry.feishuReady === false && !feishu ? (
          <CloudOff strokeWidth={1.6} aria-hidden="true" />
        ) : (
          <Cloud strokeWidth={1.6} aria-hidden="true" />
        )}
        <span>{capsuleText}</span>
      </button>

      {open && pos
        ? createPortal(
            <div
              ref={panelRef}
              className={`nf-pop${mobile ? ' is-mobile' : ''}`}
              role="dialog"
              aria-label="飞书云文档联动"
              data-testid="note-feishu-panel"
              data-note-ui="1"
              style={{ top: pos.top, left: pos.left }}
            >
              <div className="nf-head">
                <span className="nf-title">飞书文档同步</span>
                <button
                  type="button"
                  className="nf-close"
                  aria-label="关闭飞书面板"
                  onClick={() => setOpen(false)}
                >
                  <X strokeWidth={1.6} aria-hidden="true" />
                </button>
              </div>

              {conflict ? (
                <div className="nf-guard" data-testid="note-feishu-conflict" role="alert">
                  <div className="nf-guard-head">
                    <AlertTriangle strokeWidth={1.7} aria-hidden="true" />
                    <span>覆盖前发现改动或评论</span>
                  </div>
                  <p className="nf-guard-msg">{conflict.message}</p>
                  <p className="nf-hint">覆盖前会在本机备份飞书远端正文快照与本地笔记，但飞书文档原有的评论与富媒体块不会保留。</p>
                  <ul className="nf-guard-facts">
                    {conflict.remote_rev !== undefined ? (
                      <li>远端最新修订：v{String(conflict.remote_rev)}</li>
                    ) : null}
                    {conflict.comment_count ? (
                      <li>未解决评论：{conflict.comment_count} 条</li>
                    ) : null}
                    {conflict.rich_blocks?.length ? (
                      <li>受保护富媒体块：{formatRichBlockNames(conflict.rich_blocks)}</li>
                    ) : null}
                  </ul>
                  {entry.feishuError ? (
                    <div className="nf-err" role="alert">{entry.feishuError}</div>
                  ) : null}
                  <div className="nf-guard-acts">
                    <button
                      type="button"
                      className={`btn sm${diverged ? '' : ' pri'}`}
                      data-testid="feishu-conflict-append"
                      disabled={actionsLocked || diverged}
                      title={diverged ? '已同步内容发生改动，与飞书文档已分叉，不能安全追加' : undefined}
                      onClick={() => void handleAppend()}
                    >
                      {diverged ? '安全追加不可用（已分叉）' : '改用安全追加（推荐）'}
                    </button>
                    <button
                      type="button"
                      className="btn sm nf-danger-btn"
                      data-testid="feishu-conflict-force"
                      disabled={actionsLocked}
                      onClick={() => void handleOverwriteForce()}
                    >
                      仍要覆盖飞书文档
                    </button>
                    {feishu?.doc_url ? (
                      <a
                        className="btn sm"
                        data-testid="feishu-conflict-open"
                        href={feishu.doc_url}
                        target="_blank"
                        rel="noreferrer"
                        onClick={() => clearFeishuNoteConflict(scope, targetKey)}
                      >
                        <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                        <span>先去飞书看看</span>
                      </a>
                    ) : (
                      <button
                        type="button"
                        className="btn sm"
                        onClick={() => clearFeishuNoteConflict(scope, targetKey)}
                      >
                        暂不覆盖
                      </button>
                    )}
                  </div>
                </div>
              ) : feishu && !rebindMode ? (
                <div className="nf-linked" data-testid="note-feishu-linked">
                  <div className="nf-doc-row">
                    <div className="nf-doc-info">
                      <div className="nf-doc-name" title={feishu.doc_title || feishu.doc_token}>
                        {feishu.doc_title || '飞书云文档'}
                      </div>
                      <div className="nf-doc-meta">
                        <span>{feishu.doc_type === 'wiki' ? '知识库文档' : '云文档'}</span>
                        {feishu.synced_at ? <span>上次同步 {shortTime(feishu.synced_at)}</span> : null}
                        {feishu.last_revision_id !== undefined ? <span>v{feishu.last_revision_id}</span> : null}
                      </div>
                    </div>
                    <a
                      className="nf-open-link"
                      href={feishu.doc_url}
                      target="_blank"
                      rel="noreferrer"
                      aria-label="在飞书打开文档"
                      title="在飞书打开文档"
                    >
                      <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                    </a>
                  </div>

                  {diverged ? (
                    <div className="nf-diverged" role="alert" data-testid="note-feishu-diverged">
                      <div className="nf-diverged-head">
                        <AlertTriangle strokeWidth={1.7} aria-hidden="true" />
                        <span>已同步内容与飞书文档已分叉</span>
                      </div>
                      <p className="nf-diverged-tx">
                        本地已同步条目有修改、删除或上方插入，不能继续安全追加。请改用全量覆盖校验重新对齐。
                      </p>
                    </div>
                  ) : null}

                  {entry.feishuError ? (
                    <div className="nf-err" role="alert">{entry.feishuError}</div>
                  ) : null}

                  <div className="nf-sync-acts">
                    {diverged ? (
                      <>
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-feishu-overwrite-btn"
                          disabled={actionsLocked}
                          onClick={() => void handleOverwriteCheck()}
                        >
                          <Upload strokeWidth={1.6} aria-hidden="true" />
                          <span>{entry.feishuBusy ? '正在校验…' : '全量覆盖校验并同步…'}</span>
                        </button>
                        <div className="nf-sub-acts">
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-append-btn"
                            disabled
                            title="已同步条目发生改动，与飞书文档已分叉，请先走全量覆盖校验"
                            onClick={() => void handleAppend()}
                          >
                            安全追加不可用
                          </button>
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-rebind-btn"
                            disabled={actionsLocked}
                            onClick={() => setRebindMode(true)}
                          >
                            更换文档
                          </button>
                        </div>
                        <div className="nf-hint">
                          全量覆盖前会强制校验远端版本、评论与富媒体块，并在本机备份远端正文快照与本地笔记。
                        </div>
                      </>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-feishu-append-btn"
                          disabled={actionsLocked}
                          onClick={() => void handleAppend()}
                        >
                          <Upload strokeWidth={1.6} aria-hidden="true" />
                          <span>
                            {entry.feishuBusy
                              ? '正在追加…'
                              : pendingCount > 0
                                ? `安全追加新条目（${pendingCount}）`
                                : '安全追加新条目'}
                          </span>
                        </button>
                        <div className="nf-sub-acts">
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-overwrite-btn"
                            disabled={actionsLocked}
                            onClick={() => void handleOverwriteCheck()}
                          >
                            全量覆盖同步…
                          </button>
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-rebind-btn"
                            disabled={actionsLocked}
                            onClick={() => setRebindMode(true)}
                          >
                            更换文档
                          </button>
                        </div>
                        <div className="nf-hint">
                          默认只在文档末尾追加新增条目，不会误伤你在飞书里的批注与排版；全量覆盖前会强制校验版本与评论，并备份远端正文快照与本地笔记。
                        </div>
                      </>
                    )}
                  </div>
                </div>
              ) : feishu && rebindMode ? (
                renderBindForm()
              ) : entry.feishuReady === false ? (
                <div className="nf-unauth" data-testid="note-feishu-unauth">
                  <p className="nf-unauth-tx">
                    本机尚未登录飞书用户态，暂不能直接读写你的云空间文档；本地 Markdown 笔记仍会自动保存在本机。
                  </p>
                  <div className="nf-cmd-box">
                    <code className="nf-cmd">{loginCmd}</code>
                    <button
                      type="button"
                      className="nf-copy-btn"
                      data-testid="note-feishu-copy-cmd"
                      onClick={handleCopyCmd}
                      aria-label="复制登录命令"
                    >
                      {copiedCmd ? <Check strokeWidth={1.7} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
                      <span>{copiedCmd ? '已复制' : '复制'}</span>
                    </button>
                  </div>
                  <div className="nf-row-between">
                    <button
                      type="button"
                      className="btn sm"
                      data-testid="note-feishu-recheck"
                      disabled={entry.loading}
                      onClick={() => void handleRecheck()}
                    >
                      <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                      <span>重新检测</span>
                    </button>
                    <button
                      type="button"
                      className="btn sm"
                      data-testid="note-feishu-fallback-bot"
                      disabled={actionsLocked || !entry.markdown.trim()}
                      onClick={() => void handleCreate(true)}
                    >
                      <span>单次导出机器人副本</span>
                    </button>
                  </div>
                  {entry.lastExportedCopy ? (
                    <div className="nf-export-res">
                      <span>已导出副本：</span>
                      <a href={entry.lastExportedCopy.url} target="_blank" rel="noreferrer">
                        {entry.lastExportedCopy.title}
                      </a>
                    </div>
                  ) : null}
                  {entry.feishuError ? <div className="nf-err" role="alert">{entry.feishuError}</div> : null}
                </div>
              ) : (
                <div className="nf-setup" data-testid="note-feishu-setup">
                  <div className="nf-tabs" role="tablist" aria-label="飞书文档连接方式">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'create'}
                      className={`nf-tab${tab === 'create' ? ' is-on' : ''}`}
                      data-testid="note-feishu-tab-create"
                      onClick={() => setTab('create')}
                    >
                      一键创建并关联
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'bind'}
                      className={`nf-tab${tab === 'bind' ? ' is-on' : ''}`}
                      data-testid="note-feishu-tab-bind"
                      onClick={() => setTab('bind')}
                    >
                      关联已有文档
                    </button>
                  </div>

                  {tab === 'create' ? (
                    <div className="nf-form" data-testid="note-feishu-create-form">
                      <label className="nf-lbl" htmlFor={`nf-ttl-${scope}-${targetKey}`}>
                        文档标题
                      </label>
                      <input
                        id={`nf-ttl-${scope}-${targetKey}`}
                        type="text"
                        className="nf-input"
                        data-testid="note-feishu-title-input"
                        maxLength={100}
                        value={titleInput}
                        disabled={actionsLocked}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTitleInput(e.target.value)}
                      />
                      <button
                        type="button"
                        className="nf-opt-toggle"
                        onClick={() => setShowParent((v: boolean) => !v)}
                      >
                        {showParent ? '收起目标目录选项' : '指定文件夹或知识库节点（可选）'}
                      </button>
                      {showParent ? (
                        <input
                          type="text"
                          className="nf-input"
                          placeholder="留空默认创建在「我的空间」"
                          value={parentToken}
                          disabled={actionsLocked}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setParentToken(e.target.value)}
                        />
                      ) : null}
                      {entry.feishuError ? <div className="nf-err" role="alert">{entry.feishuError}</div> : null}
                      <div className="nf-row-end">
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-feishu-create-submit"
                          disabled={actionsLocked}
                          onClick={() => void handleCreate(false)}
                        >
                          <FilePlus2 strokeWidth={1.6} aria-hidden="true" />
                          <span>{entry.feishuBusy ? '创建中…' : '创建并关联'}</span>
                        </button>
                      </div>
                    </div>
                  ) : (
                    renderBindForm()
                  )}
                </div>
              )}
            </div>,
            portalRoot(),
          )
        : null}
    </>
  );
};
