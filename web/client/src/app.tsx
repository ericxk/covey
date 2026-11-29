import React from 'react';
import { Route, Routes } from 'react-router-dom';

import Shell from './cv/Shell';
import Board from './cv/Board';
import ButlerPage from './cv/ButlerPage';
import NewTopicPage from './cv/NewTopic';
import ProjectPage from './cv/ProjectPage';
import ProjectsPage from './cv/ProjectsPage';
import SettingsPage from './cv/Settings';
import SearchPage from './cv/Search';
import TopicPage from './cv/TopicPage';
import TopicsPage from './cv/TopicsPage';
import UsageMoved from './cv/UsagePage';
import MemoryMoved from './cv/MemoryCenter';
import SchedulesPage from './cv/SchedulesPage';
import NotFound from './pages/NotFound/NotFound';

const RoutesComponent = () => {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Board />} />
        <Route path="new" element={<NewTopicPage />} />
        <Route path="butler" element={<ButlerPage />} />
        <Route path="projects" element={<ProjectsPage />} />
        <Route path="projects/:key/*" element={<ProjectPage />} />
        <Route path="topics" element={<TopicsPage />} />
        <Route path="topics/:key" element={<TopicPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="settings/:tab" element={<SettingsPage />} />
        {/* 「工作空间」「记忆」在设置左侧目录里：/settings/workspace、/settings/memory[/review|log]；以前的 /memory、/settings/memory/paths（和旧页签名）带着参数跳过去 */}
        <Route path="settings/:tab/:sub" element={<SettingsPage />} />
        <Route path="memory" element={<MemoryMoved />} />
        <Route path="memory/:tab" element={<MemoryMoved />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="usage" element={<UsageMoved />} />
        <Route path="schedules" element={<SchedulesPage />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
};

export default RoutesComponent;
