import React, { useContext, useState } from 'react';
import { Check, Copy, Forward, MoreHorizontal, Share2 } from 'lucide-react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import type { TurnRanWith, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useMemoryIndex } from '@client/src/hooks/use-workbench';
import { Sheet } from './m/Sheet';
import { codeHref, turnMemoryRows, type TurnMemoryRow } from './memoryCenter';
import { turnStats } from './lib';
import { fmtDur, fmtTok } from './format';
import { criteriaSummary, deliveryBits } from './deliveryWords';
import './webops.css';
import './launch.css';
import { copyText } from '@client/src/lib/clipboard';

/* 回答下面的输入、输出两行和「复制」（T645）：话题页、大厅的回答和大厅里展开的话题结论（回带）共用，和飞书答案卡、回带卡一样 */

/** 回答下面一行的“输入”：Harness ｜ 供应商 ｜ 模型 ｜ 思考 ｜ 工作区（v27 ran_with，没有的不写） */
function inputBits(r: TurnRanWith | undefined): string[] {
  if (!r) return [];
  return [r.harness, r.provider, r.model, r.effort ? `思考 ${r.effort}` : '', r.workspace]
    .filter((x): x is string => !!x);
}

/** “输出”：用时 ｜ 速度 ｜ token ｜ 缓存命中（缓存读到的占输入的几成） */
function outputBits(t: TurnView): string[] {
  const out: string[] = [];
  const secs: number | null | undefined = turnStats(t)?.seconds ?? t.seconds;
  if (secs) out.push(`用时 ${fmtDur(secs)}`);
  if (t.speed) out.push(`${Math.round(t.speed)} token/s`);
  if (t.usage?.total) out.push(`token ${fmtTok(t.usage.total)}`);
  const input: number = t.usage?.input ?? 0;
  if (input > 0 && t.usage?.cache_read !== undefined) out.push(`缓存命中 ${((t.usage.cache_read / input) * 100).toFixed(1)}%`);
  return out;
}

/** 回答页脚上的「分享 / 转负责人」动作上下文：由 Conversation 稳定提供，避免打断 React.memo */
export interface TurnActions {
  onShare: (turnKey: string) => void;
  onForward: (turnKey: string) => void;
}
export const TurnActionsCtx = React.createContext<TurnActions | null>(null);

/** 回答下面的页脚。T1157（石墨/纸面换视觉，用户 12-02 定）起默认只留一行：用时 · 复制 · 详情；
 *  输入（用的什么配置）、记忆（带了几条）、输出（速度、token、缓存命中）收进「详情」，点开才是原来那几行，两个字左对齐。
 *  改动（提交、部署、自检）和完成标准是结论，照常露在外面。 */
export const AnswerFoot: React.FC<{
  turn: TurnView;
  /** 复制什么（默认是回答正文）；停住那一轮正文是停下时的原话、不画，复制的是原因和技术详情 */
  copy?: { text: string; label: string };
}> = ({ turn, copy: what }) => {
  const desktop: boolean = useIsDesktop();
  const actions = useContext(TurnActionsCtx);
  const [done, setDone] = useState<boolean>(false);
  const [open, setOpen] = useState<boolean>(false);
  const [memOpen, setMemOpen] = useState<boolean>(false);
  const [more, setMore] = useState<boolean>(false);
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);
  const rows: { label: string; tip: string; bits: string[] }[] = [
    { label: '输入', tip: '这一轮用的配置', bits: inputBits(turn.ran_with) },
    { label: '输出', tip: '这一轮的用时和用量', bits: outputBits(turn) },
    // v34：和飞书答案卡一样，改了代码的一轮再加一行“改动 提交号 ｜ 部署到哪 ｜ 已自检”
    { label: '改动', tip: turn.delivery?.verified ? `自检：${turn.delivery.verified}` : '这一轮的提交和部署', bits: deliveryBits(turn.delivery) },
  ].filter((r) => r.bits.length > 0);
  // v34：完成标准一行：几条满足，点开是每一条和它的依据
  const crit = criteriaSummary(turn.criteria);
  // v43：这一轮带了几条记忆；点开先列“用到”的，再列这一轮带入的全部短码，每条是链接，去记忆中心按短码看
  const mem = turn.memory && (turn.memory.count > 0 || turn.memory.used.length > 0 || turn.memory.codes.length > 0) ? turn.memory : null;
  const memIndex = useMemoryIndex(memOpen || sheetOpen).data?.data;
  const memRows = mem ? turnMemoryRows(mem, memIndex?.titles) : null;
  const memCount: number = mem ? Math.max(mem.count, mem.codes.length) : 0;
  // 有短码或用到的条目才能展开；旧格式的任务记录只记了 M 号、没有短码时只写“带了 N 条”，不给一个点开是空的按钮
  const memCanOpen: boolean = !!memRows && (memRows.used.length > 0 || memRows.carried.length > 0);
  const memText: string = mem ? `带了 ${memCount} 条记忆${mem.used.length ? ` · 用到 ${mem.used.length} 条` : ''}` : '';
  const memItem = (r: TurnMemoryRow, i: number): React.ReactNode => (
    <span key={`${r.code}-${i}`}>
      {r.code ? <Link to={codeHref(r.code)}>{r.title || '查看这条记忆'}</Link> : r.title}
    </span>
  );
  const memRow: React.ReactNode = mem && memRows ? (
    <>
      <div className="afoot-row" key="memory">
        <b>记忆</b>
        <span className="afoot-bits">
          {memCanOpen ? (
            <button type="button" className="afoot-crit" aria-expanded={memOpen} onClick={() => setMemOpen(!memOpen)}>
              {memText}{memOpen ? ' · 收起' : ' · 展开'}
            </button>
          ) : <span>{memText}</span>}
        </span>
      </div>
      {memOpen && memCanOpen ? (
        <div className="afoot-list">
          {memRows.used.length ? <b className="afoot-sub">用到</b> : null}
          {memRows.used.map(memItem)}
          {memRows.carried.length ? <b className="afoot-sub">{memRows.used.length ? '还带入了' : '带入了'}</b> : null}
          {memRows.carried.map(memItem)}
        </div>
      ) : null}
    </>
  ) : null;
  const copy = (): void => {
    void copyText(what?.text ?? turn.body, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('没复制上，请手动选中');
        return;
      }
      setDone(true);
      window.setTimeout(() => setDone(false), 1500);
    });
  };
  const button: React.ReactNode = (
    <button type="button" className="afoot-copy" onClick={copy} title={what?.label ?? '复制这条回答'} aria-label={what?.label ?? '复制这条回答'}>
      {done ? <Check /> : <Copy />}
      <span>{done ? '已复制' : '复制'}</span>
    </button>
  );
  // 默认那一行：用时（没有就不写）、复制、详情（有可展开的才给）
  const took: string | undefined = outputBits(turn).find((x: string) => x.startsWith('用时 '));
  const detail = rows.filter((r) => r.label !== '改动');
  const change = rows.find((r) => r.label === '改动');
  const hasMore: boolean = detail.length > 0 || !!memRow;
  const rowOf = (r: { label: string; tip: string; bits: string[] }): React.ReactNode => (
    <div className="afoot-row" key={r.label}>
      <b>{r.label}</b>
      <span className="afoot-bits">{r.bits.map((x: string, j: number) => <span key={j} title={r.tip}>{x}</span>)}</span>
    </div>
  );
  const hasSheet: boolean = !desktop && (Boolean(actions && turn.key) || hasMore);
  return (
    <div className="afoot">
      <div className="afoot-row afoot-sum">
        <span className="afoot-bits">
          {took ? <span className={desktop ? undefined : 'afoot-took'} title="这一轮的用时">{took}</span> : null}
          {button}
          {desktop ? (
            <>
              {actions && turn.key ? (
                <>
                  <button
                    type="button"
                    className="afoot-copy"
                    onClick={() => actions.onShare(turn.key)}
                    title="分享为长图、飞书文档或网页"
                    aria-label="分享这条对话"
                    data-testid="turn-share"
                  >
                    <Share2 />
                    <span>分享</span>
                  </button>
                  <button
                    type="button"
                    className="afoot-copy"
                    onClick={() => actions.onForward(turn.key)}
                    title="转发给特定专项负责人"
                    aria-label="转发给负责人"
                    data-testid="turn-forward"
                  >
                    <Forward />
                    <span>转负责人</span>
                  </button>
                </>
              ) : null}
              {hasMore ? (
                <button type="button" className="afoot-crit afoot-more" aria-expanded={more} onClick={() => setMore(!more)}>
                  {more ? '收起' : '详情'}
                </button>
              ) : null}
            </>
          ) : (
            <>
              {actions && turn.key ? (
                <button
                  type="button"
                  className="afoot-copy"
                  onClick={() => actions.onForward(turn.key)}
                  title="转发给特定专项负责人"
                  aria-label="转交"
                  data-testid="turn-forward"
                >
                  <Forward />
                  <span>转交</span>
                </button>
              ) : null}
              {hasSheet ? (
                <button
                  type="button"
                  className="afoot-mbtn"
                  aria-label="更多操作与详情"
                  aria-expanded={sheetOpen}
                  onClick={() => setSheetOpen(true)}
                  data-testid="afoot-more-sheet"
                >
                  <MoreHorizontal aria-hidden="true" />
                </button>
              ) : null}
            </>
          )}
        </span>
      </div>
      {desktop && more ? (
        <>
          {detail.some((r) => r.label === '输入') ? null : memRow}
          {detail.map((r) => (
            <React.Fragment key={r.label}>
              {rowOf(r)}
              {r.label === '输入' ? memRow : null}
            </React.Fragment>
          ))}
        </>
      ) : null}
      {hasSheet ? (
        <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title="这条回答">
          <div className="tm-list">
            {actions && turn.key ? (
              <button
                type="button"
                className="tm-item"
                data-testid="turn-share"
                onClick={() => {
                  setSheetOpen(false);
                  actions.onShare(turn.key);
                }}
              >
                <Share2 aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>分享这条对话</span>
                  <span className="tm-item-sub">生成长图、飞书文档或网页链接</span>
                </span>
              </button>
            ) : null}
          </div>
          {hasMore ? (
            <div className="afoot-sheet-sec">
              {detail.map((r) => (
                <div className="afoot-sheet-row" key={r.label}>
                  <b>{r.label}</b>
                  <span>{r.bits.join(' ｜ ')}</span>
                </div>
              ))}
              {mem && memRows ? (
                <div className="afoot-sheet-row">
                  <b>记忆</b>
                  <span>{memText}</span>
                  {memCanOpen ? (
                    <div className="afoot-sheet-mems">
                      {[...memRows.used, ...memRows.carried].map((r: TurnMemoryRow, i: number) =>
                        r.code ? (
                          <Link key={`${r.code}-${i}`} to={codeHref(r.code)} onClick={() => setSheetOpen(false)}>
                            {r.title || '查看这条记忆'}
                          </Link>
                        ) : (
                          <span key={`m-${i}`}>{r.title}</span>
                        ),
                      )}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </Sheet>
      ) : null}
      {change ? rowOf(change) : null}
      {crit.text ? (
        <div className="afoot-row">
          <b>完成标准</b>
          <span className="afoot-bits">
            <button type="button" className={`afoot-crit${crit.unmet ? ' unmet' : ''}`} aria-expanded={open} onClick={() => setOpen(!open)}>
              {crit.text}{open ? ' · 收起' : ' · 展开'}
            </button>
          </span>
        </div>
      ) : null}
      {crit.text && open ? (
        <div className="afoot-list">
          {(turn.criteria ?? []).map((c, i: number) => (
            <span key={i}><span className={`st${c.state === '满足' ? '' : ' no'}`}>{c.state}</span>{c.item}{c.evidence ? `（${c.evidence}）` : ''}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
};
