import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Link2, MoreHorizontal, Plus } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { butlerActionFlags, butlerHref, copyActionLink, useActionCaps } from './actions';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { MemberMenu } from './MemberMenu';
import { RoleAvatar } from './RoleAvatar';
import { SessionChip } from './SessionChip';
import { Sheet } from './m/Sheet';
import { Pill } from './ui';
import { engineText, isRunning, isWaiting, toneOf } from './lib';

const ButlerPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data } = useSnapshot();
  const caps = useActionCaps();
  const flags = butlerActionFlags(caps);
  const [moreOpen, setMoreOpen] = useState<boolean>(false);

  const room = useMemo(() => ({}), []);
  const key: string | null = data?.butler_key ?? null;
  const t = data?.topics.find((x) => x.key === key);
  const busy: boolean = !!t && (isRunning(t) || isWaiting(t));
  const hasMoreMenu: boolean = Boolean(t?.session || flags.newTopic || flags.copyLink);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head
        title="管家"
        tags={<span className="pj-av-static"><RoleAvatar name="butler" size={24} /></span>}
        sub={desktop && t && engineText(t) ? engineText(t) : undefined}
        badge={desktop && t && busy ? <Pill tone={toneOf(t)} big /> : undefined}
        right={key ? (
          desktop ? (
            <>
              <SessionChip topic={t} />
              <MemberMenu />
            </>
          ) : (
            <>
              <MemberMenu />
              {hasMoreMenu ? (
                <button
                  type="button"
                  className="mtop-more"
                  aria-label="管家更多操作"
                  aria-expanded={moreOpen}
                  onClick={() => setMoreOpen(true)}
                  data-testid="butler-more-btn"
                >
                  <MoreHorizontal aria-hidden="true" />
                </button>
              ) : null}
            </>
          )
        ) : undefined}
      />
      {!desktop && key && hasMoreMenu ? (
        <Sheet open={moreOpen} onClose={() => setMoreOpen(false)} title="管家大厅">
          {t?.session ? (
            <div className="tm-meta">
              <div className="tm-sess">
                <span className="tm-sess-lbl">会话上下文</span>
                <SessionChip topic={t} />
              </div>
            </div>
          ) : null}
          <div className="tm-list">
            {flags.newTopic ? (
              <Link to="/new" className="tm-item" onClick={() => setMoreOpen(false)} data-testid="butler-mobile-new-btn">
                <Plus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>新建话题</span>
                  <span className="tm-item-sub">直接开启一条独立话题或专项子话题</span>
                </span>
              </Link>
            ) : null}
            {flags.copyLink ? (
              <button
                type="button"
                className="tm-item"
                data-testid="butler-more-copy-link"
                onClick={() => {
                  copyActionLink(butlerHref());
                  setMoreOpen(false);
                }}
              >
                <Link2 aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>复制链接</span>
                </span>
              </button>
            ) : null}
          </div>
        </Sheet>
      ) : null}
      {key ? (
        <Conversation
          key={key}
          topicKey={key}
          mode="chat"
          who="管家"
          butler
          room={room}
          placeholder={desktop ? '发消息给管家，或输入 @ 提及成员、话题' : '给管家发消息，或 @ 成员'}
        />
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
