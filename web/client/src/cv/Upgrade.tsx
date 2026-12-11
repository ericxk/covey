import React, { useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { SettingsAbout, UpgradeBlocker, UpgradeChange, UpgradeData, UpgradePayload, UpgradeRelease } from '@shared/api.interface';
import { newOpId, useUpgrade } from '@client/src/hooks/use-workbench';
import { clock, shortTime } from './format';
import { useOutboxOp, type OutboxOp } from './sendOp';
import { AboutTab } from './settings/AboutTab';
import { HOSTING_WORD } from './about';
import { useTick } from './ui';
import {
  blockedLine,
  blockerItems,
  canCheck,
  channelLabel,
  checkedLine,
  cleanWebText,
  confirmWords,
  lastBlockerItems,
  lastLine,
  moreChanges,
  receiptShown,
  releaseHashLine,
  runState,
  summarizeChanges,
  upgradeHeadline,
  versionLine,
  webLine,
} from './upgrade';
import './upgrade.css';

/* 设置页「更新」页签（数据约定 v39 / v71）：现网和最新的版本号、更新通道、结构化发布说明、网页会不会跟着更新；
 * 「全部更新」把机器人和网页一起换成新版，「检查更新」叫 Covey 马上查一次。两颗按钮都发 upgrade 操作，按钮锁到回执（useOutboxOp），
 * 之后的进度看条目的 running、last。一件事只说一遍：不能更新的原因只在红字里，按钮不能点的原因只在悬停提示里，办成了的回执不再写。 */

const BlockerList: React.FC<{ items: UpgradeBlocker[]; testId: string }> = ({ items, testId }) => {
  if (!items.length) return null;
  return (
    <ul className="up-blockers" data-testid={testId} role="status">
      {items.map((item: UpgradeBlocker, idx: number) => (
        <li key={`${item.code}-${idx}`} className="up-blocker">
          <div className="up-blocker-t">{item.title}</div>
          {item.detail ? <div className="up-blocker-d">{item.detail}</div> : null}
          {item.action ? <div className="up-blocker-a">建议：{item.action}</div> : null}
        </li>
      ))}
    </ul>
  );
};

const ReleaseBlock: React.FC<{ rel: UpgradeRelease }> = ({ rel }) => (
  <div className="up-rel" data-testid="upgrade-release">
    <div className="up-rel-h">
      <span className="pill tone-result">{rel.version}</span>
      {rel.date ? <span className="st-faint">{rel.date}</span> : null}
      {rel.title ? <span className="up-rel-t">{rel.title}</span> : null}
    </div>
    {rel.highlights.length ? (
      <ul className="up-rel-ul">
        {rel.highlights.map((item: string, idx: number) => <li key={idx}>{item}</li>)}
      </ul>
    ) : null}
    {rel.breaking?.length ? (
      <div className="up-rel-brk">
        <span className="up-rel-bl">升级注意：</span>
        <span>{rel.breaking.join('；')}</span>
      </div>
    ) : null}
  </div>
);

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

export const UpgradePanel: React.FC<{ about?: SettingsAbout | null; aboutOpenDefault?: boolean }> = ({ about, aboutOpenDefault = false }) => {
  const loc = useLocation();
  const q = useUpgrade();
  const now: number = useTick(30000);
  const run: OutboxOp = useOutboxOp('upgrade:run');
  const check: OutboxOp = useOutboxOp('upgrade:check');
  const [showRaw, setShowRaw] = useState<boolean>(false);
  const [aboutOpen, setAboutOpen] = useState<boolean>(aboutOpenDefault);
  const aboutRef = useRef<HTMLElement>(null);
  const scrolledKeyRef = useRef<string>('');
  const d: UpgradeData | undefined = q.data?.data;
  useEffect(() => {
    if (!aboutOpenDefault || !about) return;
    if (scrolledKeyRef.current === loc.key) return;
    scrolledKeyRef.current = loc.key;
    setAboutOpen(true);
    window.requestAnimationFrame(() => aboutRef.current?.scrollIntoView({ block: 'start' }));
  }, [aboutOpenDefault, about, loc.key]);
  const aboutSection: React.ReactNode = about ? (
    <section ref={aboutRef} id="upgrade-about" className="up-about" data-testid="upgrade-about">
      <button
        type="button"
        className="ws-adv-toggle"
        aria-expanded={aboutOpen}
        onClick={() => setAboutOpen((v: boolean) => !v)}
        data-testid="upgrade-about-toggle"
      >
        {aboutOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        <span>关于本机</span>
        <span className="ws-adv-sub">主机 · 运行环境 · 托管 · 扩展</span>
      </button>
      {aboutOpen ? (
        <div className="up-about-body">
          <AboutTab about={about} embedded />
        </div>
      ) : null}
    </section>
  ) : null;
  if (!d) {
    return (
      <>
        <p className="st-faint">{q.isLoading ? '读取中…' : '版本信息还没同步过来'}</p>
        {aboutSection}
      </>
    );
  }
  const web: string = webLine(d);
  const last = lastLine(d, now);
  const checked: string = checkedLine(d, now);
  const more: number = moreChanges(d);
  const summary: string = summarizeChanges(d);
  const chText: string = channelLabel(d.channel);
  const hashLine: string = releaseHashLine(d);
  const releases: UpgradeRelease[] = d.releases ?? [];
  const blockers: UpgradeBlocker[] = blockerItems(d);
  const lastBlockers: UpgradeBlocker[] = lastBlockerItems(d);
  const said: string = receiptShown(run.phase) ? run.line : receiptShown(check.phase) ? check.line : '';
  const saidBad: boolean = run.phase === 'failed' || run.phase === 'unsent' || check.phase === 'failed' || check.phase === 'unsent';
  const webKindText: string = d.web ? (d.web.kind === 'miaoda' ? '托管网页' : d.web.kind === 'selfhost' ? '自托管网页' : '网页工作台') : '未启用网页同步';
  const webStatusText: string = web || (d.web ? (d.web.current || !d.available ? '已是最新' : (d.web.manual ? '需手动更新' : '可同步更新')) : '当前只更新机器人');
  return (
    <>
      <div className="st-list">
        <div className="st-r up-head">
          <div className="up-hl">
            <span className={`up-big${d.available || d.running ? ' on' : ''}`}>{upgradeHeadline(d)}</span>
            {chText ? <span className="pill tone-idle" data-testid="upgrade-channel">{chText}通道</span> : null}
            {/* release 号里的连字符换成不断行的（U+2011），只在空格处换行 */}
            <span className="st-faint">{versionLine(d).replace(/-/g, '\u2011')}</span>
            {checked ? <span className="st-faint">{checked}</span> : null}
          </div>
          <Buttons d={d} run={run} check={check} />
          {said ? <div className={`st-rc${saidBad ? ' bad' : ''}`} role={saidBad ? 'alert' : 'status'}>{said}</div> : null}
          {d.error ? <div className="st-rc bad">上次检查失败：{cleanWebText(d.error)}</div> : null}
          {blockers.length ? <BlockerList items={blockers} testId="upgrade-blockers" /> : d.blocked ? <div className="up-warn" role="status">{blockedLine(d)}</div> : null}
        </div>
        {d.running ? (
          <div className="st-r up-run">
            <div className="st-l">更新中</div>
            <div className="up-v">
              <span className="st-usev">{d.running.started_at ? `${clock(d.running.started_at)} 开始` : '已开始'}，重启期间页面会短暂重连</span>
            </div>
          </div>
        ) : null}
        {last ? (
          <div className="st-r">
            <div className="st-l">上次更新</div>
            <div className="up-v">
              <span className={last.bad ? 'up-bad' : last.tone === 'warn' ? 'st-warn' : 'st-usev'} data-testid="upgrade-last-line">{last.text}</span>
              <BlockerList items={lastBlockers} testId="upgrade-last-blockers" />
              <Tail lines={d.last?.tail ?? []} log={d.last?.log ?? ''} />
            </div>
          </div>
        ) : null}
      </div>

      <div className="up-comps" data-testid="upgrade-components">
        <div className="up-comp">
          <div className="up-comp-h">
            <span>机器人服务</span>
            <span className={`pill ${d.running ? 'tone-running' : d.available && d.bridge ? 'tone-waiting' : 'tone-result'}`}>
              {d.running ? '更新中' : d.available && d.bridge ? '有新版本' : '已是最新'}
            </span>
          </div>
          <div className="up-comp-v">{versionLine(d).replace(/-/g, '\u2011')}</div>
          <div className="up-comp-s">
            {d.available && d.bridge ? '升级时平滑重启，不会打断正在跑的话题' : '运行正常'}
            {hashLine ? ` · ${hashLine}` : ''}
          </div>
        </div>
        <div className="up-comp">
          <div className="up-comp-h">
            <span>网页工作台</span>
            <span className={`pill ${d.web && !d.web.current && d.available ? 'tone-waiting' : 'tone-result'}`}>
              {d.web ? (d.web.current || !d.available ? '已是最新' : d.web.manual ? '手动更新' : '可同步更新') : '独立维护'}
            </span>
          </div>
          <div className="up-comp-v">{webKindText}</div>
          <div className="up-comp-s">{webStatusText}</div>
        </div>
      </div>
      {about?.hosting ? (
        <div className="up-host" data-testid="upgrade-hosting-row">
          <span className="up-host-l">运行环境托管</span>
          <span className={`pill ${HOSTING_WORD[about.hosting.status]?.tone ?? 'tone-waiting'}`}>
            {HOSTING_WORD[about.hosting.status]?.word ?? '没核实'}
          </span>
          <span className="up-host-s">{about.hosting.summary}{about.hosting.next ? `；${about.hosting.next}` : ''}</span>
        </div>
      ) : null}

      {releases.length ? (
        <div className="up-rels" data-testid="upgrade-releases">
          {releases.map((rel: UpgradeRelease) => <ReleaseBlock key={rel.version} rel={rel} />)}
        </div>
      ) : null}

      {d.changes.length ? (
        <>
          <div className="up-summary" data-testid="upgrade-summary">
            <span className="up-summary-t">{summary}</span>
            <button type="button" className="st-link" aria-expanded={showRaw} onClick={() => setShowRaw((v: boolean) => !v)} data-testid="upgrade-raw-toggle">
              {showRaw ? <ChevronDown /> : <ChevronRight />}
              {showRaw ? '收起原始提交记录' : `查看原始提交记录（${d.changes.length} 条）`}
            </button>
          </div>
          {showRaw ? (
            <>
              <ul className="st-list up-list" data-testid="upgrade-raw-list">
                {d.changes.map((c: UpgradeChange) => <ChangeRow key={`${c.repo}:${c.sha}`} c={c} />)}
              </ul>
              {more ? <p className="st-note">还有 {more} 个更早的提交没列出</p> : null}
            </>
          ) : null}
        </>
      ) : null}

      <p className="st-note">
        定时自动升级可在<Link className="st-inline-link" to="/settings/general">「通用」</Link>里改。
      </p>

      {aboutSection}
    </>
  );
};
