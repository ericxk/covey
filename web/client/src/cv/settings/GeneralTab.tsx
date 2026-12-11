/** 设置页「通用」页签（方案 A）：收口外观、话题排序、提醒与定时、对话行为与自托管账号安全，彻底拆掉旧“模型”杂物筐。 */
import React from 'react';
import type { SettingsConfigPage, SettingsRow } from '@shared/api.interface';
import { followSystem, setLight, useUi } from '../store';
import { saveTopicSort, SIDE_TOPIC_SORT_OPTIONS, useSideTopicSort, type SideTopicSort } from '../sidePrefs';
import type { Ops } from '../settingsOps';
import { Item, LineView, TimeRow, isModelRow } from './parts';

const REMINDER_DESC: Record<string, string> = {
  digest_times: '每天按点发待办和进展汇总',
  quiet_hours: '这段时间不发普通提醒',
  auto_upgrade: '空闲时按点检查并更新 Covey',
};

const TOPIC_BEHAVIOR_DESC: Record<string, string> = {
  reply_doc: '飞书里长回答怎么发',
};

/** 外观三选一（深色、浅色、跟随系统，store.ts）：通用页和手机设置首页顶上用的是这同一份 */
export const ThemeSeg: React.FC<{ className: string }> = ({ className }) => {
  const ui = useUi();
  return (
    <div className={className} role="radiogroup" aria-label="外观">
      <button
        type="button"
        role="radio"
        aria-checked={!ui.auto && !ui.light}
        className={ui.auto || ui.light ? '' : 'on'}
        onClick={() => setLight(false)}
      >
        深色
      </button>
      <button
        type="button"
        role="radio"
        aria-checked={!ui.auto && ui.light}
        className={!ui.auto && ui.light ? 'on' : ''}
        onClick={() => setLight(true)}
      >
        浅色
      </button>
      <button
        type="button"
        role="radio"
        aria-checked={ui.auto}
        className={ui.auto ? 'on' : ''}
        onClick={() => followSystem()}
      >
        跟随系统
      </button>
    </div>
  );
};

export const GeneralTab: React.FC<{
  config?: SettingsConfigPage;
  ops: Ops;
  sessions?: React.ReactNode;
}> = ({ config, ops, sessions }) => {
  const ui = useUi();
  const topicSort: SideTopicSort = useSideTopicSort();
  const reminders: SettingsRow[] = config?.reminders ?? [];
  const quietHoursOff: boolean = reminders.some((r: SettingsRow) => r.key === 'quiet_hours' && r.current === 'off');
  const nightAuto = config?.night_auto_advance;
  const autoUpgrade: SettingsRow | undefined = config?.auto_upgrade;
  const behaviorRows: SettingsRow[] = (config?.topic.rows ?? []).filter((r: SettingsRow) => !isModelRow(r));
  const hasScheduleCard: boolean = reminders.length > 0 || !!nightAuto || !!autoUpgrade;

  return (
    <>
      <section className="st-sec">
        <h3 className="st-h">外观与浏览</h3>
        <div className="st-list st-card">
          <Item label="外观" desc="只影响当前浏览器">
            <ThemeSeg className="st-seg" />
          </Item>
          <Item label="话题排序" desc={SIDE_TOPIC_SORT_OPTIONS.find((o) => o.key === topicSort)?.desc ?? '按状态优先'}>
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
            {nightAuto ? (
              <LineView
                key={nightAuto.key}
                row={nightAuto}
                ops={ops}
                desc={
                  nightAuto.current !== 'off' && (quietHoursOff || !nightAuto.window)
                    ? <span style={{ color: 'var(--wait)' }}>当前未开夜间免打扰时段，开启免打扰后才会生效</span>
                    : nightAuto.window
                      ? `免打扰时段（${nightAuto.window}）内，题面标明允许时按推荐项继续`
                      : '夜间免打扰时段内，题面标明允许时按推荐项继续'
                }
              />
            ) : null}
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
