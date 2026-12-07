/** 输入框草稿里的附件图点开看大图（从 Composer.tsx 搬出来，T1171）。 */
import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ExternalLink, X, ZoomIn, ZoomOut } from 'lucide-react';
import { blobOf, type Attachment } from './attachments';
import { useBackgroundInert } from './bgInert';
import { portalRoot } from './useFloatingPop';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import './lightbox.css';

/** 草稿附件里的图点开看大图：有原文件就看原图，刷新过页面只剩小图；Esc、点空白处关，左右键（手机左右滑）换一张；能捏合、双击放大（ZoomStage） */
export const DraftLightbox: React.FC<{ items: Attachment[]; at: number; onAt: (i: number) => void; onClose: () => void }> = ({ items, at, onAt, onClose }) => {
  const a: Attachment = items[at];
  const n: number = items.length;
  const [url, setUrl] = useState<string>('');
  const zoom = useRef<ZoomHandle>(null);
  const [big, setBig] = useState<boolean>(false);
  useBackgroundInert(true);
  useEffect(() => setBig(false), [at]);
  useEffect(() => {
    const f: File | undefined = blobOf(a.key);
    if (!f) {
      setUrl(a.thumb ?? '');
      return undefined;
    }
    const u: string = URL.createObjectURL(f);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [a.key, a.thumb]);
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      } else if (e.key === 'ArrowLeft' && n > 1) onAt((at - 1 + n) % n);
      else if (e.key === 'ArrowRight' && n > 1) onAt((at + 1) % n);
      else if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) zoom.current?.zoomBy(1.5);
      else if (e.key === '-' && !e.ctrlKey && !e.metaKey) zoom.current?.zoomBy(1 / 1.5);
      else if (e.key === '0' && !e.ctrlKey && !e.metaKey) zoom.current?.reset();
    };
    window.addEventListener('keydown', key, true);
    const overflow: string = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', key, true);
      document.body.style.overflow = overflow;
    };
  }, [at, n, onAt, onClose]);
  return createPortal(
    <div className="lbx" role="dialog" aria-modal="true" aria-label="看大图" onClick={() => { if (!big) onClose(); }}>
      <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <span className="lbx-n">{n > 1 ? `${at + 1} / ${n}` : ''}</span>
        <span className="lbx-note">{a.name}{blobOf(a.key) ? '' : '（刷新过页面，只剩小图）'}</span>
        {url ? (
          <button type="button" className="lbx-btn" onClick={() => zoom.current?.toggle()} title={big ? '回原样（双击图片也行）' : '放大（双指捏合、双击图片也行）'} aria-label={big ? '回原样' : '放大'}>
            {big ? <ZoomOut /> : <ZoomIn />}
          </button>
        ) : null}
        {url && blobOf(a.key) ? (
          <a className="lbx-btn" href={url} target="_blank" rel="noreferrer" title="新标签页打开" aria-label="新标签页打开"><ExternalLink /></a>
        ) : null}
        <button type="button" className="lbx-btn" onClick={onClose} title="关闭（Esc）" aria-label="关闭"><X /></button>
      </div>
      {url ? (
        <ZoomStage ref={zoom} src={url} alt={a.name} resetKey={`${a.key}-${at}`} onBackdrop={onClose} onSwipe={n > 1 ? (d: -1 | 1) => onAt((at + d + n) % n) : undefined} onZoomed={setBig} />
      ) : (
        <div className="lbx-stage"><span className="lbx-gone">没有预览</span></div>
      )}
    </div>,
    portalRoot(),
  );
};
