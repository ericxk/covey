/**
 * ⌘K / Ctrl+K 任务快速检索面板（第一步范围）：
 * 仅检索当前本地 EntityStore 任务、T 号直达、远端任务命中与“回到任务列表”快捷动作，
 * 避开中文输入法组字期间（isComposing）的误提交。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { List, Search } from 'lucide-react';
import type { SearchResultItem } from '@v2/shared';
import type { HubClient } from '@v2/net';
import { useAllTopicIds, useShellUi, useStore } from '@v2/store';
import { cn, Dialog, DialogContent, TopicTag } from '@v2/ui';
import { buildTopicNumberPath, buildTopicPath } from '../routeTable';

interface PaletteItem {
  key: string;
  kind: 'topic' | 'action';
  title: string;
  subtitle?: string;
  topicNumber?: number | null;
  path: string;
  tab?: {
    id: string;
    title: string;
    kind: 'cockpit' | 'topic';
  };
}

const HOME_ACTION: PaletteItem = {
  key: 'act:tasks',
  kind: 'action',
  title: '回到任务列表',
  subtitle: '查看全部任务与待处理问题卡',
  path: '/',
  tab: { id: 'cockpit', title: '任务列表', kind: 'cockpit' },
};

export interface CommandPaletteProps {
  hubClient?: HubClient;
}

export function CommandPalette({ hubClient }: CommandPaletteProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const ui = useShellUi();
  const allTopicIds = useAllTopicIds();

  const [query, setQuery] = React.useState('');
  const [selectedIndex, setSelectedIndex] = React.useState(0);
  const [remoteItems, setRemoteItems] = React.useState<readonly SearchResultItem[]>([]);
  const composingRef = React.useRef(false);
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const itemRefs = React.useRef<Array<HTMLButtonElement | null>>([]);

  React.useEffect(() => {
    if (!ui.commandPaletteOpen) {
      setQuery('');
      setSelectedIndex(0);
      setRemoteItems([]);
    }
  }, [ui.commandPaletteOpen]);

  React.useEffect(() => {
    const q = query.trim();
    if (!ui.commandPaletteOpen || !hubClient || q.length < 2) {
      setRemoteItems([]);
      return undefined;
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      hubClient
        .search({ q, limit: 12 }, ctrl.signal)
        .then((res) => setRemoteItems(res.items ?? []))
        .catch(() => {
          /* 远端检索不可用时静默保留本地索引结果 */
        });
    }, 180);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [hubClient, query, ui.commandPaletteOpen]);

  const items = React.useMemo<PaletteItem[]>(() => {
    const q = query.trim().toLowerCase();
    const numberMatch = /^t?(\d+)$/iu.exec(q);
    const out: PaletteItem[] = [];
    const seen = new Set<string>();

    if (numberMatch) {
      const num = Number(numberMatch[1]);
      if (num >= 1) {
        const localId = store.getTopicIdByNumber(num);
        const path = localId ? buildTopicPath(localId) : buildTopicNumberPath(num);
        out.push({
          key: `num:${num}`,
          kind: 'topic',
          title: localId ? store.getEntity('topic', localId)?.title || `T${num}` : `按号直达 T${num}`,
          subtitle: localId ? '本地已加载任务' : '按 T 号从服务端解析打开',
          topicNumber: num,
          path,
          tab: {
            id: localId ? `topic:${localId}` : `topic-num:${num}`,
            title: `T${num}`,
            kind: 'topic',
          },
        });
        if (localId) seen.add(`topic:${localId}`);
      }
    }

    for (const tid of allTopicIds) {
      const t = store.getEntity('topic', tid);
      if (!t) continue;
      const hit =
        !q ||
        t.title.toLowerCase().includes(q) ||
        (t.number !== null && `t${t.number}`.includes(q)) ||
        (t.summary ? t.summary.toLowerCase().includes(q) : false);
      if (!hit) continue;
      const key = `topic:${t.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({
        key,
        kind: 'topic',
        title: t.title || '未命名话题',
        subtitle: t.summary,
        topicNumber: t.number,
        path: buildTopicPath(t.id),
        tab: { id: key, title: t.title || '任务详情', kind: 'topic' },
      });
      if (out.length >= 24) break;
    }

    for (const r of remoteItems) {
      if (r.kind === 'topic') {
        const key = `topic:${r.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          key,
          kind: 'topic',
          title: r.title,
          subtitle: r.snippet,
          topicNumber: r.number ?? null,
          path: buildTopicPath(r.id),
          tab: { id: key, title: r.title, kind: 'topic' },
        });
      } else if (r.kind === 'turn' || r.kind === 'question') {
        const key = `${r.kind}:${r.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const path =
          typeof r.number === 'number' && Number.isFinite(r.number) && r.number >= 1
            ? buildTopicNumberPath(r.number)
            : buildTopicPath(r.id);
        out.push({
          key,
          kind: 'topic',
          title: r.title,
          subtitle: r.snippet ?? (r.kind === 'question' ? '待处理问题卡' : '历史轮次命中'),
          topicNumber: r.number ?? null,
          path,
          tab: { id: key, title: r.title, kind: 'topic' },
        });
      }
    }

    if (
      !q ||
      HOME_ACTION.title.toLowerCase().includes(q) ||
      (HOME_ACTION.subtitle && HOME_ACTION.subtitle.toLowerCase().includes(q))
    ) {
      out.push(HOME_ACTION);
    }

    return out;
  }, [allTopicIds, query, remoteItems, store]);

  const activeIndex = items.length === 0 ? -1 : Math.min(selectedIndex, items.length - 1);

  React.useEffect(() => {
    if (!ui.commandPaletteOpen || activeIndex < 0) return;
    itemRefs.current[activeIndex]?.scrollIntoView?.({ block: 'nearest' });
  }, [activeIndex, ui.commandPaletteOpen]);

  const selectItem = (item: PaletteItem): void => {
    if (item.tab) {
      store.openWorkTab({
        id: item.tab.id,
        path: item.path,
        title: item.tab.title,
        kind: item.tab.kind,
        preview: item.kind === 'topic',
        topicNumber: item.topicNumber,
      });
    }
    store.setCommandPaletteOpen(false);
    navigate(item.path);
  };

  return (
    <Dialog
      open={ui.commandPaletteOpen}
      onOpenChange={(open) => store.setCommandPaletteOpen(open)}
    >
      <DialogContent
        title="搜索任务或输入 T 号"
        position="top"
        size="lg"
        zLayer="command"
        hideHeader
        noPadding
      >
        <div className="flex items-center gap-2 border-b border-line px-4 py-3">
          <Search className="size-4 shrink-0 text-ink-3" />
          <input
            ref={inputRef}
            autoFocus
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setSelectedIndex(0);
            }}
            onCompositionStart={() => {
              composingRef.current = true;
            }}
            onCompositionEnd={() => {
              composingRef.current = false;
            }}
            onKeyDown={(e) => {
              if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === 'ArrowDown') {
                e.preventDefault();
                setSelectedIndex((i) => (items.length === 0 ? 0 : (i + 1) % items.length));
              } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setSelectedIndex((i) =>
                  items.length === 0 ? 0 : (i - 1 + items.length) % items.length,
                );
              } else if (e.key === 'Enter' && activeIndex >= 0) {
                e.preventDefault();
                selectItem(items[activeIndex]);
              }
            }}
            placeholder="输入 T 号或任务关键词…"
            className="w-full min-w-0 border-0 bg-transparent text-[15px] text-ink outline-none placeholder:text-placeholder pointer-coarse:text-[16px]"
          />
          <span className="hidden rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-3 md:inline">
            ESC
          </span>
        </div>

        <div className="max-h-[380px] overflow-y-auto p-2">
          {items.length === 0 ? (
            <div className="px-3 py-8 text-center text-[13px] text-ink-3">
              没有找到匹配任务，可以输入完整 T 号（如 T12）按号定位。
            </div>
          ) : (
            items.map((item, idx) => (
              <button
                key={item.key}
                ref={(el) => {
                  itemRefs.current[idx] = el;
                }}
                type="button"
                onMouseEnter={() => setSelectedIndex(idx)}
                onClick={() => selectItem(item)}
                className={cn(
                  'v2-focus flex min-h-10 w-full cursor-pointer items-center gap-2.5 rounded-ctl border-0 px-3 py-2 text-left transition-colors pointer-coarse:min-h-(--v2-hit)',
                  idx === activeIndex ? 'bg-hover text-ink' : 'bg-transparent text-ink-2',
                )}
              >
                {item.kind === 'topic' ? (
                  <TopicTag number={item.topicNumber} />
                ) : (
                  <List className="size-4 shrink-0 text-ink-3" />
                )}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[14px] font-medium text-ink">
                    {item.title}
                  </span>
                  {item.subtitle ? (
                    <span className="block truncate text-[12px] text-ink-3">{item.subtitle}</span>
                  ) : null}
                </span>
              </button>
            ))
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
