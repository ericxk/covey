/** 设置页「托管与等待」页签（原生通纸行列表）：
 *  与「通用 / 模型」一致的 860px 单列无框通纸：
 *  顶部单行轻状态条 + 2 个主动作（「临时托管 ▾」与「全部暂停」）→ 托管规则（默认轻度/标准两档 + 托管范围与预留左细线子区）
 *  → 周期生效时段 → 通知与等待（独立免打扰、早晚汇总、超时提醒）→ 底部折叠高级选项；
 *  近 7 天自动推进记录与放行边界收进页头抽屉/弹层；旧后端无 autonomy_v2 时平滑回退旧视图。 */
import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, Clock, Play } from 'lucide-react';
import type { AutonomyLevel, AutonomyScopeMode, SettingsConfigPage } from '@shared/api.interface';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { Input, Switch } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Segmented, type SegmentedItem } from '@/components/ui/tabs';
import { Receipt, type Ops } from '../settingsOps';
import { useTick } from '../ui';
import {
  AUTONOMY_LEVELS,
  BUSY_SPAN_CHOICES,
  LEVEL_LABEL,
  PAUSE_SPAN_CHOICES,
  WAIT_REMIND_DEFAULT_MINUTES,
  WAIT_REMIND_MAX,
  WAIT_REMIND_MIN,
  WAIT_REMIND_PRESETS,
  autonomyDefaultLevelPayload,
  autonomyLevelRulePayload,
  autonomyPausePayload,
  autonomyResumePayload,
  autonomyScopePayload,
  autonomyTempEndPayload,
  autonomyTempExtendPayload,
  autonomyTempLevelPayload,
  autonomyTempStartPayload,
  busyProgressPercent,
  resolveAutonomyState,
  validateWaitMinutes,
  waitRemindPayload,
  type AutonomyPauseSpan,
  type AutonomyV2State,
  type AutonomyViewState,
} from '../autonomy';
import { InlineTimeSelect, TempWindowDialog, TrustConfirmDialog, type TempWindowSubmit } from './AutonomyDialogs';
import { AutonomyLegacyTab } from './AutonomyLegacyTab';
import { AutonomySchedulePanel } from './AutonomySchedulePanel';
import '../autonomy.css';
import '../autonomy-tab.css';

const LEVEL_WAIT_PRESETS: Record<AutonomyLevel, readonly number[]> = {
  light: [10, 15, 30, 60],
  standard: [5, 10, 20, 30],
  trust: [3, 5, 10, 15],
};

const LEVEL_CAP_PRESETS: Record<AutonomyLevel, readonly number[]> = {
  light: [1],
  standard: [1, 2, 3, 4, 5],
  trust: [3, 5, 8, 10],
};

const TRUST_HOURS_PRESETS = [2, 4, 6, 8] as const;
const CUSTOM_SENTINEL = '__custom__';

type PendingTrustAction =
  | { kind: 'start'; req: TempWindowSubmit; actionLabel: string }
  | { kind: 'temp_level'; actionLabel: string };

/** 暂停时长选择弹层（停到手动恢复 / 1 小时 / 明早 09:00） */
const PausePopover: React.FC<{
  disabled: boolean;
  onPick: (span: AutonomyPauseSpan) => void;
}> = ({ disabled, onPick }) => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={(
          <Button
            type="button"
            variant="secondary"
            size="md"
            className="aut-btn-pause"
            data-testid="autonomy-pause-trigger"
            disabled={disabled}
          >
            全部暂停
          </Button>
        )}
      />
      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={8}
        title="全部暂停托管"
        className="aut-pause-pop"
        data-testid="autonomy-pause-popover"
      >
        <p className="aut-pause-desc">冻结全部周期时段与临时窗，已打标的待答卡倒计时立刻撤销。</p>
        <div className="aut-pause-opts">
          {PAUSE_SPAN_CHOICES.map((c) => (
            <button
              key={c.span}
              type="button"
              className="aut-pause-opt"
              data-testid={`autonomy-pause-${c.span}`}
              disabled={disabled}
              onClick={() => {
                setOpen(false);
                onPick(c.span);
              }}
            >
              <span className="aut-pause-opt-t">{c.label}</span>
              <span className="aut-pause-opt-d">{c.desc}</span>
            </button>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
};

/** 「临时托管 ▾」快捷弹层：把原 Hero 两排 9 个按钮收敛成 1 个触发钮 */
const TempWindowPopover: React.FC<{
  defaultLevelLabel: string;
  disabled: boolean;
  onStart: (req: TempWindowSubmit) => void;
  onOpenCustom: (initLevel: AutonomyLevel | null) => void;
}> = ({ defaultLevelLabel, disabled, onStart, onOpenCustom }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [quickLevel, setQuickLevel] = useState<AutonomyLevel | null>(null);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={(
          <Button
            type="button"
            variant="solid"
            size="md"
            className="aut-temp-trigger"
            data-testid="autonomy-temp-trigger"
            disabled={disabled}
          >
            <span>临时托管</span>
            <ChevronDown aria-hidden="true" />
          </Button>
        )}
      />
      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={8}
        title="开启临时托管"
        className="aut-temp-pop"
        data-testid="autonomy-temp-popover"
      >
        <p className="aut-pause-desc">开会或暂时离开时，超时未答的常规问题卡按推荐继续。</p>
        <div className="aut-pop-lbl">本次档位</div>
        <div className="aut-chip-row is-compact" role="radiogroup" aria-label="快捷开窗档位">
          {([
            { value: null, label: `默认（${defaultLevelLabel}）` },
            { value: 'light', label: '轻度' },
            { value: 'standard', label: '标准' },
            { value: 'trust', label: '信任' },
          ] as const).map((opt) => (
            <button
              key={opt.value ?? 'default'}
              type="button"
              role="radio"
              aria-checked={quickLevel === opt.value}
              className={`aut-chip-btn is-sm${quickLevel === opt.value ? ' is-on' : ''}${opt.value === 'trust' ? ' is-warn' : ''}`}
              data-testid={`autonomy-quick-level-${opt.value ?? 'default'}`}
              onClick={() => setQuickLevel(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <div className="aut-pop-sep" />
        <div className="aut-pause-opts">
          {BUSY_SPAN_CHOICES.map((c) => (
            <button
              key={c.v2Span}
              type="button"
              className="aut-pause-opt"
              data-testid={`autonomy-start-${c.option}`}
              disabled={disabled}
              onClick={() => {
                setOpen(false);
                onStart({ span: c.v2Span, level: quickLevel, label: c.sceneLabel });
              }}
            >
              <span className="aut-pause-opt-t">{c.sceneLabel}</span>
              <span className="aut-pause-opt-d">{c.desc}</span>
            </button>
          ))}
          <button
            type="button"
            className="aut-pause-opt is-custom"
            data-testid="autonomy-open-temp-dialog"
            disabled={disabled}
            onClick={() => {
              setOpen(false);
              onOpenCustom(quickLevel);
            }}
          >
            <span className="aut-pause-opt-t">自定义时长与名称…</span>
            <span className="aut-pause-opt-d">15–720 分钟</span>
          </button>
        </div>
      </PopoverContent>
    </Popover>
  );
};

/** 原生通纸行列表主体（860px 单列，零卡片嵌套） */
const AutonomyV2Paper: React.FC<{
  state: AutonomyViewState;
  v2: AutonomyV2State;
  ops: Ops;
}> = ({ state, v2, ops }) => {
  const editable: boolean = !state.modeRow || state.modeRow.editable;
  const heroOp = ops.st.autonomy_hero;
  const heroSaving: boolean = heroOp?.phase === 'saving';
  const levelOp = ops.st.autonomy_level;
  const levelSaving: boolean = levelOp?.phase === 'saving';
  const ruleOp = ops.st.autonomy_level_rule;
  const ruleSaving: boolean = ruleOp?.phase === 'saving';
  const scopeOp = ops.st.autonomy_scope;
  const scopeSaving: boolean = scopeOp?.phase === 'saving';
  const retroOp = ops.st.autonomy_retro;
  const retroSaving: boolean = retroOp?.phase === 'saving';
  const remindOp = ops.st.wait_remind;
  const remindSaving: boolean = remindOp?.phase === 'saving';

  const [tempDialogOpen, setTempDialogOpen] = useState<boolean>(false);
  const [tempDialogInitLevel, setTempDialogInitLevel] = useState<AutonomyLevel | null>(null);
  const [pendingTrust, setPendingTrust] = useState<PendingTrustAction | null>(null);

  // 各档参数微调（默认折叠）
  const [levelDetailOpen, setLevelDetailOpen] = useState<boolean>(false);
  const [editLevel, setEditLevel] = useState<AutonomyLevel>(v2.defaultLevel);
  const editRule = v2.levels[editLevel];
  const editLimits = v2.limits[editLevel];
  const waitRange: [number, number] = editLimits?.wait_minutes ?? [1, 120];
  const capRange: [number, number] = editLimits?.max_per_topic ?? [1, 5];
  const hoursRange: [number, number] = editLimits?.max_hours ?? [2, 8];

  const [waitDraft, setWaitDraft] = useState<string>(() => String(editRule.wait_minutes));
  const [capDraft, setCapDraft] = useState<string>(() => String(editRule.max_per_topic));
  const [hoursDraft, setHoursDraft] = useState<string>(() => String(editRule.max_hours ?? 4));
  const [ruleErr, setRuleErr] = useState<string>('');

  // 超时提醒自定义分钟
  const [remindCustomOpen, setRemindCustomOpen] = useState<boolean>(false);
  const [remindDraft, setRemindDraft] = useState<string>(() => String(state.waitRemindMinutes || WAIT_REMIND_DEFAULT_MINUTES));
  const [remindErr, setRemindErr] = useState<string>('');

  // 底部高级选项（默认折叠）
  const [advOpen, setAdvOpen] = useState<boolean>(false);

  useEffect(() => {
    setWaitDraft(String(editRule.wait_minutes));
    setCapDraft(String(editRule.max_per_topic));
    setHoursDraft(String(editRule.max_hours ?? 4));
    setRuleErr('');
  }, [editLevel, editRule.wait_minutes, editRule.max_per_topic, editRule.max_hours]);

  const requestTempStart = (req: TempWindowSubmit): void => {
    if (!editable || heroSaving) return;
    if (req.level === 'trust' && !req.confirm) {
      const spanDesc: string = typeof req.span === 'number'
        ? `${req.span} 分钟`
        : req.span === '2h'
          ? '2 小时'
          : req.span === '4h'
            ? '4 小时'
            : '到今天结束';
      setPendingTrust({
        kind: 'start',
        req,
        actionLabel: `开启「${req.label || '忙碌托管'}」临时窗（${spanDesc}）`,
      });
      return;
    }
    void ops.run('autonomy_hero', autonomyTempStartPayload({
      span: req.span,
      level: req.level,
      label: req.label,
      confirm: req.level === 'trust' ? true : undefined,
    }));
  };

  const requestTempLevelChange = (nextVal: string | null): void => {
    if (!editable || heroSaving || nextVal === null) return;
    const nextLevel: AutonomyLevel | null = nextVal === 'default' ? null : (nextVal as AutonomyLevel);
    if (nextLevel === v2.tempWindow?.level) return;
    if (nextLevel === 'trust') {
      setPendingTrust({
        kind: 'temp_level',
        actionLabel: `把当前临时窗「${v2.tempWindow?.label || '忙碌托管'}」切换为信任档`,
      });
      return;
    }
    void ops.run('autonomy_hero', autonomyTempLevelPayload(nextLevel, false));
  };

  const confirmTrustAction = (): void => {
    if (!pendingTrust) return;
    const act = pendingTrust;
    setPendingTrust(null);
    if (act.kind === 'start') {
      void ops.run('autonomy_hero', autonomyTempStartPayload({
        span: act.req.span,
        level: 'trust',
        label: act.req.label,
        confirm: true,
      }));
    } else {
      void ops.run('autonomy_hero', autonomyTempLevelPayload('trust', true));
    }
  };

  const onSaveWait = (mins: number): void => {
    if (!editable || ruleSaving || mins === editRule.wait_minutes) return;
    setRuleErr('');
    void ops.run('autonomy_level_rule', autonomyLevelRulePayload(editLevel, { wait_minutes: mins }));
  };

  const onApplyWaitDraft = (): void => {
    if (!editable || ruleSaving) return;
    const res = validateWaitMinutes(waitDraft, waitRange[0], waitRange[1]);
    if (res.error || res.value === null) {
      setRuleErr(res.error);
      return;
    }
    onSaveWait(res.value);
  };

  const onSaveCap = (cap: number): void => {
    if (!editable || ruleSaving || cap === editRule.max_per_topic) return;
    setRuleErr('');
    void ops.run('autonomy_level_rule', autonomyLevelRulePayload(editLevel, { max_per_topic: cap }));
  };

  const onApplyCapDraft = (): void => {
    if (!editable || ruleSaving) return;
    const s: string = capDraft.trim();
    if (!/^\d+$/u.test(s)) {
      setRuleErr(`单话题上限请填 ${capRange[0]} 到 ${capRange[1]} 之间的整数`);
      return;
    }
    const n: number = Number.parseInt(s, 10);
    if (n < capRange[0] || n > capRange[1]) {
      setRuleErr(`单话题上限请填 ${capRange[0]} 到 ${capRange[1]} 之间的整数`);
      return;
    }
    onSaveCap(n);
  };

  const onSaveHours = (hours: number): void => {
    if (!editable || ruleSaving || editLevel !== 'trust' || hours === (editRule.max_hours ?? 4)) return;
    setRuleErr('');
    void ops.run('autonomy_level_rule', autonomyLevelRulePayload('trust', { max_hours: hours }));
  };

  const onApplyHoursDraft = (): void => {
    if (!editable || ruleSaving || editLevel !== 'trust') return;
    const s: string = hoursDraft.trim();
    if (!/^\d+$/u.test(s)) {
      setRuleErr(`连续时长熔断请填 ${hoursRange[0]} 到 ${hoursRange[1]} 之间的整数小时`);
      return;
    }
    const n: number = Number.parseInt(s, 10);
    if (n < hoursRange[0] || n > hoursRange[1]) {
      setRuleErr(`连续时长熔断请填 ${hoursRange[0]} 到 ${hoursRange[1]} 之间的整数小时`);
      return;
    }
    onSaveHours(n);
  };

  // 超时提醒
  const remindEditable: boolean = !state.waitRemindRow || state.waitRemindRow.editable;
  const shownRemindOn: boolean = state.waitRemindMinutes > 0;
  const remindIsPreset: boolean = (WAIT_REMIND_PRESETS as readonly number[]).includes(state.waitRemindMinutes);
  const showRemindCustom: boolean = shownRemindOn && (remindCustomOpen || !remindIsPreset);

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

  // 顶部单行轻状态条文案（克制陈述，不与正文复读；仅只托勾选且无勾选项时开临时窗才走提醒态，已有勾选项时正常激活）
  const allowlistTempBlocked: boolean = v2.heroKind === 'allowlist' && v2.allowlistEmpty && v2.tempActive && !v2.paused;
  const scopeSummaryText: string = v2.scopeMode === 'allowlist'
    ? (v2.pickedCount > 0 ? `仅托已勾选 ${v2.pickedCount} 项` : '只托勾选')
    : '全托排除';
  const stripToneClass: string = v2.paused
    ? 'is-paused'
    : allowlistTempBlocked
      ? 'is-warn'
      : v2.tempActive
        ? 'is-active'
        : v2.heroKind === 'schedule'
          ? 'is-schedule'
          : v2.allowlistEmpty
            ? 'is-idle'
            : v2.enabledSchedules.length > 0
              ? 'is-standby'
              : 'is-idle';

  const stripTitle: string = v2.paused
    ? (v2.pausedIndefinite ? '已全部暂停 · 直到手动恢复' : `已全部暂停 · 至 ${v2.pausedUntilClock}`)
    : allowlistTempBlocked
      ? '临时窗已开，只托勾选下暂不推进'
      : v2.tempActive && v2.tempWindow
        ? `临时托管中 · ${v2.tempWindow.label || '忙碌托管'}`
        : v2.heroKind === 'schedule'
          ? `周期托管中 · ${v2.nowLabel}`
          : v2.allowlistEmpty
            ? '未生效 · 当前范围为只托勾选'
            : v2.enabledSchedules.length > 0
              ? (v2.nextStartText
                ? `待命中 · 下次 ${v2.nextStartText} 按${v2.defaultLevelLabel}推进`
                : `待命中 · 已启 ${v2.enabledSchedules.length} 条周期时段`)
              : '当前严格手动 · 未开启周期时段';

  const stripSub: string = v2.paused
    ? '所有周期时段与临时窗已冻结，待答卡倒计时已撤销'
    : allowlistTempBlocked
      ? `「${v2.tempWindow?.label || '忙碌托管'}」至 ${v2.tempUntilClock}（${v2.heroBadgeLevelLabel}档）· 切到「全托排除」后立即按此窗推进`
      : v2.tempActive
        ? `到 ${v2.tempUntilClock} 结束 · 等 ${v2.tempWaitMinutes} 分 · 单话题上限 ${v2.tempMaxPerTopic} 次${v2.scopeMode === 'allowlist' ? ` · ${scopeSummaryText}` : ''}${v2.tempExtendCapped ? ' · 已达 12 小时延长上限' : ''}`
        : v2.heroKind === 'schedule'
          ? `至 ${v2.nowUntilClock} · 等 ${v2.nowWaitMinutes} 分 · 单话题上限 ${v2.nowMaxPerTopic} 次 · ${scopeSummaryText}`
          : v2.allowlistEmpty
            ? '尚未勾选专项或话题，暂不自动推进；可在下方切回「全托排除」立刻生效'
            : `${scopeSummaryText} · 五类高危永远等你定`;

  const stripClock: string = v2.tempActive ? v2.tempClockHms : '';
  const tempProgressPct: number = v2.tempActive ? busyProgressPercent(v2.tempLeftSec, v2.tempTotalSec) : 0;

  const defaultRule = v2.levels[v2.defaultLevel];
  const defaultLevelDesc: string = v2.defaultLevel === 'light'
    ? `只推单题纯常规确认，等 ${defaultRule.wait_minutes} 分钟后继续，单话题每窗最多 ${defaultRule.max_per_topic} 次`
    : `常规低风险单选，等 ${defaultRule.wait_minutes} 分钟后按推荐继续，单话题每窗最多 ${defaultRule.max_per_topic} 次`;

  const defaultLevelItems: SegmentedItem<string>[] = useMemo(
    () => [
      { value: 'light', label: '轻度' },
      { value: 'standard', label: '标准' },
    ],
    [],
  );

  const editLevelItems: SegmentedItem<string>[] = useMemo(
    () => AUTONOMY_LEVELS.map((lv) => ({ value: lv, label: LEVEL_LABEL[lv] })),
    [],
  );

  const scopeModeItems: SegmentedItem<string>[] = useMemo(
    () => [
      { value: 'all_except', label: '全托排除' },
      { value: 'allowlist', label: '只托勾选' },
    ],
    [],
  );

  const tempLevelItems = useMemo(
    () => [
      { value: 'default', label: `跟随默认（${v2.defaultLevelLabel}）` },
      { value: 'light', label: '轻度' },
      { value: 'standard', label: '标准' },
      { value: 'trust', label: '信任' },
    ],
    [v2.defaultLevelLabel],
  );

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

  const hasNotifySection: boolean = Boolean(state.quietRow || state.digestRow || state.waitRemindRow);

  return (
    <div className="aut-page aut-v2 aut-paper" data-testid="settings-autonomy-page" data-autonomy-version="v2">
      {/* 顶部单行轻状态条 + 2 个主动作（取代 150px 阴影 Hero 与右吸顶 KPI 镜像） */}
      <section
        className={`aut-strip ${stripToneClass}`}
        aria-label="托管当前态势与快捷控制"
        data-testid="autonomy-focus-card"
        data-hero-kind={v2.heroKind}
        data-mode={state.mode}
      >
        <div className="aut-strip-row">
          <div className="aut-strip-l">
            <i className="aut-strip-dot" aria-hidden="true" />
            <div className="aut-strip-txt">
              <div className="aut-strip-title" data-testid="autonomy-focus-label">
                <span data-testid={allowlistTempBlocked ? 'autonomy-hero-allowlist-warn' : undefined}>{stripTitle}</span>
                {!allowlistTempBlocked && !v2.paused && (v2.tempActive || v2.heroKind === 'schedule') ? (
                  <Badge
                    tone={v2.heroBadgeLevel === 'trust' ? 'warn' : 'brand'}
                    className="aut-lvl-tag"
                    data-testid="autonomy-hero-level-badge"
                  >
                    {v2.heroBadgeLevelLabel}档
                  </Badge>
                ) : null}
                {stripClock ? (
                  <span className="aut-strip-clock" data-testid="autonomy-busy-clock">{stripClock}</span>
                ) : null}
              </div>
              <div className="aut-strip-sub" data-testid="autonomy-busy-meta">{stripSub}</div>
            </div>
          </div>

          {editable ? (
            <div className="aut-strip-r" data-testid="autonomy-hero-actions">
              {v2.paused ? (
                <>
                  <Button
                    type="button"
                    variant="solid"
                    size="md"
                    data-testid="autonomy-resume-all"
                    disabled={heroSaving}
                    onClick={() => void ops.run('autonomy_hero', autonomyResumePayload())}
                  >
                    <Play aria-hidden="true" />
                    <span>{heroSaving ? '恢复中…' : '恢复托管'}</span>
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    data-testid="autonomy-open-temp-dialog"
                    disabled={heroSaving}
                    onClick={() => { setTempDialogInitLevel(null); setTempDialogOpen(true); }}
                  >
                    <Clock aria-hidden="true" />
                    <span>开临时窗</span>
                  </Button>
                </>
              ) : allowlistTempBlocked ? (
                <>
                  <Button
                    type="button"
                    variant="solid"
                    size="md"
                    data-testid="autonomy-hero-switch-allexcept"
                    disabled={scopeSaving || heroSaving}
                    onClick={() => void ops.run('autonomy_scope', autonomyScopePayload({ default_mode: 'all_except' }))}
                  >
                    {scopeSaving ? '切换中…' : '切到全托排除'}
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    className="aut-btn-stop"
                    data-testid="autonomy-busy-stop"
                    disabled={heroSaving || scopeSaving}
                    onClick={() => void ops.run('autonomy_hero', autonomyTempEndPayload())}
                  >
                    提前结束
                  </Button>
                </>
              ) : v2.tempActive ? (
                <>
                  <div className="aut-hero-lvl-pick">
                    <Select
                      value={v2.tempWindow?.level ?? 'default'}
                      items={tempLevelItems}
                      disabled={heroSaving}
                      onValueChange={requestTempLevelChange}
                    >
                      <SelectTrigger
                        className="aut-hero-lvl-trigger"
                        aria-label="切换当前临时窗档位"
                        data-testid="autonomy-temp-level-select"
                      />
                      <SelectContent>
                        {tempLevelItems.map((it) => (
                          <SelectItem key={it.value} value={it.value}>{it.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    className="aut-btn-ext"
                    data-testid="autonomy-busy-extend"
                    data-capped={v2.tempExtendCapped ? 'true' : undefined}
                    disabled={heroSaving || v2.tempExtendCapped}
                    title={
                      v2.tempExtendCapped
                        ? '临时窗最多开到现在起 12 小时，已达上限'
                        : '把临时窗结束时间顺延 1 小时（最多到此刻起 12 小时）'
                    }
                    onClick={() => void ops.run('autonomy_hero', autonomyTempExtendPayload())}
                  >
                    +1 小时
                  </Button>
                  <Button
                    type="button"
                    variant="solid"
                    size="md"
                    className="aut-btn-stop"
                    data-testid="autonomy-busy-stop"
                    disabled={heroSaving}
                    onClick={() => void ops.run('autonomy_hero', autonomyTempEndPayload())}
                  >
                    提前结束
                  </Button>
                  <PausePopover
                    disabled={heroSaving}
                    onPick={(span) => void ops.run('autonomy_hero', autonomyPausePayload(span))}
                  />
                </>
              ) : (
                <>
                  <TempWindowPopover
                    defaultLevelLabel={v2.defaultLevelLabel}
                    disabled={heroSaving}
                    onStart={requestTempStart}
                    onOpenCustom={(initLv) => { setTempDialogInitLevel(initLv); setTempDialogOpen(true); }}
                  />
                  <PausePopover
                    disabled={heroSaving}
                    onPick={(span) => void ops.run('autonomy_hero', autonomyPausePayload(span))}
                  />
                </>
              )}
            </div>
          ) : (
            <span className="aut-ro-note">当前只读</span>
          )}
        </div>

        {v2.tempActive && !v2.paused && !allowlistTempBlocked ? (
          <div className="aut-strip-track" aria-hidden="true">
            <div className="aut-strip-fill" style={{ width: `${tempProgressPct}%` }} />
          </div>
        ) : null}
      </section>
      <Receipt s={heroOp} />
      {allowlistTempBlocked && scopeOp?.phase === 'failed' ? <Receipt s={scopeOp} /> : null}

      {/* 分组 1：托管规则（复刻通用/模型页原生通纸列表） */}
      <section className="st-sec" aria-labelledby="aut-sec-rules" data-testid="autonomy-level-panel">
        <div className="st-sec-head">
          <h3 className="st-h" id="aut-sec-rules">托管规则</h3>
        </div>
        <div className="st-list st-card">
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-l">默认推进程度</div>
              <div className="st-item-d">
                <span>{defaultLevelDesc}</span>
                <button
                  type="button"
                  className="aut-inline-link ui-hit"
                  aria-expanded={levelDetailOpen}
                  data-testid="autonomy-level-detail-toggle"
                  onClick={() => setLevelDetailOpen((cur) => !cur)}
                >
                  {levelDetailOpen ? '收起微调' : '微调参数'}
                </button>
              </div>
              <Receipt s={levelOp} />
            </div>
            <div className="st-item-c">
              {editable ? (
                <Segmented
                  size="sm"
                  label="默认推进程度"
                  value={v2.defaultLevel}
                  items={defaultLevelItems}
                  className="aut-seg"
                  data-testid="autonomy-default-level-seg"
                  onValueChange={(val: string) => {
                    if (levelSaving) return;
                    const lv = val === 'light' ? 'light' : 'standard';
                    if (lv === v2.defaultLevel) return;
                    setEditLevel(lv);
                    void ops.run('autonomy_level', autonomyDefaultLevelPayload(lv));
                  }}
                />
              ) : (
                <span className="st-one">{v2.defaultLevelLabel}</span>
              )}
            </div>
          </div>

          <Collapsible open={levelDetailOpen}>
            <CollapsiblePanel>
              <div className="aut-param-fold" data-testid="autonomy-level-detail">
                <div className="aut-param-head">
                  <div>
                    <div className="aut-row-t">各档等待时长与放行细项</div>
                    <div className="aut-row-d">信任档仅在临时窗二次确认后开启</div>
                  </div>
                  <Segmented
                    size="sm"
                    label="选择要调整参数的档位"
                    value={editLevel}
                    items={editLevelItems}
                    className="aut-seg"
                    data-testid="autonomy-rule-level-seg"
                    onValueChange={(val: string) => setEditLevel(val as AutonomyLevel)}
                  />
                </div>

                <div className="aut-fine-row">
                  <div className="aut-row-l">
                    <div className="aut-row-t">{LEVEL_LABEL[editLevel]}档 · 无人回复等待</div>
                    <div className="aut-row-d">可设 {waitRange[0]}–{waitRange[1]} 分钟，改完后正在倒计时的卡从此刻重算</div>
                  </div>
                  <div className="aut-rule-ctl">
                    <div className="aut-chip-row is-compact">
                      {LEVEL_WAIT_PRESETS[editLevel].map((m) => (
                        <button
                          key={m}
                          type="button"
                          disabled={!editable || ruleSaving}
                          className={`aut-chip-btn is-sm${editRule.wait_minutes === m ? ' is-on' : ''}`}
                          data-testid={`autonomy-rule-wait-${m}`}
                          onClick={() => onSaveWait(m)}
                        >
                          {m} 分
                        </button>
                      ))}
                    </div>
                    {editable ? (
                      <div className="aut-inline-num">
                        <Input
                          type="text"
                          inputMode="numeric"
                          value={waitDraft}
                          maxLength={3}
                          disabled={ruleSaving}
                          className="aut-min-inp w-[72px] shrink-0"
                          aria-label={`${LEVEL_LABEL[editLevel]}档等待分钟数`}
                          data-testid="autonomy-rule-wait-input"
                          onChange={(e) => { setWaitDraft(e.target.value); if (ruleErr) setRuleErr(''); }}
                          onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) onApplyWaitDraft(); }}
                        />
                        <Button type="button" variant="secondary" size="sm" disabled={ruleSaving} data-testid="autonomy-rule-wait-apply" onClick={onApplyWaitDraft}>
                          保存
                        </Button>
                      </div>
                    ) : null}
                  </div>
                </div>

                <div className="aut-fine-row">
                  <div className="aut-row-l">
                    <div className="aut-row-t">{LEVEL_LABEL[editLevel]}档 · 单话题每窗次数上限</div>
                    <div className="aut-row-d">
                      {editLevel === 'light'
                        ? '轻度档固定每窗最多 1 次'
                        : `可设 ${capRange[0]}–${capRange[1]} 次（超 12 小时窗口按最近 12 小时滚动计次）`}
                    </div>
                  </div>
                  <div className="aut-rule-ctl">
                    {editLevel === 'light' ? (
                      <span className="aut-lock-badge">固定 1 次 / 窗</span>
                    ) : (
                      <>
                        <div className="aut-chip-row is-compact">
                          {LEVEL_CAP_PRESETS[editLevel].map((c) => (
                            <button
                              key={c}
                              type="button"
                              disabled={!editable || ruleSaving}
                              className={`aut-chip-btn is-sm${editRule.max_per_topic === c ? ' is-on' : ''}`}
                              data-testid={`autonomy-rule-cap-${c}`}
                              onClick={() => onSaveCap(c)}
                            >
                              {c} 次
                            </button>
                          ))}
                        </div>
                        {editLevel === 'trust' && editable ? (
                          <div className="aut-inline-num">
                            <Input
                              type="text"
                              inputMode="numeric"
                              value={capDraft}
                              maxLength={2}
                              disabled={ruleSaving}
                              className="aut-min-inp w-[72px] shrink-0"
                              aria-label="信任档单话题上限"
                              data-testid="autonomy-rule-cap-input"
                              onChange={(e) => { setCapDraft(e.target.value); if (ruleErr) setRuleErr(''); }}
                              onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) onApplyCapDraft(); }}
                            />
                            <Button type="button" variant="secondary" size="sm" disabled={ruleSaving} onClick={onApplyCapDraft}>
                              保存
                            </Button>
                          </div>
                        ) : null}
                      </>
                    )}
                  </div>
                </div>

                {editLevel === 'trust' ? (
                  <div className="aut-fine-row" data-testid="autonomy-rule-max-hours-row">
                    <div className="aut-row-l">
                      <div className="aut-row-t">信任档 · 单话题连续托管时长熔断</div>
                      <div className="aut-row-d">
                        自上次亲自答卡起，连续自动推进满 {editRule.max_hours ?? 4} 小时自动熔断（可设 {hoursRange[0]}–{hoursRange[1]} 小时）
                      </div>
                    </div>
                    <div className="aut-rule-ctl">
                      <div className="aut-chip-row is-compact">
                        {TRUST_HOURS_PRESETS.map((h) => (
                          <button
                            key={h}
                            type="button"
                            disabled={!editable || ruleSaving}
                            className={`aut-chip-btn is-sm${(editRule.max_hours ?? 4) === h ? ' is-on' : ''}`}
                            data-testid={`autonomy-rule-hours-${h}`}
                            onClick={() => onSaveHours(h)}
                          >
                            {h} 小时
                          </button>
                        ))}
                      </div>
                      {editable ? (
                        <div className="aut-inline-num">
                          <Input
                            type="text"
                            inputMode="numeric"
                            value={hoursDraft}
                            maxLength={2}
                            disabled={ruleSaving}
                            className="aut-min-inp w-[72px] shrink-0"
                            aria-label="信任档连续熔断小时数"
                            data-testid="autonomy-rule-hours-input"
                            onChange={(e) => { setHoursDraft(e.target.value); if (ruleErr) setRuleErr(''); }}
                            onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) onApplyHoursDraft(); }}
                          />
                          <Button type="button" variant="secondary" size="sm" disabled={ruleSaving} onClick={onApplyHoursDraft}>
                            保存
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                <div className="aut-fine-row has-sw">
                  <div className="aut-row-l">
                    <div className="aut-row-t">多题常规卡（2–4 道非高危单选且均有唯一推荐）</div>
                    <div className="aut-row-d">
                      {editLevel === 'light' ? '轻度档仅推单题，不可开启' : '全部子题都非高危、不改目标与范围时才放行'}
                    </div>
                  </div>
                  {editLevel === 'light' ? (
                    <span className="aut-lock-badge">轻度关闭</span>
                  ) : (
                    <Switch
                      checked={editRule.allow_multi_q}
                      disabled={!editable || ruleSaving}
                      aria-label={`${LEVEL_LABEL[editLevel]}档放行多题常规卡`}
                      data-testid="autonomy-rule-multi-switch"
                      onCheckedChange={(next: boolean) => {
                        void ops.run('autonomy_level_rule', autonomyLevelRulePayload(editLevel, { allow_multi_q: next }));
                      }}
                    />
                  )}
                </div>

                <div className="aut-fine-row has-sw">
                  <div className="aut-row-l">
                    <div className="aut-row-t">卡住求助但有安全退路</div>
                    <div className="aut-row-d">
                      {editLevel === 'light' ? '轻度档不处理卡点题，不可开启' : '仅放行带无副作用退路推荐、且通过全部高危复检的题'}
                    </div>
                  </div>
                  {editLevel === 'light' ? (
                    <span className="aut-lock-badge">轻度关闭</span>
                  ) : (
                    <Switch
                      checked={editRule.allow_blocked}
                      disabled={!editable || ruleSaving}
                      aria-label={`${LEVEL_LABEL[editLevel]}档放行卡点安全退路`}
                      data-testid="autonomy-rule-blocked-switch"
                      onCheckedChange={(next: boolean) => {
                        void ops.run('autonomy_level_rule', autonomyLevelRulePayload(editLevel, { allow_blocked: next }));
                      }}
                    />
                  )}
                </div>

                {ruleErr ? <div className="aut-field-err" role="alert">{ruleErr}</div> : null}
                <Receipt s={ruleOp} />
              </div>
            </CollapsiblePanel>
          </Collapsible>

          {/* 托管范围：全托排除 / 只托勾选，预留左细线缩进子列表样式位承接二期专项/话题范围覆盖 */}
          <div className="aut-scope-wrap" data-testid="autonomy-scope-panel">
            <div className="st-item">
              <div className="st-item-t">
                <div className="st-item-l">托管范围</div>
                <div className="st-item-d">
                  {v2.scopeMode === 'all_except'
                    ? '覆盖全部普通私聊话题；管家、负责人、代答与直答永久排除'
                    : '仅对已勾选的专项或话题生效；其余话题始终等你确认'}
                </div>
                <Receipt s={scopeOp} />
              </div>
              <div className="st-item-c">
                {editable ? (
                  <Segmented
                    size="sm"
                    label="全局托管范围模式"
                    value={v2.scopeMode}
                    items={scopeModeItems}
                    className="aut-seg"
                    data-testid="autonomy-scope-mode-seg"
                    onValueChange={(val: string) => {
                      if (scopeSaving) return;
                      const nextMode: AutonomyScopeMode = val === 'all_except' ? 'all_except' : 'allowlist';
                      if (nextMode === v2.scopeMode) return;
                      void ops.run('autonomy_scope', autonomyScopePayload({ default_mode: nextMode }));
                    }}
                  />
                ) : (
                  <Badge tone="neutral" className="aut-lvl-tag">
                    {v2.scopeMode === 'all_except' ? '全托排除' : '只托勾选'}
                  </Badge>
                )}
              </div>
            </div>

            {v2.scopeMode === 'allowlist' ? (
              <div className="aut-scope-sub" data-testid="autonomy-allowlist-notice">
                <div className="aut-scope-empty">
                  <span>
                    {v2.allowlistEmpty
                      ? '当前为「只托勾选」，尚未勾选专项或话题，暂不自动推进。'
                      : `当前为「只托勾选」，已勾选 ${v2.pickedCount} 项专项或话题会照常按时段推进。`}
                  </span>
                  {v2.allowlistEmpty && editable ? (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      data-testid="autonomy-scope-switch-allexcept"
                      disabled={scopeSaving}
                      onClick={() => void ops.run('autonomy_scope', autonomyScopePayload({ default_mode: 'all_except' }))}
                    >
                      切到全托排除并启用
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : null}
          </div>
        </div>
      </section>

      {/* 分组 2：周期生效时段 */}
      <AutonomySchedulePanel state={state} v2={v2} editable={editable} ops={ops} />

      {/* 分组 3：通知与等待（彻底与托管时段拆开） */}
      {hasNotifySection ? (
        <section className="st-sec" aria-labelledby="aut-sec-notify" data-testid="autonomy-notify-section">
          <div className="st-sec-head">
            <h3 className="st-h" id="aut-sec-notify">通知与等待</h3>
          </div>
          <div className="st-list st-card">
            {state.quietRow ? (
              <div className="st-item" data-testid="autonomy-quiet-row">
                <div className="st-item-t">
                  <div className="st-item-l">夜间免打扰</div>
                  <div className="st-item-d">只静默告警、汇总与超时提醒，不影响上方托管时段</div>
                </div>
                <div className="st-item-c">
                  <InlineTimeSelect
                    row={state.quietRow}
                    ops={ops}
                    ariaLabel="夜间免打扰"
                    testId="autonomy-quiet-select"
                  />
                </div>
              </div>
            ) : null}

            {state.digestRow ? (
              <div className="st-item" data-testid="autonomy-digest-row">
                <div className="st-item-t">
                  <div className="st-item-l">早晚汇总</div>
                  <div className="st-item-d">每天按点发工作汇总，含当日自动推进账单</div>
                </div>
                <div className="st-item-c">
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
                <div className="st-item aut-keep-row">
                  <div className="st-item-t">
                    <div className="st-item-l">超时提醒</div>
                    <div className="st-item-d">
                      {shownRemindOn
                        ? `未开启托管的问题卡超过 ${state.waitRemindMinutes} 分钟未回时在飞书提醒一次（免打扰内不发）`
                        : '未开启托管的问题卡久未回复时在飞书提醒一次（免打扰内不发）'}
                    </div>
                    <Receipt s={remindOp} />
                  </div>
                  <div className="st-item-c">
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
                    <div className="aut-scope-sub">
                      <div className="st-item aut-sub-item">
                        <div className="st-item-t">
                          <div className="st-item-l">等待时长</div>
                          <div className="st-item-d">仅对开启后新超时的待答卡生效，旧卡不补发</div>
                          {showRemindCustom && remindEditable ? (
                            <div className="aut-custom-min">
                              <Input
                                type="text"
                                inputMode="numeric"
                                value={remindDraft}
                                maxLength={3}
                                disabled={remindSaving}
                                className="aut-min-inp w-[72px] shrink-0"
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
                        <div className="st-item-c">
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
        </section>
      ) : null}

      {/* 页尾低频高级选项（默认折叠） */}
      <div className="aut-fold-foot" data-testid="autonomy-advanced-section">
        <button
          type="button"
          className={`aut-fold-trigger${advOpen ? ' is-open' : ''}`}
          aria-expanded={advOpen}
          data-testid="autonomy-advanced-toggle"
          onClick={() => setAdvOpen((cur) => !cur)}
        >
          <ChevronRight aria-hidden="true" />
          <span>高级选项（旧问题卡补标与优先级说明）</span>
        </button>
        <Collapsible open={advOpen}>
          <CollapsiblePanel>
            <div className="st-list st-card aut-fold-list">
              <div className="st-item" data-testid="autonomy-retro-row">
                <div className="st-item-t">
                  <div className="st-item-l">开窗时对已在等你的旧问题卡</div>
                  <div className="st-item-d">
                    {v2.retroactiveStamp
                      ? '开临时窗或进入周期时段时，为已在等的合规旧卡从此刻起算完整等待（不会秒答）'
                      : '只对开窗后新发出的问题卡生效，此前已在等的旧卡始终等你确认'}
                  </div>
                  <Receipt s={retroOp} />
                </div>
                <div className="st-item-c">
                  {editable ? (
                    <Segmented
                      size="sm"
                      label="旧待答卡补标方式"
                      value={v2.retroactiveStamp ? 'recalc' : 'new_only'}
                      items={retroItems}
                      className="aut-seg"
                      data-testid="autonomy-retro-seg"
                      onValueChange={(val: string) => {
                        if (retroSaving) return;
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
              <div className="st-item">
                <div className="st-item-t">
                  <div className="st-item-l">覆盖优先级与保守合并</div>
                  <div className="st-item-d">
                    系统排除（管家、负责人、代答、直答）› 单卡「先等我」› 话题与专项单设 › 全局范围；多时段重叠时始终取更保守档位与更长等待。
                  </div>
                </div>
              </div>
            </div>
          </CollapsiblePanel>
        </Collapsible>
      </div>

      {/* 弹窗：自定义临时窗 + 信任档二次确认 */}
      <TempWindowDialog
        open={tempDialogOpen}
        defaultLevel={v2.defaultLevel}
        trustRule={v2.levels.trust}
        initialLevel={tempDialogInitLevel}
        busy={heroSaving}
        onClose={() => setTempDialogOpen(false)}
        onSubmit={(req) => {
          setTempDialogOpen(false);
          requestTempStart(req);
        }}
      />

      <TrustConfirmDialog
        open={pendingTrust !== null}
        actionLabel={pendingTrust?.actionLabel ?? ''}
        trustRule={v2.levels.trust}
        busy={heroSaving}
        onCancel={() => setPendingTrust(null)}
        onConfirm={confirmTrustAction}
      />
    </div>
  );
};

export const AutonomyTab: React.FC<{
  config?: SettingsConfigPage;
  ops: Ops;
}> = ({ config, ops }) => {
  const hasLiveClock: boolean = Boolean(
    config?.autonomy_v2?.temp_window
    || (config?.autonomy_v2 && config.autonomy_v2.paused_until > 0)
    || config?.autonomy?.mode === 'busy',
  );
  const now: number = useTick(hasLiveClock ? 1000 : 30000);
  const state: AutonomyViewState = resolveAutonomyState(config, now);

  if (!state.v2Supported || !state.v2) {
    return <AutonomyLegacyTab state={state} now={now} ops={ops} />;
  }
  return <AutonomyV2Paper state={state} v2={state.v2} ops={ops} />;
};
