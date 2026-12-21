/**
 * 话题上下文右侧抽屉 / 并排对照视图（TopicContextDrawer）：
 * - 复用唯一 RightRailHost（slot === 'topic_ctx'），展示出处原文与最近对话；
 * - 明确托管边界：仅查看原文或在左侧拍板不打断后台托管；在下方发送追问自动转为我在手并给撤销提示。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowRightLeft, ExternalLink, Info, Send } from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK } from '@v2/shared';
import { useRightRail, useStore, useTopic } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { buildTopicPath } from '../../routeTable';
import { useWorkspace, useWorkspaceVersion } from './WorkspaceContext';

export function TopicContextDrawer({
  topicId,
  closeOverlayOnNavigate,
}: {
  topicId: string;
  closeOverlayOnNavigate: boolean;
}): React.ReactElement {
  useWorkspaceVersion();
  const store = useStore();
  const navigate = useNavigate();
  const rail = useRightRail();
  const topic = useTopic(topicId);
  const { engine, hubClient } = useWorkspace();
  const [replyText, setReplyText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const composingRef = React.useRef(false);

  const fallbackMeta = rail.meta?.fallbackTopic as
    | { title?: string; summary?: string; tone?: string; custody?: string }
    | undefined;
  const topicNumber =
    topic?.number ?? (typeof rail.meta?.topicNumber === 'number' ? rail.meta.topicNumber : null);
  const title = topic?.title ?? fallbackMeta?.title ?? (topicNumber ? `话题 T${topicNumber}` : '话题上下文');
  const summary = topic?.summary ?? fallbackMeta?.summary;
  const custody = topic?.custody ?? (fallbackMeta?.custody === 'lead' ? 'lead' : 'owner');
  const stateLook = topic ? (STATE_LOOK[topic.tone] ?? STATE_LOOK.idle) : STATE_LOOK.idle;
  const turns = engine.getTopicTurns(topicId);

  const handleOpenFullPage = (): void => {
    const path = buildTopicPath(topicId);
    store.openWorkTab({
      id: `topic:${topicId}`,
      path,
      title,
      kind: 'topic',
      preview: false,
      topicNumber,
    });
    if (closeOverlayOnNavigate) store.closeRightRail();
    navigate(path);
  };

  const handleToggleCustody = async (): Promise<void> => {
    const next = custody === 'lead' ? 'owner' : 'lead';
    try {
      await engine.setTopicCustody(topicId, next);
      toast.success(next === 'owner' ? '已切到我在手，负责人暂停干涉' : '已交回负责人后台托管', {
        action: {
          label: '撤销',
          onClick: () => {
            void engine.setTopicCustody(topicId, custody);
          },
        },
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '切换托管状态失败');
    }
  };

  const handleSendFollowUp = async (e?: React.FormEvent): Promise<void> => {
    e?.preventDefault();
    const clean = replyText.trim();
    if (!clean || sending) return;
    setSending(true);
    const wasLead = custody === 'lead';
    try {
      await engine.sendMessage(topicId, clean, { switchToOwner: wasLead });
      setReplyText('');
      if (wasLead) {
        toast.success('已发送追问，话题自动转为我来亲管', {
          action: {
            label: '交回托管',
            onClick: () => {
              void engine.setTopicCustody(topicId, 'lead');
            },
          },
        });
      } else {
        toast.success('已发送到原话题');
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  return (
    <div data-topic-ctx-drawer={topicId} className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {topicNumber ? (
            <span className="inline-flex h-5 items-center rounded-chip border border-line-strong bg-inset px-1.5 font-mono text-[12px] font-medium text-brand-ink tabular-nums">
              T{topicNumber}
            </span>
          ) : null}
          <Badge tone={stateLook.tone}>{stateLook.word}</Badge>
          <Badge tone={custody === 'lead' ? 'neutral' : 'brand'}>
            {custody === 'lead' ? '后台托管' : '我在手'}
          </Badge>
        </div>
        <h3 className="m-0 text-[15px] font-semibold leading-snug text-ink">{title}</h3>
      </div>

      {/* 托管边界透明说明 */}
      <div className="flex items-start gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-2">
        <Info className="mt-0.5 size-3.5 shrink-0 text-brand-ink" />
        <span>
          {custody === 'lead'
            ? '仅查看原文或在左侧专项页拍板会保持后台托管；在下方发追问将自动转为我来亲管。'
            : '当前话题由你亲自跟进，随时可交回负责人后台托管。'}
        </span>
      </div>

      {summary ? (
        <div className="rounded-ctl border border-line bg-page p-3 text-[13px] leading-relaxed text-ink">
          <div className="mb-1 text-[11px] font-semibold text-ink-3">话题要点</div>
          <TopicText text={summary} hubClient={hubClient} />
        </div>
      ) : null}

      {/* 原对话流节选 */}
      <div className="flex flex-col gap-2.5">
        <div className="text-[12px] font-semibold text-ink-3">最近对话上下文</div>
        {turns.length === 0 ? (
          <div className="rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
            打开完整话题页后可载入更早的完整轮次。
          </div>
        ) : (
          turns.slice(-4).map((turn) => (
            <div
              key={turn.id}
              className={cn(
                'rounded-ctl border p-3 text-[13px] leading-relaxed',
                turn.role === 'owner'
                  ? 'border-owner-line bg-owner-bg text-ink'
                  : 'border-line bg-page text-ink',
              )}
            >
              <div className="mb-1 flex items-center justify-between text-[11px] text-ink-3">
                <span>{turn.role === 'owner' ? '你' : 'Covey'}</span>
                {turn.replyQuote?.timeLabel ? <span>{turn.replyQuote.timeLabel}</span> : null}
              </div>
              <div className="break-words">
                <TopicText text={turn.text || '正在执行中…'} hubClient={hubClient} />
              </div>
            </div>
          ))
        )}
      </div>

      {/* 原地追问输入框 */}
      <form onSubmit={(e) => void handleSendFollowUp(e)} className="flex flex-col gap-2 border-t border-line pt-3">
        <label htmlFor="v2-ctx-followup" className="text-[12px] font-medium text-ink-2">
          {custody === 'lead' ? '发一句追问（自动接管到在手）' : '向该话题补充一句'}
        </label>
        <div className="flex gap-2">
          <input
            id="v2-ctx-followup"
            type="text"
            value={replyText}
            onChange={(e) => setReplyText(e.target.value)}
            onCompositionStart={() => {
              composingRef.current = true;
            }}
            onCompositionEnd={() => {
              composingRef.current = false;
            }}
            onKeyDown={(e) => {
              if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void handleSendFollowUp();
              }
            }}
            placeholder="输入追问或补充说明…"
            className="v2-focus h-(--v2-ctl-md) min-w-0 flex-1 rounded-ctl border border-line bg-field px-3 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
          />
          <Button type="submit" variant="brand" size="sm" disabled={sending || !replyText.trim()}>
            <Send className="size-3.5" />
            <span>发送</span>
          </Button>
        </div>
      </form>

      {/* 底部动作：切托管 + 打开整页 */}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="brand" size="sm" onClick={handleOpenFullPage}>
          <ExternalLink className="size-3.5" />
          <span>打开话题整页</span>
        </Button>
        {topic ? (
          <Button variant="secondary" size="sm" onClick={() => void handleToggleCustody()}>
            <ArrowRightLeft className="size-3.5" />
            <span>{custody === 'lead' ? '我来接管' : '交回负责人托管'}</span>
          </Button>
        ) : null}
      </div>
    </div>
  );
}
