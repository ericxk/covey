/**
 * 飞书只读收件箱轻量抽屉与工作台入口按钮：
 * - 永不标记飞书已读，无回复输入框与表情按钮；
 * - 仅按需发 plugin_op: inbox_fetch 将最近 20 条摘要拉进内存，不落库；
 * - 每条只提供「转给管家」「开新话题」（均只预填草稿，不自动发送）与「在飞书打开」。
 */
import React, { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ExternalLink, Inbox, MessageSquarePlus, RefreshCw, Send, ShieldCheck, X } from 'lucide-react';
import type { PluginInboxItem, PluginInboxResult } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { setDraft } from '@client/src/lib/conv-store';
import { toast } from 'sonner';
import { shortWhen } from './format';
import { formatInboxQuote, inboxPluginOf, pluginsSupported, safeHttpsUrl } from './plugins';
import { sendOp } from './sendOp';
import { portalRoot } from './useFloatingPop';
import './plugins.css';

interface InboxDrawerState {
  open: boolean;
  pluginId: string;
}

let drawerState: InboxDrawerState = { open: false, pluginId: '' };
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((fn: () => void) => fn());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openPluginInbox(pluginId = ''): void {
  drawerState = { open: true, pluginId };
  emit();
}

export function closePluginInbox(): void {
  if (!drawerState.open) return;
  drawerState = { open: false, pluginId: drawerState.pluginId };
  emit();
}

function usePluginInboxState(): InboxDrawerState {
  return useSyncExternalStore(subscribe, () => drawerState, () => drawerState);
}

/** 电脑端侧栏顶部轻入口：仅在支持插件且飞书只读收件箱已启用时出现 */
export const SideInboxBtn: React.FC<{ mini: boolean }> = ({ mini }) => {
  const ops = useSettings().data?.data?.ops;
  const supported: boolean = pluginsSupported(ops);
  const idx = usePluginsIndex(supported, false);
  const plugin = supported ? inboxPluginOf(idx.data?.data) : null;
  if (!plugin || mini) return null;
  return (
    <button
      type="button"
      className="plg-side-inbox"
      aria-label="打开飞书只读收件箱"
      title="飞书只读收件箱速览（不会标记已读）"
      data-testid="side-inbox-btn"
      onClick={() => openPluginInbox(plugin.id)}
    >
      <Inbox aria-hidden="true" />
      {plugin.attention ? <i className="plg-side-inbox-dot" aria-hidden="true" /> : null}
    </button>
  );
};

/** 手机端看板页头轻入口：不改底部 2-Tab 栏，只在飞书只读收件箱已启用时显示 */
export const BoardInboxBtn: React.FC = () => {
  const ops = useSettings().data?.data?.ops;
  const supported: boolean = pluginsSupported(ops);
  const idx = usePluginsIndex(supported, false);
  const plugin = supported ? inboxPluginOf(idx.data?.data) : null;
  if (!plugin) return null;
  return (
    <button
      type="button"
      className="m-ico-btn plg-board-inbox"
      aria-label="打开飞书只读收件箱"
      data-testid="mobile-inbox-btn"
      onClick={() => openPluginInbox(plugin.id)}
    >
      <Inbox aria-hidden="true" />
    </button>
  );
};

const NEW_TOPIC_DRAFT_KEY = '__new_topic__';

export const PluginInboxDrawer: React.FC = () => {
  const st = usePluginInboxState();
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { data: snap } = useSnapshot();
  const [loading, setLoading] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');
  const [items, setItems] = useState<PluginInboxItem[]>([]);
  const [fetchedAt, setFetchedAt] = useState<number>(0);

  const load = useCallback(async (pid: string): Promise<void> => {
    setLoading(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'inbox_fetch', ...(pid ? { plugin_id: pid } : {}), limit: 20 },
      },
      qc,
      undefined,
      undefined,
      20_000,
    );
    setLoading(false);
    if (res.phase !== 'done') {
      setErr(res.message || '暂时没拉到收件箱摘要，稍后再试');
      return;
    }
    const data = res.data as PluginInboxResult | undefined;
    setItems(Array.isArray(data?.items) ? data.items : []);
    setFetchedAt(typeof data?.fetched_at === 'number' ? data.fetched_at : Math.floor(Date.now() / 1000));
  }, [qc]);

  useEffect(() => {
    if (!st.open) return undefined;
    void load(st.pluginId);
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') closePluginInbox();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [st.open, st.pluginId, load]);

  if (!st.open) return null;

  const sendToButler = (item: PluginInboxItem): void => {
    const quote: string = formatInboxQuote(item);
    const butlerKey: string | null = snap?.butler_key ?? null;
    if (butlerKey) {
      setDraft(butlerKey, quote);
      closePluginInbox();
      void navigate('/butler');
      toast.success('已把线索填进管家输入框，确认后再发送');
      return;
    }
    setDraft(NEW_TOPIC_DRAFT_KEY, quote);
    closePluginInbox();
    void navigate('/new');
    toast.success('已带入新话题草稿，确认后再开始任务');
  };

  const openAsNewTopic = (item: PluginInboxItem): void => {
    setDraft(NEW_TOPIC_DRAFT_KEY, formatInboxQuote(item));
    closePluginInbox();
    void navigate('/new');
    toast.success('已带入新话题草稿，补充后即可开始任务');
  };

  const content = (
    <div
      className={desktop ? 'plg-drawer-scrim' : 'st-scrim plg-sheet-scrim'}
      role="presentation"
      onClick={(e: React.MouseEvent) => {
        if (e.target === e.currentTarget) closePluginInbox();
      }}
    >
      <section
        className={desktop ? 'plg-drawer narrow' : 'st-popx plg-sheet'}
        role="dialog"
        aria-modal="true"
        aria-label="飞书只读收件箱"
        data-testid="plugin-inbox-drawer"
      >
        <header className="plg-drawer-hd">
          <div className="plg-drawer-hdt">
            <h3>飞书只读收件箱</h3>
            <span className="plg-drawer-sub">只读速览 · 不会标记飞书已读</span>
          </div>
          <div className="plg-drawer-acts">
            <button
              type="button"
              className="btn sm"
              disabled={loading}
              aria-label="刷新收件箱"
              onClick={() => void load(st.pluginId)}
            >
              <RefreshCw className={loading ? 'plg-spin' : undefined} aria-hidden="true" />
              <span>刷新</span>
            </button>
            <button
              type="button"
              className="plg-ico-close"
              aria-label="关闭收件箱"
              onClick={closePluginInbox}
            >
              <X aria-hidden="true" />
            </button>
          </div>
        </header>
        <div className="plg-drawer-bd">
          <div className="plg-notice info" data-testid="inbox-readonly-banner">
            <ShieldCheck aria-hidden="true" />
            <span>仅按需拉取最近 20 条摘要到当前页面内存，不写入云端库、不改已读状态、也不会自动发给模型。</span>
          </div>
          {err ? (
            <div className="plg-notice fail" role="alert">
              <span>{err}</span>
            </div>
          ) : null}
          {loading && !items.length ? (
            <div className="plg-empty-box" role="status">正在向本机 Bridge 读取收件箱摘要…</div>
          ) : !items.length ? (
            <div className="plg-empty-box">
              <p>还没有待跟进的飞书线索</p>
              <span>需要查看新消息时点右上角「刷新」即可。</span>
            </div>
          ) : (
            <div className="plg-inbox-list">
              {items.map((item: PluginInboxItem) => {
                const openHref: string | null = safeHttpsUrl(item.open_url);
                return (
                  <article key={item.id} className="plg-inbox-item" data-testid="inbox-item">
                    <div className="plg-inbox-head">
                      <span className="plg-inbox-chat">
                        {item.unread_hint ? <i className="plg-dot wait" aria-hidden="true" /> : null}
                        <span>{item.chat_name}</span>
                      </span>
                      <span className="plg-inbox-time short">
                        {typeof item.at === 'number'
                          ? shortWhen(item.at)
                          : Number.isFinite(Date.parse(item.at))
                            ? shortWhen(Date.parse(item.at) / 1000)
                            : item.at}
                      </span>
                    </div>
                    <div className="plg-inbox-sender">{item.sender}</div>
                    <p className="plg-inbox-msg">{item.snippet}</p>
                    <div className="plg-inbox-acts">
                      <button
                        type="button"
                        className="btn sm pri"
                        data-testid="inbox-to-butler"
                        onClick={() => sendToButler(item)}
                      >
                        <Send aria-hidden="true" />
                        <span>转给管家</span>
                      </button>
                      <button
                        type="button"
                        className="btn sm"
                        data-testid="inbox-to-new"
                        onClick={() => openAsNewTopic(item)}
                      >
                        <MessageSquarePlus aria-hidden="true" />
                        <span>开新话题</span>
                      </button>
                      {openHref ? (
                        <a
                          href={openHref}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="plg-link-btn"
                        >
                          <span>在飞书打开</span>
                          <ExternalLink aria-hidden="true" />
                        </a>
                      ) : null}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
          {fetchedAt ? (
            <p className="plg-drawer-foot">上次拉取于 {shortWhen(fetchedAt)}</p>
          ) : null}
        </div>
      </section>
    </div>
  );

  return createPortal(content, portalRoot());
};
