/** 旧后端（未下发 config.autonomy_v2）时的「托管与等待」平滑回退视图，保证连接旧版 Bridge 时零白屏、照常可用。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ChevronDown, Clock } from 'lucide-react';
import type { AutonomyRecentItem } from '@shared/api.interface';
import { Badge, TopicTag } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { Input, Switch } from '@/components/ui/input';
import { Segmented, type SegmentedItem } from '@/components/ui/tabs';
import { AutoControlActions } from '../AutoControlActions';
import { Receipt, type Ops } from '../settingsOps';
import {
  AUTO_CAP_KIND,
  AUTO_CAP_PRESETS,
  BUSY_EXTEND_1H_OPTION,
  BUSY_SPAN_CHOICES,
  BUSY_WAIT_KIND,
  BUSY_WAIT_PRESETS,
  NIGHT_WAIT_PRESETS,
  WAIT_MINUTES_MAX,
  WAIT_MINUTES_MIN,
  WAIT_REMIND_DEFAULT_MINUTES,
  WAIT_REMIND_MAX,
  WAIT_REMIND_MIN,
  WAIT_REMIND_PRESETS,
  advancedParamsSummary,
  autonomySwitchPayload,
  busyProgressPercent,
  formatRelativeRecent,
  nightAutoTogglePayload,
  quietRecoveryChoice,
  recentSummary,
  validateWaitMinutes,
  waitRemindPayload,
  type AutonomyViewState,
} from '../autonomy';
import { InlineTimeSelect } from './AutonomyDialogs';

const CUSTOM_SENTINEL = '__custom__';

const recentStateTone = (state: AutonomyRecentItem['state']): 'brand' | 'ok' | 'warn' | 'err' | 'neutral' => {
  if (state === 'running') return 'brand';
  if (state === 'done') return 'ok';
  if (state === 'failed') return 'err';
  if (state === 'stopped' || state === 'overridden') return 'warn';
  return 'neutral';
};

export const AutonomyLegacyTab: React.FC<{
  state: AutonomyViewState;
  now: number;
  ops: Ops;
}> = ({ state, now, ops }) => {
  const spanHintRef = useRef<number>(0);
  useEffect(() => {
    if (state.mode !== 'busy') spanHintRef.current = 0;
    else if (state.busyLeftSec > spanHintRef.current) spanHintRef.current = state.busyLeftSec;
  }, [state.mode, state.busyLeftSec]);

  const [wantModeAct, setWantModeAct] = useState<string | null>(null);
  const autOp = ops.st.autonomy;
  const autSaving: boolean = autOp?.phase === 'saving';
  useEffect(() => {
    if (autOp?.phase !== 'saving') setWantModeAct(null);
  }, [state.mode, state.busyUntil, autOp?.phase]);

  const [auditOpen, setAuditOpen] = useState<boolean>(false);
  const [advOpen, setAdvOpen] = useState<boolean>(false);

  const [wantNightOn, setWantNightOn] = useState<boolean | null>(null);
  const [wantNightWait, setWantNightWait] = useState<number | null>(null);
  const nightOp = ops.st.night_auto_advance;
  const nightSaving: boolean = nightOp?.phase === 'saving';
  useEffect(() => {
    if (nightOp?.phase !== 'saving') {
      setWantNightOn(null);
      setWantNightWait(null);
    }
  }, [state.nightOn, state.nightMinutes, nightOp?.phase]);
  const shownNightOn: boolean = wantNightOn ?? state.nightOn;
  const shownNightWait: number = wantNightWait ?? state.nightMinutes;

  const busyWaitOp = ops.st.busy_wait;
  const busyWaitSaving: boolean = busyWaitOp?.phase === 'saving';
  const [wantBusyWait, setWantBusyWait] = useState<number | null>(null);
  const [busyCustomOpen, setBusyCustomOpen] = useState<boolean>(false);
  const [busyDraft, setBusyDraft] = useState<string>(() => String(state.busyWaitMinutes));
  const [busyErr, setBusyErr] = useState<string>('');
  useEffect(() => { if (busyWaitOp?.phase !== 'saving') setWantBusyWait(null); }, [state.busyWaitMinutes, busyWaitOp?.phase]);
  useEffect(() => { setBusyDraft(String(state.busyWaitMinutes)); }, [state.busyWaitMinutes]);
  const shownBusyWait: number = wantBusyWait ?? state.busyWaitMinutes;
  const busyWaitIsPreset: boolean = (BUSY_WAIT_PRESETS as readonly number[]).includes(shownBusyWait);
  const showBusyCustom: boolean = busyCustomOpen || !busyWaitIsPreset;

  const capOp = ops.st.auto_cap;
  const capSaving: boolean = capOp?.phase === 'saving';
  const [wantCap, setWantCap] = useState<number | null>(null);
  useEffect(() => { if (capOp?.phase !== 'saving') setWantCap(null); }, [state.maxPerTopic, capOp?.phase]);
  const shownCap: number = wantCap ?? state.maxPerTopic;

  const remindOp = ops.st.wait_remind;
  const remindSaving: boolean = remindOp?.phase === 'saving';
  const [wantRemindMin, setWantRemindMin] = useState<number | null>(null);
  const [remindCustomOpen, setRemindCustomOpen] = useState<boolean>(false);
  const [remindDraft, setRemindDraft] = useState<string>(() => String(state.waitRemindMinutes || WAIT_REMIND_DEFAULT_MINUTES));
  const [remindErr, setRemindErr] = useState<string>('');
  useEffect(() => { if (remindOp?.phase !== 'saving') setWantRemindMin(null); }, [state.waitRemindMinutes, remindOp?.phase]);
  useEffect(() => { if (state.waitRemindMinutes > 0) setRemindDraft(String(state.waitRemindMinutes)); }, [state.waitRemindMinutes]);
  const shownRemindMin: number = wantRemindMin ?? state.waitRemindMinutes;
  const shownRemindOn: boolean = shownRemindMin > 0;
  const remindIsPreset: boolean = (WAIT_REMIND_PRESETS as readonly number[]).includes(shownRemindMin);
  const showRemindCustom: boolean = shownRemindOn && (remindCustomOpen || !remindIsPreset);

  const editable: boolean = !state.modeRow || state.modeRow.editable;
  const nightEditable: boolean = !state.nightWaitRow || state.nightWaitRow.editable;
  const busyWaitEditable: boolean = !state.busyWaitRow || state.busyWaitRow.editable;
  const capEditable: boolean = !state.capRow || state.capRow.editable;
  const remindEditable: boolean = !state.waitRemindRow || state.waitRemindRow.editable;

  const startBusy = (opt: 'busy_2h' | 'busy_4h' | 'busy_today'): void => {
    if (!editable || autSaving || !state.supported) return;
    spanHintRef.current = opt === 'busy_2h' ? 2 * 3600 : opt === 'busy_4h' ? 4 * 3600 : 0;
    setWantModeAct(opt);
    void ops.run('autonomy', autonomySwitchPayload(opt, state));
  };

  const extendBusy = (): void => {
    if (!editable || autSaving || !state.supported || !state.extendSupported || state.busyExtendCapped) return;
    spanHintRef.current = Math.max(spanHintRef.current, state.busyLeftSec + 3600);
    setWantModeAct(BUSY_EXTEND_1H_OPTION);
    void ops.run('autonomy', autonomySwitchPayload(BUSY_EXTEND_1H_OPTION, state));
  };

  const stopBusy = (): void => {
    if (!editable || autSaving) return;
    setWantModeAct('stop');
    void ops.run('autonomy', autonomySwitchPayload(state.returnMode, state));
  };

  const nightWaitItems: SegmentedItem<string>[] = useMemo(() => {
    const base: SegmentedItem<string>[] = NIGHT_WAIT_PRESETS.map((m) => ({ value: String(m), label: `${m} 分` }));
    if (!(NIGHT_WAIT_PRESETS as readonly number[]).includes(shownNightWait) && shownNightWait > 0) {
      base.push({ value: String(shownNightWait), label: `${shownNightWait} 分` });
    }
    return base;
  }, [shownNightWait]);

  const busyWaitItems: SegmentedItem<string>[] = useMemo(
    () => [
      ...BUSY_WAIT_PRESETS.map((m) => ({ value: String(m), label: `${m} 分` })),
      { value: CUSTOM_SENTINEL, label: !busyWaitIsPreset ? `${shownBusyWait} 分` : '自定义' },
    ],
    [busyWaitIsPreset, shownBusyWait],
  );

  const capItems: SegmentedItem<string>[] = useMemo(
    () => AUTO_CAP_PRESETS.map((c) => ({ value: String(c), label: `${c} 次` })),
    [],
  );

  const remindWaitItems: SegmentedItem<string>[] = useMemo(
    () => [
      ...WAIT_REMIND_PRESETS.map((m) => ({ value: String(m), label: `${m} 分` })),
      { value: CUSTOM_SENTINEL, label: shownRemindOn && !remindIsPreset ? `${shownRemindMin} 分` : '自定义' },
    ],
    [shownRemindOn, remindIsPreset, shownRemindMin],
  );

  const recSum = useMemo(() => recentSummary(state.recent, state.recentTotal, now, state.recentSupported), [state.recent, state.recentTotal, now, state.recentSupported]);
  const advSum: string = useMemo(
    () => advancedParamsSummary({
      busyWaitRow: state.busyWaitRow,
      busyWaitMinutes: shownBusyWait,
      capRow: state.capRow,
      maxPerTopic: shownCap,
      digestRow: state.digestRow,
      waitRemindRow: state.waitRemindRow,
      waitRemindMinutes: shownRemindMin,
    }),
    [state.busyWaitRow, shownBusyWait, state.capRow, shownCap, state.digestRow, state.waitRemindRow, shownRemindMin],
  );
  const quietFix = useMemo(() => quietRecoveryChoice(state.digestRow?.current), [state.digestRow?.current]);
  const quietFixBusy: boolean = ops.st.quiet_hours?.phase === 'saving';
  const progressPct: number = state.mode === 'busy' ? busyProgressPercent(state.busyLeftSec, spanHintRef.current) : 0;
  const isBusy: boolean = state.mode === 'busy';
  const focusDotClass: string = isBusy ? 'is-busy' : state.mode === 'night' ? 'is-night' : '';
  const focusTitle: string = isBusy
    ? '忙碌托管中'
    : state.mode === 'night'
      ? (state.quietHoursOff ? '夜间托管已暂停' : '夜间托管待命中')
      : '当前严格手动';
  const focusTagTone: 'warn' | 'brand' | 'neutral' = isBusy ? 'warn' : state.mode === 'night' ? (state.quietHoursOff ? 'warn' : 'brand') : 'neutral';
  const focusTagText: string = isBusy ? `超 ${shownBusyWait} 分自动推进` : state.mode === 'night' ? (state.quietHoursOff ? '未开免打扰' : state.quietWindow) : '全部等你确认';
  const focusSub: string = isBusy
    ? '仅放行低风险常规单选题；五类高危与点名问你的题仍会拦下等你。'
    : state.mode === 'night'
      ? (state.quietHoursOff
        ? '白天全部等你确认；请在下方恢复夜间免打扰时段，夜间托管才会生效。'
        : `白天全部等你确认，夜间免打扰（${state.quietWindow}）内超时 ${shownNightWait} 分钟按推荐继续。`)
      : '所有问题卡一律等你本人处理；白天临时开会或外出可随时一键开启忙碌托管。';
  const nightDesc: string = shownNightOn
    ? (state.quietHoursOff ? '已开启，但免打扰关闭暂不触发' : `已开启 · ${state.quietWindow} 内超过 ${shownNightWait} 分钟自动推进`)
    : '关闭 · 夜间问题卡留到次日等你处理';
  const hasAdvancedRows: boolean = Boolean(state.busyWaitRow || state.capRow || state.digestRow || state.waitRemindRow);

  return (
    <div className="aut-page aut-legacy-page" data-testid="settings-autonomy-page" data-autonomy-version="v1">
      <section className={`aut-focus${isBusy ? ' is-busy' : ''}`} aria-label="临时忙碌托管" data-testid="autonomy-focus-card" data-mode={state.mode}>
        <div className="aut-focus-top">
          <div className="aut-focus-info">
            <div className="aut-focus-status">
              <i className={`aut-status-dot ${focusDotClass}`} aria-hidden="true" />
              <span className="aut-focus-lbl" data-testid="autonomy-focus-label">{focusTitle}</span>
              <Badge tone={focusTagTone} className="aut-state-tag">{focusTagText}</Badge>
            </div>
            <p className="aut-focus-sub">{focusSub}</p>
          </div>
        </div>

        {isBusy ? (
          <div className="aut-busy-live" data-testid="autonomy-busy-live">
            <div className="aut-busy-clock-row">
              <div className="aut-clock-main">
                <span className="aut-clock-num" data-testid="autonomy-busy-clock">{state.busyClockHms}</span>
                <span className="aut-clock-meta" data-testid="autonomy-busy-meta">
                  {state.busyUntilClock ? `到 ${state.busyUntilClock} 自动回到${state.returnModeLabel}` : `到点自动回到${state.returnModeLabel}`}
                  {` · 单话题上限 ${shownCap} 次`}
                  {state.busyExtendCapped ? ' · 已达 12 小时上限' : ''}
                </span>
              </div>
              {editable ? (
                <div className="aut-busy-actions">
                  {state.extendSupported ? (
                    <Button
                      type="button"
                      variant="secondary"
                      size="md"
                      className="aut-btn-ext"
                      data-testid="autonomy-busy-extend"
                      data-capped={state.busyExtendCapped ? 'true' : undefined}
                      disabled={autSaving || state.busyExtendCapped}
                      title={state.busyExtendCapped ? '忙碌托管最多开到现在起 12 小时，已达上限' : '把结束时间往后延 1 小时（最多到此刻起 12 小时）'}
                      onClick={extendBusy}
                    >
                      {autSaving && wantModeAct === BUSY_EXTEND_1H_OPTION ? '延长中…' : '+1 小时'}
                    </Button>
                  ) : null}
                  <Button type="button" variant="secondary" size="md" className="aut-btn-stop" data-testid="autonomy-busy-stop" disabled={autSaving} onClick={stopBusy}>
                    {autSaving && wantModeAct === 'stop' ? '结束中…' : '立即结束'}
                  </Button>
                </div>
              ) : (
                <span className="aut-ro-note">当前只读，暂不可在网页修改</span>
              )}
            </div>
            <div className="aut-busy-track" aria-hidden="true">
              <div className="aut-busy-fill" style={{ width: `${progressPct}%` }} />
            </div>
          </div>
        ) : state.supported ? (
          <div className="aut-quick-row" data-testid="autonomy-quick-row">
            <span className="aut-quick-lbl">临时离开一键开启</span>
            {editable ? (
              <div className="aut-quick-btns" role="group" aria-label="临时忙碌托管快捷开启">
                {BUSY_SPAN_CHOICES.map((c, idx) => (
                  <Button
                    key={c.option}
                    type="button"
                    variant={idx === 0 ? 'solid' : 'secondary'}
                    size="md"
                    className={`aut-qbtn${idx === 0 ? ' is-primary' : ''}`}
                    data-testid={`autonomy-start-${c.option}`}
                    disabled={autSaving}
                    title={c.desc}
                    onClick={() => startBusy(c.option)}
                  >
                    {idx === 0 ? <Clock aria-hidden="true" /> : null}
                    <span>{autSaving && wantModeAct === c.option ? '开启中…' : c.sceneLabel}</span>
                  </Button>
                ))}
              </div>
            ) : (
              <span className="aut-ro-note">当前只读，暂不可在网页修改</span>
            )}
          </div>
        ) : (
          <div className="aut-quick-row">
            <span className="aut-ro-note">当前服务版本暂不支持新版托管控制，升级后即可使用独立时段、三档程度与临时窗。</span>
          </div>
        )}
        <Receipt s={autOp} />
      </section>

      <div className={`aut-audit${auditOpen ? ' is-open' : ''}`} data-testid="autonomy-audit-bar">
        <button type="button" className="aut-audit-head" aria-expanded={auditOpen} data-testid="autonomy-audit-toggle" onClick={() => setAuditOpen((v) => !v)}>
          <i className={`aut-audit-dot${recSum.empty ? ' is-empty' : ''}`} aria-hidden="true" />
          <span className="aut-audit-title">{recSum.title}</span>
          {recSum.sub ? <span className="aut-audit-sub">{recSum.sub}</span> : null}
          <ChevronDown className="aut-audit-chev" aria-hidden="true" />
        </button>
        <Collapsible open={auditOpen}>
          <CollapsiblePanel>
            <div className="aut-audit-body" data-testid="autonomy-audit-body">
              {!state.recentSupported ? (
                <div className="aut-audit-empty">当前服务版本暂未推送近期自动推进记录，仍可在早晚汇总和对应话题页里核对。</div>
              ) : state.recent.length === 0 ? (
                <div className="aut-audit-empty" data-testid="autonomy-audit-empty">近 7 天没有自动推进过问题卡。</div>
              ) : (
                <div className="aut-audit-list">
                  {state.recent.map((item) => (
                    <div key={item.token} className="aut-audit-item" data-testid="autonomy-audit-item">
                      <div className="aut-audit-left">
                        <div className="aut-audit-row1">
                          {typeof item.topic_number === 'number' ? <TopicTag number={item.topic_number} /> : null}
                          <Link to={`/topics/${encodeURIComponent(item.topic_key)}`} className="aut-audit-topic" title={item.title}>{item.title || '未命名话题'}</Link>
                          <Badge tone={item.mode === 'night' ? 'brand' : 'warn'} className="aut-mode-tag">{item.label || (item.mode === 'night' ? '夜间' : '忙碌')}</Badge>
                          {item.state_label ? <Badge tone={recentStateTone(item.state)} className="aut-st-tag">{item.state_label}</Badge> : null}
                          <span className="aut-audit-when">{formatRelativeRecent(item.at, now)}</span>
                        </div>
                        {item.pick ? <div className="aut-audit-pick"><b>自动选了：</b><span>{item.pick}</span></div> : null}
                      </div>
                      <AutoControlActions token={item.token} topicKey={item.topic_key} control={item} compact />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </CollapsiblePanel>
        </Collapsible>
      </div>

      <section className="st-sec aut-sec" data-testid="autonomy-night-section">
        <div className="st-sec-head"><h3 className="st-h">夜间托管与免打扰</h3></div>
        <div className="aut-paper-list">
          <div className="aut-row has-sw">
            <div className="aut-row-l">
              <div className="aut-row-t">夜间自动推进</div>
              <div className="aut-row-d" data-testid="autonomy-night-desc">{nightDesc}</div>
              <Receipt s={nightOp} />
            </div>
            <div className="aut-row-c">
              <Switch
                checked={shownNightOn}
                disabled={!nightEditable || nightSaving}
                aria-label="夜间自动推进"
                data-testid="autonomy-night-switch"
                onCheckedChange={(next: boolean) => {
                  setWantNightOn(next);
                  void ops.run('night_auto_advance', nightAutoTogglePayload(next, shownNightWait || 10));
                }}
              />
            </div>
          </div>

          <Collapsible open={shownNightOn}>
            <CollapsiblePanel>
              <div className="aut-sub-fold">
                {state.quietHoursOff ? (
                  <div className="aut-quiet-warn" role="status" data-testid="autonomy-quiet-warn">
                    <div className="aut-quiet-warn-t">
                      <AlertTriangle aria-hidden="true" />
                      <span>夜间免打扰已关闭，夜间托管暂不会生效。</span>
                    </div>
                    {state.quietRow?.editable ? (
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        className="aut-quiet-fix"
                        disabled={quietFixBusy}
                        onClick={() => {
                          if (!state.quietRow) return;
                          void ops.run(state.quietRow.key, { what: 'row', kind: state.quietRow.kind, option: quietFix.option });
                        }}
                      >
                        {quietFixBusy ? '恢复中…' : quietFix.buttonLabel}
                      </Button>
                    ) : null}
                  </div>
                ) : null}
                {state.nightWaitRow ? (
                  <div className="aut-row">
                    <div className="aut-row-l">
                      <div className="aut-row-t">夜间无人回复等待</div>
                      <div className="aut-row-d">发出问题卡后等满该时长再按推荐项继续</div>
                    </div>
                    <div className="aut-row-c">
                      {nightEditable ? (
                        <Segmented
                          size="sm"
                          label="夜间无人回复等待"
                          value={String(shownNightWait)}
                          items={nightWaitItems}
                          className="aut-seg"
                          onValueChange={(val: string) => {
                            const mins = Number.parseInt(val, 10);
                            if (!Number.isFinite(mins) || mins === state.nightMinutes) return;
                            setWantNightWait(mins);
                            void ops.run('night_auto_advance', nightAutoTogglePayload(true, mins));
                          }}
                        />
                      ) : <span className="st-one">{shownNightWait} 分钟</span>}
                    </div>
                  </div>
                ) : null}
              </div>
            </CollapsiblePanel>
          </Collapsible>

          {state.quietRow ? (
            <div className="aut-row" data-testid="autonomy-quiet-row">
              <div className="aut-row-l">
                <div className="aut-row-t">夜间免打扰</div>
                <div className="aut-row-d">时段内不发普通提醒和超时提醒；旧版服务下夜间托管共用此时段</div>
              </div>
              <div className="aut-row-c">
                <InlineTimeSelect row={state.quietRow} ops={ops} ariaLabel="夜间免打扰" testId="autonomy-quiet-select" />
              </div>
            </div>
          ) : null}
        </div>
      </section>

      {hasAdvancedRows ? (
        <section className={`aut-adv${advOpen ? ' is-open' : ''}`} data-testid="autonomy-advanced-section">
          <button type="button" className="aut-adv-toggle" aria-expanded={advOpen} data-testid="autonomy-advanced-toggle" onClick={() => setAdvOpen((v) => !v)}>
            <div className="aut-adv-meta">
              <span className="aut-adv-title">等待与提醒参数</span>
              <span className="aut-adv-summary">{advSum}</span>
            </div>
            <ChevronDown className="aut-adv-chev" aria-hidden="true" />
          </button>
          <Collapsible open={advOpen}>
            <CollapsiblePanel>
              <div className="aut-adv-panel">
                <div className="aut-paper-list">
                  {state.busyWaitRow ? (
                    <div className="aut-row">
                      <div className="aut-row-l">
                        <div className="aut-row-t">忙碌托管等待</div>
                        <div className="aut-row-d">忙碌期间问题卡无人回复满该时长后按推荐项继续</div>
                        {showBusyCustom && busyWaitEditable ? (
                          <div className="aut-custom-min">
                            <Input type="text" inputMode="numeric" value={busyDraft} maxLength={3} disabled={busyWaitSaving} className="aut-min-inp w-[72px] shrink-0" aria-label="自定义忙碌托管等待分钟数" onChange={(e) => { setBusyDraft(e.target.value); if (busyErr) setBusyErr(''); }} />
                            <span className="aut-min-unit">分钟（1–120 整数）</span>
                            <Button type="button" variant="secondary" size="sm" disabled={busyWaitSaving} onClick={() => {
                              const res = validateWaitMinutes(busyDraft, WAIT_MINUTES_MIN, WAIT_MINUTES_MAX);
                              if (res.error || res.value === null) { setBusyErr(res.error); return; }
                              setBusyErr('');
                              setWantBusyWait(res.value);
                              void ops.run('busy_wait', { what: 'row', kind: BUSY_WAIT_KIND, option: String(res.value) });
                            }}>应用</Button>
                          </div>
                        ) : null}
                        {busyErr ? <div className="aut-field-err" role="alert">{busyErr}</div> : null}
                        <Receipt s={busyWaitOp} />
                      </div>
                      <div className="aut-row-c">
                        {busyWaitEditable ? (
                          <Segmented size="sm" label="忙碌托管等待时长" value={showBusyCustom ? CUSTOM_SENTINEL : String(shownBusyWait)} items={busyWaitItems} className="aut-seg" onValueChange={(val) => {
                            if (!busyWaitEditable || busyWaitSaving) return;
                            if (val === CUSTOM_SENTINEL) { setBusyCustomOpen(true); setBusyDraft(String(shownBusyWait)); return; }
                            const mins = Number.parseInt(val, 10);
                            if (!Number.isFinite(mins) || mins === shownBusyWait) return;
                            setBusyCustomOpen(false);
                            setWantBusyWait(mins);
                            void ops.run('busy_wait', { what: 'row', kind: BUSY_WAIT_KIND, option: String(mins) });
                          }} />
                        ) : <span className="st-one">{shownBusyWait} 分钟</span>}
                      </div>
                    </div>
                  ) : null}
                  {state.capRow ? (
                    <div className="aut-row">
                      <div className="aut-row-l">
                        <div className="aut-row-t">单话题上限</div>
                        <div className="aut-row-d">同一话题每段最多自动推进该次数</div>
                        <Receipt s={capOp} />
                      </div>
                      <div className="aut-row-c">
                        {capEditable ? (
                          <Segmented size="sm" label="单话题上限" value={String(shownCap)} items={capItems} className="aut-seg" onValueChange={(val) => {
                            if (!capEditable || capSaving) return;
                            const cap = Number.parseInt(val, 10);
                            if (!Number.isFinite(cap) || cap === shownCap) return;
                            setWantCap(cap);
                            void ops.run('auto_cap', { what: 'row', kind: AUTO_CAP_KIND, option: String(cap) });
                          }} />
                        ) : <span className="st-one">最多 {shownCap} 次</span>}
                      </div>
                    </div>
                  ) : null}
                  {state.digestRow ? (
                    <div className="aut-row">
                      <div className="aut-row-l">
                        <div className="aut-row-t">早晚汇总</div>
                        <div className="aut-row-d">每天按点汇总待处理问题与近期自动推进账单</div>
                      </div>
                      <div className="aut-row-c">
                        <InlineTimeSelect row={state.digestRow} ops={ops} ariaLabel="早晚汇总" testId="autonomy-digest-select" />
                      </div>
                    </div>
                  ) : null}
                  {state.waitRemindRow ? (
                    <div className="aut-remind-block">
                      <div className="aut-row has-sw">
                        <div className="aut-row-l">
                          <div className="aut-row-t">超时提醒</div>
                          <div className="aut-row-d">等你本人回的问题卡长时间没回时，在飞书提醒一次</div>
                          <Receipt s={remindOp} />
                        </div>
                        <div className="aut-row-c">
                          <Switch checked={shownRemindOn} disabled={!remindEditable || remindSaving} aria-label="超时提醒" onCheckedChange={(next) => {
                            const target = next ? (state.waitRemindMinutes > 0 ? state.waitRemindMinutes : WAIT_REMIND_DEFAULT_MINUTES) : 0;
                            setWantRemindMin(target);
                            void ops.run('wait_remind', waitRemindPayload(next ? String(target) : 'off'));
                          }} />
                        </div>
                      </div>
                      <Collapsible open={shownRemindOn}>
                        <CollapsiblePanel>
                          <div className="aut-sub-fold">
                            <div className="aut-row">
                              <div className="aut-row-l">
                                <div className="aut-row-t">等待时长</div>
                                {showRemindCustom && remindEditable ? (
                                  <div className="aut-custom-min">
                                    <Input type="text" inputMode="numeric" value={remindDraft} maxLength={3} disabled={remindSaving} className="aut-min-inp w-[72px] shrink-0" aria-label="自定义超时提醒分钟数" onChange={(e) => { setRemindDraft(e.target.value); if (remindErr) setRemindErr(''); }} />
                                    <span className="aut-min-unit">分钟（15–480 整数）</span>
                                    <Button type="button" variant="secondary" size="sm" disabled={remindSaving} onClick={() => {
                                      const res = validateWaitMinutes(remindDraft, WAIT_REMIND_MIN, WAIT_REMIND_MAX);
                                      if (res.error || res.value === null) { setRemindErr(res.error); return; }
                                      setRemindErr('');
                                      setWantRemindMin(res.value);
                                      void ops.run('wait_remind', waitRemindPayload(String(res.value)));
                                    }}>应用</Button>
                                  </div>
                                ) : null}
                                {remindErr ? <div className="aut-field-err" role="alert">{remindErr}</div> : null}
                              </div>
                              <div className="aut-row-c">
                                {remindEditable ? (
                                  <Segmented size="sm" label="超时提醒等待时长" value={showRemindCustom ? CUSTOM_SENTINEL : String(shownRemindMin)} items={remindWaitItems} className="aut-seg" onValueChange={(val) => {
                                    if (!remindEditable || remindSaving) return;
                                    if (val === CUSTOM_SENTINEL) { setRemindCustomOpen(true); setRemindDraft(String(shownRemindMin || WAIT_REMIND_DEFAULT_MINUTES)); return; }
                                    const mins = Number.parseInt(val, 10);
                                    if (!Number.isFinite(mins) || mins === shownRemindMin) return;
                                    setRemindCustomOpen(false);
                                    setWantRemindMin(mins);
                                    void ops.run('wait_remind', waitRemindPayload(String(mins)));
                                  }} />
                                ) : <span className="st-one">{shownRemindMin} 分钟</span>}
                              </div>
                            </div>
                          </div>
                        </CollapsiblePanel>
                      </Collapsible>
                    </div>
                  ) : null}
                </div>
              </div>
            </CollapsiblePanel>
          </Collapsible>
        </section>
      ) : null}
    </div>
  );
};
