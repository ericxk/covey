/**
 * 统一文档工作选项卡（WorkTabKind = 'doc'）的路由编解码、有效性校验与展示元信息：
 * - 飞书笔记升格态：/docs/note/:scope/:targetKey（scope = 'topic' | 'project'）
 * - 产物页内预览态：/docs/artifact/:topicKey/:jobId/:artifactKey
 * 零 React / DOM 依赖，供 workTabs、splitLayout、WorkTabBar、SplitChrome、SwitcherSheet、DocTabPage 与单测共用。
 */
import type { NoteScope, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';

export type DocRouteTarget =
  | { docKind: 'note'; scope: NoteScope; targetKey: string; key: string }
  | { docKind: 'artifact'; topicKey: string; jobId: string; artifactKey: string; key: string };

function safeSegment(raw: string): string | null {
  if (!raw) return null;
  try {
    const decoded: string = decodeURIComponent(raw);
    if (!decoded || decoded.includes('/')) return null;
    return decoded;
  } catch {
    return null;
  }
}

export function noteDocKey(scope: NoteScope, targetKey: string): string {
  return `note/${scope}/${targetKey}`;
}

export function artifactDocKey(topicKey: string, jobId: string, artifactKey: string): string {
  return `artifact/${topicKey}/${jobId}/${artifactKey}`;
}

export function noteDocPath(scope: NoteScope, targetKey: string): string {
  return `/docs/note/${scope}/${encodeURIComponent(targetKey)}`;
}

export function artifactDocPath(topicKey: string, jobId: string, artifactKey: string): string {
  return `/docs/artifact/${encodeURIComponent(topicKey)}/${encodeURIComponent(jobId)}/${encodeURIComponent(artifactKey)}`;
}

/** 把 /docs/note/... 或 /docs/artifact/... 路径解析为规范文档目标 */
export function parseDocRoute(pathname: string): DocRouteTarget | null {
  const clean: string = pathname.split(/[?#]/u)[0] || '';
  const nm: RegExpMatchArray | null = /^\/docs\/note\/(topic|project)\/([^/]+)$/u.exec(clean);
  if (nm) {
    const scope = nm[1] as NoteScope;
    const targetKey: string | null = safeSegment(nm[2]);
    if (!targetKey) return null;
    return { docKind: 'note', scope, targetKey, key: noteDocKey(scope, targetKey) };
  }
  const am: RegExpMatchArray | null = /^\/docs\/artifact\/([^/]+)\/([^/]+)\/([^/]+)$/u.exec(clean);
  if (am) {
    const topicKey: string | null = safeSegment(am[1]);
    const jobId: string | null = safeSegment(am[2]);
    const artifactKey: string | null = safeSegment(am[3]);
    if (!topicKey || !jobId || !artifactKey) return null;
    return { docKind: 'artifact', topicKey, jobId, artifactKey, key: artifactDocKey(topicKey, jobId, artifactKey) };
  }
  return null;
}

/** 从 WorkTab.key / PaneTarget.key 反解文档目标（格式 note/<scope>/<targetKey> 或 artifact/<topicKey>/<jobId>/<artifactKey>） */
export function parseDocKey(key: string): DocRouteTarget | null {
  if (!key || typeof key !== 'string') return null;
  const parts: string[] = key.split('/');
  if (parts.length === 3 && parts[0] === 'note' && (parts[1] === 'topic' || parts[1] === 'project') && parts[2]) {
    const scope = parts[1] as NoteScope;
    return { docKind: 'note', scope, targetKey: parts[2], key };
  }
  if (parts.length === 4 && parts[0] === 'artifact' && parts[1] && parts[2] && parts[3]) {
    return { docKind: 'artifact', topicKey: parts[1], jobId: parts[2], artifactKey: parts[3], key };
  }
  return null;
}

/** 根据文档 key 或解析后的目标拼出路由 pathname */
export function docRoutePath(target: DocRouteTarget | string): string {
  const parsed: DocRouteTarget | null = typeof target === 'string' ? parseDocKey(target) : target;
  if (!parsed) return `/docs/${typeof target === 'string' ? target : ''}`;
  if (parsed.docKind === 'note') return noteDocPath(parsed.scope, parsed.targetKey);
  return artifactDocPath(parsed.topicKey, parsed.jobId, parsed.artifactKey);
}

/** 校验文档签在最新快照下是否仍然有效（所属话题或专项不存在时连带清理） */
export function isDocKeyValid(
  key: string,
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
): boolean {
  const parsed: DocRouteTarget | null = parseDocKey(key);
  if (!parsed) return false;
  if (parsed.docKind === 'note') {
    if (parsed.scope === 'project') return projectKeys.has(parsed.targetKey);
    return topicKeys.has(parsed.targetKey) || Boolean(keepTopicKeys?.has(parsed.targetKey));
  }
  return topicKeys.has(parsed.topicKey) || Boolean(keepTopicKeys?.has(parsed.topicKey));
}

export interface DocDisplayMeta {
  docKind: 'note' | 'artifact';
  title: string;
  shortTitle: string;
  code: string;
  docUrl?: string;
}

/** 为顶签栏、分屏窗格头与手机切换抽屉计算文档签展示标题与类型 */
export function resolveDocDisplayMeta(
  key: string,
  snap: SnapshotResponse | undefined,
  opts?: {
    docTitleOverride?: string;
    docUrlOverride?: string;
  },
): DocDisplayMeta {
  const parsed: DocRouteTarget | null = parseDocKey(key);
  if (!parsed) {
    return { docKind: 'note', title: key || '文档', shortTitle: key || '文档', code: '' };
  }
  if (parsed.docKind === 'note') {
    if (parsed.scope === 'project') {
      const p: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === parsed.targetKey);
      const feishu = p?.note_meta?.feishu;
      const docTitle: string = (opts?.docTitleOverride || feishu?.doc_title || '').trim();
      const baseTitle: string = p ? `${p.title} · 总记` : '专项总记';
      const title: string = docTitle || baseTitle;
      return {
        docKind: 'note',
        title,
        shortTitle: title,
        code: '',
        docUrl: opts?.docUrlOverride || feishu?.doc_url,
      };
    }
    const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.targetKey);
    const feishu = t?.note_meta?.feishu;
    const docTitle: string = (opts?.docTitleOverride || feishu?.doc_title || '').trim();
    const code: string = t?.number ? `T${t.number}` : '';
    const fallbackTitle: string = t?.title ? `${t.title} · 笔记` : '精读笔记';
    const title: string = docTitle || fallbackTitle;
    return {
      docKind: 'note',
      title,
      shortTitle: title,
      code,
      docUrl: opts?.docUrlOverride || feishu?.doc_url,
    };
  }
  const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.topicKey);
  const code: string = t?.number ? `T${t.number}` : '';
  const shortKey: string = parsed.artifactKey.slice(0, 8);
  const title: string = opts?.docTitleOverride?.trim() || `产物 ${shortKey}`;
  return {
    docKind: 'artifact',
    title,
    shortTitle: title,
    code,
    docUrl: opts?.docUrlOverride,
  };
}
