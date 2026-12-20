/**
 * ⌘K / Ctrl+K 统一全库检索面板：
 * 即时检索本地 EntityStore 话题/专项/快捷导航，支持按层筛选、键盘上下选择，
 * 避开中文输入法选词组字期间（isComposing）的误提交，并可按需接入 hubClient.search()。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { Bot, Compass, Folder, Globe, Search, Settings, Terminal } from 'lucide-react';
import type { SearchResultItem } from '@v2/shared';
import type { HubClient } from '@v2/net';
import { useAllTopicIds, useProjectIds, useShellUi, useStore } from '@v2/store';
import { cn, Dialog, DialogContent, Segmented, TopicTag } from '@v2/ui';
import { buildProjectPath, buildTopicNumberPath, buildTopicPath } from '../routeTable';

type FilterKind = 'all' | 'topics' | 'projects' | 'actions';

interface PaletteItem {
  key: string;
  kind: 'topic' | 'project' | 'action';
  title: string;
  subtitle?: string;
  topicNumber?: number | null;
  path: string;
  tab?: {
    id: string;
    title: string;
    kind: 'cockpit' | 'butler' | 'topic' | 'project' | 'browser' | 'settings' | 'other';
  };
}

const QUICK_ACTIONS: readonly PaletteItem[] = [
  {
    key: 'act:cockpit',
    kind: 'action',
    title: '回到驾驶舱',
    subtitle: '查看待处理问题卡与在手话题',
    path: '/',
    tab: { id: 'cockpit', title: '驾驶舱', kind: 'cockpit' },
  },
  {
    key: 'act:butler',
    kind: 'action',
    title: '打开管家',
    subtitle: '大厅总入口与同时在做的事',
    path: '/butler',
    tab: { id: 'butler', title: '管家', kind: 'butler' },
  },
  {
    key: 'act:browser',
    kind: 'action',
    title: '打开网页签',
    subtitle: '常驻浏览器直连视图',
    path: '/browser',
    tab: { id: 'browser', title: '网页签', kind: 'browser' },
  },
  {
    key: 'act:settings',
    kind: 'action',
    title: '打开设置',
    subtitle: '通行密钥、设备与推送设置',
    path: '/settings',
    tab: { id: 'settings', title: '设置', kind: 'settings' },
  },
];

export interface CommandPaletteProps {
  hubClient?: HubClient;
}

export function CommandPalette({ hubClient }: CommandPaletteProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const ui = useShellUi();
  const allTopicIds = useAllTopicIds();
  const projectIds = useProjectIds();

  const [query, setQuery] = React.useState('');
  const [filter, setFilter] = React.useState<FilterKind>('all');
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

    if (numberMatch && (filter === 'all' || filter === 'topics')) {
      const num = Number(numberMatch[1]);
      if (num >= 1) {
        const localId = store.getTopicIdByNumber(num);
        const path = localId ? buildTopicPath(localId) : buildTopicNumberPath(num);
        out.push({
          key: `num:${num}`,
          kind: 'topic',
          title: localId ? store.getEntity('topic', localId)?.title || `T${num}` : `按号直达 T${num}`,
          subtitle: localId ? '本地已加载话题' : '按 T 号从服务端解析打开',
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

    if (filter === 'all' || filter === 'topics') {
      for (const tid of allTopicIds) {
        const t = store.getEntity('topic', tid);
        if (!t) continue;
        const hit =
          !q ||
          t.title.toLowerCase().includes(q) ||
          (t.number !== null && `t${t.number}`.includes(q));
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
          tab: { id: key, title: t.title || '话题', kind: 'topic' },
        });
        if (out.length >= 24) break;
      }
    }

    if (filter === 'all' || filter === 'projects') {
      for (const pid of projectIds) {
        const p = store.getEntity('project', pid);
        if (!p) continue;
        if (q && !p.title.toLowerCase().includes(q)) continue;
        const key = `project:${p.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          key,
          kind: 'project',
          title: p.title,
          subtitle: p.mode === 'group' ? '手动分组' : '专项负责人',
          path: buildProjectPath(p.id),
          tab: { id: key, title: p.title, kind: 'project' },
        });
      }
    }

    for (const r of remoteItems) {
      if (r.kind === 'topic' && (filter === 'all' || filter === 'topics')) {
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
      } else if (r.kind === 'project' && (filter === 'all' || filter === 'projects')) {
        const key = `project:${r.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push({
          key,
          kind: 'project',
          title: r.title,
          subtitle: r.snippet,
          path: buildProjectPath(r.id),
          tab: { id: key, title: r.title, kind: 'project' },
        });
      } else if ((r.kind === 'turn' || r.kind === 'question') && (filter === 'all' || filter === 'topics')) {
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

    if (filter === 'all' || filter === 'actions') {
      for (const act of QUICK_ACTIONS) {
        if (
          !q ||
          act.title.toLowerCase().includes(q) ||
          (act.subtitle && act.subtitle.toLowerCase().includes(q))
        ) {
          out.push(act);
        }
      }
    }

    return out;
  }, [allTopicIds, filter, projectIds, query, remoteItems, store]);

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
        title="搜索话题、专项或命令"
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
            placeholder="输入 T 号、话题关键词或快捷动作…"
            className="w-full min-w-0 border-0 bg-transparent text-[15px] text-ink outline-none placeholder:text-placeholder pointer-coarse:text-[16px]"
          />
          <span className="hidden rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-3 md:inline">
            ESC
          </span>
        </div>

        <div className="flex items-center justify-between border-b border-line bg-page px-4 py-2">
          <Segmented<FilterKind>
            label="搜索范围"
            size="sm"
            value={filter}
            onValueChange={(next) => {
              setFilter(next);
              setSelectedIndex(0);
              requestAnimationFrame(() => inputRef.current?.focus());
            }}
            items={[
              { value: 'all', label: '全部' },
              { value: 'topics', label: '话题' },
              { value: 'projects', label: '专项' },
              { value: 'actions', label: '快捷' },
            ]}
          />
          <span className="text-[12px] text-ink-3 tabular-nums">{items.length} 项</span>
        </div>

        <div className="max-h-[380px] overflow-y-auto p-2">
          {items.length === 0 ? (
            <div className="px-3 py-8 text-center text-[13px] text-ink-3">
              没有找到匹配结果，可以输入完整 T 号（如 T12）直接按号定位。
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
                ) : item.kind === 'project' ? (
                  <Folder className="size-4 shrink-0 text-brand-ink" />
                ) : item.path === '/' ? (
                  <Compass className="size-4 shrink-0 text-ink-3" />
                ) : item.path === '/butler' ? (
                  <Bot className="size-4 shrink-0 text-ink-3" />
                ) : item.path === '/browser' ? (
                  <Globe className="size-4 shrink-0 text-ink-3" />
                ) : item.path === '/settings' ? (
                  <Settings className="size-4 shrink-0 text-ink-3" />
                ) : (
                  <Terminal className="size-4 shrink-0 text-ink-3" />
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
