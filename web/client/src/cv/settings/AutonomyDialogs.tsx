/** 托管 v2 共用弹窗与行内时间选择器：
 *  - TrustConfirmDialog：选用信任档时的显式二次确认（确认后发 confirm: true）
 *  - TempWindowDialog：自定义临时窗（2h / 4h / 到今天结束 / 自定义 15–720 分钟 + 名称 + 档位）
 *  - ScheduleEditorDialog：新增或编辑周期托管时段（周几、起止时间含跨午夜与 24:00、可选降档与等待分钟）
 *  - InlineTimeSelect：夜间免打扰与早晚汇总共用的预设下拉 + 自定义时间行 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ShieldAlert } from 'lucide-react';
import type { AutonomyLevel, AutonomyLevelRule, AutonomySchedule, SettingsRow } from '@shared/api.interface';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/dialog';
import { Input, Switch } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Receipt, type Ops } from '../settingsOps';
import { timePlaceholder, validateTimeInput } from '../settingsNav';
import {
  BUSY_SPAN_CHOICES,
  LEVEL_LABEL,
  SCHEDULE_LABEL_MAX,
  TEMP_MINUTES_MAX,
  TEMP_MINUTES_MIN,
  WEEKDAY_SHORT,
  describeLevelAllowedTypes,
  parseClockMinutes,
  validateOptionalLabel,
  validateScheduleDraft,
  validateWaitMinutes,
  type QuietHoursSpan,
  type ScheduleDraft,
} from '../autonomy';

const EMPTY_SENTINEL = '__default__';
const CUSTOM_SENTINEL = '__custom__';
const encodeOption = (v: string): string => (v === '' ? EMPTY_SENTINEL : v);
const decodeOption = (v: string): string => (v === EMPTY_SENTINEL ? '' : v);

/** 预设 Base UI Select + 自定义时间输入（夜间免打扰 / 早晚汇总复用） */
export const InlineTimeSelect: React.FC<{
  row: SettingsRow;
  ops: Ops;
  ariaLabel: string;
  testId: string;
}> = ({ row, ops, ariaLabel, testId }) => {
  const s = ops.st[row.key];
  const busy: boolean = s?.phase === 'saving';
  const [editing, setEditing] = useState<boolean>(false);
  const [draft, setDraft] = useState<string>('');
  const [bad, setBad] = useState<string>('');
  const [want, setWant] = useState<string | null>(null);
  const prevPhaseRef = useRef<string | undefined>(s?.phase);

  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
    if (prevPhaseRef.current === 'saving' && s?.phase === 'done') {
      setEditing(false);
      setBad('');
    }
    prevPhaseRef.current = s?.phase;
  }, [row.current, s?.phase]);

  const currentVal: string = want !== null ? want : row.current;

  const items = useMemo(() => {
    const list: { value: string; label: string }[] = row.options.map((o) => ({
      value: encodeOption(o.value),
      label: o.text,
    }));
    const curEncoded = encodeOption(currentVal);
    if (!list.some((x) => x.value === curEncoded)) {
      list.unshift({ value: curEncoded, label: currentVal || row.text });
    }
    if (!list.some((x) => x.value === CUSTOM_SENTINEL)) {
      list.push({ value: CUSTOM_SENTINEL, label: '自定义…' });
    }
    return list;
  }, [row.options, row.text, currentVal]);

  const cancelCustom = (): void => {
    setEditing(false);
    setBad('');
    ops.clear?.(row.key);
  };

  const saveCustom = (): void => {
    const val: string = draft.trim();
    const err: string = validateTimeInput(row.key, val);
    if (err) {
      setBad(err);
      return;
    }
    setBad('');
    if (val === row.current) {
      setEditing(false);
      return;
    }
    setWant(val);
    void ops.run(row.key, { what: 'row', kind: row.kind, option: val });
  };

  if (!row.editable) {
    return <span className="st-one" title={`${row.text}（网页上只读）`}>{row.text}</span>;
  }

  if (editing) {
    return (
      <div className="aut-time-edit" data-testid={`${testId}-custom`}>
        <div className="aut-time-edit-row">
          <Input
            value={draft}
            maxLength={80}
            disabled={busy}
            autoFocus
            className="aut-time-inp"
            placeholder={timePlaceholder(row.key)}
            aria-label={`自定义${ariaLabel}`}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
              setDraft(e.target.value);
              if (bad) setBad('');
            }}
            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) saveCustom();
              if (e.key === 'Escape') cancelCustom();
            }}
          />
          <Button type="button" variant="solid" size="sm" disabled={busy} onClick={saveCustom}>
            保存
          </Button>
          <Button type="button" variant="quiet" size="sm" disabled={busy} onClick={cancelCustom}>
            取消
          </Button>
        </div>
        {bad ? <div className="aut-field-err" role="alert">{bad}</div> : null}
        <Receipt s={s} />
      </div>
    );
  }

  return (
    <div className="aut-sel-wrap">
      <Select
        value={encodeOption(currentVal)}
        items={items}
        disabled={busy}
        onValueChange={(next: string | null) => {
          if (next === null) return;
          if (next === CUSTOM_SENTINEL) {
            setDraft(row.current === 'off' ? '' : row.current);
            setBad('');
            setEditing(true);
            return;
          }
          const decoded: string = decodeOption(next);
          if (decoded === row.current) return;
          setWant(decoded);
          void ops.run(row.key, { what: 'row', kind: row.kind, option: decoded });
        }}
      >
        <SelectTrigger className="aut-select-trigger" aria-label={ariaLabel} data-testid={testId} />
        <SelectContent>
          {items.map((it) => (
            <SelectItem key={it.value} value={it.value}>{it.label}</SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Receipt s={s} cell />
    </div>
  );
};

/** 信任档二次确认正文：供独立确认弹窗与自定义临时窗第 2 步复用，避免双模态重叠 */
const TrustConfirmBody: React.FC<{ trustRule: AutonomyLevelRule }> = ({ trustRule }) => {
  const maxHours: number = trustRule.max_hours ?? 4;
  return (
    <div className="aut-trust-box">
      <div className="aut-trust-lead">
        <ShieldAlert aria-hidden="true" />
        <span>
          信任档会在无人回复 <b>{trustRule.wait_minutes} 分钟</b> 后按推荐项推进，单话题每窗最多 <b>{trustRule.max_per_topic} 次</b>，
          且单话题连续自动推进满 <b>{maxHours} 小时</b> 会自动熔断停下等你把关。
        </span>
      </div>
      <ul className="aut-trust-list">
        <li>放行范围：{describeLevelAllowedTypes('trust', trustRule)}。</li>
        <li>始终硬停：部署、删除、花钱、对外发送、占机器，你明说要自己定的题，以及合入主干、推远端、批量换配置、跨设备命令。</li>
        <li>随时反悔：自动推进不算你本人授权也不写进长期决定，可随时全部暂停、停下来或改选。</li>
      </ul>
    </div>
  );
};

/** 信任档二次确认框：从顶部速启、临时窗换档或看板胶囊开启信任档时弹出，确认后发送 confirm: true */
export const TrustConfirmDialog: React.FC<{
  open: boolean;
  actionLabel: string;
  trustRule: AutonomyLevelRule;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}> = ({ open, actionLabel, trustRule, busy = false, onCancel, onConfirm }) => (
  <Dialog open={open} onOpenChange={(next: boolean) => { if (!next) onCancel(); }}>
    <DialogContent
      title="确认启用信任档？"
      description={`即将${actionLabel}，启用前请核对放行边界与熔断护栏。`}
      size="md"
      data-testid="autonomy-trust-confirm-dialog"
    >
      <TrustConfirmBody trustRule={trustRule} />
      <DialogFooter className="aut-dlg-foot">
        <Button type="button" variant="secondary" disabled={busy} data-testid="autonomy-trust-cancel" onClick={onCancel}>
          取消
        </Button>
        <Button type="button" variant="brand" disabled={busy} data-testid="autonomy-trust-confirm" onClick={onConfirm}>
          {busy ? '正在开启…' : '确认开启信任档'}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
);

export interface TempWindowSubmit {
  span: '2h' | '4h' | 'today' | number;
  level: AutonomyLevel | null;
  label?: string;
  confirm?: boolean;
}

/** 自定义临时窗弹窗：支持快捷时长或 15–720 分钟自定义、可选名称与档位；选信任档时在同框内切到第 2 步确认，避免双弹层重叠 */
export const TempWindowDialog: React.FC<{
  open: boolean;
  defaultLevel: 'light' | 'standard';
  trustRule: AutonomyLevelRule;
  initialLevel?: AutonomyLevel | null;
  busy?: boolean;
  onClose: () => void;
  onSubmit: (req: TempWindowSubmit) => void;
}> = ({ open, defaultLevel, trustRule, initialLevel = null, busy = false, onClose, onSubmit }) => {
  const [spanMode, setSpanMode] = useState<'2h' | '4h' | 'today' | 'custom'>('2h');
  const [customMinutes, setCustomMinutes] = useState<string>('90');
  const [label, setLabel] = useState<string>('');
  const [level, setLevel] = useState<AutonomyLevel | null>(initialLevel);
  const [err, setErr] = useState<string>('');
  const [pendingTrustReq, setPendingTrustReq] = useState<TempWindowSubmit | null>(null);

  useEffect(() => {
    if (open) {
      setSpanMode('2h');
      setCustomMinutes('90');
      setLabel('');
      setLevel(initialLevel);
      setErr('');
      setPendingTrustReq(null);
    }
  }, [open, initialLevel]);

  const submit = (): void => {
    let span: '2h' | '4h' | 'today' | number = spanMode === 'custom' ? 90 : spanMode;
    if (spanMode === 'custom') {
      const check = validateWaitMinutes(customMinutes, TEMP_MINUTES_MIN, TEMP_MINUTES_MAX);
      if (check.error || check.value === null) {
        setErr(check.error);
        return;
      }
      span = check.value;
    }
    const labelCheck = validateOptionalLabel(label);
    if (labelCheck.error) {
      setErr(labelCheck.error);
      return;
    }
    setErr('');
    const req: TempWindowSubmit = { span, level, label: labelCheck.label };
    if (level === 'trust') {
      setPendingTrustReq(req);
      return;
    }
    onSubmit(req);
  };

  const confirmTrust = (): void => {
    if (!pendingTrustReq) return;
    const confirmed: TempWindowSubmit = { ...pendingTrustReq, confirm: true };
    setPendingTrustReq(null);
    onSubmit(confirmed);
  };

  const pendingTrustDesc: string = pendingTrustReq
    ? `即将开启「${pendingTrustReq.label || '忙碌托管'}」临时窗（${
      typeof pendingTrustReq.span === 'number'
        ? `${pendingTrustReq.span} 分钟`
        : pendingTrustReq.span === '2h'
          ? '2 小时'
          : pendingTrustReq.span === '4h'
            ? '4 小时'
            : '到今天结束'
    }），启用前请核对放行边界与熔断护栏。`
    : '';

  const levelChoices: readonly { value: AutonomyLevel | null; label: string }[] = [
    { value: null, label: `跟随默认（${LEVEL_LABEL[defaultLevel]}）` },
    { value: 'light', label: '轻度' },
    { value: 'standard', label: '标准' },
    { value: 'trust', label: '信任' },
  ];

  return (
    <Dialog open={open} onOpenChange={(next: boolean) => { if (!next) onClose(); }}>
      <DialogContent
        title={pendingTrustReq ? '确认启用信任档临时窗？' : '开启临时窗'}
        description={pendingTrustReq ? pendingTrustDesc : '临时窗优先于周期时段，到期后自动回落；自定义时长支持 15 到 720 分钟。'}
        size="md"
        data-testid={pendingTrustReq ? 'autonomy-trust-confirm-dialog' : 'autonomy-temp-dialog'}
      >
        {pendingTrustReq ? (
          <>
            <TrustConfirmBody trustRule={trustRule} />
            <DialogFooter className="aut-dlg-foot">
              <Button type="button" variant="secondary" disabled={busy} data-testid="autonomy-trust-cancel" onClick={() => setPendingTrustReq(null)}>
                返回修改
              </Button>
              <Button type="button" variant="brand" disabled={busy} data-testid="autonomy-trust-confirm" onClick={confirmTrust}>
                {busy ? '正在开启…' : '确认开启信任档'}
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <div className="aut-dlg-form">
              <div className="aut-dlg-field">
                <label className="aut-dlg-lbl">持续时长</label>
                <div className="aut-chip-row" role="radiogroup" aria-label="临时窗时长">
                  {BUSY_SPAN_CHOICES.map((c) => (
                    <button
                      key={c.v2Span}
                      type="button"
                      role="radio"
                      aria-checked={spanMode === c.v2Span}
                      className={`aut-chip-btn${spanMode === c.v2Span ? ' is-on' : ''}`}
                      data-testid={`autonomy-temp-span-${c.v2Span}`}
                      onClick={() => { setSpanMode(c.v2Span); setErr(''); }}
                    >
                      {c.shortLabel}
                    </button>
                  ))}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={spanMode === 'custom'}
                    className={`aut-chip-btn${spanMode === 'custom' ? ' is-on' : ''}`}
                    data-testid="autonomy-temp-span-custom"
                    onClick={() => { setSpanMode('custom'); setErr(''); }}
                  >
                    自定义分钟
                  </button>
                </div>
                {spanMode === 'custom' ? (
                  <div className="aut-custom-min">
                    <Input
                      type="text"
                      inputMode="numeric"
                      value={customMinutes}
                      maxLength={3}
                      className="aut-min-inp w-[88px] shrink-0"
                      aria-label="自定义临时窗分钟数"
                      data-testid="autonomy-temp-custom-minutes"
                      onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                        setCustomMinutes(e.target.value);
                        if (err) setErr('');
                      }}
                      onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) submit();
                      }}
                    />
                    <span className="aut-min-unit">分钟（{TEMP_MINUTES_MIN}–{TEMP_MINUTES_MAX} 整数，最多 12 小时）</span>
                  </div>
                ) : null}
              </div>

              <div className="aut-dlg-field">
                <label className="aut-dlg-lbl">本次推进程度</label>
                <div className="aut-chip-row" role="radiogroup" aria-label="本次推进程度">
                  {levelChoices.map((c) => (
                    <button
                      key={c.value ?? 'default'}
                      type="button"
                      role="radio"
                      aria-checked={level === c.value}
                      className={`aut-chip-btn${level === c.value ? ' is-on' : ''}${c.value === 'trust' ? ' is-warn' : ''}`}
                      data-testid={`autonomy-temp-level-${c.value ?? 'default'}`}
                      onClick={() => { setLevel(c.value); setErr(''); }}
                    >
                      {c.label}
                    </button>
                  ))}
                </div>
                {level === 'trust' ? (
                  <div className="aut-dlg-warn" data-testid="autonomy-temp-trust-hint">
                    <AlertTriangle aria-hidden="true" />
                    <span>选择信任档后，点下方按钮会进入二次确认核对熔断与放行边界。</span>
                  </div>
                ) : null}
              </div>

              <div className="aut-dlg-field">
                <label className="aut-dlg-lbl" htmlFor="aut-temp-label-inp">
                  窗口名称（选填，最多 {SCHEDULE_LABEL_MAX} 字）
                </label>
                <Input
                  id="aut-temp-label-inp"
                  value={label}
                  maxLength={SCHEDULE_LABEL_MAX}
                  placeholder="如 开会、代码评审（留空默认「忙碌托管」）"
                  data-testid="autonomy-temp-label-input"
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                    setLabel(e.target.value);
                    if (err) setErr('');
                  }}
                  onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                    if (e.key === 'Enter' && !e.nativeEvent.isComposing) submit();
                  }}
                />
              </div>

              {err ? <div className="aut-field-err" role="alert" data-testid="autonomy-temp-err">{err}</div> : null}
            </div>
            <DialogFooter className="aut-dlg-foot">
              <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
                取消
              </Button>
              <Button type="button" variant="brand" disabled={busy} data-testid="autonomy-temp-submit" onClick={submit}>
                {level === 'trust' ? '下一步：确认信任档' : '开启临时窗'}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
};

const TIME_PRESETS = [
  { label: '夜间 22:00–09:00', start: '22:00', end: '09:00' },
  { label: '午休 12:00–13:30', start: '12:00', end: '13:30' },
  { label: '全天 00:00–24:00', start: '00:00', end: '24:00' },
] as const;

/** 新增 / 编辑周期托管时段弹窗 */
export const ScheduleEditorDialog: React.FC<{
  open: boolean;
  editing: AutonomySchedule | null;
  existingIds: readonly string[];
  defaultLevel: 'light' | 'standard';
  quietSpan: QuietHoursSpan;
  busy?: boolean;
  onClose: () => void;
  onSave: (schedule: AutonomySchedule) => void;
  onDelete?: (id: string) => void;
}> = ({ open, editing, existingIds, defaultLevel, quietSpan, busy = false, onClose, onSave, onDelete }) => {
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);
  const [draft, setDraft] = useState<ScheduleDraft>({
    label: '',
    enabled: true,
    days: [1, 2, 3, 4, 5],
    start: '12:00',
    end: '13:30',
    level: null,
    wait_minutes: '',
  });
  const [err, setErr] = useState<string>('');

  useEffect(() => {
    if (!open) return;
    if (editing) {
      setDraft({
        id: editing.id,
        label: editing.label,
        enabled: editing.enabled,
        days: [...editing.days],
        start: editing.start,
        end: editing.end,
        level: editing.level === 'light' || editing.level === 'standard' ? editing.level : null,
        wait_minutes: editing.wait_minutes !== null ? String(editing.wait_minutes) : '',
      });
    } else {
      setDraft({
        label: '',
        enabled: true,
        days: [1, 2, 3, 4, 5],
        start: '12:00',
        end: '13:30',
        level: null,
        wait_minutes: '',
      });
    }
    setErr('');
    setConfirmDelete(false);
  }, [open, editing]);

  const toggleDay = (d: number): void => {
    setDraft((cur) => {
      const has: boolean = cur.days.includes(d);
      const next: number[] = has ? cur.days.filter((x) => x !== d) : [...cur.days, d].sort((a, b) => a - b);
      return { ...cur, days: next };
    });
    if (err) setErr('');
  };

  const sMin = parseClockMinutes(draft.start, false);
  const eMin = parseClockMinutes(draft.end, true);
  const spanHint: string = sMin !== null && eMin !== null && sMin !== eMin
    ? (sMin === 0 && eMin === 1440
      ? '全天 24 小时生效'
      : sMin > eMin
        ? `跨午夜时段：当日 ${draft.start} 开始，至次日 ${draft.end} 结束`
        : `当日 ${draft.start} 至 ${draft.end}`)
    : '';

  const submit = (): void => {
    const res = validateScheduleDraft(draft, existingIds);
    if (res.error || !res.schedule) {
      setErr(res.error);
      return;
    }
    setErr('');
    onSave(res.schedule);
  };

  return (
    <Dialog open={open} onOpenChange={(next: boolean) => { if (!next) onClose(); }}>
      <DialogContent
        title={editing ? `编辑周期时段 · ${editing.label}` : '新增周期托管时段'}
        description="周期时段与夜间免打扰相互独立；开始时间晚于结束时间会自动按跨次日处理。"
        size="md"
        data-testid="autonomy-schedule-dialog"
      >
        <div className="aut-dlg-form">
          <div className="aut-dlg-field">
            <label className="aut-dlg-lbl" htmlFor="aut-sched-name">
              时段名称（1–{SCHEDULE_LABEL_MAX} 字，不带冒号和括号）
            </label>
            <Input
              id="aut-sched-name"
              value={draft.label}
              maxLength={SCHEDULE_LABEL_MAX}
              placeholder="如 工作日夜间、午休、周三例会"
              data-testid="autonomy-sched-label-input"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                setDraft((cur) => ({ ...cur, label: e.target.value }));
                if (err) setErr('');
              }}
            />
          </div>

          <div className="aut-dlg-field">
            <div className="aut-dlg-lbl-row">
              <label className="aut-dlg-lbl">生效星期</label>
              <div className="aut-quick-links">
                <button type="button" className="aut-link-btn" onClick={() => setDraft((c) => ({ ...c, days: [1, 2, 3, 4, 5] }))}>工作日</button>
                <button type="button" className="aut-link-btn" onClick={() => setDraft((c) => ({ ...c, days: [6, 7] }))}>周末</button>
                <button type="button" className="aut-link-btn" onClick={() => setDraft((c) => ({ ...c, days: [1, 2, 3, 4, 5, 6, 7] }))}>每天</button>
              </div>
            </div>
            <div className="aut-day-grid" role="group" aria-label="选择星期几">
              {WEEKDAY_SHORT.map((short, idx) => {
                const dayNum: number = idx + 1;
                const on: boolean = draft.days.includes(dayNum);
                return (
                  <button
                    key={dayNum}
                    type="button"
                    aria-pressed={on}
                    className={`aut-day-btn${on ? ' is-on' : ''}`}
                    data-testid={`autonomy-sched-day-${dayNum}`}
                    onClick={() => toggleDay(dayNum)}
                  >
                    周{short}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="aut-dlg-field">
            <div className="aut-dlg-lbl-row">
              <label className="aut-dlg-lbl">起止时间（24 小时制）</label>
              {quietSpan.on ? (
                <button
                  type="button"
                  className="aut-link-btn"
                  data-testid="autonomy-sched-copy-quiet"
                  onClick={() => setDraft((c) => ({ ...c, start: quietSpan.start, end: quietSpan.end }))}
                >
                  填入免打扰时间（{quietSpan.label}）
                </button>
              ) : null}
            </div>
            <div className="aut-time-pair">
              <Input
                value={draft.start}
                maxLength={5}
                placeholder="22:00"
                className="aut-clock-inp"
                aria-label="开始时间"
                data-testid="autonomy-sched-start-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  setDraft((c) => ({ ...c, start: e.target.value }));
                  if (err) setErr('');
                }}
              />
              <span className="aut-time-sep" aria-hidden="true">至</span>
              <Input
                value={draft.end}
                maxLength={5}
                placeholder="09:00 或 24:00"
                className="aut-clock-inp"
                aria-label="结束时间"
                data-testid="autonomy-sched-end-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  setDraft((c) => ({ ...c, end: e.target.value }));
                  if (err) setErr('');
                }}
              />
            </div>
            <div className="aut-chip-row is-compact">
              {TIME_PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  className="aut-chip-btn is-sm"
                  onClick={() => { setDraft((c) => ({ ...c, start: p.start, end: p.end })); setErr(''); }}
                >
                  {p.label}
                </button>
              ))}
            </div>
            {spanHint ? <div className="aut-dlg-hint">{spanHint}</div> : null}
          </div>

          <div className="aut-dlg-field">
            <label className="aut-dlg-lbl">时段推进程度（可选降档）</label>
            <div className="aut-chip-row" role="radiogroup" aria-label="时段推进程度">
              {([
                { value: null, label: `跟随默认（${LEVEL_LABEL[defaultLevel]}）` },
                { value: 'light', label: '仅轻度' },
                { value: 'standard', label: '标准' },
              ] as const).map((opt) => (
                <button
                  key={opt.value ?? 'inherit'}
                  type="button"
                  role="radio"
                  aria-checked={draft.level === opt.value}
                  className={`aut-chip-btn${draft.level === opt.value ? ' is-on' : ''}`}
                  data-testid={`autonomy-sched-level-${opt.value ?? 'inherit'}`}
                  onClick={() => setDraft((c) => ({ ...c, level: opt.value }))}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <div className="aut-dlg-hint">周期时段只支持轻度或标准，不会高于全局默认档；信任档仅在临时窗或单项单设里开启。</div>
          </div>

          <div className="aut-dlg-field">
            <label className="aut-dlg-lbl" htmlFor="aut-sched-wait">
              自定义等待分钟数（选填，留空跟随档位等待）
            </label>
            <div className="aut-custom-min">
              <Input
                id="aut-sched-wait"
                type="text"
                inputMode="numeric"
                value={draft.wait_minutes}
                maxLength={3}
                placeholder="跟随档位"
                className="aut-min-inp w-[88px] shrink-0"
                data-testid="autonomy-sched-wait-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                  setDraft((c) => ({ ...c, wait_minutes: e.target.value }));
                  if (err) setErr('');
                }}
              />
              <span className="aut-min-unit">分钟（1–120 整数，留空按对应档位等待）</span>
            </div>
          </div>

          <div className="aut-dlg-sw-row">
            <span>保存后立即启用此时段</span>
            <Switch
              checked={draft.enabled}
              aria-label="保存后立即启用此时段"
              data-testid="autonomy-sched-enabled-switch"
              onCheckedChange={(next: boolean) => setDraft((c) => ({ ...c, enabled: next }))}
            />
          </div>

          {err ? <div className="aut-field-err" role="alert" data-testid="autonomy-sched-err">{err}</div> : null}
        </div>
        <DialogFooter className={editing && onDelete ? 'aut-dlg-foot aut-dlg-foot-split' : 'aut-dlg-foot'}>
          {editing && onDelete ? (
            confirmDelete ? (
              <div className="aut-dlg-del-confirm" data-testid="autonomy-sched-del-confirm">
                <span>确认删掉「{editing.label}」？</span>
                <Button
                  type="button"
                  variant="danger"
                  size="sm"
                  disabled={busy}
                  data-testid="autonomy-sched-del-ok"
                  onClick={() => onDelete(editing.id)}
                >
                  确认删除
                </Button>
                <Button type="button" variant="quiet" size="sm" disabled={busy} onClick={() => setConfirmDelete(false)}>
                  取消
                </Button>
              </div>
            ) : (
              <Button
                type="button"
                variant="quiet"
                className="aut-dlg-del-btn"
                disabled={busy}
                data-testid="autonomy-sched-del-trigger"
                onClick={() => setConfirmDelete(true)}
              >
                删除时段
              </Button>
            )
          ) : null}
          <div className="aut-dlg-foot-r">
            <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
              取消
            </Button>
            <Button type="button" variant="brand" disabled={busy} data-testid="autonomy-sched-save" onClick={submit}>
              {busy ? '保存中…' : '保存时段'}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};
