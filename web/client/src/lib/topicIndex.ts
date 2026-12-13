/* 编号 → 话题的小表：正文里的 T12 链到那个话题。
 * 合并两层来源：近期快照（syncTopicIndex，优先）与全部话题索引（mergeCatalogTopicIndex，补齐更早话题）。
 * 只在“编号:key”的集合实际变化时才换一张新表，其余时候 Markdown 不重画。 */
import { create } from 'zustand';
import type { SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';

export interface TopicIndex {
  /** “编号:key”排好序连起来：表的版本，Markdown 的渲染缓存按它分 */
  sig: string;
  byNumber: ReadonlyMap<number, string>;
}

const EMPTY: TopicIndex = { sig: '', byNumber: new Map<number, string>() };
export const useTopicIndexStore = create<TopicIndex>(() => EMPTY);

/** 话题编号的签名：普通话题里有编号的 */
export function topicSig(topics: readonly SnapshotTopic[]): { sig: string; pairs: [number, string][] } {
  const pairs: [number, string][] = [];
  for (const t of topics) if (t.number !== null && t.number !== undefined && t.kind === 'topic') pairs.push([t.number, t.key]);
  pairs.sort((a: [number, string], b: [number, string]) => a[0] - b[0] || (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  return { sig: pairs.map((p: [number, string]) => `${p[0]}:${p[1]}`).join(','), pairs };
}

let lastTopics: readonly SnapshotTopic[] | null = null;
let snapSig = '';
let snapPairs: [number, string][] = [];
const catalogByNum = new Map<number, string>();
let catalogVersion = 0;

function publishIndex(): void {
  const sig: string = catalogVersion === 0 ? snapSig : `${snapSig}|c${catalogVersion}`;
  if (sig === useTopicIndexStore.getState().sig) return;
  const merged = new Map<number, string>(catalogByNum);
  for (const [num, key] of snapPairs) merged.set(num, key);
  useTopicIndexStore.setState({ sig, byNumber: merged });
}

/** 快照到了：话题数组换了才算签名，签名变了才换表 */
export function syncTopicIndex(topics: readonly SnapshotTopic[] | undefined): void {
  if (!topics || topics === lastTopics) return;
  lastTopics = topics;
  const next = topicSig(topics);
  if (next.sig === snapSig) return;
  snapSig = next.sig;
  snapPairs = next.pairs;
  publishIndex();
}

/** 全部话题索引页到了：补齐更早话题的 T 号映射，近期快照优先覆盖同号项 */
export function mergeCatalogTopicIndex(rows: readonly Pick<TopicCatalogRow, 'key' | 'number'>[]): void {
  let changed = false;
  for (const r of rows) {
    if (r.number === null || r.number === undefined || !r.key) continue;
    if (catalogByNum.get(r.number) !== r.key) {
      catalogByNum.set(r.number, r.key);
      changed = true;
    }
  }
  if (!changed) return;
  catalogVersion += 1;
  publishIndex();
}

/** 从更早话题层拿掉这几行（核实后真删了、或又回到近期的话题）：只拿号还指着这个 key 的，别的话题占了这个号不动 */
export function dropCatalogTopicIndex(rows: readonly Pick<TopicCatalogRow, 'key' | 'number'>[]): void {
  let changed = false;
  for (const r of rows) {
    if (r.number === null || r.number === undefined || catalogByNum.get(r.number) !== r.key) continue;
    catalogByNum.delete(r.number);
    changed = true;
  }
  if (!changed) return;
  catalogVersion += 1;
  publishIndex();
}

/** 清空索引表中的更早话题层（测试重置用） */
export function clearCatalogTopicIndex(): void {
  if (catalogByNum.size === 0 && catalogVersion === 0) return;
  catalogByNum.clear();
  catalogVersion = 0;
  publishIndex();
}
