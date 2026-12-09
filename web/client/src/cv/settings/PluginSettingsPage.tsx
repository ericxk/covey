/**
 * 插件独立设置子页（路由 /settings/plugins/:pluginId/pages/:pageId）：
 * 通过标准 workbench_view / workbench_action RPC 拉取与提交声明式区块（零 HTML / 零 iframe），
 * 支持 notice 提示条、fields 设置卡（boolean + confirm_off、4 级 model_binding、select、text、status）与 remote_list 远程搜索白名单列表。
 */
import React, { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowLeft, Info, LogIn, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import type {
  ModelCatalogHarness,
  PluginRemoteListCandidate,
  PluginRemoteListItem,
  PluginSettingsFieldItem,
  PluginSettingsPageEntry,
  PluginSettingsSection,
  PluginSettingsViewData,
} from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { PLUGINS_TO, enumControlKind, statusLinkHref } from '../plugins';
import { sendOp } from '../sendOp';
import { ConfirmOffSwitch, PluginModelBindingPicker, PluginRemoteList } from './PluginSettingsControls';

const TONE_CLASS: Record<string, string> = {
  done: 'done',
  run: 'run',
  wait: 'wait',
  fail: 'fail',
  stop: 'stop',
};

const TextActionRow: React.FC<{
  field: PluginSettingsFieldItem;
  disabled: boolean;
  busy: boolean;
  onSave: (val: string) => Promise<void>;
}> = ({ field, disabled, busy, onSave }) => {
  const initial: string = typeof field.value === 'string' ? field.value : '';
  const [val, setVal] = useState<string>(initial);
  useEffect(() => {
    setVal(initial);
  }, [initial]);
  const changed: boolean = val !== initial;
  return (
    <div className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
      <div className="st-item-t">
        <div className="st-item-l">{field.label}</div>
        {field.description ? <div className="st-item-d">{field.description}</div> : null}
      </div>
      <div className="plg-ctrl-slot">
        <input
          type="text"
          className="plg-input"
          value={val}
          disabled={disabled || busy || field.disabled}
          placeholder={field.placeholder}
          aria-label={field.label}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setVal(e.target.value)}
        />
        {changed ? (
          <button
            type="button"
            className="btn sm pri"
            disabled={disabled || busy}
            onClick={() => void onSave(val)}
          >
            {busy ? '保存中…' : '保存'}
          </button>
        ) : null}
      </div>
    </div>
  );
};

export const PluginSettingsPage: React.FC<{
  pluginId: string;
  pluginName: string;
  page: PluginSettingsPageEntry;
  modelCatalog: readonly ModelCatalogHarness[];
  fallbackModelOptions: ReadonlyArray<{ value: string; label: string }>;
  offline: boolean;
  /** 在插件详情页里就地展开：不画返回键、标题栏和刷新键，只留一行小标题 */
  inline?: boolean;
  /** 当前运行模式暂不支持该子页时的柔和说明（不发起注定报错的 RPC、不展示红框） */
  unavailableNotice?: string | null;
}> = ({
  pluginId,
  pluginName,
  page,
  modelCatalog,
  fallbackModelOptions,
  offline,
  inline = false,
  unavailableNotice = null,
}) => {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [loading, setLoading] = useState<boolean>(!unavailableNotice);
  const [view, setView] = useState<PluginSettingsViewData | null>(null);
  const [errMsg, setErrMsg] = useState<string>('');
  const [errCode, setErrCode] = useState<string>('');
  const [busyKey, setBusyKey] = useState<string>('');

  const loadView = useCallback(async (silent = false): Promise<void> => {
    if (!silent) setLoading(true);
    setErrMsg('');
    setErrCode('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'workbench_view',
          plugin_id: pluginId,
          entry_id: page.id,
          route: page.route || page.id,
        },
      },
      qc,
    );
    setLoading(false);
    if (res.phase !== 'done') {
      setErrMsg(res.message || '设置页没读出来，稍后再试');
      return;
    }
    const data = (res.data ?? {}) as PluginSettingsViewData;
    if (data.ok === false || data.error_code) {
      setErrCode(data.error_code || 'rpc_error');
      setErrMsg(data.error_text || data.reauth_hint || '插件暂时无法提供设置数据');
      return;
    }
    setView(data);
  }, [pluginId, page.id, page.route, qc]);

  useEffect(() => {
    if (unavailableNotice) {
      setLoading(false);
      setErrMsg('');
      setErrCode('');
      return;
    }
    void loadView(false);
  }, [loadView, unavailableNotice]);

  const runAction = useCallback(async (
    actionId: string,
    payload: Record<string, unknown>,
    keyForBusy: string,
  ): Promise<Record<string, unknown> | null> => {
    if (offline) {
      toast.error('当前已离线，暂时不能修改');
      return null;
    }
    setBusyKey(keyForBusy);
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'workbench_action',
          plugin_id: pluginId,
          entry_id: page.id,
          action_id: actionId,
          client_action_id: newOpId().slice(0, 40),
          payload,
        },
      },
      qc,
    );
    setBusyKey('');
    if (res.phase !== 'done') {
      toast.error(res.message || '操作没成功');
      return null;
    }
    const data = (res.data ?? {}) as Record<string, unknown>;
    if (data.ok === false || typeof data.error_code === 'string') {
      toast.error(String(data.error_text || data.reauth_hint || '操作未通过'));
      return null;
    }
    if (typeof data.toast === 'string' && data.toast) {
      toast.success(data.toast);
    }
    return data;
  }, [offline, pluginId, page.id, qc]);

  const pageTitle: string = view?.title || page.title;
  const backUrl = `${PLUGINS_TO}/${encodeURIComponent(pluginId)}`;

  return (
    <div className={inline ? 'plg-page-inline' : 'plg-root'} data-testid={`plugin-settings-page-${page.id}`}>
      {inline ? <h3 className="plg-sec-t">{pageTitle}</h3> : (<>
      <div className="plg-det-nav">
        <button
          type="button"
          className="plg-back-btn"
          data-testid="plugin-page-back"
          onClick={() => void navigate(backUrl)}
        >
          <ArrowLeft aria-hidden="true" />
          <span>返回 {pluginName}</span>
        </button>
      </div>

      <div className="plg-page-hd">
        <div>
          <h2 className="st-ph">{pageTitle}</h2>
          {view?.summary || page.description ? (
            <p className="st-lead">{view?.summary || page.description}</p>
          ) : null}
        </div>
        <button
          type="button"
          className="btn sm"
          disabled={loading || offline}
          data-testid="plugin-page-refresh"
          onClick={() => void loadView(false)}
        >
          <RefreshCw aria-hidden="true" />
          <span>刷新</span>
        </button>
      </div>
      </>)}

      {unavailableNotice ? (
        <div className="plg-notice neutral plg-block-gap" role="status" data-testid="plugin-page-unavailable">
          <Info aria-hidden="true" />
          <span>{unavailableNotice}</span>
        </div>
      ) : loading && !view ? (
        <div className="st-list st-card plg-block-gap" aria-busy="true">
          <div className="st-item"><div className="st-item-d">正在读…</div></div>
        </div>
      ) : errMsg ? (
        <div className="plg-notice fail plg-block-gap" role="alert" data-testid="plugin-page-error">
          <AlertTriangle aria-hidden="true" />
          <div className="plg-page-err-body">
            <span>{errMsg}</span>
            {errCode === 'auth_expired' || errCode === 'permission_denied' ? (
              <button
                type="button"
                className="btn sm pri"
                onClick={() => void navigate(`${backUrl}?action=login`)}
              >
                <LogIn aria-hidden="true" />
                <span>去登录</span>
              </button>
            ) : (
              <button type="button" className="btn sm" onClick={() => void loadView(false)}>重试</button>
            )}
          </div>
        </div>
      ) : (
        (view?.sections ?? []).map((sec: PluginSettingsSection) => {
          if (sec.kind === 'notice' && sec.text) {
            const cls = sec.tone === 'fail' ? 'fail' : sec.tone === 'warn' ? 'warn' : 'info';
            return (
              <div key={sec.id} className={`plg-notice ${cls} plg-block-gap`}>
                {sec.tone === 'info' ? <Info aria-hidden="true" /> : <AlertTriangle aria-hidden="true" />}
                <span>{sec.text}</span>
              </div>
            );
          }

          if (sec.kind === 'fields') {
            return (
              <section key={sec.id} className="st-sec" data-testid={`plugin-page-sec-${sec.id}`}>
                {sec.title ? <h3 className="st-h">{sec.title}</h3> : null}
                {sec.description ? <p className="st-lead">{sec.description}</p> : null}
                <div className="st-list st-card plg-block-gap">
                  {(sec.fields ?? []).map((field: PluginSettingsFieldItem) => {
                    const actionId = field.action_id || `set_${field.key}`;
                    const isBusy = busyKey === `field:${field.key}`;

                    if (field.type === 'boolean') {
                      return (
                        <ConfirmOffSwitch
                          key={field.key}
                          label={field.label}
                          description={field.description}
                          checked={Boolean(field.value)}
                          confirmOff={field.confirm_off}
                          disabled={offline || field.disabled}
                          busy={isBusy}
                          testId={`plugin-page-field-${field.key}`}
                          onChange={async (next: boolean) => {
                            const out = await runAction(actionId, { key: field.key, value: next }, `field:${field.key}`);
                            if (out) await loadView(true);
                          }}
                        />
                      );
                    }

                    if (field.type === 'model_binding') {
                      return (
                        <div key={field.key} className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
                          <div className="st-item-t">
                            <div className="st-item-l">{field.label}</div>
                            {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          </div>
                          <div className="plg-ctrl-slot">
                            <PluginModelBindingPicker
                              title={field.label}
                              value={field.value}
                              outputType="object"
                              catalog={modelCatalog}
                              fallbackOptions={fallbackModelOptions}
                              disabled={offline || isBusy || field.disabled}
                              testId={`plugin-page-mb-${field.key}`}
                              onChange={(nextVal) => {
                                void runAction(actionId, { key: field.key, value: nextVal }, `field:${field.key}`)
                                  .then((out) => {
                                    if (out) void loadView(true);
                                  });
                              }}
                            />
                          </div>
                        </div>
                      );
                    }

                    if (field.type === 'select') {
                      const opts = field.options ?? [];
                      const cur = typeof field.value === 'string' ? field.value : '';
                      return (
                        <div key={field.key} className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
                          <div className="st-item-t">
                            <div className="st-item-l">{field.label}</div>
                            {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          </div>
                          <div className="plg-ctrl-slot">
                            {enumControlKind(opts.map((o) => o.label)) === 'seg' ? (
                              <div className="st-seg" role="group" aria-label={field.label}>
                                {opts.map((o) => (
                                  <button
                                    key={o.value}
                                    type="button"
                                    className={cur === o.value ? 'on' : ''}
                                    disabled={offline || isBusy || field.disabled}
                                    onClick={() => {
                                      if (o.value === cur) return;
                                      void runAction(actionId, { key: field.key, value: o.value }, `field:${field.key}`)
                                        .then((out) => { if (out) void loadView(true); });
                                    }}
                                  >
                                    {o.label}
                                  </button>
                                ))}
                              </div>
                            ) : (
                              <select
                                className="plg-select"
                                value={cur}
                                disabled={offline || isBusy || field.disabled}
                                aria-label={field.label}
                                onChange={(e: React.ChangeEvent<HTMLSelectElement>) => {
                                  void runAction(actionId, { key: field.key, value: e.target.value }, `field:${field.key}`)
                                    .then((out) => { if (out) void loadView(true); });
                                }}
                              >
                                {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                              </select>
                            )}
                          </div>
                        </div>
                      );
                    }

                    if (field.type === 'text') {
                      return (
                        <TextActionRow
                          key={field.key}
                          field={field}
                          disabled={offline}
                          busy={isBusy}
                          onSave={async (nextText: string) => {
                            const out = await runAction(actionId, { key: field.key, value: nextText }, `field:${field.key}`);
                            if (out) await loadView(true);
                          }}
                        />
                      );
                    }

                    // status 只读状态行；带 link_url 时能点的给链接，点不了的（本机地址、网页不在本机打开）只写地址
                    const tone = TONE_CLASS[field.tone || 'stop'] || 'stop';
                    const linkHref: string = statusLinkHref(field.link_url, window.location.hostname);
                    return (
                      <div key={field.key} className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
                        <div className="st-item-t">
                          <div className="st-item-l plg-title-inline">
                            <span>{field.label}</span>
                            {field.status_text ? (
                              <span className={`plg-pill short ${tone}`}>{field.status_text}</span>
                            ) : null}
                          </div>
                          {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          {linkHref ? (
                            <div className="st-item-d">
                              <a href={linkHref} target="_blank" rel="noopener noreferrer" data-testid={`plugin-page-link-${field.key}`}>
                                {field.link_url}
                              </a>
                            </div>
                          ) : field.link_url ? (
                            <div className="st-item-d">在这台机器上打开：{field.link_url}</div>
                          ) : null}
                        </div>
                        {field.button_label && field.button_action_id ? (
                          <div className="plg-ctrl-slot">
                            <button
                              type="button"
                              className="btn sm"
                              disabled={offline || isBusy || field.disabled}
                              onClick={() => {
                                void runAction(field.button_action_id!, { key: field.key }, `field:${field.key}`)
                                  .then((out) => { if (out) void loadView(true); });
                              }}
                            >
                              {field.button_label}
                            </button>
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          }

          if (sec.kind === 'remote_list') {
            return (
              <PluginRemoteList
                key={sec.id}
                sectionId={sec.id}
                title={sec.title}
                description={sec.description}
                searchPlaceholder={sec.search_placeholder}
                emptyText={sec.empty_text}
                addOptions={sec.add_options}
                items={sec.items ?? []}
                disabled={offline}
                onSearch={async (query, opts) => {
                  const actId = sec.search_action_id || 'search';
                  const res = await sendOp(
                    {
                      op_id: newOpId(),
                      kind: 'plugin_op',
                      payload: {
                        action: 'workbench_view',
                        plugin_id: pluginId,
                        entry_id: page.id,
                        route: `${page.route || page.id}:${actId}`,
                        params: { section_id: sec.id, query, options: opts },
                      },
                    },
                    qc,
                  );
                  if (res.phase !== 'done') {
                    throw new Error(res.message || '查找失败');
                  }
                  const data = (res.data ?? {}) as Record<string, unknown>;
                  if (data.ok === false || typeof data.error_code === 'string') {
                    throw new Error(String(data.error_text || '查找失败'));
                  }
                  return Array.isArray(data.candidates) ? (data.candidates as PluginRemoteListCandidate[]) : [];
                }}
                onAdd={async (cand, opts) => {
                  const out = await runAction(
                    sec.add_action_id || 'add',
                    { section_id: sec.id, id: cand.id, candidate: cand, options: opts },
                    `rl:add:${cand.id}`,
                  );
                  if (out) {
                    await loadView(true);
                    return true;
                  }
                  return false;
                }}
                onTogglePause={async (item: PluginRemoteListItem, pause: boolean) => {
                  const actId = pause ? (sec.pause_action_id || 'pause') : (sec.resume_action_id || 'resume');
                  const out = await runAction(actId, { section_id: sec.id, id: item.id, paused: pause }, `rl:pause:${item.id}`);
                  if (out) await loadView(true);
                }}
                onRemove={async (item: PluginRemoteListItem) => {
                  const out = await runAction(sec.remove_action_id || 'remove', { section_id: sec.id, id: item.id }, `rl:rm:${item.id}`);
                  if (out) await loadView(true);
                }}
              />
            );
          }

          return null;
        })
      )}
    </div>
  );
};
