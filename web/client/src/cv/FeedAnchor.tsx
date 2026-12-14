import React from 'react';
import type * as F from './scrollFollow';

/** 能当锚点的行：一轮对话（用户的话、回答）、动作行与协作块、动态组；日期分隔线和未读线会随前后行重建，不拿来锚 */
const ROW = '[data-seq], .act-wrap, .act-cl';

interface Props {
  box: React.RefObject<HTMLDivElement>;
  fs: React.MutableRefObject<F.Follow>;
  /** 这次重画要不要稳住阅读位置（useFeedScroll steady）：跟随贴底时、还没落好位时不管 */
  steady: () => boolean;
  /** 对话区每次重画都跟着变的值（画出来的行），让它和 Conversation 一起更新 */
  rows: unknown;
}

interface Snap {
  el: HTMLElement;
  off: number;
}

/** 每次重画前采集最多 3 条可见行作为锚点候选，防止顶端单条动作行向上并入新动态组被卸载后丢失锚定 */
const ANCHOR_CANDIDATES = 3;

/**
 * 对话区一次重画前后，视口里第一条可见的行在屏幕上不动：重画前（DOM 还没改）记下它离滚动区上沿多远，
 * 改完量一次，差多少就把 scrollTop 补多少。
 *
 * 上面插进一段（扩窗、取到更早的对话）、续载条换状态、上方某轮变高变矮，浏览器自己的滚动锚定大多会补；
 * 它不补的情况（停在 scrollTop 0、变高的正好是视口顶端那一行、顶端单行并入动态组）这里补齐，已经补过的量出来差 0，不再动。
 * 重画前后在同一个任务里，中间没有滚动事件，量出来的差只是这次重画造成的，不会把你正在甩的那段路程抹掉。
 */
export class FeedAnchor extends React.Component<Props> {
  getSnapshotBeforeUpdate(): Snap[] | null {
    const feed: HTMLDivElement | null = this.props.box.current;
    const col: Element | null | undefined = feed?.firstElementChild;
    if (!feed || !col || !this.props.steady()) return null;
    const top: number = feed.getBoundingClientRect().top;
    const snaps: Snap[] = [];
    for (const el of col.children) {
      if (!(el instanceof HTMLElement) || !el.matches(ROW)) continue;
      const r: DOMRect = el.getBoundingClientRect();
      if (r.bottom > top + 1) {
        snaps.push({ el, off: r.top - top });
        if (snaps.length >= ANCHOR_CANDIDATES) break;
      }
    }
    return snaps.length ? snaps : null;
  }

  componentDidUpdate(_prev: Props, _state: unknown, snaps: Snap[] | null): void {
    const feed: HTMLDivElement | null = this.props.box.current;
    if (!snaps || !feed) return;
    const snap: Snap | undefined = snaps.find((s: Snap) => s.el.isConnected);
    if (!snap) return;
    const d: number = snap.el.getBoundingClientRect().top - feed.getBoundingClientRect().top - snap.off;
    if (Math.abs(d) < 1) return;
    feed.scrollTop += d;
    this.props.fs.current = { ...this.props.fs.current, ownTop: feed.scrollTop, lastTop: feed.scrollTop };
  }

  render(): null {
    return null;
  }
}
