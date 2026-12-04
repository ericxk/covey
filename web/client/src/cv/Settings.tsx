/** 设置页的页壳：目录、搜索、按页签分发（各页签和零件在 settings/ 里，T1171）。 */
import React, { Suspense, lazy, useMemo, useState } from 'react';
import { Link, Navigate, NavLink, useLocation, useParams } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import type {
  DiscussionSwitches,
  SettingsConfigPage,
  SettingsData,
  SettingsError,
  SettingsGroupsPage,
  SettingsMainPage,
  SettingsProxyPage,
  SettingsTopicPage,
  SettingsWorkspacePage,
} from '@shared/api.interface';
import { useMemoryMode, useQuota, useSchedules, useSettings, useSnapshot, useUpgrade } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { SettingsHome } from './SettingsHome';
import { ThemeToggle } from './ThemeToggle';
import { parseWorkRoute, useLastWorkPath } from './workTabs';
import { setProjectDefaultView, useProjectDefaultView, type ProjectDefaultView } from './sidePrefs';
import { schedulesOn } from './schedules';
import { MainMemory } from './MainMemory';
import { UsagePanel } from './UsagePage';
import { UpgradePanel } from './Upgrade';
import { QuotaPanel } from './Quota';
import { QUOTA_TAB, capsuleOf, quotaOn } from './quota';
import { UPGRADE_TAB, upgradeMark, upgradeOn } from './upgrade';
import { ABOUT_TAB, aboutOf } from './about';
import { AboutTab } from './settings/AboutTab';
import { canDo } from './webOps';
import { Head } from './Shell';
import * as RP from './reposPage';
import { MEMORY_TAB, WORKSPACE_TAB, memoryPending, movedTo, settingsTabs, settingsTabsLeft, withSearch, workspaceOn, workspacePending } from './pathsDevices';
import { useSettingsOps, type Ops } from './settingsOps';
import { MemoryPane } from './MemoryCenter';
import { WorkspacePane } from './Workspace';
import { countByTab, filterGroups, searchGroups, type SearchGroup } from './settingsSearch';
import './settings.css';
import { ProxyTab } from './settings/ProxyTab';
import { TopicTab, WorkspaceTab, GroupsTab } from './settings/LegacyTabs';
import { ConfigTab, MainTab } from './settings/ConfigTab';
import { SearchResults, SearchBox } from './settings/SearchResults';

const ErrorPage: React.FC<{ error: string }> = ({ error }) => (
  <div className="st-empty">
    <p>{error}</p>
  </div>
);
const isErr = (p: unknown): p is SettingsError => !!p && typeof p === 'object' && typeof (p as SettingsError).error === 'string';
/** 代答页推来了、读得出来（模型页的代答一行用它的 rows） */
const isProxyPage = (p: unknown): p is SettingsProxyPage => !!p && typeof p === 'object' && !isErr(p) && Array.isArray((p as SettingsProxyPage).rows);

/** 自托管构建才有的“已登录的浏览器”。__SELFHOST__ 是构建期常量（vite.selfhost.config.ts 里是 true，vite.config.ts 里是 false）：
 *  妙搭构建里这一段连同 import 整个摇掉，不多出一个永远不加载的分块，一键部署也不用带上自托管的文件 */
const SessionsPanel = __SELFHOST__ ? lazy(() => import('@client/src/selfhost/SessionsPanel')) : null;

const Body: React.FC<{ data: SettingsData; tab: string; ops: Ops }> = ({ data, tab, ops }) => {
  const page = (data as unknown as Record<string, unknown>)[tab];
  const f: string = data.feishu;
  if (isErr(page)) return <ErrorPage error={page.error} />;
  if (!page) return <ErrorPage error="这一页的配置还没同步过来（Covey 不在线或版本旧），稍后刷新" />;
  switch (tab) {
    case 'config': return <ConfigTab p={page as SettingsConfigPage} proxy={isProxyPage(data.proxy) ? data.proxy : undefined} ops={ops} />;
    // compat(v21 的新话题页、管家页和已下线的群聊页，L4)：旧 Covey 推 topic、main、groups 页时照旧画；retire when 在用的 Covey 都报到 ≥ v22、且都是群聊页下线之后的版本（版本握手），再预告一个版本后删
    case 'topic': return <TopicTab p={page as SettingsTopicPage} ops={ops} />;
    case 'main': return <MainTab p={page as SettingsMainPage} ops={ops} />;
    case 'workspace': return <WorkspaceTab p={page as SettingsWorkspacePage} ops={ops} />;
    case 'groups': return <GroupsTab p={page as SettingsGroupsPage} ops={ops} />;
    case 'proxy': return <ProxyTab p={page as SettingsProxyPage} ops={ops} feishu={f} />;
    default: return <ErrorPage error="暂不支持显示此页面" />;
  }
};

/* 设置目录（B1，DESIGN 2.1）：模型 · 工作空间 · 记忆 · 代答 · 用量 · 账号与额度 · 更新。
   「工作空间」（WORKSPACE_TAB，/settings/workspace）：Covey 推了常用路径、设备或主目录块就有，右边嵌 WorkspacePane（Workspace.tsx：常用路径建议、
   AGENTS.md 建议和原来的路径与设备）；旧 Covey 没推 repos 时推的「工作区」页（key 也是 workspace）照旧由 Body 画 WorkspaceTab。
   「记忆」（MEMORY_TAB，/settings/memory）：记忆开着（v43 一页式，旧 Covey v37 照旧画 MainMemory）才有，数据不在 settings 条目里，自己取，
   右边嵌 MemoryPane。两项各挂自己的待审核数（pathsDevices.ts memoryPending、workspacePending）。 */
/** 「用量」（T1001：从看板右栏的用量卡挪进设置，排在代答后、账号与额度前）：数据不在 settings 条目里，自己取；/usage 跳过来 */
const USAGE_TAB = { key: 'usage', label: '用量' };

/** 个人界面偏好（仅存本地浏览器，不改动服务端契约）：控制进专项默认先看负责人对话还是先看简报 */
const ProjectViewPrefCard: React.FC = () => {
  const pref: ProjectDefaultView = useProjectDefaultView();
  return (
    <section className="st-sec" data-testid="settings-project-default-view">
      <h3 className="st-h">界面偏好</h3>
      <div className="st-list st-card">
        <div className="st-item">
          <div className="st-item-t">
            <div className="st-item-l" title="点左侧专项树、看板或工作标签进入专项时默认打开的视图；随时可在专项页顶栏切换">进专项默认打开</div>
            <div className="st-item-d">按习惯选择直接进入负责人对话，或先看专项简报概览</div>
          </div>
          <div className="st-item-c">
            <div className="st-opts" role="radiogroup" aria-label="进专项默认打开">
              <button
                type="button"
                role="radio"
                aria-checked={pref === 'chat'}
                className={`st-opt${pref === 'chat' ? ' on' : ''}`}
                onClick={() => setProjectDefaultView('chat')}
              >
                对话优先（默认）
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={pref === 'brief'}
                className={`st-opt${pref === 'brief' ? ' on' : ''}`}
                onClick={() => setProjectDefaultView('brief')}
              >
                简报优先
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
};

/** v66：讨论组、依次接手（接力）、飞书群里点名负责人这三个开关和认领路由的轻模型，只读：都是服务的环境变量，改了重启服务才生效。
 *  旧 Covey 不推 discussions，这一节不画 */
const DiscussionSwitchesCard: React.FC<{ sw: DiscussionSwitches }> = ({ sw }) => {
  const rows: { label: string; on: boolean; env: string; what: string }[] = [
    { label: '讨论组', on: sw.on, env: 'COVEY_DISCUSSIONS', what: '侧栏「讨论组」：拉几位负责人一起聊，不 @ 时按职责认领由谁接' },
    { label: '依次接手', on: sw.baton, env: 'COVEY_BATON', what: '大厅里同时 @ 几位负责人时按点的顺序一位接一位回，不再由管家归口' },
    { label: '飞书群点名负责人', on: sw.lead_mentions, env: 'COVEY_LEAD_MENTIONS', what: '飞书群里点名某位负责人时由它直接接话' },
  ];
  const models: [string, string][] = Object.entries(sw.claim_model.models);
  return (
    <section className="st-sec" data-testid="settings-discussions">
      <h3 className="st-h">讨论组与认领</h3>
      <div className="st-list st-card">
        {rows.map((r) => (
          <div className="st-item" key={r.label}>
            <div className="st-item-t">
              <div className="st-item-l">{r.label}</div>
              <div className="st-item-d">{r.what}</div>
            </div>
            <div className="st-item-c">
              <span className={`st-tag st-sw-${r.on ? 'on' : 'off'}`} title={`环境变量 ${r.env}`}>{r.on ? '开着' : '关着'}</span>
            </div>
          </div>
        ))}
        <div className="st-item">
          <div className="st-item-t">
            <div className="st-item-l">认领路由的轻模型</div>
            <div className="st-item-d">
              讨论组里没人 @ 时，问它一次该由谁接；改环境变量 {sw.claim_model.env || 'COVEY_CLAIM_MODEL'} 后重启服务生效，这里只能看
              {models.length ? <span className="st-models">{models.map(([h, m]) => `${h}：${m || '它自己的默认'}`).join(' · ')}</span> : null}
            </div>
          </div>
          <div className="st-item-c">
            <span className="st-val mono" data-testid="claim-model">{sw.claim_model.set || '没设'}</span>
          </div>
        </div>
      </div>
    </section>
  );
};

const SettingsPage: React.FC = () => {
  const { tab, sub } = useParams<{ tab: string; sub?: string }>();
  const loc = useLocation();
  const q = useSettings();
  const mem = useMemoryMode();
  const ops: Ops = useSettingsOps();
  const snap = q.data ?? null;
  const [query, setQuery] = useState<string>('');
  // 「记忆」一类：记忆开着（v43、旧 Covey 的 v37）；「工作空间」：推了常用路径、设备或主目录块。各自的待审核数（迁移带来的不算）挂在那一行右边
  // compat(v37 旧记忆页，L1)：Covey 没推 memory:index 时退回旧键 memory、画旧的设置页「记忆」MainMemory；retire when 在用的 Covey 都报到数据约定 ≥ v43（docs/compat.md 版本握手），再预告一个版本后删
  const memoryOn: boolean = mem.mode === 'v43' || mem.mode === 'v37';
  const pending: number = mem.mode === 'v43' ? memoryPending(mem.index?.counts) : 0;
  const wsPending: number = mem.mode === 'v43' ? workspacePending(mem.index?.counts) : 0;
  // 「更新」（v39）：Covey 认 upgrade 操作、也推过版本条目才有，排在最后
  const upgradable: boolean = canDo(snap?.data.ops, 'upgrade');
  const up = useUpgrade(upgradable);
  const upgradeShown: boolean = upgradeOn(snap?.data.ops, up.data);
  // v43：Covey 推了 repos 就把「工作区」换成「仓库」（旧 Covey 照旧）；「常用路径」「设备」两页的内容在「工作空间」里，这里不画
  const covTabs: { key: string; label: string }[] = snap ? settingsTabsLeft(RP.tabsWithRepos(snap.data.tabs, snap.data)) : [];
  // compat(v43 之前的「工作区」页，L2)：Covey 没推 repos、推的是旧「工作区」页（key 也是 workspace）时照旧画它；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
  const oldWorkspace: boolean = covTabs.some((t) => t.key === WORKSPACE_TAB.key);
  const base: { key: string; label: string }[] = snap ? settingsTabs(covTabs, { workspace: workspaceOn(snap.data), memory: memoryOn }) : [];
  // 「账号与额度」（v42）：Covey 认 quota_refresh 操作、也推了来源才有，排在「更新」前
  const quotable: boolean = canDo(snap?.data.ops, 'quota_refresh');
  const qt = useQuota(quotable);
  const quotaShown: boolean = quotaOn(snap?.data.ops, qt.data);
  const withUsage: { key: string; label: string }[] = snap ? [...base, USAGE_TAB] : base;
  const withQuota: { key: string; label: string }[] = quotaShown ? [...withUsage, QUOTA_TAB] : withUsage;
  const withUpgrade: { key: string; label: string }[] = upgradeShown ? [...withQuota, UPGRADE_TAB] : withQuota;
  // 「能做什么」（只读，飞书设置卡点进来）：Covey 推了 about 才列在最后；没推时目录里不列，直接打开 /settings/about 写一句还没同步
  const about = aboutOf(snap?.data);
  const rawTabs: { key: string; label: string }[] = about ? [...withUpgrade, ABOUT_TAB] : withUpgrade;
  const seenTabKeys = new Set<string>();
  const tabs: { key: string; label: string }[] = rawTabs.filter((t) => {
    if (seenTabKeys.has(t.key)) return false;
    seenTabKeys.add(t.key);
    return true;
  });
  const qMark: boolean = quotaShown && !!capsuleOf(qt.data?.data);
  const mark: boolean = !!upgradeMark(up.data?.data);
  const first: string | undefined = tabs[0]?.key;
  const desktop: boolean = useIsDesktop();
  const lastWork: string = useLastWorkPath();
  const { data: workSnap } = useSnapshot();
  const backLabel: string = useMemo(() => {
    const parsed = parseWorkRoute(lastWork.split('?')[0]);
    if (parsed?.type === 'topic') {
      const t = workSnap?.topics.find((x) => x.key === parsed.key);
      return t?.number ? `返回 T${t.number}` : '返回刚才的话题';
    }
    if (parsed?.type === 'project') {
      const p = workSnap?.projects.find((x) => x.key === parsed.key);
      return p ? `返回 ${p.title}` : '返回刚才的专项';
    }
    return '返回工作区';
  }, [lastWork, workSnap]);
  // 周期任务（v48）：手机没有侧栏，从设置首页进（T1022）
  const schedOn: boolean = schedulesOn(snap?.data.ops, useSchedules(canDo(snap?.data.ops, 'schedule_save')).data);
  const searchable: SearchGroup[] = useMemo(() => (snap ? searchGroups(snap.data, tabs) : []), [snap, tabs]);
  // 手机的分类页没有搜索框：首页的搜索词不带进去
  const searching: boolean = query.trim().length > 0 && (desktop || !tab);
  const found: SearchGroup[] = useMemo(() => filterGroups(searchable, query), [searchable, query]);
  const counts: Record<string, number> = countByTab(found);
  const moreNote: string = snap && snap.data.config && !('error' in snap.data.config) ? snap.data.config.more_note : '';
  // 「记忆」「更新」要等各自的数据取回来再判断有没有，免得刷新时先被跳到第一页
  // 旧地址 /settings/repos、/settings/nodes、/settings/devices 和 /settings/memory/paths（repos、devices、nodes）跳到「工作空间」，参数全带上（DESIGN 2.2）
  const moved: string | null = movedTo(tab, sub);
  if (moved) return <Navigate to={withSearch(moved, loc.search)} replace />;
  // /settings/<别的>/<子路径>：只有「记忆」有下一级（paths 和旧页签），别的去掉子路径
  if (sub && tab !== MEMORY_TAB.key) return <Navigate to={withSearch(`/settings/${tab}`, loc.search)} replace />;
  const waiting: boolean = (tab === MEMORY_TAB.key && mem.mode === 'loading') || (tab === UPGRADE_TAB.key && upgradable && up.isLoading) || (tab === QUOTA_TAB.key && quotable && (qt.isLoading || (qt.isError && !qt.data)));
  // 手机（T1022）：/settings 是设置首页（一类一行的列表），不跳到第一类
  if (snap && first && !waiting && tab !== ABOUT_TAB.key && (desktop ? !tab || !tabs.some((t) => t.key === tab) : !!tab && !tabs.some((t) => t.key === tab))) {
    return <Navigate to={desktop ? `/settings/${first}` : '/settings'} replace />;
  }
  if (!desktop && !tab) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="设置" />
        <div className="st-wrap">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <SettingsHome
              tabs={tabs}
              marks={{ pending, workspace: oldWorkspace ? 0 : wsPending, upgrade: mark, quota: qMark }}
              schedules={schedOn}
              search={<SearchBox q={query} onChange={setQuery} />}
              results={searching ? <div className="st-body"><SearchResults found={found} q={query} ops={ops} moreNote={moreNote} /></div> : null}
            />
          ) : (
            <div className="st-empty">
              <p>尚未同步设置数据，请确认服务已升级并运行</p>
            </div>
          )}
        </div>
      </div>
    );
  }
  // 电脑端使用方案 1 扁平单层顶栏（返回刚才的工作区 + 水平分类标签 + 搜索），彻底消除双侧栏嵌套
  const label: string = tabs.find((t) => t.key === tab)?.label ?? (tab === ABOUT_TAB.key ? ABOUT_TAB.label : '设置');
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {desktop ? (
        <header className="st-topbar" data-testid="settings-topbar">
          <Link to={lastWork} className="st-back" title={`回到 ${lastWork}`} data-testid="settings-back">
            <ArrowLeft aria-hidden="true" />
            <span>{backLabel}</span>
          </Link>
          <nav className="st-flattabs" aria-label="设置分类">
            {tabs.map((t) => (
              <NavLink
                key={t.key}
                to={`/settings/${t.key}`}
                onClick={() => setQuery('')}
                className={({ isActive }) => ['st-flattab', isActive && !searching ? 'on' : '', searching && !counts[t.key] ? 'dim' : ''].filter(Boolean).join(' ')}
              >
                <span>{t.label}</span>
                {searching && counts[t.key] ? <span className="st-tabn">{counts[t.key]}</span> : null}
                {t.key === WORKSPACE_TAB.key && !oldWorkspace && wsPending && !searching ? <em className="a-badge wait" title={`有 ${wsPending} 条常用路径或 AGENTS.md 建议待处理`} data-testid="settings-workspace-pending">{wsPending}</em> : null}
                {t.key === MEMORY_TAB.key && pending && !searching ? <em className="a-badge wait" title={`有 ${pending} 条记忆待审核`} data-testid="settings-memory-pending">{pending}</em> : null}
                {t.key === UPGRADE_TAB.key && mark ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                {t.key === QUOTA_TAB.key && qMark ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
              </NavLink>
            ))}
          </nav>
          <div className="st-topsearch">
            <SearchBox q={query} onChange={setQuery} />
          </div>
          <ThemeToggle />
        </header>
      ) : (
        <Head title={label} back="/settings" />
      )}
      <div className="st-wrap">
        <div className="st-in st-a st-flat">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <div className="st-body">
              {searching ? <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} />
                : tab === WORKSPACE_TAB.key && !oldWorkspace ? (
                  <>
                    <h2 className="st-ph">{WORKSPACE_TAB.label}</h2>
                    <WorkspacePane />
                  </>
                ) : tab === MEMORY_TAB.key ? (
                  <>
                    <h2 className="st-ph">{MEMORY_TAB.label}</h2>
                    {mem.mode === 'v37' ? <MainMemory /> : <MemoryPane sub={sub} />}
                  </>
                ) : tab === USAGE_TAB.key ? (
                  <>
                    <h2 className="st-ph">{USAGE_TAB.label}</h2>
                    <UsagePanel />
                  </>
                ) : tab === ABOUT_TAB.key ? (
                  <>
                    <h2 className="st-ph">{ABOUT_TAB.label}</h2>
                    <AboutTab about={about} />
                  </>
                ) : tab === UPGRADE_TAB.key ? (
                  <>
                    <h2 className="st-ph">{UPGRADE_TAB.label}</h2>
                    <UpgradePanel />
                  </>
                ) : tab === QUOTA_TAB.key ? (
                  <>
                    <h2 className="st-ph">{QUOTA_TAB.label}</h2>
                    <QuotaPanel />
                  </>
                ) : (
                  <>
                    <h2 className="st-ph">{tabs.find((t) => t.key === tab)?.label ?? ''}</h2>
                    <Body data={snap.data} tab={tab ?? ''} ops={ops} />
                  </>
                )}
              {tab === 'config' && !searching ? <ProjectViewPrefCard /> : null}
              {tab === 'config' && !searching && snap.data.discussions ? <DiscussionSwitchesCard sw={snap.data.discussions} /> : null}
              {SessionsPanel && tab === 'config' && !searching ? <Suspense fallback={null}><SessionsPanel /></Suspense> : null}
            </div>
          ) : (
            <div className="st-empty">
              <p>尚未同步设置数据，请确认服务已升级并运行</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
export default SettingsPage;
