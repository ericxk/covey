/**
 * Covey 2.0 聊天框主组件（TopicComposer）：
 * - 底栏左侧提供 + 附件与快捷菜单（+ ↔ ×）、@ 快捷面板触发钮与真实 5 档托管权限盾牌；
 * - 支持已选附件与引用预览标签条（真实调用 /api/v1/uploads，支持单点移除与按话题内存隔离）；
 * - 支持 @ / # 三合一快捷面板（键盘输入 @、/、# 或从 + 菜单唤出；/ 回显当前生效值且 /stop 走真实停止）；
 * - 集成上下文用量圆环（零假百分比）与内联 /compact 压缩弹层（填保留要点真实发送 /compact）；
 * - 保留 Harness、模型+5 档温感滑块、三态运行栏、按话题草稿与 390px 手机单行收放及贴底抽屉。
 */
import * as React from 'react';
import {
  AlertTriangle,
  ArrowUp,
  AtSign,
  ChevronDown,
  Loader2,
  Plus,
  RotateCcw,
  Square,
  Zap,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  AccountEntity,
  CheckpointEntity,
  ProjectEntity,
  QuestionEntity,
  TimerEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import { HubRequestError } from '@v2/net';
import {
  cn,
  Drawer,
  DrawerContent,
  DrawerTitle,
  DrawerTrigger,
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@v2/ui';
import { useImeGuard } from '../runtime/sharedHelpers';
import {
  buildComposerCatalog,
  clampEffortIndex,
  EFFORT_LEVELS,
  filterAndGroupModels,
  filterHarnesses,
  getEffortSpec,
  normalizeHarnessId,
  resolveComposerActionState,
  resolveComposerPlaceholder,
  resolveRunningStripText,
  type ComposerHarnessOption,
  type ComposerModelOption,
} from './composerLogic';
import { topicDraftStore, useTopicDraft } from './composerDrafts';
import {
  composeMessageWithAttachments,
  topicAttachmentStore,
  useTopicAttachments,
  validatePendingFile,
  type FileAttachmentItem,
} from './composerAttachments';
import {
  applyTriggerInsertion,
  buildAtCandidates,
  buildCompactCommandText,
  buildHashCandidates,
  buildSlashCommands,
  detectComposerTrigger,
  hashCandidateToAttachment,
  isDirectStopCommand,
  resolveContextUsage,
  resolveTopicAutonomyView,
  type AtCandidateItem,
  type AutonomyModeKey,
  type ComposerTriggerMatch,
  type HashCandidateItem,
  type SlashCommandItem,
  type TriPanelTab,
} from './composerP1Logic';
import { ComposerHarnessPanel, ComposerModelPanel, statusDotClass } from './ComposerPanels';
import {
  AutonomyShieldIcon,
  ComposerAttachmentStrip,
  ComposerAutonomyPanel,
  ComposerContextPanel,
  ComposerPlusPanel,
  ComposerTriPanel,
  ContextRingSvg,
} from './ComposerP1Panels';
import './composer.css';

export interface TopicComposerProps {
  topicId: string;
  topic?: TopicEntity | null;
  projectTitle?: string | null;
  accounts: readonly AccountEntity[];
  turns: readonly TurnEntity[];
  allTopics?: readonly TopicEntity[];
  projects?: readonly ProjectEntity[];
  activeRuns?: readonly TurnEntity[];
  timers?: readonly TimerEntity[];
  questions?: readonly QuestionEntity[];
  checkpoints?: readonly CheckpointEntity[];
  turnSteps?: readonly TurnStepEntity[];
  hasRunning: boolean;
  isStopping: boolean;
  runningJobId: string;
  runningStageLabel?: string | null;
  canStop: boolean;
  canStopAndRecall: boolean;
  openQuestionCount: number;
  sending: boolean;
  recallFocusSeq: number;
  oldPageUrl?: string | null;
  onSend: (originTopicId: string, text: string, delivery?: 'steer' | 'queue') => Promise<boolean>;
  onStop: () => Promise<boolean>;
  onStopAndRecall: () => Promise<void>;
  onUploadBlob?: (
    data: Blob | ArrayBuffer | Uint8Array,
    contentType: string,
  ) => Promise<{ blob_id: string; size: number }>;
  onHoldAutoAdvance?: (token: string) => Promise<boolean>;
}

type OpenOverlay = null | 'plus' | 'tri' | 'autonomy' | 'harness' | 'model' | 'context';
type ModelPanelView = 'effort' | 'list';

const EMPTY_TOPICS: readonly TopicEntity[] = Object.freeze([]);
const EMPTY_PROJECTS: readonly ProjectEntity[] = Object.freeze([]);
const EMPTY_TURNS: readonly TurnEntity[] = Object.freeze([]);
const EMPTY_TIMERS: readonly TimerEntity[] = Object.freeze([]);
const EMPTY_QUESTIONS: readonly QuestionEntity[] = Object.freeze([]);
const EMPTY_CHECKPOINTS: readonly CheckpointEntity[] = Object.freeze([]);
const EMPTY_STEPS: readonly TurnStepEntity[] = Object.freeze([]);

function isUploadUnsupportedError(err: unknown): boolean {
  if (err instanceof HubRequestError) {
    return err.status === 404 || err.status === 405 || err.code === 'not_found' || err.code === 'unsupported_op';
  }
  if (err && typeof err === 'object' && 'status' in err) {
    const st = (err as { status?: unknown }).status;
    if (st === 404 || st === 405) return true;
  }
  const msg = err instanceof Error ? err.message : String(err ?? '');
  return /404|not_found|unknown endpoint/iu.test(msg);
}

function makeAttachmentId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === 'function') {
    return `att_${c.randomUUID()}`;
  }
  return `att_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;
}

function ResponsiveComposerOverlay({
  isMobile,
  overlayId,
  title,
  open,
  onOpenChange,
  trigger,
  anchorRef,
  align = 'start',
  alignOffset,
  popoverClassName,
  initialFocus,
  children,
}: {
  isMobile: boolean;
  overlayId: Exclude<OpenOverlay, null>;
  title: string;
  open: boolean;
  onOpenChange: (next: boolean) => void;
  trigger?: React.ReactElement;
  anchorRef: React.RefObject<HTMLElement | null>;
  align?: 'start' | 'center' | 'end';
  alignOffset?: number;
  popoverClassName: string;
  initialFocus?: boolean;
  children: React.ReactNode;
}): React.ReactElement {
  if (isMobile) {
    return (
      <Drawer side="bottom" open={open} onOpenChange={onOpenChange}>
        {trigger ? <DrawerTrigger render={trigger} /> : null}
        <DrawerContent
          noPadding
          closable={false}
          className="rounded-t-[22px]"
          data-composer-overlay={overlayId}
        >
          <DrawerTitle className="sr-only">{title}</DrawerTitle>
          <div className="overflow-y-auto px-4 pt-3 pb-5">{children}</div>
        </DrawerContent>
      </Drawer>
    );
  }
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      {trigger ? <PopoverTrigger render={trigger} /> : null}
      <PopoverContent
        anchor={anchorRef}
        side="top"
        align={align}
        alignOffset={alignOffset}
        sideOffset={10}
        initialFocus={initialFocus}
        data-composer-overlay={overlayId}
        className={cn('v2-comp-popover rounded-[20px] border border-line p-3', popoverClassName)}
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}

function useIsMobileViewport(): boolean {
  const read = (): boolean =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(max-width: 767px)').matches;
  const [mobile, setMobile] = React.useState(read);

  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(max-width: 767px)');
    const sync = (): void => setMobile(mq.matches);
    sync();
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);

  return mobile;
}

export function TopicComposer({
  topicId,
  topic = null,
  projectTitle,
  accounts,
  turns,
  allTopics = EMPTY_TOPICS,
  projects = EMPTY_PROJECTS,
  activeRuns = EMPTY_TURNS,
  timers = EMPTY_TIMERS,
  questions = EMPTY_QUESTIONS,
  checkpoints = EMPTY_CHECKPOINTS,
  turnSteps = EMPTY_STEPS,
  hasRunning,
  isStopping,
  runningJobId,
  runningStageLabel,
  canStop,
  canStopAndRecall,
  openQuestionCount,
  sending,
  recallFocusSeq,
  oldPageUrl,
  onSend,
  onStop,
  onStopAndRecall,
  onUploadBlob,
  onHoldAutoAdvance,
}: TopicComposerProps): React.ReactElement {
  const ime = useImeGuard();
  const isMobile = useIsMobileViewport();
  const [inputText, setInputText] = useTopicDraft(topicId);
  const attachments = useTopicAttachments(topicId);

  const catalog = React.useMemo(
    () => buildComposerCatalog(accounts, turns),
    [accounts, turns],
  );

  const [openPop, setOpenPop] = React.useState<OpenOverlay>(null);
  const [modelView, setModelView] = React.useState<ModelPanelView>('effort');
  const [harnessQuery, setHarnessQuery] = React.useState('');
  const [modelQuery, setModelQuery] = React.useState('');
  const [mobileExpanded, setMobileExpanded] = React.useState(false);
  const [recallingBusy, setRecallingBusy] = React.useState(false);
  const [holdingAuto, setHoldingAuto] = React.useState(false);
  const [draggingFiles, setDraggingFiles] = React.useState(false);

  // @ / # 三合一面板与内联 /compact 状态
  const [triTab, setTriTab] = React.useState<TriPanelTab>('at');
  const [triTrigger, setTriTrigger] = React.useState<ComposerTriggerMatch | null>(null);
  const [triManualQuery, setTriManualQuery] = React.useState('');
  const [triActiveIndex, setTriActiveIndex] = React.useState(0);
  const [dismissedTriggerKey, setDismissedTriggerKey] = React.useState<string | null>(null);
  const [compactFocusNote, setCompactFocusNote] = React.useState('');

  // 本页预览态仅存内存，换话题或刷新页面立即回到真实值，绝不写 localStorage
  const [previewHarnessId, setPreviewHarnessId] = React.useState<string | null>(null);
  const [previewModelId, setPreviewModelId] = React.useState<string | null>(null);
  const [previewEffortIdx, setPreviewEffortIdx] = React.useState<number | null>(null);
  const [previewFastMode, setPreviewFastMode] = React.useState(false);
  const [previewAutonomyMode, setPreviewAutonomyMode] = React.useState<AutonomyModeKey | null>(null);

  const composerRef = React.useRef<HTMLDivElement | null>(null);
  const boxRef = React.useRef<HTMLFormElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const imageInputRef = React.useRef<HTMLInputElement | null>(null);
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);
  const fileObjectsRef = React.useRef<Map<string, File>>(new Map());
  const activeTopicIdRef = React.useRef(topicId);
  activeTopicIdRef.current = topicId;

  // 切话题时重置弹层与本页预览态，但保留各话题独立草稿与附件
  React.useEffect(() => {
    setOpenPop(null);
    setModelView('effort');
    setHarnessQuery('');
    setModelQuery('');
    setMobileExpanded(false);
    setTriTrigger(null);
    setTriManualQuery('');
    setTriActiveIndex(0);
    setDismissedTriggerKey(null);
    setCompactFocusNote('');
    setPreviewHarnessId(null);
    setPreviewModelId(null);
    setPreviewEffortIdx(null);
    setPreviewFastMode(false);
    setPreviewAutonomyMode(null);
  }, [topicId]);

  // 停并重改在当前话题落定回填后，展开并聚焦输入框
  React.useEffect(() => {
    if (recallFocusSeq <= 0) return;
    setMobileExpanded(true);
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, [recallFocusSeq]);

  const observedHarness = React.useMemo<ComposerHarnessOption | null>(() => {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const hid = normalizeHarnessId(turns[i]?.backend);
      if (!hid) continue;
      const found = catalog.harnesses.find((h) => h.id === hid);
      if (found) return found;
    }
    return null;
  }, [catalog.harnesses, turns]);

  const observedEffortIdx = React.useMemo<number | null>(() => {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const raw = (turns[i]?.effort ?? '').trim().toLowerCase();
      if (!raw) continue;
      const hit = EFFORT_LEVELS.find((e) => e.key === raw);
      if (hit) return hit.index;
    }
    return null;
  }, [turns]);

  const previewHarness = React.useMemo<ComposerHarnessOption | null>(
    () => (previewHarnessId ? catalog.harnesses.find((h) => h.id === previewHarnessId) ?? null : null),
    [catalog.harnesses, previewHarnessId],
  );
  const displayHarness = previewHarness ?? observedHarness;

  const displayModel = React.useMemo<ComposerModelOption | null>(() => {
    if (previewModelId) {
      const hit = catalog.observedModels.find((m) => m.id === previewModelId);
      if (hit) return hit;
    }
    return catalog.latestObservedModel;
  }, [catalog.latestObservedModel, catalog.observedModels, previewModelId]);

  const effectiveEffortIdx = previewEffortIdx ?? observedEffortIdx;
  const activeEffort = effectiveEffortIdx !== null ? getEffortSpec(effectiveEffortIdx) : null;
  const hasModelPreview = Boolean(
    (previewModelId && previewModelId !== catalog.latestObservedModel?.id) ||
      (previewEffortIdx !== null && previewEffortIdx !== observedEffortIdx) ||
      previewFastMode,
  );

  const contextView = React.useMemo(() => resolveContextUsage(topic, turns), [topic, turns]);
  const autonomyView = React.useMemo(
    () => resolveTopicAutonomyView(topic, questions, previewAutonomyMode),
    [previewAutonomyMode, questions, topic],
  );

  const hasAnyPreview = Boolean(previewHarness || hasModelPreview || autonomyView.isPreview);

  const hasDraft = inputText.trim().length > 0 || attachments.length > 0;
  const isMobileCollapsed = isMobile && !mobileExpanded && !hasDraft && openPop === null;

  const actionState = React.useMemo(
    () =>
      resolveComposerActionState({
        hasRunning,
        isStopping,
        hasDraft,
        sending: sending || recallingBusy,
        canStop,
        canStopAndRecall,
      }),
    [canStop, canStopAndRecall, hasDraft, hasRunning, isStopping, recallingBusy, sending],
  );

  React.useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    if (isMobileCollapsed) {
      el.style.height = '26px';
      return;
    }
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
  }, [inputText, isMobileCollapsed]);

  React.useEffect(() => {
    if (!isMobile || !mobileExpanded || hasDraft || openPop !== null) return undefined;
    const onPointerDown = (e: PointerEvent): void => {
      const root = composerRef.current;
      if (!root) return;
      if (e.target instanceof Node && root.contains(e.target)) return;
      setMobileExpanded(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [hasDraft, isMobile, mobileExpanded, openPop]);

  const handleOverlayChange = React.useCallback((which: Exclude<OpenOverlay, null>, next: boolean) => {
    if (next) {
      setMobileExpanded(true);
      if (which === 'model') {
        setModelView('effort');
        setModelQuery('');
      } else if (which === 'harness') {
        setHarnessQuery('');
      } else if (which === 'tri') {
        setTriActiveIndex(0);
      }
      setOpenPop(which);
      return;
    }
    setOpenPop((cur) => {
      if (cur !== which) return cur;
      if (which === 'tri') {
        setTriTrigger(null);
        setTriManualQuery('');
      }
      return null;
    });
  }, []);

  const openTriManually = React.useCallback((tab: TriPanelTab) => {
    setMobileExpanded(true);
    setTriTrigger(null);
    setTriManualQuery('');
    setTriTab(tab);
    setTriActiveIndex(0);
    setOpenPop('tri');
  }, []);

  // ── 附件真实上传与预览标签条 ────────────────────────────────────────────────
  const startUploadForItem = React.useCallback(
    async (originTopicId: string, itemId: string, file: File): Promise<void> => {
      if (!onUploadBlob) {
        topicAttachmentStore.updateFile(originTopicId, itemId, {
          status: 'unsupported',
          error: '直连服务暂未开放上传',
        });
        return;
      }
      topicAttachmentStore.updateFile(originTopicId, itemId, {
        status: 'uploading',
        error: undefined,
      });
      try {
        const res = await onUploadBlob(file, file.type || 'application/octet-stream');
        topicAttachmentStore.updateFile(originTopicId, itemId, {
          status: 'uploaded',
          blobId: res.blob_id,
          error: undefined,
        });
      } catch (err) {
        if (isUploadUnsupportedError(err)) {
          topicAttachmentStore.updateFile(originTopicId, itemId, {
            status: 'unsupported',
            error: '直连服务暂未开放上传',
          });
        } else {
          topicAttachmentStore.updateFile(originTopicId, itemId, {
            status: 'failed',
            error: err instanceof Error ? err.message : '上传失败',
          });
        }
      }
    },
    [onUploadBlob],
  );

  const handleFilesPicked = React.useCallback(
    (fileList: FileList | readonly File[] | null | undefined): void => {
      if (!fileList) return;
      const files = Array.from(fileList);
      if (files.length === 0) return;
      const originTopicId = topicId;
      let count = topicAttachmentStore.get(originTopicId).length;
      setMobileExpanded(true);

      for (const file of files) {
        const err = validatePendingFile(file, count);
        if (err) {
          toast.warning(err);
          continue;
        }
        const id = makeAttachmentId();
        const isImage = (file.type || '').toLowerCase().startsWith('image/');
        const previewUrl =
          isImage && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
            ? URL.createObjectURL(file)
            : undefined;
        const entry: FileAttachmentItem = {
          id,
          kind: 'file',
          name: file.name || (isImage ? '粘贴图片.png' : '未命名文件'),
          mime: file.type || 'application/octet-stream',
          size: file.size,
          isImage,
          previewUrl,
          status: onUploadBlob ? 'uploading' : 'unsupported',
          ...(onUploadBlob ? {} : { error: '直连服务暂未开放上传' }),
        };
        if (topicAttachmentStore.add(originTopicId, entry)) {
          count += 1;
          fileObjectsRef.current.set(id, file);
          if (onUploadBlob) {
            void startUploadForItem(originTopicId, id, file);
          }
        }
      }
    },
    [onUploadBlob, startUploadForItem, topicId],
  );

  const handleRemoveAttachment = React.useCallback(
    (id: string): void => {
      fileObjectsRef.current.delete(id);
      topicAttachmentStore.remove(topicId, id);
    },
    [topicId],
  );

  const handleRetryFileAttachment = React.useCallback(
    (id: string): void => {
      const file = fileObjectsRef.current.get(id);
      if (!file) {
        toast.warning('本地文件句柄已释放，请移除后重新选择');
        return;
      }
      void startUploadForItem(topicId, id, file);
    },
    [startUploadForItem, topicId],
  );

  // ── 文本发送、/stop 直达真实停任务、/compact 发送 ──────────────────────────
  const submitDraft = async (mode: 'normal' | 'steer' | 'queue'): Promise<void> => {
    const originTopicId = topicId;
    const rawSnapshot = inputText;
    const attSnapshot = topicAttachmentStore.get(originTopicId);
    if (sending || recallingBusy) return;

    // 普通话题直接输入 /stop 时拦截并走真实 stop 写操作，避免当普通文本发给模型
    if (attSnapshot.length === 0 && isDirectStopCommand(rawSnapshot)) {
      if (!hasRunning) {
        toast.info('当前没有正在运行的任务');
        return;
      }
      if (isStopping) {
        toast.info('当前任务正在停止中');
        return;
      }
      if (!canStop) {
        toast.warning('当前运行任务尚无有效任务号，暂不可停止');
        return;
      }
      const ok = await onStop();
      if (ok) {
        topicDraftStore.clearIfUnchanged(originTopicId, rawSnapshot);
      }
      return;
    }

    const composed = composeMessageWithAttachments(rawSnapshot, attSnapshot);
    if (!composed.ok) {
      if (attSnapshot.length > 0 || rawSnapshot.trim()) {
        toast.warning(composed.reason);
      }
      return;
    }

    const delivery = hasRunning ? (mode === 'queue' ? 'queue' : 'steer') : undefined;
    const ok = await onSend(originTopicId, composed.text, delivery);
    if (!ok) return;
    const clearedText = topicDraftStore.clearIfUnchanged(originTopicId, rawSnapshot);
    const clearedAtt =
      attSnapshot.length === 0
        ? true
        : topicAttachmentStore.clearIfIdsMatch(
            originTopicId,
            attSnapshot.map((a) => a.id),
          );
    if (clearedAtt) {
      for (const a of attSnapshot) fileObjectsRef.current.delete(a.id);
    }
    if (clearedText && clearedAtt && isMobile && activeTopicIdRef.current === originTopicId) {
      setMobileExpanded(false);
    }
  };

  const handleSendCompact = async (): Promise<void> => {
    if (sending || recallingBusy) return;
    const cmdText = buildCompactCommandText(compactFocusNote);
    const delivery = hasRunning ? 'queue' : undefined;
    const ok = await onSend(topicId, cmdText, delivery);
    if (!ok) return;
    setCompactFocusNote('');
    setOpenPop(null);
    toast.success(hasRunning ? '已排队发送 /compact 指令' : '已发送 /compact 指令');
  };

  const handleHoldAuto = async (token: string): Promise<void> => {
    if (!onHoldAutoAdvance || holdingAuto) return;
    setHoldingAuto(true);
    try {
      const ok = await onHoldAutoAdvance(token);
      if (ok) setOpenPop(null);
    } finally {
      setHoldingAuto(false);
    }
  };

  const handleRecallClick = async (): Promise<void> => {
    if (recallingBusy || actionState.stopRecallDisabled) return;
    setRecallingBusy(true);
    try {
      await onStopAndRecall();
    } finally {
      setRecallingBusy(false);
    }
  };

  // ── 面板过滤与 @ / # 候选计算 ──────────────────────────────────────────────
  const filteredHarnesses = React.useMemo(
    () => filterHarnesses(catalog.harnesses, harnessQuery),
    [catalog.harnesses, harnessQuery],
  );
  const groupedModels = React.useMemo(
    () => filterAndGroupModels(catalog.observedModels, modelQuery),
    [catalog.observedModels, modelQuery],
  );
  const filteredModelCount = React.useMemo(
    () => groupedModels.reduce((sum, g) => sum + g.items.length, 0),
    [groupedModels],
  );

  const activeTriQuery = triTrigger ? triTrigger.query : triManualQuery;
  const modelLabel = displayModel ? displayModel.name : '沿用当前配置';

  const slashItems = React.useMemo(
    () =>
      buildSlashCommands(
        {
          effortValue: activeEffort ? activeEffort.label : '沿用当前',
          effortIsPreview: previewEffortIdx !== null && previewEffortIdx !== observedEffortIdx,
          modelValue: modelLabel,
          modelIsPreview: Boolean(previewModelId && previewModelId !== catalog.latestObservedModel?.id),
          harnessValue: displayHarness ? displayHarness.name : '默认 Harness',
          harnessIsPreview: Boolean(previewHarness),
          contextValue: contextView.state === 'unavailable' ? '暂未上报' : contextView.barLabel,
          hasRunning,
          isStopping,
          canStop,
          runningJobId,
        },
        triTab === 'slash' ? activeTriQuery : '',
      ),
    [
      activeEffort,
      activeTriQuery,
      canStop,
      catalog.latestObservedModel?.id,
      contextView.barLabel,
      contextView.state,
      displayHarness,
      hasRunning,
      isStopping,
      modelLabel,
      observedEffortIdx,
      previewEffortIdx,
      previewHarness,
      previewModelId,
      runningJobId,
      triTab,
    ],
  );

  const atItems = React.useMemo(
    () =>
      buildAtCandidates({
        currentTopicId: topicId,
        topics: allTopics.length > 0 ? allTopics : topic ? [topic] : EMPTY_TOPICS,
        activeRuns,
        checkpoints,
        timers,
        projects,
        query: triTab === 'at' ? activeTriQuery : '',
      }),
    [activeRuns, activeTriQuery, allTopics, checkpoints, projects, timers, topic, topicId, triTab],
  );

  const hashItems = React.useMemo(
    () =>
      buildHashCandidates({
        topic,
        turns,
        checkpoints,
        turnSteps,
        query: triTab === 'hash' ? activeTriQuery : '',
      }),
    [activeTriQuery, checkpoints, topic, triTab, turnSteps, turns],
  );

  const currentTriLength =
    triTab === 'slash' ? slashItems.length : triTab === 'at' ? atItems.length : hashItems.length;
  const safeTriIndex =
    currentTriLength === 0 ? -1 : Math.min(triActiveIndex, currentTriLength - 1);

  const focusTextareaAt = React.useCallback((cursorPos?: number) => {
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (!el) return;
      el.focus();
      if (typeof cursorPos === 'number') {
        el.setSelectionRange(cursorPos, cursorPos);
      }
    });
  }, []);

  const handleSelectAt = React.useCallback(
    (item: AtCandidateItem) => {
      const { nextText, nextCursor } = applyTriggerInsertion(inputText, triTrigger, item.insertText);
      setInputText(nextText);
      setTriTrigger(null);
      setTriManualQuery('');
      setOpenPop(null);
      focusTextareaAt(nextCursor);
    },
    [focusTextareaAt, inputText, setInputText, triTrigger],
  );

  const handleSelectHash = React.useCallback(
    (item: HashCandidateItem) => {
      if (triTrigger) {
        const { nextText, nextCursor } = applyTriggerInsertion(inputText, triTrigger, '');
        setInputText(nextText);
        focusTextareaAt(nextCursor);
      } else {
        focusTextareaAt();
      }
      const added = topicAttachmentStore.add(topicId, hashCandidateToAttachment(item));
      if (!added) {
        const cur = topicAttachmentStore.get(topicId);
        if (cur.some((a) => a.kind === 'ref' && a.key === item.id)) {
          toast.info(`已添加引用：${item.title}`);
        } else {
          toast.warning('已达附件与引用数量上限（9 项）');
        }
      }
      setTriTrigger(null);
      setTriManualQuery('');
      setOpenPop(null);
    },
    [focusTextareaAt, inputText, setInputText, topicId, triTrigger],
  );

  const handleSelectSlash = React.useCallback(
    (item: SlashCommandItem) => {
      if (item.disabled) return;
      if (triTrigger) {
        const { nextText } = applyTriggerInsertion(inputText, triTrigger, '');
        setInputText(nextText);
      }
      setTriTrigger(null);
      setTriManualQuery('');

      if (item.id === 'effort') {
        setModelView('effort');
        setModelQuery('');
        setOpenPop('model');
        return;
      }
      if (item.id === 'model') {
        setModelView('list');
        setModelQuery('');
        setOpenPop('model');
        return;
      }
      if (item.id === 'harness') {
        setHarnessQuery('');
        setOpenPop('harness');
        return;
      }
      if (item.id === 'compact') {
        setOpenPop('context');
        requestAnimationFrame(() => {
          const el = document.querySelector<HTMLInputElement>('[data-compact-focus-input="true"]');
          el?.focus();
        });
        return;
      }
      // /stop：直接触发真实 stop 写操作
      setOpenPop(null);
      if (hasRunning && canStop && !isStopping) {
        void onStop();
      } else {
        toast.info('当前没有正在运行的任务');
      }
    },
    [canStop, hasRunning, inputText, isStopping, onStop, setInputText, triTrigger],
  );

  const handleTextareaChange = (e: React.ChangeEvent<HTMLTextAreaElement>): void => {
    const nextVal = e.target.value;
    const cursor = e.target.selectionStart ?? nextVal.length;
    setInputText(nextVal);

    const match = detectComposerTrigger(nextVal, cursor);
    if (match) {
      const key = `${match.start}:${match.triggerChar}`;
      if (dismissedTriggerKey !== key) {
        setTriTrigger(match);
        setTriManualQuery('');
        setTriTab(match.tab);
        setTriActiveIndex(0);
        setOpenPop('tri');
      }
    } else {
      if (dismissedTriggerKey !== null) setDismissedTriggerKey(null);
      if (openPop === 'tri' && triTrigger !== null) {
        setTriTrigger(null);
        setOpenPop(null);
      }
    }
  };

  const placeholder = resolveComposerPlaceholder({
    hasRunning,
    isStopping,
    openQuestionCount,
    compact: isMobile,
  });
  const runStripText = resolveRunningStripText({
    runningJobId,
    isStopping,
    stageLabel: runningStageLabel,
  });

  // ── 面板内容实例 ────────────────────────────────────────────────────────────
  const plusPanel = (
    <ComposerPlusPanel
      contextLabel={contextView.barLabel}
      autonomyShortLabel={autonomyView.spec.shortLabel}
      autonomyMode={autonomyView.displayMode}
      oldPageUrl={oldPageUrl}
      onPickImage={() => {
        setOpenPop(null);
        imageInputRef.current?.click();
      }}
      onPickFile={() => {
        setOpenPop(null);
        fileInputRef.current?.click();
      }}
      onOpenTri={openTriManually}
      onOpenContext={() => handleOverlayChange('context', true)}
      onOpenAutonomy={() => handleOverlayChange('autonomy', true)}
    />
  );

  const triPanel = (
    <ComposerTriPanel
      tab={triTab}
      query={activeTriQuery}
      showSearchInput={triTrigger === null}
      activeIndex={safeTriIndex}
      atItems={atItems}
      slashItems={slashItems}
      hashItems={hashItems}
      oldPageUrl={oldPageUrl}
      onTabChange={(nextTab) => {
        setTriTab(nextTab);
        setTriActiveIndex(0);
      }}
      onQueryChange={(nextQ) => {
        setTriManualQuery(nextQ);
        setTriActiveIndex(0);
      }}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
      onHoverIndex={setTriActiveIndex}
      onSelectAt={handleSelectAt}
      onSelectSlash={handleSelectSlash}
      onSelectHash={handleSelectHash}
    />
  );

  const contextPanel = (
    <ComposerContextPanel
      contextView={contextView}
      focusNote={compactFocusNote}
      sending={sending}
      hasRunning={hasRunning}
      oldPageUrl={oldPageUrl}
      onFocusNoteChange={setCompactFocusNote}
      onSendCompact={() => void handleSendCompact()}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
      guardFormEnter={ime.guardFormEnter}
    />
  );

  const autonomyPanel = (
    <ComposerAutonomyPanel
      view={autonomyView}
      holdingAuto={holdingAuto}
      oldPageUrl={oldPageUrl}
      onSelectMode={(mode) => {
        setPreviewAutonomyMode(mode === autonomyView.realMode ? null : mode);
      }}
      onResetPreview={() => setPreviewAutonomyMode(null)}
      onHoldAutoAdvance={onHoldAutoAdvance ? (tok) => void handleHoldAuto(tok) : undefined}
    />
  );

  const harnessPanel = (
    <ComposerHarnessPanel
      catalog={catalog}
      filteredHarnesses={filteredHarnesses}
      previewHarnessId={previewHarnessId}
      query={harnessQuery}
      oldPageUrl={oldPageUrl}
      onQueryChange={setHarnessQuery}
      onSelectHarness={(h) => {
        setPreviewHarnessId(h.id);
        setOpenPop(null);
      }}
      onResetPreview={() => {
        setPreviewHarnessId(null);
        setOpenPop(null);
      }}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
    />
  );

  const modelPanel = (
    <ComposerModelPanel
      view={modelView}
      previewHarness={displayHarness}
      displayModel={displayModel}
      observedModels={catalog.observedModels}
      groupedModels={groupedModels}
      filteredModelCount={filteredModelCount}
      previewEffortIdx={effectiveEffortIdx}
      fastMode={previewFastMode}
      hasModelPreview={hasModelPreview}
      query={modelQuery}
      oldPageUrl={oldPageUrl}
      onViewChange={setModelView}
      onQueryChange={setModelQuery}
      onSelectModel={(m) => {
        setPreviewModelId(m.id);
        setModelView('effort');
      }}
      onSelectEffort={(idx) => {
        setPreviewEffortIdx(clampEffortIndex(idx, EFFORT_LEVELS.length));
      }}
      onToggleFast={() => setPreviewFastMode((cur) => !cur)}
      onResetPreview={() => {
        setPreviewModelId(null);
        setPreviewEffortIdx(null);
        setPreviewFastMode(false);
      }}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
    />
  );

  // ── 触发按钮元素 ────────────────────────────────────────────────────────────
  const plusTriggerButton = (
    <button
      type="button"
      data-composer-plus-btn="true"
      data-open={openPop === 'plus' ? 'true' : 'false'}
      aria-label={openPop === 'plus' ? '关闭添加菜单' : '添加附件或快捷入口'}
      title={openPop === 'plus' ? '关闭菜单' : '添加附件、引用或快捷指令'}
      onClick={(e) => e.stopPropagation()}
      className="v2-comp-icon-btn v2-focus v2-hit"
    >
      <Plus className="v2-comp-plus-icon size-4" strokeWidth={2.1} aria-hidden="true" />
    </button>
  );

  const atTriggerButton = (
    <button
      type="button"
      data-composer-at-btn="true"
      data-open={openPop === 'tri' ? 'true' : 'false'}
      aria-label="打开 @ / # 快捷引用与指令面板"
      title="引用话题、指令或产物（@ / #）"
      onClick={(e) => {
        e.stopPropagation();
        if (openPop !== 'tri') {
          setTriTrigger(null);
          setTriManualQuery('');
          setTriTab('at');
          setTriActiveIndex(0);
        }
      }}
      className="v2-comp-icon-btn v2-comp-at-btn v2-comp-mob-hide v2-focus v2-hit"
    >
      <AtSign className="size-4" aria-hidden="true" />
    </button>
  );

  const autonomyTriggerButton = (
    <button
      type="button"
      data-composer-autonomy-btn="true"
      data-autonomy-mode={autonomyView.displayMode}
      data-autonomy-tone={autonomyView.spec.tone}
      data-open={openPop === 'autonomy' ? 'true' : 'false'}
      data-preview-active={autonomyView.isPreview ? 'true' : 'false'}
      aria-label={`托管权限模式：${autonomyView.spec.title}${autonomyView.isPreview ? '（预览）' : ''}`}
      title={`托管权限：${autonomyView.spec.title}${autonomyView.isPreview ? '（本页预览）' : ''}`}
      onClick={(e) => e.stopPropagation()}
      className="v2-comp-icon-btn v2-comp-autonomy-btn v2-comp-mob-hide v2-focus v2-hit"
    >
      <AutonomyShieldIcon mode={autonomyView.displayMode} className="size-4" />
      {autonomyView.isPreview ? (
        <span className="v2-comp-shield-preview-dot" aria-hidden="true" />
      ) : null}
    </button>
  );

  const contextTriggerButton = (
    <button
      type="button"
      data-composer-context-btn="true"
      data-ctx-state={contextView.state}
      data-ctx-tone={contextView.tone}
      data-open={openPop === 'context' ? 'true' : 'false'}
      aria-label={
        contextView.state === 'full'
          ? `上下文窗口用量 ${contextView.headerText}，点击打开压缩`
          : contextView.state === 'used_only'
            ? `上下文已用 ${contextView.barLabel}，点击打开压缩`
            : '上下文窗口用量暂未上报，点击打开 /compact 压缩'
      }
      title={
        contextView.state === 'unavailable'
          ? '上下文用量暂未上报（可点开直接发送 /compact）'
          : `上下文窗口：${contextView.headerText}`
      }
      onClick={(e) => e.stopPropagation()}
      className="v2-comp-ctx-btn v2-comp-mob-hide v2-focus v2-hit"
    >
      <ContextRingSvg pct={contextView.pct} tone={contextView.tone} className="size-4" />
      <span className="v2-comp-ctx-label font-mono tabular-nums">{contextView.barLabel}</span>
    </button>
  );

  const harnessTriggerButton = (
    <button
      type="button"
      data-composer-harness-btn="true"
      data-open={openPop === 'harness' ? 'true' : 'false'}
      data-preview-active={previewHarness ? 'true' : 'false'}
      aria-label={
        previewHarness
          ? `Harness 本页预览：${previewHarness.name}`
          : displayHarness
            ? `当前 Harness：${displayHarness.name}`
            : '查看 Harness（当前默认配置）'
      }
      title={
        previewHarness
          ? `${previewHarness.name}（仅本页预览，未生效）`
          : displayHarness
            ? `${displayHarness.name}（切换请到旧页面）`
            : 'Harness 列表（切换请到旧页面）'
      }
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide"
    >
      <span
        style={displayHarness ? { backgroundColor: `var(${displayHarness.badgeVar})` } : undefined}
        data-default={displayHarness ? 'false' : 'true'}
        className="v2-comp-harness-badge"
        aria-hidden="true"
      >
        {displayHarness ? displayHarness.icon : 'H'}
      </span>
      <span className="v2-comp-harness-name">
        {displayHarness ? displayHarness.name : '默认 Harness'}
      </span>
      {previewHarness ? (
        <span data-composer-preview-badge="harness" className="v2-comp-preview-tag">
          预览
        </span>
      ) : null}
      {displayHarness &&
      (displayHarness.availability === 'degraded' || displayHarness.availability === 'offline') ? (
        <span
          className={cn('size-1.5 rounded-full', statusDotClass(displayHarness.availability))}
          aria-hidden="true"
        />
      ) : null}
      <ChevronDown className="size-3 shrink-0 text-ink-3" aria-hidden="true" />
    </button>
  );

  const modelTriggerButton = (
    <button
      type="button"
      data-composer-model-btn="true"
      data-open={openPop === 'model' ? 'true' : 'false'}
      data-effort-level={activeEffort?.key ?? 'unset'}
      data-fast-active={previewFastMode ? 'true' : 'false'}
      data-preview-active={hasModelPreview ? 'true' : 'false'}
      aria-label={
        activeEffort
          ? `模型与思考强度：${modelLabel}，档位 ${activeEffort.label}`
          : `当前模型：${modelLabel}`
      }
      title={
        displayModel
          ? `${displayModel.name}（${displayModel.id}）`
          : '本话题尚未记录模型，沿用当前配置'
      }
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide min-w-0 shrink"
    >
      <span className="v2-comp-model-name">{modelLabel}</span>
      {previewFastMode ? (
        <Zap
          className="size-3 shrink-0 fill-current text-warn"
          aria-label="极速模式预览"
        />
      ) : null}
      {activeEffort ? (
        <span className="v2-eff-tag" data-effort={activeEffort.key}>
          <span className="v2-eff-tag-dot" aria-hidden="true" />
          <span>{activeEffort.label}</span>
        </span>
      ) : null}
      {hasModelPreview ? (
        <span data-composer-preview-badge="model" className="v2-comp-preview-tag">
          预览
        </span>
      ) : null}
      <ChevronDown className="size-3 shrink-0 text-ink-3" aria-hidden="true" />
    </button>
  );

  return (
    <div ref={composerRef} className="v2-comp-dock">
      {/* 隐藏原生文件选择器（图片与通用文件） */}
      <input
        ref={imageInputRef}
        type="file"
        accept="image/*"
        multiple
        tabIndex={-1}
        aria-hidden="true"
        data-composer-image-input="true"
        className="hidden"
        onChange={(e) => {
          handleFilesPicked(e.target.files);
          e.target.value = '';
        }}
      />
      <input
        ref={fileInputRef}
        type="file"
        multiple
        tabIndex={-1}
        aria-hidden="true"
        data-composer-file-input="true"
        className="hidden"
        onChange={(e) => {
          handleFilesPicked(e.target.files);
          e.target.value = '';
        }}
      />

      {/* 待答问题卡提醒条 */}
      {openQuestionCount > 0 ? (
        <div
          data-question-blocks-hint="true"
          className="mb-2 flex items-center gap-2 rounded-ctl border border-warn-line bg-warn-tint/80 px-3 py-1.5 text-[12px] text-warn-ink"
        >
          <AlertTriangle className="size-3.5 shrink-0" />
          <span>
            上方有待你处理的问题卡，请优先在卡片里直接作答；普通话题直接发话可能会被主进程提示先回卡片。
          </span>
        </div>
      ) : null}

      {/* 运行态顶部轻量提示条：有草稿时在此放置唯一停止钮（桌面与手机一致） */}
      {actionState.showRunStrip ? (
        <div data-composer-run-strip="true" className="v2-comp-run-strip">
          <span className="flex min-w-0 items-center gap-2">
            <span className="size-2 shrink-0 rounded-full bg-brand" aria-hidden="true" />
            <span className="truncate">{runStripText}</span>
          </span>
          {actionState.showStripStop ? (
            <button
              type="button"
              disabled={actionState.stripStopDisabled}
              data-composer-strip-stop="true"
              aria-label={isStopping ? '正在停止' : '停止当前任务'}
              onClick={() => void onStop()}
              className="v2-focus v2-hit inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-full border-0 bg-transparent px-2 py-0.5 text-[12px] font-semibold text-inherit hover:bg-hover disabled:cursor-not-allowed disabled:opacity-40"
            >
              {isStopping ? (
                <Loader2 className="v2-spin size-3" />
              ) : (
                <Square className="size-2.5 fill-current" />
              )}
              <span>{isStopping ? '正在停' : '停止'}</span>
            </button>
          ) : null}
        </div>
      ) : null}

      {/* 已选附件与引用预览标签条 */}
      <ComposerAttachmentStrip
        items={attachments}
        oldPageUrl={oldPageUrl}
        onRemove={handleRemoveAttachment}
        onRetryFile={handleRetryFileAttachment}
      />

      {/* 核心输入胶囊盒 */}
      <form
        ref={boxRef}
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft(actionState.sendActionKind);
        }}
        onDragOver={(e) => {
          if (!Array.from(e.dataTransfer?.types ?? []).includes('Files')) return;
          e.preventDefault();
          setDraggingFiles(true);
        }}
        onDragLeave={(e) => {
          if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
          setDraggingFiles(false);
        }}
        onDrop={(e) => {
          if (!e.dataTransfer?.files?.length) return;
          e.preventDefault();
          setDraggingFiles(false);
          handleFilesPicked(e.dataTransfer.files);
        }}
        data-topic-composer={topicId}
        data-composer-mode={actionState.mode}
        data-mobile-collapsed={isMobileCollapsed ? 'true' : 'false'}
        data-dragging={draggingFiles ? 'true' : 'false'}
        onClick={(e) => {
          if (!isMobileCollapsed) return;
          if (e.target instanceof Element && e.target.closest('button, a, [role="button"]')) return;
          setMobileExpanded(true);
          requestAnimationFrame(() => textareaRef.current?.focus());
        }}
        className="v2-comp-box"
      >
        <textarea
          ref={textareaRef}
          rows={1}
          value={inputText}
          onFocus={() => {
            if (isMobile) setMobileExpanded(true);
          }}
          onChange={handleTextareaChange}
          onPaste={(e) => {
            const pastedFiles = Array.from(e.clipboardData?.files ?? []);
            if (pastedFiles.length === 0) return;
            e.preventDefault();
            handleFilesPicked(pastedFiles);
          }}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          onKeyDown={(e) => {
            if (ime.isComposing(e)) return;

            // @ / # 三合一面板开启时：↑↓ 选择、Enter 确认、Esc 关闭
            if (openPop === 'tri') {
              if (e.key === 'ArrowDown' && currentTriLength > 0) {
                e.preventDefault();
                setTriActiveIndex((i) => (i + 1) % currentTriLength);
                return;
              }
              if (e.key === 'ArrowUp' && currentTriLength > 0) {
                e.preventDefault();
                setTriActiveIndex((i) => (i - 1 + currentTriLength) % currentTriLength);
                return;
              }
              if (e.key === 'Enter' && !e.shiftKey && safeTriIndex >= 0) {
                e.preventDefault();
                if (triTab === 'slash' && slashItems[safeTriIndex]) {
                  handleSelectSlash(slashItems[safeTriIndex]);
                } else if (triTab === 'at' && atItems[safeTriIndex]) {
                  handleSelectAt(atItems[safeTriIndex]);
                } else if (triTab === 'hash' && hashItems[safeTriIndex]) {
                  handleSelectHash(hashItems[safeTriIndex]);
                }
                return;
              }
              if (e.key === 'Escape') {
                e.preventDefault();
                if (triTrigger) {
                  setDismissedTriggerKey(`${triTrigger.start}:${triTrigger.triggerChar}`);
                }
                setTriTrigger(null);
                setTriManualQuery('');
                setOpenPop(null);
                return;
              }
            }

            if (e.key === 'Escape') {
              if (openPop !== null) {
                e.preventDefault();
                setOpenPop(null);
              } else if (isMobile && !hasDraft) {
                setMobileExpanded(false);
                textareaRef.current?.blur();
              }
              return;
            }
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              void submitDraft(hasRunning ? 'queue' : 'normal');
              return;
            }
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              void submitDraft(actionState.sendActionKind);
            }
          }}
          data-topic-input={topicId}
          placeholder={placeholder}
          className="v2-comp-ta"
        />

        <div className="v2-comp-bar">
          {/* 左侧 / 中间：+ 附件菜单、@ 面板、托管权限盾牌、Harness、模型与思考强度 */}
          <div className="v2-comp-group v2-comp-left-group min-w-0">
            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="plus"
              title="添加附件或快捷入口"
              open={openPop === 'plus'}
              onOpenChange={(next) => handleOverlayChange('plus', next)}
              trigger={plusTriggerButton}
              anchorRef={boxRef}
              align="start"
              popoverClassName="w-[320px]"
            >
              {plusPanel}
            </ResponsiveComposerOverlay>

            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="tri"
              title="快捷引用与指令面板"
              open={openPop === 'tri'}
              onOpenChange={(next) => handleOverlayChange('tri', next)}
              trigger={isMobile ? undefined : atTriggerButton}
              anchorRef={boxRef}
              align="start"
              initialFocus={false}
              popoverClassName="w-[min(540px,calc(100vw-32px))]"
            >
              {triPanel}
            </ResponsiveComposerOverlay>

            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="autonomy"
              title="托管权限模式"
              open={openPop === 'autonomy'}
              onOpenChange={(next) => handleOverlayChange('autonomy', next)}
              trigger={autonomyTriggerButton}
              anchorRef={boxRef}
              align="start"
              popoverClassName="w-[376px]"
            >
              {autonomyPanel}
            </ResponsiveComposerOverlay>

            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="harness"
              title="选择 Harness"
              open={openPop === 'harness'}
              onOpenChange={(next) => handleOverlayChange('harness', next)}
              trigger={harnessTriggerButton}
              anchorRef={boxRef}
              align="start"
              popoverClassName="w-[336px]"
            >
              {harnessPanel}
            </ResponsiveComposerOverlay>

            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="model"
              title="模型与思考强度"
              open={openPop === 'model'}
              onOpenChange={(next) => handleOverlayChange('model', next)}
              trigger={modelTriggerButton}
              anchorRef={boxRef}
              align="start"
              alignOffset={120}
              popoverClassName="w-[344px]"
            >
              {modelPanel}
            </ResponsiveComposerOverlay>
          </div>

          {/* 右侧：上下文用量环 + Covey 三态运行动作栏 */}
          <div className="v2-comp-group v2-comp-right-group shrink-0">
            <ResponsiveComposerOverlay
              isMobile={isMobile}
              overlayId="context"
              title="上下文窗口与压缩"
              open={openPop === 'context'}
              onOpenChange={(next) => handleOverlayChange('context', next)}
              trigger={contextTriggerButton}
              anchorRef={boxRef}
              align="end"
              popoverClassName="w-[348px]"
            >
              {contextPanel}
            </ResponsiveComposerOverlay>

            {actionState.showStopRecall ? (
              <button
                type="button"
                disabled={actionState.stopRecallDisabled}
                data-composer-recall="true"
                aria-label="停并重改"
                title="停并重改：确认停下后把刚发的话放回输入框"
                onClick={(e) => {
                  e.stopPropagation();
                  void handleRecallClick();
                }}
                className="v2-comp-act v2-comp-act-circle v2-focus v2-hit"
              >
                {recallingBusy ? (
                  <Loader2 className="v2-spin size-4" />
                ) : (
                  <RotateCcw className="size-4" />
                )}
              </button>
            ) : null}

            {actionState.showStop ? (
              <button
                type="button"
                disabled={actionState.stopDisabled}
                data-composer-stop="true"
                aria-label={isStopping ? '正在停止' : '停止当前任务'}
                title={
                  isStopping
                    ? '正在停止当前任务…'
                    : canStop
                      ? '停止当前任务'
                      : '等待分配任务号，暂不可停止'
                }
                onClick={(e) => {
                  e.stopPropagation();
                  void onStop();
                }}
                className="v2-comp-act v2-comp-act-circle v2-comp-act-stop v2-focus v2-hit"
              >
                {isStopping ? (
                  <Loader2 className="v2-spin size-3.5" />
                ) : (
                  <Square className="size-3 fill-current" />
                )}
              </button>
            ) : null}

            {actionState.showQueue ? (
              <button
                type="button"
                disabled={actionState.queueDisabled}
                data-composer-queue="true"
                aria-label="排到下一轮"
                title="排到下一轮执行（⌘Enter）"
                onClick={(e) => {
                  e.stopPropagation();
                  void submitDraft('queue');
                }}
                className="v2-comp-act v2-focus v2-hit"
              >
                <span>排队</span>
                <span className="hidden font-mono text-[10.5px] text-ink-3 md:inline">⌘↵</span>
              </button>
            ) : null}

            {actionState.showSend ? (
              <button
                type="submit"
                disabled={actionState.sendDisabled}
                data-topic-send={topicId}
                data-send-kind={actionState.sendActionKind}
                aria-label={
                  actionState.sendActionKind === 'steer'
                    ? '补充进当前轮'
                    : actionState.sendActionKind === 'queue'
                      ? '排到下一轮发送'
                      : '发送'
                }
                title={
                  actionState.sendActionKind === 'steer'
                    ? '补充进当前轮（Enter）'
                    : actionState.sendActionKind === 'queue'
                      ? '当前轮正在停，将排到下一轮（Enter）'
                      : '发送（Enter）'
                }
                onClick={(e) => e.stopPropagation()}
                className="v2-comp-act v2-comp-act-circle v2-comp-act-pri v2-focus v2-hit"
              >
                {sending ? (
                  <Loader2 className="v2-spin size-4" />
                ) : (
                  <ArrowUp className="size-4" strokeWidth={2.2} />
                )}
              </button>
            ) : null}
          </div>
        </div>
      </form>

      {/* 桌面轻量下托盘（手机端自动隐藏以省垂直空间） */}
      <div className="v2-comp-subtray">
        <div className="flex min-w-0 items-center gap-2 truncate">
          <span>作用域：{projectTitle ? `专项「${projectTitle}」` : '普通话题'}</span>
          <span aria-hidden="true">·</span>
          <span data-subtray-autonomy="true">
            托管：{autonomyView.spec.shortLabel}
            {autonomyView.isPreview ? '（预览）' : ''}
          </span>
          {hasAnyPreview ? (
            <>
              <span aria-hidden="true">·</span>
              <span>含本页预览项，刷新后恢复</span>
            </>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            data-subtray-slash="true"
            onClick={() => openTriManually('slash')}
            className="v2-comp-subtray-btn v2-focus font-mono"
          >
            / 指令
          </button>
          <span className="font-mono text-[11px] text-ink-3">
            {hasRunning
              ? isStopping
                ? 'Enter 排队 · Shift+Enter 换行'
                : 'Enter 补充 · ⌘Enter 排队'
              : 'Enter 发送 · Shift+Enter 换行'}
          </span>
        </div>
      </div>
    </div>
  );
}
