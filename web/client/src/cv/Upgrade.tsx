import React, { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { UpgradeChange, UpgradeData } from '@shared/api.interface';
import { newOpId, useUpgrade } from '@client/src/hooks/use-workbench';
import { clock, shortTime } from './format';
import { useOutboxOp, type OutboxOp } from './sendOp';
import { useTick } from './ui';
import {
  blockedLine,
  canCheck,
  checkedLine,
  confirmWords,
  lastLine,
  moreChanges,
  noPaths,
  receiptShown,
  runState,
  upgradeHeadline,
  versionLine,
  webLine,
} from './upgrade';
import './upgrade.css';
import type { UpgradePayload } from '@shared/api.interface';

/* 设置页「更新」页签（数据约定 v39）：现网和最新的版本、更新内容、网页会不会跟着更新；「全部更新」把机器人和网页一起换成新版，
 * 「检查更新」叫 Covey 马上查一次。两颗按钮都发 upgrade 操作，按钮锁到回执（useOutboxOp），之后的进度看条目的 running、last。
 * 一件事只说一遍（T996）：不能更新的原因只在红字里，按钮不能点的原因只在悬停提示里，办成了的回执不再写。 */

const ChangeRow: React.FC<{ c: UpgradeChange }> = ({ c }) => (
  <li className="up-ch">
    <span className="up-sha short">{c.sha.slice(0, 8)}</span>
    <span className="up-subj">{c.subject || '（没有说明）'}</span>
    <span className="up-meta short">{c.repo}{c.at ? ` · ${shortTime(c.at)}` : ''}</span>
  </li>
);

const Tail: React.FC<{ lines: string[]; log: string }> = ({ lines, log }) => {
  const [open, setOpen] = useState<boolean>(false);
  if (!lines.length) return null;
  return (
    <div className="up-tail">
      <button type="button" className="st-link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown /> : <ChevronRight />}升级输出最后 {lines.length} 行
      </button>
      {open ? <pre className="up-pre">{[...lines, ...(log ? [`（日志文件：${log}）`] : [])].join('\n')}</pre> : null}
    </div>
  );
};

const Buttons: React.FC<{ d: UpgradeData; run: OutboxOp; check: OutboxOp }> = ({ d, run, check }) => {
  const [asking, setAsking] = useState<boolean>(false);
  const go = runState(d);
  const busy: boolean = run.busy || check.busy;
  const confirm: string = confirmWords(d);
  if (asking) {
    return (
      <div className="up-confirm" role="group" aria-label="确认全部更新">
        <span className="up-cq">{confirm || '确认更新机器人和网页到最新版本？'}</span>
        <span className="up-acts">
          <button
            type="button"
            className="btn sm pri"
            disabled={busy || !go.ok}
            onClick={() => {
              setAsking(false);
              void run.run({ op_id: newOpId(), kind: 'upgrade', payload: { action: 'run' } satisfies UpgradePayload });
            }}
          >
            确认更新
          </button>
          <button type="button" className="btn sm txt" onClick={() => setAsking(false)}>取消</button>
        </span>
      </div>
    );
  }
  return (
    <div className="up-acts">
      <button type="button" className="btn pri" disabled={busy || !go.ok} title={go.ok ? '将机器人和网页更新至最新版本' : go.why} onClick={() => setAsking(true)}>
        全部更新
      </button>
      <button
        type="button"
        className="btn"
        disabled={busy || !canCheck(d)}
        title="立即检查是否有新版本"
        onClick={() => void check.run({ op_id: newOpId(), kind: 'upgrade', payload: { action: 'check' } satisfies UpgradePayload })}
      >
        检查更新
      </button>
    </div>
  );
};

export const UpgradePanel: React.FC = () => {
  const q = useUpgrade();
  const now: number = useTick(30000);
  const run: OutboxOp = useOutboxOp('upgrade:run');
  const check: OutboxOp = useOutboxOp('upgrade:check');
  const d: UpgradeData | undefined = q.data?.data;
  if (!d) return <p className="st-faint">{q.isLoading ? '读取中…' : '尚未同步版本信息'}</p>;
  const web: string = webLine(d);
  const last = lastLine(d, now);
  const checked: string = checkedLine(d, now);
  const more: number = moreChanges(d);
  const said: string = receiptShown(run.phase) ? run.line : receiptShown(check.phase) ? check.line : '';
  const saidBad: boolean = run.phase === 'failed' || run.phase === 'unsent' || check.phase === 'failed' || check.phase === 'unsent';
  return (
    <>
      <h3 className="st-h">版本与更新</h3>
      <div className="st-list">
        <div className="st-r up-head">
          <div className="up-hl">
            <span className={`up-big${d.available || d.running ? ' on' : ''}`}>{upgradeHeadline(d)}</span>
            {/* release 号里的连字符换成不断行的（U+2011），只在空格处换行 */}
            <span className="st-faint">{versionLine(d).replace(/-/g, '\u2011')}</span>
            {checked ? <span className="st-faint">{checked}</span> : null}
          </div>
          <Buttons d={d} run={run} check={check} />
          {said ? <div className={`st-rc${saidBad ? ' bad' : ''}`} role={saidBad ? 'alert' : 'status'}>{said}</div> : null}
          {d.error ? <div className="st-rc bad">上次检查失败：{noPaths(d.error)}</div> : null}
          {d.blocked ? <div className="st-rc bad">{blockedLine(d)}</div> : null}
        </div>
        {d.running ? (
          <div className="st-r up-run">
            <div className="st-l">更新中</div>
            <div className="up-v">
              <span className="st-usev">{d.running.started_at ? `${clock(d.running.started_at)} 开始` : '已开始'}，机器人重启期间网页会短暂断开几秒</span>
            </div>
          </div>
        ) : null}
        {web ? (
          <div className="st-r">
            <div className="st-l">网页</div>
            <div className="up-v"><span className="st-usev">{web}</span></div>
          </div>
        ) : null}
        {last ? (
          <div className="st-r">
            <div className="st-l">上次更新</div>
            <div className="up-v">
              <span className={last.bad ? 'up-bad' : 'st-usev'}>{last.text}</span>
              <Tail lines={d.last?.tail ?? []} log={d.last?.log ?? ''} />
            </div>
          </div>
        ) : null}
      </div>
      {d.changes.length ? (
        <>
          <h3 className="st-h">更新内容</h3>
          <ul className="st-list up-list">
            {d.changes.map((c: UpgradeChange) => <ChangeRow key={`${c.repo}:${c.sha}`} c={c} />)}
          </ul>
          {more ? <p className="st-note">还有 {more} 个更早的提交没列出</p> : null}
        </>
      ) : null}
    </>
  );
};
