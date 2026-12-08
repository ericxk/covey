import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, SayDelivery, SayFile, SayQuote, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { afterSend } from '@client/src/lib/idle';
import { useSendOutbox } from './sendOp';
import { addPending, getDraft, patchPending, setDraft, type PendingFile } from '@client/src/lib/conv-store';
import { errorText } from './format';
import { useSay, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import { localImage } from './attachments';
import { quoteText, speaker, type RoomTurn } from './room';
import { RouteChip, RouteTop } from './RoomBits';
import { dropMention, participants, plainMentions, type MentionAttrs } from './mention';
import { clearMentionEnv, clearMentionListInteraction, onMentionRequest, setMentionEnv } from './mentionEnv';
import { usePaneId } from './PaneContext';
import type { Trigger } from './RichText';
import { resolveFeedSelection, type SelectionPopoverState } from './SelectionToolbar';
import { appendToDraftMarkdown } from './noteModel';
import {
  boxInput,
  candidates,
  fixedTo,
  knownKey,
  matchMentionCandidates,
  mentionInfo,
  plan as planSay,
  sayPayload,
  strayed,
  syncPicks,
  type Candidate,
  type MentionInfo,
  type Plan,
  type PlanInput,
  type QuoteRef,
} from './collab';


/**
 * 对话底部输入框的点名、汇总方和引用（从 Conversation.tsx 搬出来，T1171）：大厅和话题页能点名的那一套（包 E），
 * 交给谁照 route 算；选中回答里的一段浮出“引用这段”。
 */
export function useConvRoute({ room, topicKey, mode, butler, topic, answering, snap, butlerKey, collabs, collabMap, maxSeq, input, roomTurns, targetJobId, paneActive = true }: {
  room: { lead?: { key: string; project: string } } | undefined;
  topicKey: string;
  mode: 'topic' | 'chat';
  butler: boolean;
  topic: SnapshotTopic | undefined;
  /** 有题在等、还没交：底部输入框就是回答，点名先放下 */
  answering: boolean;
  snap: SnapshotResponse | undefined;
  butlerKey: string | null;
  collabs: CollabView[];
  collabMap: Map<string, CollabView>;
  maxSeq: number;
  input: React.RefObject<ComposerHandle>;
  roomTurns: RoomTurn[];
  /** 当前话题正在运行的任务号：发补充时带上，避免延迟送达并入下一轮 */
  targetJobId?: string;
  /** 当前保活页是否处于前台展示 */
  paneActive?: boolean;
}) {
  const paneId: string = usePaneId();
  const send = useSendOutbox();
  const say = useSay(topicKey);
  // -- 点名、汇总方、引用（大厅和话题页，包 E）：正文里的 @ 胶囊就是参与者（按第一次插入的先后），不从手打的 @ 或 T 号猜；交给谁、谁汇总照 route --------
  // 负责人对话（专项页的对话页签、席位台选中的负责人）交给谁是定的：就是 room.lead 这位，不再去成员栏里找（T1122：做完的专项不在成员栏，
  // 找不到时当成大厅没点人，话交给了管家）
  const fixedLead: string = room?.lead?.key ?? '';
  /** 点到的人（按第一次插入的先后；刷新后从草稿读回时按正文顺序）、用户选的汇总方、引用 */
  const [picks, setPicks] = useState<string[]>(() => participants([], getDraft(topicKey)));
  const [chosen, setChosen] = useState<string | null>(null);
  const [quote, setQuote] = useState<QuoteRef | null>(null);
  /** 光标前正在打的 @（查询词和位置），不在打是 null */
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [active, setActive] = useState<number>(0);
  /** 能点名：大厅（专项页的负责人对话交给谁是定的）、普通话题的话题页（没在答题） */
  const canPick: boolean = room ? !fixedLead : mode === 'topic' && !butler && topic?.kind === 'topic' && !answering;
  const here: string | null = room ? null : topicKey;
  const planInput: PlanInput = boxInput({ room, topicKey, canPick, picks, integrator: chosen }, { quote, snap, butler: butlerKey, collabs });
  const planRef = useRef<PlanInput>(planInput);
  planRef.current = planInput;
  const sayPlan: Plan = planSay(planInput);
  const cands: Candidate[] = useMemo(() => (canPick ? candidates(snap, here ? [here] : []) : []), [canPick, snap, here]);
  const found: Candidate[] | null = canPick ? matchMentionCandidates(cands, trigger, 40) : null;
  useEffect(() => {
    if (!canPick || !paneActive) setTrigger(null);
  }, [canPick, paneActive, topicKey]);
  useEffect(() => {
    if (!canPick || !trigger) return undefined;
    const onOutside = (e: PointerEvent): void => {
      const target: EventTarget | null = e.target;
      if (target instanceof Element && target.closest('[data-testid="mention-list"], .cp-lite, .cp-rich, .cp-richbox')) return;
      clearMentionListInteraction();
      setTrigger(null);
    };
    document.addEventListener('pointerdown', onOutside, true);
    return () => document.removeEventListener('pointerdown', onOutside, true);
  }, [trigger]);
  /** 胶囊和头像条上一位的样子（认不得的 key 不给，胶囊用自己存的名字） */
  const infoOf = (k: string): MentionInfo => mentionInfo(k, snap, butlerKey);
  // 正文变了：名单跟着胶囊走（后加人不偷偷改汇总方，删光就移出）
  const onText = (v: string): void => {
    if (!canPick) return;
    const cur: PlanInput = planRef.current;
    const next = syncPicks(cur, v);
    if (next.integrator !== cur.integrator || next.picks.length !== cur.picks.length || next.picks.some((k: string, i: number) => k !== cur.picks[i])) {
      planRef.current = { ...cur, picks: next.picks, integrator: next.integrator };
      setPicks(next.picks);
      setChosen(next.integrator);
    }
  };
  const [sel, setSel] = useState<SelectionPopoverState | null>(null);
  // 问题面板“写回答”：引用不变，面板不因它重画
  const focusComposer = React.useCallback((): void => input.current?.focus(), []);
  const focusInput = (): void => {
    window.requestAnimationFrame(() => input.current?.focus());
  };
  const putQuote = (q: QuoteRef): void => {
    setQuote(q);
    setSel(null);
    focusInput();
  };
  // 引用一条：结构化引用带它在自己话题里的 seq；属于一次认得的协作就带上它（话进那次协作）
  const quoteOf = (t: RoomTurn, part?: string): void => {
    const c: string = t.collab && collabMap.has(t.collab.key) ? t.collab.key : '';
    putQuote({
      key: t.key, topic_key: t.topic_key, ...(t.orig_seq ? { seq: t.orig_seq } : {}), ...(c ? { collab: c } : {}),
      who: speaker(t, snap, butlerKey).name, text: quoteText(part ?? t.body),
    });
  };
  // 选中一位：把“@查询词”换成胶囊（插入、名单由 onText 跟着算）
  const attrsOf = (k: string): MentionAttrs => {
    const i: MentionInfo = infoOf(k);
    return { key: k, kind: i.kind, label: i.label, ...(i.avatar ? { avatar: i.avatar } : {}), number: i.number ?? null };
  };
  const pickKey = (key: string): void => {
    input.current?.mention(attrsOf(key), trigger ?? undefined);
    setTrigger(null);
    setActive(0);
    focusInput();
  };
  // 移出一位：删掉正文里它的所有 @，走输入框命令通道同步编辑器（名单、汇总方由 onText 重算）
  const dropKey = (key: string): void => {
    const v: string = dropMention(getDraft(topicKey), key);
    if (input.current) input.current.setValue(v);
    else setDraft(topicKey, v);
    onText(v);
  };
  // 话题页“请人一起看”：在输入框末尾打一个 @（和自己打的一样），下面列出能请的
  const invite = (): void => {
    setActive(0);
    const text: string = getDraft(topicKey);
    input.current?.insert(text && !/\s$/u.test(text) ? ' @' : '@');
  };
  // 顶栏「成员」点了一位：按本窗格 paneId 接收，避免多窗格同开时串插到另一格
  useEffect(() => (canPick && paneActive ? onMentionRequest((a: MentionAttrs) => {
    input.current?.mention(a);
    focusInput();
  }, paneId) : undefined), [canPick, paneActive, paneId]);
  // 胶囊要的环境：每位的样子、汇总方（带“汇总”角标）、点胶囊的菜单
  const mentionKeys: string[] = picks;
  const infoMap = useMemo(
    () => new Map<string, MentionInfo>(mentionKeys.filter((k: string) => knownKey(k, snap, butlerKey)).map((k: string) => [k, mentionInfo(k, snap, butlerKey)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mentionKeys.join('\u0000'), snap, butlerKey],
  );
  const summarizer: string | null = sayPlan.chip === 'collab' ? sayPlan.owner : null;
  const canSet: boolean = sayPlan.chip === 'collab' || sayPlan.chip === 'router';
  const setIntegrator = (k: string): void => setChosen(k);
  useEffect(() => {
    if (!canPick || !paneActive) return undefined;
    setMentionEnv({ info: infoMap, summarizer, canSet, setIntegrator, remove: dropKey }, paneId);
    return undefined;
  });
  useEffect(() => () => clearMentionEnv(paneId), [paneId]);
  const isDirectHere = (p: Plan): boolean => p.chip === '' && (!p.topicKey || p.topicKey === topicKey);
  const routeSend = (raw: string, files: SayFile[], delivery?: SayDelivery, reuseImages: string[] = []): boolean => {
    // 正文里的胶囊记号发出去是纯文字 @T586、@管家：模型读得到谁做什么
    const value: string = plainMentions(raw);
    // 名单读最新的（planRef）：输入框发之前刚把编辑器里的字交出来（RichText flush → onText），这一帧的 picks 可能还是旧的
    const cur: PlanInput = planRef.current;
    const curPlan: Plan = cur === planInput ? sayPlan : planSay(cur);
    if (curPlan.blocked) {
      toast.error(curPlan.blocked);
      return false;
    }
    // 认定了对谁说（负责人对话、话题页），算出来却交给别人：拦下不发，不把话悄悄交给管家（T1122）
    const stray: string = strayed(fixedTo({ room, topicKey }), curPlan, snap, butlerKey);
    if (stray) {
      toast.error(stray);
      return false;
    }
    const effectiveDelivery: SayDelivery | undefined = delivery === 'queue' && isDirectHere(curPlan) ? 'queue' : undefined;
    const directTargetJob: string | undefined = effectiveDelivery !== 'queue' && !butler && isDirectHere(curPlan) ? targetJobId : undefined;
    // 话题页没点人也没引用：和原来一样，就是对这个话题说
    if (!room && !cur.picks.length && !cur.quote) {
      say(value, maxSeq, files, effectiveDelivery, directTargetJob, reuseImages);
      return true;
    }
    const payload: Record<string, unknown> = sayPayload(value, files, cur, curPlan, effectiveDelivery, directTargetJob, reuseImages);
    const body: string = typeof payload.text === 'string' ? payload.text : '';
    const target: string | null = curPlan.topicKey;
    if (!target || (!body && !files.length && !reuseImages.length)) return false;
    const id: string = newOpId();
    const files0: PendingFile[] = files.map((f: SayFile) => ({ id: f.id, name: f.name, mime: f.mime, size: f.size, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
    const at: number = Date.now();
    const base: number = maxSeq;
    // 先发请求、下一个任务再画气泡和清掉点名（T1081，同停止按钮）：点击里直接改状态，大厅整段重画排在请求前面
    send.mutate(
      { op_id: id, kind: 'say', topic_key: target, payload },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
    const quotePayload: SayQuote | undefined = payload.quote && typeof payload.quote === 'object'
      ? (payload.quote as SayQuote)
      : undefined;
    afterSend(() => {
      addPending(
        topicKey,
        {
          id,
          text: body,
          at,
          baseSeq: base,
          phase: 'sending',
          targetTopicKey: target,
          room: !!room,
          ...(cur.picks.length ? { to: [...cur.picks] } : {}),
          ...(curPlan.integrator ? { integrator: curPlan.integrator } : {}),
          ...(quotePayload ? { quote: quotePayload } : {}),
          ...(raw !== body ? { rawText: raw } : {}),
          ...(effectiveDelivery === 'queue' ? { delivery: 'queue' } : {}),
          ...(files0.length ? { files: files0 } : {}),
          ...(reuseImages.length ? { reuseImages } : {}),
        },
        target,
        !!room,
        directTargetJob || undefined,
      );
      // 多选只管这一句：发出去就清掉，下一句不自动发给同样几位
      setQuote(null);
      setPicks([]);
      setChosen(null);
      setTrigger(null);
    });
    return true;
  };
  const pickerKeys = (e: KeyLike): boolean => {
    if (!found) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      setTrigger(null);
      return true;
    }
    if (!found.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.shiftKey && !e.altKey) || e.key === 'Tab') {
      e.preventDefault();
      pickKey(found[Math.min(active, found.length - 1)].key);
      return true;
    }
    return false;
  };
  const route: ComposerRoute | null = room || canPick ? {
    top: (
      <RouteTop
        plan={sayPlan}
        quote={quote}
        found={found}
        active={Math.min(active, Math.max(0, (found?.length ?? 1) - 1))}
        info={infoOf}
        onPick={pickKey}
        onClearQuote={() => setQuote(null)}
        onInvite={!room && canPick ? invite : undefined}
        hasPicks={picks.length > 0}
      />
    ),
    chip: fixedLead ? null : <RouteChip plan={sayPlan} info={infoOf} here={here} chosen={!!chosen} onIntegrator={(k: string | null) => setChosen(k)} />,
    title: sayPlan.title,
    keys: canPick ? pickerKeys : undefined,
    send: routeSend,
    onTrigger: canPick
      ? (t: Trigger | null) => {
          setTrigger(t);
          if (t) setActive(0);
        }
      : undefined,
    ...(sayPlan.blocked ? { blocked: sayPlan.blocked } : {}),
  } : null;
  // 回执上的“回复这次协作”：引用带上协作，由它的汇总方接
  const replyCollab = (row: RoomTurn, c: CollabView | undefined): void => {
    if (!c) return;
    const asked: string = c.asks.find((a) => a.to === topicKey)?.text ?? '';
    putQuote({ key: row.key, topic_key: topicKey, ...(row.seq ? { seq: row.seq } : {}), collab: c.key, who: '这次协作', text: asked });
  };

  // 选中回答里的一段：在话题页与大厅/负责人房间均浮出轻工具条（只认单条消息之内的选区）
  const onMouseUp = (feedRoot?: Element | null): void => {
    if (!room && mode !== 'topic') return;
    window.setTimeout(() => {
      const parsed: SelectionPopoverState | null = resolveFeedSelection(
        window.getSelection(),
        feedRoot ?? null,
        { width: window.innerWidth, height: window.innerHeight },
      );
      if (!parsed) {
        setSel(null);
        return;
      }
      if (room && parsed.roomKey) {
        const hit: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === parsed.roomKey);
        if (!hit) {
          setSel(null);
          return;
        }
      }
      setSel(parsed);
    }, 0);
  };

  /** 划词点击「追问这段」：大厅走结构化引用；普通话题页优先带结构化引用芯片，不可点名时以引用块填入输入框 */
  const askSelection = (target: SelectionPopoverState, fallbackWho = '原回答'): void => {
    if (room && target.roomKey) {
      const rt: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === target.roomKey);
      if (rt) {
        quoteOf(rt, target.text);
        return;
      }
    }
    if (canPick) {
      putQuote({
        key: target.seq ? `${topicKey}:${target.seq}` : topicKey,
        topic_key: target.topicKey || topicKey,
        ...(target.seq ? { seq: target.seq } : {}),
        who: fallbackWho,
        text: quoteText(target.text),
      });
      return;
    }
    const quoted: string = target.text
      .split('\n')
      .map((line: string) => `> ${line}`)
      .join('\n');
    const merged: string = appendToDraftMarkdown(getDraft(topicKey), `${quoted}\n\n`);
    if (input.current) input.current.setValue(merged);
    else setDraft(topicKey, merged);
    setSel(null);
    focusInput();
  };

  return { route, onText, putQuote, quoteOf, sel, setSel, focusComposer, replyCollab, onMouseUp, askSelection, canQueue: isDirectHere(sayPlan), hasMentionTrigger: Boolean(trigger) };
}
