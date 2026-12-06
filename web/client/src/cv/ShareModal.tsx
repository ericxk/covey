/**
 * 网页工作台三合一对话分享弹层：
 * - 长图分享：纯前端 2x 高清 Canvas 渲染，支持深浅色、版宽、一键复制 PNG 与下载
 * - 飞书文档分享：通过 share_doc（v71）直接生成飞书云文档并回传可分享链接，支持复制 Markdown 兜底
 * - 网页分享：一键生成只读在线链接（/share/:token，可设有效期与随时撤销），同时提供零依赖离线网页（.html）下载与预览
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, Copy, Download, ExternalLink, FileText, Globe, Image as ImageIcon, Trash2, X } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { renderShareDocument, type ShareMeta } from '@shared/shareHtml';
import { createShare, deleteShare, fetchShares } from '@client/src/api/workbench';
import { newOpId } from '@client/src/hooks/use-workbench';
import { copyText } from '@client/src/lib/clipboard';
import { sendOp } from './sendOp';
import { renderLongImage } from './longImage';
import {
  collectRoundImageIds,
  defaultShareTitle,
  roundsToMarkdown,
  roundsToShareTurns,
  type ShareRound,
} from './shareFormat';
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

export interface ShareModalProps {
  topicKey?: string;
  topicTitle?: string;
  subtitle?: string;
  allRounds: ShareRound[];
  initialRoundKey: string;
  onClose: () => void;
}

type ShareTab = 'image' | 'doc' | 'web';

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error ?? new Error('图片读取失败'));
    reader.readAsDataURL(blob);
  });
}

async function fetchEmbeddedImages(rounds: ShareRound[]): Promise<Map<string, string>> {
  const ids = collectRoundImageIds(rounds, 9);
  const map = new Map<string, string>();
  await Promise.all(
    ids.map(async (id) => {
      try {
        const res = await axiosForBackend({ url: `/api/images/${encodeURIComponent(id)}`, params: { v: 'full' }, method: 'GET', responseType: 'blob' });
        const dataUrl = await blobToDataUrl(res.data as Blob);
        if (dataUrl.startsWith('data:image/')) map.set(id, dataUrl);
      } catch {
        // 单张图拉取失败时不阻断整份分享
      }
    }),
  );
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
  const [tab, setTab] = useState<ShareTab>('image');
  const [selectedKeys, setSelectedKeys] = useState<string[]>(() => [initialRoundKey]);
  const [pickingRounds, setPickingRounds] = useState<boolean>(false);

  const selectedRounds = useMemo(() => {
    const set = new Set(selectedKeys);
    const list = allRounds.filter((r) => set.has(r.key));
    return list.length ? list : allRounds.filter((r) => r.key === initialRoundKey);
  }, [allRounds, selectedKeys, initialRoundKey]);

  const [title, setTitle] = useState<string>(() => defaultShareTitle(topicTitle, selectedRounds));
  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    typeof document !== 'undefined' && document.querySelector('.cv')?.classList.contains('light') ? 'light' : 'dark',
  );
  const [imgWidth, setImgWidth] = useState<number>(740);
  const [imgBlob, setImgBlob] = useState<Blob | null>(null);
  const [imgPreviewUrl, setImgPreviewUrl] = useState<string>('');
  const [imgBusy, setImgBusy] = useState<boolean>(false);

  const [docBusy, setDocBusy] = useState<boolean>(false);
  const [docResult, setDocResult] = useState<{ url: string; title: string } | null>(null);

  const [expiresDays, setExpiresDays] = useState<number>(7);
  const [webBusy, setWebBusy] = useState<boolean>(false);
  const [webResult, setWebResult] = useState<{ url: string; token: string } | null>(null);
  const [historyOpen, setHistoryOpen] = useState<boolean>(false);
  const [history, setHistory] = useState<ShareMeta[]>([]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const markdown = useMemo(() => roundsToMarkdown(title, subtitle, selectedRounds), [title, subtitle, selectedRounds]);
  const imageCount = useMemo(() => collectRoundImageIds(selectedRounds, 9).length, [selectedRounds]);

  // 自动渲染长图预览
  const rebuildImage = useCallback(async (): Promise<void> => {
    setImgBusy(true);
    try {
      const dataUrls = await fetchEmbeddedImages(selectedRounds);
      const turns = roundsToShareTurns(selectedRounds, dataUrls);
      const blob = await renderLongImage({ title, subtitle, turns, theme }, { width: imgWidth, theme });
      setImgBlob(blob);
      setImgPreviewUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        return URL.createObjectURL(blob);
      });
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : '长图生成失败');
    } finally {
      setImgBusy(false);
    }
  }, [selectedRounds, title, subtitle, theme, imgWidth]);

  useEffect(() => {
    if (tab === 'image') void rebuildImage();
  }, [tab, rebuildImage]);

  useEffect(() => () => {
    setImgPreviewUrl((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return '';
    });
  }, []);

  const loadShareHistory = useCallback(async (): Promise<void> => {
    try {
      const rows = await fetchShares();
      setHistory(rows);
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
    setDocBusy(true);
    try {
      const res = await sendOp(
        { op_id: newOpId(), kind: 'share_doc', ...(topicKey ? { topic_key: topicKey } : {}), payload: { title, markdown } },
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
      setDocBusy(false);
    }
  };

  const buildOnlineWebShare = async (): Promise<void> => {
    if (webBusy) return;
    setWebBusy(true);
    try {
      const dataUrls = await fetchEmbeddedImages(selectedRounds);
      const turns = roundsToShareTurns(selectedRounds, dataUrls);
      const created = await createShare({ title, subtitle, turns, expires_days: expiresDays, theme });
      const fullUrl = resolveShareUrl(created.url);
      setWebResult({ url: fullUrl, token: created.token });
      toast.success('网页分享链接已生成');
      if (historyOpen) void loadShareHistory();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : '生成网页分享链接失败');
    } finally {
      setWebBusy(false);
    }
  };

  const downloadOfflineHtml = async (previewOnly = false): Promise<void> => {
    const dataUrls = await fetchEmbeddedImages(selectedRounds);
    const turns = roundsToShareTurns(selectedRounds, dataUrls);
    const html = renderShareDocument({ title, subtitle, turns, createdAt: Math.floor(Date.now() / 1000), theme });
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
            <input id="shm-title" className="shm-in" value={title} maxLength={100} onChange={(e) => setTitle(e.target.value)} />
          </div>

          <div className="shm-scope">
            <div className="shm-scope-top">
              <span>已选 {selectedRounds.length} 轮 · 约 {markdown.length} 字{imageCount ? ` · ${imageCount} 张图` : ''}</span>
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

          {tab === 'image' ? (
            <>
              <div className="shm-opts">
                <button type="button" className={`shm-opt${theme === 'light' ? ' on' : ''}`} onClick={() => setTheme('light')}>浅色版</button>
                <button type="button" className={`shm-opt${theme === 'dark' ? ' on' : ''}`} onClick={() => setTheme('dark')}>深色版</button>
                <button type="button" className={`shm-opt${imgWidth === 740 ? ' on' : ''}`} onClick={() => setImgWidth(740)}>电脑宽图</button>
                <button type="button" className={`shm-opt${imgWidth === 420 ? ' on' : ''}`} onClick={() => setImgWidth(420)}>手机竖图</button>
              </div>
              <div className="shm-preview">
                {imgBusy ? <p className="shm-note">正在渲染高清长图…</p> : imgPreviewUrl ? <img src={imgPreviewUrl} alt="对话长图预览" /> : null}
              </div>
            </>
          ) : null}

          {tab === 'doc' ? (
            <>
              <p className="shm-note">将选中轮次的完整 Markdown 导入你飞书云空间的「Covey 分享文档」目录，生成后可直接打开或复制链接转发给同事。</p>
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
                在线链接为只读静态快照，不暴露工作台其它话题。若当前妙搭应用可见范围设为仅自己可见，发给外部同事建议使用下方「下载离线网页（.html）」，双击即可完整浏览。
              </p>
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
    { key: 'md', node: <button type="button" className="shm-btn" onClick={() => void copyText(markdown, { readonly: true }).then((ok) => ok && toast.success('Markdown 已复制'))}><Copy /> 复制 Markdown</button> },
    { key: 'doc', node: <button type="button" className="shm-btn pri" disabled={docBusy} onClick={() => void exportFeishuDoc()}><FileText /> {docBusy ? '生成中…' : docResult ? '重新生成飞书文档' : '生成飞书文档'}</button> },
  ] : [
    { key: 'see', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(true)}><ExternalLink /> 预览网页</button> },
    { key: 'html', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(false)}><Download /> 下载离线网页 (.html)</button> },
    { key: 'web', node: <button type="button" className="shm-btn pri" disabled={webBusy} onClick={() => void buildOnlineWebShare()}><Globe /> {webBusy ? '生成中…' : '生成在线分享链接'}</button> },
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
  return (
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
    </div>
  );
};
