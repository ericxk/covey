/* 超过 30 天的话题（数据约定 v68）：网页上不常驻，搜索里点了带 ?fetch=1 进话题页，这里发一次 topic_fetch 请 Covey 取回，
 * 取回后留 7 天；等快照里有了它，话题页照常画、地址去掉 fetch。 */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { History } from 'lucide-react';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { sendOp, type OpResult } from './sendOp';
import { canDo } from './webOps';
import './search.css';

/** 这一页开着时已经发过的（StrictMode 下 effect 跑两遍也只发一次） */
const asked = new Set<string>();
/** 正在进行中的 topic_fetch 请求：供聊天页预发后挂载的 ArchiveFetch 共享同一结果，避免预发失败卡在加载态 */
const inFlight = new Map<string, Promise<OpResult>>();
/** 最近一次已落地结果（预发若在挂载前即完成或失败，挂载时立即可见） */
const lastSettled = new Map<string, OpResult>();

/** 当前会话中正在向后端取回的归档或外部直答话题 key（供分屏与顶签保活裁剪豁免） */
export const getFetchingTopicKeys = (): ReadonlySet<string> => asked;

export const fetchWanted = (search: string): boolean => new URLSearchParams(search).get('fetch') === '1';

export const fetchFromChat = (search: string): boolean => new URLSearchParams(search).get('from') === 'chat';

/** 聊天区点击外部直答话题前先发 topic_fetch 取回网页可见数据（同会话去重，失败放行重试） */
export function requestTopicFetch(topicKey: string, qc: QueryClient): Promise<OpResult> | null {
  const key: string = topicKey.trim();
  if (!key) return null;
  const existing = inFlight.get(key);
  if (existing) return existing;
  if (asked.has(key)) return null;
  asked.add(key);
  lastSettled.delete(key);
  const p: Promise<OpResult> = sendOp({ op_id: newOpId(), kind: 'topic_fetch', topic_key: key, payload: {} }, qc)
    .then((r: OpResult) => {
      inFlight.delete(key);
      lastSettled.set(key, r);
      if (r.phase !== 'done') asked.delete(key);
      return r;
    });
  inFlight.set(key, p);
  return p;
}

export const ArchiveFetch: React.FC<{ topicKey: string; here: boolean }> = ({ topicKey, here }) => {
  const qc = useQueryClient();
  const nav = usePaneNavigate();
  const loc = usePaneLocation();
  const ops = useWebOps();
  const able: boolean = canDo(ops, 'topic_fetch');
  const fromChat: boolean = fetchFromChat(loc.search);
  const [result, setResult] = useState<OpResult | null>(() => lastSettled.get(topicKey) ?? null);
  const [tries, setTries] = useState<number>(0);
  useEffect(() => {
    if (!able || here) return undefined;
    let alive = true;
    const inflightReq = inFlight.get(topicKey);
    if (inflightReq) {
      void inflightReq.then((r: OpResult) => {
        if (alive) setResult(r);
      });
      return () => {
        alive = false;
      };
    }
    const settled = lastSettled.get(topicKey);
    if (settled) {
      setResult(settled);
      return undefined;
    }
    if (asked.has(topicKey)) return undefined;
    const req = requestTopicFetch(topicKey, qc);
    if (req) {
      void req.then((r: OpResult) => {
        if (alive) setResult(r);
      });
    }
    return () => {
      alive = false;
    };
  }, [able, here, topicKey, qc, tries]);
  useEffect(() => {
    if (here) {
      lastSettled.delete(topicKey);
      if (fetchWanted(loc.search)) nav(loc.pathname, { replace: true });
    }
  }, [here, loc.pathname, loc.search, nav, topicKey]);
  if (here) return null;
  const failed: boolean = !!result && result.phase !== 'done';
  const words: string = !ops
    ? '正在读这个 Covey 能做什么…'
    : !able
      ? fromChat
        ? '这个 Covey 还不能把外部直答话题取回网页，升级到新版本后再试。'
        : '这个 Covey 还不能把老话题取回网页，升级到新版本后再试；话题在飞书里照常能看。'
      : failed
        ? `没取回来：${result?.message || '请求没发出去'}`
        : result?.phase === 'done'
          ? '已取回，正在载入它的对话…'
          : fromChat
            ? '正在请 Covey 把这条直答话题取回网页，稍候即可查看进度与结果。'
            : '这个话题超过 30 天没动静，网页上没有常驻。正在请 Covey 把它取回网页，取回后留 7 天。';
  return (
    <div className="arf" role="status" data-testid="archive-fetch">
      <History aria-hidden="true" />
      <p>{words}</p>
      {failed ? <button type="button" className="btn sm" onClick={() => { setResult(null); asked.delete(topicKey); lastSettled.delete(topicKey); setTries((n: number) => n + 1); }}>再试一次</button> : null}
      {fromChat ? null : <Link to="/search" className="btn sm">回到搜索</Link>}
    </div>
  );
};
