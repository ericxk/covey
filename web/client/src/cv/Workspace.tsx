import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { MemoryGlobalData, MemoryIndex, MemoryReviewItem, SettingsHomePage } from '@shared/api.interface';
import { useHomeFiles, useMemoryKeys, useMemoryMode, useSettings } from '@client/src/hooks/use-workbench';
import { PathsDevices } from './PathsDevices';
import { ReceiptLine, ReviewCard, useMemoryActions, type Ctx, type Receipt } from './MemoryCenter';
import { ENV_HERE_WORDS, agentsTail, isWorkspaceReview, keepInMemoryOp, poolOf, rejectOp, titleShown, writeAgentsOp, type Pool } from './memoryCenter';
import * as PD from './pathsDevices';
import './memorycenter.css';

/* 设置左侧目录里的「工作空间」（/settings/workspace，B1：排在「模型」后、「记忆」前，DESIGN 2.1）：Covey 在哪儿开工、用哪些机器和目录。
   这一包是过渡的样子（B2 建出主目录、AGENTS.md、技能和搜索排除、按机器分组的本机与设备之前）：一句说明 → 待审核里归工作空间的两种
   （常用路径建议、AGENTS.md 建议；A5 暂挂在记忆页的卡挪过来，id ws-suggest，?at=suggest 滚到这里）→ 原来的路径与设备（PathsDevices.tsx：
   主目录一行、常用设备、常用路径，认 ?path=、?device=、?at=devices、?at=home）。待审核从 memory:global 里筛（memoryCenter.ts isWorkspaceReview），
   操作还是 memory_edit；角标是 memory:index.counts.workspace（pathsDevices.ts workspacePending）。 */

/** AGENTS.md 建议（type env）：「写进 AGENTS.md」先在下面展开预览（主目录文件条目 home_files 里 AGENTS.md 最后几行 + 要加的那一行），
 *  确认时带着预览时的 sha（终端里有人改过就不写，回执写原因）；「改记进记忆」以你的决定为准记进全局；「不要」 */
const EnvCard: React.FC<{ r: MemoryReviewItem; ctx: Ctx; home: SettingsHomePage | null }> = ({ r, ctx, home }) => {
  const [open, setOpen] = useState<boolean>(false);
  const files = useHomeFiles(open);
  const agents = files.data?.data.agents ?? null;
  const rc: Receipt | undefined = ctx.receipts[r.key];
  const busy: boolean = rc?.phase === 'sending';
  // 写进去的那一行：Covey 给的 env.line（core/memory_review.py env_line：一条列表项）；旧推送没有就照它的写法拼
  const line: string = (r.env?.line || (r.text ? `- ${r.text.split(/\s+/u).join(' ')}` : '')).trim();
  const why: string = r.env?.why ?? '';
  const noFile: string = !home ? '这个版本的 Covey 还没推主目录，网页写不进 AGENTS.md'
    : !home.can.edit ? '主目录现在写不进，网页上改不了 AGENTS.md'
      : !home.agents ? '主目录还没有 AGENTS.md，先在终端里建一份'
        : home.agents.error ? `AGENTS.md ${home.agents.error}` : '';
  const tail = agentsTail(agents);
  const from: string = r.from?.topic_number ? `T${r.from.topic_number}` : '';
  return (
    <li className="mc-rv" data-testid="workspace-review-env">
      <div className="mc-t1">
        <span className="mc-off short">AGENTS.md 建议</span>
        <span className="mc-title wrap">{titleShown(r) ? r.title : r.text}</span>
      </div>
      <div className="mc-meta wrap">{ENV_HERE_WORDS}</div>
      <p className="mc-text mono wrap">{line}</p>
      {why ? <span className="mc-sub">为什么像环境说明：{why}</span> : null}
      {r.quote ? <span className="mc-sub">你的原话：“{r.quote}”</span> : null}
      {from ? <span className="mc-sub">出处：{r.from?.topic_key ? <Link to={`/topics/${encodeURIComponent(r.from.topic_key)}`}>{from}</Link> : from}</span> : null}
      {open ? (
        <div className="ws-preview" data-testid="workspace-env-preview">
          {files.isLoading ? <span className="mc-sub">读取 AGENTS.md…</span> : !agents ? <span className="mc-sub">没读到 AGENTS.md 的内容，稍后再试</span> : (
            <>
              <span className="mc-sub">{tail.where}，写之前存一份快照，写完能撤销</span>
              <pre className="ws-pre">{tail.lines.length ? <>{tail.lines.join('\n')}{'\n'}</> : null}<mark>{line}</mark></pre>
            </>
          )}
        </div>
      ) : null}
      <div className="mc-rv-acts">
        {open ? (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !agents} data-testid="workspace-env-write"
              onClick={() => { if (agents) void ctx.run(r.key, writeAgentsOp(r, agents.sha), '已写进 AGENTS.md').then((ok: boolean) => { if (ok) setOpen(false); }); }}>确认写进</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => setOpen(false)}>取消</button>
          </>
        ) : (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !!noFile} title={noFile || undefined} onClick={() => setOpen(true)} data-testid="workspace-env-open">写进 AGENTS.md</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepInMemoryOp(r), '已记进记忆')}>改记进记忆</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, rejectOp(r), '已不要')}>不要</button>
          </>
        )}
      </div>
      {noFile && !open ? <span className="mc-sub">{noFile}</span> : null}
      <ReceiptLine r={rc} />
    </li>
  );
};

/** 待审核里归工作空间的（常用路径建议、AGENTS.md 建议），新的在前；一条都没有不画 */
const WorkspaceReview: React.FC<{ index: MemoryIndex; home: SettingsHomePage | null; at: string }> = ({ index, home, at }) => {
  const rev: string | undefined = index.revs['memory:global'];
  const keys = useMemo(() => (rev ? [{ key: 'memory:global', rev }] : []), [rev]);
  const got = useMemoryKeys(keys);
  const pool: Pool = useMemo(() => poolOf(got.data['memory:global'] as MemoryGlobalData | undefined, undefined, []), [got.data]);
  const rows: MemoryReviewItem[] = useMemo(() => pool.review.filter(isWorkspaceReview).sort((a, b) => b.created_at - a.created_at), [pool.review]);
  const { receipts, run, notice } = useMemoryActions(pool);
  // ?at=suggest（早晚汇总、记忆页“另有 N 条在工作空间”的链接）：数据到了滚过来一次
  const scrolled = useRef<boolean>(false);
  useEffect(() => {
    if (at !== 'suggest' || scrolled.current || !rows.length) return;
    scrolled.current = true;
    window.requestAnimationFrame(() => document.getElementById('ws-suggest')?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
  }, [at, rows.length]);
  if (!rows.length) return notice ? <>{notice}</> : null;
  const ctx: Ctx = { pool, index, receipts, run, focus: '' };
  return (
    <section className="mc-review" id="ws-suggest" data-testid="workspace-review">
      <h3 className="mc-h">待审核 · {rows.length}</h3>
      {notice}
      <ul className="mc-list">
        {rows.map((r: MemoryReviewItem) => (r.type === 'env' ? <EnvCard key={r.key} r={r} ctx={ctx} home={home} /> : <ReviewCard key={r.key} r={r} ctx={ctx} here />))}
      </ul>
    </section>
  );
};

/** 设置页右边的「工作空间」 */
export const WorkspacePane: React.FC = () => {
  const { mode, index } = useMemoryMode();
  const [sp] = useSearchParams();
  const data = useSettings().data?.data;
  const home: SettingsHomePage | null = data?.home && !('error' in data.home) ? data.home : null;
  return (
    <div className="mc mc-embed ws" data-testid="workspace">
      <p className="mc-intro" data-testid="workspace-intro">
        Covey 在哪儿开工、用哪些机器和目录。怎么跟你配合、哪些事不用再问，在<Link to={PD.MEMORY_TO}>「记忆」</Link>里。
      </p>
      {mode === 'v43' && index ? <WorkspaceReview index={index} home={home} at={PD.parsePathsLink(sp).at} /> : null}
      <PathsDevices />
    </div>
  );
};
