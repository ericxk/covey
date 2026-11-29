import React from 'react';
import { Head } from './Shell';
import { summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { BREAK_KEY, SEND_KEY } from './composerText';
import './launch.css';

/** 新话题页：和飞书私聊里点「开始任务」一样，选好就直接开工。输入框和对话里的同一个（边写边渲染、放大、附件、草稿按本页存） */
const DRAFT_KEY = '__new_topic__';
const NewTopicPage: React.FC = () => {
  const box = useLaunchBox();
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
