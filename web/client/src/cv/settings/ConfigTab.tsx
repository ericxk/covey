/** 设置页「模型」页签（方案 A）：名副其实只管各角色默认模型与辅助模型运行状态；通知、代答、授权与扩展各归其位。 */
import React from 'react';
import { Link } from 'react-router-dom';
import type { SettingsConfigPage, SettingsExtensionSection, SettingsMainPage, SettingsRow } from '@shared/api.interface';
import { useTick } from '../ui';
import { Note, type Ops } from '../settingsOps';
import { recentLines, type RecentLine } from '../assistRecent';
import { formatModelSentence } from '../modelName';
import { whenLine } from '../settingsSearch';
import {
  Top,
  Rows,
  role,
  TOPIC_LAYOUT,
  MAIN_LAYOUT,
  BACKUP_LAYOUT,
  LEAD_LAYOUT,
  ASSIST_LAYOUT,
  Item,
  LineView,
  isModelRow,
  modelRowsOf,
  inPickerOf,
} from './parts';
import { ModelPicker } from './ModelPicker';
import { ExtensionCard } from './ExtensionCard';
import { BackupActiveBanner } from '../SchedulerBackupBar';
import { WorkerFailoverCard } from './WorkerFailoverCard';

/** 辅助模型最近一次：分流、整理专项、自动记记忆各一行，结果、耗时、时间；用了谁放在提示里 */
const RecentRuns: React.FC<{ lines: RecentLine[] }> = ({ lines }) =>
  lines.length ? (
    <div className="st-runs" role="table" aria-label="辅助模型最近一次">
      {lines.map((x: RecentLine) => (
        <div key={x.key} className={`st-run ${x.tone}`} role="row">
          <span className="st-run-f" role="cell">{x.feature}</span>
          <span className={`st-run-o ${x.tone}`} role="cell">{x.result}</span>
          <span className="st-run-t" role="cell">{x.took}</span>
          <span className="st-run-a" role="cell">{x.when}</span>
        </div>
      ))}
    </div>
  ) : <div className="st-runs"><span className="st-faint">还没调过模型</span></div>;

/** 管家和负责人：两者共用一套配置，压缩阈值收在弹层里 */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops; next?: Record<string, SettingsRow[]> }> = ({ main, lead, ops, next }) => {
  const inPicker = (r: SettingsRow): boolean => isModelRow(r) || r.key === 'compact';
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(inPicker);
  const mainEff: string = whenLine(mainModel);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item label={main.title} hint={main.note} desc={main.title.includes('负责人') ? '大厅管家和各专项负责人共用' : '大厅管家默认模型'}>
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} next={next} />
        </Item>
      ) : null}
      {lead && lead.rows.length ? (
        <Item label={lead.title} hint={lead.note} desc="专项负责人用的模型">
          <ModelPicker title={`${lead.title}的模型`} rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} eff={leadEff} next={next} />
        </Item>
      ) : null}
      {(main?.rows ?? []).filter((r: SettingsRow) => !inPicker(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
    </>
  );
};

/** 辅助模型“现在：…”一行：点名了 Harness、模型也用得上时按钮上已写明，不再重复 */
const assistNow = (a: NonNullable<SettingsConfigPage['assist']>): string => {
  const named: boolean = a.rows.some((r: SettingsRow) => role(r.key) === 'model');
  const words: string = a.words ?? '';
  return named && words.startsWith('现在：') ? '' : words;
};

const ASSIST_FOR = '后台分流、整理专项和记记忆';

export const ConfigTab: React.FC<{ p: SettingsConfigPage; hasProxy?: boolean; proxyTarget?: string; ops: Ops }> = ({ p, hasProxy, proxyTarget, ops }) => {
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const backupEff: string = whenLine(p.backup?.rows ?? []);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const assistWords: string = p.assist ? formatModelSentence(assistNow(p.assist)) : '';
  const isProxyExt = (s: SettingsExtensionSection): boolean =>
    s.tab === 'proxy' || (!s.tab && s.key === 'agent_anywhere' && !!hasProxy);
  const configExts: SettingsExtensionSection[] = (p.extensions ?? []).filter((s: SettingsExtensionSection) => !isProxyExt(s));
  const hasProxyExts: boolean = (p.extensions ?? []).some(isProxyExt);

  return (
    <>
      <div className="st-list st-card">
        <Item label={p.topic.title} hint={p.topic.note} desc="自己开或管家开的话题都用这套">
          <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} next={modelRowsOf(p.next?.topic)} />
        </Item>
        {p.more.map((r: SettingsRow) => (
          <LineView key={r.key} row={r} ops={ops} hint={p.more_note} desc="主模型派出去搜代码和查资料的子 Agent" />
        ))}
        <RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />
        {p.backup && p.backup.rows.length ? (
          <>
            <Item
              label={p.backup.title}
              hint={p.backup.note}
              desc="仅管家与专项负责人撞限流或额度见底时自动切用，普通话题不变"
            >
              <ModelPicker
                title="备用调度模型"
                rows={p.backup.rows}
                layout={BACKUP_LAYOUT}
                ops={ops}
                eff={backupEff}
                next={p.next?.backup}
              />
            </Item>
            {p.backup.status?.active ? (
              <BackupActiveBanner status={p.backup.status} ops={ops} now={now} />
            ) : null}
          </>
        ) : null}
        {p.assist ? (
          <>
            <Item label={p.assist.title} hint={p.assist.note} desc={ASSIST_FOR}
              extra={assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}>
              <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} next={p.next?.assist} />
            </Item>
            <RecentRuns lines={recentLines(p.assist.recent, now)} />
          </>
        ) : null}
      </div>
      {p.worker_failover ? (
        <WorkerFailoverCard
          wf={p.worker_failover}
          catalog={p.model_catalog ?? []}
          ops={ops}
          now={now}
        />
      ) : null}
      {configExts.map((s: SettingsExtensionSection) => <ExtensionCard key={s.key} s={s} ops={ops} />)}
      {hasProxy || hasProxyExts ? (
        <p className="st-note">
          代答和任意会话 /agent 的模型在<Link className="st-inline-link" to={proxyTarget || '/settings/proxy'}>「代答」</Link>里改。
        </p>
      ) : null}
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
    </>
  );
};

// compat(v21 的新话题页、管家页和已下线的群聊页，L4)：旧 Covey 推 main 页时照旧画
export const MainTab: React.FC<{ p: SettingsMainPage; ops: Ops }> = ({ p, ops }) => (
  <>
    <Top summary={p.summary} />
    <Rows
      rows={p.rows}
      ops={ops}
      head={p.harness ? <div className="st-r"><div className="st-l">Harness</div><div className="st-c"><div className="st-ro"><span className="st-val">{p.harness}</span></div></div></div> : undefined}
    />
    {p.more?.length ? (
      <>
        <h3 className="st-h">更多</h3>
        <Rows rows={p.more} ops={ops} />
      </>
    ) : null}
    <Note text={p.note} />
    <Note text={p.locked} />
  </>
);
