/** 托管模式（v2 三档程度 + 独立周期时段 + 临时窗 + 全部暂停，兼容旧版三档托管模式）与等待提醒的纯逻辑推导、
 *  24 小时实景时间轴计算、校验与文案格式化。供设置「托管与等待」页、设置搜索、看板顶部胶囊、问题卡与对话气泡共用。 */
import type {
  AutoAdvanceMode,
  AutonomyLevel,
  AutonomyLevelRule,
  AutonomyMode,
  AutonomyNow,
  AutonomyRecentItem,
  AutonomySchedule,
  AutonomyScopeMode,
  AutonomyTempWindow,
  QuestionView,
  SettingsAutonomy,
  SettingsAutonomyV2,
  SettingsConfigPage,
  SettingsRow,
} from '@shared/api.interface';
import { dayKey, shortWhen } from './format';

export const AUTONOMY_MODE_KIND = 'bridge_main_autonomy_mode';
export const BUSY_WAIT_KIND = 'bridge_main_busy_wait';
export const AUTO_CAP_KIND = 'bridge_main_auto_max_per_topic';
export const NIGHT_WAIT_KIND = 'bridge_main_night_auto_advance';
export const WAIT_REMIND_KIND = 'bridge_main_wait_remind';
export const QUIET_HOURS_KIND = 'bridge_main_quiet_hours';
export const DIGEST_TIMES_KIND = 'bridge_main_digest_times';
export const BUSY_EXTEND_1H_OPTION = 'busy_extend_1h';

export const NIGHT_WAIT_PRESETS = [5, 10, 20, 30] as const;
export const BUSY_WAIT_PRESETS = [5, 10, 20, 30] as const;
export const AUTO_CAP_PRESETS = [1, 2, 3] as const;
export const WAIT_REMIND_PRESETS = [30, 60, 120] as const;
export const WAIT_MINUTES_MIN = 1;
export const WAIT_MINUTES_MAX = 120;
export const WAIT_REMIND_MIN = 15;
export const WAIT_REMIND_MAX = 480;
export const WAIT_REMIND_DEFAULT_MINUTES = 30;
/** 临时窗 / 忙碌托管「+1 小时」延长上限（自点击时刻起最多 12 小时，与后端 EXTEND_MOST 同口径） */
export const BUSY_EXTEND_MAX_SEC = 12 * 3600;
/** 距 12 小时上限不足 60 秒即视为封顶，避免到限 1 秒后按钮复亮、点击回执“只延长了不到 1 分钟” */
export const BUSY_EXTEND_CAP_MARGIN_SEC = 60;
/** 看板胶囊计时周期：有活跃倒计时/暂停/时段时 30 秒，待命时 60 秒（保证跨天自动更新“下窗”） */
export const CAPSULE_LIVE_TICK_MS = 30000;
export const CAPSULE_STANDBY_TICK_MS = 60000;
export const autonomyCapsuleTickMs = (hasLiveTimer: boolean): number =>
  (hasLiveTimer ? CAPSULE_LIVE_TICK_MS : CAPSULE_STANDBY_TICK_MS);

export const TEMP_MINUTES_MIN = 15;
export const TEMP_MINUTES_MAX = 720;
export const SCHEDULE_LABEL_MAX = 12;
export const SCHEDULES_DEFAULT_MAX = 8;

const SH_OFFSET_SEC = 8 * 3600;
const TIME_HHMM_RE = /^(?:[01]?\d|2[0-3]):[0-5]\d$/u;
const BAD_LABEL_CHARS_RE = /[：:（）()\n\r\t]/u;
const SCHEDULE_ID_RE = /^[a-z][a-z0-9_]{0,23}$/u;

/** 托管与提醒相关下拉行 key：设置搜索结果里统一走下拉行，不套时间自定义输入 */
export const AUTONOMY_ROW_KEYS: ReadonlySet<string> = new Set([
  'autonomy',
  'busy_wait',
  'auto_cap',
  'night_auto_advance',
  'wait_remind',
]);

export const MODE_LABEL: Record<AutonomyMode, string> = {
  manual: '严格手动',
  night: '夜间托管',
  busy: '忙碌托管',
};

export const AUTONOMY_LEVELS: readonly AutonomyLevel[] = ['light', 'standard', 'trust'] as const;

export const LEVEL_LABEL: Record<AutonomyLevel, string> = {
  light: '轻度',
  standard: '标准',
  trust: '信任',
};

export interface AutonomyLevelMeta {
  level: AutonomyLevel;
  label: string;
  badge: string;
  desc: string;
  canBeDefault: boolean;
}

export const AUTONOMY_LEVEL_META: Record<AutonomyLevel, AutonomyLevelMeta> = {
  light: {
    level: 'light',
    label: '轻度',
    badge: '谨慎微推',
    desc: '只推单题纯常规单选，不放行多题卡与卡住题。',
    canBeDefault: true,
  },
  standard: {
    level: 'standard',
    label: '标准',
    badge: '推荐默认',
    desc: '默认仅推单题常规低风险单选，可按题型细控开启多题卡或单题卡住求助；遇高危一律硬停。',
    canBeDefault: true,
  },
  trust: {
    level: 'trust',
    label: '信任',
    badge: '仅临时窗',
    desc: '默认放行 2–4 题常规单选卡与有安全退路的单题卡住求助，带连续时长熔断；五类高危仍硬停。',
    canBeDefault: false,
  },
};

/** 按档位与当前题型细控开关生成放行范围描述，供设置页、弹窗、放行边界与问题卡共用 */
export function describeLevelAllowedTypes(
  level: AutonomyLevel,
  rule?: Pick<AutonomyLevelRule, 'allow_multi_q' | 'allow_blocked'> | null,
): string {
  if (level === 'light') return '仅单题常规低风险单选';
  if (!rule) {
    return level === 'trust'
      ? '常规低风险单选、2–4 题均为常规单选的多题卡与有安全退路的卡住求助（仅限单题卡）'
      : '仅单题常规低风险单选';
  }
  const extras: string[] = [];
  if (rule.allow_multi_q) extras.push('2–4 题均为常规单选的多题卡');
  if (rule.allow_blocked) extras.push('有安全退路的卡住求助（仅限单题卡）');
  if (extras.length === 0) return '仅单题常规低风险单选';
  if (extras.length === 1) {
    const sep: string = /^\d/u.test(extras[0]) ? '与 ' : '与';
    return `常规低风险单选${sep}${extras[0]}`;
  }
  return `常规低风险单选、${extras[0]}与${extras[1]}`;
}

export const DEFAULT_LEVEL_LIMITS: Record<AutonomyLevel, Record<string, [number, number]>> = {
  light: { wait_minutes: [5, 60], max_per_topic: [1, 1] },
  standard: { wait_minutes: [1, 120], max_per_topic: [1, 5] },
  trust: { wait_minutes: [1, 60], max_per_topic: [3, 10], max_hours: [2, 8] },
};

export const WEEKDAY_NAMES: readonly string[] = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const;
export const WEEKDAY_SHORT: readonly string[] = ['一', '二', '三', '四', '五', '六', '日'] as const;

export interface BusySpanChoice {
  option: 'busy_2h' | 'busy_4h' | 'busy_today';
  v2Span: '2h' | '4h' | 'today';
  label: string;
  shortLabel: string;
  sceneLabel: string;
  desc: string;
}

export const BUSY_SPAN_CHOICES: readonly BusySpanChoice[] = [
  { option: 'busy_2h', v2Span: '2h', label: '忙碌 2 小时', shortLabel: '2 小时', sceneLabel: '开会 2 小时', desc: '2 小时后自动回落' },
  { option: 'busy_4h', v2Span: '4h', label: '忙碌 4 小时', shortLabel: '4 小时', sceneLabel: '外出 4 小时', desc: '4 小时后自动回落' },
  { option: 'busy_today', v2Span: 'today', label: '忙碌到今天结束', shortLabel: '到今天结束', sceneLabel: '到今天结束', desc: '次日 00:00 自动回落' },
];

export type AutonomyPauseSpan = 'until_resumed' | '1h' | 'tomorrow';

export interface PauseSpanChoice {
  span: AutonomyPauseSpan;
  label: string;
  shortLabel: string;
  desc: string;
}

export const PAUSE_SPAN_CHOICES: readonly PauseSpanChoice[] = [
  { span: 'until_resumed', label: '停到手动恢复', shortLabel: '停到恢复', desc: '手动点恢复前不再自动推进' },
  { span: '1h', label: '暂停 1 小时', shortLabel: '1 小时', desc: '1 小时后自动恢复原规则' },
  { span: 'tomorrow', label: '停到明早 09:00', shortLabel: '明早 09:00', desc: '明早 09:00 自动恢复原规则' },
];

export const AUTONOMY_BOUNDARY_NOTE =
  '放行边界：五类高危（部署、删除、花钱、对外发送、占机器）、你明说要自己定的题，以及合入主干、推远端、批量换配置、跨设备命令一律硬停等你确认；自动推进不算你本人同意或授权，也不写进长期决定。';

export type AutonomyV2HeroKind = 'paused' | 'temp' | 'schedule' | 'allowlist' | 'standby' | 'idle';

export interface QuietHoursSpan {
  on: boolean;
  start: string;
  end: string;
  startMin: number;
  endMin: number;
  label: string;
}

export interface AutonomyV2State {
  raw: SettingsAutonomyV2;
  /** 本地时钟校正后的暂停态（到期后即时恢复） */
  paused: boolean;
  pausedIndefinite: boolean;
  pausedUntil: number;
  pausedUntilClock: string;
  pausedLeftSec: number;
  /** 本地时钟校正后的临时窗态（到期后即时关闭） */
  tempWindow: AutonomyTempWindow | null;
  tempActive: boolean;
  tempLevel: AutonomyLevel;
  tempLevelLabel: string;
  tempWaitMinutes: number;
  tempMaxPerTopic: number;
  tempLeftSec: number;
  tempTotalSec: number;
  tempClockHms: string;
  tempUntilClock: string;
  tempLeftText: string;
  tempExtendCapped: boolean;
  /** 顶部态势徽标档位：临时窗开启时始终取临时窗档位（含只托勾选范围），否则取此刻生效档位 */
  heroBadgeLevel: AutonomyLevel;
  heroBadgeLevelLabel: string;
  /** 本地时钟校正后的此刻生效状态 */
  heroKind: AutonomyV2HeroKind;
  nowOn: boolean;
  nowSource: 'temp' | 'schedule' | null;
  nowLabel: string;
  nowLevel: AutonomyLevel;
  nowLevelLabel: string;
  nowWaitMinutes: number;
  nowMaxPerTopic: number;
  nowMaxHours: number;
  nowUntil: number | null;
  nowUntilClock: string;
  nowWhy: string;
  nextStart: number | null;
  nextStartText: string;
  defaultLevel: 'light' | 'standard';
  defaultLevelLabel: string;
  scopeMode: AutonomyScopeMode;
  /** v102：单独设了托管档位的专项/话题数（旧后端无 overrides 时为 0） */
  pickedCount: number;
  /** 后端快照 now.on 经本地时钟校正后的生效态（过期不计） */
  rawNowOn: boolean;
  /** 仅在「只托勾选」且无已勾选项、后端快照也未生效时为 true（此时窗口被空范围拦住） */
  allowlistEmpty: boolean;
  retroactiveStamp: boolean;
  schedules: readonly AutonomySchedule[];
  enabledSchedules: readonly AutonomySchedule[];
  overlaps: readonly [string, string][];
  overlapIdSet: ReadonlySet<string>;
  levels: Record<AutonomyLevel, AutonomyLevelRule>;
  limits: Record<AutonomyLevel, Record<string, [number, number]>>;
  schedulesMax: number;
  materialized: boolean;
}

export interface AutonomyViewState {
  /** 后端是否已下发 config.autonomy（支持三档托管或 v2） */
  supported: boolean;
  /** 后端是否已下发 config.autonomy_v2（数据约定 v101 完整值班仪表盘） */
  v2Supported: boolean;
  v2: AutonomyV2State | null;
  /** 兼容旧版视图的有效档位（客户端时钟越过到期时间后即时回落） */
  mode: AutonomyMode;
  modeLabel: string;
  /** 夜间自动推进开关是否开启（旧视图用） */
  nightOn: boolean;
  /** 忙碌托管 / 临时窗到期时刻（epoch 秒） */
  busyUntil: number | null;
  busyLeftSec: number;
  busyExtendCapped: boolean;
  extendSupported: boolean;
  busyClockHms: string;
  busyUntilClock: string;
  busyLeftText: string;
  returnMode: 'manual' | 'night';
  returnModeLabel: string;
  /** 夜间免打扰时段（空串表示未开启免打扰） */
  quietWindow: string;
  quietHoursOff: boolean;
  quietSpan: QuietHoursSpan;
  nightMinutes: number;
  busyWaitMinutes: number;
  maxPerTopic: number;
  waitRemindMinutes: number;
  recentSupported: boolean;
  recent: readonly AutonomyRecentItem[];
  recentTotal: number;
  modeRow?: SettingsRow;
  busyWaitRow?: SettingsRow;
  capRow?: SettingsRow;
  nightWaitRow?: SettingsRow;
  waitRemindRow?: SettingsRow & { minutes: number };
  quietRow?: SettingsRow;
  digestRow?: SettingsRow;
}

/** 档位强弱顺序（用于重叠保守比较：轻度 < 标准 < 信任） */
const LEVEL_RANK: Record<AutonomyLevel, number> = { light: 0, standard: 1, trust: 2 };

export function parseClockMinutes(raw: string, allowDayEnd = false): number | null {
  const s: string = raw.trim();
  if (allowDayEnd && s === '24:00') return 1440;
  if (!TIME_HHMM_RE.test(s)) return null;
  const [h, m] = s.split(':').map(Number);
  return h * 60 + m;
}

export function normalizeClock(raw: string, allowDayEnd = false): string {
  const mins: number | null = parseClockMinutes(raw, allowDayEnd);
  if (mins === null) return raw.trim();
  if (mins === 1440) return '24:00';
  const h: string = String(Math.floor(mins / 60)).padStart(2, '0');
  const m: string = String(mins % 60).padStart(2, '0');
  return `${h}:${m}`;
}

/** 获取上海时区下的当天信息：ISO 周几（1–7）、当日分钟（0–1439）、当日零点 epoch 秒 */
export function shanghaiDayInfo(nowSec: number): {
  weekday: number;
  yesterday: number;
  nowMin: number;
  dayStartSec: number;
  clockText: string;
} {
  const safeSec: number = Number.isFinite(nowSec) ? nowSec : Date.now() / 1000;
  const shiftedMs: number = (safeSec + SH_OFFSET_SEC) * 1000;
  const d = new Date(shiftedMs);
  const rawDay: number = d.getUTCDay();
  const weekday: number = rawDay === 0 ? 7 : rawDay;
  const yesterday: number = weekday === 1 ? 7 : weekday - 1;
  const h: number = d.getUTCHours();
  const m: number = d.getUTCMinutes();
  const dayStartSec: number = Math.floor((safeSec + SH_OFFSET_SEC) / 86400) * 86400 - SH_OFFSET_SEC;
  const clockText = `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
  return { weekday, yesterday, nowMin: h * 60 + m, dayStartSec, clockText };
}

/** 格式化等宽倒计时 HH:MM:SS */
export function formatClockHms(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '00:00:00';
  const total: number = Math.floor(sec);
  const h: number = Math.floor(total / 3600);
  const m: number = Math.floor((total % 3600) / 60);
  const r: number = total % 60;
  const pad = (n: number): string => (n < 10 ? `0${n}` : String(n));
  return `${pad(h)}:${pad(m)}:${pad(r)}`;
}

/** 格式化近期自动推进的相对时间（刚刚 / N 分钟前 / N 小时前 / 昨天 HH:MM / 月-日 HH:MM） */
export function formatRelativeRecent(atSec: number, nowSec: number = Date.now() / 1000): string {
  if (!Number.isFinite(atSec) || atSec <= 0) return '';
  const diff: number = nowSec - atSec;
  if (diff >= 0 && diff < 60) return '刚刚';
  if (diff >= 60 && diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (dayKey(atSec) === dayKey(nowSec) && diff >= 3600) {
    return `${Math.floor(diff / 3600)} 小时前`;
  }
  if (dayKey(atSec) === dayKey(nowSec - 86400)) {
    const w: string = shortWhen(atSec, nowSec);
    const hm: string = w.includes(' ') ? w.slice(w.indexOf(' ') + 1) : w;
    return `昨天 ${hm}`;
  }
  return shortWhen(atSec, nowSec);
}

/** 临时窗 / 忙碌托管细进度条百分比（4%–100%） */
export function busyProgressPercent(leftSec: number, spanHintSec = 0): number {
  if (!Number.isFinite(leftSec) || leftSec <= 0) return 0;
  const fallbackSpan: number = leftSec <= 2 * 3600 ? 2 * 3600 : leftSec <= 4 * 3600 ? 4 * 3600 : Math.max(leftSec, 8 * 3600);
  const denom: number = Math.max(leftSec, spanHintSec > 0 ? spanHintSec : fallbackSpan);
  return Math.max(4, Math.min(100, Math.round((leftSec / denom) * 1000) / 10));
}

export interface AutonomyRecentSummary {
  empty: boolean;
  title: string;
  sub: string;
  runningCount: number;
  truncated: boolean;
}

/** 近期自动推进记录摘要 */
export function recentSummary(
  recent: readonly AutonomyRecentItem[],
  recentTotal: number,
  nowSec: number = Date.now() / 1000,
  recentSupported = true,
): AutonomyRecentSummary {
  if (!recentSupported) {
    return {
      empty: true,
      title: '近期自动推进记录暂时看不到',
      sub: '当前服务版本暂未推送，可在早晚汇总和话题页核对',
      runningCount: 0,
      truncated: false,
    };
  }
  const total: number = Math.max(recentTotal, recent.length);
  if (total === 0 || recent.length === 0) {
    return {
      empty: true,
      title: '近 7 天没有自动推进记录',
      sub: '开启托管后，这里会记下每笔自动推进，可随时停下来或改选',
      runningCount: 0,
      truncated: false,
    };
  }
  const runningCount: number = recent.filter((x) => x.state === 'running').length;
  const latestText: string = formatRelativeRecent(recent[0].at, nowSec);
  const subParts: string[] = [];
  if (latestText) subParts.push(`最近 ${latestText}`);
  if (runningCount > 0) subParts.push(`${runningCount} 条在做`);
  return {
    empty: false,
    title: `近 7 天自动推进 ${total} 条`,
    sub: subParts.join(' · '),
    runningCount,
    truncated: total > recent.length,
  };
}

/** 自定义等待 / 超时提醒 / 临时窗分钟数前端预检 */
export function validateWaitMinutes(raw: string, min: number, max: number): { value: number | null; error: string } {
  const s: string = raw.trim();
  if (!s || !/^\d+$/u.test(s)) return { value: null, error: `请填 ${min} 到 ${max} 之间的整数分钟` };
  const n: number = Number.parseInt(s, 10);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    return { value: null, error: `请填 ${min} 到 ${max} 之间的整数分钟` };
  }
  return { value: n, error: '' };
}

/** 低频「等待与提醒参数」折叠头的生效摘要 */
export function advancedParamsSummary(
  state: Pick<
    AutonomyViewState,
    'busyWaitRow' | 'busyWaitMinutes' | 'capRow' | 'maxPerTopic' | 'digestRow' | 'waitRemindRow' | 'waitRemindMinutes'
  >,
): string {
  const parts: string[] = [];
  if (state.busyWaitRow) parts.push(`忙碌等 ${state.busyWaitMinutes} 分`);
  if (state.capRow) parts.push(`上限 ${state.maxPerTopic} 次`);
  if (state.digestRow) {
    const cur: string = state.digestRow.current.trim();
    parts.push(!cur || cur === 'off' ? '汇总已关' : `汇总 ${cur.replace(/,/gu, ' / ')}`);
  }
  if (state.waitRemindRow) {
    parts.push(state.waitRemindMinutes > 0 ? `超时提醒 ${state.waitRemindMinutes} 分` : '超时提醒关');
  }
  return parts.join(' · ');
}

/** v2 下独立低频提醒（早晚汇总 + 超时提醒）折叠头摘要 */
export function remindersFoldSummary(
  digestRow: SettingsRow | undefined,
  waitRemindRow: (SettingsRow & { minutes: number }) | undefined,
  waitRemindMinutes: number,
): string {
  const parts: string[] = [];
  if (digestRow) {
    const cur: string = digestRow.current.trim();
    parts.push(!cur || cur === 'off' ? '早晚汇总已关' : `汇总 ${cur.replace(/,/gu, ' / ')}`);
  }
  if (waitRemindRow) {
    parts.push(waitRemindMinutes > 0 ? `超时提醒 ${waitRemindMinutes} 分` : '超时提醒已关');
  }
  return parts.join(' · ');
}

/** 夜间免打扰冲突条「一键恢复」目标选项与按钮文案 */
export function quietRecoveryChoice(digestCurrent: string | undefined): { option: string; buttonLabel: string } {
  const raw: string = (digestCurrent ?? '').trim();
  const times: string[] = raw && raw.toLowerCase() !== 'off'
    ? raw.split(/[，,]+/u).map((x) => x.trim()).filter(Boolean)
    : [];
  if (times.length >= 2) {
    const sorted: string[] = [...times].sort();
    const start: string = sorted[sorted.length - 1];
    const end: string = sorted[0];
    return { option: '', buttonLabel: `恢复 ${start}–${end}` };
  }
  return { option: '22:00-09:00', buttonLabel: '恢复 22:00–09:00' };
}

/** 从 reminders 行解析夜间免打扰的实际起止时间（供 24 小时时间轴与独立免打扰说明使用） */
export function resolveQuietHoursSpan(
  quietRow: SettingsRow | undefined,
  digestRow: SettingsRow | undefined,
  fallbackWindow = '',
): QuietHoursSpan {
  const parsePair = (raw: string): QuietHoursSpan | null => {
    const m = /(\d{1,2}:\d{2})\s*[-–—~～]\s*(\d{1,2}:\d{2})/u.exec(raw);
    if (!m) return null;
    const sMin = parseClockMinutes(m[1]);
    const eMin = parseClockMinutes(m[2], true);
    if (sMin === null || eMin === null || sMin === eMin) return null;
    const start = normalizeClock(m[1]);
    const end = normalizeClock(m[2], true);
    return { on: true, start, end, startMin: sMin, endMin: eMin, label: `${start}–${end}` };
  };

  if (quietRow) {
    const cur: string = quietRow.current.trim();
    if (cur.toLowerCase() === 'off') {
      return { on: false, start: '', end: '', startMin: 0, endMin: 0, label: '已关闭' };
    }
    if (cur) {
      const parsed = parsePair(cur);
      if (parsed) return parsed;
    } else {
      // 空串表示跟随早晚汇总
      const dig: string = (digestRow?.current ?? '').trim();
      if (dig.toLowerCase() === 'off') {
        return { on: false, start: '', end: '', startMin: 0, endMin: 0, label: '已关闭' };
      }
      const times: string[] = dig
        ? dig.split(/[，,]+/u).map((x) => normalizeClock(x)).filter((x) => parseClockMinutes(x) !== null)
        : [];
      if (times.length >= 2) {
        const sorted: string[] = [...times].sort();
        const start = sorted[sorted.length - 1];
        const end = sorted[0];
        const sMin = parseClockMinutes(start) ?? 0;
        const eMin = parseClockMinutes(end) ?? 0;
        if (sMin !== eMin) {
          return { on: true, start, end, startMin: sMin, endMin: eMin, label: `${start}–${end}` };
        }
      }
      const fromText = parsePair(quietRow.text);
      if (fromText) return fromText;
      return { on: true, start: '21:30', end: '09:30', startMin: 21 * 60 + 30, endMin: 9 * 60 + 30, label: '21:30–09:30' };
    }
  }
  if (fallbackWindow) {
    const parsed = parsePair(fallbackWindow);
    if (parsed) return parsed;
  }
  return { on: false, start: '', end: '', startMin: 0, endMin: 0, label: '已关闭' };
}

/** 格式化到期时刻：上海时区；当天写 HH:MM，跨到次日标出“次日 HH:MM”，更远写月-日 时:分 */
export function formatExpiryClock(untilSec: number, nowSec: number): string {
  const w: string = shortWhen(untilSec, nowSec);
  if (!w) return '';
  if (dayKey(untilSec) === dayKey(nowSec)) return w;
  const hm: string = w.includes(' ') ? w.slice(w.indexOf(' ') + 1) : w;
  return dayKey(untilSec) === dayKey(nowSec + 86400) ? `次日 ${hm}` : w;
}

/** 格式化下一次周期托管开始时刻：今天写 HH:MM，明天写 明天 HH:MM，其余写 周X HH:MM */
export function formatNextStart(nextSec: number | null, nowSec: number): string {
  if (!nextSec || !Number.isFinite(nextSec) || nextSec <= nowSec) return '';
  const info = shanghaiDayInfo(nextSec);
  const hm: string = info.clockText;
  if (!hm) return '';
  if (dayKey(nextSec) === dayKey(nowSec)) return hm;
  if (dayKey(nextSec) === dayKey(nowSec + 86400)) return `明天 ${hm}`;
  return `${WEEKDAY_NAMES[info.weekday - 1]} ${hm}`;
}

/** 格式化剩余倒计时（按分钟单调递减，不跳 1 分钟） */
export function formatRemainingDuration(sec: number, compact = false): string {
  if (!Number.isFinite(sec) || sec <= 0) return '';
  if (sec < 60) return compact ? '不到 1 分' : '不到 1 分钟';
  const mins: number = Math.floor(sec / 60);
  if (mins < 60) return compact ? `${mins} 分` : `${mins} 分钟`;
  const h: number = Math.floor(mins / 60);
  const m: number = mins % 60;
  if (m === 0) return `${h} 小时`;
  return `${h} 小时 ${m} 分`;
}

/** 周期时段的星期文案（1..7 → 每天 / 周一至周五 / 周六、周日 / 周一、周三） */
export function formatScheduleDays(days: readonly number[]): string {
  const uniq: number[] = [...new Set(days.filter((d) => Number.isInteger(d) && d >= 1 && d <= 7))].sort((a, b) => a - b);
  if (uniq.length === 7) return '每天';
  if (uniq.length === 5 && uniq[0] === 1 && uniq[4] === 5) return '周一至周五';
  if (uniq.length === 2 && uniq[0] === 6 && uniq[1] === 7) return '周六、周日';
  return uniq.map((d) => WEEKDAY_NAMES[d - 1]).join('、');
}

/** 单条周期时段实际生效的档位（时段只能降档，不能高于默认档） */
export function effectiveScheduleLevel(
  sched: Pick<AutonomySchedule, 'level'>,
  defaultLevel: 'light' | 'standard',
): 'light' | 'standard' {
  if (!sched.level) return defaultLevel;
  const candidate: 'light' | 'standard' = sched.level === 'light' ? 'light' : 'standard';
  return LEVEL_RANK[candidate] < LEVEL_RANK[defaultLevel] ? candidate : defaultLevel;
}

export interface TimelineSegment {
  key: string;
  leftPct: number;
  widthPct: number;
  label: string;
  range: string;
  detail: string;
}

export interface AutonomyTimeline24h {
  weekdayLabel: string;
  nowClock: string;
  nowPct: number;
  suppressed: boolean;
  suppressedReason: string;
  periodic: readonly TimelineSegment[];
  temp: readonly TimelineSegment[];
  quiet: readonly TimelineSegment[];
}

/** 计算上海时区今日 24 小时三轨实景时间轴：周期托管轨、当前临时窗轨、夜间免打扰轨 */
export function buildAutonomyTimeline(
  v2: Pick<AutonomyV2State, 'schedules' | 'tempWindow' | 'tempActive' | 'tempLevelLabel' | 'paused' | 'scopeMode' | 'defaultLevel'> & { allowlistEmpty?: boolean },
  quietSpan: QuietHoursSpan,
  nowSec: number = Date.now() / 1000,
): AutonomyTimeline24h {
  const info = shanghaiDayInfo(nowSec);
  const toSeg = (key: string, sMin: number, eMin: number, label: string, range: string, detail: string): TimelineSegment => ({
    key,
    leftPct: Math.max(0, Math.min(100, (sMin / 1440) * 100)),
    widthPct: Math.max(1.2, Math.min(100, ((eMin - sMin) / 1440) * 100)),
    label,
    range,
    detail,
  });

  const periodic: TimelineSegment[] = [];
  for (const s of v2.schedules) {
    if (!s.enabled) continue;
    const sMin = parseClockMinutes(s.start);
    const eMin = parseClockMinutes(s.end, true);
    if (sMin === null || eMin === null || sMin === eMin) continue;
    const effLv = effectiveScheduleLevel(s, v2.defaultLevel);
    const detail = `${LEVEL_LABEL[effLv]}档${s.wait_minutes ? ` · 等 ${s.wait_minutes} 分` : ''}`;
    const range = `${s.start}–${s.end}`;
    if (sMin < eMin) {
      if (s.days.includes(info.weekday)) {
        periodic.push(toSeg(`${s.id}:day`, sMin, eMin, s.label, range, detail));
      }
    } else {
      if (s.days.includes(info.yesterday) && eMin > 0) {
        periodic.push(toSeg(`${s.id}:prev`, 0, eMin, s.label, `00:00–${s.end}（接昨日）`, detail));
      }
      if (s.days.includes(info.weekday) && sMin < 1440) {
        periodic.push(toSeg(`${s.id}:head`, sMin, 1440, s.label, `${s.start}–24:00`, detail));
      }
    }
  }

  const temp: TimelineSegment[] = [];
  if (v2.tempActive && v2.tempWindow) {
    const dayEndSec: number = info.dayStartSec + 86400;
    const clipStart: number = Math.max(info.dayStartSec, v2.tempWindow.since);
    const clipEnd: number = Math.min(dayEndSec, v2.tempWindow.until);
    if (clipEnd > clipStart) {
      const sMin: number = (clipStart - info.dayStartSec) / 60;
      const eMin: number = (clipEnd - info.dayStartSec) / 60;
      const startClock: string = shanghaiDayInfo(clipStart).clockText;
      const endClock: string = clipEnd >= dayEndSec ? '24:00' : shanghaiDayInfo(clipEnd).clockText;
      const range = `${startClock}–${endClock}`;
      temp.push(toSeg('temp:now', sMin, eMin, v2.tempWindow.label || '临时窗', range, `${v2.tempLevelLabel}档`));
    }
  }

  const quiet: TimelineSegment[] = [];
  if (quietSpan.on) {
    if (quietSpan.startMin < quietSpan.endMin) {
      quiet.push(toSeg('quiet:day', quietSpan.startMin, quietSpan.endMin, '夜间免打扰', quietSpan.label, '仅静默通知与超时提醒'));
    } else {
      if (quietSpan.endMin > 0) {
        quiet.push(toSeg('quiet:am', 0, quietSpan.endMin, '夜间免打扰', `00:00–${quietSpan.end}`, '仅静默通知与超时提醒'));
      }
      if (quietSpan.startMin < 1440) {
        quiet.push(toSeg('quiet:pm', quietSpan.startMin, 1440, '夜间免打扰', `${quietSpan.start}–24:00`, '仅静默通知与超时提醒'));
      }
    }
  }

  const emptyAllowlist: boolean = v2.allowlistEmpty ?? (v2.scopeMode === 'allowlist');
  const suppressed: boolean = v2.paused || emptyAllowlist;
  const suppressedReason: string = v2.paused
    ? '已全部暂停'
    : emptyAllowlist
      ? '只托勾选暂未启用'
      : '';

  return {
    weekdayLabel: WEEKDAY_NAMES[info.weekday - 1],
    nowClock: info.clockText,
    nowPct: Math.max(0, Math.min(100, (info.nowMin / 1440) * 100)),
    suppressed,
    suppressedReason,
    periodic,
    temp,
    quiet,
  };
}

export interface OverlapNoticeItem {
  key: string;
  labelA: string;
  rangeA: string;
  labelB: string;
  rangeB: string;
  saferLevelLabel: string;
}

/** 把后端返回的 overlaps ID 对转为可读的重叠提示项 */
export function describeAutonomyOverlaps(
  schedules: readonly AutonomySchedule[],
  overlaps: readonly [string, string][],
  defaultLevel: 'light' | 'standard',
): OverlapNoticeItem[] {
  const byId = new Map<string, AutonomySchedule>();
  for (const s of schedules) byId.set(s.id, s);
  const out: OverlapNoticeItem[] = [];
  for (const [idA, idB] of overlaps) {
    const a = byId.get(idA);
    const b = byId.get(idB);
    if (!a || !b) continue;
    const lvA = effectiveScheduleLevel(a, defaultLevel);
    const lvB = effectiveScheduleLevel(b, defaultLevel);
    const safer = LEVEL_RANK[lvA] <= LEVEL_RANK[lvB] ? lvA : lvB;
    out.push({
      key: `${idA}:${idB}`,
      labelA: a.label,
      rangeA: `${a.start}–${a.end}`,
      labelB: b.label,
      rangeB: `${b.start}–${b.end}`,
      saferLevelLabel: LEVEL_LABEL[safer],
    });
  }
  return out;
}

export interface ScheduleDraft {
  id?: string;
  label: string;
  enabled: boolean;
  days: number[];
  start: string;
  end: string;
  level: 'light' | 'standard' | null;
  wait_minutes: string;
}

/** 周期时段表单前端预检（与 butler_settings.py parse_schedule 同口径） */
export function validateScheduleDraft(
  draft: ScheduleDraft,
  existingIds: readonly string[],
): { schedule: AutonomySchedule | null; error: string } {
  const label: string = draft.label.trim();
  if (!label || Array.from(label).length > SCHEDULE_LABEL_MAX || BAD_LABEL_CHARS_RE.test(label)) {
    return { schedule: null, error: `时段名称要 1 到 ${SCHEDULE_LABEL_MAX} 个字，不能带冒号或括号` };
  }
  const days: number[] = [...new Set(draft.days.filter((d) => Number.isInteger(d) && d >= 1 && d <= 7))].sort((a, b) => a - b);
  if (!days.length) {
    return { schedule: null, error: '至少选一天（周一到周日）' };
  }
  const sMin = parseClockMinutes(draft.start, false);
  const eMin = parseClockMinutes(draft.end, true);
  if (sMin === null) {
    return { schedule: null, error: '开始时间要写成 24 小时制的 HH:MM，如 22:00' };
  }
  if (eMin === null) {
    return { schedule: null, error: '结束时间要写成 HH:MM（全天结束可填 24:00）' };
  }
  if (sMin === eMin) {
    return { schedule: null, error: '开始和结束不能是同一时刻；全天请填 00:00 到 24:00' };
  }
  let waitMinutes: number | null = null;
  const waitRaw: string = draft.wait_minutes.trim();
  if (waitRaw) {
    const check = validateWaitMinutes(waitRaw, WAIT_MINUTES_MIN, WAIT_MINUTES_MAX);
    if (check.error || check.value === null) {
      return { schedule: null, error: `自定义等待时间：${check.error}` };
    }
    waitMinutes = check.value;
  }
  let id: string = (draft.id ?? '').trim();
  if (!id || !SCHEDULE_ID_RE.test(id)) {
    const used = new Set(existingIds);
    let idx = 1;
    while (used.has(`sched_${idx}`)) idx += 1;
    id = `sched_${idx}`;
  }
  return {
    schedule: {
      id,
      label,
      enabled: Boolean(draft.enabled),
      days,
      start: normalizeClock(draft.start, false),
      end: normalizeClock(draft.end, true),
      level: draft.level === 'light' || draft.level === 'standard' ? draft.level : null,
      wait_minutes: waitMinutes,
    },
    error: '',
  };
}

/** 校验临时窗自定义名称（空串允许，表示沿用默认名） */
export function validateOptionalLabel(raw: string): { label: string | undefined; error: string } {
  const text: string = raw.trim();
  if (!text) return { label: undefined, error: '' };
  if (Array.from(text).length > SCHEDULE_LABEL_MAX || BAD_LABEL_CHARS_RE.test(text)) {
    return { label: undefined, error: `名字最多 ${SCHEDULE_LABEL_MAX} 个字，不能带冒号或括号` };
  }
  return { label: text, error: '' };
}

function resolveV2State(raw: SettingsAutonomyV2, nowSec: number): AutonomyV2State {
  const defaultLevel: 'light' | 'standard' = raw.default_level === 'light' ? 'light' : 'standard';
  const levels: Record<AutonomyLevel, AutonomyLevelRule> = raw.levels;
  const limits: Record<AutonomyLevel, Record<string, [number, number]>> = {
    light: { ...DEFAULT_LEVEL_LIMITS.light, ...(raw.limits?.light ?? {}) },
    standard: { ...DEFAULT_LEVEL_LIMITS.standard, ...(raw.limits?.standard ?? {}) },
    trust: { ...DEFAULT_LEVEL_LIMITS.trust, ...(raw.limits?.trust ?? {}) },
  };
  const scopeMode: AutonomyScopeMode = raw.scope?.default_mode === 'all_except' ? 'all_except' : 'allowlist';
  const retroactiveStamp: boolean = raw.scope?.retroactive_stamp !== false;
  const schedules: AutonomySchedule[] = Array.isArray(raw.schedules) ? raw.schedules : [];
  const enabledSchedules: AutonomySchedule[] = schedules.filter((s) => s.enabled);
  const overlaps: [string, string][] = Array.isArray(raw.overlaps) ? raw.overlaps : [];
  const overlapIdSet = new Set<string>();
  for (const [a, b] of overlaps) {
    overlapIdSet.add(a);
    overlapIdSet.add(b);
  }

  const pausedUntil: number = typeof raw.paused_until === 'number' && Number.isFinite(raw.paused_until) ? raw.paused_until : 0;
  const pausedIndefinite: boolean = pausedUntil === -1;
  const paused: boolean = pausedIndefinite || (pausedUntil > 0 && nowSec < pausedUntil);
  const pausedLeftSec: number = !pausedIndefinite && paused ? Math.max(0, pausedUntil - nowSec) : 0;
  const pausedUntilClock: string = !pausedIndefinite && paused ? formatExpiryClock(pausedUntil, nowSec) : '';

  const rawTemp: AutonomyTempWindow | null = raw.temp_window && typeof raw.temp_window.until === 'number' ? raw.temp_window : null;
  const tempActive: boolean = rawTemp !== null && nowSec < rawTemp.until;
  const tempWindow: AutonomyTempWindow | null = tempActive ? rawTemp : null;
  const tempLevel: AutonomyLevel = tempWindow?.level && (AUTONOMY_LEVELS as readonly string[]).includes(tempWindow.level)
    ? tempWindow.level
    : defaultLevel;
  const tempRule: AutonomyLevelRule = levels[tempLevel];
  const tempWaitMinutes: number = typeof tempWindow?.wait_minutes === 'number' && tempWindow.wait_minutes > 0
    ? tempWindow.wait_minutes
    : tempRule.wait_minutes;
  const tempMaxPerTopic: number = tempRule.max_per_topic;
  const tempLeftSec: number = tempWindow ? Math.max(0, tempWindow.until - nowSec) : 0;
  const tempTotalSec: number = tempWindow ? Math.max(1, tempWindow.until - tempWindow.since) : 0;
  const tempExtendCapped: boolean = tempActive && tempLeftSec >= BUSY_EXTEND_MAX_SEC - BUSY_EXTEND_CAP_MARGIN_SEC;

  const rawNow: AutonomyNow = raw.now;
  const pickedCount: number = typeof raw.overrides?.picked === 'number' && Number.isFinite(raw.overrides.picked)
    ? Math.max(0, Math.floor(raw.overrides.picked))
    : 0;
  const rawNowOn: boolean = Boolean(rawNow?.on && (typeof rawNow.until !== 'number' || nowSec < rawNow.until));
  // 仅当「只托勾选」且没有勾选项、后端快照也未生效时视为空范围拦窗；兼容无 overrides/无 now 的旧数据
  const allowlistEmpty: boolean = scopeMode === 'allowlist' && pickedCount === 0 && !rawNowOn;
  const scheduleNowLive: boolean = !paused
    && !allowlistEmpty
    && !tempActive
    && rawNowOn
    && rawNow.on
    && rawNow.source === 'schedule'
    && nowSec < rawNow.until;

  let heroKind: AutonomyV2HeroKind;
  if (paused) heroKind = 'paused';
  else if (allowlistEmpty) heroKind = 'allowlist';
  else if (tempActive) heroKind = 'temp';
  else if (scheduleNowLive) heroKind = 'schedule';
  else if (enabledSchedules.length > 0) heroKind = 'standby';
  else heroKind = 'idle';

  const nowOn: boolean = heroKind === 'temp' || heroKind === 'schedule';
  const nowSource: 'temp' | 'schedule' | null = heroKind === 'temp' ? 'temp' : heroKind === 'schedule' ? 'schedule' : null;
  const nowLevel: AutonomyLevel = heroKind === 'temp'
    ? tempLevel
    : (scheduleNowLive && rawNow.on ? rawNow.level : defaultLevel);
  const heroBadgeLevel: AutonomyLevel = tempActive ? tempLevel : nowLevel;
  const nowWaitMinutes: number = heroKind === 'temp'
    ? tempWaitMinutes
    : (scheduleNowLive && rawNow.on ? rawNow.wait_minutes : levels[defaultLevel].wait_minutes);
  const nowMaxPerTopic: number = heroKind === 'temp'
    ? tempMaxPerTopic
    : (scheduleNowLive && rawNow.on ? rawNow.max_per_topic : levels[defaultLevel].max_per_topic);
  const nowMaxHours: number = heroKind === 'temp'
    ? (tempLevel === 'trust' ? (tempRule.max_hours ?? 4) : 0)
    : (scheduleNowLive && rawNow.on ? rawNow.max_hours : 0);
  const nowUntil: number | null = heroKind === 'temp'
    ? (tempWindow?.until ?? null)
    : (scheduleNowLive && rawNow.on ? rawNow.until : null);
  const nowLabel: string = heroKind === 'temp'
    ? (tempWindow?.label || '忙碌托管')
    : (scheduleNowLive && rawNow.on ? rawNow.label : '');
  const nowWhy: string = !nowOn
    ? (paused
      ? '已全部暂停托管'
      : allowlistEmpty
        ? '范围是「只托勾选」，暂未勾选专项或话题'
        : (rawNow?.on === false ? rawNow.why : '现在不在托管时段里'))
    : '';
  const nextStart: number | null = rawNow?.on === false && typeof rawNow.next_start === 'number' && rawNow.next_start > nowSec
    ? rawNow.next_start
    : null;

  return {
    raw,
    paused,
    pausedIndefinite,
    pausedUntil,
    pausedUntilClock,
    pausedLeftSec,
    tempWindow,
    tempActive,
    tempLevel,
    tempLevelLabel: LEVEL_LABEL[tempLevel],
    tempWaitMinutes,
    tempMaxPerTopic,
    tempLeftSec,
    tempTotalSec,
    tempClockHms: tempActive ? formatClockHms(tempLeftSec) : '',
    tempUntilClock: tempWindow ? formatExpiryClock(tempWindow.until, nowSec) : '',
    tempLeftText: tempActive ? formatRemainingDuration(tempLeftSec) : '',
    tempExtendCapped,
    heroBadgeLevel,
    heroBadgeLevelLabel: LEVEL_LABEL[heroBadgeLevel],
    heroKind,
    nowOn,
    nowSource,
    nowLabel,
    nowLevel,
    nowLevelLabel: LEVEL_LABEL[nowLevel],
    nowWaitMinutes,
    nowMaxPerTopic,
    nowMaxHours,
    nowUntil,
    nowUntilClock: nowUntil ? formatExpiryClock(nowUntil, nowSec) : '',
    nowWhy,
    nextStart,
    nextStartText: formatNextStart(nextStart, nowSec),
    defaultLevel,
    defaultLevelLabel: LEVEL_LABEL[defaultLevel],
    scopeMode,
    pickedCount,
    rawNowOn,
    allowlistEmpty,
    retroactiveStamp,
    schedules,
    enabledSchedules,
    overlaps,
    overlapIdSet,
    levels,
    limits,
    schedulesMax: typeof raw.schedules_max === 'number' && raw.schedules_max > 0 ? raw.schedules_max : SCHEDULES_DEFAULT_MAX,
    materialized: Boolean(raw.materialized),
  };
}

/** 结合客户端当前时钟（epoch 秒）推导托管状态，优先读取 config.autonomy_v2，兼容旧后端缺省字段 */
export function resolveAutonomyState(
  config: SettingsConfigPage | null | undefined,
  nowSec: number = Date.now() / 1000,
): AutonomyViewState {
  const reminders: SettingsRow[] = Array.isArray(config?.reminders) ? config.reminders : [];
  const quietRow: SettingsRow | undefined = reminders.find((r: SettingsRow) => r.key === 'quiet_hours' || r.kind === QUIET_HOURS_KIND);
  const digestRow: SettingsRow | undefined = reminders.find((r: SettingsRow) => r.key === 'digest_times' || r.kind === DIGEST_TIMES_KIND);
  const quietRowOff: boolean = quietRow?.current === 'off';
  const nightRow = config?.night_auto_advance;
  const aut: SettingsAutonomy | undefined = config?.autonomy;
  const v2Raw: SettingsAutonomyV2 | undefined = config?.autonomy_v2;
  const v2: AutonomyV2State | null = v2Raw && v2Raw.version === 2 ? resolveV2State(v2Raw, nowSec) : null;
  const quietSpan: QuietHoursSpan = resolveQuietHoursSpan(
    quietRow,
    digestRow,
    typeof aut?.window === 'string' ? aut.window : (typeof nightRow?.window === 'string' ? nightRow.window : ''),
  );

  if (!aut && !v2) {
    const nightOn: boolean = !!nightRow && nightRow.current !== 'off';
    const mode: AutonomyMode = nightOn ? 'night' : 'manual';
    const quietWindow: string = typeof nightRow?.window === 'string' ? nightRow.window : '';
    const parsedNight: number = typeof nightRow?.minutes === 'number' && nightRow.minutes > 0
      ? nightRow.minutes
      : Number.parseInt(nightRow?.current ?? '', 10) || 10;
    return {
      supported: false,
      v2Supported: false,
      v2: null,
      mode,
      modeLabel: MODE_LABEL[mode],
      nightOn,
      busyUntil: null,
      busyLeftSec: 0,
      busyExtendCapped: false,
      extendSupported: false,
      busyClockHms: '',
      busyUntilClock: '',
      busyLeftText: '',
      returnMode: 'manual',
      returnModeLabel: MODE_LABEL.manual,
      quietWindow,
      quietHoursOff: quietRowOff || !quietWindow,
      quietSpan,
      nightMinutes: parsedNight,
      busyWaitMinutes: 10,
      maxPerTopic: 2,
      waitRemindMinutes: 0,
      recentSupported: false,
      recent: [],
      recentTotal: 0,
      nightWaitRow: nightRow,
      quietRow,
      digestRow,
    };
  }

  const rows: SettingsRow[] = Array.isArray(aut?.rows) ? aut.rows : [];
  const modeRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTONOMY_MODE_KIND || r.key === 'autonomy');
  const busyWaitRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === BUSY_WAIT_KIND || r.key === 'busy_wait');
  const capRow: SettingsRow | undefined = rows.find((r: SettingsRow) => r.kind === AUTO_CAP_KIND || r.key === 'auto_cap');
  const waitRemindRow = aut?.wait_remind;
  const waitRemindMinutes: number = waitRemindRow
    ? (typeof waitRemindRow.minutes === 'number' && waitRemindRow.minutes > 0
      ? waitRemindRow.minutes
      : waitRemindRow.current !== 'off'
        ? (Number.parseInt(waitRemindRow.current, 10) || 0)
        : 0)
    : 0;
  const recentSupported: boolean = Array.isArray(aut?.recent);
  const recent: AutonomyRecentItem[] = recentSupported ? (aut?.recent as AutonomyRecentItem[]) : [];
  const recentTotal: number = typeof aut?.recent_total === 'number' && aut.recent_total >= recent.length
    ? aut.recent_total
    : recent.length;

  if (v2) {
    const returnMode: 'manual' | 'night' = v2.enabledSchedules.length > 0 ? 'night' : 'manual';
    const effectiveMode: AutonomyMode = v2.paused || v2.allowlistEmpty
      ? 'manual'
      : v2.tempActive
        ? 'busy'
        : v2.enabledSchedules.length > 0
          ? 'night'
          : 'manual';
    const busyUntil: number | null = v2.tempActive && v2.tempWindow ? v2.tempWindow.until : null;
    const quietWindow: string = quietSpan.on ? `${quietSpan.start}-${quietSpan.end}` : '';
    return {
      supported: true,
      v2Supported: true,
      v2,
      mode: effectiveMode,
      modeLabel: MODE_LABEL[effectiveMode],
      nightOn: v2.enabledSchedules.length > 0,
      busyUntil,
      busyLeftSec: v2.tempLeftSec,
      busyExtendCapped: v2.tempExtendCapped,
      extendSupported: true,
      busyClockHms: v2.tempClockHms,
      busyUntilClock: v2.tempUntilClock,
      busyLeftText: v2.tempLeftText,
      returnMode,
      returnModeLabel: MODE_LABEL[returnMode],
      quietWindow,
      quietHoursOff: !quietSpan.on,
      quietSpan,
      nightMinutes: v2.levels[v2.defaultLevel].wait_minutes,
      busyWaitMinutes: v2.tempWaitMinutes,
      maxPerTopic: v2.nowMaxPerTopic,
      waitRemindMinutes,
      recentSupported,
      recent,
      recentTotal,
      modeRow,
      busyWaitRow,
      capRow,
      nightWaitRow: nightRow,
      waitRemindRow,
      quietRow,
      digestRow,
    };
  }

  const returnMode: 'manual' | 'night' = aut?.busy_return_mode === 'night' ? 'night' : 'manual';
  const rawBusyUntil: number | null = typeof aut?.busy_until === 'number' && Number.isFinite(aut.busy_until) ? aut.busy_until : null;
  const busyActive: boolean = aut?.mode === 'busy' && rawBusyUntil !== null && nowSec < rawBusyUntil;
  const effectiveMode: AutonomyMode = aut?.mode === 'busy'
    ? (busyActive ? 'busy' : returnMode)
    : aut?.mode === 'night' ? 'night' : 'manual';
  const busyUntil: number | null = effectiveMode === 'busy' ? rawBusyUntil : null;
  const busyLeftSec: number = busyUntil !== null ? Math.max(0, busyUntil - nowSec) : 0;
  const busyExtendCapped: boolean = busyUntil !== null && busyLeftSec >= BUSY_EXTEND_MAX_SEC - BUSY_EXTEND_CAP_MARGIN_SEC;
  const extendSupported: boolean = Boolean(aut?.wait_remind || recentSupported);
  const quietWindow: string = typeof aut?.window === 'string' ? aut.window : (typeof nightRow?.window === 'string' ? nightRow.window : '');
  const nightOn: boolean = effectiveMode === 'night' || (effectiveMode === 'busy' && returnMode === 'night');

  return {
    supported: true,
    v2Supported: false,
    v2: null,
    mode: effectiveMode,
    modeLabel: MODE_LABEL[effectiveMode],
    nightOn,
    busyUntil,
    busyLeftSec,
    busyExtendCapped,
    extendSupported,
    busyClockHms: busyUntil !== null ? formatClockHms(busyLeftSec) : '',
    busyUntilClock: busyUntil !== null ? formatExpiryClock(busyUntil, nowSec) : '',
    busyLeftText: busyUntil !== null ? formatRemainingDuration(busyLeftSec) : '',
    returnMode,
    returnModeLabel: MODE_LABEL[returnMode],
    quietWindow,
    quietHoursOff: quietRowOff || !quietWindow,
    quietSpan,
    nightMinutes: typeof aut?.night_minutes === 'number' && aut.night_minutes > 0 ? aut.night_minutes : 10,
    busyWaitMinutes: typeof aut?.busy_wait_minutes === 'number' && aut.busy_wait_minutes > 0 ? aut.busy_wait_minutes : 10,
    maxPerTopic: typeof aut?.max_per_topic === 'number' && aut.max_per_topic > 0 ? aut.max_per_topic : 2,
    waitRemindMinutes,
    recentSupported,
    recent,
    recentTotal,
    modeRow,
    busyWaitRow,
    capRow,
    nightWaitRow: nightRow,
    waitRemindRow,
    quietRow,
    digestRow,
  };
}

export interface AutonomyCapsuleView {
  tone: 'neutral' | 'night' | 'busy' | 'paused';
  label: string;
  detail: string;
  levelTag: string;
  aria: string;
  warnQuiet: boolean;
}

/** 看板顶部托管胶囊的展示文本（电脑与手机共用同一真源，兼容 v2 与 v1） */
export function autonomyCapsuleSummary(state: AutonomyViewState, compact: boolean): AutonomyCapsuleView {
  if (state.v2) {
    const v2 = state.v2;
    if (v2.paused) {
      const detail: string = compact
        ? ''
        : v2.pausedIndefinite
          ? '手动恢复'
          : v2.pausedUntilClock
            ? `至 ${v2.pausedUntilClock}`
            : '';
      return {
        tone: 'paused',
        label: compact ? '已暂停' : '托管已暂停',
        detail,
        levelTag: '',
        aria: v2.pausedIndefinite
          ? '托管状态：已全部暂停，手动恢复前不会自动推进，点击打开速控'
          : `托管状态：已全部暂停至 ${v2.pausedUntilClock}，点击打开速控`,
        warnQuiet: false,
      };
    }
    if (v2.tempActive && v2.tempWindow) {
      const clockShort: string = v2.tempUntilClock.replace(/^次日\s+/u, '');
      const rawName: string = v2.tempWindow.label || '忙碌托管';
      const label: string = compact ? (rawName === '忙碌托管' ? '忙碌' : rawName) : rawName;
      const detail: string = compact
        ? (clockShort ? `至 ${clockShort}` : v2.tempLeftText ? `剩 ${v2.tempLeftText}` : '')
        : (v2.tempLeftText ? `剩 ${v2.tempLeftText}` : v2.tempUntilClock ? `至 ${v2.tempUntilClock}` : '');
      const levelTag: string = v2.tempLevel === 'standard' ? '' : v2.tempLevelLabel;
      const allowNote: string = v2.allowlistEmpty ? '（只托勾选暂不触发）' : '';
      return {
        tone: 'busy',
        label,
        detail,
        levelTag,
        aria: `临时窗：${rawName}（${v2.tempLevelLabel}档），${v2.tempLeftText ? `剩余 ${v2.tempLeftText}，` : ''}${v2.tempUntilClock ? `到 ${v2.tempUntilClock}` : ''}${allowNote}，点击打开速控`,
        warnQuiet: v2.allowlistEmpty,
      };
    }
    if (v2.heroKind === 'schedule') {
      const label: string = v2.nowLabel || '周期托管';
      const clockShort: string = v2.nowUntilClock.replace(/^次日\s+/u, '');
      const detail: string = compact ? '' : (clockShort ? `至 ${clockShort}` : '');
      return {
        tone: 'night',
        label,
        detail,
        levelTag: compact ? (v2.nowLevel !== 'standard' ? v2.nowLevelLabel : '') : v2.nowLevelLabel,
        aria: `周期托管生效中：${label}（${v2.nowLevelLabel}档），至 ${v2.nowUntilClock}，点击打开速控`,
        warnQuiet: false,
      };
    }
    if (v2.allowlistEmpty) {
      return {
        tone: 'neutral',
        label: '只托勾选',
        detail: compact ? '' : '暂不推进',
        levelTag: '',
        aria: '托管范围：只托勾选，当前未勾选专项或话题，点击打开速控',
        warnQuiet: false,
      };
    }
    if (v2.enabledSchedules.length > 0) {
      const first = v2.enabledSchedules[0];
      const label: string = v2.enabledSchedules.length === 1 ? first.label : `${v2.enabledSchedules.length} 条时段`;
      const detail: string = compact ? '' : (v2.nextStartText ? `下窗 ${v2.nextStartText}` : v2.defaultLevelLabel);
      return {
        tone: 'night',
        label,
        detail,
        levelTag: '',
        aria: `周期托管待命中：已启 ${v2.enabledSchedules.map((s) => s.label).join('、')}（默认${v2.defaultLevelLabel}档），点击打开速控`,
        warnQuiet: false,
      };
    }
    return {
      tone: 'neutral',
      label: '严格手动',
      detail: '',
      levelTag: '',
      aria: '托管状态：严格手动，全部问题卡等你本人确认，点击打开速控',
      warnQuiet: false,
    };
  }

  if (state.mode === 'busy') {
    const label = compact ? '忙碌' : '忙碌托管';
    const clockShort: string = state.busyUntilClock.replace(/^次日\s+/u, '');
    const detail: string = compact
      ? (clockShort ? `至 ${clockShort}` : state.busyLeftText ? `剩 ${state.busyLeftText}` : '')
      : (state.busyLeftText ? `剩 ${state.busyLeftText}` : state.busyUntilClock ? `至 ${state.busyUntilClock}` : '');
    const aria = `托管模式：忙碌托管，${state.busyLeftText ? `剩余 ${state.busyLeftText}，` : ''}${state.busyUntilClock ? `到 ${state.busyUntilClock} 回到${state.returnModeLabel}` : ''}，点击切换`;
    return { tone: 'busy', label, detail, levelTag: '', aria, warnQuiet: false };
  }
  if (state.mode === 'night') {
    const warnQuiet: boolean = state.quietHoursOff;
    return {
      tone: 'night',
      label: '夜间托管',
      detail: !compact && warnQuiet ? '未开免打扰' : '',
      levelTag: '',
      aria: warnQuiet
        ? '托管模式：夜间托管（当前未开夜间免打扰，开启后才会生效），点击切换'
        : `托管模式：夜间托管${state.quietWindow ? `（${state.quietWindow}）` : ''}，点击切换`,
      warnQuiet,
    };
  }
  return {
    tone: 'neutral',
    label: '严格手动',
    detail: '',
    levelTag: '',
    aria: '托管模式：严格手动，全部问题卡等你本人确认，点击切换',
    warnQuiet: false,
  };
}

/** 推断问题项所属自动推进档位（优先认 auto_advance_mode，兼容旧后端按提示文案兜底） */
export function inferQuestionAutoMode(
  q: Pick<QuestionView, 'auto_advance_mode' | 'auto_advance_hint'>,
): AutoAdvanceMode {
  if (q.auto_advance_mode === 'busy' || q.auto_advance_mode === 'night') return q.auto_advance_mode;
  if (typeof q.auto_advance_hint === 'string' && q.auto_advance_hint.includes('忙碌托管')) return 'busy';
  return 'night';
}

export interface QuestionAutoAdvanceView {
  kind: 'countdown' | 'paused';
  /** 是否为单段次数上限或信任档连续时长熔断提醒（无倒计时、不出「先等我」，区别于手动暂停） */
  fused: boolean;
  mode: AutoAdvanceMode;
  modeLabel: string;
  /** 时段名（v101 下优先显示命名时段，如「午休」「工作日夜间」，临时窗为「忙碌托管」；旧后端回退 modeLabel） */
  windowLabel: string;
  level?: AutonomyLevel;
  levelLabel: string;
  clock: string;
  remainingText: string;
  due: boolean;
  /** 话题页问题卡主提示文案 */
  text: string;
  /** 看板问题卡精简提示文案 */
  boardText: string;
  /** 提醒边界说明 */
  boundary: string;
}

const QUESTION_BOUNDARY: Record<AutoAdvanceMode, string> = {
  busy: '忙碌托管仅对常规低风险单选题生效，不算你本人同意或授权，也不写进长期决定',
  night: '仅在夜间免打扰时段对常规低风险单选题生效，不算你本人同意或授权，也不写进长期决定',
};

/** 托管提示条左边那枚标签：熔断（次数上限、连续时长）写「已熔断」，手动「先等我」写「已暂停」，倒计时写时段名。
 *  看板问题卡和话题页问题卡共用，两处不会一个写熔断、一个写暂停 */
export function autoAdvanceTag(auto: Pick<QuestionAutoAdvanceView, 'kind' | 'fused' | 'mode' | 'windowLabel'>): { word: string; cls: string } {
  if (auto.fused) return { word: '已熔断', cls: 'is-fused' };
  if (auto.kind === 'paused') return { word: '已暂停', cls: '' };
  return { word: auto.windowLabel, cls: `is-${auto.mode}` };
}

/** 判断无倒计时的问题提示文案是否属于上限或连续时长熔断提醒（区别于用户手动点「先等我」） */
export function isFusedAutoHint(text: string): boolean {
  const trimmed: string = text.trim();
  if (!trimmed || /已暂停/u.test(trimmed)) return false;
  return /(?:停下来等你把关|已自动推进\s*\d+\s*次|已连续自动推进|熔断)/u.test(trimmed);
}

function v2QuestionBoundary(
  mode: AutoAdvanceMode,
  level: AutonomyLevel | undefined,
  levelRule?: Pick<AutonomyLevelRule, 'allow_multi_q' | 'allow_blocked'> | null,
): string {
  const tail = '，不算你本人同意或授权，也不写进长期决定';
  if (level === 'light') {
    return `轻度档仅对单题常规低风险单选生效（五类高危与无人值守禁区仍硬停）${tail}`;
  }
  if (level && levelRule) {
    return `${LEVEL_LABEL[level]}档当前放行${describeLevelAllowedTypes(level, levelRule)}（五类高危与无人值守禁区仍硬停）${tail}`;
  }
  if (level === 'trust') {
    return `信任档按已开启的题型细控推进（五类高危与无人值守禁区仍硬停）${tail}`;
  }
  if (mode === 'busy') {
    return `临时窗按当前档位已开启的安全题型推进（五类高危与无人值守禁区仍硬停）${tail}`;
  }
  return `托管时段内按当前档位已开启的安全题型推进（五类高危与无人值守禁区仍硬停）${tail}`;
}

/** 计算 open 问题卡的倒计时、暂停或熔断展示信息；不计划自动推进且无提示时返回 null */
export function questionAutoAdvance(
  q: Pick<
    QuestionView,
    'state' | 'auto_advance_at' | 'auto_advance_mode' | 'auto_advance_level' | 'auto_advance_label' | 'auto_advance_hint' | 'auto_advance_holdable'
  >,
  nowSec: number = Date.now() / 1000,
  heldLocally = false,
  levelRule?: Pick<AutonomyLevelRule, 'allow_multi_q' | 'allow_blocked'> | null,
): QuestionAutoAdvanceView | null {
  if (q.state !== 'open') return null;
  const mode: AutoAdvanceMode = inferQuestionAutoMode(q);
  const modeLabel: string = MODE_LABEL[mode];
  const rawLabel: string = typeof q.auto_advance_label === 'string' ? q.auto_advance_label.trim() : '';
  const windowLabel: string = rawLabel ? (rawLabel === '夜间' ? '夜间托管' : rawLabel) : modeLabel;
  const level: AutonomyLevel | undefined = q.auto_advance_level && (AUTONOMY_LEVELS as readonly string[]).includes(q.auto_advance_level)
    ? q.auto_advance_level
    : undefined;
  const levelLabel: string = level ? LEVEL_LABEL[level] : '';
  const hasV2Meta: boolean = Boolean(rawLabel || level);
  const hasDeadline: boolean = typeof q.auto_advance_at === 'number' && Number.isFinite(q.auto_advance_at);

  if (heldLocally) {
    const text: string = rawLabel
      ? `已暂停本题「${rawLabel}」自动推进，会一直等你回复`
      : mode === 'busy'
        ? '已暂停本题忙碌托管自动推进，会一直等你回复'
        : '已暂停本题夜间自动推进，会一直等你回复';
    return {
      kind: 'paused',
      fused: false,
      mode,
      modeLabel,
      windowLabel,
      level,
      levelLabel,
      clock: '',
      remainingText: '',
      due: false,
      text,
      boardText: text,
      boundary: '',
    };
  }

  if (hasDeadline) {
    const at: number = q.auto_advance_at as number;
    const clock: string = shortWhen(at, nowSec);
    const leftSec: number = at - nowSec;
    const due: boolean = leftSec <= 0;
    const remainingText: string = due
      ? '即将自动推进'
      : leftSec < 60
        ? '不足 1 分钟'
        : formatRemainingDuration(leftSec);
    const fallbackText: string = rawLabel
      ? `${rawLabel}自动推进：${clock} 前没人回，就按推荐项继续`
      : mode === 'busy'
        ? `忙碌托管：${clock} 前没人回，就按推荐项继续`
        : `夜间自动推进：${clock} 前没人回，就按推荐项继续`;
    const text: string = due
      ? `${windowLabel}：已到 ${clock}，即将按推荐项继续`
      : (q.auto_advance_hint || fallbackText);
    const boardText: string = due
      ? `已到 ${clock}，即将按推荐项继续`
      : `剩 ${remainingText} · ${clock} 前没人回按推荐继续`;
    return {
      kind: 'countdown',
      fused: false,
      mode,
      modeLabel,
      windowLabel,
      level,
      levelLabel,
      clock,
      remainingText,
      due,
      text,
      boardText,
      boundary: hasV2Meta ? v2QuestionBoundary(mode, level, levelRule) : QUESTION_BOUNDARY[mode],
    };
  }

  if (typeof q.auto_advance_hint === 'string' && q.auto_advance_hint.trim()) {
    const text: string = q.auto_advance_hint.trim();
    return {
      kind: 'paused',
      fused: isFusedAutoHint(text),
      mode,
      modeLabel,
      windowLabel,
      level,
      levelLabel,
      clock: '',
      remainingText: '',
      due: false,
      text,
      boardText: text,
      boundary: '',
    };
  }
  return null;
}

/** 该问题卡是否已由托管模式自动推进结算（兼容旧后端缺省 closed_by） */
export function isAutoSettledQuestion(
  q: Pick<QuestionView, 'state' | 'closed_by'> | null | undefined,
): boolean {
  return !!q && q.state === 'answered' && q.closed_by === 'night_auto';
}

export interface AutoSettledSummary {
  mode: AutoAdvanceMode;
  modeLabel: string;
  windowLabel: string;
  level?: AutonomyLevel;
  levelLabel: string;
  title: string;
  answerText: string;
  boundary: string;
}

/** 已自动推进问题卡的结算展示文案（支持 v101 时段名与档位，兼容旧后端） */
export function autoSettledSummary(
  q: Pick<QuestionView, 'auto_advance_mode' | 'auto_advance_level' | 'auto_advance_label' | 'auto_advance_hint' | 'answer'>,
): AutoSettledSummary {
  const mode: AutoAdvanceMode = inferQuestionAutoMode(q);
  const rawLabel: string = typeof q.auto_advance_label === 'string' ? q.auto_advance_label.trim() : '';
  const windowLabel: string = rawLabel ? (rawLabel === '夜间' ? '夜间托管' : rawLabel) : MODE_LABEL[mode];
  const level: AutonomyLevel | undefined = q.auto_advance_level && (AUTONOMY_LEVELS as readonly string[]).includes(q.auto_advance_level)
    ? q.auto_advance_level
    : undefined;
  const levelLabel: string = level ? LEVEL_LABEL[level] : '';
  const answerText: string = typeof q.answer === 'string' ? q.answer.trim() : '';
  const title: string = rawLabel
    ? `${rawLabel}已自动推进`
    : mode === 'busy'
      ? '忙碌托管已自动推进'
      : '夜间已自动推进';
  return {
    mode,
    modeLabel: MODE_LABEL[mode],
    windowLabel,
    level,
    levelLabel,
    title,
    answerText,
    boundary: '这不是你本人的回答，不算同意或授权，也不写进长期决定；如需调整，直接在话题里说明。',
  };
}

/** 构造旧版三档切换设置操作 payload；旧后端无 config.autonomy 时回退到 night_auto_advance 行 */
export function autonomySwitchPayload(
  option: 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today' | typeof BUSY_EXTEND_1H_OPTION,
  state: Pick<AutonomyViewState, 'supported' | 'nightMinutes'>,
): Record<string, unknown> {
  if (state.supported) {
    return { what: 'row', kind: AUTONOMY_MODE_KIND, option };
  }
  return {
    what: 'row',
    kind: NIGHT_WAIT_KIND,
    option: option === 'night' ? String(state.nightMinutes || 10) : 'off',
  };
}

/** 构造夜间自动推进开关 / 等待分钟数操作 payload（旧版兼容） */
export function nightAutoTogglePayload(on: boolean, minutes: number): Record<string, unknown> {
  return {
    what: 'row',
    kind: NIGHT_WAIT_KIND,
    option: on ? String(minutes > 0 ? minutes : 10) : 'off',
  };
}

/** 构造超时提醒设置操作 payload */
export function waitRemindPayload(option: string): Record<string, unknown> {
  return { what: 'row', kind: WAIT_REMIND_KIND, option };
}

/** 构造自动推进反悔动作（停下来 / 改选）的 answer outbox payload */
export function autoControlPayload(token: string, action: 'stop' | 'override'): Record<string, unknown> {
  return action === 'override'
    ? { token, override_auto: true }
    : { token, stop_auto: true };
}

/* ---------- 数据约定 v101：11 个 settings { what: 'autonomy', op, ... } 操作构造 ---------- */

export function autonomyPausePayload(span: AutonomyPauseSpan): Record<string, unknown> {
  return { what: 'autonomy', op: 'pause', span };
}

export function autonomyResumePayload(): Record<string, unknown> {
  return { what: 'autonomy', op: 'resume' };
}

export function autonomyTempStartPayload(opts: {
  span: '2h' | '4h' | 'today' | number;
  level?: AutonomyLevel | null;
  label?: string;
  wait_minutes?: number | null;
  confirm?: boolean;
}): Record<string, unknown> {
  const payload: Record<string, unknown> = { what: 'autonomy', op: 'temp_start', span: opts.span };
  if (opts.level !== undefined) payload.level = opts.level;
  if (opts.label !== undefined && opts.label.trim()) payload.label = opts.label.trim();
  if (opts.wait_minutes !== undefined) payload.wait_minutes = opts.wait_minutes;
  if (opts.confirm === true) payload.confirm = true;
  return payload;
}

export function autonomyTempExtendPayload(): Record<string, unknown> {
  return { what: 'autonomy', op: 'temp_extend' };
}

export function autonomyTempEndPayload(): Record<string, unknown> {
  return { what: 'autonomy', op: 'temp_end' };
}

export function autonomyTempLevelPayload(level: AutonomyLevel | null, confirm = false): Record<string, unknown> {
  const payload: Record<string, unknown> = { what: 'autonomy', op: 'temp_level', level };
  if (confirm) payload.confirm = true;
  return payload;
}

export function autonomyDefaultLevelPayload(level: 'light' | 'standard'): Record<string, unknown> {
  return { what: 'autonomy', op: 'default_level', level };
}

export function autonomyLevelRulePayload(
  level: AutonomyLevel,
  patch: Partial<AutonomyLevelRule>,
): Record<string, unknown> {
  const payload: Record<string, unknown> = { what: 'autonomy', op: 'level_rule', level };
  if (patch.wait_minutes !== undefined) payload.wait_minutes = patch.wait_minutes;
  if (patch.max_per_topic !== undefined) payload.max_per_topic = patch.max_per_topic;
  if (level === 'trust' && patch.max_hours !== undefined) payload.max_hours = patch.max_hours;
  if (level !== 'light' && patch.allow_multi_q !== undefined) payload.allow_multi_q = patch.allow_multi_q;
  if (level !== 'light' && patch.allow_blocked !== undefined) payload.allow_blocked = patch.allow_blocked;
  return payload;
}

export function autonomyScopePayload(patch: {
  default_mode?: AutonomyScopeMode;
  retroactive_stamp?: boolean;
}): Record<string, unknown> {
  const payload: Record<string, unknown> = { what: 'autonomy', op: 'scope' };
  if (patch.default_mode !== undefined) payload.default_mode = patch.default_mode;
  if (patch.retroactive_stamp !== undefined) payload.retroactive_stamp = patch.retroactive_stamp;
  return payload;
}

export function autonomyScheduleSavePayload(schedule: AutonomySchedule): Record<string, unknown> {
  return { what: 'autonomy', op: 'schedule_save', schedule };
}

export function autonomyScheduleRemovePayload(id: string): Record<string, unknown> {
  return { what: 'autonomy', op: 'schedule_remove', id };
}
