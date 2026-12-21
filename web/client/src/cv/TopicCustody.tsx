/**
 * 带负责人专项子话题由谁跟进（数据约定 v113，发件 topic_custody）：负责人托管时「我来接管」，用户亲自跟进时「交回负责人托管」。
 * 什么时候露出只看 actions.ts 的 topicCustodyFlags；这里放双端共用的文案、发件和手机页头下的提示条，交回确认框在 CustodyHandBack.tsx（点开才加载）。
 * 和「托管设置」（问题卡要不要自动按推荐项推进的档位，topic_autonomy）是两回事：这里只管这个话题由负责人还是由你本人跟进。
 */
import React, { useCallback } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { CornerUpLeft } from 'lucide-react';
import { toast } from 'sonner';
import type { TopicCustody } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import type { TopicCustodyFlags } from './actions';
import { sendOp } from './sendOp';

export const CUSTODY_WORDS = {
  owner: '你在亲自跟进',
  lead: '负责人在跟进',
  handBack: '交回负责人托管',
  takeOver: '我来接管',
  handBackSub: '交给负责人接着推进，你一发话就转回你来跟',
  takeOverSub: '问题卡直接找你，负责人不再派活或代答',
  /** 手机 ⋯ 面板那一项的小字：面板窄，状态和后果写在一行里，不另挂标签 */
  handBackLine: '你在亲自跟进 · 交给负责人接着推进',
  takeOverLine: '负责人在跟进 · 接管后问题卡直接找你',
  strip: '你在亲自跟进，负责人不插手',
} as const;

/** 发 topic_custody 并弹回执；成功返回 true（页面的托管态随 Bridge 推来的话题条目更新） */
export async function sendCustody(qc: QueryClient, topicKey: string, custody: TopicCustody, note: string = ''): Promise<boolean> {
  const res = await sendOp(
    { op_id: newOpId(), kind: 'topic_custody', topic_key: topicKey, payload: note ? { custody, note } : { custody } },
    qc,
  );
  if (res.phase === 'done') {
    toast.success(res.message || (custody === 'delegated' ? '已交回负责人托管' : '已切为你亲自跟进'));
    return true;
  }
  toast.error(res.message || (custody === 'delegated' ? '没交回去，请稍后再试' : '没接管成，请稍后再试'));
  return false;
}

/** 「我来接管」：可逆（随时能交回），点了直接发，不再弹确认 */
export function useTakeOver(topicKey: string): () => void {
  const qc = useQueryClient();
  return useCallback((): void => {
    if (topicKey) void sendCustody(qc, topicKey, 'owner_driven');
  }, [qc, topicKey]);
}

/** 手机页头下的一行提示：你在亲自跟进时露出「交回负责人托管」（负责人托管时不占地方，入口在 ⋯ 面板） */
export const CustodyPhoneStrip: React.FC<{ flags: TopicCustodyFlags; onHandBack: () => void }> = ({ flags, onHandBack }) => {
  if (!flags.handBack) return null;
  return (
    <div className="cust-strip" data-testid="mobile-custody-strip">
      <span className="cust-strip-tx">{flags.handBackBlocked || CUSTODY_WORDS.strip}</span>
      <button
        type="button"
        className="btn sm"
        disabled={Boolean(flags.handBackBlocked)}
        onClick={onHandBack}
        data-testid="mobile-custody-handback"
      >
        <CornerUpLeft size={13} aria-hidden="true" />
        <span>{CUSTODY_WORDS.handBack}</span>
      </button>
    </div>
  );
};
