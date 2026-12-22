/**
 * 消息底部轻量动作条（TurnActionBar）：
 * - 桌面端常驻低干扰轻按钮：复制、引用追问、复制 T 号、以及 … 更多（复制任务编号 / 本轮引用）；
 * - 手机端收口为「复制 + …」44px 触控按钮，点 … 弹出全宽贴底抽屉（Bottom Sheet）；
 * - 全部动作均走真实剪贴板与草稿引用追问，不放直连服务尚未支持的假分叉按钮。
 */
import * as React from 'react';
import {
  Check,
  Copy,
  CornerDownRight,
  Hash,
  Link2,
  MoreHorizontal,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  cn,
  Drawer,
  DrawerContent,
  DrawerTitle,
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@v2/ui';
import {
  buildQuoteFollowUpText,
  buildTopicNumberCopyText,
  buildTurnCitationText,
} from './turnActionsLogic';

async function copyText(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback below */
  }
  try {
    if (typeof document !== 'undefined') {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    }
  } catch {
    return false;
  }
  return false;
}

export interface TurnActionBarProps {
  jobKey: string;
  jobId?: string | null;
  topicNumber?: number | null;
  topicTitle?: string | null;
  replyText: string;
  onQuoteFollowUp: (quoteBlock: string) => void;
}

export const TurnActionBar = React.memo(function TurnActionBar({
  jobKey,
  jobId,
  topicNumber,
  topicTitle,
  replyText,
  onQuoteFollowUp,
}: TurnActionBarProps): React.ReactElement | null {
  const [copiedWhich, setCopiedWhich] = React.useState<'reply' | 'topic' | null>(null);
  const [desktopMoreOpen, setDesktopMoreOpen] = React.useState(false);
  const [mobileSheetOpen, setMobileSheetOpen] = React.useState(false);
  const copiedTimerRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);

  React.useEffect(() => {
    return () => {
      if (copiedTimerRef.current !== null) {
        clearTimeout(copiedTimerRef.current);
      }
    };
  }, []);

  const cleanReply = replyText.trim();
  const topicNumText = buildTopicNumberCopyText(topicNumber);
  const cleanJobId = (jobId ?? '').trim();
  const citationText = buildTurnCitationText({ topicNumber, topicTitle, jobId: cleanJobId });

  if (!cleanReply && !topicNumText && !cleanJobId) return null;

  const flashCopied = (which: 'reply' | 'topic'): void => {
    setCopiedWhich(which);
    if (copiedTimerRef.current !== null) clearTimeout(copiedTimerRef.current);
    copiedTimerRef.current = setTimeout(() => {
      setCopiedWhich((cur) => (cur === which ? null : cur));
    }, 1500);
  };

  const handleCopyReply = async (): Promise<void> => {
    if (!cleanReply) return;
    const ok = await copyText(cleanReply);
    if (ok) {
      flashCopied('reply');
      toast.success('已复制回复正文');
    } else {
      toast.error('浏览器未允许自动复制，请手动选取');
    }
    setDesktopMoreOpen(false);
    setMobileSheetOpen(false);
  };

  const handleCopyTopicNumber = async (): Promise<void> => {
    if (!topicNumText) return;
    const ok = await copyText(topicNumText);
    if (ok) {
      flashCopied('topic');
      toast.success(`已复制 ${topicNumText}`);
    } else {
      toast.error('浏览器未允许自动复制');
    }
    setDesktopMoreOpen(false);
    setMobileSheetOpen(false);
  };

  const handleCopyJobId = async (): Promise<void> => {
    if (!cleanJobId) return;
    const ok = await copyText(`#${cleanJobId}`);
    if (ok) {
      toast.success(`已复制任务 #${cleanJobId}`);
    } else {
      toast.error('浏览器未允许自动复制');
    }
    setDesktopMoreOpen(false);
    setMobileSheetOpen(false);
  };

  const handleCopyCitation = async (): Promise<void> => {
    if (!citationText) return;
    const ok = await copyText(citationText);
    if (ok) {
      toast.success('已复制本轮引用');
    } else {
      toast.error('浏览器未允许自动复制');
    }
    setDesktopMoreOpen(false);
    setMobileSheetOpen(false);
  };

  const handleQuote = (): void => {
    const block = buildQuoteFollowUpText({
      replyText: cleanReply,
      jobId: cleanJobId,
      topicNumber,
    });
    onQuoteFollowUp(block);
    setDesktopMoreOpen(false);
    setMobileSheetOpen(false);
  };

  const btnCls =
    'v2-focus v2-hit inline-flex h-7 cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-2 text-[11.5px] font-medium text-ink-3 transition-colors hover:bg-hover hover:text-ink';

  return (
    <div
      data-turn-actions={jobKey}
      className="flex items-center gap-0.5 pt-0.5"
    >
      {/* 复制正文（桌面 + 手机都直出） */}
      {cleanReply ? (
        <button
          type="button"
          data-turn-action-copy={jobKey}
          aria-label="复制回复正文"
          title="复制回复正文"
          onClick={() => void handleCopyReply()}
          className={cn(btnCls, 'max-md:min-h-11 max-md:px-2.5')}
        >
          {copiedWhich === 'reply' ? (
            <Check className="size-3.5 text-ok-ink" />
          ) : (
            <Copy className="size-3.5" />
          )}
          <span>{copiedWhich === 'reply' ? '已复制' : '复制'}</span>
        </button>
      ) : null}

      {/* 桌面端直接露出：引用追问 + 复制 T 号 + 更多弹层 */}
      <div className="hidden items-center gap-0.5 md:flex">
        {cleanReply ? (
          <button
            type="button"
            data-turn-action-quote={jobKey}
            aria-label="引用追问"
            title="把这轮回复要点带入下方输入框继续追问"
            onClick={handleQuote}
            className={btnCls}
          >
            <CornerDownRight className="size-3.5" />
            <span>引用追问</span>
          </button>
        ) : null}

        {topicNumText ? (
          <button
            type="button"
            data-turn-action-tnum={jobKey}
            aria-label={`复制 ${topicNumText}`}
            title={`复制话题编号 ${topicNumText}`}
            onClick={() => void handleCopyTopicNumber()}
            className={btnCls}
          >
            {copiedWhich === 'topic' ? (
              <Check className="size-3.5 text-ok-ink" />
            ) : (
              <Hash className="size-3.5" />
            )}
            <span className="font-mono tabular-nums">
              {copiedWhich === 'topic' ? '已复制' : topicNumText}
            </span>
          </button>
        ) : null}

        {cleanJobId || citationText ? (
          <Popover open={desktopMoreOpen} onOpenChange={setDesktopMoreOpen}>
            <PopoverTrigger
              render={
                <button
                  type="button"
                  data-turn-action-desktop-more={jobKey}
                  aria-label="更多消息操作"
                  title="更多操作"
                  className={cn(btnCls, 'px-1.5')}
                >
                  <MoreHorizontal className="size-3.5" />
                </button>
              }
            />
            <PopoverContent
              side="top"
              align="start"
              sideOffset={6}
              className="w-[232px] rounded-[14px] border border-line p-1.5"
            >
              {cleanJobId ? (
                <button
                  type="button"
                  onClick={() => void handleCopyJobId()}
                  className="v2-focus flex min-h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-[9px] border-0 bg-transparent px-2.5 py-1.5 text-left text-[12.5px] text-ink hover:bg-hover"
                >
                  <span className="flex items-center gap-2">
                    <Hash className="size-3.5 text-ink-3" />
                    <span>复制任务编号</span>
                  </span>
                  <span className="font-mono text-[11px] text-ink-3 tabular-nums">#{cleanJobId}</span>
                </button>
              ) : null}
              {citationText ? (
                <button
                  type="button"
                  onClick={() => void handleCopyCitation()}
                  className="v2-focus flex min-h-8 w-full cursor-pointer items-center gap-2 rounded-[9px] border-0 bg-transparent px-2.5 py-1.5 text-left text-[12.5px] text-ink hover:bg-hover"
                >
                  <Link2 className="size-3.5 shrink-0 text-ink-3" />
                  <span className="min-w-0 truncate">复制本轮引用</span>
                </button>
              ) : null}
            </PopoverContent>
          </Popover>
        ) : null}
      </div>

      {/* 手机端（<768px）：收进 … 贴底抽屉，保底 44px 触控热区 */}
      <div className="flex items-center md:hidden">
        <button
          type="button"
          data-turn-action-more={jobKey}
          aria-label="更多消息操作"
          onClick={() => setMobileSheetOpen(true)}
          className="v2-focus v2-hit inline-flex size-11 cursor-pointer items-center justify-center rounded-chip border-0 bg-transparent text-ink-3 hover:bg-hover hover:text-ink"
        >
          <MoreHorizontal className="size-4" />
        </button>

        <Drawer side="bottom" open={mobileSheetOpen} onOpenChange={setMobileSheetOpen}>
          <DrawerContent noPadding closable={false} className="rounded-t-[22px]">
            <DrawerTitle className="sr-only">消息操作</DrawerTitle>
            <div data-turn-action-sheet={jobKey} className="flex flex-col gap-1 px-3 pt-3 pb-5">
              {cleanReply ? (
                <button
                  type="button"
                  data-turn-action-quote={jobKey}
                  onClick={handleQuote}
                  className="v2-focus flex min-h-12 w-full cursor-pointer items-center gap-3 rounded-[12px] border-0 bg-transparent px-3 py-2 text-left text-[14px] font-medium text-ink hover:bg-hover"
                >
                  <CornerDownRight className="size-4 shrink-0 text-ink-2" />
                  <span>引用追问</span>
                </button>
              ) : null}

              {cleanReply ? (
                <button
                  type="button"
                  onClick={() => void handleCopyReply()}
                  className="v2-focus flex min-h-12 w-full cursor-pointer items-center gap-3 rounded-[12px] border-0 bg-transparent px-3 py-2 text-left text-[14px] font-medium text-ink hover:bg-hover"
                >
                  <Copy className="size-4 shrink-0 text-ink-2" />
                  <span>复制回复正文</span>
                </button>
              ) : null}

              {topicNumText ? (
                <button
                  type="button"
                  data-turn-action-tnum={jobKey}
                  onClick={() => void handleCopyTopicNumber()}
                  className="v2-focus flex min-h-12 w-full cursor-pointer items-center justify-between gap-3 rounded-[12px] border-0 bg-transparent px-3 py-2 text-left text-[14px] font-medium text-ink hover:bg-hover"
                >
                  <span className="flex items-center gap-3">
                    <Hash className="size-4 shrink-0 text-ink-2" />
                    <span>复制 T 号</span>
                  </span>
                  <span className="font-mono text-[12px] text-ink-3 tabular-nums">{topicNumText}</span>
                </button>
              ) : null}

              {cleanJobId ? (
                <button
                  type="button"
                  onClick={() => void handleCopyJobId()}
                  className="v2-focus flex min-h-12 w-full cursor-pointer items-center justify-between gap-3 rounded-[12px] border-0 bg-transparent px-3 py-2 text-left text-[14px] font-medium text-ink hover:bg-hover"
                >
                  <span className="flex items-center gap-3">
                    <Hash className="size-4 shrink-0 text-ink-2" />
                    <span>复制任务编号</span>
                  </span>
                  <span className="font-mono text-[12px] text-ink-3 tabular-nums">#{cleanJobId}</span>
                </button>
              ) : null}

              {citationText ? (
                <button
                  type="button"
                  onClick={() => void handleCopyCitation()}
                  className="v2-focus flex min-h-12 w-full cursor-pointer items-center gap-3 rounded-[12px] border-0 bg-transparent px-3 py-2 text-left text-[14px] font-medium text-ink hover:bg-hover"
                >
                  <Link2 className="size-4 shrink-0 text-ink-2" />
                  <span className="min-w-0 truncate">复制本轮引用</span>
                </button>
              ) : null}
            </div>
          </DrawerContent>
        </Drawer>
      </div>
    </div>
  );
});
