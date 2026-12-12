/** 设置页「托管与等待」页签（方案 A · 值班仪表盘）：
 *  顶部通栏实时态势速启与全部暂停带 + 下方左主栏（三档程度与参数、24 小时三轨时间轴与周期时段、独立免打扰与补标、一期范围说明）
 *  与右吸顶栏（此刻生效一览 KPI + 近 7 天自动推进账本）；后端未下发 autonomy_v2 时平滑回退旧视图。 */
import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  ChevronDown,
  Clock,
  Lock,
  PauseCircle,
  Play,
  SlidersHorizontal,
  Zap,
} from 'lucide-react';
import type {
  AutonomyLevel,
  AutonomyRecentItem,
  AutonomyScopeMode,
  SettingsConfigPage,
} from '@shared/api.interface';
import { Badge, TopicTag } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { Input, Switch } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Segmented, type SegmentedItem } from '@/components/ui/tabs';
import { AutoControlActions } from '../AutoControlActions';
import { Receipt, type Ops } from '../settingsOps';
import { useTick } from '../ui';
import {
  AUTONOMY_LEVELS,
  AUTONOMY_LEVEL_META,
  BUSY_SPAN_CHOICES,
  LEVEL_LABEL,
  PAUSE_SPAN_CHOICES,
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
  formatRelativeRecent,
  recentSummary,
  resolveAutonomyState,
  validateWaitMinutes,
  type AutonomyPauseSpan,
  type AutonomyV2State,
  type AutonomyViewState,
} from '../autonomy';
import { TempWindowDialog, TrustConfirmDialog, type TempWindowSubmit } from './AutonomyDialogs';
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

const LEDGER_PREVIEW_COUNT = 5;

const recentStateTone = (state: AutonomyRecentItem['state']): 'brand' | 'ok' | 'warn' | 'err' | 'neutral' => {
  if (state === 'running') return 'brand';
  if (state === 'done') return 'ok';
  if (state === 'failed') return 'err';
  if (state === 'stopped' || state === 'overridden') return 'warn';
  return 'neutral';
};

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
            <PauseCircle aria-hidden="true" />
            <span>全部暂停</span>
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

/** 方案 A · 值班仪表盘主体（v101 config.autonomy_v2） */
const AutonomyV2Dashboard: React.FC<{
  state: AutonomyViewState;
  v2: AutonomyV2State;
  now: number;
  ops: Ops;
}> = ({ state, v2, now, ops }) => {
  const editable: boolean = !state.modeRow || state.modeRow.editable;
  const heroOp = ops.st.autonomy_hero;
  const heroSaving: boolean = heroOp?.phase === 'saving';
  const levelOp = ops.st.autonomy_level;
  const levelSaving: boolean = levelOp?.phase === 'saving';
  const ruleOp = ops.st.autonomy_level_rule;
  const ruleSaving: boolean = ruleOp?.phase === 'saving';
  const scopeOp = ops.st.autonomy_scope;
  const scopeSaving: boolean = scopeOp?.phase === 'saving';

  // 顶部快捷开临时窗的本次档位选择（默认跟随全局默认档）
  const [quickLevel, setQuickLevel] = useState<AutonomyLevel | null>(null);
  const [tempDialogOpen, setTempDialogOpen] = useState<boolean>(false);
  const [tempDialogInitLevel, setTempDialogInitLevel] = useState<AutonomyLevel | null>(null);
  const [pendingTrust, setPendingTrust] = useState<PendingTrustAction | null>(null);

  // 推进程度详情与参数微调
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

  useEffect(() => {
    setWaitDraft(String(editRule.wait_minutes));
    setCapDraft(String(editRule.max_per_topic));
    setHoursDraft(String(editRule.max_hours ?? 4));
    setRuleErr('');
  }, [editLevel, editRule.wait_minutes, editRule.max_per_topic, editRule.max_hours]);

  // 近期账本展开全部
  const [ledgerExpanded, setLedgerExpanded] = useState<boolean>(false);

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

  // Hero 文案与态势推导
  const fallbackDesc: string = v2.enabledSchedules.length > 0
    ? `到期后按周期规则运行（已启 ${v2.enabledSchedules.length} 条时段）`
    : '到期后回到严格手动';
  const heroToneClass: string = v2.paused
    ? 'state-paused'
    : v2.tempActive
      ? 'state-temp'
      : v2.heroKind === 'schedule'
        ? 'state-schedule'
        : 'state-idle';

  const heroPillText: string = v2.paused
    ? '已全部暂停'
    : v2.tempActive && v2.tempWindow
      ? `临时窗 · ${v2.tempWindow.label || '忙碌托管'}`
      : v2.heroKind === 'schedule'
        ? `周期时段生效中 · ${v2.nowLabel}`
        : v2.scopeMode === 'allowlist'
          ? '只托勾选（暂不自动推进）'
          : v2.enabledSchedules.length > 0
            ? `周期托管待命中（${v2.enabledSchedules.length} 条时段）`
            : '当前严格手动';

  const heroSummary: string = v2.paused
    ? '全部周期时段与临时窗已冻结，所有待答问题卡均等你本人确认'
    : v2.tempActive
      ? `按「${v2.tempLevelLabel}」推进，无人回复等 ${v2.tempWaitMinutes} 分钟 · 单话题上限 ${v2.tempMaxPerTopic} 次${v2.tempLevel === 'trust' ? ` · 连续 ${v2.levels.trust.max_hours ?? 4} 小时熔断` : ''}`
      : v2.heroKind === 'schedule'
        ? `按「${v2.nowLevelLabel}」推进，无人回复等 ${v2.nowWaitMinutes} 分钟 · 单话题上限 ${v2.nowMaxPerTopic} 次`
        : v2.scopeMode === 'allowlist'
          ? '当前范围是「只托勾选」，一期尚未提供按专项或话题勾选清单，暂不会自动推进'
          : v2.enabledSchedules.length > 0
            ? `已启用「${v2.enabledSchedules.map((s) => s.label).join('、')}」，默认「${v2.defaultLevelLabel}」档`
            : '未启用周期时段与临时窗，全部问题卡一律等你本人处理';

  const heroClock: string = v2.paused
    ? (v2.pausedIndefinite ? '已暂停' : `至 ${v2.pausedUntilClock}`)
    : v2.tempActive
      ? v2.tempClockHms
      : v2.heroKind === 'schedule'
        ? `至 ${v2.nowUntilClock}`
        : v2.scopeMode === 'allowlist'
          ? '暂不触发'
          : v2.nextStartText
            ? `下一窗 ${v2.nextStartText}`
            : '严格手动';

  const heroMeta: string = v2.paused
    ? (v2.pausedIndefinite
      ? '已撤销待答卡倒计时；点右侧「恢复托管」可立刻按原规则恢复'
      : `到 ${v2.pausedUntilClock} 自动恢复；也可点右侧提前恢复`)
    : v2.tempActive
      ? `到 ${v2.tempUntilClock} ${fallbackDesc}${v2.tempExtendCapped ? ' · 已达 12 小时延长上限' : ''}`
      : v2.heroKind === 'schedule'
        ? `当前时段将于 ${v2.nowUntilClock} 结束；如需覆盖档位或时长可随时开启临时窗`
        : v2.scopeMode === 'allowlist'
          ? '如需立刻启用周期时段或临时窗，请切到「全托排除」'
          : `默认等 ${v2.levels[v2.defaultLevel].wait_minutes} 分钟 · 单话题上限 ${v2.levels[v2.defaultLevel].max_per_topic} 次 · 随时可开临时窗`;

  const tempProgressPct: number = v2.tempActive
    ? busyProgressPercent(v2.tempLeftSec, v2.tempTotalSec)
    : 0;

  const tempLevelItems = useMemo(
    () => [
      { value: 'default', label: `跟随默认（${v2.defaultLevelLabel}）` },
      { value: 'light', label: '轻度' },
      { value: 'standard', label: '标准' },
      { value: 'trust', label: '信任' },
    ],
    [v2.defaultLevelLabel],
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

  // 右栏：此刻生效一览
  const liveBadge: { tone: 'ok' | 'warn' | 'err' | 'brand' | 'neutral'; label: string } = v2.paused
    ? { tone: 'err', label: '已全部暂停' }
    : v2.scopeMode === 'allowlist'
      ? { tone: 'warn', label: '只托勾选未启用' }
      : v2.tempActive
        ? { tone: 'warn', label: '临时窗优先' }
        : v2.heroKind === 'schedule'
          ? { tone: 'brand', label: '周期生效中' }
          : v2.enabledSchedules.length > 0
            ? { tone: 'ok', label: '周期待命中' }
            : { tone: 'neutral', label: '严格手动' };

  const liveExplain: string = v2.paused
    ? '全局暂停已生效：哪怕仍在临时窗或周期时段内，也不会有任何问题卡被自动推进。'
    : v2.scopeMode === 'allowlist'
      ? '范围处于「只托勾选」，一期尚未开放按专项/话题勾选清单，当前不会自动推进；切到「全托排除」后立即按当前窗口生效。'
      : `当前按「全托排除」与「${v2.nowLevelLabel}」档运行，${v2.retroactiveStamp ? '开窗时对已在等的合规旧卡从此刻重算完整等待' : '仅对开窗后新发出的问题卡生效'}；五类高危与你明说要定的题一律拦截。`;

  // 右栏：近 7 天账本
  const recSum = useMemo(
    () => recentSummary(state.recent, state.recentTotal, now, state.recentSupported),
    [state.recent, state.recentTotal, now, state.recentSupported],
  );
  const shownLedger: readonly AutonomyRecentItem[] = ledgerExpanded
    ? state.recent
    : state.recent.slice(0, LEDGER_PREVIEW_COUNT);
  const hiddenLedgerCount: number = Math.max(0, state.recent.length - shownLedger.length);

  return (
    <div className="aut-page aut-v2" data-testid="settings-autonomy-page" data-autonomy-version="v2">
      {/* 顶部通栏实时态势与速启急停带 */}
      <section
        className={`aut-hero ${heroToneClass}`}
        aria-label="托管实时态势与速控"
        data-testid="autonomy-focus-card"
        data-hero-kind={v2.heroKind}
        data-mode={state.mode}
      >
        <div className="aut-hero-row">
          <div className="aut-hero-main">
            <div className="aut-hero-head">
              <span className={`aut-status-pill short ${heroToneClass}`} data-testid="autonomy-focus-label">
                <i className="aut-status-dot-sm" aria-hidden="true" />
                <span>{heroPillText}</span>
              </span>
              {!v2.paused && (v2.tempActive || v2.heroKind === 'schedule') ? (
                <Badge
                  tone={v2.heroBadgeLevel === 'trust' ? 'warn' : 'brand'}
                  className="aut-lvl-tag"
                  data-testid="autonomy-hero-level-badge"
                >
                  {v2.heroBadgeLevelLabel}档
                </Badge>
              ) : null}
              <span className="aut-hero-summary">{heroSummary}</span>
            </div>

            <div className="aut-hero-clock-row">
              <span className="aut-hero-clock" data-testid="autonomy-busy-clock">{heroClock}</span>
              <span className="aut-hero-meta" data-testid="autonomy-busy-meta">{heroMeta}</span>
            </div>
          </div>

          {editable ? (
            <div className="aut-hero-actions" data-testid="autonomy-hero-actions">
              {v2.paused ? (
                <>
                  <Button
                    type="button"
                    variant="brand"
                    size="md"
                    className="aut-hbtn"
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
                    className="aut-hbtn"
                    data-testid="autonomy-open-temp-dialog"
                    disabled={heroSaving}
                    onClick={() => { setTempDialogInitLevel(null); setTempDialogOpen(true); }}
                  >
                    <Clock aria-hidden="true" />
                    <span>开临时窗</span>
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
                    className="aut-hbtn aut-btn-ext"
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
                    variant="secondary"
                    size="md"
                    className="aut-hbtn aut-btn-stop"
                    data-testid="autonomy-busy-stop"
                    disabled={heroSaving}
                    onClick={() => void ops.run('autonomy_hero', autonomyTempEndPayload())}
                  >
                    提前结束
                  </Button>
                  <span className="aut-hero-div" aria-hidden="true" />
                  <PausePopover
                    disabled={heroSaving}
                    onPick={(span) => void ops.run('autonomy_hero', autonomyPausePayload(span))}
                  />
                </>
              ) : (
                <div className="aut-hero-quick-wrap">
                  <div className="aut-hero-quick-btns" role="group" aria-label="一键开启临时窗">
                    {BUSY_SPAN_CHOICES.map((c, idx) => (
                      <Button
                        key={c.v2Span}
                        type="button"
                        variant={idx === 0 ? 'solid' : 'secondary'}
                        size="md"
                        className={`aut-hbtn${idx === 0 ? ' is-pri' : ''}`}
                        data-testid={`autonomy-start-${c.option}`}
                        disabled={heroSaving}
                        title={c.desc}
                        onClick={() => requestTempStart({
                          span: c.v2Span,
                          level: quickLevel,
                          label: c.sceneLabel,
                        })}
                      >
                        {idx === 0 ? <Clock aria-hidden="true" /> : null}
                        <span>{c.sceneLabel}</span>
                      </Button>
                    ))}
                    <Button
                      type="button"
                      variant="secondary"
                      size="md"
                      className="aut-hbtn"
                      data-testid="autonomy-open-temp-dialog"
                      disabled={heroSaving}
                      onClick={() => { setTempDialogInitLevel(quickLevel); setTempDialogOpen(true); }}
                    >
                      <SlidersHorizontal aria-hidden="true" />
                      <span>自定义</span>
                    </Button>
                    <span className="aut-hero-div" aria-hidden="true" />
                    <PausePopover
                      disabled={heroSaving}
                      onPick={(span) => void ops.run('autonomy_hero', autonomyPausePayload(span))}
                    />
                  </div>
                  <div className="aut-hero-quick-lvl" role="radiogroup" aria-label="快捷开窗档位">
                    <span className="aut-quick-lvl-lbl">开窗档位：</span>
                    {([
                      { value: null, label: `默认（${v2.defaultLevelLabel}）` },
                      { value: 'light', label: '轻度' },
                      { value: 'standard', label: '标准' },
                      { value: 'trust', label: '信任' },
                    ] as const).map((opt) => (
                      <button
                        key={opt.value ?? 'default'}
                        type="button"
                        role="radio"
                        aria-checked={quickLevel === opt.value}
                        className={`aut-qlvl-btn${quickLevel === opt.value ? ' is-on' : ''}${opt.value === 'trust' ? ' is-warn' : ''}`}
                        data-testid={`autonomy-quick-level-${opt.value ?? 'default'}`}
                        onClick={() => setQuickLevel(opt.value)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <span className="aut-ro-note">当前只读，暂不可在网页修改</span>
          )}
        </div>

        {v2.tempActive && !v2.paused ? (
          <div className="aut-hero-track" aria-hidden="true">
            <div className="aut-hero-fill" style={{ width: `${tempProgressPct}%` }} />
          </div>
        ) : null}

        {!v2.paused && v2.scopeMode === 'allowlist' && (v2.tempActive || v2.enabledSchedules.length > 0) ? (
          <div className="aut-allow-banner" role="status" data-testid="autonomy-hero-allowlist-warn">
            <AlertTriangle aria-hidden="true" />
            <span>
              当前范围是「只托勾选」，一期尚未开放按专项/话题勾选清单，所以上方窗口暂不会自动推进。
            </span>
            {editable ? (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                className="aut-allow-fix"
                data-testid="autonomy-hero-switch-allexcept"
                disabled={scopeSaving}
                onClick={() => void ops.run('autonomy_scope', autonomyScopePayload({ default_mode: 'all_except' }))}
              >
                切到全托排除
              </Button>
            ) : null}
          </div>
        ) : null}

        <Receipt s={heroOp} />
      </section>

      {/* 下方非对称双栏：左规则区（1.48fr）+ 右吸顶栏（1fr） */}
      <div className="aut-grid">
        <div className="aut-col-left">
          {/* 左面板 1：推进程度（轻度 / 标准 / 信任）与参数调整 */}
          <section className="aut-panel" aria-labelledby="aut-sec-level" data-testid="autonomy-level-panel">
            <div className="aut-panel-head">
              <div>
                <h3 className="aut-panel-title" id="aut-sec-level">推进程度</h3>
                <p className="aut-panel-desc">默认档只能选轻度或标准，信任档仅在临时窗二次确认后选用；五类高危在三档下均硬停</p>
              </div>
              <Badge tone="brand" className="aut-lvl-tag" data-testid="autonomy-default-level-tag">
                默认：{v2.defaultLevelLabel}
              </Badge>
            </div>

            <div className="aut-level-grid" role="radiogroup" aria-label="默认推进程度">
              {AUTONOMY_LEVELS.map((lv) => {
                const meta = AUTONOMY_LEVEL_META[lv];
                const rule = v2.levels[lv];
                const isDefault: boolean = lv === v2.defaultLevel;
                const isTrust: boolean = lv === 'trust';
                const trustLive: boolean = isTrust && v2.tempActive && !v2.paused && v2.tempLevel === 'trust';
                const nums: string = isTrust
                  ? `等 ${rule.wait_minutes} 分 · 上限 ${rule.max_per_topic} 次 · ${rule.max_hours ?? 4} 小时熔断`
                  : `等 ${rule.wait_minutes} 分 · 上限 ${rule.max_per_topic} 次 / 窗`;

                return (
                  <button
                    key={lv}
                    type="button"
                    role="radio"
                    aria-checked={isTrust ? trustLive : isDefault}
                    className={`aut-level-card${isDefault ? ' is-active' : ''}${isTrust ? ' is-trust' : ''}${trustLive ? ' is-trust-live' : ''}`}
                    data-testid={`autonomy-level-card-${lv}`}
                    disabled={!editable || levelSaving}
                    onClick={() => {
                      if (lv === 'trust') {
                        setTempDialogInitLevel('trust');
                        setTempDialogOpen(true);
                        return;
                      }
                      if (lv !== v2.defaultLevel) {
                        void ops.run('autonomy_level', autonomyDefaultLevelPayload(lv));
                      }
                    }}
                  >
                    <div className="aut-level-top">
                      <span className="aut-level-name">{meta.label}</span>
                      <Badge
                        tone={lv === 'standard' ? 'brand' : isTrust ? 'warn' : 'neutral'}
                        className="aut-lvl-tag"
                      >
                        {trustLive ? '临时窗生效中' : meta.badge}
                      </Badge>
                    </div>
                    <p className="aut-level-copy">{meta.desc}</p>
                    <div className="aut-level-nums">{nums}</div>
                    {isTrust ? (
                      <div className="aut-level-foot-act">
                        <Zap aria-hidden="true" />
                        <span>不能设为默认 · 点此开信任临时窗</span>
                      </div>
                    ) : null}
                  </button>
                );
              })}
            </div>
            <Receipt s={levelOp} />

            {/* 硬停红线摘要与可展开三档参数区 */}
            <div className="aut-guard-line">
              <div className="aut-guard-left">
                <Lock aria-hidden="true" />
                <span>五类高危（部署、删除、花钱、对外发送、占机器）、你明说要定的题与合主干 / 推远端永远停下来等你</span>
              </div>
              <button
                type="button"
                className="aut-link-toggle"
                aria-expanded={levelDetailOpen}
                data-testid="autonomy-level-detail-toggle"
                onClick={() => setLevelDetailOpen((v) => !v)}
              >
                <span>{levelDetailOpen ? '收起参数与硬停细则' : '调整各档参数与放行细则'}</span>
                <ChevronDown className={levelDetailOpen ? 'is-open' : ''} aria-hidden="true" />
              </button>
            </div>

            <Collapsible open={levelDetailOpen}>
              <CollapsiblePanel>
                <div className="aut-fine-box" data-testid="autonomy-level-detail">
                  <div className="aut-fine-row">
                    <div className="aut-row-l">
                      <div className="aut-row-t">五类高危操作（部署、删除、花钱、对外发送、占机器）</div>
                      <div className="aut-row-d">含审批授权选项与机密字段，无论哪一档都在代码层拦截</div>
                    </div>
                    <span className="aut-lock-badge">
                      <Lock aria-hidden="true" />
                      永远等你定
                    </span>
                  </div>
                  <div className="aut-fine-row">
                    <div className="aut-row-l">
                      <div className="aut-row-t">你明说要自己定 / 合入主干、推远端、跨设备与批量换配置</div>
                      <div className="aut-row-d">不随档位放开；自动推进不算你本人授权，也不写进长期决定</div>
                    </div>
                    <span className="aut-lock-badge">
                      <Lock aria-hidden="true" />
                      永远等你定
                    </span>
                  </div>

                  {/* 三档参数编辑区 */}
                  <div className="aut-rule-editor" data-testid="autonomy-level-rule-editor">
                    <div className="aut-rule-head">
                      <span className="aut-row-t">调整各档等待时长、单话题上限与放行细项</span>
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
                              className="aut-min-inp"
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
                            ? '轻度档固定每窗最多 1 次，保护敏感话题不被连续推进'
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
                                  className="aut-min-inp"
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
                            自你上次亲自答过该话题的卡起，首张自动推进满 {editRule.max_hours ?? 4} 小时自动熔断（可设 {hoursRange[0]}–{hoursRange[1]} 小时）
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
                                className="aut-min-inp"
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
                          {editLevel === 'light' ? '轻度档仅推单题，不可开启' : '整张卡全部子题都非高危、不改目标和范围时才放行'}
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
                          {editLevel === 'light' ? '轻度档不处理卡点题，不可开启' : '仅放行带明确无副作用退路推荐、且通过全部高危复检的题'}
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
                </div>
              </CollapsiblePanel>
            </Collapsible>
          </section>

          {/* 左面板 2：生效时段（24h 三轨时间轴 + 周期时段 + 独立免打扰 + 旧卡补标） */}
          <AutonomySchedulePanel
            state={state}
            v2={v2}
            now={now}
            editable={editable}
            ops={ops}
          />

          {/* 左面板 3：全局范围说明（一期如实展示，不假做二期清单） */}
          <section className="aut-panel" aria-labelledby="aut-sec-scope" data-testid="autonomy-scope-panel">
            <div className="aut-panel-head">
              <div>
                <h3 className="aut-panel-title" id="aut-sec-scope">托管范围</h3>
                <p className="aut-panel-desc">控制自动推进覆盖全部普通话题，还是仅限显式勾选范围</p>
              </div>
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

            {v2.scopeMode === 'allowlist' ? (
              <div className="aut-scope-callout is-warn" role="status" data-testid="autonomy-allowlist-notice">
                <div className="aut-scope-callout-h">
                  <AlertTriangle aria-hidden="true" />
                  <span>当前为「只托勾选」，一期尚未提供按专项或话题勾选清单</span>
                </div>
                <p className="aut-scope-callout-p">
                  在这个模式下，即使你已开启周期时段或临时窗，系统也不会自动推进任何问题卡。若要立刻启用上方时段或临时窗，请切到「全托排除」；按专项与单个话题的精细勾选和豁免将在二期提供。
                </p>
                {editable ? (
                  <div className="aut-scope-callout-acts">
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
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="aut-scope-callout" data-testid="autonomy-allexcept-notice">
                <p className="aut-scope-callout-p">
                  当前为「全托排除」：所有普通话题在生效时段或临时窗内均按上方档位推进；管家、专项负责人、代答与群聊只答话题永久排除，五类高危永远等你确认。按专项或单个话题单独豁免 / 设档将在二期提供。
                </p>
              </div>
            )}
            <Receipt s={scopeOp} />
          </section>
        </div>

        {/* 右吸顶栏：此刻生效一览 + 近 7 天自动推进账本 */}
        <aside className="aut-col-right" aria-label="此刻生效摘要与近 7 天账本">
          <section className="aut-panel" aria-labelledby="aut-sec-live" data-testid="autonomy-live-panel">
            <div className="aut-panel-head">
              <div>
                <h3 className="aut-panel-title" id="aut-sec-live">此刻生效一览</h3>
                <p className="aut-panel-desc">随左侧任意调整实时重算</p>
              </div>
              <Badge tone={liveBadge.tone} className="aut-kpi-badge" data-testid="autonomy-live-badge">
                {liveBadge.label}
              </Badge>
            </div>

            <div className="aut-kpi-3">
              <div className="aut-kpi-cell">
                <span className="aut-kpi-lbl">生效范围</span>
                <span className="aut-kpi-val" data-testid="autonomy-kpi-scope">
                  {v2.scopeMode === 'all_except' ? '全托排除' : '只托勾选'}
                </span>
              </div>
              <div className="aut-kpi-cell">
                <span className="aut-kpi-lbl">无人回复等待</span>
                <span className="aut-kpi-val is-mono" data-testid="autonomy-kpi-wait">
                  {v2.paused ? '已暂停' : v2.scopeMode === 'allowlist' ? '不触发' : `${v2.nowWaitMinutes} 分钟`}
                </span>
              </div>
              <div className="aut-kpi-cell">
                <span className="aut-kpi-lbl">单话题上限</span>
                <span className="aut-kpi-val is-mono" data-testid="autonomy-kpi-cap">
                  {v2.paused || v2.scopeMode === 'allowlist' ? '0 次' : `${v2.nowMaxPerTopic} 次 / 窗`}
                </span>
                {!v2.paused && v2.scopeMode === 'all_except' && v2.nowMaxHours > 0 ? (
                  <span className="aut-kpi-sub">{v2.nowMaxHours} 小时熔断</span>
                ) : null}
              </div>
            </div>

            <p className="aut-live-explain">{liveExplain}</p>
          </section>

          <section className="aut-panel" aria-labelledby="aut-sec-ledger" data-testid="autonomy-ledger-panel">
            <div className="aut-panel-head">
              <div>
                <h3 className="aut-panel-title" id="aut-sec-ledger">近 7 天自动推进账本</h3>
                <p className="aut-panel-desc">
                  {recSum.empty ? recSum.title : `${recSum.title}，随时可停下来或改选`}
                </p>
              </div>
              {!recSum.empty ? (
                <Badge tone={recSum.runningCount > 0 ? 'brand' : 'neutral'} className="aut-ledger-cnt">
                  {recSum.runningCount > 0 ? `${recSum.runningCount} 笔在做` : '全部已收尾'}
                </Badge>
              ) : null}
            </div>

            {!state.recentSupported ? (
              <div className="aut-empty-note">当前服务版本暂未推送近期自动推进记录，仍可在早晚汇总与话题页核对。</div>
            ) : state.recent.length === 0 ? (
              <div className="aut-empty-note" data-testid="autonomy-audit-empty">
                近 7 天没有自动推进过问题卡。开启周期时段或临时窗后，每笔按推荐继续的记录都会列在这里。
              </div>
            ) : (
              <>
                <div className="aut-ledger-list" data-testid="autonomy-ledger-list">
                  {shownLedger.map((item) => {
                    const slotLabel: string = item.label || (item.mode === 'night' ? '夜间' : '忙碌托管');
                    const lvLabel: string = item.level ? LEVEL_LABEL[item.level] : '';
                    return (
                      <article key={item.token} className="aut-ledger-item" data-testid="autonomy-audit-item">
                        <div className="aut-ledger-top">
                          <div className="aut-ledger-twrap">
                            {typeof item.topic_number === 'number' ? <TopicTag number={item.topic_number} /> : null}
                            <Link
                              to={`/topics/${encodeURIComponent(item.topic_key)}`}
                              className="aut-ledger-topic ui-hit"
                              title={item.title}
                            >
                              <span className="aut-ledger-ttext">{item.title || '未命名话题'}</span>
                            </Link>
                          </div>
                          {item.state_label ? (
                            <Badge tone={recentStateTone(item.state)} className="aut-st-tag">
                              {item.state_label}
                            </Badge>
                          ) : null}
                        </div>
                        {item.pick ? (
                          <div className="aut-ledger-pick">
                            <b>自动选了：</b>
                            <span>{item.pick}</span>
                          </div>
                        ) : null}
                        <div className="aut-ledger-foot">
                          <div className="aut-ledger-meta">
                            <Badge tone={item.mode === 'night' ? 'brand' : 'warn'} className="aut-mode-tag">
                              {slotLabel}
                            </Badge>
                            {lvLabel ? (
                              <Badge tone={item.level === 'trust' ? 'warn' : 'neutral'} className="aut-lvl-tag">
                                {lvLabel}
                              </Badge>
                            ) : null}
                            <span className="aut-ledger-when">{formatRelativeRecent(item.at, now)}</span>
                          </div>
                          <AutoControlActions
                            token={item.token}
                            topicKey={item.topic_key}
                            control={item}
                            compact
                          />
                        </div>
                      </article>
                    );
                  })}
                </div>

                {hiddenLedgerCount > 0 ? (
                  <Button
                    type="button"
                    variant="quiet"
                    size="sm"
                    className="aut-ledger-more"
                    data-testid="autonomy-ledger-expand"
                    onClick={() => setLedgerExpanded(true)}
                  >
                    展开其余 {hiddenLedgerCount} 笔
                  </Button>
                ) : ledgerExpanded && state.recent.length > LEDGER_PREVIEW_COUNT ? (
                  <Button
                    type="button"
                    variant="quiet"
                    size="sm"
                    className="aut-ledger-more"
                    onClick={() => setLedgerExpanded(false)}
                  >
                    收起到最新 {LEDGER_PREVIEW_COUNT} 笔
                  </Button>
                ) : null}

                <div className="aut-ledger-foot-note">
                  <span>
                    {recSum.truncated
                      ? `仅展示最新 ${state.recent.length} 笔，近 7 天共 ${state.recentTotal} 笔`
                      : '点话题名直达对话核对上下文'}
                  </span>
                  <span>早晚汇总照常附账单</span>
                </div>
              </>
            )}
          </section>
        </aside>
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
  return <AutonomyV2Dashboard state={state} v2={state.v2} now={now} ops={ops} />;
};
