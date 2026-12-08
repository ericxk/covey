/**
 * 网页设置「插件中心」（样张 A：760px 单列钻取版）：
 * - 默认首屏展示已装插件列表（需介入置顶），顶部支持「已安装 / 插件市场」分段切换；
 * - 双源静态市场（官方开源 + 公司私有），5 分钟前端内存缓存、250ms 防抖搜索、官方源验签失败红条锁死；
 * - 点击已装插件原地钻取到 /settings/plugins/:id 5 段式详情页，安装回执含 op.next === 'auth' 自动衔接登录弹窗（一次性内存集合）；
 * - 兼容未升级的旧 Bridge（settings.ops 不含 plugin_op）：零 /api/plugins/* 与 plugin_op 请求，温和展示升级提示和旧版只读扩展清单。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Download,
  Lock,
  MessageSquare,
  Plug,
  RefreshCw,
  Search,
  ShieldCheck,
  Store,
  X,
} from 'lucide-react';
import type {
  PluginActiveOp,
  PluginCatalogItem,
  PluginCatalogResult,
  PluginIndexData,
  PluginIndexItem,
  PluginMarketSourceMeta,
  SettingsAbout,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { toast } from 'sonner';
import { shortWhen } from '../format';
import { HScroll } from '../m/HScroll';
import {
  PLUGIN_CATEGORY_LABEL,
  PLUGIN_SOURCE_LABEL,
  PLUGIN_STATUS_META,
  PLUGINS_TAB,
  PLUGINS_TO,
  buildMarketSourceOptions,
  builtinRowBadge,
  filterMarketItems,
  formatPluginPublisher,
  formatPluginVersion,
  isValidPluginId,
  marketCardState,
  marketEmptyState,
  marketSourceBanner,
  marketSourceTrustInfo,
  parsePluginsQuery,
  pickPluginCardCaps,
  pluginNeedsAttention,
  pluginRowStateHint,
  pluginRowSummary,
  resolveMarketSourceValue,
  shouldAutoSyncEmptyMarket,
  shouldUseSourceSelect,
  splitInstalledPlugins,
} from '../plugins';
import { sendOp } from '../sendOp';
import { PluginDetail } from './PluginDetail';
import { PluginPreviewModal } from './PluginModals';

/** 一次性内存集合：安装回执携带 op.next === 'auth' 时自动拉起一次登录弹窗，刷新不重复 */
const pendingAuthIds = new Set<string>();

/** 市场全量目录 5 分钟内存缓存（不轮询，避免挤占容器配额） */
const CATALOG_CACHE_MS = 5 * 60 * 1000;
let catalogCache: { at: number; data: PluginCatalogResult } | null = null;

export const PluginsTab: React.FC<{
  supported: boolean;
  sub?: string;
  pageId?: string;
  index: PluginIndexData | null;
  indexLoading: boolean;
  indexError: boolean;
  about: SettingsAbout | null;
  onRetryIndex: () => void;
}> = ({ supported, sub, pageId, index, indexLoading, indexError, about, onRetryIndex }) => {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const isDesktop: boolean = useIsDesktop();
  const [sp, setSp] = useSearchParams();
  const qState = useMemo(() => parsePluginsQuery(sp), [sp]);

  // 市场目录状态
  const [catalog, setCatalog] = useState<PluginCatalogResult | null>(() =>
    catalogCache && Date.now() - catalogCache.at < CATALOG_CACHE_MS ? catalogCache.data : null,
  );
  const [catalogLoading, setCatalogLoading] = useState<boolean>(false);
  const [catalogErr, setCatalogErr] = useState<string>('');
  const [searchInput, setSearchInput] = useState<string>(qState.q);
  const [debouncedQ, setDebouncedQ] = useState<string>(qState.q);
  const [checkUpBusy, setCheckUpBusy] = useState<boolean>(false);
  const [syncMarketBusy, setSyncMarketBusy] = useState<boolean>(false);
  const [previewReq, setPreviewReq] = useState<{
    mode: 'install' | 'upgrade';
    pluginId: string;
    pluginName: string;
    currentVersion?: string;
    targetVersion?: string;
    marketId?: string;
  } | null>(null);

  const searchTimerRef = useRef<number>(0);
  const autoSyncAttemptedRef = useRef<boolean>(false);

  // 搜索词 250ms 防抖同步到 URL
  useEffect(() => {
    setSearchInput(qState.q);
    setDebouncedQ(qState.q);
  }, [qState.q]);

  const onSearchChange = (next: string): void => {
    setSearchInput(next);
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    searchTimerRef.current = window.setTimeout(() => {
      setDebouncedQ(next);
      const updated = new URLSearchParams(sp);
      if (next.trim()) updated.set('q', next.trim());
      else updated.delete('q');
      setSp(updated, { replace: true });
    }, 250);
  };

  useEffect(() => () => {
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
  }, []);

  const updateQuery = useCallback((patch: Record<string, string | null>): void => {
    const next = new URLSearchParams(sp);
    for (const [k, v] of Object.entries(patch)) {
      if (!v || v === 'all') next.delete(k);
      else next.set(k, v);
    }
    setSp(next, { replace: true });
  }, [sp, setSp]);

  const fetchCatalog = useCallback(async (force: boolean): Promise<void> => {
    if (!supported) return;
    if (!force && catalogCache && Date.now() - catalogCache.at < CATALOG_CACHE_MS) {
      setCatalog(catalogCache.data);
      return;
    }
    setCatalogLoading(true);
    setCatalogErr('');
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'catalog_fetch' } },
      qc,
      undefined,
      undefined,
      25_000,
    );
    setCatalogLoading(false);
    if (res.phase !== 'done' || !res.data) {
      setCatalogErr(res.message || '市场目录暂时没拉到，稍后点重试');
      return;
    }
    const data = res.data as PluginCatalogResult;
    catalogCache = { at: Date.now(), data };
    setCatalog(data);
  }, [supported, qc]);

  useEffect(() => {
    if (!supported || sub || qState.view !== 'market') return;
    void fetchCatalog(false);
  }, [supported, sub, qState.view, fetchCatalog]);

  const { installed: installedPlugins, builtin: builtinExtensions } = useMemo(
    () => splitInstalledPlugins(index?.items ?? []),
    [index?.items],
  );
  const allInstalledItems: PluginIndexItem[] = useMemo(
    () => [...installedPlugins, ...builtinExtensions],
    [installedPlugins, builtinExtensions],
  );
  const installedById = useMemo(
    () => new Map<string, PluginIndexItem>(allInstalledItems.map((it: PluginIndexItem) => [it.id, it])),
    [allInstalledItems],
  );
  const activeOpByPlugin = useMemo(() => {
    const m = new Map<string, PluginActiveOp>();
    for (const op of index?.active_ops ?? []) m.set(op.plugin_id, op);
    return m;
  }, [index?.active_ops]);

  const markets: PluginMarketSourceMeta[] = useMemo(
    () => (catalog?.markets?.length ? catalog.markets : index?.markets ?? []),
    [catalog?.markets, index?.markets],
  );
  const sourceOptions = useMemo(() => buildMarketSourceOptions(markets), [markets]);
  const useSourceSelect: boolean = shouldUseSourceSelect(markets, isDesktop);
  const activeSource: string = useMemo(
    () => resolveMarketSourceValue(qState.source, markets, sourceOptions),
    [qState.source, markets, sourceOptions],
  );
  const effectiveSource: string = sourceOptions.length > 0 ? activeSource : 'all';
  const hasMarketFilter: boolean = effectiveSource !== 'all' || qState.cat !== 'all' || Boolean(debouncedQ.trim());

  const quarantinedMarketIds = useMemo(
    () => new Set<string>(
      markets
        .filter((m: PluginMarketSourceMeta) => Boolean(marketSourceBanner(m)?.locked))
        .map((m: PluginMarketSourceMeta) => m.id),
    ),
    [markets],
  );
  const filteredMarket: PluginCatalogItem[] = useMemo(
    () => filterMarketItems(catalog?.items ?? [], { source: effectiveSource, cat: qState.cat, q: debouncedQ }),
    [catalog?.items, effectiveSource, qState.cat, debouncedQ],
  );

  const offline: boolean = indexError && Boolean(index);

  const onSyncMarket = useCallback(async (marketId?: string, opts?: { silent?: boolean }): Promise<void> => {
    if (syncMarketBusy || offline) return;
    setSyncMarketBusy(true);
    try {
      const res = await sendOp(
        { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'market_sync', ...(marketId ? { market_id: marketId } : {}) } },
        qc,
        undefined,
        undefined,
        25_000,
      );
      if (res.phase !== 'done') {
        if (!opts?.silent) toast.error(res.message || '刷新市场源没成功');
        return;
      }
      catalogCache = null;
      await fetchCatalog(true);
      if (!opts?.silent) toast.success('已刷新市场索引');
    } finally {
      setSyncMarketBusy(false);
    }
  }, [syncMarketBusy, offline, qc, fetchCatalog]);

  // 空缓存且无筛选进入商店时自动同步一次市场目录，避免首屏误报“没有找到匹配的插件”
  useEffect(() => {
    if (
      !shouldAutoSyncEmptyMarket({
        supported: supported && !sub,
        offline,
        view: qState.view,
        catalogLoaded: catalog !== null && !catalogLoading && !catalogErr,
        catalogItemCount: catalog?.items?.length ?? 0,
        hasFilter: hasMarketFilter,
        alreadyAttempted: autoSyncAttemptedRef.current,
        busy: syncMarketBusy,
      })
    ) {
      return;
    }
    autoSyncAttemptedRef.current = true;
    void onSyncMarket(undefined, { silent: true });
  }, [supported, sub, offline, qState.view, catalog, catalogLoading, catalogErr, hasMarketFilter, syncMarketBusy, onSyncMarket]);

  // 旧 Bridge 兼容态：不发任何 plugin_op / /api/plugins/* 请求，零红字报错
  if (!supported) {
    const oldExts: string[] = about?.extensions ?? [];
    return (
      <div className="plg-root" data-testid="plugins-legacy-compat">
        <div className="plg-head-row">
          <h2 className="st-ph">{PLUGINS_TAB.label}</h2>
        </div>
        <div className="plg-notice neutral">
          <Plug aria-hidden="true" />
          <span>当前本机 Covey 还未升级到支持网页插件中心的版本，更新 Covey 后即可在这里逛市场、装卸插件和扫码登录。</span>
        </div>
        <section className="st-sec">
          <h3 className="st-h">当前已加载的扩展（只读）</h3>
          <div className="st-list st-card">
            {oldExts.length ? (
              oldExts.map((name: string) => (
                <div key={name} className="st-item">
                  <div className="st-item-t">
                    <div className="st-item-l mono">{name}</div>
                    <div className="st-item-d">当前由本机旧版配置托管</div>
                  </div>
                </div>
              ))
            ) : (
              <div className="st-item">
                <div className="st-item-t">
                  <div className="st-item-d">还没有启用扩展</div>
                </div>
              </div>
            )}
          </div>
          <p className="st-note">
            可先前往<Link className="st-inline-link" to="/settings/upgrade">「更新」</Link>升级 Covey，再回来管理插件。
          </p>
        </section>
      </div>
    );
  }

  // 钻取单插件 5 段式详情页（/settings/plugins/:id）
  if (sub) {
    if (!isValidPluginId(sub)) {
      return (
        <div className="plg-root">
          <div className="st-empty">
            <p>插件标识格式不对</p>
            <Link className="btn sm" to={PLUGINS_TO}>返回插件列表</Link>
          </div>
        </div>
      );
    }
    const wantAutoAuth: boolean = qState.action === 'login' || pendingAuthIds.has(sub);
    return (
      <PluginDetail
        pluginId={sub}
        pageId={pageId}
        summaryItem={installedById.get(sub)}
        activeOp={activeOpByPlugin.get(sub)}
        offline={indexError && Boolean(index)}
        autoOpenAuth={wantAutoAuth}
        autoOpenLogs={qState.drawer === 'logs'}
        onConsumeAutoAuth={() => {
          pendingAuthIds.delete(sub);
          if (qState.action === 'login') updateQuery({ action: null });
        }}
      />
    );
  }

  const runningInstalledCount: number = installedPlugins.filter(
    (it: PluginIndexItem) => it.status === 'running' || it.status === 'stopped',
  ).length;
  const installedAttnCount: number = installedPlugins.filter(pluginNeedsAttention).length;
  const builtinAttnCount: number = builtinExtensions.filter(pluginNeedsAttention).length;

  const onCheckAllUpdates = async (): Promise<void> => {
    if (checkUpBusy || offline) return;
    setCheckUpBusy(true);
    const res = await sendOp({ op_id: newOpId(), kind: 'plugin_op', payload: { action: 'check_updates' } }, qc);
    setCheckUpBusy(false);
    if (res.phase !== 'done') {
      toast.error(res.message || '检查更新没成功');
      return;
    }
    toast.success(res.message || '已检查全部插件更新');
  };

  const onInstallCommittedDone = ({ pluginId, openAuth }: { pluginId: string; openAuth: boolean }): void => {
    setPreviewReq(null);
    catalogCache = null;
    if (openAuth) pendingAuthIds.add(pluginId);
    void navigate(`${PLUGINS_TO}/${encodeURIComponent(pluginId)}`);
  };

  const renderPluginRow = (item: PluginIndexItem, isBuiltin: boolean): React.ReactNode => {
    const st = PLUGIN_STATUS_META[item.status] ?? PLUGIN_STATUS_META.stopped;
    const isChannel: boolean = item.capabilities.includes('channel');
    const summaryText: string = pluginRowSummary(item);
    const stateHint = pluginRowStateHint(item);
    const specialBadge = isBuiltin ? builtinRowBadge(item) : null;
    const cardCaps: string[] = isBuiltin ? [] : pickPluginCardCaps(item, 2);

    return (
      <button
        key={item.id}
        type="button"
        className="plg-row"
        data-testid={`plugin-row-${item.id}`}
        onClick={() => void navigate(`${PLUGINS_TO}/${encodeURIComponent(item.id)}`)}
      >
        <span className={`plg-ico ${st.tone}`} aria-hidden="true">
          {isChannel ? <MessageSquare /> : <Plug />}
        </span>
        <span className="plg-row-body">
          <span className="plg-row-top">
            <span className="plg-row-name">{item.name}</span>
            {!isBuiltin ? (
              <>
                <span className="plg-row-ver mono">{formatPluginVersion(item.version)}</span>
                <span className="plg-chip short">{PLUGIN_SOURCE_LABEL[item.source] ?? item.source}</span>
                {cardCaps.map((capLabel: string) => (
                  <span key={capLabel} className="plg-chip short">{capLabel}</span>
                ))}
                {item.unofficial ? <span className="plg-chip short risk">非官方协议</span> : null}
              </>
            ) : specialBadge ? (
              <span className={`plg-chip short${specialBadge.tone === 'wait' ? ' risk' : ''}`}>
                {specialBadge.label}
              </span>
            ) : null}
          </span>
          {summaryText ? <span className="plg-row-desc">{summaryText}</span> : null}
          {stateHint ? (
            <span className={`plg-row-hint ${stateHint.tone}`} data-testid={`plugin-row-hint-${item.id}`}>
              {stateHint.text}
            </span>
          ) : null}
        </span>
        <span className="plg-row-right">
          {item.upgradable_to ? (
            <span className="plg-chip short accent">有新版 {formatPluginVersion(item.upgradable_to)}</span>
          ) : null}
          <span className={`plg-pill short ${st.tone}`}>
            <i className="plg-pill-dot" aria-hidden="true" />
            <span>{st.label}</span>
          </span>
          <ChevronRight className="plg-row-go" aria-hidden="true" />
        </span>
      </button>
    );
  };

  const pendingAutoSync: boolean = shouldAutoSyncEmptyMarket({
    supported: supported && !sub,
    offline,
    view: qState.view,
    catalogLoaded: catalog !== null && !catalogLoading && !catalogErr,
    catalogItemCount: catalog?.items?.length ?? 0,
    hasFilter: hasMarketFilter,
    alreadyAttempted: autoSyncAttemptedRef.current,
    busy: syncMarketBusy,
  });

  const emptyInfo = marketEmptyState({
    totalCount: catalog?.items?.length ?? 0,
    hasFilter: hasMarketFilter,
    syncing: syncMarketBusy || pendingAutoSync || catalogLoading,
    offline,
  });

  return (
    <div className="plg-root" data-testid="plugins-page">
      <div className="plg-head-row">
        <h2 className="st-ph">{PLUGINS_TAB.label}</h2>
        <div className="st-seg" role="tablist" aria-label="插件视图切换" data-testid="plugins-view-switch">
          <button
            type="button"
            role="tab"
            aria-selected={qState.view === 'installed'}
            className={qState.view === 'installed' ? 'on' : ''}
            data-testid="plugins-tab-installed"
            onClick={() => updateQuery({ view: null, source: null, cat: null, q: null })}
          >
            已安装{installedPlugins.length ? ` (${installedPlugins.length})` : ''}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={qState.view === 'market'}
            className={qState.view === 'market' ? 'on' : ''}
            data-testid="plugins-tab-market"
            onClick={() => updateQuery({ view: 'market' })}
          >
            插件市场
          </button>
        </div>
      </div>

      {offline ? (
        <div className="plg-notice warn" role="status" data-testid="plugins-offline-banner">
          <AlertTriangle aria-hidden="true" />
          <span>当前连不上本机 Bridge，暂展示上次同步状态，安装与配置改动暂时置灰。</span>
          <button type="button" className="plg-link-btn" onClick={onRetryIndex}>重试</button>
        </div>
      ) : null}

      {qState.view === 'installed' ? (
        <div data-testid="plugins-installed-view">
          {indexLoading && !index ? (
            <div className="st-skel" aria-busy="true">
              <div className="st-skel-card">
                <div className="st-skel-row" />
                <div className="st-skel-row" />
                <div className="st-skel-row" />
              </div>
            </div>
          ) : !installedPlugins.length && !builtinExtensions.length ? (
            <div className="plg-empty-card" data-testid="plugins-empty-state">
              <span className="plg-ico" aria-hidden="true"><Store /></span>
              <h3>还没有安装插件</h3>
              <p>装一个消息渠道或外部工具就能直接用，配置与登录都在这一页搞定。</p>
              <button
                type="button"
                className="btn pri"
                onClick={() => updateQuery({ view: 'market' })}
              >
                去插件市场逛逛
              </button>
            </div>
          ) : (
            <>
              <section className="plg-sec" data-testid="plugins-installed-section">
                <div className="plg-sec-head">
                  <div className="plg-sec-title-wrap">
                    <h3 className="plg-sec-title">
                      已安装插件{installedPlugins.length ? ` (${installedPlugins.length})` : ''}
                    </h3>
                    {installedPlugins.length ? (
                      <span className="plg-summary-txt">
                        {runningInstalledCount} 个可用
                        {installedAttnCount > 0 ? ` · ${installedAttnCount} 个待处理` : ''}
                      </span>
                    ) : null}
                  </div>
                  {installedPlugins.length ? (
                    <button
                      type="button"
                      className="btn sm"
                      disabled={checkUpBusy || offline}
                      onClick={() => void onCheckAllUpdates()}
                    >
                      <RefreshCw className={checkUpBusy ? 'plg-spin' : undefined} aria-hidden="true" />
                      <span>{checkUpBusy ? '检查中…' : '检查更新'}</span>
                    </button>
                  ) : null}
                </div>

                {installedPlugins.length ? (
                  <div className="st-list st-card" data-testid="plugins-installed-list">
                    {installedPlugins.map((item: PluginIndexItem) => renderPluginRow(item, false))}
                  </div>
                ) : (
                  <div className="plg-installed-empty" data-testid="plugins-installed-empty">
                    <span className="plg-ico" aria-hidden="true"><Store /></span>
                    <div className="plg-installed-empty-body">
                      <div className="plg-installed-empty-title">还没有从插件市场安装插件</div>
                      <div className="plg-installed-empty-desc">
                        消息渠道、外部工具和更多模型入口可以在插件市场一键安装与升级。
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn sm pri"
                      data-testid="plugins-go-market-btn"
                      onClick={() => updateQuery({ view: 'market' })}
                    >
                      去插件市场逛逛
                    </button>
                  </div>
                )}
              </section>

              {builtinExtensions.length ? (
                <section className="plg-sec" data-testid="plugins-builtin-section">
                  <div className="plg-sec-head">
                    <div className="plg-sec-title-wrap">
                      <h3 className="plg-sec-title">系统内置扩展 ({builtinExtensions.length})</h3>
                      {builtinAttnCount > 0 ? (
                        <span className="plg-summary-txt">{builtinAttnCount} 个待处理</span>
                      ) : null}
                    </div>
                  </div>
                  <p className="plg-sec-lead">
                    随 Covey 版本一起升级，不需要去插件市场安装，可点进去启停或查看说明。
                  </p>
                  <div className="st-list st-card" data-testid="plugins-builtin-list">
                    {builtinExtensions.map((item: PluginIndexItem) => renderPluginRow(item, true))}
                  </div>
                </section>
              ) : null}
            </>
          )}
        </div>
      ) : (
        <div data-testid="plugins-market-view">
          {markets.length ? (
            <div className="plg-source-strip" data-testid="plugins-market-sources">
              <div className="plg-source-items">
                {markets.map((m: PluginMarketSourceMeta) => {
                  const trust = marketSourceTrustInfo(m);
                  return (
                    <span key={m.id} className="plg-source-item">
                      {trust.icon === 'shield' ? (
                        <ShieldCheck className="plg-src-ok" aria-hidden="true" />
                      ) : trust.icon === 'lock' ? (
                        <Lock className="plg-src-bad" aria-hidden="true" />
                      ) : (
                        <Store aria-hidden="true" />
                      )}
                      <span>
                        {m.name} · {trust.label}
                        {m.synced_at ? ` · ${shortWhen(m.synced_at)}` : ''}
                      </span>
                    </span>
                  );
                })}
              </div>
              <button
                type="button"
                className="btn sm"
                disabled={syncMarketBusy || catalogLoading || offline}
                onClick={() => void onSyncMarket()}
              >
                <RefreshCw className={syncMarketBusy || catalogLoading ? 'plg-spin' : undefined} aria-hidden="true" />
                <span>刷新目录</span>
              </button>
            </div>
          ) : null}

          {markets.map((m: PluginMarketSourceMeta) => {
            const banner = marketSourceBanner(m);
            if (!banner) return null;
            return (
              <div
                key={m.id}
                className={`plg-notice ${banner.tone}`}
                role={banner.locked ? 'alert' : 'status'}
                data-testid={banner.locked ? `market-quarantined-${m.id}` : `market-warn-${m.id}`}
              >
                {banner.locked ? <Lock aria-hidden="true" /> : <AlertTriangle aria-hidden="true" />}
                <span>{banner.text}</span>
                {banner.retryable && !offline ? (
                  <button type="button" className="plg-link-btn" onClick={() => void onSyncMarket(m.id)}>重试</button>
                ) : null}
              </div>
            );
          })}

          <div className="plg-mkt-bar">
            <label className="plg-mkt-search">
              <Search aria-hidden="true" />
              <input
                type="search"
                value={searchInput}
                placeholder="搜插件名、渠道或能力…"
                aria-label="搜索市场插件"
                data-testid="market-search-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => onSearchChange(e.target.value)}
              />
              {catalogLoading ? <RefreshCw className="plg-mkt-spin plg-spin" aria-hidden="true" /> : null}
              {searchInput ? (
                <button
                  type="button"
                  className="plg-mkt-clear"
                  aria-label="清空市场搜索"
                  onClick={() => onSearchChange('')}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </label>
          </div>

          <div className="plg-filter-row" data-testid="plugins-market-filters">
            {sourceOptions.length > 0 ? (
              <>
                {useSourceSelect ? (
                  <div className="plg-src-select-wrap" data-testid="market-source-select-wrap">
                    <select
                      className="plg-src-select"
                      aria-label="按来源筛选"
                      data-testid="market-source-select"
                      value={activeSource}
                      onChange={(e: React.ChangeEvent<HTMLSelectElement>) =>
                        updateQuery({ source: e.target.value === 'all' ? null : e.target.value })}
                    >
                      {sourceOptions.map((opt) => (
                        <option key={opt.value} value={opt.value}>{opt.compactLabel}</option>
                      ))}
                    </select>
                    <ChevronDown className="plg-src-caret" aria-hidden="true" />
                  </div>
                ) : (
                  <div className="plg-seg" role="group" aria-label="按来源筛选" data-testid="market-source-seg">
                    {sourceOptions.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        className={`plg-seg-btn${activeSource === opt.value ? ' on' : ''}`}
                        aria-pressed={activeSource === opt.value}
                        onClick={() => updateQuery({ source: opt.value === 'all' ? null : opt.value })}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                )}
                <span className="plg-filter-sep" aria-hidden="true" />
              </>
            ) : null}
            <HScroll className="plg-cat-scroll">
              <div className="plg-cat-group" role="group" aria-label="按分类筛选" data-testid="market-cat-group">
                {([
                  ['all', '全部'],
                  ['channel', PLUGIN_CATEGORY_LABEL.channel],
                  ['connector', PLUGIN_CATEGORY_LABEL.connector],
                  ['tool', PLUGIN_CATEGORY_LABEL.tool],
                  ['agent', PLUGIN_CATEGORY_LABEL.agent],
                ] as const).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    className={`plg-filter-btn${qState.cat === k ? ' on' : ''}`}
                    aria-pressed={qState.cat === k}
                    onClick={() => updateQuery({ cat: k === 'all' ? null : k })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </HScroll>
          </div>

          {catalogErr ? (
            <div className="plg-notice fail" role="alert">
              <AlertTriangle aria-hidden="true" />
              <span>{catalogErr}</span>
              <button type="button" className="plg-link-btn" onClick={() => void fetchCatalog(true)}>重试</button>
            </div>
          ) : null}

          {catalog === null && !catalogErr ? (
            <div className="st-skel" aria-busy="true">
              <div className="st-skel-card">
                <div className="st-skel-row" />
                <div className="st-skel-row" />
                <div className="st-skel-row" />
              </div>
            </div>
          ) : (syncMarketBusy || pendingAutoSync || catalogLoading) && !(catalog?.items?.length) ? (
            <div className="plg-empty-box" data-testid="plugins-market-syncing">
              <p>{emptyInfo.title}</p>
              <span>{emptyInfo.detail}</span>
            </div>
          ) : !filteredMarket.length ? (
            <div className="plg-empty-box" data-testid={`plugins-market-empty-${emptyInfo.kind}`}>
              <p>{emptyInfo.title}</p>
              <span>{emptyInfo.detail}</span>
              {emptyInfo.kind === 'unsynced' ? (
                <div className="plg-empty-act">
                  <button
                    type="button"
                    className="btn sm"
                    disabled={syncMarketBusy || offline}
                    onClick={() => void onSyncMarket()}
                  >
                    <RefreshCw className={syncMarketBusy ? 'plg-spin' : undefined} aria-hidden="true" />
                    <span>{emptyInfo.actionLabel}</span>
                  </button>
                </div>
              ) : emptyInfo.actionLabel ? (
                <div className="plg-empty-act">
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => {
                      setSearchInput('');
                      setDebouncedQ('');
                      updateQuery({ source: null, cat: null, q: null });
                    }}
                  >
                    {emptyInfo.actionLabel}
                  </button>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="st-list st-card" data-testid="plugins-market-list">
              {filteredMarket.map((item: PluginCatalogItem) => {
                const inst = installedById.get(item.id);
                const cardSt = marketCardState(item, inst);
                const locked: boolean = quarantinedMarketIds.has(item.market_id);
                const isChannel: boolean = item.capabilities.includes('channel');
                const cardCaps: string[] = pickPluginCardCaps(item, 2);
                const publisherLabel: string = formatPluginPublisher(item.publisher, item.source);
                return (
                  <div key={`${item.market_id}:${item.id}`} className="plg-mkt-row" data-testid={`market-item-${item.id}`}>
                    <span className="plg-ico" aria-hidden="true">
                      {isChannel ? <MessageSquare /> : <Plug />}
                    </span>
                    <div className="plg-mkt-body">
                      <div className="plg-row-top">
                        <span className="plg-row-name">{item.name}</span>
                        <span className="plg-row-ver mono">{formatPluginVersion(item.version)}</span>
                        <span className="plg-chip short">{PLUGIN_SOURCE_LABEL[item.source] ?? item.source}</span>
                        {item.unofficial ? <span className="plg-chip short risk">非官方协议</span> : null}
                      </div>
                      <p className="plg-mkt-desc">{item.summary}</p>
                      <div className="plg-mkt-meta">
                        {publisherLabel ? <span>{publisherLabel}</span> : null}
                        {cardCaps.map((capLabel: string) => (
                          <span key={capLabel} className="plg-chip short">{capLabel}</span>
                        ))}
                        {cardSt.state === 'problem' && cardSt.reason ? (
                          <span className="plg-mkt-problem">{cardSt.reason}</span>
                        ) : null}
                      </div>
                    </div>
                    <div className="plg-mkt-actions">
                      {cardSt.state === 'install' ? (
                        <button
                          type="button"
                          className="btn sm pri"
                          disabled={offline || locked}
                          title={locked ? '该市场源签名校验未通过，已禁止安装' : undefined}
                          data-testid={`market-install-${item.id}`}
                          onClick={() => setPreviewReq({
                            mode: 'install',
                            pluginId: item.id,
                            pluginName: item.name,
                            targetVersion: item.version,
                            marketId: item.market_id,
                          })}
                        >
                          <Download aria-hidden="true" />
                          <span>{locked ? '已锁定' : '安装'}</span>
                        </button>
                      ) : cardSt.state === 'upgrade' ? (
                        <button
                          type="button"
                          className="btn sm pri"
                          disabled={offline || locked}
                          data-testid={`market-upgrade-${item.id}`}
                          onClick={() => setPreviewReq({
                            mode: 'upgrade',
                            pluginId: item.id,
                            pluginName: item.name,
                            currentVersion: inst?.version,
                            targetVersion: item.version,
                            marketId: item.market_id,
                          })}
                        >
                          升级到 {formatPluginVersion(item.version)}
                        </button>
                      ) : cardSt.state === 'installed' ? (
                        <div className="plg-mkt-done">
                          <span className="plg-pill short done">已安装</span>
                          <Link className="btn sm" to={`${PLUGINS_TO}/${encodeURIComponent(item.id)}`}>去管理</Link>
                        </div>
                      ) : cardSt.state === 'elsewhere' ? (
                        <div className="plg-mkt-done">
                          <span className="plg-pill short stop">内置 / 外部管理</span>
                          <Link className="btn sm" to={`${PLUGINS_TO}/${encodeURIComponent(item.id)}`}>查看</Link>
                        </div>
                      ) : (
                        <span className="plg-pill short wait">暂不兼容</span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {previewReq ? (
        <PluginPreviewModal
          open
          mode={previewReq.mode}
          pluginId={previewReq.pluginId}
          pluginName={previewReq.pluginName}
          currentVersion={previewReq.currentVersion}
          targetVersion={previewReq.targetVersion}
          marketId={previewReq.marketId}
          activeOp={activeOpByPlugin.get(previewReq.pluginId)}
          onClose={() => setPreviewReq(null)}
          onCommittedDone={onInstallCommittedDone}
        />
      ) : null}
    </div>
  );
};
