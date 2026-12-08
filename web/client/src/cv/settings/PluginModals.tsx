/**
 * 插件中心统一弹窗组：
 * 1. PluginPreviewModal：两段式安装/升级预检确认（权限、新增权限高亮、改名警告、非官方风险勾选、10 分钟倒计时）+ 6 步进度；
 * 2. PluginAuthDialog：统一登录（扫码 + 12 倍 PNG 保存、六位数字验证码、设备授权链接二维码、外部校验），几份凭证按顺序一次走完，
 *    会话逻辑在 ../pluginAuth.ts（父页面重渲染不重新发起、15 秒没回应停下、关弹窗取消后端会话）；
 * 3. PluginSecretModal：写后不回显密钥弹窗（恒空输入 + 两步清除）；
 * 4. PluginRollbackModal / PluginUninstallModal：单步回滚与卸载必清密钥确认弹窗。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  Info,
  KeyRound,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import type {
  PluginActiveOp,
  PluginAuthChallenge,
  PluginAuthField,
  PluginPreviewResult,
  PluginSecretMeta,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { toast } from 'sonner';
import {
  PLUGIN_STEP_LABEL,
  exportQrPngDataUrl,
  formatPluginPublisher,
  formatPluginVersion,
  qrPathFromRows,
  safeHttpsUrl,
} from '../plugins';
import { PluginAuthSession, type AuthProblem, type AuthSend, type AuthStep, type AuthView } from '../pluginAuth';
import { sendOp } from '../sendOp';
import { portalRoot } from '../useFloatingPop';

function formatCountdown(sec: number): string {
  const s: number = Math.max(0, Math.floor(sec));
  const m: number = Math.floor(s / 60);
  const r: number = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/* ==================== 1. 安装 / 升级两段式预检 + 6 步进度弹窗 ==================== */

export const PluginPreviewModal: React.FC<{
  open: boolean;
  mode: 'install' | 'upgrade';
  pluginId: string;
  pluginName: string;
  currentVersion?: string;
  targetVersion?: string;
  marketId?: string;
  activeOp?: PluginActiveOp;
  onClose: () => void;
  onCommittedDone: (info: { pluginId: string; openAuth: boolean }) => void;
}> = ({
  open,
  mode,
  pluginId,
  pluginName,
  currentVersion,
  targetVersion,
  marketId,
  activeOp,
  onClose,
  onCommittedDone,
}) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [stage, setStage] = useState<'loading' | 'confirm' | 'progress' | 'error'>('loading');
  const [preview, setPreview] = useState<PluginPreviewResult | null>(null);
  const [err, setErr] = useState<string>('');
  const [riskChecked, setRiskChecked] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [opRunId, setOpRunId] = useState<string>('');
  const [nowSec, setNowSec] = useState<number>(() => Math.floor(Date.now() / 1000));
  const previewRef = useRef<PluginPreviewResult | null>(null);
  const handledRunRef = useRef<string>('');

  const runPreview = useCallback(async (): Promise<void> => {
    setStage('loading');
    setErr('');
    setRiskChecked(false);
    setPreview(null);
    previewRef.current = null;
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'preview',
          plugin_id: pluginId,
          ...(marketId ? { market_id: marketId } : {}),
          ...(targetVersion ? { version: targetVersion } : {}),
        },
      },
      qc,
      undefined,
      undefined,
      30_000,
    );
    if (res.phase !== 'done' || !res.data) {
      setErr(res.message || '预检没通过，请稍后再试');
      setStage('error');
      return;
    }
    const data = res.data as Partial<PluginPreviewResult>;
    if (!data.preview_id) {
      setErr('预检回执缺少有效信息，请重试');
      setStage('error');
      return;
    }
    const normalized: PluginPreviewResult = {
      ...(data as PluginPreviewResult),
      permissions: Array.isArray(data.permissions) ? data.permissions : [],
      added_permissions: Array.isArray(data.added_permissions) ? data.added_permissions : undefined,
      warnings: Array.isArray(data.warnings) ? data.warnings : undefined,
    };
    previewRef.current = normalized;
    setPreview(normalized);
    setNowSec(Math.floor(Date.now() / 1000));
    setStage('confirm');
  }, [pluginId, marketId, targetVersion, qc]);

  useEffect(() => {
    if (!open) return undefined;
    setOpRunId('');
    handledRunRef.current = '';
    void runPreview();
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !submitting) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, runPreview, submitting, onClose]);

  useEffect(() => {
    if (!open || stage !== 'confirm' || !preview?.expires_at) return undefined;
    const id: number = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [open, stage, preview?.expires_at]);

  // 监听正在进行的安装/升级操作，落定后收口并按 op.next === 'auth' 衔接登录
  const liveOp: PluginActiveOp | undefined = useMemo(() => {
    if (!activeOp) return undefined;
    if (opRunId && activeOp.op_run_id !== opRunId && activeOp.plugin_id !== pluginId) return undefined;
    return activeOp;
  }, [activeOp, opRunId, pluginId]);

  useEffect(() => {
    if (stage !== 'progress' || !liveOp) return;
    if (liveOp.state === 'succeeded' && handledRunRef.current !== liveOp.op_run_id) {
      handledRunRef.current = liveOp.op_run_id;
      toast.success(mode === 'upgrade' ? `已升级 ${pluginName}` : `已安装 ${pluginName}`);
      onCommittedDone({ pluginId, openAuth: liveOp.next === 'auth' });
    }
  }, [stage, liveOp, mode, pluginId, pluginName, onCommittedDone]);

  const cancelAndClose = (): void => {
    const prev: PluginPreviewResult | null = previewRef.current;
    if (stage === 'confirm' && prev?.preview_id) {
      void sendOp(
        {
          op_id: newOpId(),
          kind: 'plugin_op',
          payload: { action: 'preview_cancel', preview_id: prev.preview_id, plugin_id: pluginId },
        },
        qc,
      );
    }
    onClose();
  };

  const commitInstall = async (): Promise<void> => {
    if (!preview || submitting) return;
    setSubmitting(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: mode,
          plugin_id: pluginId,
          preview_id: preview.preview_id,
          permissions_digest: preview.permissions_digest,
          ...(preview.unofficial_risk ? { accept_unofficial_risk: riskChecked } : {}),
        },
      },
      qc,
      undefined,
      undefined,
      30_000,
    );
    setSubmitting(false);
    if (res.phase !== 'done') {
      setErr(res.message || '安装请求没受理，请重试');
      return;
    }
    const payload = res.data as { op_run_id?: string; next?: 'auth' } | undefined;
    setOpRunId(payload?.op_run_id ?? '');
    setStage('progress');
  };

  if (!open) return null;

  const leftSec: number = preview?.expires_at ? Math.max(0, preview.expires_at - nowSec) : 600;
  const expired: boolean = Boolean(preview?.expires_at && leftSec <= 0);
  const needsRiskAck: boolean = Boolean(preview?.unofficial_risk);
  const hasAddedPerms: boolean = Boolean(preview?.added_permissions?.length);
  const shortSha: string = preview?.sha256 ? preview.sha256.slice(0, 12) : '';
  const versionLine: string = mode === 'upgrade' && currentVersion && preview?.version
    ? `${formatPluginVersion(currentVersion)} → ${formatPluginVersion(preview.version)}`
    : preview?.version
      ? formatPluginVersion(preview.version)
      : targetVersion
        ? formatPluginVersion(targetVersion)
        : '';

  const fallbackSteps: PluginActiveOp['steps'] = [
    { key: 'download', state: 'running' },
    { key: 'verify', state: 'pending' },
    { key: 'unpack', state: 'pending' },
    { key: 'check', state: 'pending' },
    { key: 'install', state: 'pending' },
    { key: 'start', state: 'pending' },
  ];
  const progressSteps = liveOp?.steps?.length ? liveOp.steps : fallbackSteps;
  const doneCount: number = progressSteps.filter((s) => s.state === 'done' || s.state === 'skipped').length;
  const pct: number = Math.round((doneCount / Math.max(1, progressSteps.length)) * 100);

  const modal = (
    <div
      className={desktop ? 'plg-modal-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget && !submitting) cancelAndClose();
      }}
    >
      <section
        className={desktop ? 'plg-modal' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label={mode === 'upgrade' ? `升级 ${pluginName}` : `安装 ${pluginName}`}
        data-testid="plugin-preview-modal"
      >
        <header className="plg-modal-hd">
          <div>
            <h3>{mode === 'upgrade' ? `确认升级 · ${pluginName}` : `确认安装 · ${pluginName}`}</h3>
            <p>
              {[versionLine, preview?.source_name, preview?.publisher ? formatPluginPublisher(preview.publisher) : ''].filter(Boolean).join(' · ') || '安装前先核对哈希与权限'}
            </p>
          </div>
          <button type="button" className="plg-ico-close" aria-label="关闭弹窗" onClick={cancelAndClose}>
            <X aria-hidden="true" />
          </button>
        </header>

        <div className="plg-modal-bd">
          {stage === 'loading' ? (
            <div className="plg-center-box" role="status">
              <Loader2 className="plg-spin" aria-hidden="true" />
              <span>正在下载预检信息并校验包哈希…</span>
            </div>
          ) : stage === 'error' ? (
            <div className="plg-notice fail" role="alert">
              <AlertTriangle aria-hidden="true" />
              <span>{err}</span>
            </div>
          ) : stage === 'confirm' && preview ? (
            <>
              <div className="plg-sha-row">
                <span className="plg-sha-lbl">SHA-256 指纹</span>
                <code className="mono plg-sha-code">{shortSha || '未提供'}</code>
                {preview.sha256 ? (
                  <button
                    type="button"
                    className="plg-link-btn"
                    onClick={() => {
                      void navigator.clipboard.writeText(preview.sha256).then(
                        () => toast.success('已复制完整 SHA-256 指纹'),
                        () => toast.error('复制没成功'),
                      );
                    }}
                  >
                    <Copy aria-hidden="true" />
                    <span>复制</span>
                  </button>
                ) : null}
                <span className={`plg-countdown short${expired ? ' bad' : ''}`}>
                  {expired ? '预检已过期' : `有效 ${formatCountdown(leftSec)}`}
                </span>
              </div>

              {preview.rename_from ? (
                <div className="plg-notice warn" data-testid="preview-rename-warn">
                  <AlertTriangle aria-hidden="true" />
                  <span>
                    插件标识变更：<code className="mono">{preview.rename_from}</code> → <code className="mono">{pluginId}</code>，确认来源可信后再继续。
                  </span>
                </div>
              ) : null}

              {hasAddedPerms ? (
                <div className="plg-warn-card" data-testid="preview-added-perms">
                  <div className="plg-warn-card-h">本次升级新增权限</div>
                  <div className="plg-perm-list">
                    {(preview.added_permissions ?? []).map((p) => (
                      <div key={p.key} className="plg-perm-row">
                        <ShieldAlert aria-hidden="true" />
                        <div>
                          <div className="plg-perm-t">{p.title}</div>
                          <div className="plg-perm-d">{p.detail}</div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              {preview.unofficial_risk ? (
                <div className="plg-risk-card" data-testid="preview-unofficial-risk">
                  <div className="plg-risk-h">
                    <AlertTriangle aria-hidden="true" />
                    <span>非官方协议与安全边界提醒</span>
                  </div>
                  <p>{preview.unofficial_risk}</p>
                  <p className="plg-risk-sub">
                    Covey 插件不启用系统强沙箱，以独立进程监管和本机 0600 加密存放凭据兜底。
                  </p>
                  <label className="plg-check-row">
                    <input
                      type="checkbox"
                      checked={riskChecked}
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => setRiskChecked(e.target.checked)}
                    />
                    <span>我已了解上述风险，继续{mode === 'upgrade' ? '升级' : '安装'}</span>
                  </label>
                </div>
              ) : (
                <div className="plg-notice neutral" data-testid="preview-runtime-boundary">
                  {preview.runtime_kind === 'declarative' ? <Info aria-hidden="true" /> : <ShieldCheck aria-hidden="true" />}
                  <span>
                    {preview.runtime_kind === 'declarative'
                      ? '运行边界：按需生效的轻量对话工具，不常驻后台进程；仅在对话需要时提供工具说明或受限本地能力。'
                      : '安全边界：Covey 插件不启用系统强沙箱，以独立进程隔离监管，密钥与登录态使用本机 0600 加密存放。'}
                  </span>
                </div>
              )}

              <div className="plg-sec-mini">
                <div className="plg-sec-mini-h">它可以做什么（权限清单）</div>
                <div className="plg-card-box">
                  {(Array.isArray(preview.permissions) ? preview.permissions : []).length ? (
                    (preview.permissions ?? []).map((p) => (
                      <div key={p.key} className="plg-perm-row">
                        <ShieldCheck aria-hidden="true" />
                        <div>
                          <div className="plg-perm-t">{p.title}</div>
                          <div className="plg-perm-d">{p.detail}</div>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="plg-perm-row">
                      <ShieldCheck aria-hidden="true" />
                      <div className="plg-perm-d">未声明额外网络或系统权限</div>
                    </div>
                  )}
                </div>
              </div>

              {preview.warnings?.length ? (
                <div className="plg-notice neutral">
                  <AlertTriangle aria-hidden="true" />
                  <span>{preview.warnings.join('；')}</span>
                </div>
              ) : null}

              {err ? (
                <div className="plg-notice fail" role="alert">
                  <span>{err}</span>
                </div>
              ) : null}
            </>
          ) : (
            <div data-testid="plugin-install-progress">
              <div className="plg-op-head">
                <span>
                  {liveOp?.state === 'failed'
                    ? '安装过程出错，可点下方重试'
                    : liveOp?.state === 'canceled'
                      ? '已取消安装'
                      : '正在按步骤落位安装…'}
                </span>
                <span className="mono">{pct}%</span>
              </div>
              <div className="plg-op-bar">
                <i style={{ width: `${pct}%` }} />
              </div>
              <div className="plg-op-steps">
                {progressSteps.map((st) => (
                  <div key={st.key} className={`plg-op-step ${st.state}`}>
                    <span className="plg-op-ico" aria-hidden="true">
                      {st.state === 'done' ? <Check /> : st.state === 'running' ? <Loader2 className="plg-spin" /> : st.state === 'failed' ? <X /> : <i />}
                    </span>
                    <span className="plg-op-name">{PLUGIN_STEP_LABEL[st.key] ?? st.key}</span>
                    <span className="plg-op-meta">
                      {st.cached
                        ? '命中缓存'
                        : st.done_bytes !== undefined && st.total_bytes
                          ? `${formatBytes(st.done_bytes)} / ${formatBytes(st.total_bytes)}`
                          : st.error || ''}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        <footer className="plg-modal-ft">
          {stage === 'error' ? (
            <>
              <button type="button" className="btn" onClick={onClose}>关闭</button>
              <button type="button" className="btn pri" onClick={() => void runPreview()}>重新预检</button>
            </>
          ) : stage === 'confirm' ? (
            <>
              <button type="button" className="btn" disabled={submitting} onClick={cancelAndClose}>取消</button>
              {expired ? (
                <button type="button" className="btn pri" onClick={() => void runPreview()}>重新预检</button>
              ) : (
                <button
                  type="button"
                  className="btn pri"
                  disabled={submitting || (needsRiskAck && !riskChecked)}
                  data-testid="plugin-preview-confirm"
                  onClick={() => void commitInstall()}
                >
                  {submitting
                    ? '提交中…'
                    : mode === 'upgrade' && hasAddedPerms
                      ? '同意新权限并升级'
                      : mode === 'upgrade'
                        ? '确认升级'
                        : '确认安装'}
                </button>
              )}
            </>
          ) : stage === 'progress' ? (
            <>
              {liveOp?.state === 'failed' ? (
                <>
                  <button type="button" className="btn" onClick={onClose}>关闭</button>
                  <button type="button" className="btn pri" onClick={() => void runPreview()}>重试预检</button>
                </>
              ) : (
                <button type="button" className="btn" onClick={onClose}>放到后台继续</button>
              )}
            </>
          ) : (
            <button type="button" className="btn" onClick={onClose}>取消</button>
          )}
        </footer>
      </section>
    </div>
  );

  return createPortal(modal, portalRoot());
};

/* ==================== 2. 统一登录弹窗：扫码 / 数字验证码 / 设备授权 / 外部校验，几份凭证一次走完 ==================== */

const AUTH_PROBLEM_TESTID = 'auth-problem';

export const PluginAuthDialog: React.FC<{
  open: boolean;
  pluginId: string;
  pluginName: string;
  /** 按顺序要走的几步（插件声明的几份凭证）；空数组时走插件唯一的那份 */
  steps: readonly AuthStep[];
  /** 清单声明了数字验证码步骤时，扫码页上画“扫码 › 验证码”两步条 */
  supportsPin?: boolean;
  onClose: () => void;
  onSuccess: (account?: string) => void;
  onOpenLogs?: () => void;
}> = ({ open, pluginId, pluginName, steps, supportsPin = false, onClose, onSuccess, onOpenLogs }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [view, setView] = useState<AuthView | null>(null);
  const [pinDigits, setPinDigits] = useState<string[]>(['', '', '', '', '', '']);
  const [fieldVals, setFieldVals] = useState<Record<string, string>>({});
  const [nowSec, setNowSec] = useState<number>(() => Math.floor(Date.now() / 1000));
  const pinRefs = useRef<Array<HTMLInputElement | null>>([]);
  const sessionRef = useRef<PluginAuthSession | null>(null);

  // 父页面每次渲染都会传新的回调：只放进 ref，effect 不依赖它们，否则一刷新就作废手上的登录重新发起
  const latest = useRef({ onClose, onSuccess, pluginName, qc, steps });
  latest.current = { onClose, onSuccess, pluginName, qc, steps };
  const stepsKey: string = steps.map((st: AuthStep) => st.trackId ?? '').join(',');

  useEffect(() => {
    if (!open) return undefined;
    const send: AuthSend = (payload, timeoutMs, aborted) => sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload },
      latest.current.qc,
      undefined,
      aborted,
      timeoutMs,
    );
    const session = new PluginAuthSession(pluginId, latest.current.steps.length ? latest.current.steps : [{}], send, {
      onChange: setView,
      onDone: (account: string) => {
        toast.success(account ? `已登录：${account}` : `${latest.current.pluginName} 已登录`);
        latest.current.onSuccess(account || undefined);
      },
    });
    sessionRef.current = session;
    setPinDigits(['', '', '', '', '', '']);
    setFieldVals({});
    session.start();
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') latest.current.onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      session.close();
      sessionRef.current = null;
      setView(null);
    };
  }, [open, pluginId, stepsKey]);

  const challenge: PluginAuthChallenge | null = view?.challenge ?? null;

  useEffect(() => {
    if (!open || !challenge?.expires_at) return undefined;
    const id: number = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [open, challenge?.expires_at]);

  const isPinStep: boolean = Boolean(
    challenge && (challenge.status === 'need_verifycode' || (challenge.kind === 'fields' && challenge.mode === 'pin')),
  );

  useEffect(() => {
    if (isPinStep) {
      window.setTimeout(() => pinRefs.current[0]?.focus(), 40);
    }
  }, [isPinStep]);

  const restart = (): void => {
    setPinDigits(['', '', '', '', '', '']);
    setFieldVals({});
    sessionRef.current?.start();
  };

  const handlePinChange = (index: number, raw: string): void => {
    const digits: string = raw.replace(/\D/gu, '');
    if (!digits) {
      setPinDigits((prev: string[]) => prev.map((d: string, i: number) => (i === index ? '' : d)));
      return;
    }
    if (digits.length > 1) {
      const next: string[] = [...pinDigits];
      for (let i = 0; i < digits.length && index + i < 6; i += 1) {
        next[index + i] = digits[i];
      }
      setPinDigits(next);
      const focusIdx: number = Math.min(5, index + digits.length);
      pinRefs.current[focusIdx]?.focus();
      return;
    }
    const next: string[] = pinDigits.map((d: string, i: number) => (i === index ? digits : d));
    setPinDigits(next);
    if (index < 5) pinRefs.current[index + 1]?.focus();
  };

  const handlePinKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>): void => {
    if (e.key === 'Backspace' && !pinDigits[index] && index > 0) {
      pinRefs.current[index - 1]?.focus();
    } else if (e.key === 'ArrowLeft' && index > 0) {
      pinRefs.current[index - 1]?.focus();
    } else if (e.key === 'ArrowRight' && index < 5) {
      pinRefs.current[index + 1]?.focus();
    }
  };

  const saveQrPng = (): void => {
    if (!challenge?.qr?.rows?.length) return;
    const dataUrl: string | null = exportQrPngDataUrl(challenge.qr.rows, 12, 2);
    if (!dataUrl) {
      toast.error('当前浏览器不支持导出图片');
      return;
    }
    const a: HTMLAnchorElement = document.createElement('a');
    a.href = dataUrl;
    a.download = `${pluginName}-登录二维码.png`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast.success('已保存二维码 PNG，可从相册识别扫码');
  };

  const copyText = (text: string, done: string): void => {
    void navigator.clipboard.writeText(text).then(
      () => toast.success(done),
      () => toast.error('复制没成功'),
    );
  };

  const qrSvg = useMemo(() => (challenge?.qr?.rows?.length ? qrPathFromRows(challenge.qr.rows, 2) : null), [challenge?.qr?.rows]);

  if (!open) return null;

  const phase = view?.phase ?? 'preparing';
  const problem: AuthProblem | null = view?.problem ?? null;
  const submitting: boolean = phase === 'submitting';
  const pinCode: string = pinDigits.join('');
  const leftSec: number = challenge?.expires_at ? Math.max(0, challenge.expires_at - nowSec) : 0;
  const deviceHref: string | null = safeHttpsUrl(challenge?.device_code?.verify_url);
  const verifyHref: string | null = safeHttpsUrl(challenge?.verify_url);
  const problemHref: string | null = safeHttpsUrl(problem?.actionUrl);
  const isErr14: boolean = phase === 'failed' && challenge?.error_code === '-14';
  const isQr: boolean = Boolean(challenge && challenge.kind === 'qr' && !isPinStep && phase !== 'failed');
  const showPinStepper: boolean = supportsPin && (isQr || isPinStep) && phase !== 'failed';
  const stepCount: number = view?.stepCount ?? Math.max(1, steps.length);
  const stepIndex: number = view?.stepIndex ?? 0;
  const stepTitle: string = challenge?.title || view?.step.label || '';
  const subtitle: string = stepCount > 1
    ? `第 ${stepIndex + 1} 步，共 ${stepCount} 步${stepTitle ? ` · ${stepTitle}` : ''}`
    : (challenge?.title || (challenge?.kind === 'device_code' ? '在浏览器里点一下授权' : '用手机扫码或按步骤登录'));
  const countdown: React.ReactNode = challenge?.expires_at ? (
    <div className="plg-auth-hint">
      有效期剩余 {formatCountdown(leftSec)}
      {challenge.renew_count ? ` · 已自动续期 ${challenge.renew_count} 次` : ''}
    </div>
  ) : null;

  let body: React.ReactNode;
  if (phase === 'preparing') {
    body = (
      <div className="plg-center-box" role="status">
        <Loader2 className="plg-spin" aria-hidden="true" />
        <span>{stepCount > 1 && stepIndex > 0 ? '上一步好了，正在接着准备下一步…' : '正在准备登录…'}</span>
      </div>
    );
  } else if (isErr14) {
    body = (
      <div className="plg-notice warn" role="alert" data-testid="auth-errcode-14">
        <AlertTriangle aria-hidden="true" />
        <span>
          微信会话已被其他设备重绑或手机端取消授权（errcode: -14）。本机已自动清理失效会话并保留你的配置，点下方重新扫码即可。
        </span>
      </div>
    );
  } else if (phase === 'failed' && problem) {
    body = (
      <div className="plg-auth-problem-wrap">
        <div className={`plg-notice ${problem.kind === 'locked' ? 'fail' : 'warn'}`} role="alert" data-testid={AUTH_PROBLEM_TESTID} data-kind={problem.kind}>
          {problem.kind === 'locked' ? <Lock aria-hidden="true" /> : <AlertTriangle aria-hidden="true" />}
          <div className="plg-auth-problem">
            <strong>{problem.title}</strong>
            {problem.hint ? <span>{problem.hint}</span> : null}
          </div>
        </div>
        {problem.detail ? (
          <details className="plg-auth-detail" data-testid="auth-problem-detail">
            <summary>查看详情</summary>
            <pre className="mono">{problem.detail}</pre>
          </details>
        ) : null}
      </div>
    );
  } else if (isPinStep) {
    body = (
      <div className="plg-pin-box" data-testid="auth-pin-step">
        <p className="plg-auth-desc">
          {challenge?.message || '请输入手机上显示的 6 位数字验证码'}
        </p>
        <div className="plg-pin-row" role="group" aria-label="6 位数字验证码">
          {pinDigits.map((digit: string, idx: number) => (
            <input
              key={idx}
              ref={(el: HTMLInputElement | null) => { pinRefs.current[idx] = el; }}
              type="text"
              inputMode="numeric"
              autoComplete={idx === 0 ? 'one-time-code' : 'off'}
              maxLength={6}
              className="plg-pin-cell"
              aria-label={`验证码第 ${idx + 1} 位`}
              data-testid={`auth-pin-cell-${idx}`}
              value={digit}
              disabled={submitting}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => handlePinChange(idx, e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => handlePinKeyDown(idx, e)}
            />
          ))}
        </div>
        {typeof challenge?.remaining_attempts === 'number' ? (
          <p className="plg-auth-hint">还可尝试 {challenge.remaining_attempts} 次</p>
        ) : null}
        {view?.inlineError ? <div className="plg-notice fail" role="alert"><span>{view.inlineError}</span></div> : null}
      </div>
    );
  } else if ((isQr || challenge?.kind === 'device_code') && qrSvg) {
    const isDevice: boolean = challenge?.kind === 'device_code';
    body = (
      <div className="plg-qr-wrap" data-testid={isDevice ? 'auth-device-step' : 'auth-qr-step'}>
        <div className="plg-qr-box">
          <svg
            viewBox={`0 0 ${qrSvg.viewBox} ${qrSvg.viewBox}`}
            shapeRendering="crispEdges"
            role="img"
            aria-label={isDevice ? '授权链接二维码' : '登录二维码'}
          >
            <rect width={qrSvg.viewBox} height={qrSvg.viewBox} fill="#FFFFFF" />
            <path d={qrSvg.d} fill="#111111" />
          </svg>
        </div>
        {isDevice ? (
          <>
            <p className="plg-auth-status">
              {challenge?.external_hint || challenge?.message || '用手机扫码，或在这台电脑的浏览器里打开授权页，点一下同意'}
            </p>
            {challenge?.device_code?.user_code ? (
              <div className="plg-device-code">
                <span>授权码</span>
                <code className="mono">{challenge.device_code.user_code}</code>
                <button type="button" className="btn sm" onClick={() => copyText(challenge.device_code?.user_code ?? '', '已复制授权码')}>
                  <Copy aria-hidden="true" />
                  <span>复制</span>
                </button>
              </div>
            ) : null}
            {countdown}
            <div className="plg-qr-actions">
              {deviceHref ? (
                <a href={deviceHref} target="_blank" rel="noopener noreferrer" className="btn sm pri" data-testid="auth-device-open">
                  <ExternalLink aria-hidden="true" />
                  <span>在浏览器打开</span>
                </a>
              ) : null}
              {deviceHref ? (
                <button type="button" className="btn sm" onClick={() => copyText(deviceHref, '已复制授权链接')}>
                  <Copy aria-hidden="true" />
                  <span>复制链接</span>
                </button>
              ) : null}
            </div>
          </>
        ) : (
          <>
            <div className={`plg-auth-status${challenge?.status === 'scanned' ? ' ok' : ''}`}>
              {challenge?.status === 'scanned' ? (
                <>
                  <CheckCircle2 aria-hidden="true" />
                  <span>手机已扫码，请在手机上点确认</span>
                </>
              ) : (
                <span>{challenge?.message || '请用手机扫描上方二维码'}</span>
              )}
            </div>
            {countdown}
            <div className="plg-qr-actions">
              <button type="button" className="btn sm" data-testid="auth-save-png" onClick={saveQrPng}>
                <Download aria-hidden="true" />
                <span>保存二维码（PNG）</span>
              </button>
              <button type="button" className="btn sm" onClick={restart}>
                <RefreshCw aria-hidden="true" />
                <span>刷新</span>
              </button>
            </div>
          </>
        )}
      </div>
    );
  } else if (challenge?.kind === 'external_verify') {
    body = (
      <div className="plg-device-box">
        <p className="plg-auth-desc">{challenge.external_hint || challenge.message || '请在个人设备上完成安全校验后点下方按钮继续'}</p>
        {verifyHref ? (
          <a href={verifyHref} target="_blank" rel="noopener noreferrer" className="btn">
            <span>打开校验页面</span>
            <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
      </div>
    );
  } else if (challenge?.kind === 'fields') {
    body = (
      <form
        id="plg-auth-fields-form"
        className="plg-fields-form"
        onSubmit={(e: React.FormEvent) => {
          e.preventDefault();
          void sessionRef.current?.submit({ fields: fieldVals });
        }}
      >
        {challenge.message ? <p className="plg-auth-desc">{challenge.message}</p> : null}
        {(challenge.fields ?? []).map((f: PluginAuthField) => (
          <label key={f.name} className="plg-field-lbl">
            <span>{f.label}</span>
            <input
              type={f.kind === 'password' ? 'password' : 'text'}
              className="plg-input full"
              placeholder={f.placeholder}
              required={f.required}
              value={fieldVals[f.name] ?? ''}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                setFieldVals((prev) => ({ ...prev, [f.name]: e.target.value }))
              }
            />
          </label>
        ))}
        {view?.inlineError ? <div className="plg-notice fail" role="alert"><span>{view.inlineError}</span></div> : null}
      </form>
    );
  } else {
    body = (
      <div className="plg-notice neutral">
        <span>{challenge?.message || '等待手机端确认…'}</span>
      </div>
    );
  }

  let footer: React.ReactNode;
  if (phase === 'failed') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>关闭</button>
        {problem?.showLogs && onOpenLogs ? (
          <button type="button" className="btn" data-testid="auth-open-logs" onClick={onOpenLogs}>查看日志</button>
        ) : null}
        {problemHref ? (
          <a href={problemHref} target="_blank" rel="noopener noreferrer" className="btn">
            <span>打开授权页</span>
            <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        <button type="button" className="btn pri" data-testid="auth-retry" onClick={restart}>
          {isErr14 ? '重新扫码' : (problem?.retryLabel || '重试')}
        </button>
      </>
    );
  } else if (isPinStep) {
    footer = (
      <>
        <button type="button" className="btn" disabled={submitting} onClick={restart}>
          重新扫码
        </button>
        <button
          type="button"
          className="btn pri"
          disabled={submitting || pinCode.length < 6}
          data-testid="auth-pin-submit"
          onClick={() => void sessionRef.current?.submit({ pin: pinCode })}
        >
          {submitting ? '核验中…' : '提交验证码'}
        </button>
      </>
    );
  } else if (challenge?.kind === 'fields') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>取消</button>
        <button type="submit" form="plg-auth-fields-form" className="btn pri" disabled={submitting}>
          {submitting ? '提交中…' : '提交登录'}
        </button>
      </>
    );
  } else if (challenge?.kind === 'external_verify') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>取消</button>
        <button type="button" className="btn pri" onClick={() => sessionRef.current?.checkNow()}>
          我已做完校验
        </button>
      </>
    );
  } else {
    footer = <button type="button" className="btn" onClick={onClose}>取消</button>;
  }

  const modal = (
    <div
      className={desktop ? 'plg-modal-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section
        className={desktop ? 'plg-modal sm' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label={`${pluginName} 登录`}
        data-testid="plugin-auth-dialog"
        data-phase={phase}
      >
        <header className="plg-modal-hd">
          <div>
            <h3>{`${pluginName} · 登录`}</h3>
            <p data-testid="auth-subtitle">{subtitle}</p>
          </div>
          <button type="button" className="plg-ico-close" aria-label="关闭登录弹窗" onClick={onClose}>
            <X aria-hidden="true" />
          </button>
        </header>

        <div className="plg-modal-bd">
          {showPinStepper ? (
            <div className="plg-stepper" aria-label="登录步骤">
              <span className={`plg-step-pill short${isPinStep ? ' done' : ' active'}`}>
                {isPinStep ? <Check aria-hidden="true" /> : <span>1</span>}
                <span>扫码授权</span>
              </span>
              <span className="plg-step-sep" aria-hidden="true">›</span>
              <span className={`plg-step-pill short${isPinStep ? ' active' : ''}`}>
                <span>2</span>
                <span>安全确认</span>
              </span>
            </div>
          ) : null}
          {body}
          {view?.jitter && phase === 'active' ? <p className="plg-jitter-note" role="status">网络波动，正在自动重试…</p> : null}
        </div>

        <footer className="plg-modal-ft">{footer}</footer>
      </section>
    </div>
  );

  return createPortal(modal, portalRoot());
};

/* ==================== 3. Write-Only 密钥弹窗（写后永不回显） ==================== */

export const PluginSecretModal: React.FC<{
  open: boolean;
  pluginId: string;
  secret: PluginSecretMeta | null;
  onClose: () => void;
}> = ({ open, pluginId, secret, onClose }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [val, setVal] = useState<string>('');
  const [show, setShow] = useState<boolean>(false);
  const [confirmClear, setConfirmClear] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');

  useEffect(() => {
    if (!open) return undefined;
    setVal('');
    setShow(false);
    setConfirmClear(false);
    setErr('');
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, secret?.name, busy, onClose]);

  if (!open || !secret) return null;

  const saveSecret = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    const trimmed: string = val.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'secret_set', plugin_id: pluginId, name: secret.name, value: trimmed },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '密钥没存上，请重试');
      return;
    }
    setVal('');
    toast.success(`已保存密钥：${secret.title}`);
    onClose();
  };

  const clearSecret = async (): Promise<void> => {
    if (!confirmClear) {
      setConfirmClear(true);
      return;
    }
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'secret_clear', plugin_id: pluginId, name: secret.name },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '清除密钥没成功，请重试');
      return;
    }
    setVal('');
    toast.success(`已清除密钥：${secret.title}`);
    onClose();
  };

  const modal = (
    <div
      className={desktop ? 'plg-modal-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <section
        className={desktop ? 'plg-modal sm' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label={`设置密钥 ${secret.title}`}
        data-testid="plugin-secret-modal"
      >
        <header className="plg-modal-hd">
          <div>
            <h3>{secret.set ? `修改密钥 · ${secret.title}` : `设置密钥 · ${secret.title}`}</h3>
            <p>{secret.description || '密钥写入本机 0600 加密存储，保存后不再回显原文'}</p>
          </div>
          <button type="button" className="plg-ico-close" aria-label="关闭密钥弹窗" onClick={onClose}>
            <X aria-hidden="true" />
          </button>
        </header>

        <form onSubmit={(e) => void saveSecret(e)}>
          <div className="plg-modal-bd">
            <div className="plg-notice neutral">
              <KeyRound aria-hidden="true" />
              <span>
                {secret.set
                  ? `当前已设置${secret.hint ? `（末 4 位 ${secret.hint}）` : ''}。留空点取消会保持原密钥不变。`
                  : '当前未设置，填写后以加密方式写入本机，网页与云端不保留明文。'}
              </span>
            </div>
            <label className="plg-field-lbl">
              <span>新密钥</span>
              <div className="plg-secret-inw">
                <input
                  type={show ? 'text' : 'password'}
                  className="plg-input full mono"
                  autoComplete="new-password"
                  placeholder="输入新的密钥值…"
                  data-testid="plugin-secret-input"
                  value={val}
                  disabled={busy}
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setVal(e.target.value)}
                />
                <button
                  type="button"
                  className="plg-secret-eye"
                  aria-label={show ? '隐藏密钥' : '显示密钥'}
                  onClick={() => setShow((v: boolean) => !v)}
                >
                  {show ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
                </button>
              </div>
            </label>
            {err ? <div className="plg-notice fail" role="alert"><span>{err}</span></div> : null}
          </div>

          <footer className="plg-modal-ft between">
            <div>
              {secret.set ? (
                <button
                  type="button"
                  className={confirmClear ? 'btn plg-btn-danger' : 'btn plg-btn-danger-ghost'}
                  disabled={busy}
                  data-testid="plugin-secret-clear"
                  onClick={() => void clearSecret()}
                >
                  {confirmClear ? '确认彻底清除' : '清除密钥'}
                </button>
              ) : null}
            </div>
            <div className="plg-modal-ft-r">
              <button type="button" className="btn" disabled={busy} onClick={onClose}>取消</button>
              <button
                type="submit"
                className="btn pri"
                disabled={busy || !val.trim()}
                data-testid="plugin-secret-save"
              >
                {busy ? '保存中…' : '保存密钥'}
              </button>
            </div>
          </footer>
        </form>
      </section>
    </div>
  );

  return createPortal(modal, portalRoot());
};

/* ==================== 4. 单步回滚确认弹窗 ==================== */

export const PluginRollbackModal: React.FC<{
  open: boolean;
  pluginId: string;
  pluginName: string;
  currentVersion: string;
  previousVersion: string;
  onClose: () => void;
}> = ({ open, pluginId, pluginName, currentVersion, previousVersion, onClose }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [busy, setBusy] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');

  useEffect(() => {
    if (!open) return undefined;
    setErr('');
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, busy, onClose]);

  if (!open) return null;

  const confirmRollback = async (): Promise<void> => {
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'rollback', plugin_id: pluginId, version: previousVersion },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '回滚没成功，请稍后再试');
      return;
    }
    toast.success(`已开始回滚到 ${formatPluginVersion(previousVersion)}`);
    onClose();
  };

  const modal = (
    <div
      className={desktop ? 'plg-modal-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <section
        className={desktop ? 'plg-modal sm' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label={`回滚 ${pluginName}`}
        data-testid="plugin-rollback-modal"
      >
        <header className="plg-modal-hd">
          <div>
            <h3>回滚到上一版本</h3>
            <p className="mono">{formatPluginVersion(currentVersion)} → {formatPluginVersion(previousVersion)}</p>
          </div>
          <button type="button" className="plg-ico-close" aria-label="关闭弹窗" onClick={onClose}>
            <X aria-hidden="true" />
          </button>
        </header>
        <div className="plg-modal-bd">
          <div className="plg-notice neutral">
            <RotateCcw aria-hidden="true" />
            <span>
              已保存的配置和密钥会保留。回滚后会自动跳过故障版本 {formatPluginVersion(currentVersion)}，不会立刻又被自动升级升回去。
            </span>
          </div>
          {err ? <div className="plg-notice fail" role="alert"><span>{err}</span></div> : null}
        </div>
        <footer className="plg-modal-ft">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>取消</button>
          <button type="button" className="btn pri" disabled={busy} onClick={() => void confirmRollback()}>
            {busy ? '回滚中…' : `确认回滚到 ${formatPluginVersion(previousVersion)}`}
          </button>
        </footer>
      </section>
    </div>
  );

  return createPortal(modal, portalRoot());
};

/* ==================== 5. 卸载插件确认弹窗（强制清除密钥，可选留数据） ==================== */

export const PluginUninstallModal: React.FC<{
  open: boolean;
  pluginId: string;
  pluginName: string;
  hasDataDir: boolean;
  dataSizeHint?: string;
  onClose: () => void;
  onUninstalled: () => void;
}> = ({ open, pluginId, pluginName, hasDataDir, dataSizeHint, onClose, onUninstalled }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [keepData, setKeepData] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');

  useEffect(() => {
    if (!open) return undefined;
    setKeepData(true);
    setErr('');
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, busy, onClose]);

  if (!open) return null;

  const confirmUninstall = async (): Promise<void> => {
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'uninstall', plugin_id: pluginId, keep_data: keepData },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '卸载没成功，请稍后再试');
      return;
    }
    toast.success(`已卸载 ${pluginName}`);
    onUninstalled();
  };

  const modal = (
    <div
      className={desktop ? 'plg-modal-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <section
        className={desktop ? 'plg-modal sm' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label={`卸载 ${pluginName}`}
        data-testid="plugin-uninstall-modal"
      >
        <header className="plg-modal-hd">
          <div>
            <h3>卸载「{pluginName}」</h3>
            <p>卸载后会立即停止插件进程并移除安装包</p>
          </div>
          <button type="button" className="plg-ico-close" aria-label="关闭弹窗" onClick={onClose}>
            <X aria-hidden="true" />
          </button>
        </header>
        <div className="plg-modal-bd">
          <div className="plg-notice warn" data-testid="uninstall-secret-wipe-notice">
            <AlertTriangle aria-hidden="true" />
            <span>已保存的密钥与登录凭证将被彻底删除，无法保留。</span>
          </div>
          {hasDataDir ? (
            <label className="plg-check-block">
              <input
                type="checkbox"
                checked={keepData}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setKeepData(e.target.checked)}
              />
              <div>
                <div className="plg-check-title">
                  保留本地插件数据目录{dataSizeHint ? `（${dataSizeHint}，不含密钥）` : '（不含密钥）'}
                </div>
                <div className="plg-check-desc">重装同名插件不会自动继承旧数据，需要时可手动恢复</div>
              </div>
            </label>
          ) : null}
          {err ? <div className="plg-notice fail" role="alert"><span>{err}</span></div> : null}
        </div>
        <footer className="plg-modal-ft">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>取消</button>
          <button
            type="button"
            className="btn plg-btn-danger"
            disabled={busy}
            data-testid="plugin-uninstall-confirm"
            onClick={() => void confirmUninstall()}
          >
            <Trash2 aria-hidden="true" />
            <span>{busy ? '卸载中…' : '确认卸载'}</span>
          </button>
        </footer>
      </section>
    </div>
  );

  return createPortal(modal, portalRoot());
};
