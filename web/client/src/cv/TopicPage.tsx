import React, { startTransition, useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Share2 } from 'lucide-react';
import type { SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { ConfigBar } from './ConfigBar';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { Pill } from './ui';
import { engineText, harnessTitle, isRunning, isWaiting, toneOf, toneWord, type ToneKey } from './lib';
import { MobileProgress, ProgressRail, TopicOverview } from './TopicOverview';
import { PaneHandle } from './PaneHandle';
import { repoLabel } from './launchRepos';
import { TOPIC_RAIL } from './panes';
import { TopicBadge } from './RoleAvatar';
import { withTurnsConfig } from '../data/feedPage';
import { lastAgent, listTone, stopPressing } from './topicText';
import { enterHold, hasOpenAsk, topicKeyOf } from './topicSlot';
import { headAction, type HeadAction } from './railTabs';
import { PinButton, useCanPin } from './PinBits';
import { TitleEdit } from './TitleEdit';
import { groupLine, READONLY_WORDS, topicAllows } from './groups';
import { scrollBehavior } from './scrollMotion';

/** v61：群里的话题在网页上不能说话时（ops 里没有 say），输入框换成这一行：为什么，和「在飞书打开」那个群 */
const ReadOnlyBar: React.FC<{ t: SnapshotTopic }> = ({ t }) => (
  <div className="g-ro" role="note">
    <span>{READONLY_WORDS}</span>
    {t.chat?.open_url ? <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : null}
  </div>
);

/** 页头：T 号、标题、状态和轮次；右边一行小字（Harness · 模型 · 工作区 · 几号起）。token 总数这类挪进每轮的“过程” */
const TopicHead: React.FC<{ t: SnapshotTopic | undefined; workspace: string; failed: boolean }> = ({ t, workspace, failed }) => {
  const nav = useNavigate();
  const desktop: boolean = useIsDesktop();
  const canPin: boolean = useCanPin();
  if (!t) return <Head title="话题" back="/" />;
  // 置顶（v59）：普通话题才有；电脑放在右边那行小字里、主按钮左边，手机放在页头右边
  const pin = canPin && t.kind === 'topic' ? <PinButton t={t} className="btn sm a-hpin" label /> : null;
  // 停住的跟看板走：看板不列了（看过、点了不管了）就是灰的“已停止”，不再是红的“停住了”（T550 P1-4）
  const tn: ToneKey = failed && !isRunning(t) && !isWaiting(t) ? (stopPressing(t) ? 'stopped' : 'cancelled') : listTone(t);
  const word: string = toneWord(tn);
  const stateText: string = t.round ? `${word} · 第 ${t.round} 轮` : word;
  const started: string = t.started_at ? `${shortTime(t.started_at).split(' ')[0]} 起` : '';
  // v61：群里的话题先写“# 群名 · 谁发起”
  const meta: string = [groupLine(t), engineText(t), repoLabel(t.repos) || workspace, started].filter(Boolean).join(' · ');
  // 页头主按钮（U33）：球在你手上时才有，点了滚到要做的那一处
  const act: HeadAction | null = headAction(tn);
  // v61 群里的话题：网页上不能答题、不能检查并继续时（ops），不画这个主按钮
  const shown: HeadAction | null = act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  const go = (): void => {
    if (act?.target === 'question') document.getElementById('a-question')?.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
    else [...document.querySelectorAll('.rc-btns')].pop()?.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
  };
  return (
    <Head
      title={desktop || !t.number ? <TitleEdit t={t} /> : <><TopicBadge number={t.number} /><TitleEdit t={t} /></>}
      sub={desktop ? undefined : t.chat ? `${groupLine(t)} · ${stateText}` : stateText}
      back={desktop ? undefined : t.project_key ? `/projects/${encodeURIComponent(t.project_key)}` : '/'}
      tags={t.number && desktop ? <TopicBadge number={t.number} /> : undefined}
      badge={<Pill tone={tn} text={desktop ? stateText : word} />}
      right={
        desktop ? (
          <span className="a-hmeta">
            <span>{meta}</span>
            {t.project_key ? (
              <a className="btn sm" role="button" onClick={() => nav(`/projects/${encodeURIComponent(t.project_key ?? '')}`)}>
                <Share2 /> 在专项里看
              </a>
            ) : null}
            {t.chat?.open_url ? <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : null}
            {pin}
            {shown ? <button type="button" className="btn pri sm a-hact" onClick={go}>{shown.label}</button> : null}
          </span>
        ) : pin ?? undefined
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
  const { data } = useTurns(key);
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
  // 精简快照里归档话题没有 config：退回轮次接口回的完整 topic.config（换配置栏照旧有东西画）
  const t: SnapshotTopic | undefined = withTurnsConfig(snap?.topics.find((x: SnapshotTopic) => x.key === key), data?.topic);
  const turns: TurnView[] = data?.turns ?? [];
  const last: TurnView | undefined = lastAgent(turns);
  const running: boolean = (!!t && isRunning(t)) || turns.some((x: TurnView) => x.status === 'running');
  const failed: boolean = !running && last?.status === 'failed';
  const workspace: string = data?.topic.workspace ?? '';
  const hn: string = harnessTitle(t) || '它';
  const placeholder: string = running
    ? desktop ? `补充说明，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}将在本轮看到` : '补充说明…'
    : desktop ? `发消息给 ${hn}，开启新一轮` : '发消息…';
  // 输入框下沿的配置栏：有 config（v20）时点开能换配置；在做或排队时面板里不能确认
  const busy: boolean = running || (!!t && toneOf(t) === 'queued');
  const config = <ConfigBar topic={t} workspace={workspace} busy={busy} />;
  return (
    <div className="a-topic">
      <div className="a-center">
        <TopicHead t={t} workspace={workspace} failed={failed} />
        <Conversation
          key={key}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          config={hold ? null : config}
          hold={hold}
          readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}
          // 总览卡是对话最上面的一块，随对话滚走（用户定的）：以前电脑上往下滚它就收起，对话区跟着窜，滚 40px 内容动 156px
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
        />
      </div>
      {desktop && wide ? <PaneHandle spec={TOPIC_RAIL} /> : null}
      {/* 第 0 帧（hold）右栏先占好位置（T1253）：晚一帧再出来会把主栏挤窄，整栏内容左右挪（话题页首屏位移 0.11） */}
      {desktop && wide ? (hold ? <aside className="a-rail" aria-hidden="true" /> : <ProgressRail topicKey={key} />) : null}
    </div>
  );
};
export default TopicPage;
