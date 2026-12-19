/** 看板顶部托管快捷切换胶囊（电脑与手机共用同一真源与 Base UI Popover）：
 *  优先读取 config.autonomy_v2 展示暂停、临时窗、命名周期时段与档位状态，支持快捷全部暂停/恢复与临时窗速控（含信任档二次确认）；
 *  旧后端未下发 autonomy_v2 时平滑回退三档托管切换。 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  CalendarClock,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Moon,
  PauseCircle,
  Play,
  ShieldCheck,
} from 'lucide-react';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import type { AutonomyLevel, SettingsConfigPage, SettingsError } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { useSettingsOps } from './settingsOps';
import { useTick } from './ui';
import {
  BUSY_SPAN_CHOICES,
  LEVEL_LABEL,
  PAUSE_SPAN_CHOICES,
  autonomyCapsuleSummary,
  autonomyCapsuleTickMs,
  autonomyPausePayload,
  autonomyResumePayload,
  autonomyScopePayload,
  autonomySwitchPayload,
  autonomyTempEndPayload,
  autonomyTempExtendPayload,
  autonomyTempStartPayload,
  describeLevelAllowedTypes,
  resolveAutonomyState,
  type AutonomyCapsuleView,
  type AutonomyPauseSpan,
  type AutonomyViewState,
} from './autonomy';
import { TrustConfirmDialog } from './settings/AutonomyDialogs';
import './autonomy.css';

type AutonomyOption = 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today';

const isConfigPage = (p: SettingsConfigPage | SettingsError | undefined): p is SettingsConfigPage =>
  !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';

const CapsuleIcon: React.FC<{ tone: AutonomyCapsuleView['tone']; v2: boolean; className?: string }> = ({ tone, v2, className }) => {
  if (tone === 'paused') return <PauseCircle className={className} aria-hidden="true" />;
  if (tone === 'busy') return <Clock className={className} aria-hidden="true" />;
  if (tone === 'night') return v2 ? <CalendarClock className={className} aria-hidden="true" /> : <Moon className={className} aria-hidden="true" />;
  return <ShieldCheck className={className} aria-hidden="true" />;
};

export const AutonomyCapsule: React.FC<{ compact?: boolean; hideWhenManual?: boolean }> = ({
  compact = false,
  hideWhenManual = false,
}) => {
  const { data } = useSettings();
  const rawCfg = data?.data?.config;
  const config: SettingsConfigPage | null = isConfigPage(rawCfg) ? rawCfg : null;
  const hasLiveTimer: boolean = Boolean(
    config?.autonomy_v2?.temp_window
    || (config?.autonomy_v2 && config.autonomy_v2.paused_until > 0)
    || config?.autonomy_v2?.now?.on
    || config?.autonomy?.mode === 'busy',
  );
  const tickNow: number = useTick(autonomyCapsuleTickMs(hasLiveTimer));
  const ops = useSettingsOps();
  const [open, setOpen] = useState<boolean>(false);
  const [clockNow, setClockNow] = useState<number>(tickNow);
  const prevLiveRef = useRef<boolean>(hasLiveTimer);
  const [pendingOpt, setPendingOpt] = useState<string | null>(null);
  const [quickLevel, setQuickLevel] = useState<AutonomyLevel | null>(null);
  const [pendingTrustSpan, setPendingTrustSpan] = useState<{ span: '2h' | '4h' | 'today'; label: string } | null>(null);
  const close = useCallback((): void => setOpen(false), []);
  const op = ops.st.autonomy_capsule;
  const saving: boolean = op?.phase === 'saving';
  const prevPhaseRef = useRef(op?.phase);

  useEffect(() => {
    setClockNow(tickNow);
  }, [tickNow]);

  useEffect(() => {
    const wasLive: boolean = prevLiveRef.current;
    prevLiveRef.current = hasLiveTimer;
    if (hasLiveTimer && !wasLive) setClockNow(Date.now() / 1000);
  }, [hasLiveTimer]);

  useEffect(() => {
    if (open) setClockNow(Date.now() / 1000);
  }, [open]);

  const now: number = clockNow;

  useEffect(() => {
    if (op?.phase !== 'saving') setPendingOpt(null);
    if (prevPhaseRef.current === 'saving' && op?.phase === 'done') {
      setOpen(false);
    }
    prevPhaseRef.current = op?.phase;
  }, [op?.phase]);

  if (!config || (!config.autonomy_v2 && !config.autonomy && !config.night_auto_advance)) return null;

  const state: AutonomyViewState = resolveAutonomyState(config, now);
  const cap = autonomyCapsuleSummary(state, compact);
  const editable: boolean = !state.modeRow || state.modeRow.editable;
  const v2 = state.v2;

  if (hideWhenManual) {
    const quietManual: boolean = v2
      ? !v2.paused && !v2.tempActive && v2.heroKind !== 'schedule' && !v2.allowlistEmpty && v2.enabledSchedules.length === 0
      : state.mode === 'manual';
    if (quietManual) return null;
  }

  const pickLegacy = (opt: AutonomyOption): void => {
    if (!editable || saving) return;
    if ((opt === 'manual' && state.mode === 'manual') || (opt === 'night' && state.mode === 'night')) {
      setOpen(false);
      return;
    }
    setPendingOpt(opt);
    void ops.run('autonomy_capsule', autonomySwitchPayload(opt, state));
  };

  const fireV2 = (tag: string, payload: Record<string, unknown>): void => {
    if (!editable || saving) return;
    setPendingOpt(tag);
    void ops.run('autonomy_capsule', payload);
  };

  const startV2Temp = (span: '2h' | '4h' | 'today', label: string): void => {
    if (!editable || saving) return;
    if (quickLevel === 'trust') {
      setOpen(false);
      setPendingTrustSpan({ span, label });
      return;
    }
    fireV2(`temp:${span}`, autonomyTempStartPayload({ span, level: quickLevel, label }));
  };

  return (
    <>
      <RouteCloseGuard open={open} onClose={close} />
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={(
            <button
              type="button"
              className="aut-cap"
              data-testid="board-autonomy-capsule"
              data-mode={v2 ? v2.heroKind : state.mode}
              aria-label={cap.aria}
            >
              <span className={`aut-cap-pill short tone-${cap.tone}${cap.warnQuiet ? ' is-warn' : ''}`}>
                <CapsuleIcon tone={cap.tone} v2={Boolean(v2)} className="aut-cap-ic" />
                <span className="aut-cap-lbl">{cap.label}</span>
                {cap.levelTag ? <span className="aut-cap-lvl">{cap.levelTag}</span> : null}
                {cap.detail ? (
                  <>
                    <span className="aut-cap-sep" aria-hidden="true">·</span>
                    <span className="aut-cap-time">{cap.detail}</span>
                  </>
                ) : null}
                <ChevronDown className="aut-cap-chev" aria-hidden="true" />
              </span>
            </button>
          )}
        />
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={8}
          className="aut-pop"
          data-testid="autonomy-popover"
          aria-label="托管速控"
        >
          {v2 ? (
            <>
              <div className="aut-pop-head">
                <span className="aut-pop-title">托管速控</span>
                <span className={`aut-pop-tag short tone-${cap.tone}`}>
                  {v2.paused
                    ? '已暂停'
                    : v2.tempActive
                      ? `临时窗 · ${v2.tempLevelLabel}`
                      : v2.heroKind === 'schedule'
                        ? `${v2.nowLabel} · ${v2.nowLevelLabel}`
                        : v2.allowlistEmpty
                          ? '只托勾选'
                          : v2.enabledSchedules.length > 0
                            ? `周期 · ${v2.defaultLevelLabel}`
                            : '严格手动'}
                </span>
              </div>

              {v2.paused ? (
                <div className="aut-pop-banner is-err" data-testid="autonomy-pop-paused-status">
                  <PauseCircle aria-hidden="true" />
                  <span>
                    {v2.pausedIndefinite
                      ? '已全部暂停，手动恢复前不会自动推进'
                      : `已全部暂停至 ${v2.pausedUntilClock}，到点自动恢复`}
                  </span>
                </div>
              ) : v2.tempActive && v2.tempWindow ? (
                <div className="aut-pop-banner" data-testid="autonomy-pop-busy-status">
                  <Clock aria-hidden="true" />
                  <span>
                    {v2.tempWindow.label || '忙碌托管'}（{v2.tempLevelLabel}档）·{' '}
                    {v2.tempLeftText ? `剩 ${v2.tempLeftText} · ` : ''}
                    到 {v2.tempUntilClock}
                  </span>
                </div>
              ) : v2.heroKind === 'schedule' ? (
                <div className="aut-pop-banner is-brand" data-testid="autonomy-pop-schedule-status">
                  <CalendarClock aria-hidden="true" />
                  <span>
                    周期时段「{v2.nowLabel}」生效中（{v2.nowLevelLabel}档 · 至 {v2.nowUntilClock}）
                  </span>
                </div>
              ) : v2.allowlistEmpty ? (
                <div className="aut-pop-banner" data-testid="autonomy-pop-allowlist-warn">
                  <AlertTriangle aria-hidden="true" />
                  <span>范围是「只托勾选」，还没有勾选专项或话题；去托管页勾选或切到全托排除后才会自动推进</span>
                </div>
              ) : v2.enabledSchedules.length > 0 ? (
                <div className="aut-pop-banner is-brand" data-testid="autonomy-pop-standby-status">
                  <CalendarClock aria-hidden="true" />
                  <span>
                    已启「{v2.enabledSchedules.map((s) => s.label).join('、')}」
                    {v2.nextStartText ? ` · 下一窗 ${v2.nextStartText}` : ''}
                  </span>
                </div>
              ) : null}

              {/* 暂停中或临时窗生效时的就地控制钮 */}
              {v2.paused ? (
                <div className="aut-pop-ctrl-row">
                  <button
                    type="button"
                    className="aut-pop-act-btn is-pri"
                    data-testid="autonomy-pop-resume"
                    disabled={!editable || saving}
                    onClick={() => fireV2('resume', autonomyResumePayload())}
                  >
                    <Play aria-hidden="true" />
                    <span>{saving && pendingOpt === 'resume' ? '恢复中…' : '恢复托管'}</span>
                  </button>
                </div>
              ) : v2.tempActive ? (
                <div className="aut-pop-ctrl-row">
                  <button
                    type="button"
                    className="aut-pop-act-btn"
                    data-testid="autonomy-pop-extend"
                    disabled={!editable || saving || v2.tempExtendCapped}
                    title={v2.tempExtendCapped ? '已达 12 小时上限' : '延长 1 小时（最多距今 12 小时）'}
                    onClick={() => fireV2('extend', autonomyTempExtendPayload())}
                  >
                    +1 小时
                  </button>
                  <button
                    type="button"
                    className="aut-pop-act-btn is-danger"
                    data-testid="autonomy-pop-temp-end"
                    disabled={!editable || saving}
                    onClick={() => fireV2('temp_end', autonomyTempEndPayload())}
                  >
                    提前结束
                  </button>
                </div>
              ) : v2.allowlistEmpty ? (
                <div className="aut-pop-ctrl-row">
                  <button
                    type="button"
                    className="aut-pop-act-btn is-pri"
                    data-testid="autonomy-pop-switch-allexcept"
                    disabled={!editable || saving}
                    onClick={() => fireV2('scope', autonomyScopePayload({ default_mode: 'all_except' }))}
                  >
                    切到全托排除
                  </button>
                </div>
              ) : null}

              <div className="aut-pop-div" role="separator" />

              {/* 临时窗速启 + 档位 */}
              <div className="aut-pop-busy">
                <div className="aut-pop-busy-h">
                  <span className="aut-pop-busy-t">
                    <Clock aria-hidden="true" />
                    <span>临时窗</span>
                  </span>
                  <span className="aut-pop-busy-sub">到点自动回落</span>
                </div>
                <div className="aut-pop-lvls" role="radiogroup" aria-label="本次临时窗档位">
                  {([
                    { value: null, label: '默认', title: `跟随全局默认（${v2.defaultLevelLabel}）` },
                    { value: 'light', label: '轻度', title: `轻度档：${describeLevelAllowedTypes('light')}，每窗最多 1 次` },
                    { value: 'standard', label: '标准', title: `标准档：${describeLevelAllowedTypes('standard', v2.levels.standard)}` },
                    { value: 'trust', label: '信任', title: `信任档：${describeLevelAllowedTypes('trust', v2.levels.trust)}，需二次确认，含连续时长熔断` },
                  ] as const).map((lv) => (
                    <button
                      key={lv.value ?? 'default'}
                      type="button"
                      role="radio"
                      aria-checked={quickLevel === lv.value}
                      title={lv.title}
                      className={`aut-pop-lvl-btn${quickLevel === lv.value ? ' is-on' : ''}${lv.value === 'trust' ? ' is-warn' : ''}`}
                      data-testid={`autonomy-pop-level-${lv.value ?? 'default'}`}
                      disabled={!editable || saving}
                      onClick={() => setQuickLevel(lv.value)}
                    >
                      {lv.label}
                    </button>
                  ))}
                </div>
                <div className="aut-pop-spans" role="group" aria-label="临时窗时长">
                  {BUSY_SPAN_CHOICES.map((c) => (
                    <button
                      key={c.v2Span}
                      type="button"
                      className={`aut-span-btn${pendingOpt === `temp:${c.v2Span}` ? ' is-on' : ''}`}
                      data-testid={`autonomy-pop-${c.option}`}
                      disabled={!editable || saving}
                      title={c.desc}
                      onClick={() => startV2Temp(c.v2Span, c.sceneLabel)}
                    >
                      {c.shortLabel}
                    </button>
                  ))}
                </div>
              </div>

              {/* 快捷全部暂停 */}
              {!v2.paused ? (
                <>
                  <div className="aut-pop-div" role="separator" />
                  <div className="aut-pop-busy">
                    <div className="aut-pop-busy-h">
                      <span className="aut-pop-busy-t is-danger">
                        <PauseCircle aria-hidden="true" />
                        <span>全部暂停</span>
                      </span>
                      <span className="aut-pop-busy-sub">冻结全部窗口</span>
                    </div>
                    <div className="aut-pop-spans" role="group" aria-label="全部暂停时长">
                      {PAUSE_SPAN_CHOICES.map((c) => (
                        <button
                          key={c.span}
                          type="button"
                          className={`aut-span-btn is-pause${pendingOpt === `pause:${c.span}` ? ' is-on' : ''}`}
                          data-testid={`autonomy-pop-pause-${c.span}`}
                          disabled={!editable || saving}
                          title={c.desc}
                          onClick={() => fireV2(`pause:${c.span}`, autonomyPausePayload(c.span as AutonomyPauseSpan))}
                        >
                          {c.shortLabel}
                        </button>
                      ))}
                    </div>
                  </div>
                </>
              ) : null}
            </>
          ) : (
            <>
              <div className="aut-pop-head">
                <span className="aut-pop-title">托管模式</span>
                <span className={`aut-pop-tag short tone-${cap.tone}`}>{state.modeLabel}</span>
              </div>

              {state.mode === 'busy' && state.busyUntilClock ? (
                <div className="aut-pop-banner" data-testid="autonomy-pop-busy-status">
                  <Clock aria-hidden="true" />
                  <span>
                    {state.busyLeftText ? `剩 ${state.busyLeftText} · ` : ''}
                    到 {state.busyUntilClock} 自动回到{state.returnModeLabel}
                  </span>
                </div>
              ) : state.mode === 'night' && state.quietHoursOff ? (
                <div className="aut-pop-banner" data-testid="autonomy-pop-quiet-warn">
                  <AlertTriangle aria-hidden="true" />
                  <span>当前未开夜间免打扰，开启后夜间托管才会生效</span>
                </div>
              ) : null}

              <div className="aut-pop-list" role="radiogroup" aria-label="常规托管档位">
                <button
                  type="button"
                  role="radio"
                  aria-checked={state.mode === 'manual'}
                  className={`aut-opt${state.mode === 'manual' ? ' is-on' : ''}`}
                  data-testid="autonomy-pop-manual"
                  disabled={!editable || saving}
                  onClick={() => pickLegacy('manual')}
                >
                  <span className="aut-opt-row">
                    <ShieldCheck className="aut-opt-ic" aria-hidden="true" />
                    <span>严格手动</span>
                    {state.mode === 'manual' ? <Check className="aut-opt-chk" aria-hidden="true" /> : null}
                  </span>
                  <span className="aut-opt-desc">全部问题卡一律等你本人确认</span>
                </button>

                <button
                  type="button"
                  role="radio"
                  aria-checked={state.mode === 'night'}
                  className={`aut-opt${state.mode === 'night' ? ' is-on' : ''}`}
                  data-testid="autonomy-pop-night"
                  disabled={!editable || saving}
                  onClick={() => pickLegacy('night')}
                >
                  <span className="aut-opt-row">
                    <Moon className="aut-opt-ic" aria-hidden="true" />
                    <span>夜间托管</span>
                    {state.mode === 'night' ? <Check className="aut-opt-chk" aria-hidden="true" /> : null}
                  </span>
                  <span className="aut-opt-desc">
                    {state.quietWindow
                      ? `夜间免打扰（${state.quietWindow}）内按推荐项继续`
                      : '开启夜间免打扰后，时段内按推荐项继续'}
                  </span>
                </button>
              </div>

              <div className="aut-pop-div" role="separator" />

              <div className="aut-pop-busy">
                <div className="aut-pop-busy-h">
                  <span className="aut-pop-busy-t">
                    <Clock aria-hidden="true" />
                    <span>忙碌托管</span>
                  </span>
                  <span className="aut-pop-busy-sub">到点自动回落</span>
                </div>
                {state.supported ? (
                  <div className="aut-pop-spans" role="group" aria-label="忙碌托管时长">
                    {BUSY_SPAN_CHOICES.map((c) => (
                      <button
                        key={c.option}
                        type="button"
                        className={`aut-span-btn${pendingOpt === c.option ? ' is-on' : ''}`}
                        data-testid={`autonomy-pop-${c.option}`}
                        disabled={!editable || saving}
                        title={c.desc}
                        onClick={() => pickLegacy(c.option)}
                      >
                        {c.shortLabel}
                      </button>
                    ))}
                  </div>
                ) : (
                  <p className="aut-pop-note">当前服务版本暂不支持忙碌托管，升级后即可按时长自动回落。</p>
                )}
              </div>
            </>
          )}

          {!editable ? (
            <div className="aut-pop-rc">当前网页只读，请在飞书里切换托管设置</div>
          ) : saving ? (
            <div className="aut-pop-rc" role="status">正在更新…</div>
          ) : op?.phase === 'failed' ? (
            <div className="aut-pop-rc is-err" role="alert">{op.message}</div>
          ) : op?.phase === 'late' ? (
            <div className="aut-pop-rc is-warn" role="status">{op.message}</div>
          ) : null}

          <div className="aut-pop-foot">
            <p className="aut-pop-note">五类高危（部署、删除、花钱、外发、占机器）与你明说要定的题永远等你确认。</p>
            <Link
              to="/settings/autonomy"
              className="aut-pop-link"
              data-testid="autonomy-pop-settings-link"
              onClick={close}
            >
              <span>管理范围、时段与托管记录</span>
              <ChevronRight aria-hidden="true" />
            </Link>
          </div>
        </PopoverContent>
      </Popover>

      {v2 ? (
        <TrustConfirmDialog
          open={pendingTrustSpan !== null}
          actionLabel={pendingTrustSpan ? `开启「${pendingTrustSpan.label}」信任档临时窗（${LEVEL_LABEL.trust}档）` : ''}
          trustRule={v2.levels.trust}
          busy={saving}
          onCancel={() => setPendingTrustSpan(null)}
          onConfirm={() => {
            if (!pendingTrustSpan) return;
            const picked = pendingTrustSpan;
            setPendingTrustSpan(null);
            fireV2(`temp:${picked.span}`, autonomyTempStartPayload({
              span: picked.span,
              level: 'trust',
              label: picked.label,
              confirm: true,
            }));
          }}
        />
      ) : null}
    </>
  );
};
