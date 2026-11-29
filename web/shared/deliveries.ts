/* 看板右栏「最近交付」（T973）：服务端 stats 查出来的行（近 24 小时每个普通话题最近做完的一轮）怎么理成页面要的样子。
 * 纯函数，服务端和单测（scripts/rail-data.test.mjs）共用。 */
import type { Deliveries, DeliveryItem } from './api.interface';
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
