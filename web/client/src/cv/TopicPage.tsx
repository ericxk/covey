import React, { startTransition, useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { PanelRight, Share2, X } from 'lucide-react';
import type { SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot, useSnapshotLive, useTurns } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { Pill } from './ui';
import { engineText, harnessTitle, toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  isRunningTurn,
  openQuestionKeys,
  resolveTopicHeadTone,
  resolveTopicRunning,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { MobileProgress, MobileTopicMemory, ProgressRail, TopicOverview } from './TopicOverview';
import { isRepoMode, repoLabel } from './launchRepos';
import { TopicBadge } from './RoleAvatar';
import { SessionChip } from './SessionChip';
import { withTurnsConfig } from '../data/feedPage';
import { lastAgent } from './topicText';
import { enterHold, hasOpenAsk, topicKeyOf } from './topicSlot';
import { headAction, type HeadAction } from './railTabs';
import { PinButton, useCanPin } from './PinBits';
import { TitleEdit } from './TitleEdit';
import { byMember, groupLine, isLeftGroup, readonlyWords, starterWords, topicAllows } from './groups';
import { scrollBehavior } from './scrollMotion';
import { ArchiveFetch, fetchWanted } from './ArchiveFetch';

/** 网页上只能看的话题（如机器人已不在该群）：说明原因，仍支持置顶、改名与记为看过 */
const ReadOnlyBar: React.FC<{ t: SnapshotTopic }> = ({ t }) => (
  <div className="g-ro" role="note" data-testid="topic-readonly-bar">
    <span>{readonlyWords(t)}</span>
    {t.chat?.open_url ? (
      <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">
        {isLeftGroup(t) ? '打开原群查看' : '在飞书打开'}
      </a>
    ) : null}
  </div>
);

/** 页头：T 号、标题、状态和轮次；右侧精简元信息、专项入口、按需「进度与产物」抽屉钮和主按钮 */
const TopicHead: React.FC<{
  t: SnapshotTopic | undefined;
  qKeys: ReadonlySet<string>;
  workspace: string;
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  lastStatus?: string;
  drawerCount: string;
  onOpenDrawer: () => void;
}> = ({ t, qKeys, workspace, turnsReady, running, failed, lastStatus, drawerCount, onOpenDrawer }) => {
  const desktop: boolean = useIsDesktop();
  const canPin: boolean = useCanPin();
  const snapLive: boolean = useSnapshotLive();
  const { data: settings } = useSettings();
  const launch = settings?.data?.launch;
  if (!t) return <Head title="话题" back="/" />;
  // 置顶（v59）：普通话题且允许置顶时显示；手机顶栏省略文字留出标题和会话胶囊空间
  const pin = canPin && t.kind === 'topic' && topicAllows(t, 'topic_pin') ? <PinButton t={t} className="btn sm a-hpin" label={desktop} /> : null;
  // 停住的跟看板走，且轮次就绪后与 turns 单源对齐，不再被滞后快照拖回“在做”
  const tn: ToneKey = resolveTopicHeadTone({
    topic: t,
    baseTone: selectTopicView(t, { qKeys, live: snapLive }).tone,
    turnsReady,
    running,
    failed,
    pressing: selectStopPressing(t),
    lastStatus,
    snapLive,
    qKeys,
  });
  const word: string = toneWord(tn);
  const stateText: string = t.round ? `${word} · 第 ${t.round} 轮` : word;
  // 手机顶栏右侧已展示状态胶囊，副标题不再重复同一状态词
  const mobileSub: string = [groupLine(t), t.round ? `第 ${t.round} 轮` : ''].filter(Boolean).join(' · ');
  const started: string = t.started_at ? `${shortTime(t.started_at).split(' ')[0]} 起` : '';
  const place: string = repoLabel(t.repos) || (launch && !isRepoMode(launch) ? workspace : '');
  const meta: string = [groupLine(t), engineText(t), place, started].filter(Boolean).join(' · ');
  const act: HeadAction | null = headAction(tn);
  const shown: HeadAction | null = act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  const go = (): void => {
    if (act?.target === 'question') document.getElementById('a-question')?.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
    else [...document.querySelectorAll('.rc-btns')].pop()?.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
  };
  const badgeEl: React.ReactNode = (
    <>
      <Pill tone={tn} text={desktop ? stateText : word} />
      {byMember(t) ? <span className="tag" data-testid="topic-member-tag">{starterWords(t)}</span> : null}
      {isLeftGroup(t) ? <span className="tag" data-testid="topic-left-tag">已退群</span> : null}
    </>
  );
  return (
    <Head
      title={desktop || !t.number ? <TitleEdit t={t} /> : <><TopicBadge number={t.number} /><TitleEdit t={t} /></>}
      sub={desktop ? undefined : (mobileSub || undefined)}
      back={desktop ? undefined : t.project_key ? `/projects/${encodeURIComponent(t.project_key)}` : '/'}
      tags={t.number && desktop ? <TopicBadge number={t.number} /> : undefined}
      badge={badgeEl}
      right={
        desktop ? (
          <span className="a-hmeta" title={meta || undefined}>
            <span>{meta}</span>
            {t.project_key ? (
              <Link className="btn sm" to={`/projects/${encodeURIComponent(t.project_key)}`}>
                <Share2 /> 在专项里看
              </Link>
            ) : null}
            {t.chat?.open_url ? <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : null}
            {pin}
            <SessionChip topic={t} />
            <button type="button" className="btn sm tdr-btn" onClick={onOpenDrawer} data-testid="topic-drawer-open">
              <PanelRight aria-hidden="true" />
              <span>进度与产物</span>
              {drawerCount ? <span className="tdr-n">{drawerCount}</span> : null}
            </button>
            {shown ? <button type="button" className="btn pri sm a-hact" onClick={go}>{shown.label}</button> : null}
          </span>
        ) : t.session || pin ? (
          <span className="a-mright">
            <SessionChip topic={t} />
            {pin}
          </span>
        ) : undefined
      }
    />
  );
};

const TopicPage: React.FC = () => {
  const loc = useLocation();
  const key: string = topicKeyOf(loc.pathname);
  // 768–1023 的电脑外壳没有右栏：进度和总览照手机放在对话最上面（T1253）
  const wide: boolean = useIsWide();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const { data, isPlaceholderData } = useTurns(key);
  // “去回答”第 0 帧（T1081 三期）：进一个有题在等的话题时，先只画页头、问题卡（快照里的题，能直接点答）和输入框；
  // 对话、总览、配置栏、右栏下一帧（rAF + 低优先级）再补。只在进这个话题的那一下决定，停在页里时来了新题不再“先收起来”
  // 地址带 ?seq=、?turn=、?collab=（要定位到某一轮）时不先收起对话（T1120 F1：收起的那一帧定位找不到目标，放开后落到页底）
  const asking: boolean = hasOpenAsk(snap?.questions, key);
  const holdNow: boolean = enterHold(asking, loc.search);
  const [seenKey, setSeenKey] = useState<string>(key);
  const [holdKey, setHoldKey] = useState<string>(holdNow ? key : '');
  if (seenKey !== key) {
    setSeenKey(key);
    setHoldKey(holdNow ? key : '');
  }
  const hold: boolean = !!key && holdKey === key;
  useEffect(() => {
    if (!hold) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setHoldKey('')));
    return () => window.cancelAnimationFrame(id);
  }, [hold]);
  // 方案 1：话题页不再常驻右侧 300px 进度栏挤压对话；改为按需滑出抽屉，带 ?rail= 参数时自动展开
  const hasRailParam: boolean = new URLSearchParams(loc.search).has('rail');
  const [drawerOpen, setDrawerOpen] = useState<boolean>(hasRailParam);
  useEffect(() => {
    if (hasRailParam) setDrawerOpen(true);
  }, [hasRailParam, key]);
  useEffect(() => {
    if (!drawerOpen) return undefined;
    const onEsc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setDrawerOpen(false);
    };
    window.addEventListener('keydown', onEsc);
    return () => window.removeEventListener('keydown', onEsc);
  }, [drawerOpen]);
  const qKeys: Set<string> = openQuestionKeys(snap);
  // 精简快照里归档话题没有 config：退回轮次接口回的完整 topic.config（换配置栏照旧有东西画）
  const t: SnapshotTopic | undefined = withTurnsConfig(snap?.topics.find((x: SnapshotTopic) => x.key === key), data?.topic);
  const turnsReady: boolean = !!data && !isPlaceholderData;
  const turns: TurnView[] = turnsReady ? (data?.turns ?? []) : [];
  const last: TurnView | undefined = lastAgent(turns);
  const hasRunningTurn: boolean = turns.some(isRunningTurn);
  const running: boolean = turnsReady
    ? hasRunningTurn
    : resolveTopicRunning({ turnsReady: false, turns, snapTopic: t, qKeys });
  const failed: boolean = !running && isFailedTurn(last?.status);
  const workspace: string = data?.topic.workspace ?? '';
  const hn: string = harnessTitle(t) || '它';
  const placeholder: string = running
    ? desktop ? `补充说明，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}将在本轮看到` : '补充说明…'
    : desktop ? `发消息给 ${hn}，开启新一轮` : '发消息…';
  const drawerCount: string = t?.progress?.plan_total
    ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total}`
    : '';
  // 超过 30 天、网页上没有的话题（搜索里点了带 ?fetch=1 来）：先取回，有了再画对话
  if (!t && fetchWanted(loc.search)) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <ArchiveFetch topicKey={key} here={false} />
        </div>
      </div>
    );
  }
  return (
    <div className="a-topic">
      <div className="a-center">
        {t && fetchWanted(loc.search) ? <ArchiveFetch topicKey={key} here /> : null}
        <TopicHead t={t} qKeys={qKeys} workspace={workspace} turnsReady={turnsReady} running={running} failed={failed} lastStatus={last?.status} drawerCount={drawerCount} onOpenDrawer={() => setDrawerOpen(true)} />
        <Conversation
          key={key}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          hold={hold}
          readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}
          // 总览卡是对话最上面的一块，随对话滚走
          lead={
            desktop && wide ? (
              <div className="a-ovlead">
                <TopicOverview topicKey={key} />
              </div>
            ) : (
              <>
                <TopicOverview topicKey={key} mobile />
                <MobileProgress topicKey={key} />
              </>
            )
          }
          tail={desktop && wide ? undefined : <MobileTopicMemory topicKey={key} />}
        />
      </div>
      {desktop && drawerOpen ? (
        <div className="tdr-mask" role="presentation" onClick={(e: React.MouseEvent) => { if (e.target === e.currentTarget) setDrawerOpen(false); }}>
          <div className="tdr-drawer" role="dialog" aria-label="进度与产物" data-testid="topic-drawer">
            <div className="tdr-head">
              <b>进度与产物</b>
              <button type="button" className="tdr-close" aria-label="关闭抽屉" onClick={() => setDrawerOpen(false)}>
                <X aria-hidden="true" />
              </button>
            </div>
            <ProgressRail topicKey={key} />
          </div>
        </div>
      ) : null}
    </div>
  );
};
export default TopicPage;
