import React, { useEffect, useState } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { FolderOpen, Play, Plus, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { newOpId, useReport, useSettings, useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { dayKey, shortWhen } from './format';
import { Conversation } from './Conversation';
import { SessionChip } from './SessionChip';
import ProjectBriefOne from './ProjectBriefOne';
import ProjectRail from './ProjectRail';
import ProjectMemory from './ProjectMemory';
import { TIMELINE_ID } from './ProjectReport';
import { Head } from './Shell';
import { Pill } from './ui';
import { haltWords, isHalted, leadOf, metrics, ownTopics, projectNote, projectPill, type ProjectMetrics } from './projectData';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { ProjectMenu, ProjectOps } from './ProjectOps';
import { useOutboxOp } from './sendOp';
import { ProjectTitleEdit, useCanProjectAvatar, useCanProjectRename, useProjectAvatarIntents, useProjectRenameIntents, withProjectAvatarIntents } from './TitleEdit';
import { openAvatarPicker } from './ProjectAvatarPicker';
import { RENAME_MS } from '@client/src/data/topicRename';
import './recover.css';
import './mproj.css';
import { bootSafeTone, byUpdated, isRunning, isWaiting, toneOf } from './lib';
import { listTone } from './topicText';
import './projects.css';
import './projectmenu.css';


/** 专项页（对话优先）：打开 /projects/<key> 默认直接进入负责人「对话」，
 * 顶栏可随时在「对话」「简报」「记忆」间切换；子话题清单、规矩与文件收进按需右滑抽屉（手机走 /rail）。
 * 旧地址 /progress、/graph 跳去 /brief，/report 跳去 /brief#bo-timeline，/chat 始终进入负责人对话。 */
type View = 'chat' | 'brief' | 'rail' | 'memory';

const ProjectTabs: React.FC<{ base: string; view: View; mobile?: boolean }> = ({ base, view, mobile }) => {
  const items: [View, string, string][] = [
    ['chat', '', '对话'],
    ['brief', '/brief', '简报'],
    ['memory', '/memory', '记忆'],
  ];
  const on = (v: View): string => (view === v ? 'on' : '');
  return (
    <div className={mobile ? 'mseg' : 'tabs'}>
      {items.map(([v, path, label]) => (
        <Link key={v} to={`${base}${path}`} className={on(v)} data-testid={`project-tab-${v}`}>{label}</Link>
      ))}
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
      <span className="pj-hn">{op.line || `已暂停，负责人不会继续推进${/token/iu.test(p.status_reason) ? '；继续后 token 重新计数' : ''}`}</span>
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
const Fallback: React.FC<{ topics: SnapshotTopic[]; sel: string | undefined; desktop: boolean; live: boolean }> = ({ topics, sel, desktop, live }) => {
  const list: SnapshotTopic[] = [...topics].sort(byUpdated);
  const cur: SnapshotTopic | undefined = list.find((t: SnapshotTopic) => t.key === sel) ?? list.find(isWaiting) ?? list.find(isRunning) ?? list[0];
  const listEl = (
    <div className={desktop ? 'rp' : 'scroll'} style={desktop ? { order: -1, borderLeft: 0, borderRight: '1px solid var(--line)', width: 280 } : { padding: 12 }}>
      <div className="rps">
        {list.map((t: SnapshotTopic) => (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`row${cur?.key === t.key && desktop ? ' on' : ''}`}>
            <i className={`dot tone-${bootSafeTone(toneOf(t), live)}`} /><TopicBadge number={t.number} /><span className="t">{t.title}</span>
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

function projectKeyOfPath(pathname: string): string {
  const m: RegExpMatchArray | null = /^\/projects\/([^/]+)(?:\/|$)/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

/** 冷启动时本地缓存里还没有这个专项：保留路由并提示正在同步，等待线上快照 */
const SyncingPage: React.FC = () => (
  <>
    <Head title="专项" back="/projects" />
    <p className="sync-wait" role="status">正在同步最新状态…</p>
  </>
);

const ProjectPage: React.FC = () => {
  const params = useParams();
  const loc = useLocation();
  const key: string = projectKeyOfPath(loc.pathname) || params.key || '';
  const desktop: boolean = useIsDesktop();
  const wide: boolean = useIsWide();
  const [drawerOpen, setDrawerOpen] = useState<boolean>(false);
  const [renaming, setRenaming] = useState<boolean>(false);
  const { data: snap } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const live: boolean = tier === 'live';
  const launchCfg = useSettings().data?.data?.launch;
  const canProjectNew: boolean = Boolean(launchCfg && launchCfg.supports_project);
  const projectRenames = useProjectRenameIntents();
  const projectAvatars = useProjectAvatarIntents();
  const canProjectAvatar: boolean = useCanProjectAvatar();
  const canProjectRename: boolean = useCanProjectRename();
  const rest: string = loc.pathname.slice(`/projects/${encodeURIComponent(key)}`.length);
  const needReport: boolean = rest.startsWith('/brief');
  const { data: rep } = useReport(key, needReport);

  useEffect(() => {
    setDrawerOpen(false);
    setRenaming(false);
  }, [key]);

  useEffect(() => {
    if (!drawerOpen) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setDrawerOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [drawerOpen]);

  if (!snap) return null;
  const projectsWithAvatars: readonly SnapshotProject[] = withProjectAvatarIntents(snap.projects, projectAvatars, Date.now());
  const rawProj: SnapshotProject | undefined = projectsWithAvatars.find((x: SnapshotProject) => x.key === key);
  // 本地缓存是裁剪过的子集，找不到专项不代表它不存在；等线上快照到达后再决定是否回看板
  if (!rawProj) return live ? <Navigate to="/" replace /> : <SyncingPage />;
  const renameIntent = projectRenames.get(rawProj.key);
  const p: SnapshotProject = renameIntent && Date.now() - renameIntent.t <= RENAME_MS && renameIntent.title
    ? { ...rawProj, title: renameIntent.title }
    : rawProj;
  const base: string = `/projects/${encodeURIComponent(key)}`;
  // compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到简报或对话；/chat 始终进对话，/brief 始终进简报
  if (rest.startsWith('/progress') || rest.startsWith('/graph')) return <Navigate to={`${base}/brief`} replace />;
  if (rest.startsWith('/report')) return <Navigate to={{ pathname: `${base}/brief`, hash: `#${TIMELINE_ID}` }} replace />;
  const q = new URLSearchParams(loc.search);
  const forceChat: boolean = rest === '' && (q.has('turn') || q.has('switch'));
  const asked: View = forceChat || rest.startsWith('/chat') || rest.startsWith('/t/')
    ? 'chat'
    : rest.startsWith('/brief')
      ? 'brief'
      : rest.startsWith('/rail')
        ? 'rail'
        : rest.startsWith('/memory')
          ? 'memory'
          : 'chat';
  const topics: SnapshotTopic[] = ownTopics(snap, p);
  const lead: SnapshotTopic | undefined = leadOf(snap, p);
  const view: View = asked === 'rail' && ((desktop && wide) || !lead) ? 'chat' : asked;
  const halted: boolean = isHalted(p);
  const m: ProjectMetrics = metrics(rep, p, topics);
  const pillLead: SnapshotTopic | undefined = lead && !live && toneOf(lead) === 'stuck'
    ? { ...lead, tone: 'running', state: '在做' }
    : lead;
  const { tone: pillTone, text: pillText } = projectPill(p, topics.map((x: SnapshotTopic) => bootSafeTone(listTone(x), live)), pillLead);
  const started: string = m.startedAt ? `${dayKey(m.startedAt) === dayKey(Date.now() / 1000) ? '今天 ' : ''}${shortWhen(m.startedAt)} 起` : '';
  const selTopic: string | undefined = rest.startsWith('/t/') ? decodeURIComponent(rest.slice(3)) : undefined;
  const canEditAvatar: boolean = canProjectAvatar && p.status !== '已取消';
  const canRenameProj: boolean = canProjectRename && p.status !== '已取消';
  const canNewHere: boolean = canProjectNew && p.status !== '做完' && p.status !== '已取消';
  const newTo: string = `/new?project=${encodeURIComponent(p.key)}`;
  const startRename: (() => void) | undefined = canRenameProj ? () => setRenaming(true) : undefined;
  const avatarTag: React.ReactNode = canEditAvatar ? (
    <button
      type="button"
      className="pj-av-btn"
      title="点击更换负责人头像"
      aria-label={`更换「${p.title}」的负责人头像`}
      data-testid="project-head-avatar"
      onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
        const r: DOMRect = e.currentTarget.getBoundingClientRect();
        openAvatarPicker(p.key, { left: r.left, right: r.right, top: r.top, bottom: r.bottom }, true);
      }}
    >
      <RoleAvatar name={p.avatar} size={24} />
    </button>
  ) : (
    <span className="pj-av-static"><RoleAvatar name={p.avatar} size={24} /></span>
  );
  return (
    <>
      <Head
        title={<ProjectTitleEdit p={p} editing={renaming} onEditingChange={setRenaming} tapToEdit={desktop} />}
        sub={<>{!live ? '正在同步 · ' : ''}{p.goal ? `目标：${projectNote(p)}` : projectNote(p)}</>}
        badge={<Pill tone={pillTone} text={pillText} big />}
        tags={avatarTag}
        back={desktop ? undefined : '/projects'}
        expand
        right={
          desktop ? (
            <>
              {p.counts.running ? <span className="t2 short" style={{ fontSize: 12 }}>{p.counts.running} 在做</span> : null}
              {started ? <span className="tag t">{started}</span> : null}
              <span style={{ width: 8 }} />
              <ProjectTabs base={base} view={view} />
              {view === 'chat' && lead ? (
                <button
                  type="button"
                  className="btn sm tdr-btn"
                  onClick={() => setDrawerOpen(true)}
                  title="查看本专项的子话题、规矩与文件"
                  data-testid="project-drawer-open"
                >
                  <FolderOpen aria-hidden="true" />
                  <span>话题与文件</span>
                  {topics.length ? <span className="tdr-n">{topics.length}</span> : null}
                </button>
              ) : null}
              {canNewHere ? (
                <Link to={newTo} className="btn sm" title={`在「${p.title}」下直接开新话题`} data-testid="project-new-topic-btn">
                  <Plus aria-hidden="true" />
                  <span>新话题</span>
                </Link>
              ) : null}
              {halted ? null : <ProjectMenu key={p.key} p={p} onRename={startRename} />}
            </>
          ) : (
            <>
              {canNewHere ? (
                <Link to={newTo} className="btn sm bt-new-m" aria-label={`在专项 ${p.title} 下开新话题`} title="新建话题" data-testid="project-new-topic-btn">
                  <Plus aria-hidden="true" />
                </Link>
              ) : null}
              {halted
                ? (startRename ? <ProjectMenu key={p.key} p={p} onRename={startRename} /> : null)
                : <ProjectMenu key={p.key} p={p} onRename={startRename} />}
            </>
          )
        }
      />
      {/* 收尾、停止收进标题栏的 ⋯，不再单独占一整行；护栏停住的专项照旧是这条停住条（继续、收尾） */}
      {halted ? <HaltBar key={p.key} p={p} /> : null}
      {desktop ? null : <ProjectTabs base={base} view={view} mobile />}
      <div style={{ display: 'flex', flex: 1, minHeight: 0, marginTop: view === 'brief' ? 8 : 0 }}>
        {view === 'brief' ? (
          <ProjectBriefOne key={p.key} p={p} snap={snap} lead={lead} base={base} rep={rep} topics={topics} />
        ) : view === 'rail' ? (
          <ProjectRail p={p} topics={topics} mobile />
        ) : view === 'memory' ? (
          <ProjectMemory key={p.key} p={p} />
        ) : lead ? (
          <>
            <Conversation
              key={lead.key}
              topicKey={lead.key}
              mode="chat"
              who="负责人"
              room={{ lead: { key: lead.key, project: p.key } }}
              head={
                <div className="rm-lead-head">
                  <span className="rm-lead-links">
                    <Link className="t3 rm-lead-note" to="/butler">前往管家 ›</Link>
                  </span>
                  <SessionChip topic={lead} />
                </div>
              }
              placeholder="对负责人说…"
            />
            {desktop && drawerOpen ? (
              <div className="tdr-mask" role="presentation" onClick={(e: React.MouseEvent) => { if (e.target === e.currentTarget) setDrawerOpen(false); }}>
                <div className="tdr-drawer" role="dialog" aria-label="话题与文件" data-testid="project-drawer">
                  <div className="tdr-head">
                    <b>话题与文件</b>
                    <button type="button" className="tdr-close" aria-label="关闭抽屉" onClick={() => setDrawerOpen(false)}>
                      <X aria-hidden="true" />
                    </button>
                  </div>
                  <ProjectRail p={p} topics={topics} />
                </div>
              </div>
            ) : null}
          </>
        ) : (
          <Fallback topics={topics} sel={selTopic} desktop={desktop} live={live} />
        )}
      </div>
    </>
  );
};
export default ProjectPage;
