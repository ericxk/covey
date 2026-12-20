import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { AlertCircle, Loader2, RefreshCw, Search } from 'lucide-react';
import { fetchTopicByNumber } from '@client/src/api/workbench';
import { mergeCatalogTopicIndex, useTopicIndexStore } from '@client/src/lib/topicIndex';
import { rememberTopicHint } from './archiveFetchState';
import { parseTopicNumberParam, resolvedTopicPath } from './topicRef';
import './topic-chip.css';

type ResolveState =
  | { phase: 'loading'; showSpinner: boolean }
  | { phase: 'invalid' }
  | { phase: 'not_found'; number: number }
  | { phase: 'error'; number: number; message: string };

/**
 * 按 T 号解析并跳转页面（/topics/num/:number）：
 * 1. 先查本地编号索引，命中直接 replace 跳真实话题页（零网络等待）；
 * 2. 未命中则调 GET /api/topics/by-number/:number（覆盖近期话题、全量 topic_catalog 与历史归档），
 *    查到后回填索引、记入标题提示并跳转，由目标话题页无缝衔接更早对话自动载入；
 * 3. 不存在、无效编号或网络出错时给出明确原因与下一步入口。
 */
const TopicByNumberPage: React.FC = () => {
  const { number: rawParam } = useParams<{ number: string }>();
  const navigate = useNavigate();
  const parsed: number | null = parseTopicNumberParam(rawParam);
  const [attempt, setAttempt] = useState<number>(0);
  const [state, setState] = useState<ResolveState>(() =>
    parsed === null ? { phase: 'invalid' } : { phase: 'loading', showSpinner: false },
  );

  const retry = useCallback(() => {
    setAttempt((n: number) => n + 1);
  }, []);

  useEffect(() => {
    if (parsed === null) {
      setState({ phase: 'invalid' });
      return undefined;
    }

    const cachedKey: string | undefined = useTopicIndexStore.getState().byNumber.get(parsed);
    if (cachedKey) {
      navigate(`/topics/${encodeURIComponent(cachedKey)}`, { replace: true });
      return undefined;
    }

    let live = true;
    const ac = new AbortController();
    setState({ phase: 'loading', showSpinner: false });
    // 加载提示延迟 180ms 出现，避免快速 DB 命中造成页面闪动
    const spinTimer: number = window.setTimeout(() => {
      if (live) setState((cur: ResolveState) => (cur.phase === 'loading' ? { phase: 'loading', showSpinner: true } : cur));
    }, 180);

    void fetchTopicByNumber(parsed, { signal: ac.signal })
      .then((res) => {
        if (!live) return;
        if (res.found) {
          mergeCatalogTopicIndex([{ key: res.key, number: res.number }]);
          rememberTopicHint(res.key, { number: res.number, title: res.title });
          navigate(resolvedTopicPath(res), { replace: true });
          return;
        }
        setState({ phase: 'not_found', number: parsed });
      })
      .catch((err: unknown) => {
        if (!live || ac.signal.aborted) return;
        const msg: string = err instanceof Error && err.message ? err.message : '网络请求没连上';
        setState({ phase: 'error', number: parsed, message: msg });
      })
      .finally(() => {
        window.clearTimeout(spinTimer);
      });

    return () => {
      live = false;
      window.clearTimeout(spinTimer);
      ac.abort();
    };
  }, [parsed, attempt, navigate]);

  if (state.phase === 'loading') {
    if (!state.showSpinner) return <div className="tnum-page" aria-busy="true" data-testid="topic-num-resolving" />;
    return (
      <div className="tnum-page" aria-busy="true" data-testid="topic-num-resolving">
        <div className="tnum-card">
          <div className="tnum-head">
            <Loader2 className="q-smp-spin" aria-hidden="true" />
            <span>正在查找 T{parsed}…</span>
          </div>
          <p className="tnum-desc">正在从全部话题索引里定位编号 T{parsed}，找到后会自动打开。</p>
        </div>
      </div>
    );
  }

  if (state.phase === 'invalid') {
    return (
      <div className="tnum-page" data-testid="topic-num-invalid">
        <div className="tnum-card">
          <div className="tnum-head">
            <AlertCircle aria-hidden="true" />
            <span>话题编号不对</span>
          </div>
          <p className="tnum-desc">“{rawParam || '空'}”不是有效的话题编号（应为 1 到 999999 的正整数）。</p>
          <div className="tnum-acts">
            <Link to="/topics" className="tnum-btn pri">去全部话题</Link>
            <Link to="/" className="tnum-btn">回首页</Link>
          </div>
        </div>
      </div>
    );
  }

  if (state.phase === 'error') {
    return (
      <div className="tnum-page" data-testid="topic-num-error">
        <div className="tnum-card">
          <div className="tnum-head">
            <AlertCircle aria-hidden="true" />
            <span>暂时查不到 T{state.number}</span>
          </div>
          <p className="tnum-desc">按号查询没连上服务端（{state.message}），你可以重试，或者去搜索页查找。</p>
          <div className="tnum-acts">
            <button type="button" className="tnum-btn pri" onClick={retry}>
              <RefreshCw size={14} aria-hidden="true" />
              <span>重试</span>
            </button>
            <Link to={`/search?q=${encodeURIComponent(`T${state.number}`)}`} className="tnum-btn">
              <Search size={14} aria-hidden="true" />
              <span>搜 T{state.number}</span>
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="tnum-page" data-testid="topic-num-not-found">
      <div className="tnum-card">
        <div className="tnum-head">
          <AlertCircle aria-hidden="true" />
          <span>找不到话题 T{state.number}</span>
        </div>
        <p className="tnum-desc">
          这个编号可能不存在、还没有同步上来，或者属于未在网页展示的会话。可以去搜索正文提到它的地方，或浏览全部话题。
        </p>
        <div className="tnum-acts">
          <Link to={`/search?q=${encodeURIComponent(`T${state.number}`)}`} className="tnum-btn pri">
            <Search size={14} aria-hidden="true" />
            <span>搜索提到 T{state.number} 的对话</span>
          </Link>
          <Link to="/topics" className="tnum-btn">去全部话题</Link>
        </div>
      </div>
    </div>
  );
};

export default TopicByNumberPage;
