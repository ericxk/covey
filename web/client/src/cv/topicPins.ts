/** 置顶（v59）：主人在网页侧栏钉住的话题。纯函数，单测在 scripts/topic-pins.test.mjs。
 *  只有普通话题（kind=topic）能置顶，Covey 推来的话题条目带 pinned_at（什么时候置顶的，秒）；置顶区按它从早到晚排，
 *  新置顶的排最后、已有的不挪。Covey 那边每个私聊最多 PIN_LIMIT 个（core/topic_pins.py LIMIT），侧栏超过 PIN_SHOWN 个时其余折起来。 */
import type { SnapshotTopic } from '@shared/api.interface';

export const PIN_LIMIT = 10;
export const PIN_SHOWN = 5;

export const isPinned = (t: Pick<SnapshotTopic, 'kind' | 'pinned_at'>): boolean =>
  t.kind === 'topic' && typeof t.pinned_at === 'number' && t.pinned_at > 0;

/** 置顶的话题，从早到晚（同一秒的按 key，顺序稳定）；最多 PIN_LIMIT 个 */
export function pinnedTopics<T extends Pick<SnapshotTopic, 'kind' | 'pinned_at' | 'key'>>(topics: readonly T[]): T[] {
  return topics
    .filter(isPinned)
    .sort((a: T, b: T) => (a.pinned_at as number) - (b.pinned_at as number) || a.key.localeCompare(b.key))
    .slice(0, PIN_LIMIT);
}

/** 侧栏置顶区画几行：不超过 PIN_SHOWN + 1 个就全画（只多一个不折），否则画 PIN_SHOWN 个、其余折成“其余 N 个置顶”；open 是展开了 */
export const pinsShown = (total: number, open: boolean): number => (open || total <= PIN_SHOWN + 1 ? total : PIN_SHOWN);
