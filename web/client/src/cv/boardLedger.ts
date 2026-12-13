/** 看板一行入口与全部话题页底部「编号去向」纯状态机与口径格式化（无 React 依赖，便于单测）。
 *  规则：
 *  - 看板常态只露一行「全部话题 N 个 >」；仅当「没列上」或「空号」大于 0 时在看板附带异常提醒。
 *  - 完整编号去向（T1..TN 七行 + 编号前老话题）移至全部话题页（/topics）底部小字，可按需展开明细。
 *  - 数字规范：T 号标识符绝不带千分位逗号（如 T1234），纯计数使用等宽千分位（如 1,825）。 */
import {
  LEDGER_OUTSIDE,
  LEDGER_ROWS,
  type LedgerRow,
  type TopicLedger,
} from '@shared/api.interface';
import { ledgerOf } from '@shared/topicLedger';

export type LedgerViewMode = 'normal' | 'alert' | 'clean' | 'loading' | 'fallback';

export type LedgerDotTone = 'ok' | 'warn' | 'muted';

export type LedgerBarTone = 'board' | 'archive' | 'other' | 'warn';

export interface LedgerOutsideChip {
  kind: typeof LEDGER_OUTSIDE[number];
  label: string;
  count: number;
}

export interface LedgerRowView {
  key: LedgerRow;
  name: string;
  desc: string;
  count: number;
  isZero: boolean;
  isAlert: boolean;
  route?: '/topics';
  linkText?: string;
  primaryLink?: boolean;
  outsideChips: LedgerOutsideChip[];
}

export interface LedgerBarSegment {
  tone: LedgerBarTone;
  label: string;
  count: number;
  pct: number;
}

export interface BoardLedgerView {
  mode: LedgerViewMode;
  dotTone: LedgerDotTone;
  /** 全部话题总数（看板右上角与全部话题页头统一口径） */
  allTotal: number;
  /** 近期常驻准数：有效总账取 rows.board + old_on_board，加载与降级态回退快照计数 */
  boardTotal: number;
  /** 本地快照计数（供加载与降级说明引用） */
  snapshotBoardTotal: number;
  /** 仅 ready 三态（normal / alert / clean）存在，且已通过恒等式校验 */
  ledger: TopicLedger | null;
  latest: number;
  /** latest - rows.board（非近期常驻的带编号话题数） */
  diff: number;
  /** rows.unlisted + rows.missing（> 0 时触发看板提醒与异常核查态） */
  alertCount: number;
  /** 七行总和（ready 态下严格等于 latest） */
  rowSum: number;
  rows: LedgerRowView[];
  barSegments: LedgerBarSegment[];
  /** 看板一行入口文字（全部话题 N 个） */
  boardEntryText: string;
  /** 仅没列上或空号 > 0 时的看板提醒文案；常态为 null */
  boardAlertText: string | null;
  /** 全部话题页底部小字一行摘要 */
  topicsFooterSummary: string;
}

interface RowMeta {
  key: LedgerRow;
  name: string;
  desc: string;
  zeroDesc?: string;
  alertDesc?: string;
  isAlertRow?: boolean;
  route?: '/topics';
  linkText?: string;
  primaryLink?: boolean;
}

const ROW_META: readonly RowMeta[] = [
  { key: 'board', name: '近期对话', desc: '已在网页常驻的带号话题', route: '/topics', linkText: '看全部话题' },
  { key: 'archive', name: '更早话题', desc: '点开自动载入对话', route: '/topics', linkText: '看全部话题', primaryLink: true },
  { key: 'lead', name: '专项负责人', desc: '早期占过号的负责人' },
  { key: 'empty', name: '空话题', desc: '建过但没跑过任务' },
  { key: 'outside', name: '别的渠道', desc: '群聊、代答和直答等来源' },
  { key: 'unlisted', name: '没列上', desc: '还没列进全部话题', zeroDesc: '都已列进全部话题', alertDesc: '还没列进全部话题', isAlertRow: true },
  { key: 'missing', name: '空号', desc: '建话题中断留下的空号', zeroDesc: '无空号', alertDesc: '建话题中断留下的空号', isAlertRow: true },
];

export const OUTSIDE_LABELS: Record<typeof LEDGER_OUTSIDE[number], string> = {
  group: '群聊',
  proxy: '代答',
  answer_only: '直答',
};

/** 纯计数格式化：千分位分隔（配合 CSS tabular-nums 等宽对齐） */
export function formatCount(n: number): string {
  const safe: number = Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  return safe.toLocaleString('en-US');
}

/** T 号标识符格式化：不带千分位逗号（如 T1234，禁止 T1,234） */
export function formatTopicNo(n: number): string {
  const safe: number = Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  return `T${safe}`;
}

export interface DeriveBoardLedgerInput {
  /** GET /api/ledger 返回数据；首次加载未完成时为 undefined，未推送/失败为 null */
  ledger: TopicLedger | null | undefined;
  /** 首次请求尚未返回结果 */
  loading: boolean;
  /** 请求层是否出错 */
  error?: boolean;
  /** 本地快照里当前普通话题总数（加载与降级态回退准数） */
  snapshotBoardTotal: number;
  /** 由全部话题索引计算出的统一总数（优先使用） */
  allTopicsTotal?: number;
}

function buildAlertText(unlisted: number, missing: number): string | null {
  const parts: string[] = [];
  if (unlisted > 0) parts.push(`没列上 ${formatCount(unlisted)}`);
  if (missing > 0) parts.push(`空号 ${formatCount(missing)}`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

function buildFooterSummary(verified: TopicLedger, outsideChips: readonly LedgerOutsideChip[]): string {
  if (verified.latest === 0) return '还没分过 T 号';
  const topicTotal: number = verified.rows.board + verified.rows.archive + verified.old_on_board;
  const oldSuffix: string = verified.old_on_board > 0 ? `（含编号前 ${formatCount(verified.old_on_board)}）` : '';
  const parts: string[] = [
    `编号至 ${formatTopicNo(verified.latest)}`,
    `话题 ${formatCount(topicTotal)}${oldSuffix}`,
  ];
  if (verified.rows.lead > 0) parts.push(`负责人 ${formatCount(verified.rows.lead)}`);
  if (verified.rows.empty > 0) parts.push(`空话题 ${formatCount(verified.rows.empty)}`);
  if (verified.rows.outside > 0) {
    const sub: string = outsideChips.map((c) => `${c.label} ${formatCount(c.count)}`).join(' / ');
    parts.push(`别的渠道 ${formatCount(verified.rows.outside)}${sub ? `（${sub}）` : ''}`);
  }
  if (verified.rows.unlisted > 0) parts.push(`没列上 ${formatCount(verified.rows.unlisted)}`);
  if (verified.rows.missing > 0) parts.push(`空号 ${formatCount(verified.rows.missing)}`);
  return parts.join(' · ');
}

export function deriveBoardLedgerView(input: DeriveBoardLedgerInput): BoardLedgerView {
  const snapshotBoardTotal: number = Number.isFinite(input.snapshotBoardTotal)
    ? Math.max(0, Math.trunc(input.snapshotBoardTotal))
    : 0;
  const fallbackAll: number = typeof input.allTopicsTotal === 'number' && Number.isFinite(input.allTopicsTotal)
    ? Math.max(0, Math.trunc(input.allTopicsTotal))
    : snapshotBoardTotal;

  if (input.loading && input.ledger === undefined && !input.error) {
    return {
      mode: 'loading',
      dotTone: 'muted',
      allTotal: fallbackAll,
      boardTotal: snapshotBoardTotal,
      snapshotBoardTotal,
      ledger: null,
      latest: 0,
      diff: 0,
      alertCount: 0,
      rowSum: 0,
      rows: [],
      barSegments: [],
      boardEntryText: `全部话题 ${formatCount(fallbackAll)} 个`,
      boardAlertText: null,
      topicsFooterSummary: '编号去向核对中…',
    };
  }

  const verified: TopicLedger | null = input.error ? null : ledgerOf(input.ledger);
  if (!verified) {
    return {
      mode: 'fallback',
      dotTone: 'muted',
      allTotal: fallbackAll,
      boardTotal: snapshotBoardTotal,
      snapshotBoardTotal,
      ledger: null,
      latest: 0,
      diff: 0,
      alertCount: 0,
      rowSum: 0,
      rows: [],
      barSegments: [],
      boardEntryText: `全部话题 ${formatCount(fallbackAll)} 个`,
      boardAlertText: null,
      topicsFooterSummary: '编号去向暂不可用',
    };
  }

  const boardTotal: number = verified.rows.board + verified.old_on_board;
  const ledgerAllTotal: number = verified.rows.board + verified.rows.archive + verified.old_on_board;
  const allTotal: number = typeof input.allTopicsTotal === 'number' && Number.isFinite(input.allTopicsTotal)
    ? Math.max(0, Math.trunc(input.allTopicsTotal))
    : Math.max(ledgerAllTotal, snapshotBoardTotal);
  const diff: number = verified.latest - verified.rows.board;
  const alertCount: number = verified.rows.unlisted + verified.rows.missing;
  const rowSum: number = LEDGER_ROWS.reduce((acc: number, key: LedgerRow) => acc + verified.rows[key], 0);
  const mode: LedgerViewMode = alertCount > 0 ? 'alert' : diff === 0 ? 'clean' : 'normal';
  const dotTone: LedgerDotTone = alertCount > 0 ? 'warn' : 'ok';

  const outsideChips: LedgerOutsideChip[] = LEDGER_OUTSIDE
    .map((kind) => ({ kind, label: OUTSIDE_LABELS[kind], count: verified.outside[kind] ?? 0 }))
    .filter((item) => item.count > 0);

  const rows: LedgerRowView[] = ROW_META.map((meta) => {
    const count: number = verified.rows[meta.key];
    const isAlert: boolean = Boolean(meta.isAlertRow && count > 0);
    const isZero: boolean = count === 0;
    const desc: string = meta.isAlertRow
      ? (count > 0 ? (meta.alertDesc ?? meta.desc) : (meta.zeroDesc ?? meta.desc))
      : meta.desc;
    const canLink: boolean = Boolean(meta.route && count > 0);
    return {
      key: meta.key,
      name: meta.name,
      desc,
      count,
      isZero,
      isAlert,
      ...(canLink ? { route: meta.route, linkText: meta.linkText, primaryLink: meta.primaryLink } : {}),
      outsideChips: meta.key === 'outside' && count > 0 ? outsideChips : [],
    };
  });

  const barSegments: LedgerBarSegment[] = [];
  if (verified.latest > 0) {
    const otherCount: number = verified.rows.lead + verified.rows.empty + verified.rows.outside;
    const raw: Array<{ tone: LedgerBarTone; label: string; count: number }> = [
      { tone: 'board', label: '近期对话', count: verified.rows.board },
      { tone: 'archive', label: '更早话题', count: verified.rows.archive },
      { tone: 'other', label: '其余去向', count: otherCount },
      { tone: 'warn', label: '待核查', count: alertCount },
    ];
    for (const seg of raw) {
      if (seg.count <= 0) continue;
      barSegments.push({
        ...seg,
        pct: (seg.count / verified.latest) * 100,
      });
    }
  }

  return {
    mode,
    dotTone,
    allTotal,
    boardTotal,
    snapshotBoardTotal,
    ledger: verified,
    latest: verified.latest,
    diff,
    alertCount,
    rowSum,
    rows,
    barSegments,
    boardEntryText: `全部话题 ${formatCount(allTotal)} 个`,
    boardAlertText: buildAlertText(verified.rows.unlisted, verified.rows.missing),
    topicsFooterSummary: buildFooterSummary(verified, outsideChips),
  };
}
