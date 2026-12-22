/** 设置页「模型」页签（两分区渐进收拢）：上区「默认模型」（新话题、管家和负责人、辅助模型 + 轻状态胶囊），下区「受限自动备用」（管家与负责人备用 + 普通话题自动备用）。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ChevronDown } from 'lucide-react';
import type { SettingsConfigPage, SettingsExtensionSection, SettingsMainPage, SettingsRow } from '@shared/api.interface';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { useTick } from '../ui';
import { Note, type Ops } from '../settingsOps';
import {
  INITIAL_ASSIST_FOLD,
  assistHealthSummary,
  isAssistFoldOpen,
  recentLines,
  syncAssistFoldState,
  toggleAssistFoldState,
  type AssistFoldState,
  type RecentLine,
} from '../assistRecent';
import { formatModelSentence } from '../modelName';
import { formatFilteredHint } from '../switchConfig';
import { configProxyFooterSubject, isProxyExtensionSection, whenLine } from '../settingsSearch';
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
import { ModelOverridesNotice } from './ModelOverridesNotice';
import { ExtensionCard } from './ExtensionCard';
import { BackupActiveBanner } from '../SchedulerBackupBar';
import { WorkerFailoverCard, WorkerFailoverInfoPopover } from './WorkerFailoverCard';

/** 辅助模型最近一次：桌面 4 列（功能、结果与通道、耗时、时间），窄屏改两行流式（功能 + 状态 + 时间 / 通道与熔断整行） */
const RecentRuns: React.FC<{ lines: RecentLine[] }> = ({ lines }) =>
  lines.length ? (
    <div className="st-runs" role="table" aria-label="辅助模型最近一次">
      {lines.map((x: RecentLine) => {
        const whoParts: string[] = x.who !== '—' ? x.who.split(' · ').filter(Boolean) : [];
        return (
          <div key={x.key} className={`st-run ${x.tone}${x.stale ? ' stale' : ''}`} role="row" data-testid={x.stale ? 'assist-run-stale' : 'assist-run'} data-attention={x.attention}>
            <span className="st-run-f" role="cell">{x.feature}</span>
            <span className="st-run-r" role="cell">
              <span className={`st-run-o ${x.tone}`}>{x.result}</span>
              {x.stale || whoParts.length > 0 || x.pause ? (
                <span className="st-run-v">
                  {x.stale ? <b className="st-run-tag">旧配置</b> : null}
                  {whoParts.length > 0 ? (
                    <span className="st-run-who">
                      {whoParts.map((part: string, idx: number) => (
                        <span key={`${idx}-${part}`} className="st-run-seg">
                          {idx > 0 ? <span className="st-run-sep" aria-hidden="true">·</span> : null}
                          <span>{part}</span>
                        </span>
                      ))}
                    </span>
                  ) : null}
                  {x.pause ? <span className="st-run-pause">{x.pause}</span> : null}
                </span>
              ) : null}
            </span>
            <span className="st-run-t" role="cell">{x.took}</span>
            <span className="st-run-a" role="cell">{x.when}</span>
          </div>
        );
      })}
    </div>
  ) : <div className="st-runs"><span className="st-faint">还没调过模型</span></div>;

/** 管家和负责人：两者共用一套配置，压缩阈值收在弹层里 */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops; next?: Record<string, SettingsRow[]> }> = ({ main, lead, ops, next }) => {
  const inPicker = (r: SettingsRow): boolean => isModelRow(r) || r.key === 'compact';
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(inPicker);
  const mainEff: string = whenLine(mainModel);
  const mainFiltered: string = formatFilteredHint(main?.filtered_options);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item
          label={main.title}
          hint={main.note}
          desc={main.title.includes('负责人') ? '大厅管家和各专项负责人共用' : '大厅管家默认模型'}
          extra={mainFiltered ? <div className="st-item-d" data-testid="main-filtered-hint">{mainFiltered}</div> : undefined}
        >
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} filteredHint={mainFiltered} next={next} />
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
  const { hash } = useLocation();
  const failoverSecRef = useRef<HTMLElement | null>(null);
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const backupEff: string = whenLine(p.backup?.rows ?? []);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const assistWords: string = p.assist ? formatModelSentence(assistNow(p.assist)) : '';
  const assistFiltered: string = formatFilteredHint(p.assist?.filtered_options);

  const assistLines: RecentLine[] = useMemo(
    () => (p.assist ? recentLines(p.assist.recent, now) : []),
    [p.assist, now],
  );
  const assistHealth = useMemo(
    () => assistHealthSummary(p.assist?.recent, now),
    [p.assist?.recent, now],
  );

  // 出现当前红色异常（error）或当前橙色超时/限流/冷却提示（notice）时自动展开并在变化时重置手动收起（U14）；超龄历史失败（stale）与全正常默认折成 1 行胶囊
  const [assistFold, setAssistFold] = useState<AssistFoldState>(() =>
    syncAssistFoldState(INITIAL_ASSIST_FOLD, assistHealth.abnormalKey),
  );
  useEffect(() => {
    setAssistFold((prev: AssistFoldState) => syncAssistFoldState(prev, assistHealth.abnormalKey));
  }, [assistHealth.abnormalKey]);
  const assistOpen: boolean = assistHealth.hasLines && isAssistFoldOpen(assistFold, assistHealth.abnormalKey);

  // 站内搜索或外链直达 #worker-failover 时定位到整个「受限自动备用」分区，保证标题与规则说明不被滚出视口
  useEffect(() => {
    if (hash !== '#worker-failover' || !failoverSecRef.current) return;
    const reduced: boolean = typeof window !== 'undefined' && (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
    failoverSecRef.current.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
  }, [hash]);

  const configExts: SettingsExtensionSection[] = (p.extensions ?? []).filter(
    (s: SettingsExtensionSection) => !isProxyExtensionSection(s, hasProxy),
  );
  const proxyFooterSubject: string = configProxyFooterSubject(Boolean(hasProxy), p.extensions);
  const unifiedFailover: boolean = Boolean(p.backup?.unified || p.worker_failover?.mode === 'priority');
  const hasBackup: boolean = Boolean(!unifiedFailover && p.backup && p.backup.rows.length > 0);
  const hasBackupBanner: boolean = Boolean(p.backup?.status?.active);
  const hasFailoverSec: boolean = hasBackup || hasBackupBanner || Boolean(p.worker_failover);
  const backupTitle: string = p.backup?.title || '管家与负责人备用';

  return (
    <>
      <ModelOverridesNotice overrides={p.model_overrides} />
      <section className="st-sec" data-testid="settings-model-defaults">
        <div className="st-sec-head">
          <h3 className="st-h">默认模型</h3>
        </div>
        <div className="st-list st-card">
          <Item label={p.topic.title} hint={p.topic.note} desc="自己开或管家开的话题都用这套">
            <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} next={modelRowsOf(p.next?.topic)} />
          </Item>
          {p.more.map((r: SettingsRow) => (
            <LineView key={r.key} row={r} ops={ops} hint={p.more_note} desc="主模型派出去搜代码和查资料的子 Agent" />
          ))}
          <RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />
          {p.assist ? (
            <>
              <Item
                label={p.assist.title}
                hint={p.assist.note}
                desc={ASSIST_FOR}
                extra={
                  <>
                    {assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}
                    {assistFiltered ? <div className="st-item-d" data-testid="assist-filtered-hint">{assistFiltered}</div> : null}
                    {assistHealth.hasLines ? (
                      <button
                        type="button"
                        className={`assist-health-btn ui-hit ${assistHealth.tone}`}
                        aria-expanded={assistOpen}
                        data-testid="assist-health-toggle"
                        onClick={() => setAssistFold((prev: AssistFoldState) => toggleAssistFoldState(prev, assistHealth.abnormalKey))}
                      >
                        <i className="dot" aria-hidden="true" />
                        <span className="assist-health-lbl">{assistHealth.label}</span>
                        <ChevronDown className="assist-health-chev" aria-hidden="true" />
                      </button>
                    ) : (
                      <div className="st-item-d" data-testid="assist-health-empty">{assistHealth.label}</div>
                    )}
                  </>
                }
              >
                <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} filteredHint={assistFiltered} next={p.next?.assist} />
              </Item>
              <Collapsible open={assistOpen}>
                <CollapsiblePanel className="st-runs-panel" data-testid="assist-runs-panel">
                  <RecentRuns lines={assistLines} />
                </CollapsiblePanel>
              </Collapsible>
            </>
          ) : null}
        </div>
      </section>

      {hasFailoverSec ? (
        <section className="st-sec" id="worker-failover" ref={failoverSecRef} data-testid="settings-model-failover">
          <div className="st-sec-head">
            <h3 className="st-h">受限自动备用</h3>
            {p.worker_failover ? <WorkerFailoverInfoPopover note={p.worker_failover.note} backupTitle={backupTitle} /> : null}
          </div>
          <div className="st-list st-card">
            {hasBackup && p.backup ? (
              <Item
                label={backupTitle}
                hint={p.backup.note}
                desc="撞限流或额度用完时自动切用"
              >
                <ModelPicker
                  title={backupTitle}
                  rows={p.backup.rows}
                  layout={BACKUP_LAYOUT}
                  ops={ops}
                  eff={backupEff}
                  next={p.next?.backup}
                />
              </Item>
            ) : null}
            {hasBackupBanner && p.backup?.status ? (
              <BackupActiveBanner status={p.backup.status} ops={ops} now={now} />
            ) : null}
            {p.worker_failover ? (
              <WorkerFailoverCard
                wf={p.worker_failover}
                catalog={p.model_catalog ?? []}
                ops={ops}
                now={now}
              />
            ) : null}
          </div>
        </section>
      ) : null}

      {configExts.map((s: SettingsExtensionSection) => <ExtensionCard key={s.key} s={s} ops={ops} />)}
      {proxyFooterSubject ? (
        <p className="st-note">
          {proxyFooterSubject}在<Link className="st-inline-link" to={proxyTarget || '/settings/proxy'}>「代答」</Link>里改。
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
