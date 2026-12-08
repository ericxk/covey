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
      if (u) {
        // 脱敏前保留完整附图说明（仅做上限保护），避免截断点劈开敏感令牌导致漏脱敏
        const cleanNote = String(im.note || '').replace(/\s+/gu, ' ').trim();
        const alt = cleanNote.length > 1000 ? `${cleanNote.slice(0, 999)}…` : cleanNote;
        imgs.push({ dataUrl: u, ...(alt ? { alt } : {}) });
      }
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

/** 只格式化轮次正文 Markdown（不依赖标题/副标题，供分享弹窗缓存，打字改标题时不整份重算） */
export function roundsToBodyMarkdown(rounds: ShareRound[]): string {
  const lines: string[] = [];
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
  return lines.join('\n').trim();
}

/** 构造分享 Markdown 头部（标题与可选副标题） */
export function shareMarkdownHeader(title: string, subtitle: string): string {
  const headTitle = (title || 'Covey 对话分享').trim();
  const lines: string[] = [`# ${headTitle}`];
  if (subtitle.trim()) lines.push('', `> ${subtitle.trim()}`);
  return lines.join('\n');
}

/** 将标题头与已缓存的轮次正文拼成最终 Markdown（与 roundsToMarkdown 逐字节一致） */
export function composeShareMarkdown(title: string, subtitle: string, roundsBody: string): string {
  const head: string = shareMarkdownHeader(title, subtitle);
  return roundsBody ? `${head}\n\n${roundsBody}\n` : `${head}\n`;
}

/** 把勾选轮次转成排版清晰的 Markdown（供导出飞书云文档或剪贴板复制） */
export function roundsToMarkdown(title: string, subtitle: string, rounds: ShareRound[]): string {
  return composeShareMarkdown(title, subtitle, roundsToBodyMarkdown(rounds));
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

/** 服务端与飞书导入接口的硬上限：提交前先在前端校验，避免超限白发请求 */
export const MAX_SHARE_TURNS = 50;
export const MAX_SHARE_PAYLOAD_BYTES = 2_000_000;
export const MAX_FEISHU_DOC_BYTES = 200_000;

const UTF8_ENCODER = new TextEncoder();

export function utf8ByteLength(text: string): number {
  return UTF8_ENCODER.encode(text).byteLength;
}

/** 基于已缓存的正文字节数 O(1) 校验飞书云文档体积（逐字节等价于 validateFeishuDoc，打字不重编整篇正文） */
export function validateFeishuDocPrepared(
  title: string,
  subtitle: string,
  roundsBodyBytes: number,
  hasBody: boolean,
): { ok: true; bytes: number; error: '' } | { ok: false; bytes: number; error: string } {
  const headBytes: number = utf8ByteLength(shareMarkdownHeader(title, subtitle));
  const bytes: number = hasBody ? headBytes + 2 + roundsBodyBytes + 1 : headBytes + 1;
  if (bytes > MAX_FEISHU_DOC_BYTES) {
    return {
      ok: false,
      bytes,
      error: `选中内容约 ${Math.ceil(bytes / 1024)} KB，超过飞书文档单次 200 KB 上限，请减少勾选轮次或先复制 Markdown`,
    };
  }
  return { ok: true, bytes, error: '' };
}

/** 导出飞书云文档前的体积校验（与服务端 200 KB UTF-8 上限对齐） */
export function validateFeishuDoc(markdown: string): { ok: true; bytes: number; error: '' } | { ok: false; bytes: number; error: string } {
  const bytes = utf8ByteLength(markdown);
  if (bytes > MAX_FEISHU_DOC_BYTES) {
    return {
      ok: false,
      bytes,
      error: `选中内容约 ${Math.ceil(bytes / 1024)} KB，超过飞书文档单次 200 KB 上限，请减少勾选轮次或先复制 Markdown`,
    };
  }
  return { ok: true, bytes, error: '' };
}

/** 基于已缓存的 turns 条数与 JSON 字节数 O(1) 校验网页分享体积（逐字节等价于 validateWebShare，打字不重序列化 turns） */
export function validateWebSharePrepared(input: {
  title: string;
  subtitle?: string;
  turnsCount: number;
  turnsJsonBytes: number;
  theme: 'light' | 'dark';
  expiresAt?: number | null;
}): { ok: true; turnsCount: number; bytes: number; error: '' } | { ok: false; turnsCount: number; bytes: number; error: string } {
  const { turnsCount } = input;
  if (!turnsCount) {
    return { ok: false, turnsCount: 0, bytes: 0, error: '勾选的对话没有可分享的正文或图片' };
  }
  if (turnsCount > MAX_SHARE_TURNS) {
    return {
      ok: false,
      turnsCount,
      bytes: 0,
      error: `已选 ${turnsCount} 条记录，超过在线分享最多 ${MAX_SHARE_TURNS} 条的上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  const shellBytes: number = utf8ByteLength(
    JSON.stringify({
      title: input.title,
      ...(input.subtitle !== undefined ? { subtitle: input.subtitle } : {}),
      turns: [],
      theme: input.theme,
      ...(input.expiresAt !== undefined ? { expiresAt: input.expiresAt } : {}),
    }),
  );
  const bytes: number = shellBytes - 2 + input.turnsJsonBytes;
  if (bytes > MAX_SHARE_PAYLOAD_BYTES) {
    return {
      ok: false,
      turnsCount,
      bytes,
      error: `分享内容（含内嵌图片）约 ${(bytes / 1024 / 1024).toFixed(2)} MB，超过在线分享 2 MB 上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  return { ok: true, turnsCount, bytes, error: '' };
}

/** 生成在线网页分享前的条数与体积校验（与服务端 50 条记录、2 MB JSON 上限对齐） */
export function validateWebShare(input: {
  title: string;
  subtitle?: string;
  turns: ShareTurn[];
  theme: 'light' | 'dark';
  expiresAt?: number | null;
}): { ok: true; turnsCount: number; bytes: number; error: '' } | { ok: false; turnsCount: number; bytes: number; error: string } {
  const turnsCount = input.turns.length;
  if (!turnsCount) {
    return { ok: false, turnsCount: 0, bytes: 0, error: '勾选的对话没有可分享的正文或图片' };
  }
  if (turnsCount > MAX_SHARE_TURNS) {
    return {
      ok: false,
      turnsCount,
      bytes: 0,
      error: `已选 ${turnsCount} 条记录，超过在线分享最多 ${MAX_SHARE_TURNS} 条的上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  const bytes = utf8ByteLength(JSON.stringify(input));
  if (bytes > MAX_SHARE_PAYLOAD_BYTES) {
    return {
      ok: false,
      turnsCount,
      bytes,
      error: `分享内容（含内嵌图片）约 ${(bytes / 1024 / 1024).toFixed(2)} MB，超过在线分享 2 MB 上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  return { ok: true, turnsCount, bytes, error: '' };
}

/** 已选轮次的稳定内容指纹：快照轮询重建数组引用或选中运行中轮次流式变化时，不反复触发长图重绘 */
export function roundSelectionSignature(rounds: ShareRound[]): string {
  return rounds
    .map((r) => {
      const oSig = r.owner
        .map((o) => `${o.key}:${o.body.length}:${o.body.slice(0, 24)}:${o.body.slice(-24)}:${(o.images ?? []).map((im) => im.id).join(',')}`)
        .join(';');
      const a = r.agent;
      const aSig = !a
        ? ''
        : a.status === 'running'
          ? `${a.key}:running`
          : `${a.key}:${a.status}:${a.body.length}:${a.body.slice(0, 24)}:${a.body.slice(-24)}:${(a.images ?? []).map((im) => im.id).join(',')}`;
      return `${r.key}|${r.who}|${oSig}|${aSig}`;
    })
    .join('\n');
}
