/** 输入框草稿里的附件图点开看大图（从 Composer.tsx 搬出来，T1171）。 */
import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { ExternalLink, X } from 'lucide-react';
import { blobOf, type Attachment } from './attachments';
import { useBackgroundInert } from './bgInert';
import { portalRoot } from './useFloatingPop';
import { ZoomStage } from './ZoomStage';

/** 草稿附件里的图点开看大图：有原文件就看原图，刷新过页面只剩小图；Esc、点空白处关，左右键（手机左右滑）换一张；能捏合、双击放大（ZoomStage） */
export const DraftLightbox: React.FC<{ items: Attachment[]; at: number; onAt: (i: number) => void; onClose: () => void }> = ({ items, at, onAt, onClose }) => {
  const a: Attachment = items[at];
  const n: number = items.length;
  const [url, setUrl] = useState<string>('');
  useBackgroundInert(true);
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
    };
    window.addEventListener('keydown', key, true);
    return () => window.removeEventListener('keydown', key, true);
  }, [at, n, onAt, onClose]);
  return createPortal(
    <div className="lbx" role="dialog" aria-modal="true" aria-label="看大图" onClick={onClose}>
      <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <span className="lbx-n">{n > 1 ? `${at + 1} / ${n}` : ''}</span>
        <span className="lbx-note">{a.name}{blobOf(a.key) ? '' : '（刷新过页面，只剩小图）'}</span>
        {url && blobOf(a.key) ? (
          <a className="lbx-btn" href={url} target="_blank" rel="noreferrer" title="新标签页打开"><ExternalLink /></a>
        ) : null}
        <button type="button" className="lbx-btn" onClick={onClose} title="关闭（Esc）" aria-label="关闭"><X /></button>
      </div>
      {url ? (
        <ZoomStage src={url} alt={a.name} resetKey={`${a.key}-${at}`} onBackdrop={onClose} onSwipe={n > 1 ? (d: -1 | 1) => onAt((at + d + n) % n) : undefined} />
      ) : (
        <div className="lbx-stage"><span className="lbx-gone">没有预览</span></div>
      )}
    </div>,
    portalRoot(),
  );
};
