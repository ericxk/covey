import React, { useEffect } from 'react';
import { Navigate } from 'react-router-dom';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { Head } from './Shell';
import { openNewTopicMode, summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { BREAK_KEY, SEND_KEY } from './composerText';
import './launch.css';

/** 新话题页：和飞书私聊里点「开始任务」一样，选好就直接开工。输入框和对话里的同一个（边写边渲染、放大、附件、草稿按本页存） */
const DRAFT_KEY = '__new_topic__';
const NewTopicPage: React.FC = () => {
  const box = useLaunchBox();
  // 开新话题只在大厅里开（T1022）：有大厅（管家开着）时 /new 跳到大厅、输入框切到「开新话题」；管家关着没有大厅的部署照旧用这一页
  const hall: boolean = !!useSnapshot().data?.butler_key;
  useEffect(() => {
    if (hall && box) openNewTopicMode();
  }, [hall, box]);
  // compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到新地址；retire when 不再有旧链接在流通（不看 Covey 版本：现版 Covey 生成的都是新地址），目前保留
  if (hall && box) return <Navigate to="/butler" replace />;
  if (!box) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="新话题" />
        <p className="t3" style={{ padding: 24 }}>尚未收到新话题配置，更新 Covey 后即可使用。</p>
      </div>
    );
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="新话题" />
      <div className="lx-page">
        <div className="lx-page-in">
          <div className="lx-newbox">
            <Composer
              topicKey={DRAFT_KEY}
              maxSeq={0}
              placeholder="输入要做的事…"
              launch={box}
              launchOnly
              extra={summaryTags(box.data, box.sel).join(' · ')}
              hint={`${SEND_KEY} 开始任务 · ${BREAK_KEY} 换行 · 支持粘贴图片或拖入文件`}
            />
          </div>
          <div style={{ marginTop: 8 }}>
            <LaunchNote box={box} />
          </div>
          <LaunchPanel box={box} className="flat lx-cfg" />
        </div>
      </div>
    </div>
  );
};
export default NewTopicPage;
