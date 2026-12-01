import React from 'react';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { useLaunchBox } from './launch';
import { Conversation } from './Conversation';
import { LabSwitch, RoomLab } from './RoomLab';
import { useRoomLab } from './roomLab';
import { Head } from './Shell';
import { MemberMenu } from './MemberMenu';
import { SessionChip } from './SessionChip';
import { Pill } from './ui';
import { engineText, isRunning, isWaiting, toneOf } from './lib';

/** 大厅：整条时间线，不按负责人筛 */
const ROOM = {};

const ButlerPage: React.FC = () => {
  const { data } = useSnapshot();
  const key: string | null = data?.butler_key ?? null;
  const t = data?.topics.find((x) => x.key === key);
  const launch = useLaunchBox();
  const busy: boolean = !!t && (isRunning(t) || isWaiting(t));
  // 实验版「席位台」（T1086，U32）：开关记在这台浏览器，关着时和原来一样
  const lab: boolean = useRoomLab();
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="大厅" sub={t && engineText(t) ? `管家 ${engineText(t)}` : undefined} badge={t && busy ? <Pill tone={toneOf(t)} big /> : undefined} right={key ? <><LabSwitch on={lab} /><SessionChip topic={t} /><MemberMenu /></> : undefined} />
      {key && lab ? (
        <RoomLab butlerKey={key} launch={launch} />
      ) : key ? (
        <Conversation key={key} topicKey={key} mode="chat" who="管家" butler room={ROOM} placeholder="发消息给管家，或输入 @ 提及成员、话题" launch={launch} />
      ) : (
        // 空状态照 docs/ui.md 第 7 节：说真的，说下一步做什么
        <div className="nb-empty">
          <b>暂无对话</b>
          <span>在飞书私聊发送消息后，对话记录会显示在这里。</span>
        </div>
      )}
    </div>
  );
};
export default ButlerPage;
