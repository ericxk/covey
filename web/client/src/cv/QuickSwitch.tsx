/* ⌘K 快速切换（数据约定 v68）：居中一个框，打字时本地秒出话题、专项、页面和记忆，停笔约 0.2 秒再问服务端补对话正文和超过 30 天的话题。
 * ↑↓ 选、回车打开（打开成顶部的标签页）、⌘回车去搜索页看全部、Esc 关。侧栏的搜索框照旧只在侧栏里即时筛。
 * 怎么筛怎么排在 quickSwitch.ts，这里只管画和键盘。 */
import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Clock, FileText, FolderKanban, History, LayoutGrid, Search, StickyNote } from 'lucide-react';
import type { SearchResult } from '@shared/api.interface';
import { searchTerms } from '@shared/search';
import { hoverPrefetch, useMemoryIndex, useSearchResult, useSnapshot } from '@client/src/hooks/use-workbench';
import { codeHref, hrefIn, KIND_WORD, kindOf, searchTitles, type TitleHit } from './memoryCenter';
import { flatItems, moveIndex, quickSections, type QuickItem, type QuickSection } from './quickSwitch';
import { Marked } from './Marked';
import { TopicBadge } from './RoleAvatar';
import { Dot } from './ui';
import { portalRoot } from './useFloatingPop';
import { isMacPlatform } from './workTabs';
import './quickswitch.css';

/* 开关放在模块里：⌘K、侧栏的按钮、手机话题页的搜索都能叫它 */
let opened = false;
const subs = new Set<() => void>();
const setOpened = (v: boolean): void => {
  if (opened === v) return;
  opened = v;
  subs.forEach((f: () => void) => f());
};
export const openQuickSwitch = (): void => setOpened(true);
const useOpened = (): boolean =>
  useSyncExternalStore(
    (cb: () => void) => {
      subs.add(cb);
      return () => subs.delete(cb);
    },
    () => opened,
  );

/** 停笔多久再问服务端 */
const DEBOUNCE_MS = 220;

const ICONS: Record<QuickItem['kind'], React.ReactNode> = {
  topic: null,
  project: <FolderKanban aria-hidden="true" />,
  page: <LayoutGrid aria-hidden="true" />,
  memory: <StickyNote aria-hidden="true" />,
  turn: <FileText aria-hidden="true" />,
  archive: <History aria-hidden="true" />,
  all: <Search aria-hidden="true" />,
};

/** onClose(false)：去了别的页，焦点不回原处（原处多半在藏起来的页里） */
const Panel: React.FC<{ onClose: (restore?: boolean) => void }> = ({ onClose }) => {
  const nav = useNavigate();
  const qc = useQueryClient();
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const [q, setQ] = useState<string>('');
  const [asked, setAsked] = useState<string>('');
  const [active, setActive] = useState<number>(0);
  const composing = useRef<boolean>(false);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const { data: snap } = useSnapshot();
  const memIdx = useMemoryIndex().data?.data;
  useEffect(() => {
    const id: number = window.setTimeout(() => setAsked(q.trim()), DEBOUNCE_MS);
    return () => window.clearTimeout(id);
  }, [q]);
  const { data: found, isFetching } = useSearchResult(asked);
  const server: SearchResult | null = asked && asked === q.trim() ? found ?? null : null;
  const sections: QuickSection[] = useMemo(() => {
    const projects: Set<string> = new Set((snap?.projects ?? []).map((p) => p.key));
    const mem: TitleHit[] = memIdx?.on && q.trim() ? searchTitles(memIdx.titles, q.trim(), 4, projects) : [];
    return quickSections({
      q, topics: snap?.topics ?? [], projects: snap?.projects ?? [], hasButler: !!snap?.butler_key, server, now: Date.now() / 1000,
      memory: mem.map((m: TitleHit) => ({ code: m.code, title: m.title, kind: KIND_WORD[kindOf(m)], to: m.scope ? hrefIn(m.scope, m.code) : codeHref(m.code) })),
    });
  }, [q, snap, memIdx, server]);
  const items: QuickItem[] = flatItems(sections);
  const terms = useMemo(() => searchTerms(q), [q]);
  useEffect(() => setActive(0), [q]);
  const pick: number = Math.min(active, Math.max(items.length - 1, 0));
  useEffect(() => {
    list.current?.querySelector<HTMLElement>(`[data-i="${pick}"]`)?.scrollIntoView({ block: 'nearest' });
  }, [pick]);
  const go = (it: QuickItem | undefined): void => {
    if (!it) return;
    onClose(false);
    nav(it.to);
  };
  const onKey = (e: React.KeyboardEvent<HTMLInputElement>): void => {
    if (e.nativeEvent.isComposing || composing.current || e.keyCode === 229) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setActive(moveIndex(pick, e.key === 'ArrowDown' ? 1 : -1, items.length));
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== 'Enter') return;
    e.preventDefault();
    if ((e.metaKey || e.ctrlKey) && q.trim()) {
      onClose(false);
      nav(`/search?q=${encodeURIComponent(q.trim())}`);
      return;
    }
    go(items[pick]);
  };
  const waiting: boolean = !!q.trim() && (asked !== q.trim() || (isFetching && !server));
  let i = -1;
  return (
    <div className="qs-scrim" role="presentation" onMouseDown={(e: React.MouseEvent) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="qs" role="dialog" aria-modal="true" aria-label="快速切换" data-testid="quick-switch">
        <label className="qs-in">
          <Search aria-hidden="true" />
          <input
            ref={input}
            autoFocus
            value={q}
            placeholder="搜话题、专项、T 号或对话里的话"
            aria-label="快速切换"
            role="combobox"
            aria-expanded="true"
            aria-controls="qs-list"
            aria-activedescendant={items.length ? `qs-${pick}` : undefined}
            onCompositionStart={() => { composing.current = true; }}
            onCompositionEnd={() => { composing.current = false; }}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQ(e.target.value)}
            onKeyDown={onKey}
          />
          <kbd>Esc</kbd>
        </label>
        <div className="qs-list" id="qs-list" role="listbox" ref={list} aria-label="结果">
          {sections.map((s: QuickSection) => (
            <div key={s.key} className="qs-sec" role="group" aria-label={s.label || '全部结果'}>
              {s.label ? <div className="qs-h">{s.label}</div> : null}
              {s.items.map((it: QuickItem) => {
                i += 1;
                const n: number = i;
                const prefetch = it.kind === 'topic' && it.to.startsWith('/topics/') ? hoverPrefetch(qc, it.id.slice(2)) : {};
                return (
                  <div
                    key={it.id}
                    id={`qs-${n}`}
                    data-i={n}
                    role="option"
                    aria-selected={n === pick}
                    className={`qs-row${n === pick ? ' on' : ''}${it.kind === 'all' ? ' all' : ''}`}
                    onMouseMove={() => { if (n !== pick) setActive(n); }}
                    onClick={() => go(it)}
                    data-testid={`qs-${it.kind}`}
                    {...prefetch}
                  >
                    <span className="qs-ic">{it.number ? <TopicBadge number={it.number} /> : ICONS[it.kind]}</span>
                    <span className="qs-t">
                      <b><Marked text={it.title} terms={terms} /></b>
                      {it.sub ? <em><Marked text={it.sub} terms={terms} /></em> : null}
                    </span>
                    <span className="qs-m">
                      {it.tone ? <Dot tone={it.tone} /> : null}
                      {it.meta}
                      {it.fetch ? <span className="qs-fetch">取回</span> : null}
                    </span>
                    {n === pick ? <ArrowRight className="qs-go" aria-hidden="true" /> : null}
                  </div>
                );
              })}
            </div>
          ))}
          {q.trim() && !items.some((x: QuickItem) => x.kind !== 'all') && !waiting ? <p className="qs-empty">没有找到。试试别的词，或按 {mac ? '⌘回车' : 'Ctrl+回车'} 去搜索页。</p> : null}
        </div>
        <div className="qs-foot">
          <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
          <span><kbd>回车</kbd> 打开</span>
          <span><kbd>{mac ? '⌘' : 'Ctrl'}</kbd><kbd>回车</kbd> 全部结果</span>
          <span><kbd>{mac ? '⌥' : 'Alt'}</kbd><kbd>1–9</kbd> 切标签</span>
          <span className="qs-state" aria-live="polite">{waiting ? <><Clock aria-hidden="true" />在搜对话正文…</> : server?.more ? '对话只列了最近的会话' : ''}</span>
        </div>
      </div>
    </div>
  );
};

/** 挂在外壳上：⌘K / Ctrl+K 开关；开着时盖在整页上面，关了焦点回到原处 */
export const QuickSwitch: React.FC = () => {
  const open: boolean = useOpened();
  const back = useRef<HTMLElement | null>(null);
  const restore = useRef<boolean>(true);
  useEffect(() => {
    const on = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (!opened) back.current = document.activeElement as HTMLElement | null;
        setOpened(!opened);
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, []);
  useEffect(() => {
    if (open) {
      back.current = back.current ?? (document.activeElement as HTMLElement | null);
      return undefined;
    }
    const el: HTMLElement | null = back.current;
    back.current = null;
    if (restore.current && el && document.contains(el)) el.focus({ preventScroll: true });
    restore.current = true;
    return undefined;
  }, [open]);
  if (!open) return null;
  const close = (again: boolean = true): void => {
    restore.current = again;
    setOpened(false);
  };
  return createPortal(<Panel onClose={close} />, portalRoot());
};
