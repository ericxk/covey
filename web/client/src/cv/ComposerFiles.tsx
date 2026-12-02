/** 输入框的附件小卡和附件钩子（从 Composer.tsx 搬出来，T1171）。 */
import React, { useRef, useState } from 'react';
import { FileText, RotateCw, X } from 'lucide-react';
import { toast } from 'sonner';
import { blobOf, useAttachments, type Attachment } from './attachments';
import { fmtSize } from './composerText';
import { DraftLightbox } from './DraftLightbox';

/** 一个附件小卡：图片缩略图、文件图标 + 名字 + 大小；传的时候有进度，失败能重试，随时能删 */
const Chip: React.FC<{ a: Attachment; onRemove: () => void; onRetry: () => void; onOpen: () => void }> = ({ a, onRemove, onRetry, onOpen }) => (
  <div className={`cp-att${a.phase === 'failed' ? ' bad' : ''}`} title={a.error ? `${a.name}：${a.error}` : a.name} data-testid="attachment">
    <button type="button" className="cp-open" onClick={onOpen} aria-label={`看 ${a.name}`} title={a.image ? '点开看大图' : blobOf(a.key) ? '在新标签页打开' : a.name}>
      {a.image && a.thumb ? <img src={a.thumb} alt="" className="cp-thumb" /> : <span className="cp-ficon"><FileText /></span>}
    </button>
    <span className="cp-meta" onClick={onOpen} role="presentation">
      <span className="cp-name">{a.name}</span>
      <span className="cp-size">
        {a.phase === 'uploading' ? `传 ${Math.round(a.progress * 100)}%` : a.phase === 'failed' ? '没传上' : fmtSize(a.size)}
      </span>
    </span>
    {a.phase === 'failed' ? (
      <button type="button" className="cp-x" onClick={onRetry} aria-label={`重传 ${a.name}`} title="重传">
        <RotateCw />
      </button>
    ) : null}
    <button type="button" className="cp-x" onClick={onRemove} aria-label={`删掉 ${a.name}`} title="删掉">
      <X />
    </button>
    {a.phase === 'uploading' ? <span className="cp-bar" style={{ width: `${Math.round(a.progress * 100)}%` }} /> : null}
  </div>
);

/**
 * 输入框的附件（从 Composer.tsx 搬出来，T1171）：加号选文件、粘贴图片、把文件拖进来，附件小卡和点开看大图；
 * 开新话题、答题时不带附件（noFiles 是那一句说明）。
 */
export function useComposerFiles({ att, noFiles }: { att: ReturnType<typeof useAttachments>; noFiles: string }) {
  const [drag, setDrag] = useState<boolean>(false);
  const [viewing, setViewing] = useState<number | null>(null);
  const pick = useRef<HTMLInputElement | null>(null);
  const addFiles = (list: FileList | File[] | null | undefined): void => {
    if (!list || !Array.from(list).length) return;
    if (noFiles) {
      toast.message(noFiles);
      return;
    }
    const note: string = att.add(list);
    if (note) toast.message(note);
  };
  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const files: File[] = Array.from(e.clipboardData?.files ?? []);
    if (!files.length) return;
    e.preventDefault();
    addFiles(files);
  };
  const dropProps = {
    onDragOver: (e: React.DragEvent): void => {
      if (!Array.from(e.dataTransfer?.types ?? []).includes('Files')) return;
      e.preventDefault();
      setDrag(true);
    },
    onDragLeave: (e: React.DragEvent): void => {
      if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
      setDrag(false);
    },
    onDrop: (e: React.DragEvent): void => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      setDrag(false);
      addFiles(e.dataTransfer.files);
    },
  };
  const images: Attachment[] = att.items.filter((a: Attachment) => a.image && (a.thumb || blobOf(a.key)));
  const openChip = (a: Attachment): void => {
    const i: number = images.findIndex((x: Attachment) => x.key === a.key);
    if (i >= 0) {
      setViewing(i);
      return;
    }
    const f: File | undefined = blobOf(a.key);
    if (f) {
      const u: string = URL.createObjectURL(f);
      window.open(u, '_blank', 'noopener');
      window.setTimeout(() => URL.revokeObjectURL(u), 60000);
    } else toast.message('页面已刷新，本地预览不可用，发送后仍会附带此文件');
  };
  const chips = att.items.length ? (
    <div className="cp-atts">
      {att.items.map((a: Attachment) => (
        <Chip key={a.key} a={a} onRemove={() => att.remove(a.key)} onRetry={() => att.retry(a.key)} onOpen={() => openChip(a)} />
      ))}
      {viewing !== null && images[viewing] ? <DraftLightbox items={images} at={viewing} onAt={setViewing} onClose={() => setViewing(null)} /> : null}
    </div>
  ) : null;
  const fileInput = (
    <input
      ref={pick}
      type="file"
      multiple
      hidden
      onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
        addFiles(e.target.files);
        e.target.value = '';
      }}
    />
  );
  return { drag, pick, addFiles, onPaste, dropProps, chips, fileInput };
}
