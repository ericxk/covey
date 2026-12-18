/**
 * 方案 A 严格沙箱插件面板宿主（桌面右侧栏、独立分屏窗格与手机抽屉共用）：
 * - 顶部紧凑合并条（多面板下拉选择器 + 实时连接状态胶囊）与 1px 清晰隔断的宿主信任条；
 * - 对接 /bundle?v=<sha256>（409 自动用新 sha256 刷新并触发快照同步）、完整性与 CSP 核验；
 * - 严格 <iframe sandbox="allow-scripts" referrerPolicy="no-referrer" srcDoc={...}>，128 位令牌 + ev.source + 30/s 限流；
 * - 接入 panelStream（优先 SSE、409/fallback 降级长轮询、reset 重拉快照、gone/404 优雅退回解绑态）；
 * - 支持深浅色与布局热同步、3s 慢提示 / 8s 超时退回纯文本记录、只读工具直调（panel_call）与底部原生确认（say + panel_origin）。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, RefreshCw, Shield } from 'lucide-react';
import { toast } from 'sonner';
import type {
  PanelBundleResponse,
  PanelCallResult,
  PanelEvent,
  PanelRefSummary,
  PanelSnapshotResponse,
  SnapshotTopic,
} from '@shared/api.interface';
import {
  downloadPanelPayloadRef,
  fetchPanelBundle,
  fetchPanelEvents,
  fetchPanelSnapshot,
  openPanelStream,
} from '@client/src/api/workbench';
import { newOpId, SNAPSHOT_KEY } from '@client/src/hooks/use-workbench';
import { dispatchNoteComposerInsert } from './noteStore';
import { opWords } from './opWords';
import { sendOp } from './sendOp';
import { useUi } from './store';
import {
  buildPanelSrcDoc,
  canPushPanelMessage,
  createPanelLoadTracker,
  createPanelRateLimiter,
  createPanelToken,
  PANEL_CSP,
  PANEL_MSG_TAG,
  PANEL_SLOW_MS,
  PANEL_TIMEOUT_MS,
  parsePanelMessage,
  type HostToPanelMsg,
  type PanelLayoutMode,
  type PanelLoadTracker,
  type PanelProposal,
} from './panelDoc';
import {
  buildPanelCallRequest,
  buildPanelSayRequest,
  canCallPanelReadTool,
  formatPanelKey,
  panelBackendNotice,
  pickActivePanel,
  resolveTopicPanels,
  verifyPanelBundleIntegrity,
  type PanelKeyRef,
} from './panelModel';
import {
  createPanelStreamController,
  mergePanelEvents,
  type PanelStreamController,
  type PanelStreamStatus,
} from './panelStream';
import {
  getCachedPanelBundle,
  markPanelSeqSeen,
  setActivePanelForTopic,
  setCachedPanelBundle,
  useActivePanelForTopic,
} from './panelStore';
import { PanelConfirmDock } from './PanelConfirmDock';
import './panel.css';

export interface SandboxPanelHostProps {
  topicKey: string;
  topic?: SnapshotTopic;
  layout: PanelLayoutMode;
  readOnly: boolean;
  topicRunning: boolean;
  pendingQuestion: boolean;
  /** 固定展示某一个面板（如独立分屏文档签）；不给则随下拉选择与话题记忆 */
  fixedPanel?: PanelKeyRef | null;
  /** 深链定位指定面板（当该面板未绑定当前话题时，清晰展示解绑提示而非默默跳开） */
  deepLinkPanel?: PanelKeyRef | null;
  turnFilter?: string;
  /** 是否处于可见前景（右侧栏切去笔记页签保活时为 false，隐藏不标已读） */
  visible?: boolean;
  onSelectPanel?: (panel: PanelKeyRef) => void;
  onProposalChange?: (hasProposal: boolean) => void;
  onDraftInserted?: () => void;
}

type FramePhase = 'loading' | 'slow' | 'ready' | 'timeout' | 'nav_blocked' | 'script_error' | 'bundle_missing' | 'bundle_error';

function livePillOf(
  streamStatus: PanelStreamStatus,
  framePhase: FramePhase,
): { cls: 'is-ok' | 'is-warn' | 'is-err'; text: string } {
  if (framePhase === 'nav_blocked') return { cls: 'is-err', text: '已拦截' };
  if (framePhase === 'timeout' || framePhase === 'script_error' || framePhase === 'bundle_error') {
    return { cls: 'is-err', text: '加载异常' };
  }
  if (framePhase === 'bundle_missing') return { cls: 'is-warn', text: '等待单包' };
  if (streamStatus === 'gone') return { cls: 'is-err', text: '已解绑' };
  if (streamStatus === 'error') return { cls: 'is-err', text: '连接异常' };
  if (streamStatus === 'reconnecting') return { cls: 'is-warn', text: '重连中' };
  if (streamStatus === 'live_sse') return { cls: 'is-ok', text: '实时已连接' };
  if (streamStatus === 'live_poll') return { cls: 'is-ok', text: '长轮询已连接' };
  return { cls: 'is-warn', text: '连接中' };
}

export const SandboxPanelHost: React.FC<SandboxPanelHostProps> = ({
  topicKey,
  topic,
  layout,
  readOnly,
  topicRunning,
  pendingQuestion,
  fixedPanel = null,
  deepLinkPanel = null,
  turnFilter = '',
  visible = true,
  onSelectPanel,
  onProposalChange,
  onDraftInserted,
}) => {
  const ui = useUi();
  const qc = useQueryClient();
  const theme: 'light' | 'dark' = ui.light ? 'light' : 'dark';
  const storedPanel: PanelKeyRef | null = useActivePanelForTopic(topicKey);
  const panels: readonly PanelRefSummary[] = useMemo(() => resolveTopicPanels(topic), [topic]);

  const missingDeepLink: boolean = Boolean(
    deepLinkPanel
    && !fixedPanel
    && !panels.some((r) => r.plugin_id === deepLinkPanel.pluginId && r.panel_id === deepLinkPanel.panelId),
  );

  const activeRef: PanelRefSummary | null = useMemo(() => {
    if (fixedPanel) {
      return panels.find((r) => r.plugin_id === fixedPanel.pluginId && r.panel_id === fixedPanel.panelId) ?? null;
    }
    if (missingDeepLink) return null;
    return pickActivePanel(panels, storedPanel, deepLinkPanel);
  }, [fixedPanel, missingDeepLink, panels, storedPanel, deepLinkPanel]);

  const activePluginId: string = activeRef?.plugin_id ?? fixedPanel?.pluginId ?? deepLinkPanel?.pluginId ?? '';
  const activePanelId: string = activeRef?.panel_id ?? fixedPanel?.panelId ?? deepLinkPanel?.panelId ?? '';
  const activeTitle: string = activeRef?.title || activePanelId || '插件面板';
  const activeSha: string = activeRef?.bundle_sha256 ?? '';
  const hasActiveRef: boolean = Boolean(activeRef);
  const panelIdentity = `${topicKey}|${activePluginId}|${activePanelId}`;
  const topicCode: string = topic?.number ? `T${topic.number}` : '当前话题';
  const topicNumberRef = useRef<number>(topic?.number ?? 0);
  topicNumberRef.current = topic?.number ?? 0;
  const topicTitleRef = useRef<string>(topic?.title ?? '');
  topicTitleRef.current = topic?.title ?? '';

  const [bundle, setBundle] = useState<PanelBundleResponse | null>(() =>
    activePluginId && activePanelId && activeSha
      ? (getCachedPanelBundle(activePluginId, activePanelId, activeSha) ?? null)
      : null,
  );
  const [bundleErr, setBundleErr] = useState<string>('');
  const [framePhase, setFramePhase] = useState<FramePhase>('loading');
  const [scriptErrMsg, setScriptErrMsg] = useState<string>('');
  const [reloadNonce, setReloadNonce] = useState<number>(0);

  const [streamStatus, setStreamStatus] = useState<PanelStreamStatus>('connecting');
  const [streamErr, setStreamErr] = useState<string>('');
  const [backendStatus, setBackendStatus] = useState<PanelSnapshotResponse['backend_status']>('unknown');
  const [events, setEvents] = useState<PanelEvent[]>([]);
  const [lastSeq, setLastSeq] = useState<number>(0);
  const [eventsTruncated, setEventsTruncated] = useState<boolean>(false);
  const [activeTurnKey, setActiveTurnKey] = useState<string>('');

  const [proposal, setProposal] = useState<PanelProposal | null>(null);
  const [sendingProposal, setSendingProposal] = useState<boolean>(false);
  const [proposalErr, setProposalErr] = useState<string>('');

  const frameRef = useRef<HTMLIFrameElement | null>(null);
  const trackerRef = useRef<PanelLoadTracker>(createPanelLoadTracker());
  const rateRef = useRef(createPanelRateLimiter());
  const streamRef = useRef<PanelStreamController | null>(null);
  const eventsRef = useRef<PanelEvent[]>(events);
  eventsRef.current = events;
  const lastSeqRef = useRef<number>(lastSeq);
  lastSeqRef.current = lastSeq;
  const truncatedRef = useRef<boolean>(eventsTruncated);
  truncatedRef.current = eventsTruncated;
  const themeRef = useRef<'light' | 'dark'>(theme);
  themeRef.current = theme;
  const layoutRef = useRef<PanelLayoutMode>(layout);
  layoutRef.current = layout;
  const readOnlyRef = useRef<boolean>(readOnly);
  readOnlyRef.current = readOnly;
  const activeRefLatest = useRef<PanelRefSummary | null>(activeRef);
  activeRefLatest.current = activeRef;
  const aliveRef = useRef<boolean>(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    onProposalChange?.(Boolean(proposal));
  }, [proposal, onProposalChange]);

  // 切换面板或话题时清理旧提案与状态
  useEffect(() => {
    setProposal(null);
    setProposalErr('');
    setSendingProposal(false);
    setEvents([]);
    setLastSeq(0);
    setEventsTruncated(false);
    setBackendStatus('unknown');
    setStreamErr('');
    setScriptErrMsg('');
    setReloadNonce(0);
    rateRef.current.reset();
  }, [panelIdentity]);

  // 可见且拿到新 seq 时更新已读水位
  useEffect(() => {
    if (!visible || !topicKey || !activePluginId || !activePanelId) return;
    const seqToMark: number = Math.max(lastSeq, activeRef?.last_seq ?? 0);
    if (seqToMark > 0) markPanelSeqSeen(topicKey, activePluginId, activePanelId, seqToMark);
  }, [visible, topicKey, activePluginId, activePanelId, lastSeq, activeRef?.last_seq]);

  // 拉取单包（支持 ?v=<sha256> 强缓存命中、409 自动切新版本重拉并校验完整性；依赖标量键避免快照轮询误重拉）
  useEffect(() => {
    if (!hasActiveRef || !activePluginId || !activePanelId) {
      setBundle(null);
      return undefined;
    }
    const cached: PanelBundleResponse | undefined = activeSha
      ? getCachedPanelBundle(activePluginId, activePanelId, activeSha)
      : undefined;
    if (cached && reloadNonce === 0) {
      setBundle((prev: PanelBundleResponse | null) => (prev?.sha256 === cached.sha256 && prev?.html === cached.html ? prev : cached));
      setBundleErr('');
      return undefined;
    }
    const ac = new AbortController();
    setBundle(null);
    setBundleErr('');
    setFramePhase('loading');
    const run = async (): Promise<void> => {
      try {
        let res = await fetchPanelBundle(activePluginId, activePanelId, activeSha || undefined, ac.signal);
        if (ac.signal.aborted) return;
        if (res.kind === 'stale') {
          void qc.refetchQueries({ queryKey: SNAPSHOT_KEY }, { cancelRefetch: false });
          res = await fetchPanelBundle(activePluginId, activePanelId, res.sha256 || undefined, ac.signal);
          if (ac.signal.aborted) return;
        }
        if (res.kind === 'missing') {
          setBundle(null);
          setBundleErr(res.message);
          setFramePhase('bundle_missing');
          return;
        }
        if (res.kind !== 'ok') {
          setBundle(null);
          setBundleErr(res.message || '面板单包版本冲突，请重试');
          setFramePhase('bundle_error');
          return;
        }
        const check = await verifyPanelBundleIntegrity(res.bundle.html, res.bundle.bytes, res.bundle.sha256);
        if (ac.signal.aborted) return;
        if (!check.ok) {
          setBundle(null);
          setBundleErr('reason' in check ? check.reason : '面板单包完整性校验未通过');
          setFramePhase('bundle_error');
          return;
        }
        setCachedPanelBundle(res.bundle);
        setBundle(res.bundle);
      } catch (e: unknown) {
        if (ac.signal.aborted) return;
        setBundle(null);
        setBundleErr(e instanceof Error ? e.message : '拉取面板单包时网络异常');
        setFramePhase('bundle_error');
      }
    };
    void run();
    return () => ac.abort();
  }, [hasActiveRef, activePluginId, activePanelId, activeSha, reloadNonce, qc]);

  // 每次 bundle 或显式重试变化时轮换 128 位令牌并构造 srcDoc（切主题/布局/改话题标题不重建 iframe）
  const { token, srcDoc, bootSnapshot } = useMemo(() => {
    if (!bundle || !activePluginId || !activePanelId) {
      return {
        token: '',
        srcDoc: '',
        bootSnapshot: { theme: themeRef.current, layout: layoutRef.current, readOnly: readOnlyRef.current },
      };
    }
    const nextToken: string = createPanelToken();
    const boot = { theme: themeRef.current, layout: layoutRef.current, readOnly: readOnlyRef.current };
    return {
      token: nextToken,
      bootSnapshot: boot,
      srcDoc: buildPanelSrcDoc({
        html: bundle.html,
        token: nextToken,
        theme: boot.theme,
        layout: boot.layout,
        readOnly: boot.readOnly,
        pluginId: activePluginId,
        panelId: activePanelId,
        panelVersion: bundle.version,
        topicNumber: topicNumberRef.current,
        topicTitle: topicTitleRef.current,
      }),
    };
  }, [bundle, activePluginId, activePanelId, reloadNonce]);

  if (token) {
    trackerRef.current.setActive(token, bootSnapshot);
  }

  const postToSandbox = useCallback(
    (msg: HostToPanelMsg, force = false): void => {
      if (!token) return;
      const st = trackerRef.current.get(token, bootSnapshot);
      if (!force && !canPushPanelMessage(st)) return;
      try {
        frameRef.current?.contentWindow?.postMessage({ [PANEL_MSG_TAG]: 1, token, ...msg }, '*');
      } catch {
        /* iframe 卸载瞬间忽略 */
      }
    },
    [token, bootSnapshot],
  );
  const postToSandboxRef = useRef(postToSandbox);
  postToSandboxRef.current = postToSandbox;

  // 3 秒加载较慢提示 + 8 秒握手超时退回宿主纯文本视图
  useEffect(() => {
    if (!token || !srcDoc) return undefined;
    trackerRef.current.setActive(token, bootSnapshot);
    setFramePhase('loading');
    const slowTimer = window.setTimeout(() => {
      if (!trackerRef.current.isActive(token)) return;
      const st = trackerRef.current.get(token, bootSnapshot);
      if (!st.ready && !st.navBlocked && !st.scriptError) setFramePhase('slow');
    }, PANEL_SLOW_MS);
    const timeoutTimer = window.setTimeout(() => {
      if (!trackerRef.current.isActive(token)) return;
      const st = trackerRef.current.get(token, bootSnapshot);
      if (!st.ready && !st.navBlocked && !st.scriptError) {
        st.scriptError = true;
        setFramePhase('timeout');
      }
    }, PANEL_TIMEOUT_MS);
    return () => {
      window.clearTimeout(slowTimer);
      window.clearTimeout(timeoutTimer);
    };
  }, [token, srcDoc, bootSnapshot]);

  // 深浅色、布局与只读状态无闪热同步
  useEffect(() => {
    if (!token) return;
    const st = trackerRef.current.get(token, bootSnapshot);
    if (!canPushPanelMessage(st)) return;
    if (theme !== st.syncedTheme) {
      st.syncedTheme = theme;
      postToSandbox({ type: 'theme', theme });
    }
    if (layout !== st.syncedLayout) {
      st.syncedLayout = layout;
      postToSandbox({ type: 'layout', layout });
    }
    if (readOnly !== st.syncedReadOnly) {
      st.syncedReadOnly = readOnly;
      postToSandbox({ type: 'readonly', readOnly });
    }
  }, [theme, layout, readOnly, token, bootSnapshot, postToSandbox]);

  // 实时事件流接入（快照 + SSE 优先 + 409/fallback 降级长轮询 + reset 重拉 + gone 解绑；不因单包加载/快照轮询重启）
  useEffect(() => {
    if (!topicKey || !hasActiveRef || !activePluginId || !activePanelId) {
      streamRef.current?.stop();
      streamRef.current = null;
      setStreamStatus(hasActiveRef ? 'connecting' : 'gone');
      return undefined;
    }
    const ctrl = createPanelStreamController(
      { topicKey, pluginId: activePluginId, panelId: activePanelId, turnKey: turnFilter || undefined },
      {
        fetchSnapshot: fetchPanelSnapshot,
        fetchEvents: fetchPanelEvents,
        openStream: openPanelStream,
        resolvePayloadRef: downloadPanelPayloadRef,
      },
      {
        onStatus(status, detail) {
          setStreamStatus(status);
          if (detail) setStreamErr(detail);
          else if (status === 'live_sse' || status === 'live_poll') setStreamErr('');
        },
        onSnapshot(snap) {
          setBackendStatus(snap.backend_status);
          setEvents(snap.events);
          setLastSeq(snap.last_seq);
          setEventsTruncated(snap.truncated);
          setActiveTurnKey(snap.active_turn_key ?? '');
          postToSandboxRef.current({ type: 'snapshot', seq: snap.last_seq, events: snap.events, truncated: snap.truncated });
        },
        onEvent(ev) {
          setEvents((prev: PanelEvent[]) => mergePanelEvents(prev, [ev]));
          setLastSeq((prev: number) => Math.max(prev, ev.seq));
          if (ev.turn_key) setActiveTurnKey(ev.turn_key);
          postToSandboxRef.current({ type: 'event', event: ev });
        },
        onGone() {
          setProposal(null);
          void qc.refetchQueries({ queryKey: SNAPSHOT_KEY }, { cancelRefetch: false });
        },
      },
    );
    streamRef.current = ctrl;
    ctrl.start();
    return () => {
      ctrl.stop();
      if (streamRef.current === ctrl) streamRef.current = null;
    };
  }, [topicKey, hasActiveRef, activePluginId, activePanelId, turnFilter, qc]);

  // 沙箱只读直调代理（遵循 read_tools 预检与 plugin_rpc 省略 read_tools 约定）
  const handleReadToolCall = useCallback(
    async (reqId: string, tool: string, args: Record<string, unknown>): Promise<void> => {
      const ref: PanelRefSummary | null = activeRefLatest.current;
      if (!ref || !topicKey) {
        postToSandbox({ type: 'tool_call_result', reqId, ok: false, error: '当前面板未绑定到话题' });
        return;
      }
      const allowed = canCallPanelReadTool(ref, tool);
      if (!allowed.ok) {
        postToSandbox({
          type: 'tool_call_result',
          reqId,
          ok: false,
          error: 'reason' in allowed ? allowed.reason : '工具调用未通过白名单预检',
        });
        return;
      }
      const built = buildPanelCallRequest({
        opId: newOpId(),
        topicKey,
        pluginId: ref.plugin_id,
        panelId: ref.panel_id,
        tool,
        args,
      });
      if (!built.ok || !('request' in built)) {
        postToSandbox({
          type: 'tool_call_result',
          reqId,
          ok: false,
          error: 'reason' in built ? built.reason : '只读工具参数不合法',
        });
        return;
      }
      const res = await sendOp(built.request, qc, undefined, () => !aliveRef.current, 60_000);
      if (!aliveRef.current) return;
      const callRes = res.data as PanelCallResult | undefined;
      if (res.phase === 'done' && callRes && typeof callRes.ok === 'boolean') {
        if (callRes.ok) {
          postToSandbox({ type: 'tool_call_result', reqId, ok: true, data: callRes.data });
        } else {
          postToSandbox({
            type: 'tool_call_result',
            reqId,
            ok: false,
            error: callRes.message || '只读工具调用被插件拒绝',
          });
        }
        return;
      }
      postToSandbox({
        type: 'tool_call_result',
        reqId,
        ok: false,
        error: opWords(res.phase, res.message),
      });
    },
    [topicKey, qc, postToSandbox],
  );

  // 监听来自沙箱 iframe 的白名单 postMessage
  useEffect(() => {
    if (!token) return undefined;
    const onMessage = (ev: MessageEvent): void => {
      if (!trackerRef.current.isActive(token)) return;
      const st = trackerRef.current.get(token, bootSnapshot);
      if (st.navBlocked || st.scriptError) return;
      const msg = parsePanelMessage(ev.data, token);
      if (!msg) return;
      // pagehide 触发的 nav 允许 ev.source === null，依靠 128 位令牌立即熔断
      if (msg.type === 'nav') {
        st.navBlocked = true;
        setProposal(null);
        setFramePhase('nav_blocked');
        toast.error('检测到面板尝试离开沙箱，已立即拦截');
        return;
      }
      if (!frameRef.current || ev.source !== frameRef.current.contentWindow) return;
      if (!rateRef.current.allow()) return;

      if (msg.type === 'ready') {
        st.ready = true;
        if (st.loads === 0) st.loads = 1;
        setFramePhase('ready');
        st.syncedTheme = themeRef.current;
        st.syncedLayout = layoutRef.current;
        st.syncedReadOnly = readOnlyRef.current;
        postToSandbox(
          {
            type: 'init',
            topic_id: topic?.number ? `T${topic.number}` : topicKey,
            context: {
              theme: themeRef.current,
              layout: layoutRef.current,
              readOnly: readOnlyRef.current,
              topicNumber: topic?.number ?? 0,
              topicTitle: topic?.title ?? '',
              pluginId: activePluginId,
              panelId: activePanelId,
              panelVersion: bundle?.version ?? '',
            },
          },
          true,
        );
        postToSandbox(
          { type: 'snapshot', seq: lastSeqRef.current, events: eventsRef.current, truncated: truncatedRef.current },
          true,
        );
        return;
      }
      if (msg.type === 'error') {
        st.scriptError = true;
        setScriptErrMsg(msg.message);
        setFramePhase('script_error');
        return;
      }
      if (msg.type === 'tool_call_read') {
        void handleReadToolCall(msg.reqId, msg.tool, msg.args);
        return;
      }
      if (msg.type === 'propose_action') {
        setProposal(msg.proposal);
        setProposalErr('');
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [token, bootSnapshot, topic?.number, topic?.title, topicKey, activePluginId, activePanelId, bundle?.version, postToSandbox, handleReadToolCall]);

  const handleFrameLoad = useCallback(
    (forToken: string): void => {
      const next = trackerRef.current.onLoad(forToken, bootSnapshot);
      if (next?.navBlocked) {
        setProposal(null);
        setFramePhase('nav_blocked');
        toast.error('检测到面板二次跳转，已立即卸载拦截');
      }
    },
    [bootSnapshot],
  );

  const handleRetryLoad = (): void => {
    setScriptErrMsg('');
    setBundleErr('');
    setProposal(null);
    setReloadNonce((n: number) => n + 1);
    streamRef.current?.reloadSnapshot();
  };

  const handleSelectChange = (ev: React.ChangeEvent<HTMLSelectElement>): void => {
    const val: string = ev.target.value;
    const hit = panels.find((r) => formatPanelKey(r.plugin_id, r.panel_id) === val);
    if (!hit) return;
    const next: PanelKeyRef = { pluginId: hit.plugin_id, panelId: hit.panel_id };
    setActivePanelForTopic(topicKey, next);
    onSelectPanel?.(next);
  };

  const handleConfirmSend = async (note: string, queueAfterTurn: boolean): Promise<void> => {
    if (!proposal || readOnly || !activeRef) return;
    const trimmedNote: string = note.trim();
    const finalText: string = trimmedNote
      ? `${proposal.promptText}\n\n用户附言：${trimmedNote}`
      : proposal.promptText;
    const delivery: 'steer' | 'queue' | undefined = pendingQuestion || queueAfterTurn ? 'queue' : undefined;
    const built = buildPanelSayRequest({
      opId: newOpId(),
      topicKey,
      text: finalText,
      delivery,
      pluginId: activeRef.plugin_id,
      panelId: activeRef.panel_id,
      panelTitle: activeRef.title,
      action: proposal.action,
      proposalId: proposal.proposalId,
      turnKey: activeTurnKey || activeRef.turn_key,
      structured: proposal.structured,
    });
    if (!built.ok || !('request' in built)) {
      setProposalErr('reason' in built ? built.reason : '待发内容校验未通过');
      return;
    }
    setSendingProposal(true);
    setProposalErr('');
    const res = await sendOp(built.request, qc, undefined, () => !aliveRef.current);
    if (!aliveRef.current) return;
    setSendingProposal(false);
    if (res.phase === 'done' || res.phase === 'timeout') {
      postToSandbox({ type: 'action_result', proposalId: proposal.proposalId, status: 'sent', message: res.message });
      if (proposal.compatReqId) {
        postToSandbox({ type: 'rpc_result', req_id: proposal.compatReqId, ok: true, message: res.message });
      }
      setProposal(null);
      if (res.phase === 'done') {
        toast.success(
          pendingQuestion
            ? '已按排队模式发出，排在当前问题卡之后'
            : res.message || `已从「${activeRef.title}」发回话题`,
        );
      } else {
        toast.message(opWords('timeout'));
      }
      return;
    }
    const line: string = opWords(res.phase, res.message);
    setProposalErr(line);
    postToSandbox({ type: 'action_result', proposalId: proposal.proposalId, status: 'failed', message: line });
    if (proposal.compatReqId) {
      postToSandbox({ type: 'rpc_result', req_id: proposal.compatReqId, ok: false, message: line });
    }
  };

  const handleConfirmDraft = (note: string): void => {
    if (!proposal || readOnly) return;
    const trimmedNote: string = note.trim();
    const txt: string = trimmedNote ? `${proposal.promptText}\n${trimmedNote}` : proposal.promptText;
    dispatchNoteComposerInsert(topicKey, txt);
    postToSandbox({ type: 'action_result', proposalId: proposal.proposalId, status: 'drafted' });
    if (proposal.compatReqId) {
      postToSandbox({ type: 'rpc_result', req_id: proposal.compatReqId, ok: true, message: '已放入输入框' });
    }
    setProposal(null);
    onDraftInserted?.();
    toast.message('已放入对话输入框，可编辑后再发');
  };

  const handleConfirmCancel = (): void => {
    if (!proposal) return;
    postToSandbox({ type: 'action_result', proposalId: proposal.proposalId, status: 'cancelled' });
    if (proposal.compatReqId) {
      postToSandbox({ type: 'rpc_result', req_id: proposal.compatReqId, ok: false });
    }
    setProposal(null);
    setProposalErr('');
  };

  // 空态 / 深链面板未绑定 / 实时流返回 gone（解绑）
  const isUnbound: boolean = !activeRef || streamStatus === 'gone';
  const pill = livePillOf(streamStatus, framePhase);
  const backendWarn: string = panelBackendNotice(backendStatus);
  const rawEventsJson: string = useMemo(
    () =>
      JSON.stringify(
        {
          topic_key: topicKey,
          plugin_id: activePluginId,
          panel_id: activePanelId,
          last_seq: lastSeq,
          events: events.slice(-12),
        },
        null,
        2,
      ),
    [topicKey, activePluginId, activePanelId, lastSeq, events],
  );

  const showIframe: boolean =
    !isUnbound
    && Boolean(srcDoc && token)
    && (framePhase === 'loading' || framePhase === 'slow' || framePhase === 'ready');

  return (
    <div className="pa-host" data-testid="sandbox-panel-host" data-panel-state={isUnbound ? 'gone' : framePhase}>
      <div className="pa-top">
        <div className="pa-subbar">
          <div className="pa-picker-wrap">
            {panels.length > 0 && !fixedPanel ? (
              <select
                className="pa-picker"
                data-testid="panel-picker"
                aria-label="切换当前话题插件面板"
                title={activeTitle}
                value={activeRef ? formatPanelKey(activeRef.plugin_id, activeRef.panel_id) : ''}
                onChange={handleSelectChange}
              >
                {missingDeepLink && deepLinkPanel ? (
                  <option value="" disabled>
                    未绑定：{deepLinkPanel.pluginId}:{deepLinkPanel.panelId}
                  </option>
                ) : null}
                {panels.map((item: PanelRefSummary) => {
                  const key = formatPanelKey(item.plugin_id, item.panel_id);
                  return (
                    <option key={key} value={key}>
                      {item.title}
                    </option>
                  );
                })}
              </select>
            ) : (
              <span className="pa-trust-text" title={activeTitle}>
                {activeTitle}
              </span>
            )}
          </div>
          <span className={`pa-live-pill ${pill.cls}`} data-testid="panel-live-pill">
            <span className="pa-live-dot" aria-hidden="true" />
            <span>{pill.text}</span>
          </span>
        </div>

        <div
          className="pa-trust-bar"
          data-testid="panel-trust-bar"
          title={`单包 CSP：${PANEL_CSP}${bundle?.version ? ` · 版本 ${bundle.version}` : ''}`}
        >
          <div className="pa-trust-l">
            <Shield strokeWidth={1.8} aria-hidden="true" />
            <span className="pa-trust-text" title={`${activePluginId}:${activePanelId}`}>
              插件「{activeTitle}」
            </span>
          </div>
          <span className="pa-trust-warn">严格沙箱，切勿输入密码</span>
        </div>

        {readOnly && !isUnbound ? (
          <div className="pa-ro-bar" data-testid="panel-readonly-bar">
            <span>当前话题处于只读状态：可浏览面板快照，已禁用发回话题动作。</span>
          </div>
        ) : null}

        {backendWarn && !isUnbound ? (
          <div className="pa-ro-bar" data-testid="panel-backend-bar">
            <span>{backendWarn}</span>
            <Link to="/settings/plugins" className="btn sm">
              插件中心
            </Link>
          </div>
        ) : null}

        {!isUnbound && framePhase === 'ready' && events.length === 0 && (streamStatus === 'live_sse' || streamStatus === 'live_poll') ? (
          <div className="pa-empty-strip" data-testid="panel-empty-strip">
            <span>本话题还没有该面板的工具事件，可让助手推送快照或手动刷新。</span>
            <button
              type="button"
              className="btn sm"
              data-testid="panel-refresh-snapshot"
              onClick={() => streamRef.current?.reloadSnapshot()}
            >
              <RefreshCw size={12} aria-hidden="true" />
              <span>刷新快照</span>
            </button>
          </div>
        ) : null}
      </div>

      <div className="pa-stage" data-testid="panel-stage">
        {isUnbound ? (
          <div className="pa-state-box" data-testid="panel-state-gone">
            <div className="pa-alert is-warn">
              <p className="pa-alert-title">
                <AlertTriangle aria-hidden="true" />
                <span>{panels.length === 0 ? '该话题还没有绑定的插件面板' : '目标插件面板已解绑或不可用'}</span>
              </p>
              <p className="pa-alert-desc">
                {missingDeepLink && deepLinkPanel
                  ? `深链请求的面板 ${deepLinkPanel.pluginId}:${deepLinkPanel.panelId} 当前未绑定到此话题，或所属插件已停用。`
                  : '该面板已从当前话题解绑，或所属插件已停用。你可以切到其他可用面板，或前往插件中心确认状态。'}
              </p>
              <div className="pa-alert-acts">
                {panels.length > 0 && !fixedPanel ? (
                  <button
                    type="button"
                    className="btn pri sm"
                    data-testid="panel-switch-first"
                    onClick={() => {
                      const first = panels[0];
                      const next: PanelKeyRef = { pluginId: first.plugin_id, panelId: first.panel_id };
                      setActivePanelForTopic(topicKey, next);
                      onSelectPanel?.(next);
                    }}
                  >
                    切到「{panels[0].title}」
                  </button>
                ) : null}
                <button
                  type="button"
                  className="btn sm"
                  data-testid="panel-recheck"
                  onClick={() => {
                    void qc.refetchQueries({ queryKey: SNAPSHOT_KEY }, { cancelRefetch: false });
                    handleRetryLoad();
                  }}
                >
                  重新检查
                </button>
                <Link to="/settings/plugins" className="btn sm">
                  前往插件中心
                </Link>
              </div>
            </div>
          </div>
        ) : null}

        {!isUnbound && framePhase === 'nav_blocked' ? (
          <div className="pa-state-box" data-testid="panel-state-nav-blocked">
            <div className="pa-alert is-err">
              <p className="pa-alert-title">
                <Shield aria-hidden="true" />
                <span>检测到面板尝试离开沙箱，已立即拦截</span>
              </p>
              <p className="pa-alert-desc">
                插件「{activeTitle}」触发了异常页面跳转（pagehide 或二次 load 熔断）。宿主已彻底卸载该 iframe 并阻止外链导航，不会自动重试。
              </p>
              <div className="pa-alert-acts">
                <button type="button" className="btn pri sm" data-testid="panel-retry-load" onClick={handleRetryLoad}>
                  手动重新加载
                </button>
                <Link to="/settings/plugins" className="btn sm">
                  前往插件中心停用
                </Link>
              </div>
            </div>
          </div>
        ) : null}

        {!isUnbound && (framePhase === 'timeout' || framePhase === 'script_error' || framePhase === 'bundle_error' || framePhase === 'bundle_missing') ? (
          <div className="pa-state-box" data-testid={`panel-state-${framePhase}`}>
            <div className={`pa-alert ${framePhase === 'bundle_missing' ? 'is-warn' : 'is-err'}`}>
              <p className="pa-alert-title">
                <AlertTriangle aria-hidden="true" />
                <span>
                  {framePhase === 'timeout'
                    ? '面板加载超时（已超过 8 秒），已退回纯文本视图'
                    : framePhase === 'script_error'
                      ? '面板脚本执行异常'
                      : framePhase === 'bundle_missing'
                        ? '面板静态单包尚未就绪'
                        : '面板单包校验未通过或拉取异常'}
                </span>
              </p>
              <p className="pa-alert-desc">
                {framePhase === 'timeout'
                  ? '沙箱 iframe 未在 8 秒内回报握手，已安全卸载避免阻塞工作台。下方保留宿主最近收到的原始工具记录，不依赖插件脚本也能核对数据。'
                  : framePhase === 'script_error'
                    ? `报错首行：${scriptErrMsg || '脚本异常'}。已卸载故障沙箱，可点击重试或直接查看下方原始工具记录。`
                    : bundleErr || '请稍后重试加载，或在插件中心检查插件状态。'}
              </p>
              <div className="pa-alert-acts">
                <button type="button" className="btn pri sm" data-testid="panel-retry-load" onClick={handleRetryLoad}>
                  重试加载面板
                </button>
                <Link to="/settings/plugins" className="btn sm">
                  前往插件中心
                </Link>
              </div>
            </div>
            <details className="pa-raw-details" open={framePhase === 'timeout'}>
              <summary>展开原始工具记录（宿主直出纯文本）</summary>
              <pre className="pa-raw-log">{rawEventsJson}</pre>
            </details>
          </div>
        ) : null}

        {!isUnbound && streamStatus === 'error' && framePhase === 'ready' ? (
          <div className="pa-ro-bar" data-testid="panel-stream-error">
            <span>事件流连接受阻：{streamErr || '网络异常'}</span>
            <button type="button" className="btn sm" onClick={() => streamRef.current?.reloadSnapshot()}>
              重试连接
            </button>
          </div>
        ) : null}

        {showIframe ? (
          <iframe
            key={token}
            ref={frameRef}
            className={`pa-iframe${framePhase !== 'ready' ? ' is-booting' : ''}`}
            data-testid="panel-sandbox-iframe"
            title={`沙箱插件面板：${activeTitle}`}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            srcDoc={srcDoc}
            onLoad={() => handleFrameLoad(token)}
          />
        ) : null}

        {!isUnbound && (framePhase === 'loading' || framePhase === 'slow') ? (
          <div className="pa-state-box is-overlay" data-testid={`panel-state-${framePhase}`}>
            {framePhase === 'slow' ? (
              <div className="pa-alert is-warn">
                <p className="pa-alert-title">
                  <AlertTriangle aria-hidden="true" />
                  <span>面板体积较大，正在初始化…</span>
                </p>
                <p className="pa-alert-desc">
                  已等待超过 3 秒（超过 8 秒将自动退回宿主纯文本记录视图，可随时重试）。
                </p>
              </div>
            ) : null}
            <div className="pa-skel-card" aria-hidden="true">
              <div className="pa-skel-line w-50" />
              <div className="pa-skel-line w-90" />
              <div className="pa-skel-block" />
              <div className="pa-skel-line w-70" />
            </div>
            <div className="pa-skel-card" aria-hidden="true">
              <div className="pa-skel-line w-50" />
              <div className="pa-skel-line w-90" />
            </div>
          </div>
        ) : null}
      </div>

      {proposal && !isUnbound ? (
        <PanelConfirmDock
          proposal={proposal}
          panelTitle={activeTitle}
          topicCode={topicCode}
          topicRunning={topicRunning}
          pendingQuestion={pendingQuestion}
          readOnly={readOnly}
          sending={sendingProposal}
          errorText={proposalErr}
          onSend={handleConfirmSend}
          onDraft={handleConfirmDraft}
          onCancel={handleConfirmCancel}
        />
      ) : null}
    </div>
  );
};
