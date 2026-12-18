/* 数据约定 v107：一键反馈。发件 feedback_submit 的 payload 校验（落库前，workbench.outbox-check.ts 调），以及 Covey 推来的 settings 条目
 * feedback（我的反馈）理成页面要的形状，形状不对的行当没有。纯函数，单测在 scripts/feedback.test.mjs。
 * 截图打没打码网页服务端和 Covey 都核不了，只核用户确认过（masked: true）、类型和大小；文件头由 Covey 核 */
import {
  FEEDBACK_CATEGORIES,
  FEEDBACK_LIMITS,
  FEEDBACK_STATES,
  FEEDBACK_VIAS,
  type FeedbackCategory,
  type FeedbackData,
  type FeedbackItem,
  type FeedbackState,
  type FeedbackStep,
  type FeedbackSubmitResult,
  type FeedbackVia,
  type SayFile,
} from '@shared/api.interface';
import { arr, count, isObj, obj, seconds, str } from './workbench.util';

const UPLOAD_ID = /^[0-9a-f]{32}$/u;
/** 反馈编号：F 加 1 到 7 位数字（Covey 的 core/feedback.py ID） */
export const FEEDBACK_ID_RE = /^F[1-9]\d{0,6}$/u;
const SUBMIT_KEYS = ['category', 'text', 'job_id', 'files', 'masked'] as const;
/** 推来的列表最多理几行（Covey 只推最近 50 条）、每条留几步经过 */
const MAX = { items: 50, history: 20, links: 20 } as const;

const chars = (s: string): number => Array.from(s).length;
/** 按字（码点）截前 n 个，汉字和表情不截半个 */
const cut = (v: unknown, n: number): string => Array.from(str(v)).slice(0, n).join('');
const oneOf = <T extends string>(list: readonly T[], v: unknown): T | undefined =>
  (list as readonly string[]).includes(str(v)) ? (v as T) : undefined;

/**
 * v107：发件 feedback_submit：topic_key 可带（反馈的话题，≤128 字节），不带 project_key；job_id 要和 topic_key 一起带。
 * category 是 FEEDBACK_CATEGORIES 之一；text 去掉首尾空白最多 FEEDBACK_LIMITS.text 字，没带话题时不能空；
 * files 最多 FEEDBACK_LIMITS.images 张 PNG、JPEG、WebP，每张不超过 FEEDBACK_LIMITS.image_bytes，带了就要 masked: true。
 * 给回去的 payload 是理过的（files 只留 id、name、mime、size）；传没传完、库里记的类型和大小由 workbench.outbox.ts 落库前再查
 */
export function feedbackSubmitShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { payload: Record<string, unknown> } | { error: string } {
  if (projectKey) return { error: 'feedback_submit 不带 project_key' };
  if (topicKey && Buffer.byteLength(topicKey, 'utf8') > 128) return { error: 'feedback_submit 的 topic_key 太长（最多 128 字节）' };
  const extra: string | undefined = Object.keys(payload).find((k: string) => !(SUBMIT_KEYS as readonly string[]).includes(k));
  if (extra) return { error: `feedback_submit 不认识 ${extra.slice(0, 20)}` };
  const category: FeedbackCategory | undefined = oneOf(FEEDBACK_CATEGORIES, payload.category);
  if (!category) return { error: `分类只能是 ${FEEDBACK_CATEGORIES.join('、')} 之一` };
  if (payload.text !== undefined && typeof payload.text !== 'string') return { error: '描述要是文字' };
  const text: string = str(payload.text).trim();
  if (chars(text) > FEEDBACK_LIMITS.text) return { error: `描述最多 ${FEEDBACK_LIMITS.text} 字` };
  if (!text && !topicKey) return { error: '写一句遇到了什么问题' };
  const out: Record<string, unknown> = { category, text };
  if (payload.job_id !== undefined) {
    const job: unknown = payload.job_id;
    if (typeof job !== 'number' || !Number.isInteger(job) || job <= 0) return { error: 'job_id 要是任务号' };
    if (!topicKey) return { error: '带了 job_id 就要带 topic_key' };
    out.job_id = job;
  }
  if (payload.files !== undefined) {
    if (!Array.isArray(payload.files)) return { error: '截图的格式不对' };
    if (payload.files.length > FEEDBACK_LIMITS.images) return { error: `一次最多带 ${FEEDBACK_LIMITS.images} 张截图` };
    const files: SayFile[] = [];
    for (const each of payload.files) {
      const d: Record<string, unknown> = obj(each);
      const id: string = str(d.id);
      const name: string = str(d.name);
      const size: unknown = d.size;
      if (!UPLOAD_ID.test(id)) return { error: '截图的附件 id 不合法' };
      if (!name || chars(name) > 200) return { error: '截图的文件名不合法' };
      if (!(FEEDBACK_LIMITS.image_mimes as readonly string[]).includes(str(d.mime))) return { error: '截图只收 PNG、JPEG、WebP' };
      if (typeof size !== 'number' || !Number.isInteger(size) || size <= 0 || size > FEEDBACK_LIMITS.image_bytes) {
        return { error: `每张截图不能超过 ${FEEDBACK_LIMITS.image_bytes / 1024 / 1024} MB` };
      }
      if (files.some((f: SayFile) => f.id === id)) return { error: '同一张截图交了两次' };
      files.push({ id, name, mime: str(d.mime), size });
    }
    if (files.length) {
      if (payload.masked !== true) return { error: '截图要先在标注里把密钥、账号这类信息涂掉，确认打过码再交' };
      out.files = files;
      out.masked = true;
    }
  }
  return { payload: out };
}

function stepOf(v: unknown): FeedbackStep | null {
  const d: Record<string, unknown> = obj(v);
  const state: FeedbackState | undefined = oneOf(FEEDBACK_STATES, d.state);
  if (!state) return null;
  return { state, words: cut(d.words, 20), at: seconds(d.at), note: cut(d.note, 200) };
}

function itemOf(v: unknown): FeedbackItem | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const id: string = str(d.id);
  const state: FeedbackState | undefined = oneOf(FEEDBACK_STATES, d.state);
  if (!FEEDBACK_ID_RE.test(id) || !state) return null;
  const topic: Record<string, unknown> = obj(d.topic);
  const via: FeedbackVia = oneOf(FEEDBACK_VIAS, d.via) ?? 'web';
  return {
    id,
    n: count(d.n) || Number(id.slice(1)),
    state,
    state_words: cut(d.state_words, 20),
    category: oneOf(FEEDBACK_CATEGORIES, d.category) ?? 'other',
    category_words: cut(d.category_words, 20),
    text: cut(d.text, FEEDBACK_LIMITS.text + 1),
    via,
    topic: str(topic.key) ? { key: cut(topic.key, 128), label: cut(topic.label, 20) } : null,
    job_id: count(d.job_id),
    images: count(d.images),
    conclusion: cut(d.conclusion, 801),
    links: arr<unknown>(d.links)
      .map((x: unknown) => obj(x))
      .filter((x: Record<string, unknown>) => str(x.key))
      .slice(0, MAX.links)
      .map((x: Record<string, unknown>) => ({ key: cut(x.key, 128), label: cut(x.label, 20) })),
    handed: cut(d.handed, 20),
    history: arr<unknown>(d.history)
      .map(stepOf)
      .filter((x: FeedbackStep | null): x is FeedbackStep => x !== null)
      .slice(-MAX.history),
    created_at: seconds(d.created_at),
    updated_at: seconds(d.updated_at),
  };
}

/** settings 条目 feedback 理成 FeedbackData；不是对象是 undefined（GET /api/feedback 当没推过） */
export function feedbackOf(v: unknown): FeedbackData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const items: FeedbackItem[] = arr<unknown>(d.items)
    .map(itemOf)
    .filter((x: FeedbackItem | null): x is FeedbackItem => x !== null)
    .slice(0, MAX.items);
  const limits: Record<string, unknown> = obj(d.limits);
  const pick = (k: 'text' | 'images' | 'image_bytes'): number => count(limits[k]) || FEEDBACK_LIMITS[k];
  const mimes: string[] = arr<unknown>(limits.image_mimes).map((x: unknown) => str(x)).filter(Boolean);
  const categories = arr<unknown>(d.categories)
    .map((x: unknown) => obj(x))
    .filter((x: Record<string, unknown>) => oneOf(FEEDBACK_CATEGORIES, x.key))
    .map((x: Record<string, unknown>) => ({ key: x.key as FeedbackCategory, words: cut(x.words, 20) }));
  return {
    items,
    total: Math.max(count(d.total), items.length),
    categories: categories.length ? categories : FEEDBACK_CATEGORIES.map((key: FeedbackCategory) => ({ key, words: key })),
    limits: {
      text: pick('text'),
      images: pick('images'),
      image_bytes: pick('image_bytes'),
      image_mimes: mimes.length ? mimes : [...FEEDBACK_LIMITS.image_mimes],
    },
  };
}

/** feedback_submit 回执的一次性 data（{feedback: 这条反馈}）理成 FeedbackSubmitResult；形状不对是 undefined，页面照旧等 settings 推来的列表 */
export function feedbackSubmitResultOf(v: unknown): FeedbackSubmitResult | undefined {
  const item: FeedbackItem | null = itemOf(obj(v).feedback);
  return item ? { feedback: item } : undefined;
}
