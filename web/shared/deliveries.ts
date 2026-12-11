/* 看板右栏「最近交付」（T973）：服务端 stats 查出来的行（近 24 小时每个普通话题最近做完的一轮）怎么理成页面要的样子。
 * 纯函数，服务端和单测（scripts/rail-data.test.mjs）共用。 */
import type { Deliveries, DeliveryItem, DeliveryState } from './api.interface';
/** 看板右栏「最近交付」：每个话题一行（已按时间倒序），列最近 DELIVERIES_SHOWN 个；话题数和已上线数按全部算。
 *  deployed 是那一轮交付里写了上线（话题自己写的；被别的话题顺带上线的不会补写，页面照实写“已合主干”） */
export const DELIVERIES_SHOWN = 8;
export function deliveriesOf(rows: { topic_key: string; number: number | null; title: string; at: number; head: string; artifacts: number; commit: string; deployed: string }[]): Deliveries {
  const items: DeliveryItem[] = rows.map((r) => ({
    topic_key: r.topic_key, number: r.number === null || r.number === undefined ? null : Number(r.number), title: r.title || '', at: Number(r.at) || 0,
    head: String(r.head || ''), artifacts: Number(r.artifacts) || 0, commit: String(r.commit || '').split(/\s+/)[0] || '', deployed: !!String(r.deployed || '').trim(),
  }));
  return { items: items.slice(0, DELIVERIES_SHOWN), topics: items.length, live: items.filter((i: DeliveryItem) => i.deployed).length };
}

const SHORT_COMMIT = /^[0-9a-f]{7,40}$/u;
/** 话题条目的 delivery_state（结果收件箱的层，Covey 的 core/delivery_state.py）：形状对才要，字段按类型挑；layer、label、kind 缺一不要 */
export function deliveryStateOf(raw: unknown): DeliveryState | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const d = raw as Record<string, unknown>;
  if (typeof d.layer !== 'string' || !d.layer || typeof d.label !== 'string' || typeof d.kind !== 'string') return undefined;
  const out: DeliveryState = { layer: d.layer, label: d.label, kind: d.kind };
  if (typeof d.stage === 'string' && d.stage) out.stage = d.stage;
  if (typeof d.phase === 'string' && d.phase) out.phase = d.phase;
  if (typeof d.detail === 'string' && d.detail) out.detail = d.detail;
  if (typeof d.measured === 'boolean') out.measured = d.measured;
  if (d.held === true) out.held = true;
  const commits: string[] = Array.isArray(d.commits) ? d.commits.filter((c: unknown): c is string => typeof c === 'string' && SHORT_COMMIT.test(c)) : [];
  if (commits.length) out.commits = commits;
  if (typeof d.commits_more === 'number' && Number.isInteger(d.commits_more) && d.commits_more > 0) out.commits_more = d.commits_more;
  return out;
}
