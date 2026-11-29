/** 设置页「模型」里「辅助模型」下面常开的最近一次（T884；T1001 起常开）：分流、整理专项、记忆自己长各一行，
 * 成没成（连原因和后果一起说）、耗时、什么时候，用了谁放在悬停提示里。纯函数（npm run test:assist） */
import type { SettingsAssistRecent } from '@shared/api.interface';
import { ago } from './topicText';

/** 没调模型的原因（core/assist.py NOT_ASKED）：设置里选了不用、选的用不了、刚失败过、被冷却 */
const NOT_ASKED: Set<string> = new Set(['none', 'not_allowed', 'no_backend', 'broken', 'cooling', 'refusal_gate', 'not_one_shot', 'unusable', 'not_enabled']);

/** 过一会儿就好、而且有兜底的没成（core/assist.py PASSING）：橙字，写成“超时，按新开处理”，不当成要主人处理的错 */
const PASSING: Record<string, string> = { timeout: '超时', rate_limited: '限流', server_fault: '服务临时故障', request_hung: '请求挂住' };
/** 各功能没成时的兜底（分流按新开一件，整理专项等下一次，记忆自己长这一轮不记） */
const FALLBACK: Record<string, string> = { track: '按新开处理', tidy: '下次再整理', learn: '这一轮不记' };

/** ok 成了；warn 没成但有兜底（橙字）；bad 调了没成、要处理（红字）；off 没调模型（灰字） */
export type RecentTone = 'ok' | 'warn' | 'bad' | 'off';

export interface RecentLine {
  key: string;
  /** 功能 */
  feature: string;
  /** 用了谁：Harness · 模型；没问到谁是 — */
  who: string;
  /** 结果 */
  result: string;
  tone: RecentTone;
  /** 原因（成功是空串） */
  why: string;
  /** 耗时 */
  took: string;
  /** 时间（“3 分钟前”，主人点的加“· 你点的”） */
  when: string;
}

export function tookWords(ms: number): string {
  if (!ms || ms < 0) return '—';
  if (ms < 1000) return `${Math.round(ms)} 毫秒`;
  return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} 秒`;
}

/** 结果一句：成功；“超时，按新开处理”；“没成：登录失效或没有权限”；“没调模型：设置里选了不用模型” */
function resultOf(r: SettingsAssistRecent, tone: RecentTone): string {
  if (tone === 'ok') return '成功';
  if (tone === 'warn') return `${PASSING[r.code]}，${FALLBACK[r.feature] ?? '下次再试'}`;
  const head: string = tone === 'off' ? '没调模型' : '没成';
  return r.words ? `${head}：${r.words}` : head;
}

export function recentLine(r: SettingsAssistRecent, now: number): RecentLine {
  const notAsked: boolean = !r.ok && NOT_ASKED.has(r.code);
  const tone: RecentTone = r.ok ? 'ok' : notAsked ? 'off' : PASSING[r.code] ? 'warn' : 'bad';
  return {
    key: r.feature,
    feature: r.label,
    who: r.name ? `${r.name}${r.model ? ` · ${r.model}` : ''}` : '—',
    result: resultOf(r, tone),
    tone,
    why: r.ok ? '' : r.words,
    took: notAsked ? '—' : tookWords(r.ms),
    when: `${ago(r.at, now) || '—'}${r.manual ? ' · 你点的' : ''}`,
  };
}

/** 列哪几行、什么顺序（T898：调模型的后台功能只剩分流、整理专项、记忆自己长；Covey 那边是 app/assist.py SHOWN） */
export const SHOWN: readonly string[] = ['track', 'tidy', 'learn'];
const LABEL: Record<string, string> = { track: '分流', tidy: '整理专项', learn: '记忆自己长' };
/** 旧版 Covey 单独记的补话题要点，并进整理专项那一行（整理时先补要点再判断，取较新的一次） */
const ROW_OF: Record<string, string> = { backfill: 'tidy' };

/** 每个功能最近一次一行；旧版 Covey 还发来的、现在已下线（实时归并、巡逻）或不再调模型（看看、晚间候选、整理记忆）的几行不列 */
export function recentLines(rows: readonly SettingsAssistRecent[] | undefined, now: number): RecentLine[] {
  const latest: Map<string, SettingsAssistRecent> = new Map();
  for (const r of rows ?? []) {
    const key: string = ROW_OF[r.feature] ?? r.feature;
    if (!SHOWN.includes(key)) continue;
    const had: SettingsAssistRecent | undefined = latest.get(key);
    if (!had || r.at > had.at) latest.set(key, { ...r, feature: key, label: LABEL[key] ?? r.label });
  }
  return SHOWN.filter((key: string) => latest.has(key)).map((key: string) => recentLine(latest.get(key) as SettingsAssistRecent, now));
}
