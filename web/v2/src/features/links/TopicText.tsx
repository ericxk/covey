/**
 * 通用正文渲染器（TopicText）：
 * 将普通文本与纯 T 号行内代码自动转为站内 <TopicChip>，保留段落换行且纯 React 渲染防注入。
 */
import * as React from 'react';
import type { HubClient } from '@v2/net';
import { cn } from '@v2/ui';
import { splitTopicRefs } from './topicRef';
import { TopicChip } from './TopicChip';

export interface TopicTextProps {
  text: string;
  clickMode?: 'rail' | 'navigate';
  hubClient?: HubClient;
  className?: string;
  preserveLines?: boolean;
}

export function TopicText({
  text,
  clickMode = 'rail',
  hubClient,
  className,
  preserveLines = true,
}: TopicTextProps): React.ReactElement {
  const segments = React.useMemo(() => splitTopicRefs(text), [text]);

  return (
    <span className={cn(preserveLines && 'whitespace-pre-wrap break-words', className)}>
      {segments.map((seg, idx) => {
        if (seg.kind === 'topic') {
          return (
            <TopicChip
              key={`t-${idx}-${seg.number}`}
              number={seg.number}
              codeLike={seg.codeLike}
              compact
              clickMode={clickMode}
              hubClient={hubClient}
              className="mx-0.5"
            />
          );
        }
        if (seg.kind === 'code') {
          return (
            <code
              key={`c-${idx}`}
              className="rounded-[4px] bg-inset px-1 py-0.5 font-mono text-[12px] text-ink"
            >
              {seg.value}
            </code>
          );
        }
        return <React.Fragment key={`s-${idx}`}>{seg.value}</React.Fragment>;
      })}
    </span>
  );
}
