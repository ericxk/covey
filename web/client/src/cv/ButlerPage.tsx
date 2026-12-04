import React from 'react';
import type { BatonChain, SnapshotProject } from '@shared/api.interface';
import { useDiscussions, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { useLaunchBox } from './launch';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { MemberMenu } from './MemberMenu';
import { SessionChip } from './SessionChip';
import { Pill } from './ui';
import { engineText, isRunning, isWaiting, toneOf } from './lib';
import { BatonBar } from './DiscussionBits';
import { roomLive } from './discussionView';
import { leadCall } from './room';
import { RoleAvatar } from './RoleAvatar';
import { canDo } from './webOps';

/** 大厅里同时 @ 几位负责人、依次接手（v66 接力）时的一条：谁在回、后面排着谁、「停止接力」（discuss_stop {room: true}）。
 *  接力或讨论组开着（讨论组列表里带着大厅的接力）才取；没有在走的接力时什么都不画 */
const HallBaton: React.FC = () => {
  const s = useSettings().data?.data;
  const on: boolean = !!s?.discussions && (s.discussions.baton || s.discussions.on);
  const q = useDiscussions(on);
  const { data: snap } = useSnapshot();
  const live: BatonChain[] = on ? roomLive(q.data?.data.room.chains) : [];
  const chain: BatonChain | undefined = live.find((c: BatonChain) => c.state === 'running') ?? live[0];
  if (!chain) return null;
  const lead = (k: string): SnapshotProject | undefined => snap?.projects.find((p: SnapshotProject) => p.key === k);
  return (
    <div className="dz-hall">
      <BatonBar
        chain={chain}
        name={(k: string) => { const p = lead(k); return p ? leadCall(p) : '负责人'; }}
        face={(k: string) => <RoleAvatar name={lead(k)?.avatar} size={16} />}
        stop={canDo(s?.ops, 'discuss_stop') ? { room: true } : null}
      />
    </div>
  );
};

/** 大厅：整条时间线，不按负责人筛 */
const ROOM = {};

const ButlerPage: React.FC = () => {
  const { data } = useSnapshot();
  const key: string | null = data?.butler_key ?? null;
  const t = data?.topics.find((x) => x.key === key);
  const launch = useLaunchBox();
  const busy: boolean = !!t && (isRunning(t) || isWaiting(t));
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="大厅" sub={t && engineText(t) ? `管家 ${engineText(t)}` : undefined} badge={t && busy ? <Pill tone={toneOf(t)} big /> : undefined} right={key ? <><SessionChip topic={t} /><MemberMenu /></> : undefined} />
      {key ? <HallBaton /> : null}
      {key ? (
        <Conversation key={key} topicKey={key} mode="chat" who="管家" butler room={ROOM} placeholder="发消息给管家，或输入 @ 提及成员、话题" launch={launch} />
      ) : (
        // 空状态照 docs/ui.md 第 7 节：说真的，说下一步做什么
        <div className="nb-empty">
          <b>还没有和管家的对话</b>
          <span>在飞书私聊里跟 Covey 说一句要做的事，对话会出现在这里。</span>
        </div>
      )}
    </div>
  );
};
export default ButlerPage;
