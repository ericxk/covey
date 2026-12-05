/**
 * 网页分享（长图 / 飞书文档 / 网页快照）与消息转给负责人的纯数据格式化工具（单测可直接导入验证）。
 */
import type { SnapshotProject, TurnView } from '@shared/api.interface';
import type { ShareImage, ShareTurn } from '@shared/shareHtml';

export interface ShareRound {
  key: string;
  seq: number;
  who: string;
  owner: TurnView[];
  agent: TurnView | null;
}

function fmtClock(epochSec?: number | null): string {
  if (!epochSec) return '';
  const d = new Date(epochSec * 1000);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 提取一组轮次里全部已同步图片的 id（去重，保留顺序，上限 9 张） */
export function collectRoundImageIds(rounds: ShareRound[], limit = 9): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const push = (t: TurnView | null | undefined): void => {
    for (const img of t?.images ?? []) {
      const id = String(img?.id || '').trim().toLowerCase();
      if (!id || img.gone || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
      if (out.length >= limit) return;
    }
  };
  for (const r of rounds) {
    for (const o of r.owner) {
      push(o);
      if (out.length >= limit) return out;
    }
    push(r.agent);
    if (out.length >= limit) return out;
  }
  return out;
}

/** 把勾选轮次转成前后端共用的 ShareTurn[]（支持挂入已抓取的 base64 图片映射） */
export function roundsToShareTurns(rounds: ShareRound[], dataUrls?: ReadonlyMap<string, string>): ShareTurn[] {
  const turns: ShareTurn[] = [];
  const pickImages = (t: TurnView): ShareImage[] | undefined => {
    if (!t.images?.length || !dataUrls) return undefined;
    const imgs: ShareImage[] = [];
    for (const im of t.images) {
      const u = dataUrls.get(String(im.id || '').toLowerCase());
      if (u) imgs.push({ dataUrl: u, ...(im.note ? { alt: im.note } : {}) });
    }
    return imgs.length ? imgs : undefined;
  };

  for (const r of rounds) {
    for (const o of r.owner) {
      const body = String(o.body || '').trim();
      const images = pickImages(o);
      if (!body && !images?.length) continue;
      turns.push({
        role: 'owner',
        who: '我',
        time: fmtClock(o.started_at || o.ended_at),
        body,
        ...(images ? { images } : {}),
      });
    }
    if (r.agent) {
      const body = String(r.agent.body || '').trim();
      const images = pickImages(r.agent);
      if (body || images?.length) {
        turns.push({
          role: 'agent',
          who: r.who || 'Covey',
          time: fmtClock(r.agent.ended_at || r.agent.started_at),
          body,
          ...(images ? { images } : {}),
        });
      }
    }
  }
  return turns;
}

/** 把勾选轮次转成排版清晰的 Markdown（供导出飞书云文档或剪贴板复制） */
export function roundsToMarkdown(title: string, subtitle: string, rounds: ShareRound[]): string {
  const headTitle = (title || 'Covey 对话分享').trim();
  const lines: string[] = [`# ${headTitle}`];
  if (subtitle.trim()) lines.push('', `> ${subtitle.trim()}`);
  lines.push('');

  for (const r of rounds) {
    for (const o of r.owner) {
      const body = String(o.body || '').trim();
      if (!body) continue;
      const when = fmtClock(o.started_at || o.ended_at);
      lines.push(`### 提问${when ? ` · ${when}` : ''}`, '', body, '');
    }
    if (r.agent && String(r.agent.body || '').trim()) {
      const when = fmtClock(r.agent.ended_at || r.agent.started_at);
      const who = r.who || 'Covey';
      lines.push(`### ${who}${when ? ` · ${when}` : ''}`, '', String(r.agent.body).trim(), '');
    }
  }
  return lines.join('\n').trim() + '\n';
}

/** 构造发往特定专项负责人的转发正文与复用图片列表 */
export function buildForwardToLeadPayload(
  rounds: ShareRound[],
  note: string,
  sourceTitle: string,
  includeOwner = true,
): { text: string; reuseImages: string[] } {
  const parts: string[] = [];
  const cleanNote = note.trim();
  if (cleanNote) parts.push(cleanNote);

  const header = sourceTitle.trim() ? `【转发自网页对话：${sourceTitle.trim()}】` : '【转发自网页对话】';
  const bodyLines: string[] = [header];

  const usedRounds: ShareRound[] = rounds.map((r) => (includeOwner ? r : { ...r, owner: [] }));
  for (const r of usedRounds) {
    for (const o of r.owner) {
      const t = String(o.body || '').trim();
      if (t) bodyLines.push(`用户：${t}`);
    }
    if (r.agent && String(r.agent.body || '').trim()) {
      const who = r.who || 'Covey';
      bodyLines.push(`${who}：\n${String(r.agent.body).trim()}`);
    }
  }
  parts.push(bodyLines.join('\n\n'));
  const rawText = parts.join('\n\n');
  const maxChars = 19500;
  const text = rawText.length > maxChars ? `${rawText.slice(0, maxChars)}\n\n…（已截断，原对话共 ${rawText.length} 字）` : rawText;
  const reuseImages = collectRoundImageIds(usedRounds, 9);
  return { text, reuseImages };
}

/** 筛选可接收转发的专项（排除已取消与缺少 lead_topic_key 的项，按状态活跃度与更新时间排序） */
export function selectableLeadProjects(projects: SnapshotProject[], query = ''): SnapshotProject[] {
  const q = query.trim().toLowerCase();
  const rank = (status: string): number => {
    if (status === '等你' || status === '停住了') return 0;
    if (status === '在做') return 1;
    if (status === '收起' || status === '停住') return 2;
    return 3;
  };
  return projects
    .filter((p) => p.status !== '已取消' && !!p.lead_topic_key)
    .filter((p) => !q || p.title.toLowerCase().includes(q) || (p.goal || '').toLowerCase().includes(q))
    .sort((a, b) => rank(a.status) - rank(b.status) || (b.updated_at || 0) - (a.updated_at || 0));
}

export function defaultShareTitle(topicTitle: string | undefined, rounds: ShareRound[]): string {
  const clean = (topicTitle || '').trim();
  if (clean && clean !== '大厅' && clean !== '管家') return clean.slice(0, 60);
  for (const r of rounds) {
    const firstOwner = r.owner.find((o) => o.body.trim())?.body.trim();
    if (firstOwner) return firstOwner.split('\n')[0].slice(0, 50);
    const firstAgent = r.agent?.body?.trim();
    if (firstAgent) return firstAgent.replace(/^#+\s*/u, '').split('\n')[0].slice(0, 50);
  }
  return 'Covey 对话分享';
}
