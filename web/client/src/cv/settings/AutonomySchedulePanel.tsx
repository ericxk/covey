/** 托管 v2「生效时段与独立免打扰」面板：
 *  24 小时三轨实景时间轴（周期托管 / 当前临时窗 / 夜间免打扰）、重叠保守提示、周期时段增删改（最多 8 条）、
 *  独立常驻的夜间免打扰与旧待答卡补标策略，以及默认折叠的早晚汇总与超时提醒。 */
import React, { useMemo, useState } from 'react';
import { AlertTriangle, ChevronDown, Pencil, Plus, Trash2 } from 'lucide-react';
import type { AutonomySchedule } from '@shared/api.interface';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { Input, Switch } from '@/components/ui/input';
import { Segmented, type SegmentedItem } from '@/components/ui/tabs';
import { Confirm, Receipt, type Ops } from '../settingsOps';
import {
  LEVEL_LABEL,
  WAIT_REMIND_DEFAULT_MINUTES,
  WAIT_REMIND_MAX,
  WAIT_REMIND_MIN,
  WAIT_REMIND_PRESETS,
  autonomyScheduleRemovePayload,
  autonomyScheduleSavePayload,
  autonomyScopePayload,
  buildAutonomyTimeline,
  describeAutonomyOverlaps,
  effectiveScheduleLevel,
  formatScheduleDays,
  parseClockMinutes,
  remindersFoldSummary,
  validateWaitMinutes,
  waitRemindPayload,
  type AutonomyV2State,
  type AutonomyViewState,
} from '../autonomy';
import { InlineTimeSelect, ScheduleEditorDialog } from './AutonomyDialogs';

const CUSTOM_SENTINEL = '__custom__';

export const AutonomySchedulePanel: React.FC<{
  state: AutonomyViewState;
  v2: AutonomyV2State;
  now: number;
  editable: boolean;
  ops: Ops;
}> = ({ state, v2, now, editable, ops }) => {
  const schedOp = ops.st.autonomy_schedule;
  const schedSaving: boolean = schedOp?.phase === 'saving';
  const scopeOp = ops.st.autonomy_retro;
  const scopeSaving: boolean = scopeOp?.phase === 'saving';

  const [dialogOpen, setDialogOpen] = useState<boolean>(false);
  const [editingSched, setEditingSched] = useState<AutonomySchedule | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string>('');

  // 低频通知提醒（早晚汇总 + 超时提醒）默认折叠
  const [remOpen, setRemOpen] = useState<boolean>(false);
  const remindOp = ops.st.wait_remind;
  const remindSaving: boolean = remindOp?.phase === 'saving';
  const [remindCustomOpen, setRemindCustomOpen] = useState<boolean>(false);
  const [remindDraft, setRemindDraft] = useState<string>(() => String(state.waitRemindMinutes || WAIT_REMIND_DEFAULT_MINUTES));
  const [remindErr, setRemindErr] = useState<string>('');
  const remindEditable: boolean = !state.waitRemindRow || state.waitRemindRow.editable;
  const shownRemindOn: boolean = state.waitRemindMinutes > 0;
  const remindIsPreset: boolean = (WAIT_REMIND_PRESETS as readonly number[]).includes(state.waitRemindMinutes);
  const showRemindCustom: boolean = shownRemindOn && (remindCustomOpen || !remindIsPreset);

  const timeline = useMemo(
    () => buildAutonomyTimeline(v2, state.quietSpan, now),
    [v2, state.quietSpan, now],
  );
  const overlapItems = useMemo(
    () => describeAutonomyOverlaps(v2.schedules, v2.overlaps, v2.defaultLevel),
    [v2.schedules, v2.overlaps, v2.defaultLevel],
  );
  const existingIds: string[] = useMemo(() => v2.schedules.map((s) => s.id), [v2.schedules]);
  const full: boolean = v2.schedules.length >= v2.schedulesMax;

  const openAdd = (): void => {
    if (!editable || full) return;
    setEditingSched(null);
    setDialogOpen(true);
  };

  const openEdit = (sched: AutonomySchedule): void => {
    if (!editable) return;
    setEditingSched(sched);
    setDialogOpen(true);
  };

  const toggleSchedule = (sched: AutonomySchedule, next: boolean): void => {
    if (!editable || schedSaving) return;
    void ops.run('autonomy_schedule', autonomyScheduleSavePayload({ ...sched, enabled: next }));
  };

  const saveSchedule = (schedule: AutonomySchedule): void => {
    setDialogOpen(false);
    setEditingSched(null);
    void ops.run('autonomy_schedule', autonomyScheduleSavePayload(schedule));
  };

  const removeSchedule = (id: string): void => {
    setConfirmDeleteId('');
    void ops.run('autonomy_schedule', autonomyScheduleRemovePayload(id));
  };

  const retroItems: SegmentedItem<string>[] = useMemo(
    () => [
      { value: 'recalc', label: '从此刻重算等待' },
      { value: 'new_only', label: '仅对新卡生效' },
    ],
    [],
  );

  const remindWaitItems: SegmentedItem<string>[] = useMemo(
    () => [
      ...WAIT_REMIND_PRESETS.map((m) => ({ value: String(m), label: `${m} 分` })),
      { value: CUSTOM_SENTINEL, label: shownRemindOn && !remindIsPreset ? `${state.waitRemindMinutes} 分` : '自定义' },
    ],
    [shownRemindOn, remindIsPreset, state.waitRemindMinutes],
  );

  const remSummary: string = useMemo(
    () => remindersFoldSummary(state.digestRow, state.waitRemindRow, state.waitRemindMinutes),
    [state.digestRow, state.waitRemindRow, state.waitRemindMinutes],
  );

  const onToggleRemind = (next: boolean): void => {
    if (!remindEditable || remindSaving || !state.waitRemindRow) return;
    const target: number = next ? (state.waitRemindMinutes > 0 ? state.waitRemindMinutes : WAIT_REMIND_DEFAULT_MINUTES) : 0;
    if (!next) {
      setRemindCustomOpen(false);
      setRemindErr('');
    }
    void ops.run('wait_remind', waitRemindPayload(next ? String(target) : 'off'));
  };

  const onPickRemindWait = (val: string): void => {
    if (!remindEditable || remindSaving || !state.waitRemindRow) return;
    if (val === CUSTOM_SENTINEL) {
      setRemindCustomOpen(true);
      setRemindDraft(String(state.waitRemindMinutes || WAIT_REMIND_DEFAULT_MINUTES));
      setRemindErr('');
      return;
    }
    const mins: number = Number.parseInt(val, 10);
    if (!Number.isFinite(mins)) return;
    setRemindCustomOpen(false);
    setRemindErr('');
    if (mins === state.waitRemindMinutes) return;
    void ops.run('wait_remind', waitRemindPayload(String(mins)));
  };

  const applyRemindCustom = (): void => {
    if (!remindEditable || remindSaving || !state.waitRemindRow) return;
    const res = validateWaitMinutes(remindDraft, WAIT_REMIND_MIN, WAIT_REMIND_MAX);
    if (res.error || res.value === null) {
      setRemindErr(res.error);
      return;
    }
    setRemindErr('');
    if ((WAIT_REMIND_PRESETS as readonly number[]).includes(res.value)) setRemindCustomOpen(false);
    if (res.value === state.waitRemindMinutes) return;
    void ops.run('wait_remind', waitRemindPayload(String(res.value)));
  };

  const hasRemindersFold: boolean = Boolean(state.digestRow || state.waitRemindRow);

  return (
    <section className="aut-panel" aria-labelledby="aut-sec-sched" data-testid="autonomy-schedule-panel">
      <div className="aut-panel-head">
        <div>
          <h3 className="aut-panel-title" id="aut-sec-sched">生效时段</h3>
          <p className="aut-panel-desc">
            与“夜间免打扰”彻底拆开；临时窗优先于周期时段，多条周期重叠按更保守规则生效
          </p>
        </div>
        {editable ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="aut-add-sched-btn"
            data-testid="autonomy-add-schedule"
            disabled={schedSaving || full}
            title={full ? `周期时段最多保留 ${v2.schedulesMax} 条，请先删掉一条再新增` : '新增一条周期托管时段'}
            onClick={openAdd}
          >
            <Plus aria-hidden="true" />
            <span>{full ? `已满 ${v2.schedulesMax} 条` : '添加时段'}</span>
          </Button>
        ) : null}
      </div>

      {/* 24 小时三轨实景时间轴：周期托管 / 当前临时窗 / 夜间免打扰 */}
      <div className="aut-tl-wrap" data-testid="autonomy-timeline">
        <div className="aut-tl-head">
          <span className="aut-tl-title">
            今日 24 小时视图（{timeline.weekdayLabel} · 现在 {timeline.nowClock}）
          </span>
          <div className="aut-tl-legend">
            <span className="aut-lg-item"><i className="aut-lg-sw is-auto" aria-hidden="true" />周期托管</span>
            <span className="aut-lg-item"><i className="aut-lg-sw is-temp" aria-hidden="true" />当前临时窗</span>
            <span className="aut-lg-item"><i className="aut-lg-sw is-quiet" aria-hidden="true" />夜间免打扰（仅管通知）</span>
          </div>
        </div>

        <div className={`aut-tl-row${timeline.suppressed ? ' is-dim' : ''}`} data-testid="autonomy-tl-periodic">
          <span className="aut-tl-name">周期托管</span>
          <div className="aut-tl-bar">
            {timeline.periodic.map((seg) => (
              <div
                key={seg.key}
                className="aut-tl-seg is-auto"
                style={{ left: `${seg.leftPct}%`, width: `${seg.widthPct}%` }}
                title={`${seg.label}（${seg.range} · ${seg.detail}）`}
              />
            ))}
            <div className="aut-tl-now" style={{ left: `${timeline.nowPct}%` }} title={`当前时刻 ${timeline.nowClock}`} />
            {timeline.periodic.length === 0 ? (
              <span className="aut-tl-empty">今日无周期时段</span>
            ) : timeline.suppressedReason ? (
              <span className="aut-tl-empty">{timeline.suppressedReason}</span>
            ) : null}
          </div>
        </div>

        <div className={`aut-tl-row${timeline.suppressed ? ' is-dim' : ''}`} data-testid="autonomy-tl-temp">
          <span className="aut-tl-name">当前临时窗</span>
          <div className="aut-tl-bar">
            {timeline.temp.map((seg) => (
              <div
                key={seg.key}
                className="aut-tl-seg is-temp"
                style={{ left: `${seg.leftPct}%`, width: `${seg.widthPct}%` }}
                title={`${seg.label}（${seg.range} · ${seg.detail}）`}
              />
            ))}
            <div className="aut-tl-now" style={{ left: `${timeline.nowPct}%` }} title={`当前时刻 ${timeline.nowClock}`} />
            {timeline.temp.length === 0 ? <span className="aut-tl-empty">未开启</span> : null}
          </div>
        </div>

        <div className="aut-tl-row" data-testid="autonomy-tl-quiet">
          <span className="aut-tl-name">夜间免打扰</span>
          <div className="aut-tl-bar">
            {timeline.quiet.map((seg) => (
              <div
                key={seg.key}
                className="aut-tl-seg is-quiet"
                style={{ left: `${seg.leftPct}%`, width: `${seg.widthPct}%` }}
                title={`${seg.label}（${seg.range} · ${seg.detail}）`}
              />
            ))}
            <div className="aut-tl-now" style={{ left: `${timeline.nowPct}%` }} title={`当前时刻 ${timeline.nowClock}`} />
            {timeline.quiet.length === 0 ? <span className="aut-tl-empty">已关闭，不影响托管</span> : null}
          </div>
        </div>

        <div className="aut-tl-ticks">
          <span aria-hidden="true" />
          <div className="aut-tl-tick-nums">
            <span>00:00</span>
            <span>06:00</span>
            <span>12:00</span>
            <span>18:00</span>
            <span>24:00</span>
          </div>
        </div>
      </div>

      {/* 重叠保守规则提示条（直接读后端 overlaps） */}
      {overlapItems.length > 0 ? (
        <div className="aut-overlap-note" role="status" data-testid="autonomy-overlap-banner">
          <AlertTriangle aria-hidden="true" />
          <div className="aut-overlap-body">
            {overlapItems.map((ov) => (
              <div key={ov.key}>
                检测到周期时段重叠：「{ov.labelA}（{ov.rangeA}）」与「{ov.labelB}（{ov.rangeB}）」，重叠区间按更保守规则生效（取{ov.saferLevelLabel}档、更长等待与更低上限）。
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {/* 周期时段列表 */}
      <div className="aut-sched-head-sub">
        <span>周期托管时段（{v2.schedules.length} / {v2.schedulesMax} 条）</span>
        <span>开启即按设定周期独立生效</span>
      </div>

      {v2.schedules.length === 0 ? (
        <div className="aut-empty-note" data-testid="autonomy-schedules-empty">
          还没有周期托管时段。点右上角「添加时段」新建，或直接在顶部按需开启临时窗。
        </div>
      ) : (
        <div className="aut-list-rows" data-testid="autonomy-schedule-list">
          {v2.schedules.map((sched) => {
            const sMin = parseClockMinutes(sched.start, false);
            const eMin = parseClockMinutes(sched.end, true);
            const overnight: boolean = sMin !== null && eMin !== null && sMin > eMin;
            const effLevel = effectiveScheduleLevel(sched, v2.defaultLevel);
            const overlapped: boolean = v2.overlapIdSet.has(sched.id);
            const levelText: string = sched.level
              ? (effLevel !== sched.level ? `按默认取${LEVEL_LABEL[effLevel]}` : `仅${LEVEL_LABEL[sched.level]}`)
              : `跟随默认（${LEVEL_LABEL[v2.defaultLevel]}）`;
            const waitText: string = sched.wait_minutes !== null ? `等 ${sched.wait_minutes} 分钟` : `等 ${v2.levels[effLevel].wait_minutes} 分钟`;

            return (
              <div key={sched.id} className="aut-sched-wrap" data-testid={`autonomy-schedule-item-${sched.id}`}>
                <div className="aut-row has-sched">
                  <div className="aut-sched-l">
                    <Switch
                      checked={sched.enabled}
                      disabled={!editable || schedSaving}
                      aria-label={`开关周期时段 ${sched.label}`}
                      data-testid={`autonomy-sched-toggle-${sched.id}`}
                      onCheckedChange={(next: boolean) => toggleSchedule(sched, next)}
                    />
                    <div className="aut-sched-info">
                      <div className="aut-sched-tline">
                        <span className="aut-row-t">{sched.label}</span>
                        <Badge tone={sched.enabled ? 'brand' : 'neutral'} className="aut-sched-tag">
                          {sched.start}–{sched.end}
                        </Badge>
                        {overnight ? <span className="aut-sched-tag aut-mini-chip">跨次日</span> : null}
                        {overlapped ? <Badge tone="warn" className="aut-sched-tag">有重叠</Badge> : null}
                      </div>
                      <div className="aut-row-d">
                        {formatScheduleDays(sched.days)} · {levelText} · {waitText}
                      </div>
                    </div>
                  </div>
                  {editable ? (
                    <div className="aut-sched-acts">
                      <Button
                        type="button"
                        variant="quiet"
                        size="sm"
                        className="aut-sched-act-btn"
                        data-testid={`autonomy-sched-edit-${sched.id}`}
                        disabled={schedSaving}
                        onClick={() => openEdit(sched)}
                      >
                        <Pencil aria-hidden="true" />
                        <span>编辑</span>
                      </Button>
                      <Button
                        type="button"
                        variant="quiet"
                        size="sm"
                        className="aut-sched-act-btn is-del"
                        data-testid={`autonomy-sched-del-${sched.id}`}
                        disabled={schedSaving}
                        onClick={() => setConfirmDeleteId(confirmDeleteId === sched.id ? '' : sched.id)}
                      >
                        <Trash2 aria-hidden="true" />
                        <span>删除</span>
                      </Button>
                    </div>
                  ) : null}
                </div>
                {confirmDeleteId === sched.id ? (
                  <div className="st-confirm-row" data-testid={`autonomy-sched-confirm-${sched.id}`}>
                    <Confirm
                      text={`删掉周期时段「${sched.label}」？删后不会再按此时段自动推进。`}
                      ok="确认删除"
                      busy={schedSaving}
                      onOk={() => removeSchedule(sched.id)}
                      onNo={() => setConfirmDeleteId('')}
                    />
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      )}
      <Receipt s={schedOp} />

      {/* 常驻独立设置：夜间免打扰 + 旧待答卡补标策略 */}
      <div className="aut-sub-divider">
        {state.quietRow ? (
          <div className="aut-row" data-testid="autonomy-quiet-row">
            <div className="aut-row-l">
              <div className="aut-row-t">夜间免打扰（仅管通知，不影响上方托管时段）</div>
              <div className="aut-row-d">
                只静默节点告警、额度预警、自动升级与超时提醒；关闭或改时间不会让上方周期托管失效
              </div>
            </div>
            <div className="aut-row-c">
              <InlineTimeSelect
                row={state.quietRow}
                ops={ops}
                ariaLabel="夜间免打扰"
                testId="autonomy-quiet-select"
              />
            </div>
          </div>
        ) : null}

        <div className="aut-row" data-testid="autonomy-retro-row">
          <div className="aut-row-l">
            <div className="aut-row-t">开窗时对已在等你的旧问题卡</div>
            <div className="aut-row-d">
              {v2.retroactiveStamp
                ? '开临时窗或进入周期时段时，为已在等的合规旧卡从此刻起算完整等待（不会秒答）'
                : '只对开窗后新发出的问题卡生效，此前已在等的旧卡始终等你确认'}
            </div>
            <Receipt s={scopeOp} />
          </div>
          <div className="aut-row-c">
            {editable ? (
              <Segmented
                size="sm"
                label="旧待答卡补标方式"
                value={v2.retroactiveStamp ? 'recalc' : 'new_only'}
                items={retroItems}
                className="aut-seg"
                data-testid="autonomy-retro-seg"
                onValueChange={(val: string) => {
                  if (scopeSaving) return;
                  const nextRetro: boolean = val === 'recalc';
                  if (nextRetro === v2.retroactiveStamp) return;
                  void ops.run('autonomy_retro', autonomyScopePayload({ retroactive_stamp: nextRetro }));
                }}
              />
            ) : (
              <span className="st-one">{v2.retroactiveStamp ? '从此刻重算等待' : '仅对新卡生效'}</span>
            )}
          </div>
        </div>
      </div>

      {/* 默认折叠：早晚汇总与超时提醒 */}
      {hasRemindersFold ? (
        <div className={`aut-adv is-inline${remOpen ? ' is-open' : ''}`} data-testid="autonomy-reminders-section">
          <button
            type="button"
            className="aut-adv-toggle"
            aria-expanded={remOpen}
            data-testid="autonomy-reminders-toggle"
            onClick={() => setRemOpen((cur) => !cur)}
          >
            <div className="aut-adv-meta">
              <span className="aut-adv-title">早晚汇总与超时提醒</span>
              <span className="aut-adv-summary">{remSummary}</span>
            </div>
            <ChevronDown className="aut-adv-chev" aria-hidden="true" />
          </button>
          <Collapsible open={remOpen}>
            <CollapsiblePanel>
              <div className="aut-adv-panel">
                <div className="aut-paper-list">
                  {state.digestRow ? (
                    <div className="aut-row">
                      <div className="aut-row-l">
                        <div className="aut-row-t">早晚汇总</div>
                        <div className="aut-row-d">每天按点汇总待处理问题与近期自动推进账单，夜间免打扰默认跟随</div>
                      </div>
                      <div className="aut-row-c">
                        <InlineTimeSelect
                          row={state.digestRow}
                          ops={ops}
                          ariaLabel="早晚汇总"
                          testId="autonomy-digest-select"
                        />
                      </div>
                    </div>
                  ) : null}

                  {state.waitRemindRow ? (
                    <div className="aut-remind-block" data-testid="autonomy-wait-remind-block">
                      <div className="aut-row has-sw">
                        <div className="aut-row-l">
                          <div className="aut-row-t">超时提醒</div>
                          <div className="aut-row-d">
                            {shownRemindOn
                              ? `等你本人回、不会自动推进的问题卡超过 ${state.waitRemindMinutes} 分钟没回时，在飞书提醒一次（免打扰内不发）`
                              : '等你本人回、不会自动推进的问题卡长时间没回时，在飞书提醒一次（免打扰内不发）'}
                          </div>
                          <Receipt s={remindOp} />
                        </div>
                        <div className="aut-row-c">
                          <Switch
                            checked={shownRemindOn}
                            disabled={!remindEditable || remindSaving}
                            aria-label="超时提醒"
                            data-testid="autonomy-wait-remind-switch"
                            onCheckedChange={onToggleRemind}
                          />
                        </div>
                      </div>

                      <Collapsible open={shownRemindOn}>
                        <CollapsiblePanel>
                          <div className="aut-sub-fold">
                            <div className="aut-row">
                              <div className="aut-row-l">
                                <div className="aut-row-t">等待时长</div>
                                <div className="aut-row-d">仅对开启后新超时的待答卡生效，开启前已超时的旧卡不补发</div>
                                {showRemindCustom && remindEditable ? (
                                  <div className="aut-custom-min">
                                    <Input
                                      type="text"
                                      inputMode="numeric"
                                      value={remindDraft}
                                      maxLength={3}
                                      disabled={remindSaving}
                                      className="aut-min-inp"
                                      aria-label="自定义超时提醒分钟数"
                                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                                        setRemindDraft(e.target.value);
                                        if (remindErr) setRemindErr('');
                                      }}
                                      onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) applyRemindCustom();
                                      }}
                                    />
                                    <span className="aut-min-unit">分钟（15–480 整数）</span>
                                    <Button type="button" variant="secondary" size="sm" disabled={remindSaving} onClick={applyRemindCustom}>
                                      应用
                                    </Button>
                                  </div>
                                ) : null}
                                {remindErr ? <div className="aut-field-err" role="alert">{remindErr}</div> : null}
                              </div>
                              <div className="aut-row-c">
                                {remindEditable ? (
                                  <Segmented
                                    size="sm"
                                    label="超时提醒等待时长"
                                    value={showRemindCustom ? CUSTOM_SENTINEL : String(state.waitRemindMinutes)}
                                    items={remindWaitItems}
                                    className="aut-seg"
                                    data-testid="autonomy-wait-remind-seg"
                                    onValueChange={onPickRemindWait}
                                  />
                                ) : (
                                  <span className="st-one">{state.waitRemindMinutes} 分钟</span>
                                )}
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
        </div>
      ) : null}

      <ScheduleEditorDialog
        open={dialogOpen}
        editing={editingSched}
        existingIds={existingIds}
        defaultLevel={v2.defaultLevel}
        quietSpan={state.quietSpan}
        busy={schedSaving}
        onClose={() => { setDialogOpen(false); setEditingSched(null); }}
        onSave={saveSchedule}
      />
    </section>
  );
};
