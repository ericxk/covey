/** 设置页「模型」里「辅助模型」的最近一次运行记录、行内轻状态摘要与折叠状态机：分流、整理专项、自动记记忆各一行，
 * 白话精修等其他后台项最近一次跑在现在的通道上时也列出；每行写明当时跑在哪（Harness · 网关 · 模型）。
 * 前端直接消费后端唯一健康出口（app/assist.py）给出的结构化 last_result / current_gate / attention，
 * 不反解中文状态词、不重算超龄或熔断语义：
 * - error（红色异常，自动展开）：仅统计当前通道上的红色异常，不把橙色超时混入红条异常数；
 * - notice（橙色提示，按 U14 自动展开）：保留单次超时/限流/冷却的橙色胶囊与明细；
 * - stale（超龄历史失败，默认折叠）：显示“历史失败，待本功能复验”，不标红也不标绿；
 * - 旧配置（current === false）：淡化标“旧配置”排在后面，不再写“现在用不了”。纯函数（npm run test:assist） */
import type { AssistAttention, AssistCurrentGate, SettingsAssistRecent } from '@shared/api.interface';
import { formatModelSentence } from './modelName';
import { ago } from './topicText';

/** 没调模型的原因（core/assist.py NOT_ASKED）：用于区分展示前缀“未调用”与隐藏耗时 */
const NOT_ASKED: Set<string> = new Set(['none', 'not_allowed', 'no_backend', 'broken', 'cooling', 'refusal_gate', 'not_one_shot', 'unusable', 'not_enabled']);

/** 过一会儿就好、而且有兜底的没成（core/assist.py PASSING）：橙字，写出兜底动作 */
const PASSING: Record<string, string> = { timeout: '超时', rate_limited: '限流', server_fault: '服务临时故障', request_hung: '请求无响应' };
/** 各功能没成时的兜底短语 */
const FALLBACK: Record<string, string> = {
  track: '按新开处理',
  tidy: '下次再整理',
  learn: '本轮跳过',
  reply_polish: '已用原稿',
  report_quip: '本轮跳过',
};

/** ok 成了；warn 临时抖动或冷却（橙字）；bad 正在受阻或刚硬错（红字）；off 未调用、超龄待复验或旧配置（灰字） */
type RecentTone = 'ok' | 'warn' | 'bad' | 'off';

export interface RecentLine {
  key: string;
  /** 功能 */
  feature: string;
  /** 用了谁：Harness · 网关 · 模型；没问到谁是 — */
  who: string;
  /** 切换前的旧配置留下的（current === false）：淡化列在后面，不算进当前健康 */
  stale: boolean;
  /** 后端给出的结构化关注级别（none / notice / error / stale） */
  attention: AssistAttention;
  /** 现在的通道还在熔断/冷却/暂停：“后台暂停调用，约 6 分钟后再试”；没有是空串 */
  pause: string;
  /** 结果 */
  result: string;
  tone: RecentTone;
  /** 原因（成功是空串） */
  why: string;
  /** 耗时 */
  took: string;
  /** 时间（“3 分钟前”，用户点的加“· 手动”） */
  when: string;
}

export function tookWords(ms: number): string {
  if (!ms || ms < 0) return '—';
  if (ms < 1000) return `${Math.round(ms)} 毫秒`;
  return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} 秒`;
}

/** 旧版 Covey 不发 current，当作现在的通道 */
function isOldConfig(r: SettingsAssistRecent): boolean {
  return r.current === false;
}

/** 直接消费后端结构化 attention；仅当旧版 Covey 未下发该字段时做最小兜底映射 */
function attentionOf(r: SettingsAssistRecent): AssistAttention {
  if (r.attention === 'none' || r.attention === 'notice' || r.attention === 'error' || r.attention === 'stale') {
    return r.attention;
  }
  if (isOldConfig(r) || r.ok || r.code === 'none' || r.code === 'not_enabled') return 'none';
  if (PASSING[r.code] || r.code === 'cooling') return 'notice';
  return 'error';
}

function gateOf(r: SettingsAssistRecent): AssistCurrentGate {
  if (r.current_gate) return r.current_gate;
  if (!isOldConfig(r) && !r.ok && (r.until ?? 0) > 0) {
    return { kind: 'broken', code: r.code || 'broken', until: r.until ?? 0, words: r.words || '' };
  }
  return { kind: 'none', code: '', until: 0, words: '' };
}

function lastOf(r: SettingsAssistRecent): { ok: boolean; code: string; words: string; ms: number; at: number; manual: boolean; via: string } {
  if (r.last_result) return r.last_result;
  return {
    ok: r.ok,
    code: r.code,
    words: r.words,
    ms: r.ms,
    at: r.at,
    manual: r.manual,
    via: r.via ?? '',
  };
}

/** 当前通道仍在熔断/冷却/暂停的剩余提示（旧配置行或已到点一律返回空串） */
function pauseOf(r: SettingsAssistRecent, gate: AssistCurrentGate, attention: AssistAttention, now: number): string {
  if (isOldConfig(r) || attention === 'none' || attention === 'stale') return '';
  if (gate.kind === 'refusal_gate') return '今日后台暂停调用';
  const left: number = (gate.until || 0) - now;
  if (left <= 0) return '';
  const mins: number = Math.max(1, Math.ceil(left / 60));
  if (gate.kind === 'broken') return `后台暂停调用，约 ${mins} 分钟后再试`;
  if (gate.kind === 'cooling') return `本项暂停调用，约 ${mins} 分钟后再试`;
  if (gate.kind === 'unavailable') return `预计约 ${mins} 分钟后恢复`;
  return '';
}

function toneOf(oldConfig: boolean, ok: boolean, attention: AssistAttention): RecentTone {
  if (oldConfig) return 'off';
  if (attention === 'error') return 'bad';
  if (attention === 'notice') return 'warn';
  if (attention === 'stale') return 'off';
  return ok ? 'ok' : 'off';
}

function oldConfigResultOf(code: string, words: string, ok: boolean, notAsked: boolean): string {
  if (ok) return '旧配置正常';
  if (PASSING[code]) return `旧配置曾${PASSING[code]}`;
  if (notAsked) {
    if (code === 'unusable') return '旧配置未调用（当时不可用）';
    return words ? `旧配置未调用：${words}` : '旧配置未调用';
  }
  return words ? `旧配置曾出错：${words}` : '旧配置曾出错';
}

/** 结果一句：严格按旧配置 / 超龄历史失败 / 橙色临时提示 / 红色当前异常分开表达 */
function resultOf(
  feature: string,
  oldConfig: boolean,
  attention: AssistAttention,
  gate: AssistCurrentGate,
  ok: boolean,
  code: string,
  words: string,
  notAsked: boolean,
): string {
  if (oldConfig) return oldConfigResultOf(code, words, ok, notAsked);
  if (attention === 'stale') {
    if (code === 'unusable') return '历史失败，待本功能复验（上次不可用）';
    return words ? `历史失败，待本功能复验（上次：${words}）` : '历史失败，待本功能复验';
  }
  if (attention === 'notice') {
    if (PASSING[code]) return `${PASSING[code]}，${FALLBACK[feature] ?? '下次再试'}`;
    const detail: string = gate.words || words;
    return detail ? `未调用：${detail}` : '未调用';
  }
  if (ok) return '正常';
  if (attention === 'error') {
    if (gate.kind === 'unavailable' && gate.words) return `${notAsked ? '未调用' : '暂不可用'}：${gate.words}`;
    const detail: string = code === 'unusable' && gate.words ? gate.words : words;
    const head: string = notAsked ? '未调用' : '出错';
    return detail ? `${head}：${detail}` : head;
  }
  return words ? `未调用：${words}` : '未调用';
}

export function recentLine(r: SettingsAssistRecent, now: number): RecentLine {
  const oldConfig: boolean = isOldConfig(r);
  const last = lastOf(r);
  const gate: AssistCurrentGate = gateOf(r);
  const attention: AssistAttention = attentionOf(r);
  const notAsked: boolean = !last.ok && NOT_ASKED.has(last.code);
  const tone: RecentTone = toneOf(oldConfig, last.ok, attention);
  const rawWho: string = last.via || (r.name ? `${r.name}${r.model ? ` · ${r.model}` : ''}` : '');
  const who: string = rawWho ? (formatModelSentence(rawWho) || rawWho) : '—';
  const safeWords: string = oldConfig && last.code === 'unusable' ? '当时不可用' : last.words;
  const currentWhy: string = attention === 'error' && (gate.kind === 'unavailable' || last.code === 'unusable') && gate.words
    ? gate.words
    : safeWords;
  return {
    key: r.feature,
    feature: r.label,
    who,
    stale: oldConfig,
    attention,
    pause: pauseOf(r, gate, attention, now),
    result: resultOf(r.feature, oldConfig, attention, gate, last.ok, last.code, safeWords, notAsked),
    tone,
    why: last.ok ? '' : currentWhy,
    took: notAsked ? '—' : tookWords(last.ms),
    when: `${ago(last.at, now) || '—'}${last.manual ? ' · 手动' : ''}`,
  };
}

/** 总列的几行、什么顺序（T898：分流、整理专项、自动记记忆；Covey 那边是 app/assist.py SHOWN）；
 * 其他后台项只在 Covey 标了 current（跑在现在的通道上）时列在它们后面 */
export const SHOWN: readonly string[] = ['track', 'tidy', 'learn'];
const LABEL: Record<string, string> = { track: '分流', tidy: '整理专项', learn: '自动记记忆' };
/** 旧版 Covey 单独记的补话题要点，并进整理专项那一行（整理时先补要点再判断，取较新的一次） */
const ROW_OF: Record<string, string> = { backfill: 'tidy' };

/** 按显示顺序挑出每个后台功能最近一次的原始记录，供列表展示和健康摘要共用单一数据源：现在的通道上的在前
 * （SHOWN 三项按序，其他项照 Covey 发来的顺序），旧配置留下的在后 */
function latestAssistRows(rows: readonly SettingsAssistRecent[] | undefined): SettingsAssistRecent[] {
  const latest: Map<string, SettingsAssistRecent> = new Map();
  const order: string[] = [...SHOWN];
  for (const r of rows ?? []) {
    const key: string = ROW_OF[r.feature] ?? r.feature;
    if (!SHOWN.includes(key) && r.current !== true) continue;
    if (!order.includes(key)) order.push(key);
    const had: SettingsAssistRecent | undefined = latest.get(key);
    const rAt: number = r.last_result?.at ?? r.at;
    const hadAt: number = had ? (had.last_result?.at ?? had.at) : -1;
    if (!had || rAt > hadAt) latest.set(key, { ...r, feature: key, label: LABEL[key] ?? r.label });
  }
  const kept: SettingsAssistRecent[] = order.filter((key: string) => latest.has(key)).map((key: string) => latest.get(key) as SettingsAssistRecent);
  return [...kept.filter((r: SettingsAssistRecent) => !isOldConfig(r)), ...kept.filter(isOldConfig)];
}

/** 每个功能最近一次一行；旧版 Covey 还发来的、现在已下线（实时归并、巡逻）或不再调模型（看看、晚间候选、整理记忆）的几行不列 */
export function recentLines(rows: readonly SettingsAssistRecent[] | undefined, now: number): RecentLine[] {
  return latestAssistRows(rows).map((row: SettingsAssistRecent) => recentLine(row, now));
}

export interface AssistHealthSummary {
  hasLines: boolean;
  /** 现在的通道存在当前红色异常（error）或当前橙色超时/限流/冷却提示（notice）时为 true 并触发自动展开（U14）；全正常与超龄待复验（stale）默认折叠 */
  abnormal: boolean;
  /** 当前活跃异常/提示集合指纹：空串表示无需自动展开，集合或原因变化时用于重置用户先前的手动收起 */
  abnormalKey: string;
  tone: RecentTone;
  label: string;
}

/** 汇总辅助模型最近运行状态（单数据源：直接消费后端结构化 attention / last_result / current_gate）：
 * - error：红条，仅统计 error 数量（绝不把橙色 notice 混进红条异常数），自动展开；
 * - notice：橙条，保留超时/限流/冷却提示，按 U14 自动展开；
 * - stale：中性灰条，提示历史失败待本功能复验，默认折叠，绝不借其他功能成功洗成绿灯；
 * - 全正常或主动关闭（none / not_enabled）：折成 1 行胶囊；只有旧配置记录时写“新设置还没调过模型”。 */
export function assistHealthSummary(
  rows: readonly SettingsAssistRecent[] | undefined,
  now: number,
): AssistHealthSummary {
  const latest: SettingsAssistRecent[] = latestAssistRows(rows);
  if (!latest.length) {
    return { hasLines: false, abnormal: false, abnormalKey: '', tone: 'off', label: '还没调过模型' };
  }

  const items = latest.filter((row: SettingsAssistRecent) => !isOldConfig(row)).map((row: SettingsAssistRecent) => {
    const line: RecentLine = recentLine(row, now);
    const last = lastOf(row);
    const gate: AssistCurrentGate = gateOf(row);
    return { row, line, last, gate, attention: line.attention };
  });
  if (!items.length) {
    return { hasLines: true, abnormal: false, abnormalKey: '', tone: 'off', label: '新设置还没调过模型' };
  }

  const errors = items.filter((x) => x.attention === 'error');
  const notices = items.filter((x) => x.attention === 'notice');
  const stales = items.filter((x) => x.attention === 'stale');

  if (errors.length > 0) {
    const first = errors[0];
    const errPart: string = errors.length > 1
      ? `${first.line.feature}${first.line.result} 等 ${errors.length} 项异常`
      : `${first.line.feature}${first.line.result}${!notices.length && first.line.when && first.line.when !== '—' ? ` · ${first.line.when}` : ''}`;
    const noticeTail: string = notices.length > 0 ? ` · 另有 ${notices.length} 项提示` : '';
    const abnormalKey: string = [...errors, ...notices]
      .map((x) => `${x.attention}:${x.row.feature}:${x.last.code}:${x.gate.kind}:${x.gate.code}`)
      .join('|');
    return {
      hasLines: true,
      abnormal: true,
      abnormalKey,
      tone: 'bad',
      label: `${errPart}${noticeTail}`,
    };
  }

  if (notices.length > 0) {
    const first = notices[0];
    const noticePart: string = notices.length > 1
      ? `${first.line.feature}${first.line.result} 等 ${notices.length} 项提示`
      : `${first.line.feature}${first.line.result}${first.line.when && first.line.when !== '—' ? ` · ${first.line.when}` : ''}`;
    const staleTail: string = stales.length > 0 ? ` · ${stales.length} 项待复验` : '';
    const abnormalKey: string = notices
      .map((x) => `notice:${x.row.feature}:${x.last.code}:${x.gate.kind}:${x.gate.code}`)
      .join('|');
    return {
      hasLines: true,
      abnormal: true,
      abnormalKey,
      tone: 'warn',
      label: `${noticePart}${staleTail}`,
    };
  }

  const oks = items.filter((x) => x.attention === 'none' && x.last.ok);
  const quietOffCount: number = items.filter((x) => x.attention === 'none' && !x.last.ok).length;

  if (stales.length > 0) {
    if (oks.length === 0) {
      return {
        hasLines: true,
        abnormal: false,
        abnormalKey: '',
        tone: 'off',
        label: stales.length === 1
          ? `${stales[0].line.feature}历史失败，待本功能复验`
          : `${stales.length} 项历史失败，待复验`,
      };
    }
    let maxOkAt = 0;
    for (const x of oks) {
      if (x.last.at > maxOkAt) maxOkAt = x.last.at;
    }
    const latestWhen: string = maxOkAt > 0 ? ago(maxOkAt, now) : '';
    const parts: string[] = [`${oks.length} 项运行正常`, `${stales.length} 项待复验`];
    if (quietOffCount > 0) parts.push(`${quietOffCount} 项未调用`);
    if (latestWhen) parts.push(`最近 ${latestWhen}`);
    return {
      hasLines: true,
      abnormal: false,
      abnormalKey: '',
      tone: 'off',
      label: parts.join(' · '),
    };
  }

  if (oks.length === 0) {
    return {
      hasLines: true,
      abnormal: false,
      abnormalKey: '',
      tone: 'off',
      label: items.length === 1 ? `${items[0].line.feature}未调用` : `${items.length} 项未调用`,
    };
  }

  let maxAt = 0;
  for (const x of items) {
    if (x.last.at > maxAt) maxAt = x.last.at;
  }
  const latestWhen: string = maxAt > 0 ? ago(maxAt, now) : '';
  const parts: string[] = [`${oks.length} 项运行正常`];
  if (quietOffCount > 0) parts.push(`${quietOffCount} 项未调用`);
  if (latestWhen) parts.push(`最近 ${latestWhen}`);
  return {
    hasLines: true,
    abnormal: false,
    abnormalKey: '',
    tone: 'ok',
    label: parts.join(' · '),
  };
}

export interface AssistFoldState {
  manualOpen: boolean | null;
  seenAbnormalKey: string;
}

export const INITIAL_ASSIST_FOLD: AssistFoldState = { manualOpen: null, seenAbnormalKey: '' };

/** 当红色异常项集合发生变化（新出现、增减、错因变化或全部消除）时重置手动折叠态，否则保留用户当前选择 */
export function syncAssistFoldState(state: AssistFoldState, abnormalKey: string): AssistFoldState {
  if (state.seenAbnormalKey === abnormalKey) return state;
  return { manualOpen: null, seenAbnormalKey: abnormalKey };
}

/** 计算当前明细是否应展开：尊重同一异常集合内的手动切换，未手动操作时仅在有红色异常时展开 */
export function isAssistFoldOpen(state: AssistFoldState, abnormalKey: string): boolean {
  const synced: AssistFoldState = syncAssistFoldState(state, abnormalKey);
  return synced.manualOpen !== null ? synced.manualOpen : Boolean(abnormalKey);
}

/** 用户点击辅助状态胶囊切换展开/收起，记住当前异常集合下的选择 */
export function toggleAssistFoldState(state: AssistFoldState, abnormalKey: string): AssistFoldState {
  const synced: AssistFoldState = syncAssistFoldState(state, abnormalKey);
  const currentlyOpen: boolean = synced.manualOpen !== null ? synced.manualOpen : Boolean(abnormalKey);
  return { manualOpen: !currentlyOpen, seenAbnormalKey: abnormalKey };
}
