/* 专项简报三大核心板块与双端单事脉络组件：
 * - 核心主线（置顶：没做完的主线动作各一行，断档的最先，写在跑几个、上次推进、下一步和停在哪；0 条零占位）；
 * - 等你（0 项零占位、同类暂缓聚合、直达处理）；
 * - 在推（桌面单线话题串 + 15 分钟并行并排 + 未完成里程碑虚线块 + 跨事前置可点跳 + 超 5 步折叠；
 *         手机 390/375 左侧 SVG 地铁纵轨：串行竖连、并行向右分叉汇流、热区 >= 48px、0 横向溢出）；
 * - 做完了（24 小时 | 3 天 | 7 天窗口自动降档、默认露 8 件、紧凑 T 号串与交付直达）；
 * - 点击展开（桌面原地展开、手机弹底部 Sheet，多分支单事展开含清晰分叉汇流小轨）。 */
import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Circle,
  CircleAlert,
  ExternalLink,
  MessageSquare,
} from 'lucide-react';
import type { ChecklistItem, LibraryItem, SnapshotTopic } from '@shared/api.interface';
import { Sheet } from './m/Sheet';
import { shortWhen } from './format';
import { topicHref } from './lib';
import { liveProgressNote } from './topicText';
import { ownerQuote } from './progressData';
import { waited } from './briefOne';
import { TONE_CLS, ITEM_WORD, itemKind, itemName } from './briefData';
import { TopicChip, TopicText, isInteractiveClickTarget } from './TopicChip';
import { scrollBehavior } from './scrollMotion';
import {
  DONE_PREVIEW_LIMIT,
  DONE_WINDOWS,
  type DetailBranchGraph,
  type DetailBranchLayer,
  type DoingLine,
  type DoneLine,
  type DoneWindow,
  type LineCrossDep,
  type LineMilestoneNode,
  type LineStep,
  type LineTopicNode,
  MAINLINE_LEFT_WORD,
  inWaitingFold,
  type MainlineLeft,
  type MainlineRow,
  type MainlineTone,
  type WaitingEntry,
  type WaitingGroup,
} from './briefLines';
import { deliverableDisplayName, isHttpUrl } from './BriefDeliverables';

export interface BriefGo {
  topic: (t: SnapshotTopic, quote: string) => void;
  lead: (quote: string) => void;
}

const topicUrl = (node: LineTopicNode): string =>
  node.topic ? topicHref(node.topic) : `/topics/${encodeURIComponent(node.key)}`;

const toneCls = (node: LineTopicNode): string => TONE_CLS[node.tone] ?? 'next';

const WaitingActionBtn: React.FC<{ entry: WaitingEntry; go: BriefGo }> = ({ entry, go }) => {
  const quote: string = entry.item
    ? ownerQuote(entry.item)
    : entry.topic
      ? `关于 T${entry.topic.number}「${entry.topic.title}」`
      : '';
  if (entry.kind === 'topic' || entry.kind === 'stopped') {
    return (
      <Link className="btn sm pri bl-act-btn" to={topicHref(entry.topic as SnapshotTopic)}>
        {entry.kind === 'topic' ? '去回答' : '去看看'}
      </Link>
    );
  }
  if (entry.topic) {
    return (
      <button type="button" className="btn sm pri bl-act-btn" onClick={() => go.topic(entry.topic as SnapshotTopic, quote)}>
        去 T{entry.topic.number} 说
      </button>
    );
  }
  return (
    <button type="button" className="btn sm pri bl-act-btn" onClick={() => go.lead(quote)}>
      {entry.kind === 'lead' ? '去回答' : '和负责人说'}
    </button>
  );
};

/** 板块 1：等你（0 项彻底零占位；同类暂缓自动聚成 1 行；每件事只列一次） */
export const WaitingSection: React.FC<{
  groups: readonly WaitingGroup[];
  totalCount: number;
  now: number;
  live: boolean;
  go: BriefGo;
}> = ({ groups, totalCount, now, live, go }) => {
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  if (!groups.length) return null;

  const toggleGroup = (k: string): void => {
    setOpenGroups((prev) => ({ ...prev, [k]: !prev[k] }));
  };

  return (
    <section className="bl-sec bl-wait-sec" aria-label="等你" data-testid="brief-waiting-section">
      <div className="bl-sh">
        <h3>等你</h3>
        <span className="bl-num is-wait short">{totalCount}</span>
      </div>
      <div className="bl-wait-list">
        {groups.map((g: WaitingGroup) => {
          const expanded: boolean = Boolean(openGroups[g.key]);
          const groupQuote: string = g.grouped
            ? `关于${g.title}（${g.entries.map((x) => (x.item ? itemName(x.item) : x.what)).join('、')}），同步下一步处理意见：`
            : '';
          return (
            <div
              key={g.key}
              className={`bl-wrow${g.grouped ? ' is-grouped' : ''}`}
              data-testid={g.grouped ? 'brief-waiting-group' : 'brief-waiting-item'}
            >
              <div className="bl-wmain">
                <div className="bl-whead">
                  <i className="bl-dot tone-waiting" aria-hidden="true" />
                  <div className="bl-wtx">
                    <b className="bl-wtitle"><TopicText text={g.title} /></b>
                    {g.sub ? <span className="bl-wsub"><TopicText text={g.sub} /></span> : null}
                  </div>
                </div>
                {live && g.since ? (
                  <span className="bl-since short">已等 {waited(now - g.since)}</span>
                ) : null}
                <div className="bl-wbtns">
                  {g.grouped ? (
                    <>
                      <button
                        type="button"
                        className="btn sm bl-act-btn"
                        aria-expanded={expanded}
                        data-testid="brief-waiting-group-toggle"
                        onClick={() => toggleGroup(g.key)}
                      >
                        <span>{expanded ? '收起明细' : `查看 ${g.entries.length} 项`}</span>
                        {expanded ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
                      </button>
                      <button
                        type="button"
                        className="btn sm pri bl-act-btn"
                        onClick={() => go.lead(groupQuote)}
                      >
                        和负责人说
                      </button>
                    </>
                  ) : (
                    <WaitingActionBtn entry={g.primary} go={go} />
                  )}
                </div>
              </div>
              {g.grouped && expanded ? (
                <div className="bl-wchildren" data-testid="brief-waiting-group-items">
                  {g.entries.map((sub: WaitingEntry) => (
                    <div key={sub.key} className="bl-wchild">
                      <div className="bl-wtx">
                        <span className="bl-wchild-title">
                          {sub.actionTitle ? <><TopicText text={sub.where} /> · </> : null}
                          <TopicText text={sub.item ? itemName(sub.item) : sub.what} />
                        </span>
                        {sub.item && sub.what && sub.what !== itemName(sub.item) ? (
                          <span className="bl-wsub"><TopicText text={sub.what} /></span>
                        ) : null}
                      </div>
                      {live && sub.since ? (
                        <span className="bl-since short">已等 {waited(now - sub.since)}</span>
                      ) : null}
                      <WaitingActionBtn entry={sub} go={go} />
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </section>
  );
};

/** 主线断档几小时算（Covey core/project_actions.py STALL_SECONDS） */
const MAINLINE_STALL_HOURS = 2;
/** 状态胶囊的配色和「在推」卡片同一套（brief.css 的 pb-s-*）：断档红、等你琥珀、在推进蓝，其余灰 */
const MAINLINE_CLS: Record<MainlineTone, string> = {
  stalled: 'stop',
  owner: 'wait',
  running: 'run',
  quiet: 'next',
  paused: 'next',
};

/** 多久以前：不到 1 分写“刚刚” */
const agoWords = (sec: number): string => {
  const words: string = waited(sec);
  return words === '刚刚' ? words : `${words}前`;
};

const mainlineState = (row: MainlineRow, live: boolean): string => {
  if (row.tone === 'stalled') return live ? `断档 ${waited(row.stalledFor)}` : '断档';
  if (row.tone === 'owner') return '等你';
  if (row.tone === 'running') return '在推进';
  if (row.tone === 'paused') return '暂停';
  return '没话题在跑';
};

const MainlineLeftChip: React.FC<{ left: MainlineLeft; now: number; live: boolean }> = ({ left, now, live }) => {
  const name: string = left.node?.number ? `T${left.node.number}` : '一个话题';
  const words = (
    <>
      <span className="bl-tcode mono short">{name}</span>
      <span>{MAINLINE_LEFT_WORD[left.kind]}</span>
      {live && left.at ? <span className="bl-ml-ago">{agoWords(now - left.at)}</span> : null}
    </>
  );
  return left.node ? (
    <Link
      to={topicUrl(left.node)}
      className="bl-ml-left"
      title={`${name} ${left.node.title}`}
      data-testid="brief-mainline-left"
    >
      {words}
    </Link>
  ) : (
    <span className="bl-ml-left" data-testid="brief-mainline-left">{words}</span>
  );
};

/** 板块 0：核心主线（置顶；0 条零占位）。点名字跳到「在推」里这件事的脉络；断档的给一个按钮，把催补派的话带去负责人对话 */
export const MainlineSection: React.FC<{
  rows: readonly MainlineRow[];
  stalledCount: number;
  now: number;
  live: boolean;
  go: BriefGo;
  onJumpAction: (actionId: string) => void;
}> = ({ rows, stalledCount, now, live, go, onJumpAction }) => {
  if (!rows.length) return null;
  return (
    <section className="bl-sec bl-ml-sec" aria-label="核心主线" data-testid="brief-mainline-section">
      <div className="bl-sh">
        <h3>核心主线</h3>
        <span className="bl-num short">{rows.length}</span>
        {stalledCount > 0 ? (
          <span className="bl-ml-alert short" data-testid="brief-mainline-alert">
            {stalledCount} 条断档超 {MAINLINE_STALL_HOURS} 小时
          </span>
        ) : null}
      </div>
      <div className="bl-ml-list">
        {rows.map((row: MainlineRow) => {
          const quote: string = `主线「${row.title}」已经${live ? `断档 ${waited(row.stalledFor)}` : '断档'}，没有话题在跑。`
            + (row.nextStep ? `请按下一步「${row.nextStep}」补派一条。` : '请定下一步并补派一条。');
          return (
            <div
              key={row.id}
              className={`bl-ml-row is-${row.tone} pb-s-${MAINLINE_CLS[row.tone]}`}
              data-testid="brief-mainline-row"
              data-tone={row.tone}
            >
              <div className="bl-ml-main">
                <div className="bl-ml-head">
                  <span className="bl-st short" data-testid="brief-mainline-state">
                    <i className="bl-dot" aria-hidden="true" />
                    <span>{mainlineState(row, live)}</span>
                  </span>
                  <button
                    type="button"
                    className="bl-ml-title"
                    title="在「在推」里看这件事"
                    onClick={() => onJumpAction(row.id)}
                  >
                    {/* 按钮里不放 TopicText：它会把 T 号变成链接，链接不能套在按钮里 */}
                    {row.title}
                  </button>
                </div>
                <p className="bl-ml-line">
                  <span className="bl-ml-lbl short">下一步</span>
                  {row.nextStep ? (
                    <span className="bl-ml-text"><TopicText text={row.nextStep} /></span>
                  ) : (
                    <span className="bl-ml-text is-empty">负责人还没写</span>
                  )}
                </p>
                {row.paused ? (
                  <p className="bl-ml-line">
                    <span className="bl-ml-lbl short">暂停原因</span>
                    <span className="bl-ml-text"><TopicText text={row.paused} /></span>
                  </p>
                ) : null}
                <div className="bl-ml-meta">
                  <span className="short">在跑 {row.running}</span>
                  {row.tone !== 'running' && row.lastAt ? (
                    <span className="short">
                      上次推进 {live ? agoWords(now - row.lastAt) : shortWhen(row.lastAt, now)}
                    </span>
                  ) : null}
                  {row.leftovers.map((left: MainlineLeft) => (
                    <MainlineLeftChip key={`${left.kind}-${left.key}`} left={left} now={now} live={live} />
                  ))}
                </div>
              </div>
              {row.tone === 'stalled' ? (
                <div className="bl-wbtns">
                  <button
                    type="button"
                    className="btn sm pri bl-act-btn"
                    data-testid="brief-mainline-nudge"
                    onClick={() => go.lead(quote)}
                  >
                    让负责人补派
                  </button>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </section>
  );
};

/** 桌面单线话题节点（带 7px 状态点 + 等宽 T 号 + 短标题，点直达话题） */
const DesktopTopicChip: React.FC<{ node: LineTopicNode }> = ({ node }) => (
  <Link
    to={topicUrl(node)}
    className={`bl-tchip pb-s-${toneCls(node)}`}
    title={`${node.number ? `T${node.number} ` : ''}${node.title}（${node.word}）`}
    onClick={(e: React.MouseEvent) => e.stopPropagation()}
  >
    <i className="bl-dot" aria-hidden="true" />
    {node.number ? <span className="bl-tcode mono short">T{node.number}</span> : null}
    <span className="bl-tname">{node.title}</span>
  </Link>
);

/** 桌面未完成里程碑虚线块（跨事前置显示可点跳「等「某里程碑」」） */
const DesktopMilestoneChip: React.FC<{
  node: LineMilestoneNode;
  onJumpAction: (actionId: string) => void;
}> = ({ node, onJumpAction }) => (
  <span className={`bl-mchip pb-k-${node.itemKind}`} title={node.criterion}>
    <span className="bl-mhead">
      {node.itemKind === 'stop' || node.itemKind === 'wait' ? (
        <CircleAlert className="bl-mic" aria-hidden="true" />
      ) : (
        <Circle className="bl-mic" aria-hidden="true" />
      )}
      <span className="bl-mname">{node.name}</span>
    </span>
    {node.crossDeps.map((cd: LineCrossDep) => (
      cd.actionId ? (
        <button
          key={`${cd.actionId}:${cd.itemId}`}
          type="button"
          className="bl-dep short"
          data-testid="brief-cross-dep"
          title={cd.actionTitle ? `跳转到「${cd.actionTitle}」` : undefined}
          onClick={(e: React.MouseEvent) => {
            e.stopPropagation();
            onJumpAction(cd.actionId);
          }}
        >
          等「{cd.itemName}」
        </button>
      ) : (
        <span key={cd.itemId} className="bl-dep is-static short">
          等「{cd.itemName}」
        </span>
      )
    ))}
  </span>
);

/** 桌面横向单线串（15 分钟内并行上下并排 + 未完成里程碑虚线块 + 超 5 步折叠） */
const DesktopChain: React.FC<{
  line: DoingLine;
  chainOpen: boolean;
  onExpandChain: () => void;
  onJumpAction: (actionId: string) => void;
}> = ({ line, chainOpen, onExpandChain, onJumpAction }) => {
  const showFull: boolean = chainOpen || !line.chain.collapsed;
  const renderStep = (step: LineStep): React.ReactNode => {
    const parallel: boolean = step.nodes.length > 1;
    return (
      <span key={step.id} className={`bl-step${parallel ? ' is-par' : ''}`}>
        {step.nodes.map((n) =>
          n.kind === 'topic' ? (
            <DesktopTopicChip key={n.key} node={n} />
          ) : (
            <DesktopMilestoneChip key={n.id} node={n} onJumpAction={onJumpAction} />
          ),
        )}
      </span>
    );
  };

  if (!line.steps.length && !line.olderTopicCount) return null;

  return (
    <div className="bl-chain" data-testid="brief-desktop-chain">
      {showFull ? (
        line.steps.map((step: LineStep, idx: number) => (
          <span key={step.id} className="bl-step-unit">
            {idx > 0 ? <ArrowRight className="bl-arr" aria-hidden="true" /> : null}
            {renderStep(step)}
          </span>
        ))
      ) : (
        <>
          {line.chain.head.map((step: LineStep, idx: number) => (
            <span key={step.id} className="bl-step-unit">
              {idx > 0 ? <ArrowRight className="bl-arr" aria-hidden="true" /> : null}
              {renderStep(step)}
            </span>
          ))}
          <span className="bl-step-unit">
            <ArrowRight className="bl-arr" aria-hidden="true" />
            <button
              type="button"
              className="bl-chain-fold short"
              data-testid="brief-chain-expand"
              onClick={(e: React.MouseEvent) => {
                e.stopPropagation();
                onExpandChain();
              }}
            >
              … {line.chain.hiddenCount} 步
            </button>
          </span>
          {line.chain.tail.map((step: LineStep) => (
            <span key={step.id} className="bl-step-unit">
              <ArrowRight className="bl-arr" aria-hidden="true" />
              {renderStep(step)}
            </span>
          ))}
        </>
      )}
      {line.olderTopicCount > 0 ? (
        <span className="bl-older-chip short">+{line.olderTopicCount} 个话题未加载</span>
      ) : null}
    </div>
  );
};

/** 手机端左侧 SVG 地铁纵轨（串行竖连、并行自动向右分叉再汇流，每节点热区 >= 48px，零横向滚动） */
const MobileMetroRail: React.FC<{
  steps: readonly LineStep[];
  collapsed: boolean;
  hiddenCount: number;
  head: readonly LineStep[];
  tail: readonly LineStep[];
  olderTopicCount: number;
  onJumpAction: (actionId: string) => void;
}> = ({ steps, collapsed, hiddenCount, head, tail, olderTopicCount, onJumpAction }) => {
  type RailRow =
    | { kind: 'older'; count: number }
    | { kind: 'fold'; count: number }
    | { kind: 'step'; step: LineStep };

  const rows: RailRow[] = [];
  if (collapsed && hiddenCount > 0) {
    for (const s of head) rows.push({ kind: 'step', step: s });
    rows.push({ kind: 'fold', count: hiddenCount });
    for (const s of tail) rows.push({ kind: 'step', step: s });
  } else {
    for (const s of steps) rows.push({ kind: 'step', step: s });
  }
  if (olderTopicCount > 0) rows.push({ kind: 'older', count: olderTopicCount });

  if (!rows.length) return null;

  return (
    <div className="bl-metro" data-testid="brief-mobile-metro">
      {rows.map((r: RailRow, rIdx: number) => {
        const isFirst: boolean = rIdx === 0;
        const isLast: boolean = rIdx === rows.length - 1;

        if (r.kind === 'older' || r.kind === 'fold') {
          return (
            <div key={`${r.kind}-${rIdx}`} className="bl-mrow is-meta">
              <svg className="bl-msvg" viewBox="0 0 28 36" preserveAspectRatio="none" aria-hidden="true">
                {!isFirst ? <line x1="12" y1="0" x2="12" y2="14" className="bl-mline" /> : null}
                {!isLast ? <line x1="12" y1="22" x2="12" y2="36" className="bl-mline" /> : null}
                <circle cx="12" cy="18" r="3" className="bl-mdot-muted" />
              </svg>
              <span className="bl-mfold-txt">
                {r.kind === 'older' ? `+${r.count} 个话题未加载` : `另有 ${r.count} 步`}
              </span>
            </div>
          );
        }

        const step: LineStep = r.step;
        const parallel: boolean = step.nodes.length > 1;
        if (!parallel) {
          const node = step.nodes[0];
          const cls: string = node.kind === 'topic' ? `pb-s-${toneCls(node)}` : `pb-k-${node.itemKind}`;
          return (
            <div key={step.id} className={`bl-mrow ${cls}`}>
              <svg className="bl-msvg" viewBox="0 0 28 52" preserveAspectRatio="none" aria-hidden="true">
                {!isFirst ? <line x1="12" y1="0" x2="12" y2="21" className="bl-mline" /> : null}
                {!isLast ? <line x1="12" y1="31" x2="12" y2="52" className="bl-mline" /> : null}
                <circle
                  cx="12"
                  cy="26"
                  r="4.5"
                  className={node.kind === 'topic' ? 'bl-mdot-fill' : 'bl-mdot-open'}
                />
              </svg>
              <div className={`bl-mnode${node.kind === 'topic' ? '' : ' is-milestone'}`}>
                {node.kind === 'topic' ? (
                  <>
                    <span className="bl-mnode-top">
                      {node.number ? <span className="bl-tcode mono short">T{node.number}</span> : null}
                      <span className="bl-mnode-title">{node.title}</span>
                      <span className="bl-mnode-st short">{node.word}</span>
                    </span>
                  </>
                ) : (
                  <>
                    <span className="bl-mnode-top">
                      <span className="bl-mnode-title">{node.name}</span>
                      <span className="bl-mnode-st short">{ITEM_WORD[node.itemKind]}</span>
                    </span>
                    {node.crossDeps.length > 0 ? (
                      <span className="bl-mnode-deps">
                        {node.crossDeps.map((cd: LineCrossDep) => (
                          cd.actionId ? (
                            <button
                              key={`${cd.actionId}:${cd.itemId}`}
                              type="button"
                              className="bl-dep short"
                              data-testid="brief-cross-dep"
                              onClick={(e: React.MouseEvent) => {
                                e.stopPropagation();
                                onJumpAction(cd.actionId);
                              }}
                            >
                              等「{cd.itemName}」
                            </button>
                          ) : (
                            <span key={cd.itemId} className="bl-dep is-static short">
                              等「{cd.itemName}」
                            </span>
                          )
                        ))}
                      </span>
                    ) : null}
                  </>
                )}
              </div>
            </div>
          );
        }

        // 并行步（>= 2 路）：左侧主干向右分叉出支路，末项后平滑汇流回主干
        return (
          <div key={step.id} className="bl-mpar" data-testid="brief-mobile-parallel">
            <div className="bl-mpar-head">
              <svg className="bl-msvg is-fork" viewBox="0 0 36 22" preserveAspectRatio="none" aria-hidden="true">
                {!isFirst ? <line x1="12" y1="0" x2="12" y2="22" className="bl-mline" /> : null}
                <path d="M12 4 Q12 16 24 16 L24 22" className="bl-mline-branch" fill="none" />
              </svg>
              <span className="bl-mpar-lbl">{step.nodes.length} 路并行</span>
            </div>
            {step.nodes.map((node, nIdx: number) => {
              const cls: string = node.kind === 'topic' ? `pb-s-${toneCls(node)}` : `pb-k-${node.itemKind}`;
              const isLastBranch: boolean = nIdx === step.nodes.length - 1;
              return (
                <div key={node.kind === 'topic' ? node.key : node.id} className={`bl-mrow is-branch ${cls}`}>
                  <svg className="bl-msvg is-fork" viewBox="0 0 36 52" preserveAspectRatio="none" aria-hidden="true">
                    {!isLast || !isLastBranch ? <line x1="12" y1="0" x2="12" y2="52" className="bl-mline" /> : null}
                    <line x1="24" y1="0" x2="24" y2={isLastBranch ? '26' : '52'} className="bl-mline-branch" />
                    {isLastBranch && !isLast ? (
                      <path d="M24 26 L24 38 Q24 46 12 48" className="bl-mline-branch" fill="none" />
                    ) : null}
                    <circle
                      cx="24"
                      cy="26"
                      r="4"
                      className={node.kind === 'topic' ? 'bl-mdot-fill' : 'bl-mdot-open'}
                    />
                  </svg>
                  <div className={`bl-mnode${node.kind === 'topic' ? '' : ' is-milestone'}`}>
                    {node.kind === 'topic' ? (
                      <span className="bl-mnode-top">
                        {node.number ? <span className="bl-tcode mono short">T{node.number}</span> : null}
                        <span className="bl-mnode-title">{node.title}</span>
                        <span className="bl-mnode-st short">{node.word}</span>
                      </span>
                    ) : (
                      <>
                        <span className="bl-mnode-top">
                          <span className="bl-mnode-title">{node.name}</span>
                          <span className="bl-mnode-st short">{ITEM_WORD[node.itemKind]}</span>
                        </span>
                        {node.crossDeps.length > 0 ? (
                          <span className="bl-mnode-deps">
                            {node.crossDeps.map((cd: LineCrossDep) => (
                              <span key={cd.itemId} className="bl-dep is-static short">
                                等「{cd.itemName}」
                              </span>
                            ))}
                          </span>
                        ) : null}
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        );
      })}
    </div>
  );
};

/** 多分支单事展开后的清晰分叉汇流小轨（按检查项拓扑层画竖向分叉与汇流） */
const DetailBranchMiniRail: React.FC<{
  graph: DetailBranchGraph;
  onJumpAction: (actionId: string) => void;
}> = ({ graph, onJumpAction }) => {
  if (!graph.hasBranches) return null;
  const totalLayers: number = graph.layers.length;
  return (
    <div className="bl-minirail" data-testid="brief-detail-minirail">
      <div className="bl-det-h">里程碑分叉与汇流</div>
      <div className="bl-metro">
        {graph.layers.map((layer: DetailBranchLayer, lIdx: number) => {
          const isFirst: boolean = lIdx === 0;
          const isLast: boolean = lIdx === totalLayers - 1;
          const prevMulti: boolean = lIdx > 0 && graph.layers[lIdx - 1].nodes.length > 1;
          if (layer.nodes.length === 1) {
            const n = layer.nodes[0];
            return (
              <div key={`l-${layer.layer}`} className={`bl-mrow pb-k-${n.itemKind}`}>
                <svg className="bl-msvg" viewBox="0 0 28 52" preserveAspectRatio="none" aria-hidden="true">
                  {!isFirst ? <line x1="12" y1="0" x2="12" y2="21" className="bl-mline" /> : null}
                  {!isLast ? <line x1="12" y1="31" x2="12" y2="52" className="bl-mline" /> : null}
                  <circle
                    cx="12"
                    cy="26"
                    r="4.5"
                    className={n.itemKind === 'done' ? 'bl-mdot-fill' : 'bl-mdot-open'}
                  />
                </svg>
                <div className={`bl-mnode${n.itemKind === 'done' ? '' : ' is-milestone'}`}>
                  <span className="bl-mnode-top">
                    {prevMulti ? <span className="bl-merge-lbl short">汇流</span> : null}
                    <span className="bl-mnode-title"><TopicText text={n.name} /></span>
                    <span className="bl-mnode-st short">{ITEM_WORD[n.itemKind]}</span>
                  </span>
                  {n.topic ? (
                    <span className="bl-mnode-sub">
                      {n.topic.number ? (
                        <TopicChip number={n.topic.number} topicKey={n.topic.key} title={n.topic.title || undefined} />
                      ) : (
                        <Link to={topicUrl(n.topic)}>{n.topic.title || '查看话题'}</Link>
                      )}
                      {n.extraTopics > 0 ? ` · +${n.extraTopics}` : ''}
                    </span>
                  ) : null}
                  {n.crossDeps.length > 0 ? (
                    <span className="bl-mnode-deps">
                      {n.crossDeps.map((cd: LineCrossDep) => (
                        cd.actionId ? (
                          <button
                            key={`${cd.actionId}:${cd.itemId}`}
                            type="button"
                            className="bl-dep short"
                            onClick={() => onJumpAction(cd.actionId)}
                          >
                            等「{cd.itemName}」
                          </button>
                        ) : (
                          <span key={cd.itemId} className="bl-dep is-static short">等「{cd.itemName}」</span>
                        )
                      ))}
                    </span>
                  ) : null}
                </div>
              </div>
            );
          }

          return (
            <div key={`l-${layer.layer}`} className="bl-mpar">
              <div className="bl-mpar-head">
                <svg className="bl-msvg is-fork" viewBox="0 0 36 22" preserveAspectRatio="none" aria-hidden="true">
                  {!isFirst ? <line x1="12" y1="0" x2="12" y2="22" className="bl-mline" /> : null}
                  <path d="M12 4 Q12 16 24 16 L24 22" className="bl-mline-branch" fill="none" />
                </svg>
                <span className="bl-mpar-lbl">{layer.nodes.length} 路并行</span>
              </div>
              {layer.nodes.map((n, nIdx: number) => {
                const isLastBranch: boolean = nIdx === layer.nodes.length - 1;
                return (
                  <div key={n.id} className={`bl-mrow is-branch pb-k-${n.itemKind}`}>
                    <svg className="bl-msvg is-fork" viewBox="0 0 36 52" preserveAspectRatio="none" aria-hidden="true">
                      {!isLast || !isLastBranch ? <line x1="12" y1="0" x2="12" y2="52" className="bl-mline" /> : null}
                      <line x1="24" y1="0" x2="24" y2={isLastBranch ? '26' : '52'} className="bl-mline-branch" />
                      {isLastBranch && !isLast ? (
                        <path d="M24 26 L24 38 Q24 46 12 48" className="bl-mline-branch" fill="none" />
                      ) : null}
                      <circle
                        cx="24"
                        cy="26"
                        r="4"
                        className={n.itemKind === 'done' ? 'bl-mdot-fill' : 'bl-mdot-open'}
                      />
                    </svg>
                    <div className={`bl-mnode${n.itemKind === 'done' ? '' : ' is-milestone'}`}>
                      <span className="bl-mnode-top">
                        <span className="bl-mnode-title"><TopicText text={n.name} /></span>
                        <span className="bl-mnode-st short">{ITEM_WORD[n.itemKind]}</span>
                      </span>
                      {n.topic ? (
                        <span className="bl-mnode-sub">
                          {n.topic.number ? (
                            <TopicChip number={n.topic.number} topicKey={n.topic.key} title={n.topic.title || undefined} />
                          ) : (
                            <Link to={topicUrl(n.topic)}>{n.topic.title || '查看话题'}</Link>
                          )}
                          {n.extraTopics > 0 ? ` · +${n.extraTopics}` : ''}
                        </span>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
};

/** 单事详情（桌面原地展开、手机底部 Sheet 共用）：完整话题清单、里程碑详情与多分支小轨 */
const LineDetailContent: React.FC<{
  note: string;
  topics: readonly LineTopicNode[];
  olderTopicCount: number;
  items: readonly ChecklistItem[];
  detailGraph: DetailBranchGraph;
  deliverables?: readonly LibraryItem[];
  topicsUrl: string;
  now: number;
  live?: boolean;
  onJumpAction: (actionId: string) => void;
  onCloseSheet?: () => void;
}> = ({ note, topics, olderTopicCount, items, detailGraph, deliverables, topicsUrl, now, live = true, onJumpAction, onCloseSheet }) => (
  <div className="bl-detail" data-testid="brief-line-detail">
    {note ? (
      <p className="bl-det-note">
        <span className="bl-det-lbl">负责人现状</span>
        <span><TopicText text={note} /></span>
      </p>
    ) : null}

    {detailGraph.hasBranches ? (
      <DetailBranchMiniRail
        graph={detailGraph}
        onJumpAction={(id: string) => {
          onCloseSheet?.();
          onJumpAction(id);
        }}
      />
    ) : null}

    {topics.length > 0 ? (
      <div className="bl-det-sec">
        <div className="bl-det-h">关联话题（{topics.length}{olderTopicCount > 0 ? ` + ${olderTopicCount} 未加载` : ''}）</div>
        <div className="bl-det-list">
          {topics.map((t: LineTopicNode) => {
            const liveNote: string = t.doing && t.topic?.progress
              ? liveProgressNote(t.topic.progress, now, live).text
              : '';
            const sub: string = liveNote || t.nextStep || t.phase || t.lastWord || '';
            return (
              <Link
                key={t.key}
                to={topicUrl(t)}
                className={`bl-det-topic pb-s-${toneCls(t)}`}
                onClick={() => onCloseSheet?.()}
              >
                <i className="bl-dot" aria-hidden="true" />
                {t.number ? <span className="bl-tcode mono short">T{t.number}</span> : null}
                <span className="bl-det-ttx">
                  <b>{t.title}</b>
                  {sub ? <small>{sub}</small> : null}
                </span>
                <span className="bl-det-tst short">
                  {t.doing || t.waiting || t.stopped ? t.word : t.updatedAt ? shortWhen(t.updatedAt, now) : t.word}
                </span>
                <ChevronRight className="bl-chev" aria-hidden="true" />
              </Link>
            );
          })}
        </div>
        {olderTopicCount > 0 ? (
          <p className="bl-det-older">
            另有 {olderTopicCount} 个关联话题未加载，可到{' '}
            <Link to={topicsUrl} onClick={() => onCloseSheet?.()}>全部话题</Link> 查看。
          </p>
        ) : null}
      </div>
    ) : olderTopicCount > 0 ? (
      <p className="bl-det-older">
        关联了 {olderTopicCount} 个话题尚未加载，可到{' '}
        <Link to={topicsUrl} onClick={() => onCloseSheet?.()}>全部话题</Link> 查看。
      </p>
    ) : null}

    {items.length > 0 ? (
      <div className="bl-det-sec">
        <div className="bl-det-h">里程碑与完成标准（{items.length}）</div>
        <div className="bl-det-items">
          {items.map((it: ChecklistItem) => {
            const k = itemKind(it);
            return (
              <div key={it.id} className={`bl-det-item pb-k-${k}`}>
                <div className="bl-det-itop">
                  <span className="bl-det-ist short">{ITEM_WORD[k]}</span>
                  <b><TopicText text={itemName(it)} /></b>
                </div>
                {it.criterion && it.criterion !== itemName(it) ? (
                  <p className="bl-det-icrit"><TopicText text={it.criterion} /></p>
                ) : null}
                {it.evidence ? <p className="bl-det-iev">依据：<TopicText text={it.evidence} /></p> : null}
                {it.gap ? <p className="bl-det-igap">缺口：<TopicText text={it.gap} /></p> : null}
              </div>
            );
          })}
        </div>
      </div>
    ) : null}

    {deliverables && deliverables.length > 0 ? (
      <div className="bl-det-sec">
        <div className="bl-det-h">关联交付（{deliverables.length}）</div>
        <div className="bl-det-files">
          {deliverables.map((f: LibraryItem, idx: number) => (
            isHttpUrl(f.link) ? (
              <a
                key={`${idx}:${f.name}`}
                className="bl-deliv-link"
                href={f.link}
                target="_blank"
                rel="noreferrer"
              >
                <span>{deliverableDisplayName(f)}</span>
                <ExternalLink aria-hidden="true" />
              </a>
            ) : (
              <span key={`${idx}:${f.name}`} className="bl-deliv-link is-plain">
                <TopicText text={deliverableDisplayName(f)} />
              </span>
            )
          ))}
        </div>
      </div>
    ) : null}
  </div>
);

/** 板块 2：在推（一件事一线，按 等你 → 卡住 → 在做 → 待核对 → 将要做 全露不截断） */
export const DoingSection: React.FC<{
  doing: readonly DoingLine[];
  looseTopics: readonly SnapshotTopic[];
  unstructured: boolean;
  emptyProject: boolean;
  ended: boolean;
  desktop: boolean;
  chatUrl: string;
  topicsUrl: string;
  now: number;
  live?: boolean;
  highlightedId: string;
  onJumpAction: (actionId: string) => void;
}> = ({
  doing,
  looseTopics,
  unstructured,
  emptyProject,
  ended,
  desktop,
  chatUrl,
  topicsUrl,
  now,
  live = true,
  highlightedId,
  onJumpAction,
}) => {
  const [openIds, setOpenIds] = useState<Record<string, boolean>>({});
  const [fullChainIds, setFullChainIds] = useState<Record<string, boolean>>({});
  const [looseOpen, setLooseOpen] = useState<boolean>(false);
  const [waitingFoldOpen, setWaitingFoldOpen] = useState<boolean>(false);
  const [sheetLine, setSheetLine] = useState<DoingLine | null>(null);
  // 跳到只在「等你」露面的那件（主线名字、里程碑）：它收在下面的折叠里、不在页面上，ProjectBriefOne 那次滚动找不到它。
  // 这一遍渲染就展开折叠（渲染中按新的 props 调整状态），挂上后再滚过去；高亮结束后清掉，下次点同一件照样展开
  const [foldJump, setFoldJump] = useState<string>('');
  if (highlightedId && highlightedId !== foldJump && inWaitingFold(doing, highlightedId)) {
    setFoldJump(highlightedId);
    setWaitingFoldOpen(true);
  } else if (!highlightedId && foldJump) {
    setFoldJump('');
  }
  const foldRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!foldJump) return;
    foldRef.current
      ?.querySelector<HTMLElement>(`#brief-line-${foldJump}`)
      ?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
  }, [foldJump]);

  const activeLines: DoingLine[] = doing.filter((d: DoingLine) => !d.surfacedInWaiting);
  const waitingOnlyLines: DoingLine[] = doing.filter((d: DoingLine) => d.surfacedInWaiting);

  const onRowClick = (line: DoingLine): void => {
    if (!desktop) {
      setSheetLine(line);
      return;
    }
    setOpenIds((prev) => ({ ...prev, [line.id]: !prev[line.id] }));
  };

  const renderDoingCard = (line: DoingLine): React.ReactNode => {
    const expanded: boolean = desktop && Boolean(openIds[line.id]);
    const flash: boolean = highlightedId === line.id;
    return (
      <article
        key={line.id}
        id={`brief-line-${line.id}`}
        className={`bl-line pb-s-${line.statusCls}${expanded ? ' is-open' : ''}${flash ? ' is-flash' : ''}`}
        data-testid="brief-doing-row"
        data-line-id={line.id}
      >
        <div
          className="bl-line-hit"
          onClick={(e: React.MouseEvent<HTMLDivElement>) => {
            if (!isInteractiveClickTarget(e.target)) onRowClick(line);
          }}
        >
          <div className="bl-line-head">
            <span className="bl-st short">
              <i className="bl-dot" aria-hidden="true" />
              <span>{line.statusWord}</span>
            </span>
            <b className="bl-line-title"><TopicText text={line.title} /></b>
            {line.lastAt ? (
              <span className="bl-line-time short">{shortWhen(line.lastAt, now)}</span>
            ) : null}
            <button
              type="button"
              className="bl-line-chev cv-fold-btn"
              aria-expanded={desktop ? expanded : sheetLine?.id === line.id}
              aria-label={desktop ? (expanded ? '收起详情' : '展开详情') : '查看详情'}
              onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                e.stopPropagation();
                onRowClick(line);
              }}
            >
              {desktop ? (
                expanded ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />
              ) : (
                <ChevronRight aria-hidden="true" />
              )}
            </button>
          </div>

          {desktop ? (
            <DesktopChain
              line={line}
              chainOpen={Boolean(fullChainIds[line.id])}
              onExpandChain={() => setFullChainIds((prev) => ({ ...prev, [line.id]: true }))}
              onJumpAction={onJumpAction}
            />
          ) : (
            <MobileMetroRail
              steps={line.steps}
              collapsed={line.chain.collapsed}
              hiddenCount={line.chain.hiddenCount}
              head={line.chain.head}
              tail={line.chain.tail}
              olderTopicCount={line.olderTopicCount}
              onJumpAction={onJumpAction}
            />
          )}

          {line.note ? (
            <p className="bl-note">
              <span className="bl-note-who">负责人：</span>
              <TopicText text={line.note} />
            </p>
          ) : null}
        </div>

        {expanded ? (
          <LineDetailContent
            note={line.note}
            topics={line.topics}
            olderTopicCount={line.olderTopicCount}
            items={line.items}
            detailGraph={line.detailGraph}
            topicsUrl={topicsUrl}
            now={now}
            live={live}
            onJumpAction={onJumpAction}
          />
        ) : null}
      </article>
    );
  };

  return (
    <section className="bl-sec bl-doing-sec" aria-label="在推" data-testid="brief-doing-section">
      <div className="bl-sh">
        <h3>在推</h3>
        {activeLines.length > 0 ? <span className="bl-num short">{activeLines.length}</span> : null}
        {unstructured && activeLines.length > 0 ? (
          <span className="bl-hint">负责人还没把话题归到事里</span>
        ) : null}
      </div>

      {!activeLines.length && !waitingOnlyLines.length ? (
        emptyProject ? (
          <div className="bl-empty-card" data-testid="brief-empty-guide">
            <p>刚建专项还没开工。去和负责人交代第一件事，这里会自动长出主线脉络。</p>
            <Link to={chatUrl} replace className="btn sm pri bl-empty-btn">
              <MessageSquare aria-hidden="true" />
              <span>给负责人派活</span>
            </Link>
          </div>
        ) : (
          <p className="bl-empty" data-testid="brief-doing-empty">
            {ended ? '这个专项已经收尾，没有在推的事。' : '现在没有在推的事。'}
          </p>
        )
      ) : (
        <div className="bl-doing-list">
          {activeLines.map(renderDoingCard)}
          {waitingOnlyLines.length > 0 ? (
            <div className="bl-wait-fold" data-testid="brief-doing-waiting-fold" ref={foldRef}>
              <button
                type="button"
                className="bl-loose-btn"
                aria-expanded={waitingFoldOpen}
                onClick={() => setWaitingFoldOpen((v: boolean) => !v)}
              >
                <span>另有 {waitingOnlyLines.length} 件等你，见上方「等你」</span>
                {waitingFoldOpen ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
              </button>
              {waitingFoldOpen ? (
                <div className="bl-doing-list bl-wait-fold-list">
                  {waitingOnlyLines.map(renderDoingCard)}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      {looseTopics.length > 0 ? (
        <div className="bl-loose" data-testid="brief-loose-topics">
          <button
            type="button"
            className="bl-loose-btn"
            aria-expanded={looseOpen}
            onClick={() => setLooseOpen((v: boolean) => !v)}
          >
            <span>另有 {looseTopics.length} 个近期话题没归到具体事项</span>
            {looseOpen ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
          </button>
          {looseOpen ? (
            <div className="bl-loose-list">
              {looseTopics.map((t: SnapshotTopic) => (
                <Link key={t.key} to={topicHref(t)} className="bl-loose-row">
                  <span className="bl-tcode mono short">T{t.number}</span>
                  <span className="bl-loose-title">{t.title}</span>
                  <span className="bl-line-time short">{shortWhen(t.updated_at, now)}</span>
                </Link>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      {!desktop ? (
        <Sheet
          open={sheetLine !== null}
          onClose={() => setSheetLine(null)}
          title={sheetLine?.title ?? ''}
          className="bl-sheet"
        >
          {sheetLine ? (
            <LineDetailContent
              note={sheetLine.note}
              topics={sheetLine.topics}
              olderTopicCount={sheetLine.olderTopicCount}
              items={sheetLine.items}
              detailGraph={sheetLine.detailGraph}
              topicsUrl={topicsUrl}
              now={now}
              live={live}
              onJumpAction={onJumpAction}
              onCloseSheet={() => setSheetLine(null)}
            />
          ) : null}
        </Sheet>
      ) : null}
    </section>
  );
};

/** 压缩 T 号串（做完行使用：15 分钟内并行用 +，串行用 →，超 5 步收成首步 + … N 步 + 末 3 步；
 *  手机端为纯文本展示，消除 role=button 内嵌小热区链接，点整行弹 Sheet 后再点 ≥48px 话题链接） */
const DoneCompactChain: React.FC<{ line: DoneLine; desktop: boolean }> = ({ line, desktop }) => {
  const renderStepText = (step: LineStep): React.ReactNode => (
    <span key={step.id} className="bl-dstep">
      {step.nodes.map((n, idx: number) => {
        if (n.kind !== 'topic') return null;
        return (
          <React.Fragment key={n.key}>
            {idx > 0 ? <span className="bl-plus">+</span> : null}
            {desktop ? (
              <Link
                to={topicUrl(n)}
                className="bl-dtno mono short"
                title={n.title}
                onClick={(e: React.MouseEvent) => e.stopPropagation()}
              >
                <i className={`bl-dot pb-s-${toneCls(n)}`} aria-hidden="true" />
                {n.number ? `T${n.number}` : '话题'}
              </Link>
            ) : (
              <span className="bl-dtno is-static mono short">
                <i className={`bl-dot pb-s-${toneCls(n)}`} aria-hidden="true" />
                {n.number ? `T${n.number}` : '话题'}
              </span>
            )}
          </React.Fragment>
        );
      })}
    </span>
  );

  if (!line.steps.length && !line.olderTopicCount) return null;

  return (
    <span className="bl-dchain">
      {!line.chain.collapsed ? (
        line.steps.map((step: LineStep, idx: number) => (
          <React.Fragment key={step.id}>
            {idx > 0 ? <span className="bl-darr" aria-hidden="true">→</span> : null}
            {renderStepText(step)}
          </React.Fragment>
        ))
      ) : (
        <>
          {line.chain.head.map((step: LineStep, idx: number) => (
            <React.Fragment key={step.id}>
              {idx > 0 ? <span className="bl-darr" aria-hidden="true">→</span> : null}
              {renderStepText(step)}
            </React.Fragment>
          ))}
          <span className="bl-darr" aria-hidden="true">→</span>
          <span className="bl-dmore short">… {line.chain.hiddenCount} 步</span>
          {line.chain.tail.map((step: LineStep) => (
            <React.Fragment key={step.id}>
              <span className="bl-darr" aria-hidden="true">→</span>
              {renderStepText(step)}
            </React.Fragment>
          ))}
        </>
      )}
      {line.olderTopicCount > 0 ? (
        <span className="bl-dmore short">+{line.olderTopicCount} 个话题未加载</span>
      ) : null}
    </span>
  );
};

/** 板块 3：做完了（24 小时 | 3 天 | 7 天窗口自动降档，默认露 8 件，超出折叠） */
export const DoneSection: React.FC<{
  done: readonly DoneLine[];
  allDoneCount: number;
  windowUsed: DoneWindow;
  windowCounts: Record<DoneWindow, number>;
  doneFallbackAll: boolean;
  desktop: boolean;
  topicsUrl: string;
  now: number;
  live?: boolean;
  onSelectWindow: (w: DoneWindow) => void;
  onJumpAction: (actionId: string) => void;
}> = ({
  done,
  allDoneCount,
  windowUsed,
  windowCounts,
  doneFallbackAll,
  desktop,
  topicsUrl,
  now,
  live = true,
  onSelectWindow,
  onJumpAction,
}) => {
  const [showAll, setShowAll] = useState<boolean>(false);
  const [openIds, setOpenIds] = useState<Record<string, boolean>>({});
  const [sheetLine, setSheetLine] = useState<DoneLine | null>(null);

  const visible: readonly DoneLine[] = showAll ? done : done.slice(0, DONE_PREVIEW_LIMIT);
  const rest: number = Math.max(0, done.length - visible.length);
  const windowLabel: string = DONE_WINDOWS.find((w) => w.key === windowUsed)?.label ?? '24 小时';

  const onRowClick = (line: DoneLine): void => {
    if (!desktop) {
      setSheetLine(line);
      return;
    }
    setOpenIds((prev) => ({ ...prev, [line.id]: !prev[line.id] }));
  };

  return (
    <section className="bl-sec bl-done-sec" aria-label="做完了" data-testid="brief-done-section">
      <div className="bl-sh">
        <h3>做完了</h3>
        <span className="bl-num short" data-testid="brief-done-count">{done.length} 件</span>
        {doneFallbackAll ? (
          <span className="bl-hint">近 7 天无新交付，以下为更早交付</span>
        ) : null}
        <div className="bl-seg bl-win-seg" role="tablist" aria-label="做完了时间范围">
          {DONE_WINDOWS.map((w) => {
            const on: boolean = !doneFallbackAll && windowUsed === w.key;
            const n: number = windowCounts[w.key];
            return (
              <button
                key={w.key}
                type="button"
                role="tab"
                aria-selected={on}
                className={`short${on ? ' is-on' : ''}`}
                data-testid={`brief-done-window-${w.key}`}
                onClick={() => {
                  setShowAll(false);
                  onSelectWindow(w.key);
                }}
              >
                <span>{w.label}</span>
                {n > 0 ? <em className="bl-win-n">{n}</em> : null}
              </button>
            );
          })}
        </div>
      </div>

      {!done.length ? (
        <p className="bl-empty" data-testid="brief-done-empty">
          {allDoneCount > 0
            ? `近 ${windowLabel}没有新交付的事项（历史上共做完 ${allDoneCount} 件）。`
            : '还没有做完的事项。'}
        </p>
      ) : (
        <div className="bl-done-list">
          {visible.map((line: DoneLine) => {
            const expanded: boolean = desktop && Boolean(openIds[line.id]);
            return (
              <div
                key={line.id}
                className={`bl-ditem${expanded ? ' is-open' : ''}`}
                data-testid="brief-done-row"
              >
                <div
                  className="bl-drow-hit"
                  onClick={(e: React.MouseEvent<HTMLDivElement>) => {
                    if (!isInteractiveClickTarget(e.target)) onRowClick(line);
                  }}
                >
                  <div className="bl-dtop">
                    <Check className="bl-dok" aria-hidden="true" />
                    <b className="bl-dtitle"><TopicText text={line.title} /></b>
                    {line.doneAt ? (
                      <span className="bl-line-time short">{shortWhen(line.doneAt, now)}</span>
                    ) : null}
                    <button
                      type="button"
                      className="bl-line-chev cv-fold-btn"
                      aria-expanded={desktop ? expanded : sheetLine?.id === line.id}
                      aria-label={desktop ? (expanded ? '收起交付详情' : '展开交付详情') : '查看交付详情'}
                      onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                        e.stopPropagation();
                        onRowClick(line);
                      }}
                    >
                      {desktop ? (
                        expanded ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />
                      ) : (
                        <ChevronRight aria-hidden="true" />
                      )}
                    </button>
                  </div>
                  <div className="bl-dmid">
                    <DoneCompactChain line={line} desktop={desktop} />
                    {line.deliverables.length > 0 ? (
                      <span className="bl-delivs">
                        {line.deliverables.slice(0, 2).map((f: LibraryItem, idx: number) => (
                          desktop && isHttpUrl(f.link) ? (
                            <a
                              key={`${idx}:${f.name}`}
                              className="bl-deliv-chip short"
                              href={f.link}
                              target="_blank"
                              rel="noreferrer"
                              title={f.link}
                              onClick={(e: React.MouseEvent) => e.stopPropagation()}
                            >
                              <span>{deliverableDisplayName(f)}</span>
                              <ExternalLink aria-hidden="true" />
                            </a>
                          ) : (
                            <span
                              key={`${idx}:${f.name}`}
                              className="bl-deliv-chip is-plain short"
                              title={f.name}
                            >
                              <span><TopicText text={deliverableDisplayName(f)} /></span>
                            </span>
                          )
                        ))}
                      </span>
                    ) : null}
                  </div>
                  {line.note ? <p className="bl-dnote"><TopicText text={line.note} /></p> : null}
                </div>

                {expanded ? (
                  <LineDetailContent
                    note={line.note}
                    topics={line.topics}
                    olderTopicCount={line.olderTopicCount}
                    items={line.items}
                    detailGraph={line.detailGraph}
                    deliverables={line.deliverables}
                    topicsUrl={topicsUrl}
                    now={now}
                    live={live}
                    onJumpAction={onJumpAction}
                  />
                ) : null}
              </div>
            );
          })}
          {done.length > DONE_PREVIEW_LIMIT ? (
            <button
              type="button"
              className="bl-fold-btn"
              data-testid="brief-done-toggle"
              aria-expanded={showAll}
              onClick={() => setShowAll((v: boolean) => !v)}
            >
              {showAll ? '收起' : `还有 ${rest} 件 ›`}
            </button>
          ) : null}
        </div>
      )}

      {!desktop ? (
        <Sheet
          open={sheetLine !== null}
          onClose={() => setSheetLine(null)}
          title={sheetLine?.title ?? ''}
          className="bl-sheet"
        >
          {sheetLine ? (
            <LineDetailContent
              note={sheetLine.note}
              topics={sheetLine.topics}
              olderTopicCount={sheetLine.olderTopicCount}
              items={sheetLine.items}
              detailGraph={sheetLine.detailGraph}
              deliverables={sheetLine.deliverables}
              topicsUrl={topicsUrl}
              now={now}
              live={live}
              onJumpAction={onJumpAction}
              onCloseSheet={() => setSheetLine(null)}
            />
          ) : null}
        </Sheet>
      ) : null}
    </section>
  );
};
