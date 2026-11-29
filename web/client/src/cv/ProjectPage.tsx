import React from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { Play } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useReport, useSnapshot } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { Conversation } from './Conversation';
import { SessionChip } from './SessionChip';
import ProjectBriefOne from './ProjectBriefOne';
import ProjectRail from './ProjectRail';
import ProjectMemory from './ProjectMemory';
import { PaneHandle } from './PaneHandle';
import { PROJECT_RAIL } from './panes';
import { TIMELINE_ID } from './ProjectReport';
import { Head } from './Shell';
import { Pill } from './ui';
import { haltWords, isHalted, leadOf, metrics, ownTopics, projectNote, projectPill, type ProjectMetrics } from './projectData';
import { TopicBadge } from './RoleAvatar';
import { ProjectMenu, ProjectOps } from './V34Bits';
import { useOutboxOp } from './sendOp';
import './recover.css';
import './mproj.css';
import { byUpdated, hhmm, isRunning, isWaiting, toneOf } from './lib';
import { listTone } from './topicText';
import './projects.css';
import './projectmenu.css';


/** 专项页（T971 第二期）：「简报」（默认，/projects/<key>）、「对话」（/chat）和「记忆」（/memory，B3：这个专项的规矩、资料和决定，
 * 就地改；?code= 滚到那一条并高亮，ProjectMemory.tsx）三个页签。全图下线、并进简报；复盘 · 时间轴和明细也直接
 * 在简报里（进展下面，ProjectReport.tsx ProjectTimeline）；rail：手机上负责人对话的右栏（此刻、规矩、文件），从简报页尾进。
 * 旧地址：/graph、/brief、/progress 跳到简报，/report 跳到简报的时间轴那块；不带子路径却带 turn= 或 switch= 的（以前指对话）跳到 /chat */
type View = 'chat' | 'brief' | 'rail' | 'memory';

const ProjectTabs: React.FC<{ base: string; view: View; mobile?: boolean }> = ({ base, view, mobile }) => {
  const items: [View, string, string][] = [['brief', '', '简报'], ['chat', '/chat', '对话'], ['memory', '/memory', '记忆']];
  const on = (v: View): string => (view === v ? 'on' : '');
  return (
    <div className={mobile ? 'mseg' : 'tabs'}>
      {items.map(([v, path, label]) => <Link key={v} to={`${base}${path}`} className={on(v)}>{label}</Link>)}
    </div>
  );
};

/** 护栏停住的专项（T647 P0-3，docs/ui.md 2.2）：头部下面一条红色“停住了 · 原因”和「继续」。继续发 reopen，
 * 同飞书停住卡上的继续（Covey 把专项改回在做、唤醒次数重新数，token 用完的从现在重新算），回执原地写 */
const HaltBar: React.FC<{ p: SnapshotProject }> = ({ p }) => {
  const op = useOutboxOp();
  return (
    <div className="pj-halt" role="status">
      <span className="pj-hw">{haltWords(p)}</span>
      <span className="pj-hn">{op.line || `停住时负责人不会被叫醒；点「继续」让专项接着做${/token/iu.test(p.status_reason) ? '，token 从现在重新算' : ''}`}</span>
      {op.phase === 'done' ? null : (
        <button type="button" className="btn sm pri" disabled={op.busy} onClick={() => void op.run({ op_id: newOpId(), kind: 'reopen', project_key: p.key, payload: {} })}>
          <Play /> 继续
        </button>
      )}
      {/* v34：同停住卡上的收尾（Covey 认 project_finish 时才有） */}
      {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly />}
    </div>
  );
};

/** 还没有负责人那一路时，退回 v1：话题列表 + 选中话题的对话 */
const Fallback: React.FC<{ topics: SnapshotTopic[]; sel: string | undefined; desktop: boolean }> = ({ topics, sel, desktop }) => {
  const list: SnapshotTopic[] = [...topics].sort(byUpdated);
  const cur: SnapshotTopic | undefined = list.find((t: SnapshotTopic) => t.key === sel) ?? list.find(isWaiting) ?? list.find(isRunning) ?? list[0];
  const listEl = (
    <div className={desktop ? 'rp' : 'scroll'} style={desktop ? { order: -1, borderLeft: 0, borderRight: '1px solid var(--line)', width: 280 } : { padding: 12 }}>
      <div className="rps">
        {list.map((t: SnapshotTopic) => (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`row${cur?.key === t.key && desktop ? ' on' : ''}`}>
            <i className={`dot tone-${toneOf(t)}`} /><TopicBadge number={t.number} /><span className="t">{t.title}</span>
          </Link>
        ))}
        {!list.length ? <p className="t3 a-pempty">这个专项还没有话题。</p> : null}
      </div>
    </div>
  );
  if (!desktop) return listEl;
  return (
    <div style={{ display: 'flex', flex: 1, minHeight: 0 }}>
      {listEl}
      {cur ? <Conversation key={cur.key} topicKey={cur.key} mode="topic" placeholder="对这个话题说一句" /> : <div style={{ flex: 1 }} />}
    </div>
  );
};

const ProjectPage: React.FC = () => {
  const { key = '' } = useParams();
  const loc = useLocation();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const { data: rep } = useReport(key);
  const p: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === key);
  if (!snap) return null;
  if (!p) return <Navigate to="/" replace />;
  const rest: string = loc.pathname.slice(`/projects/${encodeURIComponent(key)}`.length);
  const base: string = `/projects/${encodeURIComponent(key)}`;
  if (rest.startsWith('/progress') || rest.startsWith('/brief') || rest.startsWith('/graph')) return <Navigate to={base} replace />;
  // 时间轴和明细直接在简报里了（主人 11-29：不要再点一下才出来）：旧的 /report 链接跳回简报、滚到复盘 · 时间轴那块
  if (rest.startsWith('/report')) return <Navigate to={{ pathname: base, hash: `#${TIMELINE_ID}` }} replace />;
  const q = new URLSearchParams(loc.search);
  if (rest === '' && (q.has('turn') || q.has('switch'))) return <Navigate to={`${base}/chat${loc.search}`} replace />;
  const asked: View = rest.startsWith('/chat') || rest.startsWith('/t/')
    ? 'chat'
    : rest.startsWith('/rail')
        ? 'rail'
        : rest.startsWith('/memory')
            ? 'memory'
            : 'brief';
  const topics: SnapshotTopic[] = ownTopics(snap, p);
  const lead: SnapshotTopic | undefined = leadOf(snap, p);
  // 电脑上右栏常驻，“记忆与文件”只是对话；没有负责人那一路时也没有右栏
  const view: View = asked === 'rail' && (desktop || !lead) ? 'chat' : asked;
  const halted: boolean = isHalted(p);
  const m: ProjectMetrics = metrics(rep, p, topics);
  // 专项的胶囊：话题里最急的那件（话题按列表的颜色读，和专项一览、侧栏一致）；都不急时是专项自己的状态，灰色
  const { tone: pillTone, text: pillText } = projectPill(p, topics.map(listTone), lead);
  const started: string = m.startedAt ? `${new Date(m.startedAt * 1000).toDateString() === new Date().toDateString() ? '今天' : shortTime(m.startedAt).split(' ')[0]} ${hhmm(m.startedAt)} 起` : '';
  const selTopic: string | undefined = rest.startsWith('/t/') ? decodeURIComponent(rest.slice(3)) : undefined;
  return (
    <>
      <Head
        title={p.title}
        sub={<>{p.goal ? `目标：${projectNote(p)}` : projectNote(p)}</>}
        badge={<Pill tone={pillTone} text={pillText} big />}
        tags={undefined}
        back={desktop ? undefined : '/projects'}
        expand
        right={
          desktop ? (
            <>
              {p.counts.running ? <span className="t2" style={{ fontSize: 12 }}>{p.counts.running} 在做</span> : null}
              {started ? <span className="tag t">{started}</span> : null}
              <span style={{ width: 12 }} />
              <ProjectTabs base={base} view={view} />
              {halted ? null : <ProjectMenu key={p.key} p={p} />}
            </>
          ) : halted ? undefined : (
            <ProjectMenu key={p.key} p={p} />
          )
        }
      />
      {/* 收尾、停止收进标题栏的 ⋯（主人 11-29 定），不再单独占一整行；护栏停住的专项照旧是这条停住条（继续、收尾） */}
      {halted ? <HaltBar key={p.key} p={p} /> : null}
      {desktop ? null : <ProjectTabs base={base} view={view} mobile />}
      {/* 头部那排磁贴（话题数、开张至今、token……）去掉了（T971）：要紧的在简报的各块里，用时和 token 在报告页 */}
      <div style={{ display: 'flex', flex: 1, minHeight: 0, marginTop: view === 'brief' ? 8 : 0 }}>
        {view === 'brief' ? (
          // 按专项重建（T971）：在地址栏或链接里换专项时，不沿用上一个专项的滚动位置和展开的块
          <ProjectBriefOne key={p.key} p={p} snap={snap} lead={lead} base={base} rep={rep} topics={topics} />
        ) : view === 'rail' ? (
          <ProjectRail p={p} topics={topics} mobile />
        ) : view === 'memory' ? (
          // 换专项时整个重建：不沿用上一个专项的画布、搜索和滚动位置
          <ProjectMemory key={p.key} p={p} />
        ) : lead ? (
          <>
            {/* 手机上输入框旁还有加号、停止和发送，长占位折成两行把输入框撑高：只留前半句 */}
            <Conversation
              key={lead.key}
              topicKey={lead.key}
              mode="chat"
              who="负责人"
              room={{ lead: { key: lead.key, project: p.key } }}
              head={
                // 会话体检（v47）的胶囊在这句的右边：负责人的会话离新开还有多远
                <div className="rm-lead-head">
                  {desktop ? (
                    <p className="t3 rm-lead-note">大厅里和这位负责人有关的部分；在这里说的话交给它，和在 <Link to="/butler">大厅</Link> 里 @ 它一样。</p>
                  ) : (
                    // 手机上这句常驻在对话上面，两行太占地方：只留一行
                    <p className="t3 rm-lead-note">这里说的话交给负责人，和在 <Link to="/butler">大厅</Link> 里 @ 它一样</p>
                  )}
                  <SessionChip topic={lead} />
                </div>
              }
              placeholder={desktop ? '对负责人说一句，它会协调这个专项' : '对负责人说一句'}
            />
            {desktop ? <PaneHandle spec={PROJECT_RAIL} /> : null}
            {desktop ? <ProjectRail p={p} topics={topics} /> : null}
          </>
        ) : (
          <Fallback topics={topics} sel={selTopic} desktop={desktop} />
        )}
      </div>
    </>
  );
};
export default ProjectPage;
