/**
 * 插件 5 段式详情页（宿主垄断生命周期：data-plugin-section="enabled|config|info|updates|danger"）：
 * - 第 1 段：运行与启停（持久化 enabled 开关，切换不覆盖第 2 段未保存草稿；熔断态提供恢复启动）；
 * - 第 2 段：配置与登录（一行账号：几份凭证合成一句状态和一个登录入口；行内配置；渠道边界提示、受限 JSON Schema 表单、写后不回显密钥列表、条件保存栏）；
 * - 第 3–5 段默认收进一条「权限与详细信息」折叠栏，主画面只留开关、账号和设置：
 *   信息与权限（插件 ID/来源/运行方式/能力/安全边界/权限清单/主页，加脱敏日志和重启）、更新与回滚、卸载；
 *   有新版本时主画面另留一条提醒带「查看并升级」。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileText,
  Info,
  KeyRound,
  LogIn,
  LogOut,
  Plug,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import type {
  ModelCatalogHarness,
  PluginActiveOp,
  PluginConfigFieldSchema,
  PluginConfigSchema,
  PluginDetailData,
  PluginDetailRow,
  PluginIndexItem,
  PluginSecretMeta,
  PluginSettingsPageEntry,
  SettingsConfigPage,
} from '@shared/api.interface';
import { newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { usePluginDetail } from '@client/src/hooks/use-plugins';
import { toast } from 'sonner';
import { shortWhen } from '../format';
import { accountSummaryOf, type AuthStep } from '../pluginAuth';
import {
  PLUGIN_CAP_LABEL,
  PLUGIN_STATUS_META,
  PLUGIN_STEP_LABEL,
  PLUGINS_TO,
  clearedSecretsForChanges,
  cloneConfigValues,
  compactPluginSourceNote,
  detailRowSummary,
  enumControlKind,
  formatPluginPublisher,
  formatPluginVersion,
  isConfigDirty,
  pluginKindOf,
  readConfigPath,
  safeHttpsUrl,
  schemaFieldAt,
  validateConfigSchema,
  writeConfigPath,
  type PluginKind,
} from '../plugins';
import { sendOp } from '../sendOp';
import { WorkbenchIcon } from '../WorkbenchIcon';
import { PluginKindIcon } from './PluginKindIcon';
import { PluginLogsDrawer } from './PluginLogsDrawer';
import { ConfirmOffSwitch, PluginModelBindingPicker } from './PluginSettingsControls';
import { PluginSettingsPage } from './PluginSettingsPage';
import {
  PluginAuthDialog,
  PluginPreviewModal,
  PluginRollbackModal,
  PluginSecretModal,
  PluginUninstallModal,
} from './PluginModals';

/** 从现有设置页 config 提取本机可用模型选项（供 format: "model" 字段选择，不硬编码模型名） */
function extractModelOptions(cfg: SettingsConfigPage | undefined): Array<{ value: string; label: string }> {
  if (!cfg) return [];
  const seen = new Set<string>();
  const out: Array<{ value: string; label: string }> = [{ value: '', label: '跟随默认模型' }];
  const collect = (rows: ReadonlyArray<{ key: string; options?: ReadonlyArray<{ value: string; text: string }> }> | undefined): void => {
    for (const r of rows ?? []) {
      if (!/(?:^|_)model$/u.test(r.key)) continue;
      for (const opt of r.options ?? []) {
        if (!opt.value || seen.has(opt.value)) continue;
        seen.add(opt.value);
        out.push({ value: opt.value, label: opt.text || opt.value });
      }
    }
  };
  collect(cfg.topic?.rows);
  collect(cfg.main?.rows);
  collect(cfg.lead?.rows);
  return out;
}

const TagArrayInput: React.FC<{
  values: string[];
  placeholder?: string;
  disabled?: boolean;
  onChange: (next: string[]) => void;
}> = ({ values, placeholder, disabled, onChange }) => {
  const [input, setInput] = useState<string>('');
  const composingRef = useRef<boolean>(false);

  const commit = (): void => {
    const clean: string = input.trim();
    if (!clean) return;
    if (!values.includes(clean)) onChange([...values, clean]);
    setInput('');
  };

  return (
    <div className="plg-tags-wrap">
      <div className="plg-tags-list">
        {values.map((tag: string) => (
          <span key={tag} className="plg-tag-item short">
            <span>{tag}</span>
            {!disabled ? (
              <button
                type="button"
                className="plg-tag-rm"
                aria-label={`移除 ${tag}`}
                onClick={() => onChange(values.filter((x: string) => x !== tag))}
              >
                <X aria-hidden="true" />
              </button>
            ) : null}
          </span>
        ))}
      </div>
      <div className="plg-tags-add">
        <input
          type="text"
          className="plg-input"
          value={input}
          disabled={disabled}
          placeholder={placeholder || '输入后回车添加'}
          onCompositionStart={() => { composingRef.current = true; }}
          onCompositionEnd={() => { composingRef.current = false; }}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setInput(e.target.value)}
          onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
            if (e.key === 'Enter' && !composingRef.current) {
              e.preventDefault();
              commit();
            }
          }}
        />
        <button type="button" className="btn sm" disabled={disabled || !input.trim()} onClick={commit}>
          添加
        </button>
      </div>
    </div>
  );
};

const NumberFieldInput: React.FC<{
  value: unknown;
  integer: boolean;
  min?: number;
  max?: number;
  disabled?: boolean;
  hasErr?: boolean;
  onChange: (next: number | undefined) => void;
}> = ({ value, integer, min, max, disabled, hasErr, onChange }) => {
  const [buf, setBuf] = useState<string>(() => (typeof value === 'number' && Number.isFinite(value) ? String(value) : ''));

  useEffect(() => {
    const curParsed: number = Number(buf);
    if (typeof value === 'number' && Number.isFinite(value)) {
      if (buf === '' || curParsed !== value) setBuf(String(value));
    } else if (value === undefined || value === null) {
      if (buf !== '' && buf !== '-') setBuf('');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  return (
    <div className="plg-num-wrap">
      <input
        type="text"
        inputMode={integer ? 'numeric' : 'decimal'}
        className={`plg-input num${hasErr ? ' err' : ''}`}
        disabled={disabled}
        value={buf}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
          const raw: string = e.target.value;
          setBuf(raw);
          const trimmed: string = raw.trim();
          if (!trimmed) {
            onChange(undefined);
            return;
          }
          if (trimmed === '-' || trimmed === '.' || trimmed === '-.') return;
          const n: number = Number(trimmed);
          if (Number.isFinite(n)) onChange(n);
        }}
      />
      {min !== undefined || max !== undefined ? (
        <span className="plg-num-hint">
          {[min !== undefined ? `最小 ${min}` : '', max !== undefined ? `最大 ${max}` : ''].filter(Boolean).join('，')}
        </span>
      ) : null}
    </div>
  );
};

const SchemaFieldRow: React.FC<{
  path: string;
  field: PluginConfigFieldSchema;
  value: unknown;
  error?: string;
  modelOptions: ReadonlyArray<{ value: string; label: string }>;
  modelCatalog: readonly ModelCatalogHarness[];
  disabled: boolean;
  onChange: (next: unknown) => void;
}> = ({ path, field, value, error, modelOptions, modelCatalog, disabled, onChange }) => {
  const locked: boolean = disabled || field.readonly === true;
  const effectiveVal: unknown = value !== undefined ? value : field.default;

  if (field.type === 'boolean') {
    const on: boolean = Boolean(effectiveVal);
    if (field.confirm_off) {
      return (
        <ConfirmOffSwitch
          label={field.title || path}
          description={field.description}
          checked={on}
          confirmOff={field.confirm_off}
          disabled={locked}
          error={error}
          testId={`plugin-field-${path}`}
          onChange={(next: boolean) => onChange(next)}
        />
      );
    }
    return (
      <div className="st-item plg-item-inline" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
          {error ? <div className="plg-field-err">{error}</div> : null}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={on}
          aria-label={field.title}
          className={`st-switch${on ? ' on' : ''}`}
          disabled={locked}
          onClick={() => onChange(!on)}
        >
          <i />
        </button>
      </div>
    );
  }

  let control: React.ReactNode = null;
  if (field.format === 'model_binding') {
    control = (
      <PluginModelBindingPicker
        title={field.title || path}
        value={effectiveVal}
        outputType={field.type === 'string' ? 'string' : 'object'}
        catalog={modelCatalog}
        fallbackOptions={modelOptions}
        disabled={locked}
        hasErr={Boolean(error)}
        testId={`plugin-field-mb-${path}`}
        onChange={(next) => onChange(next)}
      />
    );
  } else if (field.type === 'string' && field.format === 'model') {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    const hasCur: boolean = !cur || modelOptions.some((m) => m.value === cur);
    control = (
      <select
        className={`plg-select${error ? ' err' : ''}`}
        value={cur}
        disabled={locked}
        aria-label={field.title}
        onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
      >
        {modelOptions.map((m) => (
          <option key={m.value || '__default__'} value={m.value}>{m.label}</option>
        ))}
        {!hasCur ? <option value={cur}>{cur}</option> : null}
      </select>
    );
  } else if (field.type === 'string' && (field.enum?.length || field.oneOf?.length)) {
    const opts: Array<{ value: string; label: string }> = field.oneOf?.length
      ? field.oneOf.map((o) => ({ value: o.const, label: o.title || o.const }))
      : (field.enum ?? []).map((v: string) => ({ value: v, label: v }));
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    if (enumControlKind(opts.map((o) => o.label)) === 'seg') {
      control = (
        <div className="st-seg" role="group" aria-label={field.title}>
          {opts.map((o) => (
            <button
              key={o.value}
              type="button"
              className={cur === o.value ? 'on' : ''}
              disabled={locked}
              onClick={() => onChange(o.value)}
            >
              {o.label}
            </button>
          ))}
        </div>
      );
    } else {
      control = (
        <select
          className={`plg-select${error ? ' err' : ''}`}
          value={cur}
          disabled={locked}
          aria-label={field.title}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
        >
          {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      );
    }
  } else if (field.type === 'string' && field.multiline) {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <textarea
          className={`plg-textarea${error ? ' err' : ''}`}
          rows={3}
          disabled={locked}
          maxLength={field.max_length}
          placeholder={field.placeholder}
          value={cur}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
        />
        <div className="plg-textarea-foot">
          {error ? <span className="plg-field-err">{error}</span> : <span />}
          {field.max_length ? <span className="mono plg-char-cnt">{cur.length}/{field.max_length}</span> : null}
        </div>
      </div>
    );
  } else if (field.type === 'string') {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    const mono: boolean = field.format === 'uri' || field.format === 'email';
    control = (
      <input
        type={field.format === 'email' ? 'email' : field.format === 'uri' ? 'url' : 'text'}
        className={`plg-input${mono ? ' mono' : ''}${error ? ' err' : ''}`}
        disabled={locked}
        placeholder={field.placeholder}
        aria-label={field.title}
        value={cur}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
      />
    );
  } else if (field.type === 'number' || field.type === 'integer') {
    control = (
      <NumberFieldInput
        value={effectiveVal}
        integer={field.type === 'integer'}
        min={field.minimum}
        max={field.maximum}
        disabled={locked}
        hasErr={Boolean(error)}
        onChange={onChange}
      />
    );
  } else if (field.type === 'array' && field.items?.enum?.length) {
    const picked: string[] = Array.isArray(effectiveVal) ? effectiveVal.map(String) : [];
    const labels: Record<string, string> = field.items.enum_labels ?? {};
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <div className="plg-choice-group" role="group" aria-label={field.title}>
          {field.items.enum.map((opt: string) => {
            const on: boolean = picked.includes(opt);
            return (
              <button
                key={opt}
                type="button"
                className={`plg-choice${on ? ' on' : ''}`}
                aria-pressed={on}
                disabled={locked}
                onClick={() => onChange(on ? picked.filter((x: string) => x !== opt) : [...picked, opt])}
              >
                {labels[opt] ?? opt}
              </button>
            );
          })}
        </div>
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
    );
  } else if (field.type === 'array') {
    const picked: string[] = Array.isArray(effectiveVal) ? effectiveVal.map(String) : [];
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <TagArrayInput
          values={picked}
          placeholder={field.placeholder}
          disabled={locked}
          onChange={onChange}
        />
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
    );
  }

  return (
    <div className="st-item plg-item-ctrl" data-field-path={path}>
      <div className="st-item-t">
        <div className="st-item-l">{field.title}</div>
        {field.description ? <div className="st-item-d">{field.description}</div> : null}
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
      <div className="plg-ctrl-slot">{control}</div>
    </div>
  );
};

export const PluginDetail: React.FC<{
  pluginId: string;
  pageId?: string;
  summaryItem?: PluginIndexItem;
  activeOp?: PluginActiveOp;
  offline: boolean;
  autoOpenAuth?: boolean;
  /** 深链 ?action=login&track=<id>：只走登录的这一步 */
  autoAuthTrack?: string;
  autoOpenLogs?: boolean;
  onConsumeAutoAuth?: () => void;
}> = ({
  pluginId,
  pageId,
  summaryItem,
  activeOp,
  offline,
  autoOpenAuth = false,
  autoAuthTrack = '',
  autoOpenLogs = false,
  onConsumeAutoAuth,
}) => {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const settingsQ = useSettings();
  const detailQ = usePluginDetail(pluginId, true);
  const detail: PluginDetailData | null = detailQ.data?.data ?? null;

  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [checkError, setCheckError] = useState<string>('');
  const [savingConfig, setSavingConfig] = useState<boolean>(false);
  const [dirtyGuardOpen, setDirtyGuardOpen] = useState<boolean>(false);
  const [toggleBusy, setToggleBusy] = useState<boolean>(false);
  const [restartBusy, setRestartBusy] = useState<boolean>(false);
  const [checkUpBusy, setCheckUpBusy] = useState<boolean>(false);
  const [autoUpBusy, setAutoUpBusy] = useState<boolean>(false);
  const [logoutBusy, setLogoutBusy] = useState<boolean>(false);
  const [riskOpen, setRiskOpen] = useState<boolean>(false);
  const [openRow, setOpenRow] = useState<string>('');

  const [logsOpen, setLogsOpen] = useState<boolean>(autoOpenLogs);
  const [authSteps, setAuthSteps] = useState<AuthStep[] | null>(null);
  const [editingSecret, setEditingSecret] = useState<PluginSecretMeta | null>(null);
  const [upgradeModalOpen, setUpgradeModalOpen] = useState<boolean>(false);
  const [rollbackOpen, setRollbackOpen] = useState<boolean>(false);
  const [uninstallOpen, setUninstallOpen] = useState<boolean>(false);

  // 用 rev 同步草稿：只有服务端 config_values 真正换版本且当前没未保存草稿时才刷新，切换启停绝不冲掉第 2 段草稿
  const savedConfigRef = useRef<Record<string, unknown>>({});
  const loadedPluginRef = useRef<string>('');
  const dirty: boolean = isConfigDirty(savedConfigRef.current, draft);

  useEffect(() => {
    if (!detail) return;
    if (loadedPluginRef.current !== detail.id) {
      loadedPluginRef.current = detail.id;
      const cloned = cloneConfigValues(detail.config_values ?? {});
      savedConfigRef.current = cloned;
      setDraft(cloneConfigValues(cloned));
      setFieldErrors({});
      setCheckError('');
      setDirtyGuardOpen(false);
      return;
    }
    if (!isConfigDirty(savedConfigRef.current, draft)) {
      const cloned = cloneConfigValues(detail.config_values ?? {});
      savedConfigRef.current = cloned;
      setDraft(cloneConfigValues(cloned));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.id, detail?.rev]);

  // 深链 ?action=login 或安装完 op.next === 'auth' 时自动拉起登录弹窗（只触发一次）
  const authAutoTriggeredRef = useRef<boolean>(false);
  useEffect(() => {
    if (!autoOpenAuth || authAutoTriggeredRef.current || !detail) return;
    authAutoTriggeredRef.current = true;
    const tracks = detail.auth_tracks ?? [];
    const picked = autoAuthTrack ? tracks.find((t) => t.track_id === autoAuthTrack) : undefined;
    const planned: AuthStep[] = accountSummaryOf(tracks).steps;
    setAuthSteps(picked ? [{ trackId: picked.track_id, label: picked.label }] : (planned.length ? planned : [{}]));
    onConsumeAutoAuth?.();
  }, [autoOpenAuth, autoAuthTrack, detail, onConsumeAutoAuth]);

  const rawCfg = settingsQ.data?.data?.config;
  const settingsCfg: SettingsConfigPage | undefined = rawCfg && !('error' in rawCfg) ? rawCfg : undefined;
  const modelOptions = useMemo(() => extractModelOptions(settingsCfg), [settingsCfg]);
  const modelCatalog: readonly ModelCatalogHarness[] = settingsCfg?.model_catalog ?? [];

  const pluginName: string = detail?.name || summaryItem?.name || pluginId;
  const pluginSummary: string = detail?.summary || summaryItem?.summary || '';
  const status = detail?.status ?? summaryItem?.status ?? 'stopped';
  const statusMeta = PLUGIN_STATUS_META[status] ?? PLUGIN_STATUS_META.stopped;
  const isChannel: boolean = (detail?.meta.capabilities ?? summaryItem?.capabilities ?? []).includes('channel');

  const clearedSecrets: PluginSecretMeta[] = useMemo(
    () => (detail ? clearedSecretsForChanges(detail.secrets, savedConfigRef.current, draft, detail.config_schema) : []),
    [detail, draft],
  );

  const goBack = (): void => {
    if (dirty) {
      setDirtyGuardOpen(true);
      return;
    }
    void navigate(PLUGINS_TO);
  };

  const onToggleEnabled = async (): Promise<void> => {
    if (!detail || toggleBusy || offline || !detail.can_toggle) return;
    const next: boolean = !detail.enabled;
    setToggleBusy(true);
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'toggle', plugin_id: pluginId, enabled: next } },
      qc,
    );
    setToggleBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '切换启停没成功');
      return;
    }
    toast.success(next ? `已启用 ${pluginName}` : `已停用 ${pluginName}`);
  };

  const onRestart = async (): Promise<void> => {
    if (restartBusy || offline) return;
    setRestartBusy(true);
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'restart', plugin_id: pluginId } },
      qc,
    );
    setRestartBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '重启没成功');
      return;
    }
    toast.success(status === 'error_paused' ? `正在恢复启动 ${pluginName}` : `已重启 ${pluginName}`);
  };

  const onSaveConfig = async (): Promise<void> => {
    if (!detail || savingConfig || offline) return;
    const localErrors = validateConfigSchema(detail.config_schema, draft);
    if (Object.keys(localErrors).length) {
      setFieldErrors(localErrors);
      setCheckError('有几项填写不符合要求，请按标红提示修改后再保存');
      return;
    }
    setSavingConfig(true);
    setFieldErrors({});
    setCheckError('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'config_save', plugin_id: pluginId, config: draft, check: true },
      },
      qc,
      undefined,
      undefined,
      25_000,
    );
    setSavingConfig(false);
    const body = res.data as { ok?: boolean; field_errors?: Record<string, string>; check_error?: string; cleared_secrets?: string[] } | undefined;
    if (res.phase !== 'done' || body?.ok === false) {
      if (body?.field_errors) setFieldErrors(body.field_errors);
      setCheckError(body?.check_error || res.message || '校验没通过，配置草稿已为你保留');
      return;
    }
    const saved = cloneConfigValues(draft);
    savedConfigRef.current = saved;
    setDraft(cloneConfigValues(saved));
    setDirtyGuardOpen(false);
    if (body?.cleared_secrets?.length) {
      toast.success(`已保存配置；因上游地址变更，已自动清空旧密钥：${body.cleared_secrets.join('、')}`);
    } else {
      toast.success('已检查并保存配置');
    }
  };

  // 一个账号一次退出：不带 track_id，宿主把这个插件的每份凭证都清掉
  const onLogout = async (): Promise<void> => {
    if (logoutBusy || offline) return;
    setLogoutBusy(true);
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'auth_logout', plugin_id: pluginId },
      },
      qc,
    );
    setLogoutBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '退出登录没成功');
      return;
    }
    toast.success('已退出登录');
  };

  // 登录弹窗的回调用 useCallback 定住：弹窗自己也不依赖它们，这里再稳一层
  const closeAuth = useCallback((): void => setAuthSteps(null), []);
  const refetchDetail = detailQ.refetch;
  const authDone = useCallback((): void => {
    setAuthSteps(null);
    void refetchDetail();
  }, [refetchDetail]);
  const authToLogs = useCallback((): void => {
    setAuthSteps(null);
    setLogsOpen(true);
  }, []);

  const onCheckUpdates = async (): Promise<void> => {
    if (checkUpBusy || offline) return;
    setCheckUpBusy(true);
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'check_updates', plugin_id: pluginId } },
      qc,
    );
    setCheckUpBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '检查更新没成功');
      return;
    }
    toast.success(res.message || '已检查更新');
  };

  const onToggleAutoUpgrade = async (): Promise<void> => {
    if (!detail || autoUpBusy || offline || !detail.updates.can_update) return;
    const next: boolean = !detail.updates.auto_upgrade;
    setAutoUpBusy(true);
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'auto_upgrade_set', plugin_id: pluginId, auto_upgrade: next },
      },
      qc,
    );
    setAutoUpBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '修改自动升级开关没成功');
      return;
    }
    toast.success(next ? '已开启无新增权限自动升级' : '已关闭该插件自动升级');
  };

  // 把 schema 分成顶层直接字段和 1 层 object 分组
  const schemaSections = useMemo(() => {
    const schema: PluginConfigSchema | undefined = detail?.config_schema;
    if (!schema?.properties) return { flat: [] as Array<[string, PluginConfigFieldSchema]>, groups: [] as Array<[string, PluginConfigFieldSchema]> };
    // 写进详情页行内配置（detail_rows）的字段只在那一行出现，下面的表单不再重复
    const inRows: Set<string> = new Set((detail?.detail_rows ?? []).flatMap((r: PluginDetailRow) => r.fields));
    const flat: Array<[string, PluginConfigFieldSchema]> = [];
    const groups: Array<[string, PluginConfigFieldSchema]> = [];
    for (const [k, f] of Object.entries(schema.properties)) {
      if (f.type === 'object' && f.format !== 'model_binding' && f.properties) {
        const rest = Object.entries(f.properties).filter(([sk]) => !inRows.has(`${k}.${sk}`));
        if (rest.length) groups.push([k, { ...f, properties: Object.fromEntries(rest) }]);
      } else if (!inRows.has(k)) {
        flat.push([k, f]);
      }
    }
    return { flat, groups };
  }, [detail?.config_schema, detail?.detail_rows]);

  if (detailQ.isLoading && !detail) {
    return (
      <div className="plg-root">
        <button type="button" className="plg-back-btn" onClick={() => void navigate(PLUGINS_TO)}>
          <ArrowLeft aria-hidden="true" />
          <span>返回插件列表</span>
        </button>
        <div className="st-skel" aria-busy="true">
          <div className="st-skel-bar short" />
          <div className="st-skel-card">
            <div className="st-skel-row" />
            <div className="st-skel-row" />
            <div className="st-skel-row" />
          </div>
        </div>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="plg-root">
        <button type="button" className="plg-back-btn" onClick={() => void navigate(PLUGINS_TO)}>
          <ArrowLeft aria-hidden="true" />
          <span>返回插件列表</span>
        </button>
        <div className="st-empty">
          <p>找不到插件「{pluginId}」的详情，可能已卸载或还没同步过来。</p>
          <button type="button" className="btn sm" onClick={() => void detailQ.refetch()}>重新加载</button>
        </div>
      </div>
    );
  }

  const homepageHref: string | null = safeHttpsUrl(detail.meta.homepage);
  const isBuiltin: boolean = detail.meta.runtime_kind === 'builtin';
  const isEnvAdapter: boolean = (detail.meta.capabilities ?? []).includes('environment_adapter');
  const pluginKind: PluginKind = pluginKindOf(detail.meta);
  const runtimeWord: string = detail.meta.runtime_kind === 'process'
    ? '独立进程'
    : detail.meta.runtime_kind === 'declarative'
      ? '对话工具'
      : isEnvAdapter
        ? '环境守护'
        : '系统内置扩展';
  const versionText: string = formatPluginVersion(detail.meta.version);
  const hasSchemaFields: boolean = schemaSections.flat.length > 0 || schemaSections.groups.length > 0;
  const settingsPages: readonly PluginSettingsPageEntry[] = detail.settings_pages ?? summaryItem?.settings_pages ?? [];
  if (pageId) {
    const activePage = settingsPages.find((p) => p.id === pageId);
    if (!activePage) {
      return (
        <div className="plg-root" data-testid="plugin-page-not-found">
          <div className="plg-det-nav">
            <button type="button" className="plg-back-btn" onClick={() => void navigate(`${PLUGINS_TO}/${encodeURIComponent(pluginId)}`)}>
              <ArrowLeft aria-hidden="true" />
              <span>返回 {pluginName}</span>
            </button>
          </div>
          <div className="st-empty">
            <p>找不到这个插件设置子页（{pageId}）</p>
            <button type="button" className="btn sm" onClick={() => void navigate(`${PLUGINS_TO}/${encodeURIComponent(pluginId)}`)}>
              返回插件详情
            </button>
          </div>
        </div>
      );
    }
    return (
      <PluginSettingsPage
        pluginId={pluginId}
        pluginName={pluginName}
        page={activePage}
        modelCatalog={modelCatalog}
        fallbackModelOptions={modelOptions}
        offline={offline}
      />
    );
  }

  const hasSettingsPagesCard: boolean = Boolean(detail.enabled && settingsPages.length > 0);
  const hasConfigSection: boolean = Boolean(
    (detail.auth_tracks?.length ?? 0) > 0
    || hasSettingsPagesCard
    || (detail.detail_rows?.length ?? 0) > 0
    || detail.channel_notice
    || hasSchemaFields
    || detail.secrets.length > 0
    || checkError
    || dirty,
  );
  const isManagedBySystem: boolean = isBuiltin
    && !detail.updates.can_update
    && !detail.updates.can_rollback
    && !detail.updates.available_version
    && !detail.updates.previous_version;
  const showUpdatesSection: boolean = !isManagedBySystem;
  const showDangerSection: boolean = !(isBuiltin && !detail.danger.can_uninstall);
  const toggleSubText: string = !detail.can_toggle && detail.toggle_disabled_reason
    ? detail.toggle_disabled_reason
    : detail.enabled
      ? (isBuiltin ? '切换后平滑重启生效' : statusMeta.sub || '停用后配置和登录都会保留')
      : isBuiltin
        ? '已停用，开启后平滑重启生效'
        : '已停用，配置和登录还在';
  const boundaryNote: string = isEnvAdapter
    ? '运行边界：该环境守护模块随当前运行环境托管与加载，负责服务自启与保活；为避免误关导致服务断连，不支持在网页在线停用。'
    : detail.meta.runtime_kind === 'builtin'
      ? '运行边界：该扩展随 Covey 主服务一起加载，配置与凭据沿用本机部署环境或数据目录，升级与回滚跟随系统版本。'
      : detail.meta.runtime_kind === 'declarative'
        ? '运行边界：按需生效的轻量对话工具，不常驻后台进程；仅在对话需要时提供工具说明或受限本地能力。'
        : `安全边界：Covey 插件不启用系统强沙箱，以独立进程隔离监管，密钥与登录态使用本机 0600 加密存放。${
          detail.meta.unofficial_protocol && detail.meta.risk_summary ? ` ${detail.meta.risk_summary}` : ''
        }`;
  const providesList = detail.meta.provides ?? [];
  const upgradeWaiting: boolean = Boolean(detail.updates.available_version && detail.updates.can_update);
  const moreHint: string = [
    detail.meta.permissions.length ? `${detail.meta.permissions.length} 项权限` : '',
    showUpdatesSection ? '更新' : '',
    showDangerSection ? '卸载' : '',
    !isBuiltin ? '日志' : '',
  ].filter(Boolean).join(' · ');
  // 登录不管底下要几份凭证，对外都只是一行账号：一句状态、一个登录或重新登录、一个退出
  const authTracks = detail.auth_tracks ?? [];
  const account = accountSummaryOf(authTracks);
  const accountTitle: string = detail.auth_title || '账号';
  const accountRisk: string = authTracks.some((t) => t.unofficial) && detail.meta.risk_summary ? detail.meta.risk_summary : '';
  const modelLabel = (id: string): string => modelOptions.find((m) => m.value === id)?.label ?? id;

  return (
    <div className="plg-root" data-testid="plugin-detail">
      <div className="plg-det-nav">
        <button type="button" className="plg-back-btn" data-testid="plugin-back-btn" onClick={goBack}>
          <ArrowLeft aria-hidden="true" />
          <span>插件</span>
        </button>
      </div>

      {dirtyGuardOpen && dirty ? (
        <div className="plg-dirty-guard" role="alert" data-testid="plugin-dirty-guard">
          <span>设置改了还没保存，离开会丢掉当前草稿</span>
          <div className="plg-dirty-acts">
            <button type="button" className="btn sm" onClick={() => setDirtyGuardOpen(false)}>继续编辑</button>
            <button
              type="button"
              className="btn sm plg-btn-danger-ghost"
              onClick={() => {
                setDirtyGuardOpen(false);
                void navigate(PLUGINS_TO);
              }}
            >
              放弃改动
            </button>
          </div>
        </div>
      ) : null}

      <header className="plg-det-top">
        <div className="plg-det-top-l">
          <PluginKindIcon kind={pluginKind} />
          <div className="plg-det-hdt">
            <div className="plg-det-title-row">
              <h3 className="plg-det-title">{pluginName}</h3>
              <span className={`plg-pill short ${statusMeta.tone}`} data-testid="plugin-status-pill">
                <i className="plg-pill-dot" aria-hidden="true" />
                <span>{statusMeta.label}</span>
              </span>
            </div>
            <div className="plg-det-meta">
              <span className="mono">{versionText}</span>
              <span>·</span>
              <span>{compactPluginSourceNote(detail.meta.source, detail.meta.market_name)}</span>
            </div>
            {pluginSummary ? <p className="plg-det-sum">{pluginSummary}</p> : null}
          </div>
        </div>
      </header>

      {activeOp && activeOp.state === 'running' ? (
        <div className="plg-notice info" data-testid="plugin-active-op">
          <RefreshCw className="plg-spin" aria-hidden="true" />
          <span>
            正在执行操作：{activeOp.steps.find((s) => s.state === 'running')?.key
              ? PLUGIN_STEP_LABEL[activeOp.steps.find((s) => s.state === 'running')!.key] ?? '处理中'
              : '处理中'}
          </span>
        </div>
      ) : null}

      {/* 第 1 段 · 运行与启停 */}
      <section className="st-sec" data-plugin-section="enabled">
        <h3 className="st-h">启用</h3>
        <div className="st-list st-card">
          <div className="st-item plg-item-inline">
            <div className="st-item-t">
              <div className="st-item-l">启用插件</div>
              <div className="st-item-d" data-testid="plugin-toggle-desc">{toggleSubText}</div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={detail.enabled}
              aria-label="启用插件"
              data-testid="plugin-enable-switch"
              className={`st-switch${detail.enabled ? ' on' : ''}`}
              disabled={toggleBusy || offline || !detail.can_toggle}
              onClick={() => void onToggleEnabled()}
            >
              <i />
            </button>
          </div>
          {status === 'error_paused' ? (
            <div className="st-item plg-item-ctrl">
              <div className="st-item-t">
                <div className="st-item-l plg-text-fail">
                  连续异常已熔断暂停{detail.crash_count_10m ? `（10 分钟内崩溃 ${detail.crash_count_10m} 次）` : ''}
                </div>
                <div className="st-item-d">{detail.error || '请先查看脱敏日志排查原因，再尝试恢复启动。'}</div>
              </div>
              <button
                type="button"
                className="btn sm pri"
                disabled={restartBusy || offline}
                onClick={() => void onRestart()}
              >
                尝试恢复启动
              </button>
            </div>
          ) : detail.error ? (
            <div className="st-item plg-item-ctrl">
              <div className="st-item-t">
                <div className="st-item-l plg-text-fail">最近一次报错</div>
                <div className="st-item-d">{detail.error}</div>
              </div>
              {!isBuiltin ? (
                <button type="button" className="btn sm" onClick={() => setLogsOpen(true)}>查看日志</button>
              ) : null}
            </div>
          ) : null}
        </div>
      </section>

      {/* 第 2 段 · 配置与登录（无配置、无登录、无密钥时隐藏空分段） */}
      {hasConfigSection ? (
      <section className="st-sec" data-plugin-section="config">
        <h3 className="st-h">配置与登录</h3>

        {authTracks.length ? (
          <div className="st-list st-card plg-block-gap" data-testid="plugin-account">
            <div className="st-item plg-item-ctrl plg-account-row">
              <div className="st-item-t">
                <div className="st-item-l plg-title-inline">
                  <span>{accountTitle}</span>
                  <span className={`plg-pill short ${account.tone}`} data-testid="plugin-account-state">
                    <i className="plg-pill-dot" aria-hidden="true" />
                    <span>{account.state}</span>
                  </span>
                  {accountRisk ? (
                    <button
                      type="button"
                      className="plg-info-btn"
                      aria-label="风险说明"
                      aria-expanded={riskOpen}
                      onClick={() => setRiskOpen((v: boolean) => !v)}
                    >
                      <Info aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
                {account.hint ? <div className="st-item-d">{account.hint}</div> : null}
                {riskOpen && accountRisk ? <div className="st-item-d plg-risk-note">{accountRisk}</div> : null}
              </div>
              <div className="plg-ctrl-slot">
                {account.canLogin ? (
                  <button
                    type="button"
                    className={`btn sm${account.tone === 'done' ? '' : ' pri'}`}
                    disabled={offline}
                    data-testid="plugin-login-btn"
                    onClick={() => setAuthSteps(account.steps)}
                  >
                    <LogIn aria-hidden="true" />
                    <span>{account.loginLabel}</span>
                  </button>
                ) : null}
                {account.canLogout ? (
                  <button
                    type="button"
                    className="btn sm"
                    disabled={offline || logoutBusy}
                    data-testid="plugin-logout-btn"
                    onClick={() => void onLogout()}
                  >
                    <LogOut aria-hidden="true" />
                    <span>退出登录</span>
                  </button>
                ) : null}
              </div>
            </div>
          </div>
        ) : null}

        {detail.detail_rows?.length ? (
          <div className="st-list st-card plg-block-gap" data-testid="plugin-detail-rows">
            {detail.detail_rows.map((row: PluginDetailRow) => {
              const editing: boolean = openRow === row.id;
              return (
                <div key={row.id} className="plg-detail-row" data-testid={`plugin-detail-row-${row.id}`}>
                  <div className="st-item plg-item-ctrl">
                    <div className="st-item-t">
                      <div className="st-item-l">{row.title}</div>
                      <div className="st-item-d">
                        {detailRowSummary(row, detail.config_schema, draft, modelLabel)}
                        {row.description ? ` · ${row.description}` : ''}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn sm"
                      aria-expanded={editing}
                      disabled={offline}
                      data-testid={`plugin-detail-row-edit-${row.id}`}
                      onClick={() => setOpenRow(editing ? '' : row.id)}
                    >
                      {editing ? '收起' : '修改'}
                    </button>
                  </div>
                  {editing ? (
                    <div className="plg-detail-row-edit">
                      {row.fields.map((path: string) => {
                        const field: PluginConfigFieldSchema | undefined = schemaFieldAt(detail.config_schema, path);
                        return field ? (
                          <SchemaFieldRow
                            key={path}
                            path={path}
                            field={field}
                            value={readConfigPath(draft, path)}
                            error={fieldErrors[path]}
                            modelOptions={modelOptions}
                            modelCatalog={modelCatalog}
                            disabled={offline}
                            onChange={(nextVal: unknown) => setDraft((prev) => writeConfigPath(prev, path, nextVal))}
                          />
                        ) : null;
                      })}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        ) : null}

        {hasSettingsPagesCard ? (
          <div className="st-list st-card plg-block-gap" data-testid="plugin-settings-pages-card">
            {settingsPages.map((pg: PluginSettingsPageEntry) => (
              <button
                key={pg.id}
                type="button"
                className="st-item plg-page-entry"
                data-testid={`plugin-settings-page-entry-${pg.id}`}
                onClick={() => void navigate(`${PLUGINS_TO}/${encodeURIComponent(pluginId)}/pages/${encodeURIComponent(pg.id)}`)}
              >
                <span className="plg-page-entry-ico" aria-hidden="true">
                  <WorkbenchIcon name={pg.icon} className="plg-inline-ico" />
                </span>
                <div className="st-item-t">
                  <div className="st-item-l">{pg.title}</div>
                  {pg.description ? <div className="st-item-d">{pg.description}</div> : null}
                </div>
                <ChevronRight className="plg-page-entry-arr" aria-hidden="true" />
              </button>
            ))}
          </div>
        ) : null}

        {detail.channel_notice ? (
          <div className="plg-notice info plg-block-gap">
            <Info aria-hidden="true" />
            <span>{detail.channel_notice}</span>
          </div>
        ) : null}

        {schemaSections.flat.length ? (
          <div className="st-list st-card plg-block-gap">
            {schemaSections.flat.map(([key, field]) => (
              <SchemaFieldRow
                key={key}
                path={key}
                field={field}
                value={readConfigPath(draft, key)}
                error={fieldErrors[key]}
                modelOptions={modelOptions}
                modelCatalog={modelCatalog}
                disabled={offline}
                onChange={(nextVal: unknown) => setDraft((prev) => writeConfigPath(prev, key, nextVal))}
              />
            ))}
          </div>
        ) : null}

        {schemaSections.groups.map(([gKey, group]) => (
          <div key={gKey} className="plg-block-gap">
            <h4 className="plg-subh">{group.title}</h4>
            {group.description ? <p className="st-lead">{group.description}</p> : null}
            <div className="st-list st-card">
              {Object.entries(group.properties ?? {}).map(([sk, sf]) => {
                const fullPath: string = `${gKey}.${sk}`;
                return (
                  <SchemaFieldRow
                    key={fullPath}
                    path={fullPath}
                    field={sf}
                    value={readConfigPath(draft, fullPath)}
                    error={fieldErrors[fullPath]}
                    modelOptions={modelOptions}
                    modelCatalog={modelCatalog}
                    disabled={offline}
                    onChange={(nextVal: unknown) => setDraft((prev) => writeConfigPath(prev, fullPath, nextVal))}
                  />
                );
              })}
            </div>
          </div>
        ))}

        {detail.secrets.length ? (
          <div className="plg-block-gap">
            <h4 className="plg-subh">密钥（写后不回显）</h4>
            <div className="st-list st-card">
              {detail.secrets.map((sec: PluginSecretMeta) => (
                <div key={sec.name} className="st-item plg-item-ctrl" data-testid={`plugin-secret-row-${sec.name}`}>
                  <div className="st-item-t">
                    <div className="st-item-l plg-title-inline">
                      <KeyRound className="plg-inline-ico" aria-hidden="true" />
                      <span>{sec.title}</span>
                      {sec.required && !sec.set ? <span className="plg-chip short risk">必填</span> : null}
                    </div>
                    <div className="st-item-d">
                      {sec.set
                        ? `已设置${sec.hint ? `（末 4 位 ${sec.hint}）` : ''}${sec.description ? ` · ${sec.description}` : ''}`
                        : `未设置${sec.description ? ` · ${sec.description}` : ''}`}
                    </div>
                  </div>
                  <button
                    type="button"
                    className={`btn sm${sec.set ? '' : ' pri'}`}
                    disabled={offline}
                    data-testid={`plugin-secret-edit-${sec.name}`}
                    onClick={() => setEditingSecret(sec)}
                  >
                    {sec.set ? '修改' : '设置'}
                  </button>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {checkError ? (
          <div className="plg-notice fail plg-block-gap" role="alert">
            <AlertTriangle aria-hidden="true" />
            <span>{checkError}</span>
          </div>
        ) : null}

        {dirty ? (
          <div className="plg-save-bar" data-testid="plugin-save-bar">
            <div className="plg-save-msg">
              <span>设置改了还没保存</span>
              {clearedSecrets.length ? (
                <span className="plg-save-warn">
                  保存新地址前会先清空旧密钥：{clearedSecrets.map((s) => s.title).join('、')}
                </span>
              ) : null}
            </div>
            <div className="plg-save-acts">
              <button
                type="button"
                className="btn sm"
                disabled={savingConfig}
                onClick={() => {
                  setDraft(cloneConfigValues(savedConfigRef.current));
                  setFieldErrors({});
                  setCheckError('');
                  setDirtyGuardOpen(false);
                }}
              >
                还原
              </button>
              <button
                type="button"
                className="btn sm pri"
                disabled={savingConfig || offline}
                data-testid="plugin-config-save"
                onClick={() => void onSaveConfig()}
              >
                {savingConfig ? '检查并保存中…' : '检查并保存'}
              </button>
            </div>
          </div>
        ) : null}
      </section>
      ) : null}

      {upgradeWaiting ? (
        <div className="plg-notice info plg-upgrade-strip" data-testid="plugin-upgrade-strip">
          <span>
            {detail.updates.upgrade_state === 'needs_permission'
              ? `新版本 ${formatPluginVersion(detail.updates.available_version ?? '')} 多要了权限，核对后再升级`
              : `有新版本 ${formatPluginVersion(detail.updates.available_version ?? '')}`}
          </span>
          <button type="button" className="btn sm pri" disabled={offline} onClick={() => setUpgradeModalOpen(true)}>
            查看并升级
          </button>
        </div>
      ) : null}

      {/* 第 3–5 段 · 权限、技术信息、更新和卸载：平时用不上，默认收起 */}
      <details className="plg-more" data-testid="plugin-more">
        <summary className="plg-more-sum">
          <span className="plg-more-t">权限与详细信息</span>
          <span className="plg-more-d">{moreHint}</span>
          <ChevronDown className="plg-more-chev" aria-hidden="true" />
        </summary>
      <section className="st-sec" data-plugin-section="info">
        <div className="st-list st-card plg-block-gap">
          <div className="plg-info-grid">
            <div className="plg-info-row">
              <span className="plg-info-k">插件 ID</span>
              <span className="plg-info-v mono">{detail.id}</span>
            </div>
            <div className="plg-info-row">
              <span className="plg-info-k">来源与发布者</span>
              <span className="plg-info-v">
                {compactPluginSourceNote(detail.meta.source, detail.meta.market_name)} · {formatPluginPublisher(detail.meta.publisher, detail.meta.source)}
              </span>
            </div>
            <div className="plg-info-row">
              <span className="plg-info-k">运行方式</span>
              <span className="plg-info-v">{runtimeWord}</span>
            </div>
            <div className="plg-info-row">
              <span className="plg-info-k">能力</span>
              <span className="plg-info-v plg-caps-inline">
                {detail.meta.capabilities.map((c) => (
                  <span key={c} className="plg-chip short">{PLUGIN_CAP_LABEL[c] ?? c}</span>
                ))}
              </span>
            </div>
            {isManagedBySystem && !showDangerSection ? (
              <div className="plg-info-row">
                <span className="plg-info-k">更新与卸载</span>
                <span className="plg-info-v">随系统版本同步更新，不支持单独卸载</span>
              </div>
            ) : null}
            {homepageHref ? (
              <div className="plg-info-row">
                <span className="plg-info-k">说明主页</span>
                <span className="plg-info-v">
                  <a href={homepageHref} target="_blank" rel="noopener noreferrer" className="plg-link-btn">
                    <span>{homepageHref}</span>
                    <ExternalLink aria-hidden="true" />
                  </a>
                </span>
              </div>
            ) : null}
          </div>
        </div>
        <div className="plg-notice neutral plg-block-gap" data-testid="plugin-boundary-note">
          {detail.meta.runtime_kind === 'process' ? <ShieldCheck aria-hidden="true" /> : <Info aria-hidden="true" />}
          <span>{boundaryNote}</span>
        </div>
        {providesList.length ? (
          <div className="plg-block-gap" data-testid="plugin-provides-list">
            <h4 className="plg-subh">提供的能力</h4>
            <div className="st-list st-card">
              {providesList.map((item) => (
                <div key={item.key} className="plg-perm-row">
                  <Plug aria-hidden="true" />
                  <div>
                    <div className="plg-perm-t">{item.title}</div>
                    <div className="plg-perm-d">{item.detail}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}
        {detail.meta.permissions.length ? (
          <div data-testid="plugin-permissions-list">
            {providesList.length ? <h4 className="plg-subh">申请的权限</h4> : null}
            <div className="st-list st-card">
              {detail.meta.permissions.map((perm) => (
                <div key={perm.key} className="plg-perm-row">
                  <ShieldCheck aria-hidden="true" />
                  <div>
                    <div className="plg-perm-t">{perm.title}</div>
                    <div className="plg-perm-d">{perm.detail}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}
        <div className="plg-more-acts">
          {!isBuiltin ? (
            <button type="button" className="btn sm" data-testid="plugin-open-logs" onClick={() => setLogsOpen(true)}>
              <FileText aria-hidden="true" />
              <span>脱敏日志</span>
            </button>
          ) : null}
          <button
            type="button"
            className="btn sm"
            disabled={restartBusy || offline || !detail.enabled}
            data-testid="plugin-restart-btn"
            onClick={() => void onRestart()}
          >
            <RefreshCw className={restartBusy ? 'plg-spin' : undefined} aria-hidden="true" />
            <span>重启插件</span>
          </button>
        </div>
      </section>

      {/* 第 4 段 · 更新与回滚（内置不可单独更新/回滚模块隐藏空灰大段） */}
      {showUpdatesSection ? (
      <section className="st-sec" data-plugin-section="updates">
        <h4 className="plg-subh">更新与回滚</h4>
        <div className="st-list st-card">
          <div className="st-item plg-item-ctrl">
            <div className="st-item-t">
              <div className="st-item-l">
                {detail.updates.available_version
                  ? `发现新版本 ${formatPluginVersion(detail.updates.available_version)}`
                  : detail.meta.version === 'bundled'
                    ? '随系统版本同步'
                    : `当前 ${versionText}`}
              </div>
              <div className="st-item-d">
                {!detail.updates.can_update && detail.updates.update_disabled_reason
                  ? detail.updates.update_disabled_reason
                  : detail.updates.upgrade_state === 'needs_permission'
                    ? '新版本申请了额外权限，需你核对后手动升级。'
                    : detail.updates.last_note
                      ? `${detail.updates.last_note.text}（${shortWhen(detail.updates.last_note.at)}）`
                      : '已是最新版本'}
              </div>
            </div>
            <div className="plg-ctrl-slot">
              {detail.updates.available_version && detail.updates.can_update ? (
                <button
                  type="button"
                  className="btn sm pri"
                  disabled={offline}
                  data-testid="plugin-upgrade-btn"
                  onClick={() => setUpgradeModalOpen(true)}
                >
                  查看并升级到 {formatPluginVersion(detail.updates.available_version)}
                </button>
              ) : (
                <button
                  type="button"
                  className="btn sm"
                  disabled={checkUpBusy || offline || !detail.updates.can_update}
                  onClick={() => void onCheckUpdates()}
                >
                  {checkUpBusy ? '检查中…' : '检查更新'}
                </button>
              )}
            </div>
          </div>

          <div className="st-item plg-item-inline">
            <div className="st-item-t">
              <div className="st-item-l">允许无新增权限时自动升级</div>
              <div className="st-item-d">
                {!detail.updates.can_update
                  ? detail.updates.update_disabled_reason || '内置插件随 Covey 主程序一起更新'
                  : detail.updates.auto_upgrade_paused === 'global_off'
                    ? '全局自动升级已关，此项暂不触发'
                    : '一旦新版申请更多权限或改名，会自动停住等你确认。'}
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={detail.updates.auto_upgrade}
              aria-label="允许无新增权限时自动升级"
              className={`st-switch${detail.updates.auto_upgrade ? ' on' : ''}`}
              disabled={autoUpBusy || offline || !detail.updates.can_update}
              onClick={() => void onToggleAutoUpgrade()}
            >
              <i />
            </button>
          </div>

          <div className="st-item plg-item-ctrl">
            <div className="st-item-t">
              <div className="st-item-l">
                {detail.updates.previous_version ? `上一版本 ${formatPluginVersion(detail.updates.previous_version)}` : '单步回滚'}
              </div>
              <div className="st-item-d">
                {detail.updates.can_rollback && detail.updates.previous_version
                  ? '升级后如不顺手，可一键退回上一版并跳过当前问题版本。'
                  : detail.updates.rollback_disabled_reason || '还没有可回滚的上一版本备份。'}
              </div>
            </div>
            <button
              type="button"
              className="btn sm"
              disabled={offline || !detail.updates.can_rollback || !detail.updates.previous_version}
              data-testid="plugin-rollback-btn"
              onClick={() => setRollbackOpen(true)}
            >
              <RotateCcw aria-hidden="true" />
              <span>{detail.updates.previous_version ? `回滚到 ${formatPluginVersion(detail.updates.previous_version)}` : '回滚'}</span>
            </button>
          </div>
        </div>
      </section>
      ) : null}

      {/* 第 5 段 · 危险区（内置不可卸载模块隐藏） */}
      {showDangerSection ? (
      <section className="st-sec" data-plugin-section="danger">
        <h4 className="plg-subh">卸载</h4>
        <div className="st-list st-card">
          <div className="st-item plg-item-ctrl">
            <div className="st-item-t">
              <div className="st-item-l">卸载此插件</div>
              <div className="st-item-d">
                {detail.danger.can_uninstall
                  ? '会删掉保存的密钥和登录，本地数据可以在确认时选择保留'
                  : detail.danger.uninstall_disabled_reason || '内置插件不能卸载，不需要时请在上方停用。'}
              </div>
            </div>
            <button
              type="button"
              className="btn sm plg-btn-danger-ghost"
              disabled={offline || !detail.danger.can_uninstall}
              data-testid="plugin-uninstall-btn"
              onClick={() => setUninstallOpen(true)}
            >
              <Trash2 aria-hidden="true" />
              <span>卸载插件</span>
            </button>
          </div>
        </div>
      </section>
      ) : null}
      </details>

      <PluginLogsDrawer
        open={logsOpen}
        pluginId={pluginId}
        pluginName={pluginName}
        onClose={() => setLogsOpen(false)}
      />

      <PluginAuthDialog
        open={authSteps !== null}
        pluginId={pluginId}
        pluginName={pluginName}
        steps={authSteps ?? []}
        supportsPin={(detail.auth_steps ?? []).includes('pin')}
        onClose={closeAuth}
        onSuccess={authDone}
        onOpenLogs={isBuiltin ? undefined : authToLogs}
      />

      <PluginSecretModal
        open={editingSecret !== null}
        pluginId={pluginId}
        secret={editingSecret}
        onClose={() => setEditingSecret(null)}
      />

      <PluginPreviewModal
        open={upgradeModalOpen}
        mode="upgrade"
        pluginId={pluginId}
        pluginName={pluginName}
        currentVersion={detail.meta.version}
        targetVersion={detail.updates.available_version}
        marketId={summaryItem?.market_id}
        activeOp={activeOp}
        onClose={() => setUpgradeModalOpen(false)}
        onCommittedDone={({ openAuth }) => {
          setUpgradeModalOpen(false);
          void detailQ.refetch();
          if (openAuth) setAuthSteps(account.steps.length ? account.steps : [{}]);
        }}
      />

      {detail.updates.previous_version ? (
        <PluginRollbackModal
          open={rollbackOpen}
          pluginId={pluginId}
          pluginName={pluginName}
          currentVersion={detail.meta.version}
          previousVersion={detail.updates.previous_version}
          onClose={() => setRollbackOpen(false)}
        />
      ) : null}

      <PluginUninstallModal
        open={uninstallOpen}
        pluginId={pluginId}
        pluginName={pluginName}
        hasDataDir={detail.danger.has_data_dir}
        dataSizeHint={detail.danger.data_size_hint}
        onClose={() => setUninstallOpen(false)}
        onUninstalled={() => {
          setUninstallOpen(false);
          void navigate(PLUGINS_TO);
        }}
      />
    </div>
  );
};
