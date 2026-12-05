/** 设置页「通用」页签（方案 A）：收口外观、话题排序、提醒与定时、对话行为与自托管账号安全，彻底拆掉旧“模型”杂物筐。 */
import React from 'react';
import type { SettingsConfigPage, SettingsRow } from '@shared/api.interface';
import { setLight, useUi } from '../store';
import { saveTopicSort, SIDE_TOPIC_SORT_OPTIONS, useSideTopicSort, type SideTopicSort } from '../sidePrefs';
import type { Ops } from '../settingsOps';
import { Item, LineView, TimeRow, isModelRow } from './parts';

const REMINDER_DESC: Record<string, string> = {
  digest_times: '每天定时推送待处理与进展汇总',
  quiet_hours: '该时段内暂缓非紧急推送',
  auto_upgrade: '空闲时按点检查更新并自动重启',
};

const TOPIC_BEHAVIOR_DESC: Record<string, string> = {
  reply_doc: '飞书里超长回复的展示方式',
};

export const GeneralTab: React.FC<{
  config?: SettingsConfigPage;
  ops: Ops;
  sessions?: React.ReactNode;
}> = ({ config, ops, sessions }) => {
  const ui = useUi();
  const topicSort: SideTopicSort = useSideTopicSort();
  const reminders: SettingsRow[] = config?.reminders ?? [];
  const autoUpgrade: SettingsRow | undefined = config?.auto_upgrade;
  const behaviorRows: SettingsRow[] = (config?.topic.rows ?? []).filter((r: SettingsRow) => !isModelRow(r));
  const hasScheduleCard: boolean = reminders.length > 0 || !!autoUpgrade;

  return (
    <>
      <section className="st-sec">
        <h3 className="st-h">外观与浏览</h3>
        <div className="st-list st-card">
          <Item label="外观" desc="立即切换当前浏览器主题">
            <div className="st-seg" role="radiogroup" aria-label="外观">
              <button
                type="button"
                role="radio"
                aria-checked={!ui.light}
                className={ui.light ? '' : 'on'}
                onClick={() => setLight(false)}
              >
                深色
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={ui.light}
                className={ui.light ? 'on' : ''}
                onClick={() => setLight(true)}
              >
                浅色
              </button>
            </div>
          </Item>
          <Item label="话题排序" desc={`侧栏与列表默认排序：${SIDE_TOPIC_SORT_OPTIONS.find((o) => o.key === topicSort)?.desc ?? '按状态优先'}`}>
            <div className="st-selc">
              <select
                className="st-sel"
                value={topicSort}
                aria-label="话题排序"
                onChange={(e: React.ChangeEvent<HTMLSelectElement>) => saveTopicSort(e.target.value as SideTopicSort)}
              >
                {SIDE_TOPIC_SORT_OPTIONS.map((o) => (
                  <option key={o.key} value={o.key}>{o.label}</option>
                ))}
              </select>
            </div>
          </Item>
        </div>
      </section>

      {hasScheduleCard ? (
        <section className="st-sec">
          <h3 className="st-h">提醒与定时</h3>
          <div className="st-list st-card">
            {reminders.map((r: SettingsRow) => (
              <TimeRow key={r.key} row={r} ops={ops} desc={REMINDER_DESC[r.key]} />
            ))}
            {autoUpgrade ? (
              <TimeRow row={autoUpgrade} ops={ops} desc={REMINDER_DESC.auto_upgrade} />
            ) : null}
          </div>
        </section>
      ) : null}

      {behaviorRows.length ? (
        <section className="st-sec">
          <h3 className="st-h">对话行为</h3>
          <div className="st-list st-card">
            {behaviorRows.map((r: SettingsRow) => (
              <LineView key={r.key} row={r} ops={ops} desc={TOPIC_BEHAVIOR_DESC[r.key]} />
            ))}
          </div>
        </section>
      ) : null}

      {sessions ? <section className="st-sec">{sessions}</section> : null}
    </>
  );
};
