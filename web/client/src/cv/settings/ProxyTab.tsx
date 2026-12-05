/** 设置页「代答」页签（从 Settings.tsx 搬出来，T1171）：开关、登录、白名单和按邮箱加人。 */
import React, { useState } from 'react';
import { ExternalLink } from 'lucide-react';
import type { SettingsProxyContact, SettingsProxyPage, SettingsRow } from '@shared/api.interface';
import { useTick } from '../ui';
import { Confirm, Receipt, type Ops, type Phase } from '../settingsOps';
import { Tag, role, Item, SelectControl } from './parts';

/** 去飞书：只用在网页上做不了、非得去飞书卡上处理的地方（代答的网页登录要扫码）；有链接就在新窗口打开机器人，没有就写去哪里。
 * 各页顶上的「去飞书改」已下线（T970）：网页上能改的都在页面上，改不了的那一行说明里写着去哪 */
const FeishuLink: React.FC<{ feishu: string; text: string }> = ({ feishu, text }) =>
  feishu ? (
    <a className="st-link" href={feishu} target="_blank" rel="noopener noreferrer">{text}<ExternalLink /></a>
  ) : <span className="st-faint">在飞书机器人菜单里处理</span>;

/* ---------- 代答（v15）：开关、登录状态、问题、模型几行、白名单 ---------- */
export const ContactRow: React.FC<{ c: SettingsProxyContact; ops: Ops }> = ({ c, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `contact:${c.key}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{c.name}</b>
        {c.kind !== '私聊' ? <span className="st-tag">{c.kind}</span> : null}
        {c.from ? <span className="st-faint">来自 {c.from}</span> : null}
        {c.paused ? <Tag tone="neutral" text="已暂停" /> : null}
        {!ask ? (
          <span className="st-end st-acts2">
            <button type="button" className="st-link" disabled={busy} onClick={() => void ops.run(id, { what: 'proxy', op: c.paused ? 'resume' : 'pause', contact: c.key })}>{c.paused ? '恢复' : '暂停'}</button>
            <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>移除</button>
          </span>
        ) : null}
      </div>
      {ask ? <Confirm text={`把 ${c.name} 从白名单里移除？`} ok="确认移除" busy={busy} onOk={() => { setAsk(false); void ops.run(id, { what: 'proxy', op: 'remove', contact: c.key }); }} onNo={() => setAsk(false)} /> : null}
      <Receipt s={s} />
    </div>
  );
};

/** 代答的模型几行改的是代答的设置（proxy），不是配置页的行 */
export const proxyMk = (row: SettingsRow, option: string): Record<string, unknown> => ({ what: 'proxy', op: 'row', kind: row.kind, option });

/** 代答的开关（T1001）：开启直接开；关闭先确认一句后果。搜索结果里的代答一段也用它 */
export const ProxyToggle: React.FC<{ enabled: boolean; ops: Ops }> = ({ enabled, ops }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const [ask, setAsk] = useState<boolean>(false);
  const send = (on: boolean): void => {
    setAsk(false);
    void ops.run('proxy:toggle', { what: 'proxy', op: on ? 'enable' : 'disable' });
  };
  if (ask) {
    return <Confirm text="关掉后新消息不再代答，白名单保留" ok="关闭代答" busy={s?.phase === 'saving'} onOk={() => send(false)} onNo={() => setAsk(false)} />;
  }
  return (
    <button type="button" role="switch" aria-checked={enabled} aria-label={enabled ? '关闭代答' : '开启代答'} title={enabled ? '关闭代答' : '开启代答'}
      className={`st-switch${enabled ? ' on' : ''}`} disabled={s?.phase === 'saving'} onClick={() => (enabled ? setAsk(true) : send(true))}>
      <i aria-hidden="true" />
    </button>
  );
};

/** 代答一行的状况：开着 · 白名单 7 · 暂停 1 · 记在群「代答」 */
const proxyLine = (p: SettingsProxyPage): string => {
  const paused: number = p.contacts.filter((c: SettingsProxyContact) => c.paused).length;
  return [p.enabled ? '开着' : '关着', `白名单 ${p.contacts.length}`, paused ? `暂停 ${paused}` : '', p.enabled && p.group ? `记在群「${p.group}」` : '']
    .filter(Boolean).join(' · ');
};

/** 登录一行：已登录（绿点）；未登录（橙字，回复发不出去）；还没查过。旧版 Covey 只推 login_ok */
const loginOf = (p: SettingsProxyPage): 'ok' | 'out' | 'unknown' => p.login ?? (p.login_ok ? 'ok' : 'unknown');

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** 白名单顶上的添加（T1001）：输入邮箱，Covey 以你的身份在通讯录里查到正好这一个人就加进来；写错了在框下面说 */
const ContactAdd: React.FC<{ ops: Ops }> = ({ ops }) => {
  const [text, setText] = useState<string>('');
  const [bad, setBad] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['proxy:add'];
  const busy: boolean = s?.phase === 'saving';
  const add = (): void => {
    const email: string = text.trim();
    if (!EMAIL_RE.test(email)) {
      setBad(true);
      return;
    }
    setBad(false);
    void ops.run('proxy:add', { what: 'proxy', op: 'add', email });
    setText('');
  };
  return (
    <div className="st-addc">
      <div className="st-addr">
        <input className="st-in-t" type="email" value={text} maxLength={200} disabled={busy} placeholder="输入邮箱添加，如 name@example.com" aria-label="按邮箱添加到白名单"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => { setText(e.target.value); setBad(false); }}
          onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) add(); }} />
        <button type="button" className="btn pri" disabled={busy || !text.trim()} onClick={add}>添加</button>
      </div>
      {bad ? <p className="st-bad">邮箱格式不对</p> : null}
      <Receipt s={s} />
    </div>
  );
};

/** 二维码还剩多久：“2:41 后失效” */
const leftWords = (until: number, now: number): string => {
  const left: number = Math.max(0, Math.round(until - now));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} 后失效`;
};

/** 登录一行右边（T1001）：发送器支持时就在这里扫码登录（没登录写“扫码登录”，登录了写“重新登录”），二维码出在这一行下面；
 * 不支持时没登录才给“去飞书扫码” */
const LoginAction: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string; login: 'ok' | 'out' | 'unknown' }> = ({ p, ops, feishu, login }) => {
  const s: Phase | undefined = ops.st['proxy:login'];
  const busy: boolean = s?.phase === 'saving' || p.qr?.state === 'starting' || p.qr?.state === 'waiting';
  if (!p.login_web) return login === 'ok' ? null : <FeishuLink feishu={feishu} text="去飞书扫码" />;
  return (
    <button type="button" className={login === 'ok' ? 'btn sm' : 'btn pri sm'} disabled={busy}
      onClick={() => void ops.run('proxy:login', { what: 'proxy', op: 'login' })}>{login === 'ok' ? '重新登录' : '扫码登录'}</button>
  );
};

/** 二维码（T1001）：网页发起的扫码登录在等扫码时，登录一行下面一块：二维码、用飞书手机端扫、还剩多久；没成写原因 */
const LoginQr: React.FC<{ qr: NonNullable<SettingsProxyPage['qr']> }> = ({ qr }) => {
  const now: number = useTick(1000);
  if (qr.state === 'starting') return <div className="st-qr"><span className="st-faint">正在生成二维码…</span></div>;
  if (qr.state === 'failed') return <div className="st-qr"><span className="st-bad">登录失败：{qr.words || '未获取到结果'}</span></div>;
  if (qr.state !== 'waiting' || !qr.image) return null;
  return (
    <div className="st-qr">
      <img src={qr.image} alt="代答登录二维码" width={132} height={132} />
      <div>
        <b>用飞书手机端扫码</b>
        <p className="st-faint">{qr.until ? leftWords(qr.until, now) : ''}{qr.until ? ' · ' : ''}扫码后自动更新状态</p>
      </div>
    </div>
  );
};

/** 代答（T1001）：一张卡两行——代答（状况 + 开关）、登录（开着时才有，能就地扫码）；白名单一张卡，顶上按邮箱添加。模型挪到了「模型」页 */
export const ProxyTab: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const probs: string[] = p.problems ?? [];
  const login: 'ok' | 'out' | 'unknown' = loginOf(p);
  return (
    <>
      <div className="st-list st-card">
        <Item label="代答" desc={proxyLine(p)}><ProxyToggle enabled={p.enabled} ops={ops} /></Item>
        {p.enabled ? (
          <Item label="登录" tone={login === 'out' ? 'warn' : undefined}
            desc={login === 'ok' ? <><i className="st-dot ok" aria-hidden="true" />已登录</> : login === 'out' ? '未登录，回复无法发出' : '未检查'}>
            <LoginAction p={p} ops={ops} feishu={feishu} login={login} />
          </Item>
        ) : null}
        {p.enabled && p.qr ? <LoginQr qr={p.qr} /> : null}
        {p.reply_check ? (
          <Item label={p.reply_check.label} hint={p.reply_check.when ? `生效：${p.reply_check.when}` : undefined} desc="自动回复发出前检查有无敏感或不妥内容">
            <SelectControl row={p.reply_check} ops={ops} mk={proxyMk} />
          </Item>
        ) : null}
      </div>
      <Receipt s={s} />
      <Receipt s={ops.st['proxy:login']} />
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}
      <h3 className="st-h">白名单</h3>
      <div className="st-list st-card">
        <ContactAdd ops={ops} />
        {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">白名单还是空的：在上面搜联系人加进来</span></div>}
      </div>
    </>
  );
};
