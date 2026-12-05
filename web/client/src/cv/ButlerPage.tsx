import React, { useCallback, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Plus } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { MemberMenu } from './MemberMenu';
import { RoleAvatar } from './RoleAvatar';
import { SessionChip } from './SessionChip';
import { Pill } from './ui';
import { engineText, isRunning, isWaiting, pref, setPref, toneOf } from './lib';

type ButlerScope = 'all' | 'butler';

const ButlerPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data } = useSnapshot();
  const launchOn: boolean = !!useSettings().data?.data?.launch;
  const [params, setParams] = useSearchParams();
  const [savedScope, setSavedScope] = useState<ButlerScope>(() => (pref('butler.scope', 'all') === 'butler' ? 'butler' : 'all'));
  const urlView: string | null = params.get('view');
  const scope: ButlerScope = urlView === 'butler' ? 'butler' : urlView === 'all' ? 'all' : savedScope;

  const setScope = useCallback((next: ButlerScope): void => {
    setPref('butler.scope', next);
    setSavedScope(next);
    setParams((prev: URLSearchParams) => {
      if (!prev.has('view')) return prev;
      const updated = new URLSearchParams(prev);
      updated.set('view', next);
      return updated;
    }, { replace: true });
  }, [setParams]);

  const room = useMemo(() => ({ scope, onShowAll: () => setScope('all') }), [scope, setScope]);
  const key: string | null = data?.butler_key ?? null;
  const t = data?.topics.find((x) => x.key === key);
  const busy: boolean = !!t && (isRunning(t) || isWaiting(t));

  const scopeToggle: React.ReactNode = (
    <div className="bt-seg" role="tablist" aria-label="时间线范围" data-testid="butler-scope-toggle">
      <button
        type="button"
        role="tab"
        aria-selected={scope === 'all'}
        className={scope === 'all' ? 'on' : ''}
        data-testid="butler-scope-all"
        onClick={() => setScope('all')}
      >
        全部
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={scope === 'butler'}
        className={scope === 'butler' ? 'on' : ''}
        data-testid="butler-scope-only"
        onClick={() => setScope('butler')}
      >
        只看管家
      </button>
    </div>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head
        title="管家"
        tags={<span className="pj-av-static"><RoleAvatar name="butler" size={24} /></span>}
        sub={desktop && t && engineText(t) ? engineText(t) : undefined}
        badge={t && busy ? <Pill tone={toneOf(t)} big /> : undefined}
        right={key ? (
          <>
            {scopeToggle}
            {!desktop && launchOn ? (
              <Link to="/new" className="btn sm bt-new-m" aria-label="新建话题" title="新建话题" data-testid="butler-mobile-new-btn">
                <Plus aria-hidden="true" />
              </Link>
            ) : null}
            <SessionChip topic={t} />
            <MemberMenu />
          </>
        ) : undefined}
      />
      {key ? (
        <Conversation
          key={key}
          topicKey={key}
          mode="chat"
          who="管家"
          butler
          room={room}
          placeholder="发消息给管家，或输入 @ 提及成员、话题"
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
