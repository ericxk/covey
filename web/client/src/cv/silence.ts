/** 首包长静默「看诊断」的内容：把 Covey 查到的停在哪一步、线路、最近报错和备用拼成一行一条。纯函数，单测在 scripts/silence.test.mjs。 */
import type { TopicSilence } from '@shared/api.interface';
import { waitText } from './format';

export interface SilenceRow {
  key: 'stage' | 'quiet' | 'route' | 'error' | 'backup';
  name: string;
  text: string;
}

/** 没有可切的备用时要不要带去设置页：换个模型帮得上、又没有能接手的备用才带 */
export const silenceNeedsBackup = (s: TopicSilence): boolean => s.switchable && !s.switching && !s.backup;

/** 能不能点「切备用重试」 */
export const silenceCanSwitch = (s: TopicSilence): boolean => s.switchable && !s.switching && Boolean(s.backup);

function backupText(s: TopicSilence): string {
  if (s.switching) return '正在停下这一轮，随后用备用模型重试';
  if (!s.switchable) return s.stage === 'thinking' ? '模型在干活，不用切' : '还没轮到模型，切了也帮不上';
  if (s.backup) return `点「切备用重试」会停下这一轮，重新做时用 ${s.backup}`;
  return `现在没有能切的：${s.backup_why || '没有设置备用模型'}`;
}

export function silenceRows(s: TopicSilence, now: number): SilenceRow[] {
  const error: string = [s.code_words || s.code || '', s.code_at ? `（${s.code_at}）` : ''].join('');
  return [
    { key: 'stage', name: '停在哪', text: s.detail ? `${s.words}。${s.detail}` : s.words },
    { key: 'quiet', name: '静默', text: waitText(Math.max(0, now - s.since)) },
    ...(s.route ? [{ key: 'route' as const, name: '线路', text: s.route }] : []),
    { key: 'error', name: '最近报错', text: s.code ? error : '这条线路半小时内没有报错记录' },
    { key: 'backup', name: '备用', text: backupText(s) },
  ];
}
