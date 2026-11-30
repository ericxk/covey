/* 输入框里 @ 胶囊的环境（每位的样子、汇总方、胶囊菜单能做什么）和往输入框插胶囊的请求（T1081 从 MentionNode.tsx 拆出来）：
 * 对话页、顶栏「成员」只用这些，不用再静态引入 TipTap（轻输入框时整个编辑器都不加载）。 */
import { useSyncExternalStore } from 'react';
import type { MentionInfo } from './collab';
import type { MentionAttrs } from './mention';

/** 输入框外面告诉胶囊的：每位现在是什么样、谁是汇总方、点胶囊菜单能做什么 */
export interface Env {
  info: ReadonlyMap<string, MentionInfo>;
  /** 多人协作时当前的汇总方（带“汇总”角标）；没有就是 null */
  summarizer: string | null;
  /** 胶囊菜单里能不能“设为汇总方”（多人协作或管家归口时才有意义） */
  canSet: boolean;
  setIntegrator: (key: string) => void;
  remove: (key: string) => void;
}

const NONE: Env = { info: new Map(), summarizer: null, canSet: false, setIntegrator: () => undefined, remove: () => undefined };
let env: Env = NONE;
const subs = new Set<() => void>();
const subscribe = (fn: () => void): (() => void) => {
  subs.add(fn);
  return () => subs.delete(fn);
};

/** 换一份环境（只在有变化时通知，免得每次重画都重画所有胶囊） */
export function setMentionEnv(next: Env): void {
  if (env.info === next.info && env.summarizer === next.summarizer && env.canSet === next.canSet
    && env.setIntegrator === next.setIntegrator && env.remove === next.remove) return;
  env = next;
  subs.forEach((f: () => void) => f());
}
export const clearMentionEnv = (): void => setMentionEnv(NONE);
export const useEnv = (): Env => useSyncExternalStore(subscribe, () => env, () => NONE);

/** 顶栏「成员」和别处要往输入框插胶囊时，用这个递过去（输入框是唯一的接收方） */
type Request = (attrs: MentionAttrs) => void;
const requests = new Set<Request>();
export const onMentionRequest = (fn: Request): (() => void) => {
  requests.add(fn);
  return () => requests.delete(fn);
};
export const requestMention = (attrs: MentionAttrs): void => requests.forEach((f: Request) => f(attrs));
