import React, { createContext, Suspense, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUp, AtSign, ChevronDown, Code2, ListEnd, Maximize2, Minimize2, PanelBottom, PanelRight, Paperclip, Plus, SlidersHorizontal, Square, Type, Undo2, UserPlus } from 'lucide-react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { ErrorBoundary } from 'react-error-boundary';
import type { SayDelivery, SayFile, SayPayload } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSendOutbox } from './sendOp';
import { STOPPING_WORD } from './opWords';
import { addPending, patchPending, setDraft, useDraft, type PendingFile } from '@client/src/lib/conv-store';
import { afterSend, perFrame, whenIdle } from '@client/src/lib/idle';
import { newOpId, snapshotFetched } from '@client/src/hooks/use-workbench';

/** 首份线上快照落地后多久（再等空闲）把编辑器的代码取好 */
const RICH_PRELOAD_MS = 5000;
import { errorText } from './format';
import { localImage, useAttachments, type Attachment } from './attachments';
import { applyTextPaste, BIG_HINT, composerMaxHeight, ENTER_HINT, htmlLinksToMarkdown, QUEUE_KEY, SEND_KEY, SIDE_QUEUE_KEY, sideEnterHint, sideQueueEnterHint } from './composerText';
import { insertMarkdownAtCursor } from './sideComposer';
import type { LaunchBox } from './launch';
import { LaunchLine, LaunchNote, LaunchPanel } from './LaunchPanel';
import { pref, setPref } from './lib';
import { resolveSayDelivery } from './queuedState';
import { resolveComposerSendMode } from './convState';
import type { EditHandle, Trigger } from './RichText';
import { resolveMentionTrigger } from './room';
import { fromLite, liteText, mentionsIn, mentionToken, plainMentions } from './mention';
import type { MentionAttrs } from './mention';
import { isMentionListInteracting } from './mentionEnv';
import './composer.css';
import { useComposerFiles } from './ComposerFiles';
import { useComposerKeys } from './useComposerKeys';
import { Sheet } from './m/Sheet';
import { usePaneFocused } from './PaneContext';
import { OutsideReplyBar } from './OutsideReplyBar';
import { buildSayReplyExternal, outsideReplyCopy, outsideReplyPlaceholder, type OutsideTargetMeta } from './outsideReply';

/** 手机输入底座顶部预留的轻量状态槽（用于展示负责人待切换等与配置栏关联的单行状态条） */
export const MobileConfigNoticeSlotCtx = createContext<HTMLDivElement | null>(null);

/* 富文本编辑器（TipTap 3）按需加载（T1081 LiteComposer）：手机默认用原生文本框（挂上不到 1 毫秒，@、附件、贴图都在），
 * 电脑先画文本框、浏览器空闲时换成编辑器（在打字就等失焦再换）；编辑器的代码单独一个包，用到才下载。 */
const loadRich = (): Promise<typeof import('./RichText')> => import('./RichText');
const RichLazy = React.lazy(() => loadRich().then((m) => ({ default: m.RichText })));
/** 先把编辑器的代码取好（电脑上首屏以后空闲时） */
const preloadRich = (): void => {
  void loadRich().catch(() => undefined);
};
/** 输入框用哪种：rich 富文本（TipTap），lite 原生文本框（@ 显示成“@名字”），source 原生文本框看 Markdown 源码 */
type ComposerMode = 'rich' | 'lite' | 'source';
/** 手机上输入框默认轻量；点“Aa”换成富文本，记在本机（composer_rich=1） */
const RICH_PREF = 'composer_rich';
/** 浏览器支持 CSS field-sizing（文本框随内容长高，不用每个按键量一遍整页） */
const fieldSizing: boolean = typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');

/** 对话题说一句（发件箱 say）：先进“刚发出”的气泡，结果跟着发件行走。输入框和「继续」这类按钮共用。v20：可带附件（已传完的）；v71：可带 delivery=queue 排到下一轮、reuseImages 复用历史图；v106：外部直答话题可带 replyExternal 同步发回原会话；发补充时可附带 targetJobId 校验原轮次仍在运行 */
export function useSay(topicKey: string): (text: string, baseSeq: number, files?: SayFile[], delivery?: SayDelivery, targetJobId?: string, reuseImages?: string[], replyExternal?: boolean) => void {
  const send = useSendOutbox();
  return (text: string, baseSeq: number, files: SayFile[] = [], delivery?: SayDelivery, targetJobId?: string, reuseImages: string[] = [], replyExternal = false): void => {
    const value: string = text.trim();
    if (!value && !files.length && !reuseImages.length) return;
    const id: string = newOpId();
    const shown: PendingFile[] = files.map((f: SayFile) => ({
      id: f.id,
      name: f.name,
      mime: f.mime,
      size: f.size,
      ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}),
    }));
    const at: number = Date.now();
    const target: string = delivery === 'queue' ? '' : (targetJobId ?? '').trim();
    const payload: SayPayload = {
      text: value,
      ...buildSayReplyExternal(replyExternal),
      ...(files.length ? { files } : {}),
      ...(reuseImages.length ? { reuse_images: reuseImages } : {}),
      ...(delivery === 'queue' ? { delivery: 'queue' } : {}),
      ...(target ? { target_job_id: target } : {}),
    };
    // 先发请求、下一个任务再画“发送中”的气泡（气泡区单独订阅 PendingList，不带整段对话重画）
    send.mutate(
      { op_id: id, kind: 'say', topic_key: topicKey, payload: { ...payload } },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
    afterSend(() => addPending(
      topicKey,
      {
        id,
        text: value,
        at,
        baseSeq,
        phase: 'sending',
        ...(delivery === 'queue' ? { delivery: 'queue' } : {}),
        ...(shown.length ? { files: shown } : {}),
        ...(reuseImages.length ? { reuseImages } : {}),
        ...(replyExternal ? { replyExternal: true } : {}),
      },
      topicKey,
      false,
      target || undefined,
    ));
  };
}

/** 一次按键里大厅要看的部分（React 的和编辑器的按键事件都有） */
export interface KeyLike {
  key: string;
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey?: boolean;
  altKey?: boolean;
  preventDefault: () => void;
}

/** 触屏手机（没有鼠标悬停、指针粗）：屏幕键盘的回车只换行，点发送钮发；窄窗口的电脑仍按电脑算 */
const touchFirst = (): boolean => typeof window !== 'undefined' && !!window.matchMedia?.('(hover: none) and (pointer: coarse)').matches;

/** 外面能对输入框做的：聚焦、清空、外部填入整段内容、在末尾插字、在当前光标处插字、插 @ 胶囊 */
export interface ComposerHandle {
  focus: () => void;
  clear: () => void;
  setValue: (v: string) => void;
  insert: (s: string) => void;
  /** 在最近光标处插入内容（右侧并排写作态划词点「引用」使用） */
  insertAtCursor: (s: string) => void;
  /** 插一枚 @ 胶囊：给了 range（正在打的“@查询词”）就换掉它，没给就插在光标处；源码模式写成 [@T586](covey-mention:…) 记号 */
  mention: (attrs: MentionAttrs, range?: Trigger) => void;
}

/** 大厅和话题页的输入框：上沿多一块（点到谁、由谁汇总、引用哪条、@ 候选）；按键先给 keys（@ 候选的上下键、回车、Esc），它返回 true 就不再往下走 */
export interface ComposerRoute {
  top: React.ReactNode;
  /** 右侧并排写作态：编辑区上方仅保留目标条、引用条与「请人一起看」 */
  sideTop?: React.ReactNode;
  /** 右侧并排写作态：@ 候选列表放在编辑区下方、底栏上方，避免把编辑区正文往下挤 */
  sidePicks?: React.ReactNode;
  keys?: (e: KeyLike) => boolean;
  send: (text: string, files: SayFile[], delivery?: SayDelivery, reuseImages?: string[]) => boolean;
  /** 光标前正在打 @（查询词和位置）或不在打（null）：@ 候选跟着它；组字（中文输入法）时不会给 */
  onTrigger?: (t: Trigger | null) => void;
  /** 底栏左侧的小胶囊（由谁汇总）；手机放输入框上方一行 */
  chip?: React.ReactNode;
  /** 发送钮的 title：完整的去向（“由 T586 汇总，请 T505 协助”） */
  title?: string;
  /** 发起前就拦下的原因（协助方太多）：发送钮点不了，写着为什么 */
  blocked?: string;
}

/**
 * 底部输入框（T616）：
 * - 按键和飞书聊天一样（T761，composerText.ts 的 enterAction）：收着时 Enter 发送，Shift / Ctrl / ⌘ / Alt + Enter 换行；
 *   放大后几种 Enter 都换行，只有发送钮发；触屏手机上回车换行、发送钮发。换行都是另起一段：列表里续下一项，Tab / Shift+Tab 缩进列表项。
 * - 边写边渲染（RichText）：写 Markdown 直接变样子，发出去的仍是 Markdown 文字；「</>」切到源码（纯文字框），选择记在本机。
 * - 随内容长高（上限按对话区算），再高出滚动条；「放大」切成大编辑区，再点或 Esc 收回。
 * - 写的字和附件按对话存（换对话、刷新都在，发出去才清）；附件小卡点开看大图，文件在新标签页打开。
 * - 加号选文件（多选），也能粘贴图片、把文件拖进来；附件全部传完才能发。
 * 有 value/onValue 时由外面管着写的字（有题在等时问题面板也要读它）。有 onSubmit 时发送交给它（有题在等时就是提交回答）：
 * 它返回 true 才清空输入框；canSubmit 管发送钮能不能点。config 是输入框下沿的配置栏（话题页的换配置），没有就显示 extra。
 */
export const Composer: React.FC<{
  topicKey: string;
  maxSeq: number;
  placeholder: string;
  hint?: React.ReactNode;
  onStop?: () => void;
  /** 停止已经发出、话题还没停下：停止钮禁用，写“正在停…”或“等 Covey 确认” */
  stopping?: boolean;
  stopLabel?: string;
  stopTitle?: string;
  /** 未处于停止中时的停止钮悬停说明（区分管家、负责人与普通话题） */
  stopIdleTitle?: string;
  extra?: React.ReactNode;
  config?: React.ReactNode;
  value?: string;
  onValue?: (v: string) => void;
  onSubmit?: (text: string) => boolean;
  canSubmit?: boolean;
  /** 有题在等时：按输入框里的字算能不能交（不给就看 canSubmit）。字在输入框自己这里，外面不用跟着每个按键重画 */
  canSubmitFor?: (text: string) => boolean;
  /** 有题在等时：按输入框里的字算占位字和提示（不给就用 placeholder、hint） */
  wordsFor?: (text: string) => { placeholder: string; hint: string };
  sendLabel?: string;
  inputRef?: React.Ref<ComposerHandle>;
  /** 大厅给：输入框上沿多一行“交给管家 / 开新话题”，切到开新话题时发出走 launch */
  launch?: LaunchBox | null;
  /** 新话题页：发出去总是开新话题；上沿的“交给管家 / 开新话题”和配置面板不画（页面自己画） */
  launchOnly?: boolean;
  /** 大厅给（T624）：输入框上沿的 @、引用条和 @ 候选；发出交给 route.send（它决定交给谁），返回 true 才清空 */
  route?: ComposerRoute | null;
  /** v72：允许 ⌘/Ctrl+Enter 发送（普通话题、专项负责人且后端 >= v72；空闲时照常发，运行中时排到下一轮） */
  queueSend?: boolean;
  /** v72：当前处于运行中或已有排队消息，⌘/Ctrl+Enter 发出时携带 delivery='queue'（空闲时不带，避免闪进队列条） */
  queueDelivery?: boolean;
  /** v72：当前有运行中的轮次且支持补充，在发送钮旁展示可点的「排队」入口 */
  queueAction?: boolean;
  /** 运行中不支持插话的 Harness（如 Antigravity）：普通回车/发送也会由 Covey 排到下一轮 */
  autoQueue?: boolean;
  /** 本次直接发送是否作为补充送往当前运行轮（管家大厅与协作路由为 false） */
  steerOnSend?: boolean;
  /** 当前话题正在运行的任务号：发送补充时带上，任务已结束则由后端拦截不误并入下一轮 */
  targetJobId?: string;
  /** 手机底座次行短模型签兜底（如管家页无单聊换配置时直达设置模型页） */
  mobileModelLabel?: string;
  mobileModelTo?: string;
  /** 停并重改：停掉当前运行轮次并将刚发的文字与图片无损回填至输入框 */
  onStopAndRecall?: () => void;
  /** 当前运行轮是否有可回填的用户输入 */
  canStopAndRecall?: boolean;
  /** 空输入框按方向键 ↑ 回拉最新失败、排队或刚停消息 */
  onUpArrowRecall?: () => boolean;
  /** 刚按下一次 Esc 等待第二次确认停并重改 */
  escArmed?: boolean;
  /** 桌面端右侧并排写作栏是否展开 */
  sideWriting?: boolean;
  /** 桌面端底栏是否展示「右侧写作」切换入口（四大对话页启用） */
  sideWritingVisible?: boolean;
  /** 当前环境无法切到右侧写作时的说明文案（悬停与点击提示，不关闭已有 CUA/分屏） */
  sideWritingBlockedReason?: string;
  /** 点击切换右侧写作 / 收到底部 */
  onToggleSideWriting?: () => void;
  /** 显式收回底部输入框（点击放大或顶栏「收到底部」时调用） */
  onCloseSideWriting?: () => void;
  /** v106：外部直答话题「同时发回原会话」开关控制（普通话题不传） */
  outsideReply?: {
    target: OutsideTargetMeta;
    enabled: boolean;
    /** 话题在等回答且底栏直接代答时隐藏开关并锁定为沿用提问轮去向 */
    lockedForAnswer?: boolean;
    /** 排队或先聊别的等语境前缀，开启外发时保留不整句覆盖 */
    contextPrefix?: string;
    onToggle: (next: boolean) => void;
    onReset: () => void;
  } | null;
}> = ({ topicKey, maxSeq, placeholder: givenPlaceholder, hint: givenHint, onStop, stopping = false, stopLabel, stopTitle, stopIdleTitle, extra, config, value, onValue, onSubmit, canSubmit: givenCan, canSubmitFor, wordsFor, sendLabel: baseLabel = '发送', inputRef, launch, route, launchOnly = false, queueSend = false, queueDelivery = false, queueAction = false, autoQueue = false, steerOnSend = false, targetJobId, mobileModelLabel, mobileModelTo, onStopAndRecall, canStopAndRecall = false, onUpArrowRecall, escArmed = false, sideWriting = false, sideWritingVisible = false, sideWritingBlockedReason = '', onToggleSideWriting, onCloseSideWriting, outsideReply = null }) => {
  // 草稿在 lib/composerStore.ts，按话题订阅：打字只有输入框自己（和读它的问题面板）重画
  const draft: string = useDraft(topicKey);
  const text: string = value ?? draft;
  const textNow: string = text;
  const words = wordsFor ? wordsFor(text) : null;
  const basePlaceholder: string = words ? words.placeholder : givenPlaceholder;
  const hint: React.ReactNode = words ? words.hint : givenHint;
  const canSubmit: boolean | undefined = canSubmitFor ? canSubmitFor(text) : givenCan;
  const desktop: boolean = useIsDesktop();
  const desktopRef = useRef<boolean>(desktop);
  desktopRef.current = desktop;
  const paneFocused: boolean = usePaneFocused();
  const say = useSay(topicKey);
  const att = useAttachments(topicKey);
  const [big, setBig] = useState<boolean>(false);
  const [plusOpen, setPlusOpen] = useState<boolean>(false);
  const [mobileNoticeSlot, setMobileNoticeSlot] = useState<HTMLDivElement | null>(null);
  const [mobileLongDraft, setMobileLongDraft] = useState<boolean>(false);
  const [cfgMeta, setCfgMeta] = useState<{ hasBtn: boolean; label: string; sub: string; busy: boolean; roWhy: string }>({
    hasBtn: false,
    label: '',
    sub: '',
    busy: false,
    roWhy: '',
  });
  const cfgHostRef = useRef<HTMLDivElement | null>(null);
  /** Enter 发送还是换行：底部收着时发送，右侧并排写作、放大后、触屏手机上换行 */
  const sideMode: boolean = Boolean(desktop && sideWriting);
  const sendOnEnter: boolean = !big && !sideMode && !touchFirst();
  /** 右侧并排写作态：⌘/Ctrl+Enter 发送 */
  const modSend: boolean = sideMode && !big && !touchFirst();
  /** 看 Markdown 源码（纯文字框）；默认边写边渲染。记在本机 */
  const [source, setSourceState] = useState<boolean>(() => pref('composer_source', '0') === '1');
  const setSource = (v: boolean): void => {
    setPref('composer_source', v ? '1' : '0');
    setSourceState(v);
  };
  // 富文本还是轻量（T1081）：电脑要富文本，先轻量、空闲时换（upgraded）；手机默认轻量，“Aa”换成富文本（记在本机）
  const [richPref, setRichPrefState] = useState<string>(() => pref(RICH_PREF, ''));
  const wantRich: boolean = richPref === '1' || (richPref === '' && desktop);
  const [upgraded, setUpgraded] = useState<boolean>(false);
  // 编辑器的代码没取到（发了新版、旧分块 404，断网）：这一页退回文本框，不让整页报错
  const [richBroken, setRichBroken] = useState<boolean>(false);
  const mode: ComposerMode = source ? 'source' : wantRich && upgraded && !richBroken ? 'rich' : 'lite';
  const plain: boolean = mode !== 'rich';
  // 编辑器挂好、换过来了没有（T1253）：按需加载的这段时间，文本框一直留在原处（同一个元素，点进去的焦点和打的字都不丢），挂好才换
  const [richLive, setRichLive] = useState<boolean>(false);
  const liveRich: boolean = !plain && richLive;
  // 文本框照哪种规矩显示字：编辑器还没挂好时它顶的是轻量的位置
  const boxMode: ComposerMode = mode === 'rich' ? 'lite' : mode;
  const setRichPref = (on: boolean): void => {
    setPref(RICH_PREF, on ? '1' : '0');
    setRichPrefState(on ? '1' : '0');
    if (on) setUpgraded(true);
  };
  const localRef = useRef<HTMLTextAreaElement | null>(null);
  const rich = useRef<EditHandle | null>(null);
  /** 对话区（.conv）变高变矮时重算输入框的上限 */
  const [room, setRoom] = useState<number>(0);
  /** 改写后要放回的光标（列表续行、缩进、光标处插引用） */
  const caret = useRef<{ start: number; end: number } | null>(null);
  /** 记住原生文本框失焦前的最近光标/选区，左侧划词点「引用」时插回原位 */
  const lastCaretRef = useRef<{ start: number; end: number } | null>(null);
  const rememberAreaCaret = (el: HTMLTextAreaElement | null): void => {
    if (!el) return;
    lastCaretRef.current = {
      start: el.selectionStart ?? el.value.length,
      end: el.selectionEnd ?? el.value.length,
    };
  };
  const composingRef = useRef<boolean>(false);
  const lastTriggerRef = useRef<Trigger | null>(null);
  const syncRafRef = useRef<number>(0);
  const blurTimerRef = useRef<number>(0);
  const cancelPendingSync = (): void => {
    if (syncRafRef.current) {
      window.cancelAnimationFrame(syncRafRef.current);
      syncRafRef.current = 0;
    }
    if (blurTimerRef.current) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = 0;
    }
  };
  useEffect(() => cancelPendingSync, []);
  const emitTrigger = (next: Trigger | null): void => {
    lastTriggerRef.current = next;
    route?.onTrigger?.(next);
  };
  const syncAreaTrigger = (el: HTMLTextAreaElement | null, composing: boolean): void => {
    if (!el || !route?.onTrigger) return;
    if (el.selectionStart !== null && el.selectionEnd !== null && el.selectionStart !== el.selectionEnd) {
      emitTrigger(null);
      return;
    }
    const val: string = el.value;
    const pos: number = el.selectionStart ?? val.length;
    emitTrigger(resolveMentionTrigger(val, pos, composing, lastTriggerRef.current));
  };
  // 电脑（T1081 二期）：编辑器不再空闲时自动挂上（冷启刚点进话题、只看不写也要建一个 ProseMirror）；
  // 首份线上快照落地 5 秒后空闲时只把代码取好，第一次点进、聚焦输入框时才换成编辑器，光标接到末尾
  useEffect(() => {
    if (!wantRich || upgraded || source) return undefined;
    let cancel: (() => void) | null = null;
    const t: number = window.setTimeout(() => {
      cancel = whenIdle(preloadRich, 3000);
    }, snapshotFetched() ? RICH_PRELOAD_MS : RICH_PRELOAD_MS + 3000);
    return () => {
      window.clearTimeout(t);
      cancel?.();
    };
  }, [wantRich, upgraded, source]);
  /** 换成编辑器以后把焦点交给它（第一次点进输入框时） */
  const focusRich = useRef<boolean>(false);
  const upgradeNow = (): void => {
    if (!wantRich || upgraded || source) return;
    setUpgraded(true);
  };
  const focus = (): void => {
    if (liveRich) rich.current?.focus();
    else localRef.current?.focus();
  };
  // 文本框里显示的字：源码模式是草稿原样（记号也照写），轻量模式把记号写成“@名字”（liteText），改了再换回记号（fromLite）
  const shownText: string = boxMode === 'lite' ? liteText(text) : text;
  const fromShown = (v: string, extra: { key: string; label: string }[] = []): string =>
    (boxMode === 'lite' ? fromLite(v, [...mentionsIn(text), ...extra]) : v);
  // 插字：边写边渲染时交给编辑器（走它的 onUpdate），文本框直接改值、光标放到最后
  const insert = (s: string): void => {
    if (liveRich) {
      rich.current?.insert(s);
      return;
    }
    const base: string = localRef.current ? localRef.current.value : shownText;
    const v: string = base + s;
    composingRef.current = false;
    change(fromShown(v));
    emitTrigger(resolveMentionTrigger(v, v.length, false, null));
    caret.current = { start: v.length, end: v.length };
    localRef.current?.focus();
    // 抽屉关闭后下一帧补验焦点与光标，防止移动端收起面板时把候选冲掉
    if (syncRafRef.current) window.cancelAnimationFrame(syncRafRef.current);
    syncRafRef.current = window.requestAnimationFrame(() => {
      syncRafRef.current = 0;
      const el: HTMLTextAreaElement | null = localRef.current;
      if (!el) return;
      if (document.activeElement !== el) el.focus();
      const end: number = el.value.length;
      el.setSelectionRange(end, end);
      syncAreaTrigger(el, false);
    });
  };
  // 在最近光标位置插入（纯文本引用退路）：先把选区收成单点（取末尾），只插入绝不覆盖用户选中草稿
  const insertAtCursor = (s: string): void => {
    if (!s) return;
    if (liveRich) {
      rich.current?.insertAtCursor(s);
      return;
    }
    const base: string = localRef.current ? localRef.current.value : shownText;
    const saved = lastCaretRef.current;
    const pos: number = saved ? Math.max(saved.start, saved.end) : base.length;
    const edited = insertMarkdownAtCursor(base, pos, pos, s);
    composingRef.current = false;
    change(fromShown(edited.value));
    emitTrigger(resolveMentionTrigger(edited.value, edited.end, false, null));
    caret.current = { start: edited.start, end: edited.end };
    lastCaretRef.current = { start: edited.start, end: edited.end };
    localRef.current?.focus();
    if (syncRafRef.current) window.cancelAnimationFrame(syncRafRef.current);
    syncRafRef.current = window.requestAnimationFrame(() => {
      syncRafRef.current = 0;
      const el: HTMLTextAreaElement | null = localRef.current;
      if (!el) return;
      if (document.activeElement !== el) el.focus();
      const pos: number = Math.min(edited.end, el.value.length);
      el.setSelectionRange(pos, pos);
      rememberAreaCaret(el);
      syncAreaTrigger(el, false);
    });
  };
  // 文本框：把“@查询词”（或光标处）换成胶囊（源码模式写记号，轻量模式写“@名字”，草稿里存记号）
  const mention = (attrs: MentionAttrs, range?: Trigger): void => {
    if (liveRich) {
      rich.current?.mention(attrs, range);
      return;
    }
    cancelPendingSync();
    const base: string = localRef.current ? localRef.current.value : shownText;
    const at: number = localRef.current?.selectionStart ?? base.length;
    const from: number = Math.max(0, Math.min(range?.from ?? at, base.length));
    const to: number = Math.max(from, Math.min(range?.to ?? at, base.length));
    const put: string = boxMode === 'lite' ? `@${attrs.label} ` : `${mentionToken(attrs.key, attrs.label)} `;
    const v: string = base.slice(0, from) + put + base.slice(to);
    composingRef.current = false;
    change(fromShown(v, [{ key: attrs.key, label: attrs.label }]));
    emitTrigger(null);
    caret.current = { start: from + put.length, end: from + put.length };
    localRef.current?.focus();
  };
  const change = (v: string): void => {
    setDraft(topicKey, v);
    if (onValue) onValue(v);
  };
  // 命令式清空与外部填入：直接通知编辑器（同步清空并取消节流定时器），不再靠 value 字符串 diff 回弹
  const clearInput = (): void => {
    cancelPendingSync();
    composingRef.current = false;
    lastCaretRef.current = null;
    rich.current?.clear();
    change('');
    emitTrigger(null);
  };
  const setInputValue = (v: string): void => {
    cancelPendingSync();
    composingRef.current = false;
    rich.current?.setValue(v);
    change(v);
    emitTrigger(null);
    if (!liveRich) {
      const nextShown: string = boxMode === 'lite' ? liteText(v) : v;
      caret.current = { start: nextShown.length, end: nextShown.length };
      lastCaretRef.current = { start: nextShown.length, end: nextShown.length };
    }
  };
  useImperativeHandle(inputRef, () => ({ focus, clear: clearInput, setValue: setInputValue, insert, insertAtCursor, mention }));
  const box: LaunchBox | null = launch && !onSubmit ? launch : null;
  const fresh: boolean = !!box && (launchOnly || box.mode === 'new');
  const showOutsideReply: boolean = Boolean(outsideReply && !fresh && !onSubmit);
  const extLockedForAnswer: boolean = Boolean(showOutsideReply && outsideReply?.lockedForAnswer);
  const extReplyOn: boolean = Boolean(showOutsideReply && !extLockedForAnswer && outsideReply?.enabled);
  const extCopy = extReplyOn && outsideReply ? outsideReplyCopy(outsideReply.target) : null;
  const rawPlaceholder: string = fresh ? (launchOnly && basePlaceholder ? basePlaceholder : '写下要开的新话题：要做什么') : basePlaceholder;
  const placeholder: string = showOutsideReply && outsideReply
    ? outsideReplyPlaceholder(outsideReply.target, extReplyOn, {
        running: Boolean(onStop),
        desktop,
        fallback: rawPlaceholder,
        lockedForAnswer: extLockedForAnswer,
        contextPrefix: outsideReply.contextPrefix,
      })
    : rawPlaceholder;
  const sendLabel: string = fresh ? '开始任务' : baseLabel;
  const noFiles = '';
  const { drag, pick, addFiles, onPaste: onFilePaste, dropProps, chips, fileInput } = useComposerFiles({ att, noFiles });
  // 纯文本/手机模式粘贴富链接（text/html <a href>）时自动转成 [文字](链接)，不影响文件粘贴与桌面富文本模式
  const onAreaPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    if ((e.clipboardData?.files?.length ?? 0) > 0) {
      onFilePaste(e);
      return;
    }
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plainClip: string = e.clipboardData?.getData('text/plain') ?? '';
    const md: string | null = htmlLinksToMarkdown(html, plainClip);
    if (md === null) return;
    e.preventDefault();
    const el: HTMLTextAreaElement = e.currentTarget;
    const start: number = el.selectionStart ?? el.value.length;
    const end: number = el.selectionEnd ?? start;
    const edited = applyTextPaste(el.value, start, end, md);
    change(fromShown(edited.value));
    caret.current = { start: edited.start, end: edited.end };
    if (route?.onTrigger) emitTrigger(resolveMentionTrigger(edited.value, edited.end, false, lastTriggerRef.current));
  };

  // 随内容长高：编辑器（contenteditable）本来就随内容长高，文本框用 CSS field-sizing（不支持的浏览器按帧量一次文本框自己）；
  // 这里只在对话区变高变矮、放大收回、换模式、附件增减时算一次上限（max-height），不再每个按键先放开高度、量 scrollHeight、
  // 再读几次位置（T1081：每键一次整页强制布局）。放大时取能放下的最大高度。
  // 上限按对话区（.conv）实际的高算，不按窗口：飞书里嵌着的页面窗口比看得见的区域高，按窗口算会把底下的按钮栏顶出去（T616 17:30）。
  const [richReady, setRichReady] = useState<number>(0);
  useLayoutEffect(() => {
    const el: HTMLElement | null = liveRich ? (rich.current?.box() ?? null) : localRef.current;
    if (!el) return;
    // 右侧通高写作栏：取消底部模式的 maxHeight/height 限制，由 flex 占满整个侧栏高度
    if (sideMode && !big) {
      el.style.maxHeight = '';
      el.style.height = '';
      el.style.overflowY = 'auto';
      return;
    }
    const shell: HTMLElement | null = el.closest('.composer, .mcomp');
    const conv: HTMLElement | null = el.closest('.conv');
    const vh: number = window.innerHeight || 800;
    const visualHeight: number | undefined = window.visualViewport?.height;
    // 输入框里除了编辑区以外的部分（附件卡、按钮栏、提示行）
    const chrome: number = (shell ? shell.offsetHeight - el.offsetHeight : 60) + (desktop ? 34 : 16);
    // 不在对话区里（新话题页）：从编辑区顶上到窗口底，留出下面的按钮栏和提示行
    const below: number = shell ? shell.getBoundingClientRect().bottom - el.getBoundingClientRect().bottom + 34 : 60;
    const kbOpen: boolean = !!el.closest('.cv.kb-open');
    const rawMax: number = composerMaxHeight({
      desktop,
      big,
      innerHeight: vh,
      visualHeight,
      convHeight: conv?.clientHeight,
      chromeHeight: chrome,
      belowHeight: below,
      elTop: el.getBoundingClientRect().top,
      inConv: !!conv,
      kbOpen,
    });
    const max: number = !desktop && !big ? Math.min(kbOpen ? 92 : 112, rawMax) : rawMax;
    if (big) {
      el.style.maxHeight = '';
      el.style.height = desktop ? `${max}px` : '';
      el.style.overflowY = 'auto';
      return;
    }
    el.style.maxHeight = `${max}px`;
    el.style.overflowY = 'auto';
    if (liveRich || fieldSizing) el.style.height = '';
    else fitArea();
  }, [big, sideMode, desktop, mode, liveRich, room, att.items.length, richReady]);
  // 不支持 field-sizing 的浏览器：文本框按帧量一次自己的高（只量这一个框，不再连带读整页的位置）
  const fitArea = useMemo(() => perFrame(() => {
    const ta: HTMLTextAreaElement | null = localRef.current;
    if (!ta || fieldSizing || ta.classList.contains('big') || ta.classList.contains('is-side')) return;
    ta.style.height = 'auto';
    const nextH: number = ta.scrollHeight;
    ta.style.height = `${nextH}px`;
    const maxH: number = Number.parseFloat(ta.style.maxHeight);
    if (!Number.isFinite(maxH) || nextH <= maxH) ta.scrollTop = 0;
    if (!desktopRef.current) {
      const val: string = ta.value;
      const tall: boolean = Boolean(val) && (val.split('\n').length > 3 || nextH > 80);
      setMobileLongDraft((cur: boolean) => (cur === tall ? cur : tall));
    }
  }), []);
  useEffect(() => () => fitArea.cancel(), [fitArea]);
  useEffect(() => {
    if (!liveRich && !fieldSizing) fitArea();
  }, [shownText, liveRich, fitArea]);
  useEffect(() => {
    if (desktop || big) {
      setMobileLongDraft(false);
      return;
    }
    const lineCount: number = shownText ? shownText.split('\n').length : 0;
    const el: HTMLElement | null = liveRich ? (rich.current?.box() ?? null) : localRef.current;
    const tall: boolean = Boolean(shownText) && (lineCount > 3 || Boolean(el && el.scrollHeight > 80));
    setMobileLongDraft((cur: boolean) => (cur === tall ? cur : tall));
  }, [desktop, big, shownText, liveRich, room]);
  useEffect(() => {
    if (desktop || !config) {
      setCfgMeta((cur) => (cur.hasBtn || cur.label || cur.sub || cur.busy || cur.roWhy
        ? { hasBtn: false, label: '', sub: '', busy: false, roWhy: '' }
        : cur));
      return undefined;
    }
    const host: HTMLDivElement | null = cfgHostRef.current;
    if (!host) return undefined;
    const syncCfgMeta = (): void => {
      const cfgBtn = host.querySelector<HTMLButtonElement>('[data-testid="config-bar"]');
      const cfgRo = host.querySelector<HTMLElement>('.cfg-ro');
      const next = {
        hasBtn: Boolean(cfgBtn),
        label: (cfgBtn?.querySelector('.cfg-short, .cfg-tx')?.textContent || cfgRo?.textContent || '').trim(),
        sub: (cfgBtn?.getAttribute('data-cfg-sub') || '').trim(),
        busy: Boolean(cfgBtn?.classList.contains('is-busy')),
        roWhy: (cfgRo?.getAttribute('data-ro-why') || cfgRo?.getAttribute('title') || '').trim(),
      };
      setCfgMeta((cur) => (
        cur.hasBtn === next.hasBtn
        && cur.label === next.label
        && cur.sub === next.sub
        && cur.busy === next.busy
        && cur.roWhy === next.roWhy
          ? cur
          : next
      ));
    };
    syncCfgMeta();
    if (typeof MutationObserver === 'undefined') return undefined;
    const mo = new MutationObserver(syncCfgMeta);
    mo.observe(host, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['class', 'data-cfg-sub', 'data-ro-why', 'title'] });
    return () => mo.disconnect();
  }, [desktop, config, plusOpen, onStop, stopping]);
  useEffect(() => {
    const conv: Element | null | undefined = (liveRich ? rich.current?.box() : localRef.current)?.closest('.conv');
    let raf = 0;
    const bump = (): void => {
      const h: number = conv ? conv.clientHeight : Math.round(window.visualViewport?.height ?? window.innerHeight ?? 0);
      setRoom((cur: number) => (cur === h ? cur : h));
    };
    // 用 requestAnimationFrame 节流回写，避免 WebKit 下 ResizeObserver 同帧触发循环告警
    const scheduleBump = (): void => {
      if (raf) return;
      raf = window.requestAnimationFrame(() => {
        raf = 0;
        bump();
      });
    };
    const ro: ResizeObserver | null = conv && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scheduleBump) : null;
    if (conv && ro) ro.observe(conv);
    const vv: VisualViewport | null | undefined = typeof window !== 'undefined' ? window.visualViewport : undefined;
    vv?.addEventListener('resize', scheduleBump);
    window.addEventListener('resize', scheduleBump);
    window.addEventListener('cv-kb', scheduleBump);
    return () => {
      ro?.disconnect();
      vv?.removeEventListener('resize', scheduleBump);
      window.removeEventListener('resize', scheduleBump);
      window.removeEventListener('cv-kb', scheduleBump);
      if (raf) window.cancelAnimationFrame(raf);
    };
  }, [liveRich, richReady]);
  // 编辑器挂上了（按需加载完）：重算一次上限、接上对话区的高
  const richRef = useCallback((h: EditHandle | null): void => {
    rich.current = h;
    if (h) setRichReady((n: number) => n + 1);
  }, []);
  // 编辑器挂好了：文本框正有焦点（点进来、打着字）就把焦点接过去，光标在末尾；换成源码再换回来时也接
  const richShown = useCallback((): void => {
    if (typeof document !== 'undefined' && document.activeElement === localRef.current) focusRich.current = true;
    setRichLive(true);
  }, []);
  useEffect(() => {
    if (plain) setRichLive(false);
  }, [plain]);
  useLayoutEffect(() => {
    if (!liveRich || !focusRich.current) return;
    focusRich.current = false;
    rich.current?.focus();
  }, [liveRich]);
  useLayoutEffect(() => {
    const el: HTMLTextAreaElement | null = localRef.current;
    const c = caret.current;
    if (el && c) {
      el.setSelectionRange(c.start, c.end);
      caret.current = null;
    }
  }, [text]);
  // 换话题、进入右侧写作或发出去以后退出放大（发完后不关右侧写作，方便对照长答案继续回复）
  useEffect(() => setBig(false), [topicKey]);
  useEffect(() => {
    if (sideMode) setBig(false);
  }, [sideMode]);
  const toggleBig = (): void => {
    if (!big && sideMode) onCloseSideWriting?.();
    setBig(!big);
    window.requestAnimationFrame(focus);
  };
  const handleToggleSide = (): void => {
    if (!sideMode && sideWritingBlockedReason) {
      toast.message(sideWritingBlockedReason);
      return;
    }
    if (big) setBig(false);
    onToggleSideWriting?.();
    window.requestAnimationFrame(focus);
  };

  const done = (): void => {
    clearInput();
    att.clear();
    setBig(false);
    if (extReplyOn) outsideReply?.onReset();
  };
  const submit = (requested?: SayDelivery): void => {
    const delivery: SayDelivery | undefined = resolveSayDelivery({
      requested,
      autoQueue,
      stopping,
      queueSend,
      queueDelivery,
      fresh,
      hasCustomSubmit: !!onSubmit,
    });
    // 编辑器里的字是空闲时才转成 Markdown 的（RichText flush）：发之前先要一份最新的
    const flushed: string | undefined = liveRich ? rich.current?.flush?.() : undefined;
    const text: string = flushed ?? textNow;
    if (box && fresh) {
      if (!att.ready) {
        toast.message(att.items.some((a: Attachment) => a.phase === 'failed') ? '有附件没传上，重传或删掉再发' : '附件还在传，传完再发');
        return;
      }
      // v25：附件随第一轮一起交给新话题
      box.send(plainMentions(text), () => {
        clearInput();
        att.clear();
        setBig(false);
      }, att.files);
      return;
    }
    if (onSubmit) {
      if (onSubmit(text)) {
        clearInput();
        setBig(false);
      }
      return;
    }
    if (!att.ready) {
      toast.message(att.items.some((a: Attachment) => a.phase === 'failed') ? '有附件没传上，重传或删掉再发' : '附件还在传，传完再发');
      return;
    }
    if (!text.trim() && !att.files.length && !att.reuseImages.length) return;
    if (route) {
      if (route.blocked) {
        toast.message(route.blocked);
        return;
      }
      if (route.send(text, att.files, delivery, att.reuseImages)) done();
      return;
    }
    say(text, maxSeq, att.files, delivery, stopping ? '' : targetJobId, att.reuseImages, extReplyOn);
    done();
  };
  const modQueue: boolean = queueSend && queueDelivery && !fresh && !onSubmit;
  const hasDraft: boolean = !!text.trim() || att.items.length > 0;
  const sendable: boolean = onSubmit
    ? !!canSubmit
    : fresh
      ? !!text.trim() && box?.phase !== 'sending' && att.ready
      : hasDraft && att.ready && !route?.blocked;
  const onKeyDown = useComposerKeys({ big, setBig, route, sendOnEnter, modQueue, modSend, submit, caret, change, fromShown, onUpArrowRecall });
  const richOnKey = (e: KeyboardEvent): boolean => {
    if (route?.keys && route.keys(e)) return true;
    if (
      e.key === 'ArrowUp'
      && paneFocused
      && !big
      && !e.shiftKey
      && !e.ctrlKey
      && !e.metaKey
      && !e.altKey
      && !textNow.trim()
      && onUpArrowRecall?.()
    ) {
      e.preventDefault();
      return true;
    }
    return false;
  };
  // 原生文本框（轻量、源码，也是编辑器还没加载到时先顶上的那个）
  const textArea = (
    <textarea
      ref={localRef}
      value={shownText}
      rows={1}
      placeholder={placeholder}
      aria-label={placeholder}
      className={`${big ? 'big ' : ''}${sideMode ? 'is-side ' : ''}cp-lite`}
      data-mode={boxMode}
      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
        const el: HTMLTextAreaElement = e.currentTarget;
        rememberAreaCaret(el);
        change(fromShown(el.value));
        const isComp: boolean = composingRef.current || Boolean((e.nativeEvent as InputEvent).isComposing);
        syncAreaTrigger(el, isComp);
      }}
      onCompositionStart={() => {
        composingRef.current = true;
      }}
      onCompositionUpdate={(e: React.CompositionEvent<HTMLTextAreaElement>) => {
        composingRef.current = true;
        syncAreaTrigger(e.currentTarget, true);
      }}
      onCompositionEnd={(e: React.CompositionEvent<HTMLTextAreaElement>) => {
        composingRef.current = false;
        const el: HTMLTextAreaElement = e.currentTarget;
        change(fromShown(el.value));
        syncAreaTrigger(el, false);
        if (syncRafRef.current) window.cancelAnimationFrame(syncRafRef.current);
        syncRafRef.current = window.requestAnimationFrame(() => {
          syncRafRef.current = 0;
          const cur: HTMLTextAreaElement | null = localRef.current;
          if (!cur || composingRef.current || document.activeElement !== cur) return;
          syncAreaTrigger(cur, false);
        });
      }}
      onSelect={route?.onTrigger ? (e: React.SyntheticEvent<HTMLTextAreaElement>) => {
        if (document.activeElement !== e.currentTarget) return;
        syncAreaTrigger(e.currentTarget, composingRef.current);
      } : undefined}
      onClick={(e: React.MouseEvent<HTMLTextAreaElement>) => {
        rememberAreaCaret(e.currentTarget);
      }}
      onKeyUp={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        rememberAreaCaret(e.currentTarget);
      }}
      onMouseUp={(e: React.MouseEvent<HTMLTextAreaElement>) => {
        rememberAreaCaret(e.currentTarget);
      }}
      onBlur={(e: React.FocusEvent<HTMLTextAreaElement>) => {
        if (!lastCaretRef.current) rememberAreaCaret(e.currentTarget);
        if (!route?.onTrigger) return;
        const next: EventTarget | null = e.relatedTarget;
        if (next instanceof Element && next.closest('[data-testid="mention-list"]')) return;
        if (isMentionListInteracting()) return;
        if (blurTimerRef.current) window.clearTimeout(blurTimerRef.current);
        blurTimerRef.current = window.setTimeout(() => {
          blurTimerRef.current = 0;
          if (document.activeElement === localRef.current || isMentionListInteracting()) return;
          emitTrigger(null);
        }, 120);
      }}
      onKeyDown={onKeyDown}
      onPaste={onAreaPaste}
      onFocus={boxMode === 'lite' && wantRich ? upgradeNow : undefined}
      onPointerDown={boxMode === 'lite' && wantRich ? upgradeNow : undefined}
    />
  );
  // 两格的位置始终不变：第一格文本框（编辑器挂好前一直是同一个元素），第二格编辑器（挂好前藏着）
  const area = (
    <>
      {liveRich ? null : textArea}
      {!plain ? (
        <ErrorBoundary fallback={null} onError={() => { setRichBroken(true); setRichLive(false); }}>
          <Suspense fallback={null}>
            <RichLazy
              ref={richRef}
              value={text}
              onChange={change}
              placeholder={placeholder}
              onSubmit={submit}
              sendOnEnter={sendOnEnter}
              modQueue={modQueue}
              modSend={modSend}
              onKey={richOnKey}
              onTrigger={route?.onTrigger}
              onFiles={addFiles}
              className={big ? 'big' : sideMode ? 'is-side' : undefined}
              hidden={!richLive}
              onShown={richShown}
            />
          </Suspense>
        </ErrorBoundary>
      ) : null}
    </>
  );
  const plus = (
    <button
      type="button"
      className="cp-ic"
      onClick={() => pick.current?.click()}
      disabled={!!noFiles}
      aria-label="添加图片或文件"
      title={noFiles || '添加图片或文件（支持粘贴或拖入）'}
    >
      <Plus />
    </button>
  );
  const sideBlocked: boolean = !sideMode && Boolean(sideWritingBlockedReason);
  const tools = (
    <>
      <button type="button" className={`cp-ic${source ? ' on' : ''}`} onClick={() => { if (!source && liveRich) rich.current?.flush?.(); setSource(!source); if (source) { setUpgraded(true); focusRich.current = true; } window.requestAnimationFrame(() => (source ? rich.current?.focus() : localRef.current?.focus())); }} aria-pressed={source} aria-label="Markdown 源码" title={source ? '切换到富文本预览' : '查看 Markdown 源码'}>
        <Code2 />
      </button>
      {!sideMode ? (
        <button type="button" className={`cp-ic${big ? ' on' : ''}`} onClick={toggleBig} aria-pressed={big} aria-label={big ? '收回' : '放大'} title={big ? '收回（Esc）' : '放大编辑'}>
          {big ? <Minimize2 /> : <Maximize2 />}
        </button>
      ) : null}
      {sideWritingVisible && !sideMode ? (
        <button
          type="button"
          className={`cp-ic cp-side-toggle${sideBlocked ? ' is-blocked' : ''}`}
          onClick={handleToggleSide}
          aria-pressed={false}
          aria-disabled={sideBlocked || undefined}
          data-blocked={sideBlocked ? '1' : '0'}
          data-testid="composer-side-toggle"
          aria-label="右侧写作"
          title={sideWritingBlockedReason || '在右侧并排写作'}
        >
          <PanelRight />
        </button>
      ) : null}
    </>
  );
  const sendMode = resolveComposerSendMode({
    hasStop: Boolean(onStop),
    stopping,
    hasDraft,
    hasCustomSubmit: Boolean(onSubmit),
    canSubmit: Boolean(canSubmit),
    fresh,
    queueSend,
    queueAction,
    autoQueue,
    steerOnSend,
    canStopAndRecall,
    hasStopAndRecall: Boolean(onStopAndRecall),
  });
  const stopAria: string = stopping ? (stopLabel || '正在停') : '停止';
  const stopHover: string = stopping ? (stopTitle || stopLabel || STOPPING_WORD) : (stopIdleTitle || '停止当前任务');
  const queueReason: string = stopping && queueSend ? '排到下一轮执行（当前轮正在停止）' : '排到下一轮执行';
  if (!desktop) {
    const allowMention: boolean = Boolean(route?.onTrigger);
    const showMobileSend: boolean = sendMode.showSend;
    const showMobileQueueBtn: boolean = sendMode.showQueueBtn;
    const showMobileStopRecall: boolean = sendMode.showStopRecall;
    // 运行态输入草稿（或将出现排队+发送双动作钮）时，把停止提至输入栏上方轻量状态条，确保底栏右侧最多 2 个 44px 按钮且间距 >= 8px
    const liftMobileStop: boolean = Boolean(onStop && (hasDraft || showMobileQueueBtn));
    const showRowStop: boolean = Boolean(onStop && !liftMobileStop);
    const mobileRightCount: number = Number(showMobileStopRecall) + Number(showRowStop) + Number(showMobileQueueBtn) + Number(showMobileSend);
    const has2RightActs: boolean = mobileRightCount >= 2;
    const showMobileExpand: boolean = !big && mobileLongDraft;
    const runStripText: string = stopping
      ? '正在请求停止当前轮，稍候片刻'
      : showMobileQueueBtn
        ? showOutsideReply
          ? '正在生成，可发送（去向不同将排在后面单独跑）或排队'
          : '正在生成，可补充或排队'
        : sendMode.sendActionKind === 'queue'
          ? '正在生成，发送将排到下一轮'
          : sendMode.sendActionKind === 'steer'
            ? showOutsideReply
              ? '正在生成，去向不同时将排在后面单独跑'
              : '正在生成，发送将补充到当前轮'
            : '正在生成，可随时停止当前轮';
    const mobileSteerTitle: string = showOutsideReply
      ? (extCopy ? `${extCopy.sendTitle}（去向不同将排在后面单独跑）` : '发送（去向不同将排在后面单独跑）')
      : '补充到当前轮';
    const mobileSendTitle: string = route?.blocked
      || (sendMode.sendActionKind === 'queue'
        ? extCopy
          ? `${extCopy.sendTitle}（${queueReason}）`
          : `${route?.title ? `${route.title}：` : ''}${queueReason}`
        : sendMode.sendActionKind === 'steer'
          ? mobileSteerTitle
          : (extCopy?.sendTitle || route?.title || sendLabel));
    const mobileQueueLabel: string = extCopy ? `${extCopy.sendAriaLabel}（排到下一轮）` : '排到下一轮';
    const mobileQueueTitle: string = route?.blocked || (extCopy ? `${extCopy.sendTitle}（排到下一轮执行）` : '排到下一轮执行');
    const handleMobileConfigTap = (e: React.MouseEvent<HTMLDivElement>): void => {
      const target = e.target as HTMLElement | null;
      if (!target || target.closest('button, a, .cfg-pop, .cfg-scrim')) return;
      const ro = target.closest<HTMLElement>('.cfg-ro');
      if (!ro) return;
      const why: string = (ro.getAttribute('data-ro-why') || ro.getAttribute('title') || cfgMeta.roWhy).trim();
      toast.message(why || '当前话题已锁定配置，无法切换模型');
    };
    // 手机 16px 两行满宽无字纯图标输入栏：首行 100% 满宽（超 3 行长草稿提供全屏展开），次行左放 + / @（负责人零 @）/ 常驻可见短模型签，
    // 右放最多 2 个纯图标动作钮（间距 >= 8px）；托管态仅次行右端局部避让水印。
    return (
      <MobileConfigNoticeSlotCtx.Provider value={mobileNoticeSlot}>
      <div className={`mdock${onStop ? ' is-running' : ''}${hasDraft ? ' has-draft' : ''}${has2RightActs ? ' has-2acts' : ''}${big ? ' is-big' : ''}`}>
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {route?.top ? <div className="mcroute">{route.top}</div> : null}
        {route?.chip && !fresh ? <div className="mcchip">{route.chip}</div> : null}
        {chips ? <div className="mcatts">{chips}</div> : null}
        <div className="mcfg-notice-slot" ref={setMobileNoticeSlot} />
        {liftMobileStop && onStop ? (
          <div className="mcomp-run-strip" data-testid="mobile-composer-run-strip">
            <span className="mcomp-run-dot" aria-hidden="true" />
            <span className="mcomp-run-tx" role="status">
              {runStripText}
            </span>
            <button
              type="button"
              className={`mcomp-run-stop short${stopping ? ' is-busy' : ''}`}
              onClick={onStop}
              disabled={stopping}
              aria-busy={stopping || undefined}
              aria-label={stopAria}
              title={stopHover}
              data-testid="composer-stop-btn"
            >
              <Square aria-hidden="true" />
              <span>{stopping ? (stopLabel || '正在停') : '停止'}</span>
            </button>
          </div>
        ) : null}
        {showOutsideReply && outsideReply ? (
          <OutsideReplyBar
            target={outsideReply.target}
            enabled={extReplyOn}
            lockedForAnswer={extLockedForAnswer}
            onToggle={outsideReply.onToggle}
            mobile
          />
        ) : null}
        <div
          className={`mcomp${drag ? ' drag' : ''}${extReplyOn ? ' is-ext-reply' : ''}`}
          data-testid="mobile-composer"
          data-running={onStop ? '1' : '0'}
          data-steer={autoQueue ? '0' : '1'}
          data-ext-reply={extReplyOn ? '1' : '0'}
          {...dropProps}
        >
          {fileInput}
          {big ? (
            <div className="mcomp-big-hd" data-testid="mobile-composer-big-head">
              <span className="mcomp-big-title">全屏编辑</span>
              {shownText.length > 0 ? <span className="mcomp-big-count">{shownText.length} 字</span> : null}
              <button
                type="button"
                className="mcomp-big-close"
                data-testid="mobile-composer-collapse"
                aria-label="收起全屏编辑"
                onClick={toggleBig}
              >
                <Minimize2 strokeWidth={1.6} aria-hidden="true" />
                <span>收起</span>
              </button>
            </div>
          ) : null}
          <div className="mcomp-row1" data-testid="mobile-composer-row1">
            <div className="in">{area}</div>
            {showMobileExpand ? (
              <button
                type="button"
                className="mcomp-expand-btn"
                data-testid="mobile-composer-expand"
                aria-label="全屏编辑草稿"
                title="全屏编辑长草稿"
                onClick={toggleBig}
              >
                <Maximize2 strokeWidth={1.6} aria-hidden="true" />
              </button>
            ) : null}
          </div>
          <div className="mcomp-row2" data-testid="mobile-composer-bar">
            <div className="mcomp-tools" ref={cfgHostRef}>
              <button
                type="button"
                className="mcomp-tool-btn pl"
                onClick={() => setPlusOpen(true)}
                aria-label="更多输入工具"
                aria-expanded={plusOpen}
                title="附件、图片与更多工具"
                data-testid="mobile-composer-plus"
              >
                <Plus strokeWidth={1.6} aria-hidden="true" />
              </button>
              {allowMention ? (
                <button
                  type="button"
                  className="mcomp-tool-btn"
                  data-testid="btn-mention"
                  aria-label="提及成员或话题"
                  title="提及成员或话题"
                  onClick={() => insert(shownText && !/\s$/u.test(shownText) ? ' @' : '@')}
                >
                  <AtSign strokeWidth={1.6} aria-hidden="true" />
                </button>
              ) : null}
              {config ? (
                <div className="mcfg" onClick={handleMobileConfigTap}>{config}</div>
              ) : mobileModelLabel && mobileModelTo ? (
                <Link to={mobileModelTo} className="m-model-btn" data-testid="mobile-model-btn" aria-label={`当前模型 ${mobileModelLabel}，点此修改`}>
                  <span className="m-model-txt">{mobileModelLabel}</span>
                  <ChevronDown strokeWidth={1.6} aria-hidden="true" />
                </Link>
              ) : null}
            </div>
            <div className="mcomp-right" data-testid="composer-actions">
              {showMobileStopRecall ? (
                <button
                  type="button"
                  className="comp-action cp-recall-btn"
                  onClick={onStopAndRecall}
                  aria-label="停并重改"
                  title="停并重改：停掉当前轮并把刚发的内容放回输入框"
                  data-testid="composer-stop-recall-btn"
                >
                  <Undo2 strokeWidth={1.6} aria-hidden="true" />
                </button>
              ) : null}
              {showRowStop && onStop ? (
                <button
                  type="button"
                  className={`comp-action stopb${showMobileSend ? ' is-subtle' : ' is-solid'}${stopping ? ' is-busy' : ''}`}
                  onClick={onStop}
                  disabled={stopping}
                  aria-busy={stopping || undefined}
                  aria-label={stopAria}
                  title={stopHover}
                  data-testid="composer-stop-btn"
                >
                  <Square aria-hidden="true" />
                </button>
              ) : null}
              {showMobileQueueBtn ? (
                <button
                  type="button"
                  className="comp-action cp-qicon"
                  onClick={() => submit('queue')}
                  disabled={!sendable}
                  aria-label={mobileQueueLabel}
                  title={mobileQueueTitle}
                  data-testid="composer-queue-btn"
                >
                  <ListEnd strokeWidth={1.6} aria-hidden="true" />
                </button>
              ) : null}
              {showMobileSend ? (
                <button
                  type="button"
                  className={`comp-action send${sendable ? ' is-active' : ''}${sendMode.sendAsQueue ? ' is-queue' : ''}`}
                  onClick={() => submit(sendMode.sendAsQueue ? 'queue' : 'steer')}
                  disabled={!sendable}
                  aria-label={sendMode.sendAsQueue ? mobileQueueLabel : (extCopy?.sendAriaLabel ?? sendLabel)}
                  title={mobileSendTitle}
                  data-testid={sendMode.sendAsQueue ? 'composer-queue-send' : 'composer-send-btn'}
                  style={{ border: 0 }}
                >
                  {sendMode.sendAsQueue ? <ListEnd strokeWidth={1.6} aria-hidden="true" /> : <ArrowUp strokeWidth={1.6} aria-hidden="true" />}
                </button>
              ) : null}
            </div>
          </div>
        </div>
        <Sheet open={plusOpen} onClose={() => setPlusOpen(false)} title="输入工具">
          <div className="tm-list">
            <button
              type="button"
              className="tm-item"
              disabled={!!noFiles}
              onClick={() => {
                setPlusOpen(false);
                pick.current?.click();
              }}
            >
              <Paperclip aria-hidden="true" />
              <span className="tm-item-tx">
                <span>添加图片或文件</span>
                <span className="tm-item-sub">{noFiles || '拍照、相册或本地文件'}</span>
              </span>
            </button>
            {allowMention ? (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  // 先在用户点击手势内把焦点切到输入框并插入 @，再关抽屉，避免 Sheet 焦点还原抢回焦点
                  insert(shownText && !/\s$/u.test(shownText) ? ' @' : '@');
                  setPlusOpen(false);
                }}
              >
                <UserPlus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>请人一起看</span>
                  <span className="tm-item-sub">插入 @ 邀请其他成员或话题协作</span>
                </span>
              </button>
            ) : null}
            {config ? (
              <button
                type="button"
                className="tm-item"
                data-testid="mobile-composer-switch-config"
                onClick={() => {
                  setPlusOpen(false);
                  const btn = cfgHostRef.current?.querySelector<HTMLButtonElement>('[data-testid="config-bar"]');
                  if (btn) {
                    btn.click();
                  } else {
                    toast.message(cfgMeta.roWhy || '当前话题已锁定配置，无法切换模型');
                  }
                }}
              >
                <SlidersHorizontal aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>换配置</span>
                  <span className="tm-item-sub">
                    {!cfgMeta.hasBtn
                      ? `${cfgMeta.label || '当前配置'} · ${cfgMeta.roWhy || '暂不可切换（点此查看说明）'}`
                      : cfgMeta.sub
                        ? `${cfgMeta.label || '当前配置'} · ${cfgMeta.sub}`
                        : cfgMeta.busy
                          ? `${cfgMeta.label || '当前配置'} · 运行中暂不可换（点开可先停止）`
                          : cfgMeta.label || '切换 Harness、模型或思考预算'}
                  </span>
                </span>
              </button>
            ) : null}
            <button
              type="button"
              className="tm-item"
              data-testid="mobile-composer-fullscreen-item"
              onClick={() => {
                setPlusOpen(false);
                toggleBig();
              }}
            >
              {big ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
              <span className="tm-item-tx">
                <span>{big ? '收起全屏编辑' : '全屏编辑长草稿'}</span>
                <span className="tm-item-sub">{big ? '回到常规两行输入框' : '展开更大编辑区，适合编写多段说明'}</span>
              </span>
            </button>
            {source ? (
              <button
                type="button"
                className="tm-item"
                data-testid="mobile-composer-exit-source"
                onClick={() => {
                  setSource(false);
                  setPlusOpen(false);
                  window.requestAnimationFrame(focus);
                }}
              >
                <Code2 aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>退出 Markdown 源码模式</span>
                  <span className="tm-item-sub">切回常规输入模式</span>
                </span>
              </button>
            ) : (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  setRichPref(mode !== 'rich');
                  setPlusOpen(false);
                  window.requestAnimationFrame(focus);
                }}
              >
                <Type aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>{mode === 'rich' ? '切回轻量输入' : '切换到富文本输入'}</span>
                  <span className="tm-item-sub">{mode === 'rich' ? '原生文本框，长段打字更跟手' : '边写边渲染 Markdown 样式'}</span>
                </span>
              </button>
            )}
          </div>
        </Sheet>
      </div>
      </MobileConfigNoticeSlotCtx.Provider>
    );
  }
  const showDesktopSend: boolean = sendMode.showSend;
  const showDesktopQueueBtn: boolean = desktop && sendMode.showQueueBtn;
  const showDesktopStopRecall: boolean = sendMode.showStopRecall;
  const desktopSteerTitle: string = showOutsideReply
    ? (extCopy ? `${extCopy.sendTitle}（去向不同将排在后面单独跑）` : '发送（去向不同将排在后面单独跑）')
    : '补充到当前轮';
  const desktopSendActionTitle: string = sendMode.sendActionKind === 'queue'
    ? (extCopy ? `${extCopy.sendTitle}（${queueReason}）` : queueReason)
    : sendMode.sendActionKind === 'steer'
      ? desktopSteerTitle
      : (extCopy?.sendTitle ?? sendLabel);
  const desktopQueueBase: string = modSend ? `排到下一轮（${SIDE_QUEUE_KEY}）` : `排到下一轮（${QUEUE_KEY}）`;
  const desktopQueueAria: string = extCopy ? `${extCopy.sendAriaLabel}（${desktopQueueBase}）` : desktopQueueBase;
  const desktopQueueTitle: string = route?.blocked || (extCopy ? `${extCopy.sendTitle}（${desktopQueueBase}）` : desktopQueueBase);
  const desktopSendKeySuffix: string = sendOnEnter ? `（${SEND_KEY}）` : modSend ? `（${QUEUE_KEY}）` : '';
  const desktopSendTitle: string = route?.blocked
    || `${route?.title ? `${route.title}${sendMode.sendActionKind === 'normal' ? '' : '：'}` : ''}${route?.title && sendMode.sendActionKind === 'normal' ? '' : desktopSendActionTitle}${desktopSendKeySuffix}`;
  const sideHintText: string = queueAction
    ? sideQueueEnterHint()
    : autoQueue
      ? `${sideEnterHint()} · ${typeof hint === 'string' && hint ? hint : '当前轮结束前将排到下一轮'}`
      : sideEnterHint();
  return (
    <div className={`d-comp-dock${sideMode ? ' is-side' : ''}`} data-testid="desktop-composer-dock" data-side-writing={sideMode ? '1' : '0'}>
      {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
      <div className={`composer${big ? ' big' : ''}${sideMode ? ' is-side' : ''}${drag ? ' drag' : ''}${onStop ? ' is-running' : ''}${hasDraft ? ' has-draft' : ''}${extReplyOn ? ' is-ext-reply' : ''}`} data-ext-reply={extReplyOn ? '1' : '0'} {...dropProps}>
        {fileInput}
        {sideMode ? (
          <div className="cp-side-hd" data-testid="side-composer-head">
            <span className="cp-side-title">写作栏</span>
            <button
              type="button"
              className="cp-side-close"
              onClick={() => {
                onCloseSideWriting?.();
                window.requestAnimationFrame(focus);
              }}
              aria-label="收到底部输入框"
              title="收到底部输入框（保留当前草稿与附件）"
              data-testid="composer-side-close"
            >
              <PanelBottom aria-hidden="true" />
              <span className="short">收到底部</span>
            </button>
          </div>
        ) : null}
        {showOutsideReply && outsideReply ? (
          <OutsideReplyBar
            target={outsideReply.target}
            enabled={extReplyOn}
            lockedForAnswer={extLockedForAnswer}
            onToggle={outsideReply.onToggle}
          />
        ) : null}
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {route && !fresh ? (sideMode ? (route.sideTop ?? route.top) : route.top) : null}
        {chips}
        {area}
        {sideMode && route && !fresh ? route.sidePicks : null}
        <div className="bar">
          <div className="cp-left">
            {plus}
            {route?.chip && !fresh ? <span className="cp-chip">{route.chip}</span> : null}
            {config ?? (extra ? <span className="t3 cp-extra-solo" style={{ fontSize: 12 }}>{extra}</span> : null)}
            {config && extra ? <span className="t3 cp-extra" style={{ fontSize: 12 }}>{extra}</span> : null}
          </div>
          <div className="cp-right">
            {tools}
            {showDesktopStopRecall ? (
              <button
                type="button"
                className="cp-recall-btn"
                onClick={onStopAndRecall}
                aria-label="停并重改（双击 Esc）"
                title="停并重改：停掉当前轮并把刚发的内容放回输入框（双击 Esc）"
                data-testid="composer-stop-recall-btn"
              >
                <Undo2 aria-hidden="true" />
              </button>
            ) : null}
            {onStop ? (
              <button
                type="button"
                className={`stopb${showDesktopSend ? ' is-subtle' : ' is-solid'}${stopping ? ' is-busy' : ''}`}
                onClick={onStop}
                disabled={stopping}
                aria-busy={stopping || undefined}
                aria-label={stopAria}
                title={stopHover}
                data-testid="composer-stop-btn"
              >
                <Square aria-hidden="true" />
              </button>
            ) : null}
            {showDesktopQueueBtn ? (
              <button
                type="button"
                className="cp-qicon"
                onClick={() => submit('queue')}
                disabled={!sendable}
                aria-label={desktopQueueAria}
                title={desktopQueueTitle}
                data-testid="composer-queue-btn"
              >
                <ListEnd aria-hidden="true" />
              </button>
            ) : null}
            {showDesktopSend ? (
              <button
                type="button"
                className={`send${sendMode.sendAsQueue ? ' is-queue' : ''}`}
                onClick={() => submit(sendMode.sendAsQueue ? 'queue' : 'steer')}
                disabled={!sendable}
                aria-label={sendMode.sendAsQueue ? (extCopy ? `${extCopy.sendAriaLabel}（排到下一轮）` : '加入排队') : (extCopy?.sendAriaLabel ?? sendLabel)}
                title={desktopSendTitle}
                data-testid={sendMode.sendAsQueue ? 'composer-queue-send' : 'composer-send-btn'}
                style={{ border: 0 }}
              >
                {sendMode.sendAsQueue ? <ListEnd aria-hidden="true" /> : <ArrowUp aria-hidden="true" />}
              </button>
            ) : null}
          </div>
        </div>
        {drag ? <div className="cp-drop">松开就加进附件</div> : null}
      </div>
      <div className={`hint${escArmed ? ' is-armed' : ''}${sideMode ? ' is-side' : ''}`} role={escArmed ? 'status' : undefined} data-testid="composer-hint">{escArmed ? '再按一次 Esc 停止并回填修改' : big ? BIG_HINT : sideMode ? sideHintText : (hint ?? ENTER_HINT)}</div>
    </div>
  );
};
