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
import { SchedulerBackupBar } from './SchedulerBackupBar';
import { SessionChip } from './SessionChip';
import { Sheet } from './m/Sheet';
import { Pill } from './ui';
import { engineText, isRunning, isWaiting, toneOf, toneWord } from './lib';
import { shortModelLabel } from './mobileLobby';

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
  const activeLeads: number = useMemo(
    () => (data?.topics ?? []).filter((x) => x.kind === 'lead' && isRunning(x)).length,
    [data?.topics],
  );
  const mobileSub: React.ReactNode = useMemo(() => {
    if (desktop) return undefined;
    if (t && busy) {
      const tn = toneOf(t);
      return (
        <>
          <span className="short">大厅管家</span>
          <span className="m-conv-sub-sep">·</span>
          <span className={`m-conv-sub-txt tone-${tn}`}>{toneWord(tn)}</span>
        </>
      );
    }
    if (activeLeads > 0) {
      return (
        <>
          <span className="short">大厅管家</span>
          <span className="m-conv-sub-sep">·</span>
          <span className="m-conv-sub-txt tone-running">{activeLeads} 位负责人在做</span>
        </>
      );
    }
    return <span className="short">大厅管家</span>;
  }, [desktop, t, busy, activeLeads]);
  const butlerShortModel: string = t ? shortModelLabel(t.model_name || engineText(t)) : '';
  const hasMoreMenu: boolean = Boolean(t?.session || flags.newTopic || flags.copyLink);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head
        title="管家"
        back={desktop ? undefined : '/lobby'}
        tags={<span className="pj-av-static"><RoleAvatar name="butler" size={desktop ? 24 : 20} /></span>}
        sub={desktop && t && engineText(t) ? engineText(t) : undefined}
        mSub={mobileSub}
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
      <SchedulerBackupBar role="butler" />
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
          mobileModelLabel={butlerShortModel}
          mobileModelTo="/settings/config"
          placeholder={desktop ? '发消息给管家，或输入 @ 提及成员、话题' : '发消息，输入 @ 可提及管家或专项…'}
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
