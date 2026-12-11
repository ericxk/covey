/**
 * 通用聊天结构化卡片与摘要卡渲染组件（平台中立、零裸色、复用 Md.tsx 与暖石色板）：
 * - ImCardView：宽幅左对齐卡片，支持色带标题、标签、Markdown、两列短字段、权重多列、可点折叠面板、
 *   10 行分页表格、卡片内图片/文件、外链按钮与禁用回调提示；
 * - ImSummaryCardView：链接、文档、名片、合并转发摘要卡（合并转发支持原地展开预览条）。
 */
import React, { useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  Link2,
  UserRound,
  Users,
} from 'lucide-react';
import { Md } from './Md';
import { cleanImPreviewText } from './imTextClean';
import {
  formatAttachmentSize,
  type ImCard,
  type ImCardAction,
  type ImCardBlock,
  type ImCardField,
  type ImCardTable,
  type ImCardTag,
  type ImCardTone,
  type ImSummaryCard,
} from './imChat';

function toneClass(tone?: ImCardTone): string {
  return tone ? `tone-${tone}` : 'tone-default';
}

const CardTableBlock: React.FC<{ table: ImCardTable }> = ({ table }) => {
  const limit: number = Math.max(1, table.pageSize ?? 10);
  const [expanded, setExpanded] = useState<boolean>(false);
  const shown: string[][] = expanded || table.rows.length <= limit ? table.rows : table.rows.slice(0, limit);
  const hasMore: boolean = table.rows.length > limit;
  return (
    <div className="im-card-table-box" data-testid="im-card-table">
      <div className="im-card-table-wrap">
        <table className="im-card-table">
          <thead>
            <tr>
              {table.columns.map((col: string, cIdx: number) => (
                <th key={cIdx}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row: string[], rIdx: number) => (
              <tr key={rIdx}>
                {table.columns.map((_, cIdx: number) => (
                  <td key={cIdx}>{row[cIdx] ?? ''}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {hasMore ? (
        <button
          type="button"
          className="im-card-table-more"
          onClick={(e) => {
            e.stopPropagation();
            setExpanded((v) => !v);
          }}
        >
          {expanded ? '收起表格' : `展开全部 ${table.rows.length} 行`}
        </button>
      ) : null}
    </div>
  );
};

/**
 * 识别卡片字段里常见的「首行标签 + 换行 + 字段值」写法（如 `**提交人**\n张三` 或 `审批事由：\n权限申请`），
 * 拆成次级灰字标签与主字内容两层；其余复杂 Markdown 维持原样渲染。
 */
function splitFieldLabelValue(raw: string): { label: string; value: string } | null {
  const normalized: string = raw.replace(/\r\n/gu, '\n').trim();
  const nl: number = normalized.indexOf('\n');
  if (nl === -1) return null;
  const firstLine: string = normalized.slice(0, nl).trim();
  const rest: string = normalized.slice(nl + 1).trim();
  if (!firstLine || !rest) return null;
  const boldMatch: RegExpMatchArray | null = firstLine.match(/^\*\*([^*\n]{1,28})\*\*[:：]?$/u);
  if (boldMatch) {
    const label: string = boldMatch[1].trim().replace(/[:：]$/u, '');
    return label ? { label, value: rest } : null;
  }
  // 标题、列表、代码块或链接不拆为字段标签
  if (/^(?:[#>`\-+]|\*\s|\d+\.\s)/u.test(firstLine) || firstLine.includes('](')) return null;
  const plainLabel: string = firstLine.replace(/[:：]$/u, '').trim();
  if (plainLabel.length >= 1 && plainLabel.length <= 20 && !/[`*_~[\]<>]/u.test(plainLabel)) {
    return { label: plainLabel, value: rest };
  }
  return null;
}

/** 连续 short 字段两列并排，非 short 字段独占整行 */
const CardFieldsBlock: React.FC<{ items: readonly ImCardField[] }> = ({ items }) => {
  const groups: Array<{ short: boolean; items: ImCardField[] }> = [];
  for (const item of items) {
    const isShort: boolean = Boolean(item.short);
    const last = groups[groups.length - 1];
    if (isShort && last && last.short) {
      last.items.push(item);
    } else {
      groups.push({ short: isShort, items: [item] });
    }
  }
  return (
    <div className="im-card-fields">
      {groups.map((g, gIdx) => (
        <div key={gIdx} className={g.short ? 'im-card-fields-grid' : 'im-card-fields-full'}>
          {g.items.map((fi, fIdx) => {
            const pair = splitFieldLabelValue(fi.markdown);
            return (
              <div key={fIdx} className="im-card-field">
                {pair ? (
                  <>
                    <div className="im-card-field-label">{pair.label}</div>
                    <div className="im-card-field-val im-card-md">
                      <Md body={pair.value} breaks />
                    </div>
                  </>
                ) : (
                  <div className="im-card-md">
                    <Md body={fi.markdown} breaks />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
};

interface BlockRenderContext {
  renderImage?: (block: Extract<ImCardBlock, { type: 'image' }>) => React.ReactNode;
  renderFile?: (block: Extract<ImCardBlock, { type: 'file' }>) => React.ReactNode;
}

const CardBlocks: React.FC<{
  blocks: readonly ImCardBlock[];
  ctx: BlockRenderContext;
}> = ({ blocks, ctx }) => (
  <>
    {blocks.map((b, idx) => {
      switch (b.type) {
        case 'markdown':
          return (
            <div key={idx} className="im-card-md">
              <Md body={b.content} breaks />
            </div>
          );
        case 'divider':
          return <hr key={idx} className="im-card-div" />;
        case 'fields':
          return <CardFieldsBlock key={idx} items={b.items} />;
        case 'columns': {
          const tpl: string = b.columns
            .map((col) => `minmax(0, ${Math.max(1, Math.min(12, col.weight ?? 1))}fr)`)
            .join(' ');
          return (
            <div
              key={idx}
              className="im-card-cols"
              style={{ ['--im-card-cols' as string]: tpl } as React.CSSProperties}
            >
              {b.columns.map((col, cIdx) => (
                <div key={cIdx} className={`im-card-col${col.tone ? ` ${toneClass(col.tone)}` : ''}`}>
                  <CardBlocks blocks={col.blocks} ctx={ctx} />
                </div>
              ))}
            </div>
          );
        }
        case 'panel':
          return (
            <details
              key={idx}
              className="im-card-panel"
              open={Boolean(b.expanded)}
              onClick={(e) => e.stopPropagation()}
            >
              <summary className="im-card-panel-sum">
                <ChevronDown className="im-card-panel-chev" aria-hidden="true" />
                <span>{cleanImPreviewText(b.title) || b.title}</span>
              </summary>
              <div className="im-card-panel-body">
                <CardBlocks blocks={b.blocks} ctx={ctx} />
              </div>
            </details>
          );
        case 'table':
          return <CardTableBlock key={idx} table={b.table} />;
        case 'image':
          if (ctx.renderImage) {
            return (
              <div key={idx} className="im-card-media" data-testid="im-card-media">
                {ctx.renderImage(b)}
              </div>
            );
          }
          return (
            <div key={idx} className="im-card-media-stub">
              <ImageIcon aria-hidden="true" />
              <span>{b.alt || '卡片图片'}</span>
            </div>
          );
        case 'file':
          if (ctx.renderFile) {
            return (
              <div key={idx} className="im-card-media">
                {ctx.renderFile(b)}
              </div>
            );
          }
          return (
            <div key={idx} className="im-card-file-stub">
              <FileText aria-hidden="true" />
              <span className="im-card-file-name">{b.name}</span>
              {b.sizeBytes !== undefined ? (
                <span className="im-card-file-sz short">{formatAttachmentSize(b.sizeBytes)}</span>
              ) : null}
            </div>
          );
        case 'note':
          return (
            <div key={idx} className="im-card-note">
              <span className="im-card-note-item">{b.content}</span>
            </div>
          );
        case 'tags':
          return (
            <div key={idx} className="im-card-tags">
              {b.items.map((tg: ImCardTag, tIdx) => (
                <span key={tIdx} className={`im-card-tag short ${toneClass(tg.tone)}${tg.solid ? ' is-solid' : ''}`}>
                  {tg.text}
                </span>
              ))}
            </div>
          );
        case 'actions':
          return (
            <div key={idx} className="im-card-acts" onClick={(e) => e.stopPropagation()}>
              {b.items.map((act: ImCardAction, aIdx) => {
                const styleCls: string = act.style ? `is-${act.style}` : 'is-default';
                if (act.url) {
                  return (
                    <a
                      key={aIdx}
                      href={act.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`im-card-act-btn is-link ${styleCls}`}
                      data-testid="im-card-act-link"
                    >
                      <span>{act.label}</span>
                      <ExternalLink aria-hidden="true" />
                    </a>
                  );
                }
                return (
                  <button
                    key={aIdx}
                    type="button"
                    className={`im-card-act-btn is-disabled ${styleCls}`}
                    disabled
                    title="该交互需在原应用中操作"
                  >
                    <span>{act.label}</span>
                  </button>
                );
              })}
            </div>
          );
        case 'container':
          return (
            <div key={idx} className={`im-card-box ${toneClass(b.tone)}`}>
              <CardBlocks blocks={b.blocks} ctx={ctx} />
            </div>
          );
        case 'unsupported':
          return (
            <div key={idx} className="im-card-unsup">
              {b.label}
            </div>
          );
        default:
          return null;
      }
    })}
  </>
);

export const ImCardView: React.FC<{
  card: ImCard;
  openUrl?: string | null;
  openExternalLabel?: string;
  renderImage?: (block: Extract<ImCardBlock, { type: 'image' }>) => React.ReactNode;
  renderFile?: (block: Extract<ImCardBlock, { type: 'file' }>) => React.ReactNode;
}> = ({ card, openUrl, openExternalLabel, renderImage, renderFile }) => {
  const hdr = card.header;
  const linkUrl: string | null = hdr?.openUrl || openUrl || null;
  const hasFooter: boolean = Boolean(card.truncated || card.needsSourceApp);
  return (
    <div className="im-card" data-testid="im-card-view">
      {hdr ? (
        <div className={`im-card-hdr ${toneClass(hdr.tone)}`}>
          <div className="im-card-hdr-main">
            <div className="im-card-hdr-row">
              {linkUrl ? (
                <a
                  href={linkUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="im-card-title-link"
                  onClick={(e) => e.stopPropagation()}
                >
                  <span className="im-card-title">{cleanImPreviewText(hdr.title) || hdr.title}</span>
                  <ExternalLink className="im-card-title-ext" aria-hidden="true" />
                </a>
              ) : (
                <span className="im-card-title">{cleanImPreviewText(hdr.title) || hdr.title}</span>
              )}
              {card.streaming ? <span className="im-card-tag short tone-blue">更新中</span> : null}
              {hdr.tags?.map((tg, tIdx) => (
                <span key={tIdx} className={`im-card-tag short ${toneClass(tg.tone)}${tg.solid ? ' is-solid' : ''}`}>
                  {tg.text}
                </span>
              ))}
            </div>
            {hdr.subtitle ? <div className="im-card-sub">{cleanImPreviewText(hdr.subtitle)}</div> : null}
          </div>
        </div>
      ) : null}

      <div className="im-card-body">
        <CardBlocks blocks={card.blocks} ctx={{ renderImage, renderFile }} />
      </div>

      {hasFooter ? (
        <div className="im-card-foot">
          <span className="im-card-foot-note">
            {card.truncated ? '卡片内容较长，已截断部分内容' : '部分交互仅在原应用可用'}
          </span>
          {linkUrl ? (
            <a
              href={linkUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="im-card-foot-link"
              onClick={(e) => e.stopPropagation()}
            >
              <span>{openExternalLabel || '在原应用打开'}</span>
              <ExternalLink aria-hidden="true" />
            </a>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

const SUMMARY_VARIANT_LABELS: Readonly<Record<ImSummaryCard['variant'], string>> = {
  link: '网页链接',
  doc: '云文档',
  share_chat: '群名片',
  share_user: '联系人名片',
  forward: '聊天记录',
};

export const ImSummaryCardView: React.FC<{
  card: ImSummaryCard;
  onOpenForward?: () => void;
}> = ({ card, onOpenForward }) => {
  const [openPreview, setOpenPreview] = useState<boolean>(false);
  const previews = card.previews ?? [];

  // 合并转发单卡：308px 宽 + 左侧 2px 金色竖条 + 摘要预览；声明 merge_forward_detail 时点击打开 480px 递归弹窗，否则回落原地展开
  if (card.variant === 'forward') {
    const canOpenModal: boolean = Boolean(onOpenForward);
    const shown = !canOpenModal && openPreview ? previews : previews.slice(0, 4);
    const metaText: string =
      card.subtitle || (card.count && card.count > 0 ? `共 ${card.count} 条聊天记录` : '');
    const mainBody = (
      <>
        <div className="im-fwd-head">
          <div className="im-fwd-title">{cleanImPreviewText(card.title) || card.title}</div>
          {!canOpenModal && card.url ? <ExternalLink className="im-sum-ext" aria-hidden="true" /> : null}
        </div>
        {shown.length > 0 ? (
          <div className="im-fwd-previews">
            {shown.map((line, idx) => (
              <div key={idx} className="im-fwd-line">
                {line.sender ? <span className="im-fwd-who">{line.sender}：</span> : null}
                <span className="im-fwd-txt">{cleanImPreviewText(line.text)}</span>
              </div>
            ))}
          </div>
        ) : metaText ? (
          <div className="im-fwd-meta">{cleanImPreviewText(metaText)}</div>
        ) : null}
      </>
    );
    if (canOpenModal) {
      return (
        <div
          className="im-sum-card is-forward is-interactive"
          data-testid="im-summary-card"
        >
          <button
            type="button"
            className="im-fwd-trigger"
            data-testid="im-forward-card-open"
            onClick={(e) => {
              e.stopPropagation();
              onOpenForward?.();
            }}
          >
            <div className="im-fwd-body">{mainBody}</div>
            <div className="im-fwd-foot">
              <span className="im-fwd-count">{metaText || '聊天记录'}</span>
              <span className="im-fwd-more-hint short">
                <span>查看详情</span>
                <ChevronRight aria-hidden="true" />
              </span>
            </div>
          </button>
        </div>
      );
    }
    const hasFoot: boolean = previews.length > 4 || Boolean(metaText && shown.length > 0);
    return (
      <div className="im-sum-card is-forward" data-testid="im-summary-card">
        {card.url ? (
          <a
            href={card.url}
            target="_blank"
            rel="noopener noreferrer"
            className="im-fwd-link"
            onClick={(e) => e.stopPropagation()}
          >
            {mainBody}
          </a>
        ) : (
          <div className="im-fwd-body">{mainBody}</div>
        )}
        {hasFoot ? (
          <div className="im-fwd-foot">
            {metaText ? <span className="im-fwd-count">{metaText}</span> : <span />}
            {previews.length > 4 ? (
              <button
                type="button"
                className="im-sum-more"
                onClick={(e) => {
                  e.stopPropagation();
                  setOpenPreview((v) => !v);
                }}
              >
                {openPreview ? '收起记录' : `展开全部 ${previews.length} 条`}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  const Icon =
    card.variant === 'doc'
      ? FileText
      : card.variant === 'share_chat'
        ? Users
        : card.variant === 'share_user'
          ? UserRound
          : Link2;

  const subText: string = card.subtitle || SUMMARY_VARIANT_LABELS[card.variant];

  const head = (
    <div className="im-sum-head">
      <span className="im-sum-ico" aria-hidden="true">
        <Icon />
      </span>
      <div className="im-sum-meta">
        <div className="im-sum-title">{cleanImPreviewText(card.title) || card.title}</div>
        <div className="im-sum-sub">{cleanImPreviewText(subText) || subText}</div>
      </div>
      {card.url ? <ExternalLink className="im-sum-ext" aria-hidden="true" /> : null}
    </div>
  );

  return (
    <div className="im-sum-card" data-testid="im-summary-card">
      {card.url ? (
        <a
          href={card.url}
          target="_blank"
          rel="noopener noreferrer"
          className="im-sum-link"
          onClick={(e) => e.stopPropagation()}
        >
          {head}
        </a>
      ) : (
        head
      )}
      {previews.length > 0 ? (
        <div className="im-sum-preview">
          {(openPreview ? previews : previews.slice(0, 3)).map((line, idx) => (
            <div key={idx} className="im-sum-line">
              {line.sender ? `${line.sender}：` : ''}
              {cleanImPreviewText(line.text)}
            </div>
          ))}
          {previews.length > 3 ? (
            <button
              type="button"
              className="im-sum-more"
              onClick={(e) => {
                e.stopPropagation();
                setOpenPreview((v) => !v);
              }}
            >
              {openPreview ? '收起记录' : `展开全部 ${previews.length} 条`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};
