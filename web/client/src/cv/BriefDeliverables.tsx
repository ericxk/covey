/* 简报底部双列轻摘要（正式报告与交付前 5 + 近期决定前 5）与全量附件抽屉/面板。 */
import React, { useEffect, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  PackageCheck,
} from 'lucide-react';
import { toast } from 'sonner';
import type { LibraryItem, ProjectNote } from '@shared/api.interface';
import { Drawer, DrawerContent } from '@client/src/components/ui/drawer';
import { Sheet } from './m/Sheet';
import { fmtTok, shortWhen, toDate } from './format';
import {
  isChatScreenshot,
  type BriefDeliverables,
  type DeliverableFilter,
} from './briefLines';
import { TopicChip, TopicText, isInteractiveClickTarget } from './TopicChip';

export const isHttpUrl = (s: string | undefined): boolean => Boolean(s && /^https?:\/\//iu.test(s));

export const deliverableDisplayName = (f: LibraryItem): string =>
  f.name === '交付' && f.topic_number ? `交付 · T${f.topic_number}` : f.name;

const deliverableSize = (size: number | null | undefined): string =>
  size ? fmtTok(size).replace('K', ' KB').replace('M', ' MB') : '';

const deliverableTime = (at: number | string | null | undefined, now: number): string => {
  const d: Date | null = toDate(at);
  return d ? shortWhen(d.getTime() / 1000, now) : '';
};

const DeliverableIcon: React.FC<{ f: LibraryItem }> = ({ f }) => {
  if (f.name === '交付') return <PackageCheck aria-hidden="true" />;
  if (isChatScreenshot(f) || f.kind === 'image') return <ImageIcon aria-hidden="true" />;
  return <FileText aria-hidden="true" />;
};

/** 单条交付文件行（带一键复制路径或链接） */
export const BriefFileRow: React.FC<{ f: LibraryItem; now: number }> = ({ f, now }) => {
  const [copied, setCopied] = useState<boolean>(false);
  const timerRef = useRef<number | null>(null);
  const name: string = deliverableDisplayName(f);
  const size: string = deliverableSize(f.size);
  const atText: string = deliverableTime(f.at, now);
  const copyValue: string = f.link || f.name;

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    [],
  );

  const onCopy = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    const writer = navigator.clipboard?.writeText;
    if (!writer) {
      toast.error('复制失败，请手动选中复制');
      return;
    }
    void writer.call(navigator.clipboard, copyValue).then(
      () => {
        setCopied(true);
        if (timerRef.current !== null) window.clearTimeout(timerRef.current);
        timerRef.current = window.setTimeout(() => {
          timerRef.current = null;
          setCopied(false);
        }, 1500);
      },
      () => toast.error('复制失败，请手动选中复制'),
    );
  };

  return (
    <div className="bl-frow" data-testid="brief-file-item">
      <span className="bl-fic" aria-hidden="true">
        <DeliverableIcon f={f} />
      </span>
      <span className="bl-ftx">
        {isHttpUrl(f.link) ? (
          <a className="bl-fname" href={f.link} target="_blank" rel="noreferrer" title={f.link}>
            <span>{f.name === '交付' && f.topic_number ? f.name : name}</span>
            <ExternalLink className="bl-fext" aria-hidden="true" />
          </a>
        ) : (
          <span className="bl-fname" title={copyValue}>
            <TopicText text={name} />
          </span>
        )}
        <span className="bl-fmeta">
          {f.topic_number && (isHttpUrl(f.link) || name === f.name) ? (
            <TopicChip number={f.topic_number} />
          ) : null}
          {size ? <span className="short">{size}</span> : null}
          {atText ? <span className="short">{atText}</span> : null}
        </span>
      </span>
      <button
        type="button"
        className={`bl-fcopy short${copied ? ' is-done' : ''}`}
        title={copied ? '已复制' : `复制：${copyValue}`}
        aria-label={copied ? '已复制' : f.link ? `复制 ${name} 的路径` : `复制 ${name}`}
        data-testid="brief-file-copy"
        onClick={onCopy}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
      </button>
    </div>
  );
};

/** 底部双列轻摘要：左正式报告与交付（前 5，已过滤聊天截图），右近期决定（前 5） */
export const BriefBottomSummary: React.FC<{
  deliverables: BriefDeliverables;
  fileCount: number;
  filesWaiting: boolean;
  decisions: readonly ProjectNote[];
  milestones: readonly ProjectNote[];
  loading?: boolean;
  now: number;
  onOpenAllFiles: () => void;
}> = ({ deliverables, fileCount, filesWaiting, decisions, milestones, loading = false, now, onOpenAllFiles }) => {
  const [openNotes, setOpenNotes] = useState<Record<string, boolean>>({});
  const showNotes: readonly ProjectNote[] = decisions.length > 0 ? decisions : milestones;
  const noteTitle: string = decisions.length > 0 || milestones.length === 0 ? '近期决定' : '近期里程碑';

  return (
    <section className="bl-summary" aria-label="关键报告与近期决定" data-testid="brief-bottom-summary">
      <div className="bl-sum-col" data-testid="brief-reports-col">
        <div className="bl-sh">
          <h3>正式报告与交付</h3>
          {deliverables.reports.length > 0 ? (
            <span className="bl-num short">{deliverables.reports.length}</span>
          ) : null}
          {deliverables.screenshots.length > 0 ? (
            <button
              type="button"
              className="bl-link-sm short"
              data-testid="brief-reports-more"
              onClick={onOpenAllFiles}
            >
              含 {deliverables.screenshots.length} 张截图 ›
            </button>
          ) : fileCount > deliverables.topReports.length ? (
            <button
              type="button"
              className="bl-link-sm short"
              data-testid="brief-reports-more"
              onClick={onOpenAllFiles}
            >
              全部 {fileCount} 份 ›
            </button>
          ) : null}
        </div>
        {filesWaiting ? (
          <p className="bl-empty" aria-busy="true">文件载入中…</p>
        ) : deliverables.topReports.length > 0 ? (
          <div className="bl-flist">
            {deliverables.topReports.map((f: LibraryItem, idx: number) => (
              <BriefFileRow key={`${idx}:${f.id ?? ''}:${f.name}:${String(f.at ?? '')}`} f={f} now={now} />
            ))}
          </div>
        ) : deliverables.screenshots.length > 0 ? (
          <p className="bl-empty">
            还没有正式报告文档（另有 {deliverables.screenshots.length} 张聊天截图，可在「全部附件」查看）。
          </p>
        ) : (
          <p className="bl-empty">还没有交付报告。话题产出的正式文档会出现在这里。</p>
        )}
      </div>

      <div className="bl-sum-col" data-testid="brief-decisions-col">
        <div className="bl-sh">
          <h3>{noteTitle}</h3>
          {showNotes.length > 0 ? <span className="bl-num short">{showNotes.length}</span> : null}
        </div>
        {loading ? (
          <p className="bl-empty" aria-busy="true">记录载入中…</p>
        ) : showNotes.length > 0 ? (
          <ul className="bl-dlist">
            {showNotes.map((n: ProjectNote) => {
              const key: string = n.id || `${n.at}:${n.text.slice(0, 12)}`;
              const long: boolean = n.text.length > 85;
              const expanded: boolean = Boolean(openNotes[key]);
              return (
                <li key={key} className="bl-drow" data-testid="brief-decision-item">
                  {long ? (
                    <div
                      className="bl-drow-btn"
                      onClick={(e: React.MouseEvent<HTMLDivElement>) => {
                        if (!isInteractiveClickTarget(e.target)) {
                          setOpenNotes((prev) => ({ ...prev, [key]: !prev[key] }));
                        }
                      }}
                    >
                      <span className={`bl-dtxt${expanded ? '' : ' is-clamped'}`}><TopicText text={n.text} /></span>
                      {n.at ? <span className="bl-dtime short">{shortWhen(n.at, now)}</span> : null}
                      <button
                        type="button"
                        className="cv-fold-btn"
                        aria-expanded={expanded}
                        aria-label={expanded ? '收起记录' : '展开记录'}
                        onClick={() => setOpenNotes((prev) => ({ ...prev, [key]: !prev[key] }))}
                      >
                        {expanded ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                      </button>
                    </div>
                  ) : (
                    <>
                      <span className="bl-dtxt"><TopicText text={n.text} /></span>
                      {n.at ? <span className="bl-dtime short">{shortWhen(n.at, now)}</span> : null}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="bl-empty">还没有近期决定记录，你在问题卡上答过的会记在这里。</p>
        )}
      </div>
    </section>
  );
};

/** 全部附件抽屉（桌面右侧抽屉 / 手机底部 Sheet），支持正式文档与聊天截图分流筛选 */
export const BriefAllFilesPanel: React.FC<{
  open: boolean;
  desktop: boolean;
  deliverables: BriefDeliverables;
  filesWaiting: boolean;
  now: number;
  onClose: () => void;
}> = ({ open, desktop, deliverables, filesWaiting, now, onClose }) => {
  const [filter, setFilter] = useState<DeliverableFilter>('all');
  const shown: readonly LibraryItem[] =
    filter === 'reports'
      ? deliverables.reports
      : filter === 'screenshots'
        ? deliverables.screenshots
        : deliverables.all;

  const content = (
    <div className="bl-files-panel" data-testid="brief-all-files-panel">
      <div className="bl-seg" role="tablist" aria-label="筛选附件类型">
        {(
          [
            ['all', `全部 ${deliverables.all.length}`],
            ['reports', `正式文档 ${deliverables.reports.length}`],
            ['screenshots', `截图 ${deliverables.screenshots.length}`],
          ] as const
        ).map(([k, label]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={filter === k}
            className={`short${filter === k ? ' is-on' : ''}`}
            data-testid={`brief-all-files-tab-${k}`}
            onClick={() => setFilter(k)}
          >
            {label}
          </button>
        ))}
      </div>
      {filesWaiting ? (
        <p className="bl-empty" aria-busy="true">文件载入中…</p>
      ) : shown.length > 0 ? (
        <div className="bl-flist is-panel">
          {shown.map((f: LibraryItem, idx: number) => (
            <BriefFileRow key={`${idx}:${f.id ?? ''}:${f.name}:${String(f.at ?? '')}`} f={f} now={now} />
          ))}
        </div>
      ) : (
        <p className="bl-empty">这一类下没有附件。</p>
      )}
    </div>
  );

  if (!desktop) {
    return (
      <Sheet open={open} onClose={onClose} title={`全部附件 (${deliverables.all.length})`} className="bl-sheet">
        {content}
      </Sheet>
    );
  }
  return (
    <Drawer open={open} onOpenChange={(next: boolean) => { if (!next) onClose(); }} side="right">
      <DrawerContent title={`全部附件 (${deliverables.all.length})`} className="bl-drawer">
        {content}
      </DrawerContent>
    </Drawer>
  );
};
