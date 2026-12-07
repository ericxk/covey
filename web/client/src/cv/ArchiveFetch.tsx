/* 超过 30 天的话题（数据约定 v68）：网页上不常驻，搜索里点了带 ?fetch=1 进话题页，这里发一次 topic_fetch 请 Covey 取回，
 * 取回后留 7 天；等快照里有了它，话题页照常画、地址去掉 fetch。 */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { History } from 'lucide-react';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { sendOp, type OpResult } from './sendOp';
import { canDo } from './webOps';
import './search.css';

/** 这一页开着时已经发过的（StrictMode 下 effect 跑两遍也只发一次） */
const asked = new Set<string>();

/** 当前会话中正在向后端取回的归档话题 key（供分屏与顶签保活裁剪豁免） */
export const getFetchingTopicKeys = (): ReadonlySet<string> => asked;

export const fetchWanted = (search: string): boolean => new URLSearchParams(search).get('fetch') === '1';

export const ArchiveFetch: React.FC<{ topicKey: string; here: boolean }> = ({ topicKey, here }) => {
  const qc = useQueryClient();
  const nav = usePaneNavigate();
  const loc = usePaneLocation();
  const ops = useWebOps();
  const able: boolean = canDo(ops, 'topic_fetch');
  const [result, setResult] = useState<OpResult | null>(null);
  const [tries, setTries] = useState<number>(0);
  useEffect(() => {
    if (!able || here || asked.has(topicKey)) return;
    asked.add(topicKey);
    void sendOp({ op_id: newOpId(), kind: 'topic_fetch', topic_key: topicKey, payload: {} }, qc).then((r: OpResult) => {
      setResult(r);
      if (r.phase !== 'done') asked.delete(topicKey);
    });
  }, [able, here, topicKey, qc, tries]);
  useEffect(() => {
    if (here && fetchWanted(loc.search)) nav(loc.pathname, { replace: true });
  }, [here, loc.pathname, loc.search, nav]);
  if (here) return null;
  const failed: boolean = !!result && result.phase !== 'done';
  const words: string = !ops
    ? '正在读这个 Covey 能做什么…'
    : !able
      ? '这个 Covey 还不能把老话题取回网页，升级到新版本后再试；话题在飞书里照常能看。'
      : failed
        ? `没取回来：${result?.message || '请求没发出去'}`
        : result?.phase === 'done'
          ? '已取回，正在载入它的对话…'
          : '这个话题超过 30 天没动静，网页上没有常驻。正在请 Covey 把它取回网页，取回后留 7 天。';
  return (
    <div className="arf" role="status" data-testid="archive-fetch">
      <History aria-hidden="true" />
      <p>{words}</p>
      {failed ? <button type="button" className="btn sm" onClick={() => { setResult(null); asked.delete(topicKey); setTries((n: number) => n + 1); }}>再试一次</button> : null}
      <Link to="/search" className="btn sm">回到搜索</Link>
    </div>
  );
};
