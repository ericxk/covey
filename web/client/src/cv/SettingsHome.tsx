import React from 'react';
import { Link } from 'react-router-dom';
import {
  BarChart3, Bot, BookMarked, CalendarClock, ChevronRight, Download, FolderTree, Gauge, Info, MessageSquareReply, Settings2, SlidersHorizontal,
} from 'lucide-react';
import type { SettingsNavGroup } from './settingsNav';

/** 手机设置首页（方案 A）：与电脑左栏 100% 同构的 3 大组列表（常规与偏好 / 环境与记忆 / 运行与系统），加自动化「周期任务」入口。 */
const ICONS: Record<string, React.FC<{ 'aria-hidden'?: boolean }>> = {
  general: SlidersHorizontal,
  config: Bot,
  proxy: MessageSquareReply,
  workspace: FolderTree,
  memory: BookMarked,
  usage: BarChart3,
  quota: Gauge,
  upgrade: Download,
  about: Info,
};

interface HomeMarks {
  pending: number;
  workspace: number;
  upgrade: boolean;
  quota: boolean;
}

export const SettingsHome: React.FC<{
  groups: SettingsNavGroup[];
  marks: HomeMarks;
  schedules: boolean;
  search: React.ReactNode;
  results: React.ReactNode | null;
}> = ({ groups, marks, schedules, search, results }) => (
  <div className="shome">
    {search}
    {results ?? (
      <>
        {groups.map((grp) => (
          <section key={grp.key} className="shome-sec" data-testid={`settings-home-group-${grp.key}`}>
            <h3 className="shome-h">{grp.label}</h3>
            <nav className="shome-list" aria-label={grp.label}>
              {grp.tabs.map((t) => {
                const Icon = ICONS[t.key] ?? Settings2;
                return (
                  <Link key={t.key} to={`/settings/${t.key}`} className="shome-row" data-testid={`settings-home-${t.key}`}>
                    <Icon aria-hidden />
                    <span className="shome-t">{t.label}</span>
                    {t.key === 'workspace' && marks.workspace ? <em className="a-badge wait" title={`有 ${marks.workspace} 条建议待处理`}>{marks.workspace}</em> : null}
                    {t.key === 'memory' && marks.pending ? <em className="a-badge wait" title={`有 ${marks.pending} 条记忆待审核`}>{marks.pending}</em> : null}
                    {t.key === 'upgrade' && marks.upgrade ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                    {t.key === 'quota' && marks.quota ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                    <ChevronRight className="shome-go" aria-hidden />
                  </Link>
                );
              })}
            </nav>
          </section>
        ))}
        {schedules ? (
          <section className="shome-sec">
            <h3 className="shome-h">自动化</h3>
            <nav className="shome-list" aria-label="自动化">
              <Link to="/schedules" className="shome-row" data-testid="settings-home-schedules">
                <CalendarClock aria-hidden />
                <span className="shome-t">周期任务</span>
                <ChevronRight className="shome-go" aria-hidden />
              </Link>
            </nav>
          </section>
        ) : null}
      </>
    )}
  </div>
);
