import React from 'react';
import { Link } from 'react-router-dom';
import { BarChart3, Bot, BookMarked, CalendarClock, ChevronRight, Download, FolderTree, Gauge, Info, MessageSquareReply, Moon, Settings2, Sun } from 'lucide-react';
import { setLight, useUi } from './store';

/** 手机的设置首页（T1022）：像手机系统的设置，一类一行，点进去是带返回键的一页（/settings/<类>）；不再是顶上一排横着滑的分类加下面的内容。
 *  工作空间和记忆的待处理数、有新版本、账号要处理标在那一行上；周期任务从这里进（手机没有侧栏）；深色、浅色在最下面一行（手机顶栏不再放切换按钮）。
 *  电脑上的设置页不变：左边一列分类、右边内容。 */
const ICONS: Record<string, React.FC<{ 'aria-hidden'?: boolean }>> = {
  config: Bot,
  workspace: FolderTree,
  memory: BookMarked,
  proxy: MessageSquareReply,
  usage: BarChart3,
  quota: Gauge,
  upgrade: Download,
  about: Info,
};

interface HomeMarks {
  /** 记忆待审核几条 */
  pending: number;
  /** 工作空间待处理几条（常用路径、AGENTS.md 建议） */
  workspace: number;
  /** 有新版本 */
  upgrade: boolean;
  /** 账号与额度有要处理的 */
  quota: boolean;
}

export const SettingsHome: React.FC<{
  tabs: { key: string; label: string }[];
  marks: HomeMarks;
  schedules: boolean;
  search: React.ReactNode;
  results: React.ReactNode | null;
}> = ({ tabs, marks, schedules, search, results }) => {
  const ui = useUi();
  return (
    <div className="shome">
      {search}
      {results ?? (
        <>
          <nav className="shome-list" aria-label="设置分类">
            {tabs.map((t: { key: string; label: string }) => {
              const Icon = ICONS[t.key] ?? Settings2;
              return (
                <Link key={t.key} to={`/settings/${t.key}`} className="shome-row" data-testid={`settings-home-${t.key}`}>
                  <Icon aria-hidden />
                  <span className="shome-t">{t.label}</span>
                  {t.key === 'workspace' && marks.workspace ? <em className="a-badge wait" title={`有 ${marks.workspace} 条常用路径或 AGENTS.md 建议待处理`}>{marks.workspace}</em> : null}
                  {t.key === 'memory' && marks.pending ? <em className="a-badge wait" title={`有 ${marks.pending} 条记忆待审核`}>{marks.pending}</em> : null}
                  {t.key === 'upgrade' && marks.upgrade ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                  {t.key === 'quota' && marks.quota ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                  <ChevronRight className="shome-go" aria-hidden />
                </Link>
              );
            })}
          </nav>
          {schedules ? (
            <nav className="shome-list" aria-label="自动化">
              <Link to="/schedules" className="shome-row" data-testid="settings-home-schedules">
                <CalendarClock aria-hidden />
                <span className="shome-t">周期任务</span>
                <ChevronRight className="shome-go" aria-hidden />
              </Link>
            </nav>
          ) : null}
          <div className="shome-list">
            <div className="shome-row shome-static">
              {ui.light ? <Sun aria-hidden /> : <Moon aria-hidden />}
              <span className="shome-t">外观</span>
              <span className="shome-seg" role="radiogroup" aria-label="外观">
                <button type="button" role="radio" aria-checked={!ui.light} className={ui.light ? '' : 'on'} onClick={() => setLight(false)}>深色</button>
                <button type="button" role="radio" aria-checked={ui.light} className={ui.light ? 'on' : ''} onClick={() => setLight(true)}>浅色</button>
              </span>
            </div>
          </div>
        </>
      )}
    </div>
  );
};
