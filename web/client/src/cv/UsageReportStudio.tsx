/**
 * 用量战报 v2（「设置 › 用量」页首）：
 * - 5 档周期胶囊（日报含昨日收版/今日实时轻切｜7 天｜30 天｜90 天｜全部；不满 90 天照常开放并标“有记录的 N 天”）；
 * - 主图区、操作按钮组（支持飞书时含「发到飞书」一键发本人私聊 + 保存高清图 / 复制图片 / 上一张 / 换一张）、
 *   自定义名字与「隐藏姓名」开关（默认真名、极简无额外配文区）；
 * - 复用 covey/assets/usage_report/v2/ 42 套在役共享 SVG 母题（共 44 套，含 12 款新图、m20/m22 已从抽签池收起）与 5 周期文案库；
 *   「换一张」按本期看点轮换、把缺指标母题移出候选池并支持「上一张」回退；
 * - 后台刷新出错时保留当前画布并在原地给一行灰字提示；模板渲染异常打日志并展示独立错误态，不与零工时混用；
 * - 导出、复制与发到飞书均按整图缩放像素校验 2 倍高清（1200 × 1640）非空白 PNG，缓存与 SVG 字符串绑定防隐藏姓名或改名竞态，
 *   复制图片在点击同步栈内发起 clipboard.write 保活 Safari / iOS / 飞书内置浏览器手势。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  Copy,
  Dices,
  Download,
  Maximize2,
  RefreshCw,
  Send,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { toast } from 'sonner';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { uploadDone, uploadPart, uploadStart } from '@client/src/api/workbench';
import { newOpId, useSettings, useUsageReport } from '@client/src/hooks/use-workbench';
import { pendingOps } from '@client/src/data/pendingOps';
import { Button } from '@/components/ui/button';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { Input, Switch } from '@/components/ui/input';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Segmented } from '@/components/ui/tabs';
import { isDialogCoveredByHigherModal } from './avatarPicker';
import { errorText } from './format';
import { resumeOp, sendOp, type OpResult } from './sendOp';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import { HScroll } from './m/HScroll';
import rawMotifCatalog from './usage-report/v2/motifs.json';
import rawCopyBank from './usage-report/v2/copy_bank.json';
import { MAX_SIGNATURE_LEN, sanitizeSignature } from './usageReportStyle';
import {
  DM_BUSY_TEXT,
  DM_NO_STORE_TEXT,
  DM_PENDING_KEY,
  DM_UNCONFIRMED_TEXT,
  DM_UPLOAD_CLAIM_MS,
  buildUsageReportDmRequest,
  canSendUsageReportToFeishu,
  claimDmPending,
  confirmDmClaim,
  dmPendingOf,
  followDmPending,
  forgetDmPending,
  formatUsageReportDmOutcome,
  holdDmPicture,
  markDmUnconfirmed,
  posterDigest,
  sendUncertain,
  uploadPngParts,
  type UsageReportDmPending,
} from './usageReportDm';
import {
  TITLES_STORY_KEY,
  activeStoryHeadlineOf,
  activeViewKey,
  availableV2Periods,
  buildEffectiveV2View,
  coverageAuxNote,
  eligiblePosterLines,
  extractV2Views,
  formatPeriodMetaLine,
  loadCustomOwnerName,
  loadRecentMotifs,
  pickCardForStory,
  pickInitialV2Selection,
  rerollCardLocally,
  resolveInitialV2Card,
  saveCustomOwnerName,
  saveRecentMotifs,
  storyAuxNote,
  storyChipsOf,
  v2ReportFilename,
  viewForKey,
  type MotifCatalogData,
  type UsageReportV2Draw,
  type UsageReportV2Period,
  type UsageReportV2View,
  type UsageReportV2ViewKey,
  type V2CopyBankData,
} from './usageReportV2';
import {
  V2_EXPORT_H,
  V2_EXPORT_W,
  copyV2PngToClipboard,
  renderSvgToPngBlob,
  upscaleSvgForHiDpi,
  type V2CopyImageStatus,
} from './usageReportV2Canvas';
import {
  registerV2CopyBank,
  renderV2Motif,
  resolveV2Motif,
  v2MotifPaletteName,
} from './usageReportV2Motifs';
import './lightbox.css';
import './usageReport.css';

const MOTIF_CATALOG = rawMotifCatalog as unknown as MotifCatalogData;
const COPY_BANK = rawCopyBank as unknown as V2CopyBankData;
registerV2CopyBank(COPY_BANK);

const ALL_PERIOD_ITEMS: readonly { value: UsageReportV2Period; label: string }[] = [
  { value: 'daily', label: '日报' },
  { value: 'weekly_7d', label: '7 天' },
  { value: 'rolling_30d', label: '30 天' },
  { value: 'rolling_90d', label: '90 天' },
  { value: 'all', label: '全部' },
];
const MAX_DECK_HISTORY = 30;

interface ActionNotice {
  tone: 'ok' | 'warn' | 'err';
  text: string;
  /** 只说某一张图的（发到飞书的结果）：换了图就不显示 */
  digest?: string;
}

type ExportBusyState = 'save' | 'copy' | 'feishu-upload' | 'feishu-wait' | null;

/** 这一页（这次打开）的随机号：认领要发的图时记下，上传完核对还是自己认领的才发 */
const DM_OWNER: string = newOpId();
/** 这一页正在等的单（自己发的、接着等的），按 op_id 共用一份：离开战报页不取消、只是不再显示结果，
 *  重新进来接着用同一份，不再另起一份去问；有了结果就删。结果为 null 是发起页已经自己收尾了（跟着别的页等的时候），
 *  这一页什么都不用做 */
const dmTracks = new Map<string, Promise<OpResult | null>>();

/** 等一单（同一单只等一份）。有了结果改记录：等满没确认的标成可能已发到，其余删掉；结果怎么显示由还开着的页面决定。
 *  改记录存不进 localStorage 时库里那条还带着发件请求，别的页、刷新后的这一页认得出这单，只会接着等，不会再发 */
function trackDm(entry: UsageReportDmPending, run: () => Promise<OpResult | null>): Promise<OpResult | null> {
  const cur: Promise<OpResult | null> | undefined = dmTracks.get(entry.opId);
  if (cur) return cur;
  const p: Promise<OpResult | null> = run().then(async (res: OpResult | null): Promise<OpResult | null> => {
    if (!res) return res;
    if (res.phase === 'timeout') await markDmUnconfirmed(entry.site, entry.who, entry.opId);
    else await forgetDmPending(entry.site, entry.who, entry.opId);
    return res;
  });
  dmTracks.set(entry.opId, p);
  const drop = (): void => {
    if (dmTracks.get(entry.opId) === p) dmTracks.delete(entry.opId);
  };
  p.then(drop, drop);
  return p;
}

interface CardSnapshot {
  draw: UsageReportV2Draw;
  /** 只记选中的图上短句 id，后台刷新数据时用最新指标重新填数 */
  posterId: string | null;
  /** 本张对应的主角看点 key */
  story: string | null;
}

interface ViewDeckState {
  dateKey: string;
  stack: CardSnapshot[];
  index: number;
}

interface CachedPng {
  svg: string;
  blob: Blob;
}

interface RenderedPoster {
  motifId: string;
  motifName: string;
  paletteName: string;
  svg: string;
}

/** 延迟显现加载骨架，命中缓存时不闪屏 */
function useDelayedPending(active: boolean, ms = 180): boolean {
  const [shown, setShown] = useState<boolean>(false);
  useEffect(() => {
    if (!active) {
      setShown(false);
      return undefined;
    }
    const id = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(id);
  }, [active, ms]);
  return shown;
}

export const UsageReportStudio: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const reportQ = useUsageReport();
  const settingsQ = useSettings();
  const showLoading: boolean = useDelayedPending(reportQ.isLoading);
  const canSendFeishu: boolean = canSendUsageReportToFeishu(settingsQ.data?.data);

  const views = useMemo(() => extractV2Views(reportQ.data), [reportQ.data]);

  const [tab, setTab] = useState<UsageReportV2Period>('daily');
  const [dailyLive, setDailyLive] = useState<boolean>(false);
  const [hideName, setHideName] = useState<boolean>(false);
  const [customName, setCustomName] = useState<string>(() => loadCustomOwnerName());
  const [decks, setDecks] = useState<Partial<Record<UsageReportV2ViewKey, ViewDeckState>>>({});
  const [recentMotifs, setRecentMotifs] = useState<string[]>(() => loadRecentMotifs());

  const [svgUrl, setSvgUrl] = useState<string | null>(null);
  const [zoomOpen, setZoomOpen] = useState<boolean>(false);
  const [zoomed, setZoomed] = useState<boolean>(false);
  const [zoomScale, setZoomScale] = useState<number>(1);
  const [zoomUrl, setZoomUrl] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState<ExportBusyState>(null);
  const [notice, setNotice] = useState<ActionNotice | null>(null);
  // 发到飞书在上传、在等回执的几单（按站点、账号记在 localStorage：刷新、重新进页面、别的标签页都看得见）
  const [dmPending, setDmPending] = useState<UsageReportDmPending[]>([]);

  const initialPickedRef = useRef<boolean>(false);
  const userPickedRef = useRef<boolean>(false);
  const mountedRef = useRef<boolean>(true);
  const actionLockRef = useRef<boolean>(false);
  const readyBlobRef = useRef<CachedPng | null>(null);
  const activeSvgRef = useRef<string | null>(null);
  const svgUrlRef = useRef<string | null>(null);
  const zoomUrlRef = useRef<string | null>(null);
  const zoomDlgRef = useRef<HTMLDivElement>(null);
  const zoomRef = useRef<ZoomHandle>(null);
  const storyChipsRef = useRef<HTMLDivElement>(null);
  const noticeTimerRef = useRef<number | null>(null);
  /** 这个组件已经接上结果的单（自己发的、接着等的），有了结果就删：同一单的结果只说一次 */
  const watchingDmRef = useRef<Set<string>>(new Set());

  const closeZoom = useCallback(() => setZoomOpen(false), []);

  const handleZoomFinalFocus = useCallback((): boolean => {
    if (typeof document === 'undefined') return false;
    const active: Element | null = document.activeElement;
    const dialogEl: HTMLDivElement | null = zoomDlgRef.current;
    return !active || active === document.body || Boolean(dialogEl && dialogEl.contains(active));
  }, []);

  const flashNotice = useCallback((next: ActionNotice) => {
    setNotice(next);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    if (next.tone === 'ok') {
      noticeTimerRef.current = window.setTimeout(() => setNotice(null), 6000);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    };
  }, []);

  // 首次拿到 v2 三期视图时自动落到有工时的周期（优先昨日收版，其次今日实时或近 7 天周报）
  useEffect(() => {
    if (!views || initialPickedRef.current || userPickedRef.current) return;
    initialPickedRef.current = true;
    const picked = pickInitialV2Selection(views);
    setTab(picked.tab);
    setDailyLive(picked.live);
  }, [views]);

  const periodItems = useMemo(() => {
    if (!views) return ALL_PERIOD_ITEMS;
    const avail = new Set(availableV2Periods(views));
    return ALL_PERIOD_ITEMS.filter((it) => avail.has(it.value));
  }, [views]);

  // 后台刷新后若当前选中的周期已不可用（例如老后端回退），自动回落到可用周期，避免停在无切换条的空态页
  const effectiveTab: UsageReportV2Period = useMemo(() => {
    if (!views) return tab;
    const avail = availableV2Periods(views);
    if (avail.includes(tab)) return tab;
    return pickInitialV2Selection(views).tab;
  }, [views, tab]);

  useEffect(() => {
    if (effectiveTab !== tab) setTab(effectiveTab);
  }, [effectiveTab, tab]);

  const viewKey: UsageReportV2ViewKey = activeViewKey(effectiveTab, dailyLive);
  const baseView: UsageReportV2View | null = views ? viewForKey(views, viewKey) : null;
  const initialCard = useMemo(
    () => (baseView && baseView.metrics.hours > 0 ? resolveInitialV2Card(baseView, MOTIF_CATALOG, COPY_BANK) : null),
    [baseView],
  );
  const activeDeck: ViewDeckState | null = useMemo(() => {
    const dk = decks[viewKey];
    if (!dk || !baseView || dk.dateKey !== baseView.date_key) return null;
    return dk;
  }, [decks, viewKey, baseView]);
  const activeSnap: CardSnapshot | null = activeDeck ? (activeDeck.stack[activeDeck.index] ?? null) : null;
  const canGoPrev: boolean = Boolean(activeDeck && activeDeck.index > 0);
  const activeStoryKey: string | null = activeSnap
    ? activeSnap.story
    : (initialCard?.story ?? baseView?.story ?? null);

  const posterPool = useMemo(
    () => (baseView && baseView.metrics.hours > 0 ? eligiblePosterLines(baseView, COPY_BANK, { story: activeStoryKey }) : []),
    [baseView, activeStoryKey],
  );

  const effectiveCustomName: string = useMemo(() => sanitizeSignature(customName), [customName]);

  const effectiveView: UsageReportV2View | null = useMemo(() => {
    if (!baseView) return null;
    const targetDraw = activeSnap?.draw ?? initialCard?.draw ?? baseView.draw;
    const targetPosterId = activeSnap ? activeSnap.posterId : (initialCard?.poster?.id ?? null);
    const livePoster = targetPosterId
      ? (posterPool.find((p) => p.id === targetPosterId) ?? initialCard?.poster ?? baseView.copy.poster)
      : (initialCard?.poster ?? baseView.copy.poster);
    return buildEffectiveV2View(baseView, {
      draw: targetDraw,
      poster: livePoster,
      story: activeStoryKey,
      hideName,
      customName: effectiveCustomName,
    });
  }, [baseView, activeSnap, initialCard, posterPool, activeStoryKey, hideName, effectiveCustomName]);

  const hasHours: boolean = Boolean(effectiveView && effectiveView.metrics.hours > 0);

  // 实时生成与飞书 /report 共用的 600 × 820 纯 SVG；出错记录日志并回退或报错，不伪装成零工时
  const renderedPoster = useMemo<RenderedPoster | null>(() => {
    if (!effectiveView || !hasHours) return null;
    const drawWith = (targetView: UsageReportV2View): RenderedPoster => {
      const motifId = resolveV2Motif(targetView);
      const svg = renderV2Motif(targetView);
      const meta = MOTIF_CATALOG.motifs.find((m) => m.id === motifId);
      const paletteName = v2MotifPaletteName(motifId, targetView.draw.variant);
      return {
        motifId,
        motifName: meta?.name ?? targetView.draw.name,
        paletteName,
        svg,
      };
    };
    try {
      return drawWith(effectiveView);
    } catch (err: unknown) {
      console.error('[UsageReportStudio] 渲染战报母题出错:', effectiveView.draw.motif, err);
      if (effectiveView.draw.motif !== 'm01') {
        try {
          const fallbackView: UsageReportV2View = {
            ...effectiveView,
            draw: { ...effectiveView.draw, motif: 'm01', variant: 0 },
          };
          return drawWith(fallbackView);
        } catch (fallbackErr: unknown) {
          console.error('[UsageReportStudio] 回退 m01 渲染同样出错:', fallbackErr);
        }
      }
      return null;
    }
  }, [effectiveView, hasHours]);

  // 眼前这张图有没有一单在等回执（刷新前、别的标签页发的也算）：在等就锁住「发到飞书」，等满没确认的说可能已发出
  const shownDigest: string = useMemo(() => (renderedPoster ? posterDigest(renderedPoster.svg) : ''), [renderedPoster]);
  const dmForPoster: UsageReportDmPending | undefined = dmPending.find((e: UsageReportDmPending) => e.digest === shownDigest);
  const feishuLocked: boolean = exportBusy !== null || dmForPoster !== undefined;
  const feishuLabel: string = exportBusy === 'feishu-upload' || (dmForPoster && !dmForPoster.req)
    ? '上传中…'
    : exportBusy === 'feishu-wait' || (dmForPoster && !dmForPoster.unconfirmed)
      ? '发送中…'
      : dmForPoster?.unconfirmed
        ? '可能已发出'
        : '发到飞书';
  const shownNotice: ActionNotice | null = notice && (!notice.digest || notice.digest === shownDigest) ? notice : null;

  // 用 Blob URL 呈现纯 SVG（不直接拼入原始 HTML 片段，且免受宿主样式干扰），同时后台预编码 2 倍高清 PNG
  useEffect(() => {
    const svg = renderedPoster?.svg ?? null;
    activeSvgRef.current = svg;
    if (readyBlobRef.current && readyBlobRef.current.svg !== svg) {
      readyBlobRef.current = null;
    }
    if (!svg) {
      if (svgUrlRef.current) {
        URL.revokeObjectURL(svgUrlRef.current);
        svgUrlRef.current = null;
      }
      setSvgUrl(null);
      return undefined;
    }
    const nextUrl = URL.createObjectURL(new Blob([upscaleSvgForHiDpi(svg)], { type: 'image/svg+xml;charset=utf-8' }));
    if (svgUrlRef.current) URL.revokeObjectURL(svgUrlRef.current);
    svgUrlRef.current = nextUrl;
    setSvgUrl(nextUrl);

    let alive = true;
    void renderSvgToPngBlob(svg)
      .then((blob) => {
        if (alive && blob && activeSvgRef.current === svg) {
          readyBlobRef.current = { svg, blob };
        }
      })
      .catch(() => {
        // 预编码失败时留给点击导出瞬间再试一次
      });
    return () => {
      alive = false;
    };
  }, [renderedPoster?.svg]);

  useEffect(() => () => {
    if (svgUrlRef.current) {
      URL.revokeObjectURL(svgUrlRef.current);
      svgUrlRef.current = null;
    }
  }, []);

  // 全屏灯箱（ZoomStage）：优先使用已就绪且匹配当前 SVG 的 2 倍无损 PNG，回收对象 URL
  useEffect(() => {
    const svg = renderedPoster?.svg ?? null;
    if (!zoomOpen || !svg) {
      if (zoomUrlRef.current) {
        URL.revokeObjectURL(zoomUrlRef.current);
        zoomUrlRef.current = null;
      }
      setZoomUrl(null);
      setZoomed(false);
      setZoomScale(1);
      return undefined;
    }
    let alive = true;
    const cached = readyBlobRef.current?.svg === svg ? readyBlobRef.current.blob : null;
    const source: Promise<Blob | null> = cached
      ? Promise.resolve(cached)
      : renderSvgToPngBlob(svg).catch(() => null);
    void source.then((blob) => {
      if (!alive || !blob || activeSvgRef.current !== svg) return;
      const url = URL.createObjectURL(blob);
      if (zoomUrlRef.current) URL.revokeObjectURL(zoomUrlRef.current);
      zoomUrlRef.current = url;
      setZoomUrl(url);
    });
    return () => {
      alive = false;
      if (zoomUrlRef.current) {
        URL.revokeObjectURL(zoomUrlRef.current);
        zoomUrlRef.current = null;
      }
    };
  }, [zoomOpen, renderedPoster?.svg]);

  // 灯箱键盘缩放快捷键
  useEffect(() => {
    if (!zoomOpen) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.defaultPrevented || isDialogCoveredByHigherModal(zoomDlgRef.current)) return;
      if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.zoomBy(1.5);
      } else if (e.key === '-' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.zoomBy(1 / 1.5);
      } else if (e.key === '0' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.reset();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [zoomOpen]);

  const reportOutcome = useCallback((tone: 'ok' | 'warn' | 'err', text: string, fromLightbox: boolean, digest?: string) => {
    if (fromLightbox) {
      if (tone === 'ok') toast.success(text);
      else if (tone === 'err') toast.error(text);
      else toast.warning(text);
      return;
    }
    flashNotice({ tone, text, ...(digest ? { digest } : {}) });
  }, [flashNotice]);

  const reloadDmPending = useCallback((): void => {
    const { site, who } = pendingOps.scope();
    if (mountedRef.current) setDmPending(site && who ? dmPendingOf(site, who, Date.now()) : []);
  }, []);

  /** 一单有了结果，这个页面还开着才说（记录在 trackDm 里已经改好）：办好、拒收、没送到的说一句，只在那张图下面显示；
   *  等满还没确认的由「可能已发出」那一行说，大图里另弹一句 */
  const showDm = useCallback((entry: UsageReportDmPending, res: OpResult | null, fromLightbox: boolean): void => {
    watchingDmRef.current.delete(entry.opId);
    if (!mountedRef.current) return;
    reloadDmPending();
    if (!res) return;
    if (res.phase === 'timeout') {
      if (fromLightbox) toast.warning(DM_UNCONFIRMED_TEXT);
      return;
    }
    const outcome = formatUsageReportDmOutcome(res);
    reportOutcome(outcome.tone, outcome.text, fromLightbox, entry.digest);
  }, [reloadDmPending, reportOutcome]);

  /** 接上一单的结果（这个组件同一单只接一次） */
  const watchDm = useCallback((entry: UsageReportDmPending, run: () => Promise<OpResult | null>, fromLightbox: boolean): Promise<void> => {
    watchingDmRef.current.add(entry.opId);
    return trackDm(entry, run).then(
      (res: OpResult | null) => showDm(entry, res, fromLightbox),
      (e: unknown) => {
        watchingDmRef.current.delete(entry.opId);
        console.error('[UsageReportStudio] 等战报发飞书的回执出错:', e);
      },
    );
  }, [showDm]);

  useEffect(() => {
    if (!canSendFeishu) return undefined;
    reloadDmPending();
    const onStorage = (e: StorageEvent): void => {
      if (e.key === DM_PENDING_KEY) reloadDmPending();
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [canSendFeishu, reloadDmPending]);

  // 刷新、重新进页面或别的标签页发的：按原 op_id 接着等，不新发一单（这一页已经在等的接着用那一份）；
  // 发起页还在提交时只等它放手，不自己判没送到（followDmPending）；还在上传的（别的页认领的）不用等，它写上发件请求时 storage 事件会再来
  useEffect(() => {
    for (const entry of dmPending) {
      const req = entry.req;
      if (!req || entry.unconfirmed || watchingDmRef.current.has(entry.opId)) continue;
      void watchDm(entry, () => followDmPending(entry, () => resumeOp(qc, req, entry.at)), false);
    }
  }, [dmPending, qc, watchDm]);

  // 别的页认领了还在上传的：认领过期（那页中途关了）时重读一次，按钮跟着放开
  useEffect(() => {
    const nowMs: number = Date.now();
    let next = Infinity;
    for (const e of dmPending) if (!e.req) next = Math.min(next, e.at + DM_UPLOAD_CLAIM_MS);
    if (!Number.isFinite(next)) return undefined;
    const id = window.setTimeout(reloadDmPending, Math.max(0, next - nowMs) + 50);
    return () => window.clearTimeout(id);
  }, [dmPending, reloadDmPending]);

  // 手机横滑看点小签条：切看点或「换一张」时仅在横滑容器内轻滑把高亮签带入视野，不触发整页纵滚
  useEffect(() => {
    if (desktop || !activeStoryKey) return;
    const strip = storyChipsRef.current;
    const scroller = strip?.parentElement;
    if (!strip || !scroller || scroller.scrollWidth <= scroller.clientWidth) return;
    const activeEl = strip.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if (!activeEl) return;
    const pad = 12;
    const scrollerRect = scroller.getBoundingClientRect();
    const activeRect = activeEl.getBoundingClientRect();
    const leftEdge = activeRect.left - scrollerRect.left + scroller.scrollLeft;
    const rightEdge = leftEdge + activeRect.width;
    const viewLeft = scroller.scrollLeft;
    const viewRight = viewLeft + scroller.clientWidth;
    if (leftEdge >= viewLeft + pad && rightEdge <= viewRight - pad) return;
    const maxLeft = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
    const targetLeft = Math.min(maxLeft, Math.max(0, leftEdge - (scroller.clientWidth - activeRect.width) / 2));
    const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    scroller.scrollTo({ left: targetLeft, behavior: reduced ? 'auto' : 'smooth' });
  }, [desktop, activeStoryKey, viewKey]);

  const handleSelectPeriod = (next: UsageReportV2Period): void => {
    userPickedRef.current = true;
    if (next !== effectiveTab) {
      setDecks({});
      setTab(next);
    }
    setNotice(null);
  };

  const handleSelectDailyLive = (live: boolean): void => {
    userPickedRef.current = true;
    if (live !== dailyLive) {
      setDecks({});
      setDailyLive(live);
    }
    setNotice(null);
  };

  const handleCustomNameChange = (next: string): void => {
    setCustomName(next);
    saveCustomOwnerName(next);
  };

  const handleCustomNameBlur = (): void => {
    const clean = sanitizeSignature(customName);
    if (clean !== customName) setCustomName(clean);
    saveCustomOwnerName(clean);
  };

  const handleClearCustomName = (): void => {
    setCustomName('');
    saveCustomOwnerName('');
  };

  const pushDeckSnapshot = (nextSnap: CardSnapshot, nextRecent: string[]): void => {
    if (!baseView) return;
    const seedSnap: CardSnapshot = {
      draw: initialCard?.draw ?? baseView.draw,
      posterId: initialCard?.poster?.id ?? baseView.copy.poster?.id ?? null,
      story: initialCard?.story ?? baseView.story ?? null,
    };
    setDecks((prev) => {
      const cur = prev[viewKey];
      const baseStack = cur && cur.dateKey === baseView.date_key
        ? cur.stack.slice(0, cur.index + 1)
        : [seedSnap];
      const appended = [...baseStack, nextSnap];
      const trimmed = appended.length > MAX_DECK_HISTORY ? appended.slice(-MAX_DECK_HISTORY) : appended;
      return {
        ...prev,
        [viewKey]: {
          dateKey: baseView.date_key,
          stack: trimmed,
          index: trimmed.length - 1,
        },
      };
    });
    setRecentMotifs(nextRecent);
    saveRecentMotifs(nextRecent);
    setNotice(null);
  };

  const handleRerollCard = (): void => {
    if (!baseView || !effectiveView || !hasHours) return;
    const rolled = rerollCardLocally(
      baseView,
      effectiveView.draw,
      effectiveView.copy.poster?.id ?? null,
      recentMotifs,
      MOTIF_CATALOG,
      COPY_BANK,
      activeStoryKey,
    );
    pushDeckSnapshot(
      { draw: rolled.draw, posterId: rolled.poster?.id ?? null, story: rolled.story },
      rolled.recent,
    );
  };

  const handleSelectStory = (storyKey: string): void => {
    if (!baseView || !effectiveView || !hasHours) return;
    const picked = pickCardForStory(
      baseView,
      storyKey,
      effectiveView.draw,
      effectiveView.copy.poster?.id ?? null,
      recentMotifs,
      MOTIF_CATALOG,
      COPY_BANK,
    );
    pushDeckSnapshot(
      { draw: picked.draw, posterId: picked.poster?.id ?? null, story: picked.story },
      picked.recent,
    );
  };

  const handlePrevCard = (): void => {
    if (!baseView || !activeDeck || activeDeck.index <= 0) return;
    setDecks((prev) => {
      const cur = prev[viewKey];
      if (!cur || cur.dateKey !== baseView.date_key || cur.index <= 0) return prev;
      return {
        ...prev,
        [viewKey]: {
          ...cur,
          index: cur.index - 1,
        },
      };
    });
    setNotice(null);
  };

  const handleSavePng = async (fromLightbox = false): Promise<void> => {
    if (!effectiveView || !renderedPoster || actionLockRef.current) return;
    const targetSvg = renderedPoster.svg;
    actionLockRef.current = true;
    setExportBusy('save');
    try {
      const cached = readyBlobRef.current?.svg === targetSvg ? readyBlobRef.current.blob : null;
      const blob = cached ?? (await renderSvgToPngBlob(targetSvg));
      if (!blob) {
        if (mountedRef.current) reportOutcome('warn', '生成高清 PNG 没成功，请稍后重试', fromLightbox);
        return;
      }
      if (activeSvgRef.current === targetSvg) {
        readyBlobRef.current = { svg: targetSvg, blob };
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = v2ReportFilename(effectiveView, renderedPoster.motifId);
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
      if (mountedRef.current) {
        reportOutcome('ok', `已开始下载 2 倍高清图（${V2_EXPORT_W} × ${V2_EXPORT_H}）`, fromLightbox);
      }
    } catch (err: unknown) {
      console.error('[UsageReportStudio] 保存高清 PNG 失败:', err);
      if (mountedRef.current) reportOutcome('warn', '生成高清 PNG 没成功，请稍后重试', fromLightbox);
    } finally {
      actionLockRef.current = false;
      if (mountedRef.current) setExportBusy(null);
    }
  };

  const handleCopyPng = async (fromLightbox = false): Promise<void> => {
    if (!renderedPoster || actionLockRef.current) return;
    const targetSvg = renderedPoster.svg;
    const prepared = readyBlobRef.current?.svg === targetSvg ? readyBlobRef.current.blob : null;
    actionLockRef.current = true;
    setExportBusy('copy');
    try {
      // 同步进入 clipboard.write，不在 write 前 await，保活 Safari / iOS / 飞书 iOS 用户手势
      const status: V2CopyImageStatus = await copyV2PngToClipboard(
        () => renderSvgToPngBlob(targetSvg).then((blob) => {
          if (blob && activeSvgRef.current === targetSvg) {
            readyBlobRef.current = { svg: targetSvg, blob };
          }
          return blob;
        }),
        prepared,
      );
      if (!mountedRef.current) return;
      if (status === 'copied') {
        reportOutcome('ok', '已复制 2 倍高清图，可直接粘贴发群', fromLightbox);
      } else if (status === 'denied') {
        reportOutcome('warn', '剪贴板写入未获授权，请点「保存高清图」下载 PNG', fromLightbox);
      } else if (status === 'unsupported') {
        reportOutcome('warn', '当前浏览器不支持直接复制图片，请点「保存高清图」下载 PNG', fromLightbox);
      } else {
        reportOutcome('warn', '复制图片未成功，请重试或改用「保存高清图」', fromLightbox);
      }
    } finally {
      actionLockRef.current = false;
      if (mountedRef.current) setExportBusy(null);
    }
  };

  /** again：等满还没确认时用户明确点了「仍要再发一次」，换新 op_id 再发一单 */
  const handleSendFeishu = async (fromLightbox = false, again = false): Promise<void> => {
    if (!canSendFeishu || !effectiveView || !renderedPoster || actionLockRef.current) return;
    const targetSvg = renderedPoster.svg;
    const filename = v2ReportFilename(effectiveView, renderedPoster.motifId);
    const digest: string = posterDigest(targetSvg);
    const { site, who } = pendingOps.scope();
    const scoped: boolean = Boolean(site && who);
    const prior: UsageReportDmPending | undefined = scoped
      ? dmPendingOf(site, who, Date.now()).find((e: UsageReportDmPending) => e.digest === digest)
      : undefined;
    if (prior && !(again && prior.unconfirmed)) {
      // 这张图已经有一单（别的页在上传、刷新前或别的页发的在等回执）或可能已发到：不新发，接着等原来那单
      reloadDmPending();
      if (prior.unconfirmed) reportOutcome('warn', DM_UNCONFIRMED_TEXT, fromLightbox, digest);
      return;
    }
    actionLockRef.current = true;
    setExportBusy('feishu-upload');
    setNotice(null);
    const opId: string = newOpId();
    let release: () => void = () => undefined;
    let posted = false;
    try {
      if (prior) await forgetDmPending(site, who, prior.opId);
      if (scoped) {
        // 先拿这张图的发送锁、再认领：从认领到有结果一直拿着。别的页抢不到就不发（这页存没存下记录都一样），
        // 跟着等的页也据此知道这页还在提交（POST 慢、查无此单时不替它收尾）
        const hold = await holdDmPicture({ site, who, digest });
        if (!hold.ok) {
          if (mountedRef.current) reportOutcome('warn', DM_BUSY_TEXT, fromLightbox, digest);
          return;
        }
        release = hold.release;
        const claim = await claimDmPending({ site, who, digest, opId, owner: DM_OWNER, at: Date.now() });
        reloadDmPending();
        if (!claim.ok) {
          if (mountedRef.current) reportOutcome('warn', DM_BUSY_TEXT, fromLightbox, digest);
          return;
        }
        // 认领存不进 localStorage 就不上传、不发，拿着发送锁也一样：锁只管到这一单有结果，放开后别的页、刷新后的这一页
        // 只认记录，认不出这张图发过，普通点一下又会再发一次
        if (!claim.stored) {
          await forgetDmPending(site, who, opId);
          reloadDmPending();
          if (mountedRef.current) reportOutcome('err', DM_NO_STORE_TEXT, fromLightbox, digest);
          return;
        }
      }
      const cached = readyBlobRef.current?.svg === targetSvg ? readyBlobRef.current.blob : null;
      const blob = cached ?? (await renderSvgToPngBlob(targetSvg));
      if (!blob) {
        if (scoped) await forgetDmPending(site, who, opId);
        reloadDmPending();
        if (mountedRef.current) reportOutcome('warn', '生成高清 PNG 没成功，请稍后重试', fromLightbox);
        return;
      }
      if (activeSvgRef.current === targetSvg) {
        readyBlobRef.current = { svg: targetSvg, blob };
      }
      const uploaded = await uploadPngParts(blob, filename, {
        start: uploadStart,
        part: uploadPart,
        done: uploadDone,
      });
      const req = buildUsageReportDmRequest(opId, uploaded);
      const sentAt: number = Date.now();
      if (scoped) {
        const confirmed = await confirmDmClaim(site, who, DM_OWNER, req, sentAt);
        if (!confirmed.mine) {
          // 上传期间这张图被别的页认领了（这页的认领过期以后）：这页不发，按钮跟着那一单
          await forgetDmPending(site, who, opId);
          reloadDmPending();
          return;
        }
        // 发件请求存不进 localStorage：同上，POST 前停
        if (!confirmed.stored) {
          await forgetDmPending(site, who, opId);
          reloadDmPending();
          if (mountedRef.current) reportOutcome('err', DM_NO_STORE_TEXT, fromLightbox, digest);
          return;
        }
      }
      posted = true;
      if (mountedRef.current) setExportBusy('feishu-wait');
      const run = async (): Promise<OpResult> => {
        const res: OpResult = await sendOp(req, qc);
        // POST 报 5xx、断连这类说不准网页服务收没收下：不当没发出去，按原 op_id 接着查回执
        return sendUncertain(res) ? resumeOp(qc, req, sentAt) : res;
      };
      if (scoped) {
        const entry: UsageReportDmPending = { site, who, digest, opId, owner: DM_OWNER, at: sentAt, req };
        const watching: Promise<void> = watchDm(entry, run, fromLightbox);
        reloadDmPending();
        await watching;
        return;
      }
      const res: OpResult = await run();
      if (!mountedRef.current) return;
      const outcome = formatUsageReportDmOutcome(res);
      reportOutcome(outcome.tone, outcome.text, fromLightbox, digest);
    } catch (err: unknown) {
      console.error('[UsageReportStudio] 发送战报到飞书失败:', err);
      // 上传没成功：放开认领，可以再点
      if (scoped && !posted) await forgetDmPending(site, who, opId);
      reloadDmPending();
      if (mountedRef.current) reportOutcome('err', errorText(err) || '上传战报图没成功，请稍后重试', fromLightbox, digest);
    } finally {
      // 有了结果（记录已经改好）才放开发送锁：别的页这时再看记录
      release();
      actionLockRef.current = false;
      if (mountedRef.current) setExportBusy(null);
    }
  };

  // 仅在没有任何缓存数据时才展示整块报错态；后台刷新出错保留当前画布
  if (reportQ.isError && !views) {
    return (
      <section className="ur-wrap" aria-label="用量战报">
        <div className="ur-head">
          <div className="ur-head-t">
            <h3>用量战报</h3>
            <span className="ur-meta">
              {MOTIF_CATALOG.motifs.filter((m) => !m.retired).length} 套视觉母题 · 飞书与网页共用
            </span>
          </div>
        </div>
        <div className="ur-empty">
          <p className="ur-empty-title">暂时没拿到战报数据</p>
          <p className="ur-empty-desc">暂时没读到服务端缓存的战报数据，下方用量明细仍可照常查看。</p>
          <Button variant="secondary" size="sm" onClick={() => void reportQ.refetch()}>
            <RefreshCw size={14} aria-hidden="true" />
            重新加载
          </Button>
        </div>
      </section>
    );
  }

  // 加载态（延迟 180ms 才露，命中缓存时不闪屏）
  if (reportQ.isLoading && !views) {
    return (
      <section className="ur-wrap" aria-label="用量战报" aria-busy="true">
        {showLoading ? (
          <div className="ur-skel">
            <div className="ur-skel-poster" />
            <div className="ur-skel-desk">
              <div className="ur-skel-line" />
              <div className="ur-skel-line" />
              <div className="ur-skel-line short" />
            </div>
          </div>
        ) : <div className="ur-skel-hold" />}
      </section>
    );
  }

  // 尚未收到 v2 视图缓存
  if (!views || !baseView || !effectiveView) {
    return (
      <section className="ur-wrap" aria-label="用量战报">
        <div className="ur-head">
          <div className="ur-head-t">
            <h3>用量战报</h3>
            <span className="ur-meta">每 15 分钟自动汇总 · 不含话题名与路径</span>
          </div>
        </div>
        <div className="ur-empty">
          <p className="ur-empty-title">战报还在准备中</p>
          <p className="ur-empty-desc">
            Covey 每 15 分钟自动汇总日报、7 天、30 天、90 天和全部战报，首次同步后这里会自动显示。
          </p>
          <Button variant="secondary" size="sm" onClick={() => void reportQ.refetch()}>
            <RefreshCw size={14} aria-hidden="true" />
            检查同步
          </Button>
        </div>
      </section>
    );
  }

  const alternateSwitch = (() => {
    if (hasHours) return null;
    if (effectiveTab === 'daily' && !dailyLive && views.daily_live.metrics.hours > 0) {
      return { label: '先看今日实时', onClick: () => handleSelectDailyLive(true) };
    }
    if (effectiveTab === 'daily' && dailyLive && views.daily.metrics.hours > 0) {
      return { label: '先看昨日收版', onClick: () => handleSelectDailyLive(false) };
    }
    const candidates: readonly { period: UsageReportV2Period; label: string; view: UsageReportV2View | undefined }[] = [
      { period: 'weekly_7d', label: '先看 7 天战报', view: views.weekly_7d },
      { period: 'rolling_30d', label: '先看 30 天战报', view: views.rolling_30d },
      { period: 'rolling_90d', label: '先看 90 天战报', view: views.rolling_90d },
      { period: 'all', label: '先看全部战报', view: views.all },
      { period: 'daily', label: '先看日报', view: views.daily.metrics.hours > 0 ? views.daily : views.daily_live },
    ];
    for (const cand of candidates) {
      if (cand.period === effectiveTab || !cand.view || cand.view.metrics.hours <= 0) continue;
      return {
        label: cand.label,
        onClick: () => {
          handleSelectPeriod(cand.period);
          if (cand.period === 'daily' && views.daily.metrics.hours <= 0 && views.daily_live.metrics.hours > 0) {
            setDailyLive(true);
          }
        },
      };
    }
    return null;
  })();

  const metaLine: string = formatPeriodMetaLine(baseView);
  const pinnedStoryKey: string | null = initialCard?.story ?? baseView.story ?? null;
  const storyChips = storyChipsOf(effectiveView, MOTIF_CATALOG, pinnedStoryKey);
  const activeStoryObj = effectiveView.story && effectiveView.story !== TITLES_STORY_KEY
    ? (effectiveView.stories?.find((s) => s.key === effectiveView.story) ?? null)
    : null;
  const activeStoryHeadline: string = activeStoryHeadlineOf(effectiveView);
  const activeStoryPos: number = effectiveView.story && storyChips.length > 1
    ? storyChips.findIndex((c) => c.key === effectiveView.story)
    : -1;
  const motifEntry = renderedPoster ? MOTIF_CATALOG.motifs.find((m) => m.id === renderedPoster.motifId) : undefined;
  const auxCoverageNote: string = (() => {
    const byStory = storyAuxNote(activeStoryObj);
    if (byStory) return byStory;
    for (const req of motifEntry?.requires ?? []) {
      const note = coverageAuxNote(effectiveView, req);
      if (note) return note;
    }
    return '';
  })();
  const storyChipButtons = storyChips.map((chip) => (
    <button
      key={chip.key}
      type="button"
      className="ur-story-chip"
      aria-pressed={chip.key === effectiveView.story}
      disabled={exportBusy !== null}
      data-story-key={chip.key}
      data-testid={`ur-story-chip-${chip.key}`}
      onClick={() => handleSelectStory(chip.key)}
    >
      {chip.label}
    </button>
  ));

  return (
    <section className="ur-wrap" aria-label="用量战报">
      {/* 第 1 组控件：顶栏与 5 档周期胶囊（日报含昨日收版/今日实时轻切｜7 天｜30 天｜90 天｜全部） */}
      <div className="ur-head">
        <div className="ur-head-t">
          <h3>用量战报</h3>
          <span className="ur-meta" data-testid="ur-period-meta">{metaLine}</span>
        </div>
        <div className="ur-period-bar">
          <Segmented<UsageReportV2Period>
            size="sm"
            label="切换战报周期"
            value={effectiveTab}
            onValueChange={handleSelectPeriod}
            items={periodItems}
            className="ur-period-seg"
          />
          {effectiveTab === 'daily' ? (
            <div className="ur-day-mode" role="group" aria-label="切换日报口径">
              <button
                type="button"
                className="ur-day-btn"
                aria-pressed={!dailyLive}
                onClick={() => handleSelectDailyLive(false)}
              >
                昨日收版
              </button>
              <button
                type="button"
                className="ur-day-btn"
                aria-pressed={dailyLive}
                onClick={() => handleSelectDailyLive(true)}
              >
                今日实时
              </button>
            </div>
          ) : null}
        </div>
      </div>

      {effectiveTab === 'daily' && dailyLive && baseView.fallback ? (
        <p className="ur-fallback-note" role="status">
          {baseView.fallback}
        </p>
      ) : null}

      {reportQ.isRefetchError ? (
        <p className="ur-refetch-err" role="status">
          后台刷新未更新，当前仍显示上次缓存的战报。
        </p>
      ) : null}

      {!hasHours ? (
        <div className="ur-empty">
          <p className="ur-empty-title">这一期还没有工时记录</p>
          <p className="ur-empty-desc">
            {effectiveTab === 'daily' && dailyLive
              ? '今天还没有累计工时，跑满 1 小时后会在这里实时更新。'
              : effectiveTab === 'daily'
                ? '最近还没有完整一天的工时记录，跑出记录后会自动生成战报。'
                : '这一段时间还没有工时记录，等跑出记录后会自动生成战报。'}
          </p>
          {alternateSwitch ? (
            <Button variant="secondary" size="sm" onClick={alternateSwitch.onClick}>
              {alternateSwitch.label}
            </Button>
          ) : null}
        </div>
      ) : !renderedPoster ? (
        <div className="ur-empty" role="alert">
          <p className="ur-empty-title">这张战报没画出来</p>
          <p className="ur-empty-desc">绘制模板时出错，点「换一张」试试其他模板。</p>
          <Button variant="secondary" size="sm" onClick={handleRerollCard}>
            <Dices size={14} aria-hidden="true" />
            换一张
          </Button>
        </div>
      ) : (
        <div className="ur-studio">
          {/* 第 2 组控件（左）：主图区 */}
          <div className="ur-stage-col">
            <div
              className="ur-stage"
              data-motif={renderedPoster.motifId}
              data-owner-hidden={hideName ? '1' : '0'}
            >
              <button
                type="button"
                className="ur-poster-btn"
                aria-label="点击查看大图"
                onClick={() => setZoomOpen(true)}
              >
                {svgUrl ? (
                  <img
                    src={svgUrl}
                    alt={`${baseView.label} · ${renderedPoster.motifName}`}
                    className="ur-poster-img"
                    width={V2_EXPORT_W}
                    height={V2_EXPORT_H}
                    decoding="async"
                  />
                ) : (
                  <span className="ur-poster-hold" />
                )}
              </button>
            </div>
            <div className="ur-stage-foot">
              <span className="ur-stage-meta">
                {renderedPoster.motifName}
                {renderedPoster.paletteName ? ` · ${renderedPoster.paletteName}` : ''}
                {auxCoverageNote ? ` · ${auxCoverageNote}` : ''}
                {` · ${V2_EXPORT_W} × ${V2_EXPORT_H}`}
              </span>
              <button
                type="button"
                className="ur-inline-btn"
                onClick={() => setZoomOpen(true)}
              >
                <Maximize2 size={13} aria-hidden="true" />
                查看大图
              </button>
            </div>
          </div>

          {/* 右侧工作区：当前看点提示 + 自选看点小签 + 主按钮组 + 自定义名字与隐私开关 */}
          <div className="ur-desk">
            {activeStoryHeadline || storyChips.length > 1 ? (
              <div className="ur-story-line" data-testid="ur-story-line">
                <div className="ur-story-head">
                  <span className="ur-story-tag">本张看点</span>
                  {activeStoryPos >= 0 ? (
                    <span className="ur-story-step">{`${activeStoryPos + 1} / ${storyChips.length}`}</span>
                  ) : null}
                  {auxCoverageNote ? (
                    <span className="ur-story-aux" data-testid="ur-story-aux">{auxCoverageNote}</span>
                  ) : null}
                </div>
                {activeStoryHeadline ? (
                  <p className="ur-story-title" data-testid="ur-story-title">{activeStoryHeadline}</p>
                ) : null}
                {storyChips.length > 1 ? (
                  desktop ? (
                    <div
                      ref={storyChipsRef}
                      className="ur-story-chips"
                      role="group"
                      aria-label="自选看点"
                      data-testid="ur-story-chips"
                    >
                      {storyChipButtons}
                    </div>
                  ) : (
                    <HScroll className="ur-story-scroll" label="自选看点">
                      <div
                        ref={storyChipsRef}
                        className="ur-story-chips"
                        data-testid="ur-story-chips"
                      >
                        {storyChipButtons}
                      </div>
                    </HScroll>
                  )
                ) : null}
              </div>
            ) : null}

            {/* 第 2 组控件（右）：操作按钮组（支持飞书时含发到飞书主钮，配保存/复制/上一张/换一张） */}
            <div className="ur-actions">
              <div className="ur-actions-row">
                {canSendFeishu ? (
                  <>
                    <Button
                      variant="brand"
                      size="lg"
                      disabled={feishuLocked}
                      onClick={() => void handleSendFeishu(false)}
                      className="ur-act-primary ur-act-feishu"
                      data-testid="ur-send-feishu"
                    >
                      <Send size={15} aria-hidden="true" />
                      {feishuLabel}
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={exportBusy !== null}
                      onClick={() => void handleSavePng(false)}
                      className="ur-act-save"
                    >
                      <Download size={15} aria-hidden="true" />
                      {exportBusy === 'save' ? '正在导出…' : '保存高清图'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={exportBusy !== null}
                      onClick={() => void handleCopyPng(false)}
                      className="ur-act-copy"
                    >
                      <Copy size={15} aria-hidden="true" />
                      {exportBusy === 'copy' ? '正在复制…' : '复制图片'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={!canGoPrev || exportBusy !== null}
                      onClick={handlePrevCard}
                      className="ur-act-prev"
                      data-testid="ur-prev-card"
                    >
                      <Undo2 size={15} aria-hidden="true" />
                      上一张
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={exportBusy !== null}
                      onClick={handleRerollCard}
                      className="ur-act-reroll"
                      data-testid="ur-reroll-card"
                    >
                      <Dices size={15} aria-hidden="true" />
                      换一张
                    </Button>
                  </>
                ) : (
                  <>
                    <Button
                      variant="brand"
                      size="lg"
                      disabled={exportBusy !== null}
                      onClick={() => void handleSavePng(false)}
                      className="ur-act-primary ur-act-save"
                    >
                      <Download size={15} aria-hidden="true" />
                      {exportBusy === 'save' ? '正在导出…' : '保存高清图'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={exportBusy !== null}
                      onClick={() => void handleCopyPng(false)}
                      className="ur-act-copy ur-act-wide"
                    >
                      <Copy size={15} aria-hidden="true" />
                      {exportBusy === 'copy' ? '正在复制…' : '复制图片'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={!canGoPrev || exportBusy !== null}
                      onClick={handlePrevCard}
                      className="ur-act-prev"
                      data-testid="ur-prev-card"
                    >
                      <Undo2 size={15} aria-hidden="true" />
                      上一张
                    </Button>
                    <Button
                      variant="secondary"
                      size="md"
                      disabled={exportBusy !== null}
                      onClick={handleRerollCard}
                      className="ur-act-reroll"
                      data-testid="ur-reroll-card"
                    >
                      <Dices size={15} aria-hidden="true" />
                      换一张
                    </Button>
                  </>
                )}
              </div>
              {shownNotice ? (
                <p
                  className={`ur-notice ${shownNotice.tone}`}
                  role={shownNotice.tone === 'err' ? 'alert' : 'status'}
                  aria-live="polite"
                  data-testid="ur-notice"
                >
                  {shownNotice.text}
                </p>
              ) : null}
              {canSendFeishu && dmForPoster?.unconfirmed ? (
                <p className="ur-notice warn" role="status" data-testid="ur-dm-unconfirmed">
                  {DM_UNCONFIRMED_TEXT}
                  <button
                    type="button"
                    className="ur-inline-btn"
                    disabled={exportBusy !== null}
                    onClick={() => void handleSendFeishu(false, true)}
                    data-testid="ur-dm-again"
                  >
                    仍要再发一次
                  </button>
                </p>
              ) : null}
            </div>

            {/* 第 3 组控件：署名与隐私偏好（自定义名字 + 隐藏姓名开关） */}
            <div className="ur-desk-foot">
              <div className="ur-name-field">
                <div className="ur-name-head">
                  <label className="ur-name-label" htmlFor="ur-custom-name-input">
                    自定义名字
                  </label>
                  {customName ? (
                    <button
                      type="button"
                      className="ur-inline-btn ur-name-clear"
                      disabled={hideName || exportBusy !== null}
                      onClick={handleClearCustomName}
                      data-testid="ur-custom-name-clear"
                    >
                      恢复默认
                    </button>
                  ) : null}
                </div>
                <Input
                  id="ur-custom-name-input"
                  type="text"
                  value={customName}
                  maxLength={MAX_SIGNATURE_LEN}
                  disabled={hideName || exportBusy !== null}
                  placeholder={hideName ? '已隐藏姓名' : (baseView.owner.name ? `默认：${baseView.owner.name}` : '输入想印在海报上的名字')}
                  autoComplete="off"
                  spellCheck={false}
                  data-testid="ur-custom-name"
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => handleCustomNameChange(e.target.value)}
                  onBlur={handleCustomNameBlur}
                />
                <span className="ur-name-desc">
                  {hideName
                    ? '已隐藏姓名，关闭下方开关后恢复显示'
                    : `留空用默认名，最多 ${MAX_SIGNATURE_LEN} 字，实时更新署名与私章`}
                </span>
              </div>

              <label className="ur-hide-toggle">
                <span className="ur-hide-copy">
                  <span className="ur-hide-label">隐藏姓名</span>
                  <span className="ur-hide-desc">开启后隐去海报中的名字与仓库名</span>
                </span>
                <Switch
                  checked={hideName}
                  disabled={exportBusy !== null}
                  onCheckedChange={setHideName}
                  aria-label="隐藏姓名"
                  data-testid="ur-hide-name"
                />
              </label>
            </div>
          </div>
        </div>
      )}

      {/* 全屏查看大图（复用 lightbox.css 与 ZoomStage，支持双击、捏合与滚轮缩放） */}
      <RouteCloseGuard open={zoomOpen} onClose={closeZoom} />
      <Dialog
        open={zoomOpen}
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key' && isDialogCoveredByHigherModal(zoomDlgRef.current)) {
            details.cancel();
            return;
          }
          closeZoom();
        }}
      >
        <DialogFullscreenContent
          ref={zoomDlgRef}
          initialFocus={zoomDlgRef}
          finalFocus={handleZoomFinalFocus}
          title={`用量战报 · ${renderedPoster?.motifName ?? ''}`}
          zLayer="viewer"
          className="lbx lbx-ur"
          aria-label="查看战报大图"
          data-testid="usage-report-lightbox"
          onClick={() => { if (!zoomed) closeZoom(); }}
        >
          <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
            <span className="lbx-note">
              {`用量战报 · ${renderedPoster?.motifName ?? ''}`}
            </span>
            <div className="lbx-ur-acts" role="toolbar" aria-label="战报大图操作">
              <button
                type="button"
                className="lbx-btn"
                data-testid="ur-lbx-zoom-out"
                aria-label="缩小"
                title="缩小（-）"
                disabled={!zoomed}
                onClick={() => zoomRef.current?.zoomBy(1 / 1.5)}
              >
                <ZoomOut aria-hidden="true" />
              </button>
              <button
                type="button"
                className="lbx-btn"
                data-testid="ur-lbx-zoom-in"
                aria-label="放大"
                title="放大（+）"
                disabled={zoomScale >= 4.95}
                onClick={() => zoomRef.current?.zoomBy(1.5)}
              >
                <ZoomIn aria-hidden="true" />
              </button>
              <button
                type="button"
                className="lbx-btn lbx-btn-txt lbx-ur-fit"
                data-testid="ur-lbx-reset"
                aria-label="复原"
                title="复原（0）"
                disabled={!zoomed}
                onClick={() => zoomRef.current?.reset()}
              >
                复原
              </button>
              {canSendFeishu ? (
                <button
                  type="button"
                  className="lbx-btn lbx-btn-txt lbx-ur-act"
                  data-testid="ur-lbx-feishu"
                  aria-label="发到飞书"
                  title="发到飞书"
                  disabled={!renderedPoster || feishuLocked}
                  onClick={() => void handleSendFeishu(true)}
                >
                  <Send aria-hidden="true" />
                  <span>{feishuLabel}</span>
                </button>
              ) : null}
              <button
                type="button"
                className="lbx-btn lbx-btn-txt lbx-ur-act"
                data-testid="ur-lbx-save"
                aria-label="保存高清图"
                title="保存高清图"
                disabled={!renderedPoster || exportBusy !== null}
                onClick={() => void handleSavePng(true)}
              >
                <Download aria-hidden="true" />
                <span>保存高清图</span>
              </button>
              <button
                type="button"
                className="lbx-btn lbx-btn-txt lbx-ur-act"
                data-testid="ur-lbx-copy"
                aria-label="复制图片"
                title="复制图片"
                disabled={!renderedPoster || exportBusy !== null}
                onClick={() => void handleCopyPng(true)}
              >
                <Copy aria-hidden="true" />
                <span>复制图片</span>
              </button>
            </div>
            <button
              type="button"
              className="lbx-btn lbx-ur-close"
              data-testid="ur-lbx-close"
              aria-label="关闭"
              title="关闭（Esc）"
              onClick={closeZoom}
            >
              <X aria-hidden="true" />
            </button>
          </div>
          {zoomUrl || svgUrl ? (
            <ZoomStage
              ref={zoomRef}
              src={zoomUrl ?? svgUrl ?? ''}
              alt={`${baseView.label}高清战报`}
              resetKey={`${viewKey}:${renderedPoster?.motifId ?? ''}:${effectiveView.draw.variant}:${hideName ? 1 : 0}:${effectiveView.owner.name}`}
              onZoomed={setZoomed}
              onScaleChange={setZoomScale}
              onBackdrop={closeZoom}
            />
          ) : (
            <div className="lbx-stage">
              <span className="lbx-gone">正在准备大图…</span>
            </div>
          )}
        </DialogFullscreenContent>
      </Dialog>
    </section>
  );
};
