/**
 * 网页工作台三合一对话分享弹层：
 * - 长图分享：纯前端 2x 高清 Canvas 渲染，支持深浅色、版宽、一键复制 PNG 与下载
 * - 飞书文档分享：通过 share_doc 直接生成飞书云文档并回传可分享链接，支持复制 Markdown 兜底
 * - 网页分享：一键生成只读在线链接（/share/:token，可设有效期与随时撤销），同时提供零依赖离线网页（.html）下载与预览
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Copy, Download, ExternalLink, EyeOff, FileText, Globe, Image as ImageIcon, RotateCcw, ShieldCheck, ShieldOff, Trash2, X } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { renderShareDocument, type ShareMeta } from '@shared/shareHtml';
import { createShare, deleteShare, fetchShares } from '@client/src/api/workbench';
import { newOpId } from '@client/src/hooks/use-workbench';
import { copyText } from '@client/src/lib/clipboard';
import { sendOp } from './sendOp';
import { renderLongImageWithLayout } from './longImage';
import {
  applyShareRedaction,
  extractShareBlocks,
  hitLongImageBlock,
  toggleRedactedBlock,
  toggleRestoredHit,
  type LongImageBlockRect,
  type SensitiveHitItem,
} from './shareRedact';
import {
  collectRoundImageIds,
  composeShareMarkdown,
  defaultShareTitle,
  roundSelectionSignature,
  roundsToBodyMarkdown,
  roundsToShareTurns,
  shareMarkdownHeader,
  utf8ByteLength,
  validateFeishuDoc,
  validateFeishuDocPrepared,
  validateWebShare,
  validateWebSharePrepared,
  type ShareRound,
} from './shareFormat';
import { LongImagePreview, idsKey, idsOf, longImageKey } from './sharePreview';
import { useBackgroundInert } from './bgInert';
import { portalRoot } from './useFloatingPop';
import './share.css';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Sheet } from './m/Sheet';
import './m/board-settings.css';

/** 妙搭下 CLIENT_BASE_PATH 为 /app/<appId>，自托管下为 /；拼分享链接时保留应用基准路径 */
const CLIENT_BASE = (process.env.CLIENT_BASE_PATH || '').replace(/\/+$/u, '');
const resolveShareUrl = (path: string): string => {
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return new URL(`${CLIENT_BASE}${cleanPath}`, window.location.origin).toString();
};

const TITLE_DEBOUNCE_MS = 280;
const FETCH_IMAGE_CONCURRENCY = 4;

export interface ShareModalProps {
  topicKey?: string;
  topicTitle?: string;
  subtitle?: string;
  allRounds: ShareRound[];
  initialRoundKey: string;
  onClose: () => void;
}

type ShareTab = 'image' | 'doc' | 'web';

/** 预览区里的一张长图：blob 地址和画它时的区块坐标（点按涂红按它算） */
interface PreviewPic {
  url: string;
  width: number;
  height: number;
  blocks: LongImageBlockRect[];
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error ?? new Error('图片读取失败'));
    reader.readAsDataURL(blob);
  });
}

async function fetchEmbeddedImages(rounds: ShareRound[], cache: Map<string, string>): Promise<Map<string, string>> {
  const ids = collectRoundImageIds(rounds, 9);
  const missing = ids.filter((id) => !cache.has(id));
  let cursor = 0;
  const worker = async (): Promise<void> => {
    while (cursor < missing.length) {
      const id = missing[cursor];
      cursor += 1;
      try {
        const res = await axiosForBackend({
          url: `/api/images/${encodeURIComponent(id)}`,
          params: { v: 'full' },
          method: 'GET',
          responseType: 'blob',
        });
        const dataUrl = await blobToDataUrl(res.data as Blob);
        if (dataUrl.startsWith('data:image/')) cache.set(id, dataUrl);
      } catch {
        // 单张图拉取失败时不阻断整份分享
      }
    }
  };
  if (missing.length) {
    await Promise.all(Array.from({ length: Math.min(FETCH_IMAGE_CONCURRENCY, missing.length) }, () => worker()));
  }
  const map = new Map<string, string>();
  for (const id of ids) {
    const hit = cache.get(id);
    if (hit) map.set(id, hit);
  }
  return map;
}

export const ShareModal: React.FC<ShareModalProps> = ({
  topicKey,
  topicTitle,
  subtitle = '',
  allRounds,
  initialRoundKey,
  onClose,
}) => {
  const qc = useQueryClient();
  // 手机上是统一的底部弹层（m/Sheet.tsx）：不再整屏 100vh 盖住，键盘开着也不落到键盘后面
  const desktop: boolean = useIsDesktop();
  useBackgroundInert(desktop);

  const [tab, setTab] = useState<ShareTab>('image');
  const [selectedKeys, setSelectedKeys] = useState<string[]>(() => [initialRoundKey]);
  const [pickingRounds, setPickingRounds] = useState<boolean>(false);

  const selectedRounds = useMemo(() => {
    const set = new Set(selectedKeys);
    const list = allRounds.filter((r) => set.has(r.key));
    return list.length ? list : allRounds.filter((r) => r.key === initialRoundKey);
  }, [allRounds, selectedKeys, initialRoundKey]);

  const selectedSig = useMemo(() => roundSelectionSignature(selectedRounds), [selectedRounds]);

  const [title, setTitle] = useState<string>(() => defaultShareTitle(topicTitle, selectedRounds));
  const [debouncedTitle, setDebouncedTitle] = useState<string>(title);
  const composingRef = useRef<boolean>(false);
  const debounceTimerRef = useRef<number | undefined>(undefined);

  const scheduleTitleSync = useCallback((next: string): void => {
    if (debounceTimerRef.current !== undefined) window.clearTimeout(debounceTimerRef.current);
    debounceTimerRef.current = window.setTimeout(() => {
      debounceTimerRef.current = undefined;
      if (!composingRef.current) setDebouncedTitle(next);
    }, TITLE_DEBOUNCE_MS);
  }, []);

  useEffect(() => () => {
    if (debounceTimerRef.current !== undefined) window.clearTimeout(debounceTimerRef.current);
  }, []);

  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    typeof document !== 'undefined' && document.querySelector('.cv')?.classList.contains('light') ? 'light' : 'dark',
  );
  const [imgWidth, setImgWidth] = useState<number>(740);
  const [imgBlob, setImgBlob] = useState<Blob | null>(null);
  // 屏幕上的那张和画好了、还在后面加载的下一张：下一张加载解码好才换上，换图前后预览区一直有一张完整的图
  const [shownPic, setShownPic] = useState<PreviewPic | null>(null);
  const [nextPic, setNextPic] = useState<PreviewPic | null>(null);
  const [imgBusy, setImgBusy] = useState<boolean>(false);
  const [autoRedact, setAutoRedact] = useState<boolean>(true);
  const [redactedBlocks, setRedactedBlocks] = useState<Set<string>>(() => new Set());
  const [restoredHits, setRestoredHits] = useState<Set<string>>(() => new Set());
  const [pickingHits, setPickingHits] = useState<boolean>(false);
  const [pickingRedactBlocks, setPickingRedactBlocks] = useState<boolean>(false);

  const imageCacheRef = useRef<Map<string, string>>(new Map());
  const mountedRef = useRef<boolean>(true);
  const [preview] = useState<LongImagePreview>(() => new LongImagePreview());

  const [docBusy, setDocBusy] = useState<boolean>(false);
  const [docResult, setDocResult] = useState<{ url: string; title: string } | null>(null);

  const [expiresDays, setExpiresDays] = useState<number>(7);
  const [webBusy, setWebBusy] = useState<boolean>(false);
  const [webResult, setWebResult] = useState<{ url: string; token: string } | null>(null);
  const [webPayloadError, setWebPayloadError] = useState<string>('');
  const [historyOpen, setHistoryOpen] = useState<boolean>(false);
  const [history, setHistory] = useState<ShareMeta[]>([]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      preview.close();
    };
  }, [preview]);

  // 父组件每次轮询都传一个新的 onClose：走 ref，Esc 监听只挂一次
  const onCloseRef = useRef<() => void>(onClose);
  onCloseRef.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onCloseRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // 按选中轮次预计算正文与 turns 体积，打字改标题仅按防抖标题做 O(1) 增量校验，绝不每敲一字整份重算
  const roundsBody = useMemo(() => roundsToBodyMarkdown(selectedRounds), [selectedRounds]);
  const roundsBodyBytes = useMemo(() => utf8ByteLength(roundsBody), [roundsBody]);
  const shareTurns = useMemo(() => roundsToShareTurns(selectedRounds), [selectedRounds]);
  const shareBlocks = useMemo(() => extractShareBlocks(shareTurns), [shareTurns]);
  const validBlockIds = useMemo(() => new Set(shareBlocks.map((b) => b.id)), [shareBlocks]);
  // 背景轮询每次都给新的 allRounds，上面几个都会换新对象；涂红和还原先折成字符串，内容没变时集合对象也不换
  const redactedKey = useMemo(() => idsKey(redactedBlocks, validBlockIds), [redactedBlocks, validBlockIds]);
  const activeRedactedBlocks = useMemo(() => idsOf(redactedKey), [redactedKey]);
  const redactedTurnsRes = useMemo(
    () => applyShareRedaction(
      { title: '', subtitle, turns: shareTurns, theme },
      { autoRedact, redactedBlockIds: activeRedactedBlocks, restoredHitIds: restoredHits },
    ),
    [subtitle, shareTurns, theme, autoRedact, activeRedactedBlocks, restoredHits],
  );
  const titleRedactRes = useMemo(
    () => applyShareRedaction(
      { title: debouncedTitle, turns: [] },
      { autoRedact, redactedBlockIds: new Set<string>(), restoredHitIds: restoredHits },
    ),
    [debouncedTitle, autoRedact, restoredHits],
  );
  const sensitiveHits: SensitiveHitItem[] = useMemo(
    () => [...titleRedactRes.hits, ...redactedTurnsRes.hits],
    [titleRedactRes.hits, redactedTurnsRes.hits],
  );
  const restoredKey = useMemo(
    () => idsKey(restoredHits, new Set(sensitiveHits.map((h) => h.id))),
    [restoredHits, sensitiveHits],
  );
  const activeRestoredHits = useMemo(() => idsOf(restoredKey), [restoredKey]);
  const autoHitCount = sensitiveHits.length;
  const restoredHitCount = activeRestoredHits.size;
  const activeAutoHitCount = autoRedact ? Math.max(0, autoHitCount - restoredHitCount) : 0;
  const manualBlockCount = redactedTurnsRes.manualBlockCount;
  const shareTurnsJsonBytes = useMemo(
    () => utf8ByteLength(JSON.stringify(redactedTurnsRes.doc.turns)),
    [redactedTurnsRes.doc.turns],
  );
  const imageCount = useMemo(() => collectRoundImageIds(selectedRounds, 9).length, [selectedRounds]);
  const approxMarkdownChars = useMemo(
    () => shareMarkdownHeader(debouncedTitle, subtitle).length + (roundsBody ? 2 + roundsBody.length + 1 : 1),
    [debouncedTitle, subtitle, roundsBody],
  );
  const docCheck = useMemo(
    () => validateFeishuDocPrepared(debouncedTitle, subtitle, roundsBodyBytes, roundsBody.length > 0),
    [debouncedTitle, subtitle, roundsBodyBytes, roundsBody.length],
  );
  const webPreCheck = useMemo(
    () => validateWebSharePrepared({
      title: debouncedTitle,
      subtitle,
      turnsCount: redactedTurnsRes.doc.turns.length,
      turnsJsonBytes: shareTurnsJsonBytes,
      theme,
      expiresAt: expiresDays > 0 ? Math.floor(Date.now() / 1000) + expiresDays * 86400 : null,
    }),
    [debouncedTitle, subtitle, redactedTurnsRes.doc.turns.length, shareTurnsJsonBytes, theme, expiresDays],
  );

  useEffect(() => {
    setWebPayloadError('');
  }, [selectedSig, debouncedTitle, theme, expiresDays, autoRedact, redactedKey, restoredKey]);

  // 长图只按内容指纹重画（sharePreview.ts）：指纹里已经有下面用到的轮次、标题、主题、版宽和脱敏设置，
  // 所以依赖只写它；背景轮询换了对象、内容没变时指纹不变，长图一次都不重画。按序号丢弃晚到的旧结果，复用已拉取的内嵌图片
  const imageKey: string = longImageKey({
    rounds: selectedSig,
    title: debouncedTitle,
    subtitle,
    theme,
    width: imgWidth,
    autoRedact,
    redacted: redactedKey,
    restored: restoredKey,
  });
  useEffect(() => {
    if (tab !== 'image') return;
    const seq: number = preview.ask(imageKey);
    if (!seq) return;
    const rounds: ShareRound[] = selectedRounds;
    const redact = { auto: autoRedact, redactedBlocks: activeRedactedBlocks, restoredHitIds: activeRestoredHits };
    setImgBusy(true);
    void (async (): Promise<void> => {
      try {
        const dataUrls = await fetchEmbeddedImages(rounds, imageCacheRef.current);
        if (!preview.latest(seq)) return;
        const rendered = await renderLongImageWithLayout(
          { title: debouncedTitle, subtitle, turns: roundsToShareTurns(rounds, dataUrls), theme },
          { width: imgWidth, theme, redact },
        );
        if (!preview.latest(seq)) return;
        const nextUrl: string = URL.createObjectURL(rendered.blob);
        preview.stage(nextUrl);
        setImgBlob(rendered.blob);
        setNextPic({ url: nextUrl, width: rendered.width, height: rendered.height, blocks: rendered.blocks });
      } catch (e: unknown) {
        preview.failed(seq);
        if (preview.latest(seq)) toast.error(e instanceof Error ? e.message : '长图生成失败');
      } finally {
        if (preview.latest(seq)) setImgBusy(false);
      }
    })();
  }, [tab, imageKey, preview]);

  // 下一张加载、解码好了才换上；换上以后（下面的 effect，页面已经不再显示旧图）才放掉之前几张的地址
  const promote = (pic: PreviewPic): void => {
    setShownPic(pic);
    setNextPic((cur) => (cur === pic ? null : cur));
  };
  useEffect(() => {
    if (shownPic) preview.showing(shownPic.url);
  }, [shownPic, preview]);
  // 预览区的图：第一张是屏幕上看得到的，第二张是叠在它后面、还看不见的下一张
  const pics: PreviewPic[] = [shownPic, nextPic].filter((pic): pic is PreviewPic => pic !== null);
  const visiblePic: PreviewPic | null = pics[0] ?? null;

  const loadShareHistory = useCallback(async (): Promise<void> => {
    try {
      const rows = await fetchShares();
      if (mountedRef.current) setHistory(rows);
    } catch {
      // 忽略拉取失败
    }
  }, []);

  useEffect(() => {
    if (tab === 'web' && historyOpen) void loadShareHistory();
  }, [tab, historyOpen, loadShareHistory]);

  const copyLongImage = async (): Promise<void> => {
    if (!imgBlob) return;
    try {
      const CItem = (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem;
      if (navigator.clipboard?.write && CItem) {
        await navigator.clipboard.write([new CItem({ 'image/png': imgBlob })]);
        toast.success('长图已复制到剪贴板，可直接粘贴到飞书');
        return;
      }
      toast.message('当前浏览器不支持直接复制图片，已为你改为下载 PNG');
      downloadLongImage();
    } catch {
      toast.message('剪贴板写入受限，已改为下载 PNG');
      downloadLongImage();
    }
  };

  const downloadLongImage = (): void => {
    if (!imgBlob) return;
    const url = URL.createObjectURL(imgBlob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(title || 'covey-share').replace(/[^\w\u4e00-\u9fa5-]+/gu, '_').slice(0, 40)}.png`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
  };

  const exportFeishuDoc = async (): Promise<void> => {
    if (docBusy) return;
    const fullMarkdown: string = composeShareMarkdown(title, subtitle, roundsBody);
    const liveDocCheck = validateFeishuDoc(fullMarkdown);
    if (!liveDocCheck.ok) {
      toast.error(liveDocCheck.error);
      return;
    }
    setDocBusy(true);
    try {
      const res = await sendOp(
        { op_id: newOpId(), kind: 'share_doc', ...(topicKey ? { topic_key: topicKey } : {}), payload: { title, markdown: fullMarkdown } },
        qc,
        undefined,
        undefined,
        90_000,
      );
      if (res.phase === 'done' && res.data && 'url' in res.data) {
        setDocResult({ url: res.data.url, title: res.data.title || title });
        toast.success('飞书文档已生成');
      } else {
        toast.error(res.message || '导出飞书文档失败，可先复制 Markdown');
      }
    } finally {
      if (mountedRef.current) setDocBusy(false);
    }
  };

  const buildOnlineWebShare = async (): Promise<void> => {
    if (webBusy) return;
    const livePreCheck = validateWebSharePrepared({
      title,
      subtitle,
      turnsCount: redactedTurnsRes.doc.turns.length,
      turnsJsonBytes: shareTurnsJsonBytes,
      theme,
      expiresAt: expiresDays > 0 ? Math.floor(Date.now() / 1000) + expiresDays * 86400 : null,
    });
    if (!livePreCheck.ok) {
      toast.error(livePreCheck.error);
      return;
    }
    setWebBusy(true);
    setWebPayloadError('');
    try {
      const dataUrls = await fetchEmbeddedImages(selectedRounds, imageCacheRef.current);
      const rawTurns = roundsToShareTurns(selectedRounds, dataUrls);
      const redactedDoc = applyShareRedaction(
        { title, subtitle, turns: rawTurns, theme },
        { autoRedact, redactedBlockIds: activeRedactedBlocks, restoredHitIds: activeRestoredHits },
      ).doc;
      const fullCheck = validateWebShare({
        title: redactedDoc.title,
        subtitle: redactedDoc.subtitle,
        turns: redactedDoc.turns,
        theme,
        expiresAt: expiresDays > 0 ? Math.floor(Date.now() / 1000) + expiresDays * 86400 : null,
      });
      if (!fullCheck.ok) {
        setWebPayloadError(fullCheck.error);
        toast.error(fullCheck.error);
        return;
      }
      const created = await createShare({
        title: redactedDoc.title,
        subtitle: redactedDoc.subtitle,
        turns: redactedDoc.turns,
        expires_days: expiresDays,
        theme,
      });
      const fullUrl = resolveShareUrl(created.url);
      if (mountedRef.current) setWebResult({ url: fullUrl, token: created.token });
      toast.success('网页分享链接已生成');
      if (historyOpen) void loadShareHistory();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : '生成网页分享链接失败');
    } finally {
      if (mountedRef.current) setWebBusy(false);
    }
  };

  const downloadOfflineHtml = async (previewOnly = false): Promise<void> => {
    const dataUrls = await fetchEmbeddedImages(selectedRounds, imageCacheRef.current);
    const rawTurns = roundsToShareTurns(selectedRounds, dataUrls);
    const redactedDoc = applyShareRedaction(
      { title, subtitle, turns: rawTurns, theme },
      { autoRedact, redactedBlockIds: activeRedactedBlocks, restoredHitIds: activeRestoredHits },
    ).doc;
    const html = renderShareDocument({
      title: redactedDoc.title,
      subtitle: redactedDoc.subtitle,
      turns: redactedDoc.turns,
      createdAt: Math.floor(Date.now() / 1000),
      theme,
    });
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    if (previewOnly) {
      window.open(url, '_blank', 'noopener');
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      return;
    }
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(title || 'covey-share').replace(/[^\w\u4e00-\u9fa5-]+/gu, '_').slice(0, 40)}.html`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast.success('离线网页（.html）已下载，发给同事双击即可打开');
  };

  const onToggleBlockRedact = (blockId: string): void => {
    setRedactedBlocks((prev) => toggleRedactedBlock(prev, blockId));
  };

  const onToggleHitRestore = (hitId: string): void => {
    setRestoredHits((prev) => toggleRestoredHit(prev, hitId));
  };

  const onPreviewStageClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    if (!visiblePic || (e.target as HTMLElement).closest('button')) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const lx = ((e.clientX - rect.left) / rect.width) * visiblePic.width;
    const ly = ((e.clientY - rect.top) / rect.height) * visiblePic.height;
    const hit = hitLongImageBlock(visiblePic.blocks, lx, ly);
    if (hit) onToggleBlockRedact(hit.id);
  };

  const toggleRound = (key: string): void => {
    setSelectedKeys((prev) => {
      if (prev.includes(key)) return prev.length > 1 ? prev.filter((k) => k !== key) : prev;
      return [...prev, key];
    });
  };

  const removeShare = async (token: string): Promise<void> => {
    try {
      await deleteShare(token);
      setHistory((prev) => prev.filter((x) => x.token !== token));
      if (webResult?.token === token) setWebResult(null);
      toast.success('已撤销该网页分享链接');
    } catch {
      toast.error('撤销失败，请稍后重试');
    }
  };

  const webError = !webPreCheck.ok ? webPreCheck.error : webPayloadError;

  const tabs = (
    <div className="shm-tabs" role="tablist">
      <button type="button" role="tab" aria-selected={tab === 'image'} className={`shm-tab${tab === 'image' ? ' on' : ''}`} onClick={() => setTab('image')}>
        <ImageIcon /> 长图
      </button>
      <button type="button" role="tab" aria-selected={tab === 'doc'} className={`shm-tab${tab === 'doc' ? ' on' : ''}`} onClick={() => setTab('doc')}>
        <FileText /> 飞书文档
      </button>
      <button type="button" role="tab" aria-selected={tab === 'web'} className={`shm-tab${tab === 'web' ? ' on' : ''}`} onClick={() => setTab('web')}>
        <Globe /> 网页
      </button>
    </div>
  );
  const body = (
    <div className="shm-body">
      <div className="shm-field">
        <label className="shm-label" htmlFor="shm-title">分享标题</label>
        <input
          id="shm-title"
          className="shm-in"
          value={title}
          maxLength={100}
          onCompositionStart={() => {
            composingRef.current = true;
          }}
          onCompositionEnd={(e) => {
            composingRef.current = false;
            scheduleTitleSync(e.currentTarget.value);
          }}
          onChange={(e) => {
            const v = e.target.value;
            setTitle(v);
            if (!composingRef.current) scheduleTitleSync(v);
          }}
        />
      </div>

      <div className="shm-scope">
        <div className="shm-scope-top">
          <span>已选 {selectedRounds.length} 轮 · 约 {approxMarkdownChars} 字{imageCount ? ` · ${imageCount} 张图` : ''}</span>
          <div className="shm-opts">
            {allRounds.length > 1 ? (
              <>
                <button type="button" className="shm-link-btn" onClick={() => setSelectedKeys([initialRoundKey])}>仅当前轮</button>
                <button type="button" className="shm-link-btn" onClick={() => setSelectedKeys(allRounds.map((r) => r.key))}>全选（{allRounds.length}）</button>
                <button type="button" className="shm-link-btn" onClick={() => setPickingRounds((v) => !v)}>
                  {pickingRounds ? '收起勾选' : '自选轮次'}
                </button>
              </>
            ) : null}
          </div>
        </div>
        {pickingRounds ? (
          <div className="shm-picks">
            {allRounds.map((r, idx) => {
              const preview = (r.owner[0]?.body || r.agent?.body || '（无正文）').replace(/\s+/gu, ' ').slice(0, 64);
              return (
                <label key={r.key} className="shm-pick">
                  <input type="checkbox" checked={selectedKeys.includes(r.key)} onChange={() => toggleRound(r.key)} />
                  <span>第 {idx + 1} 轮：{preview}</span>
                </label>
              );
            })}
          </div>
        ) : null}
      </div>

      {tab === 'image' || tab === 'web' ? (
        <div className="shm-privacy-wrap">
          <div className={`shm-privacy${!autoRedact && autoHitCount > 0 ? ' is-raw' : ''}`} data-testid="share-privacy-bar">
            <div className="shm-privacy-info">
              {autoRedact ? <ShieldCheck aria-hidden="true" /> : <ShieldOff aria-hidden="true" />}
              <span>
                {autoRedact
                  ? (autoHitCount > 0
                      ? (restoredHitCount > 0
                          ? `已自动脱敏 ${activeAutoHitCount} 处（已还原 ${restoredHitCount} 处）`
                          : `已自动脱敏 ${autoHitCount} 处敏感信息`)
                      : '已开启本地隐私脱敏（未检出敏感词）')
                  : (autoHitCount > 0 ? `已还原原文（含 ${autoHitCount} 处敏感信息）` : '已关闭自动脱敏')}
                {manualBlockCount > 0 ? ` · 手动涂红 ${manualBlockCount} 块` : ''}
              </span>
            </div>
            <div className="shm-privacy-acts">
              {autoRedact && autoHitCount > 0 ? (
                <button
                  type="button"
                  className="shm-link-btn"
                  data-testid="share-redact-hits-toggle"
                  onClick={() => setPickingHits((v) => !v)}
                >
                  {pickingHits ? '收起明细' : '单条核对'}
                </button>
              ) : null}
              <button
                type="button"
                className="shm-opt"
                data-testid="share-redact-toggle"
                onClick={() => setAutoRedact((v) => !v)}
              >
                {autoRedact ? <><RotateCcw aria-hidden="true" /> 还原原文</> : <><ShieldCheck aria-hidden="true" /> 重新脱敏</>}
              </button>
              {manualBlockCount > 0 ? (
                <button
                  type="button"
                  className="shm-link-btn"
                  data-testid="share-redact-clear"
                  onClick={() => setRedactedBlocks(new Set())}
                >
                  清除涂红
                </button>
              ) : null}
            </div>
          </div>
          {autoRedact && autoHitCount > 0 && pickingHits ? (
            <div className="shm-hits" data-testid="share-redact-hits-list">
              <div className="shm-hits-head">
                <span className="shm-note">误伤条目可单条放行还原，其余继续保持脱敏</span>
                {restoredHitCount > 0 ? (
                  <button
                    type="button"
                    className="shm-link-btn"
                    data-testid="share-redact-hits-reset"
                    onClick={() => setRestoredHits(new Set())}
                  >
                    全部重新脱敏
                  </button>
                ) : null}
              </div>
              <div className="shm-list">
                {sensitiveHits.map((h) => (
                  <div key={h.id} className={`shm-row shm-hit-row${h.restored ? ' is-restored' : ''}`}>
                    <div className="shm-row-main">
                      <div className="shm-row-title">
                        <span>{h.ruleLabel}</span>
                        <span className="shm-hit-where">{h.where}</span>
                      </div>
                      <div className="shm-row-sub shm-hit-raw">{h.preview}</div>
                    </div>
                    <button
                      type="button"
                      className={`short shm-opt shm-hit-act${h.restored ? ' on' : ''}`}
                      data-testid="share-redact-hit-item"
                      aria-pressed={h.restored}
                      onClick={() => onToggleHitRestore(h.id)}
                    >
                      {h.restored ? '恢复脱敏' : '还原此条'}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {tab === 'image' ? (
        <>
          <div className="shm-opts">
            <button type="button" className={`shm-opt${theme === 'light' ? ' on' : ''}`} onClick={() => setTheme('light')}>浅色版</button>
            <button type="button" className={`shm-opt${theme === 'dark' ? ' on' : ''}`} onClick={() => setTheme('dark')}>深色版</button>
            <button type="button" className={`shm-opt${imgWidth === 740 ? ' on' : ''}`} onClick={() => setImgWidth(740)}>电脑宽图</button>
            <button type="button" className={`shm-opt${imgWidth === 420 ? ' on' : ''}`} onClick={() => setImgWidth(420)}>手机竖图</button>
            <span className="shm-note shm-redact-tip">点按预览区块可手动涂红或复原</span>
          </div>
          {/* 重画时旧图一直留着，只在角上标一句“正在更新”：预览区不换成占位文字，高度和滚动位置都不动 */}
          <div className="shm-preview-box">
            <div className="shm-preview" aria-busy={imgBusy}>
              {visiblePic ? (
                <div className="shm-stage" onClick={onPreviewStageClick} data-testid="share-image-stage">
                  {/* 按地址做 key：换上新图时它那个 img 原样留下、不重新加载，旧的直接撤掉 */}
                  {pics.map((pic, i) => (
                    <img
                      key={pic.url}
                      src={pic.url}
                      alt={i === 0 ? '对话长图预览' : ''}
                      aria-hidden={i > 0 ? true : undefined}
                      className={i > 0 ? 'shm-img-next' : undefined}
                      onLoad={pic === nextPic ? (e) => {
                        // 解码失败也换上，让破图露出来，不卡在旧图上
                        void e.currentTarget.decode().catch(() => undefined).then(() => promote(pic));
                      } : undefined}
                      onError={pic === nextPic ? () => promote(pic) : undefined}
                    />
                  ))}
                  {visiblePic.blocks.map((b) => (
                    <button
                      key={b.id}
                      type="button"
                      className={`shm-hit${b.redacted ? ' on' : ''}`}
                      data-testid="share-redact-hit"
                      data-block-id={b.id}
                      aria-pressed={b.redacted}
                      aria-label={b.redacted ? `取消涂红${b.label}` : `涂红${b.label}`}
                      title={b.redacted ? `点按取消涂红（${b.label}）` : `点按手动涂红（${b.label}）`}
                      style={{
                        left: `${(b.x / visiblePic.width) * 100}%`,
                        top: `${(b.y / visiblePic.height) * 100}%`,
                        width: `${(b.w / visiblePic.width) * 100}%`,
                        height: `${(b.h / visiblePic.height) * 100}%`,
                      }}
                      onClick={() => onToggleBlockRedact(b.id)}
                    />
                  ))}
                </div>
              ) : imgBusy ? (
                <p className="shm-note shm-preview-wait">正在渲染高清长图…</p>
              ) : null}
            </div>
            {imgBusy && visiblePic ? <span className="shm-preview-busy" role="status">正在更新长图…</span> : null}
          </div>
        </>
      ) : null}

      {tab === 'doc' ? (
        <>
          <p className="shm-note">将选中轮次的完整 Markdown 导入你飞书云空间的「Covey 分享文档」目录，生成后可直接打开或复制链接转发给同事。</p>
          {!docCheck.ok ? <div className="shm-warn" role="alert">{docCheck.error}</div> : null}
          {docResult ? (
            <div className="shm-res">
              <div className="shm-row-title">{docResult.title}</div>
              <div className="shm-url">{docResult.url}</div>
              <div className="shm-opts">
                <a className="shm-btn pri" href={docResult.url} target="_blank" rel="noopener noreferrer">
                  <ExternalLink /> 打开飞书文档
                </a>
                <button type="button" className="shm-btn" onClick={() => void copyText(docResult.url, { readonly: true }).then((ok) => ok && toast.success('链接已复制'))}>
                  <Copy /> 复制链接
                </button>
              </div>
            </div>
          ) : null}
        </>
      ) : null}

      {tab === 'web' ? (
        <>
          <div className="shm-opts">
            <span className="shm-note">在线链接有效期：</span>
            {[7, 30, 0].map((d) => (
              <button key={d} type="button" className={`shm-opt${expiresDays === d ? ' on' : ''}`} onClick={() => setExpiresDays(d)}>
                {d === 0 ? '长期有效' : `${d} 天`}
              </button>
            ))}
            <button type="button" className={`shm-opt${theme === 'light' ? ' on' : ''}`} onClick={() => setTheme('light')}>默认浅色</button>
            <button type="button" className={`shm-opt${theme === 'dark' ? ' on' : ''}`} onClick={() => setTheme('dark')}>默认深色</button>
          </div>
          <p className="shm-note">
            在线链接与离线网页均同步应用上方隐私脱敏与涂红设置，仅包含勾选对话快照，不暴露工作台其它话题。若当前妙搭应用可见范围设为仅自己可见，发给外部同事建议使用下方「下载离线网页（.html）」，双击即可完整浏览。
          </p>
          {shareBlocks.length > 0 ? (
            <div className="shm-web-redact">
              <button
                type="button"
                className="shm-link-btn"
                data-testid="share-web-redact-toggle"
                onClick={() => setPickingRedactBlocks((v) => !v)}
              >
                {pickingRedactBlocks
                  ? '收起逐块涂红清单'
                  : `按区块手动涂红（共 ${shareBlocks.length} 块${manualBlockCount > 0 ? `，已涂红 ${manualBlockCount} 块` : ''}）`}
              </button>
              {pickingRedactBlocks ? (
                <div className="shm-list" style={{ marginTop: 8 }}>
                  {shareBlocks.map((b) => {
                    const on = activeRedactedBlocks.has(b.id);
                    return (
                      <button
                        key={b.id}
                        type="button"
                        className={`shm-row shm-blk-row${on ? ' is-redacted' : ''}`}
                        data-testid="share-web-redact-block"
                        aria-pressed={on}
                        onClick={() => onToggleBlockRedact(b.id)}
                      >
                        <div className="shm-row-main">
                          <div className="shm-row-title">{b.label}</div>
                          <div className="shm-row-sub">{b.preview}</div>
                        </div>
                        <span className={`short shm-blk-state${on ? ' on' : ''}`}>
                          <EyeOff aria-hidden="true" />
                          {on ? '已涂红' : '涂红'}
                        </span>
                      </button>
                    );
                  })}
                </div>
              ) : null}
            </div>
          ) : null}
          {webError ? <div className="shm-warn" role="alert">{webError}</div> : null}
          {webResult ? (
            <div className="shm-res">
              <div className="shm-url">{webResult.url}</div>
              <div className="shm-opts">
                <button type="button" className="shm-btn pri" onClick={() => void copyText(webResult.url, { readonly: true }).then((ok) => ok && toast.success('网页分享链接已复制'))}>
                  <Copy /> 复制链接
                </button>
                <a className="shm-btn" href={webResult.url} target="_blank" rel="noopener noreferrer">
                  <ExternalLink /> 打开预览
                </a>
                <button type="button" className="shm-btn" onClick={() => void removeShare(webResult.token)}>
                  <Trash2 /> 撤销链接
                </button>
              </div>
            </div>
          ) : null}
          <div>
            <button type="button" className="shm-link-btn" onClick={() => setHistoryOpen((v) => !v)}>
              {historyOpen ? '收起已生成的在线分享' : '查看或撤销已生成的在线分享'}
            </button>
            {historyOpen ? (
              <div className="shm-list" style={{ marginTop: 8 }}>
                {history.length ? history.map((item) => {
                  const full = resolveShareUrl(item.url);
                  return (
                    <div key={item.token} className="shm-row" style={{ cursor: 'default' }}>
                      <div className="shm-row-main">
                        <div className="shm-row-title">{item.title}</div>
                        <div className="shm-row-sub">{item.turns_count} 条记录 · {item.expires_at ? '定时过期' : '长期有效'}</div>
                      </div>
                      <button type="button" className="shm-btn" onClick={() => void copyText(full, { readonly: true }).then((ok) => ok && toast.success('链接已复制'))}>
                        <Copy />
                      </button>
                      <button type="button" className="shm-btn" onClick={() => void removeShare(item.token)} aria-label="撤销">
                        <Trash2 />
                      </button>
                    </div>
                  );
                }) : <p className="shm-note">还没有在用的在线分享链接，点上方按钮就能生成。</p>}
              </div>
            ) : null}
          </div>
        </>
      ) : null}
    </div>
  );
  /** 这一页签的几个按钮：最后一个是主按钮。电脑上照原样主按钮在右；手机上倒过来，主按钮在最左（右下角可能有平台浮标） */
  const acts: { key: string; node: React.ReactNode }[] = tab === 'image' ? [
    { key: 'png', node: <button type="button" className="shm-btn" disabled={!imgBlob || imgBusy} onClick={downloadLongImage}><Download /> 下载 PNG</button> },
    { key: 'copy', node: <button type="button" className="shm-btn pri" disabled={!imgBlob || imgBusy} onClick={() => void copyLongImage()}><Check /> 复制长图</button> },
  ] : tab === 'doc' ? [
    { key: 'md', node: <button type="button" className="shm-btn" onClick={() => void copyText(composeShareMarkdown(title, subtitle, roundsBody), { readonly: true }).then((ok) => ok && toast.success('Markdown 已复制'))}><Copy /> 复制 Markdown</button> },
    { key: 'doc', node: <button type="button" className="shm-btn pri" disabled={docBusy || !docCheck.ok} onClick={() => void exportFeishuDoc()}><FileText /> {docBusy ? '生成中…' : docResult ? '重新生成飞书文档' : '生成飞书文档'}</button> },
  ] : [
    { key: 'see', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(true)}><ExternalLink /> 预览网页</button> },
    { key: 'html', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(false)}><Download /> 下载离线网页 (.html)</button> },
    { key: 'web', node: <button type="button" className="shm-btn pri" disabled={webBusy || !webPreCheck.ok} onClick={() => void buildOnlineWebShare()}><Globe /> {webBusy ? '生成中…' : '生成在线分享链接'}</button> },
  ];
  if (!desktop) {
    return (
      <Sheet open onClose={onClose} title="分享对话" className="shm-sheet">
        {tabs}
        {body}
        <div className="shm-mfoot">{[...acts].reverse().map((a) => <React.Fragment key={a.key}>{a.node}</React.Fragment>)}</div>
      </Sheet>
    );
  }
  return createPortal(
    <div className="shm-mask" role="dialog" aria-modal="true" aria-label="分享对话" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="shm-card">
        <div className="shm-head">
          <h3>分享对话</h3>
          {tabs}
          <button type="button" className="shm-x" onClick={onClose} aria-label="关闭">
            <X />
          </button>
        </div>

        {body}

        <div className="shm-foot">{acts.map((a) => <React.Fragment key={a.key}>{a.node}</React.Fragment>)}</div>
      </div>
    </div>,
    portalRoot(),
  );
};
