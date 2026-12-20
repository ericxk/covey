/**
 * Covey v2 路由元信息与纯路径匹配/构造表：
 * 集中声明全部前端路由、布局归属与路径参数解析，无 React/DOM 依赖，便于单测直接核验。
 */

export type RouteStage = 'shell' | 'views' | 'rollout';

export type V2RouteId =
  | 'cockpit'
  | 'butler'
  | 'topics'
  | 'topic_by_number'
  | 'topic'
  | 'project'
  | 'browser'
  | 'settings'
  | 'settings_section'
  | 'login'
  | 'pair';

export interface V2RouteDef {
  id: V2RouteId;
  path: string;
  title: string;
  stage: RouteStage;
  layout: 'shell' | 'auth';
  requiresAuth: boolean;
  tabKind?: 'cockpit' | 'butler' | 'topic' | 'project' | 'browser' | 'settings' | 'other';
}

export const V2_ROUTE_DEFS: readonly V2RouteDef[] = Object.freeze([
  {
    id: 'cockpit',
    path: '/',
    title: '驾驶舱',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'cockpit',
  },
  {
    id: 'butler',
    path: '/butler',
    title: '管家',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'butler',
  },
  {
    id: 'topics',
    path: '/topics',
    title: '全部话题',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'other',
  },
  {
    id: 'topic_by_number',
    path: '/topics/num/:num',
    title: '按号直达话题',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'topic',
  },
  {
    id: 'topic',
    path: '/topics/:id',
    title: '话题',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'topic',
  },
  {
    id: 'project',
    path: '/projects/:id',
    title: '专项',
    stage: 'views',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'project',
  },
  {
    id: 'browser',
    path: '/browser',
    title: '网页签',
    stage: 'rollout',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'browser',
  },
  {
    id: 'settings',
    path: '/settings',
    title: '设置',
    stage: 'rollout',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'settings',
  },
  {
    id: 'settings_section',
    path: '/settings/:section',
    title: '设置',
    stage: 'rollout',
    layout: 'shell',
    requiresAuth: true,
    tabKind: 'settings',
  },
  {
    id: 'login',
    path: '/login',
    title: '登录',
    stage: 'shell',
    layout: 'auth',
    requiresAuth: false,
  },
  {
    id: 'pair',
    path: '/pair',
    title: '设备配对',
    stage: 'shell',
    layout: 'auth',
    requiresAuth: false,
  },
]);

export function buildTopicPath(topicId: string): string {
  return `/topics/${encodeURIComponent(topicId)}`;
}

export function buildTopicNumberPath(num: number): string {
  if (!Number.isFinite(num)) return '/topics';
  return `/topics/num/${Math.max(1, Math.trunc(num))}`;
}

export function buildProjectPath(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`;
}

export function buildSettingsPath(section?: string): string {
  return section ? `/settings/${encodeURIComponent(section)}` : '/settings';
}

const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/u;

/** 严格单斜杠同源回跳路径白名单：阻止协议相对路径、反斜杠、外域与登录死循环。 */
export function sanitizeReturnTo(raw: string | null | undefined): string {
  if (typeof raw !== 'string') return '/';
  const trimmed = raw.trim();
  if (
    !trimmed ||
    !trimmed.startsWith('/') ||
    trimmed.startsWith('//') ||
    trimmed.startsWith('/\\') ||
    trimmed.includes('\\') ||
    CONTROL_CHAR_RE.test(trimmed)
  ) {
    return '/';
  }
  try {
    const parsed = new URL(trimmed, 'http://covey.local');
    if (
      parsed.origin !== 'http://covey.local' ||
      !parsed.pathname.startsWith('/') ||
      parsed.pathname.startsWith('//')
    ) {
      return '/';
    }
    let decodedPathname: string;
    try {
      decodedPathname = decodeURIComponent(parsed.pathname);
    } catch {
      return '/';
    }
    if (
      decodedPathname.includes('\\') ||
      decodedPathname.startsWith('//') ||
      CONTROL_CHAR_RE.test(decodedPathname)
    ) {
      return '/';
    }
    const norm = decodedPathname.replace(/\/{2,}/gu, '/').toLowerCase();
    if (norm === '/login' || norm.startsWith('/login/') || norm === '/pair' || norm.startsWith('/pair/')) {
      return '/';
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return '/';
  }
}

export interface V2RouteMatch {
  def: V2RouteDef;
  params: Record<string, string>;
}

function normalizePathname(raw: string): string {
  const pathOnly = raw.split(/[?#]/u)[0] ?? '/';
  const prefixed = pathOnly.startsWith('/') ? pathOnly : `/${pathOnly}`;
  const collapsed = prefixed.replace(/\/{2,}/gu, '/');
  if (!collapsed || collapsed === '/') return '/';
  return collapsed.replace(/\/+$/u, '');
}

/** 精确匹配 pathname 对应的 v2 路由定义与路径参数（保留 /topics/num/:num 优先于 /topics/:id）。 */
export function matchV2Route(rawPathname: string): V2RouteMatch | null {
  const pathname = normalizePathname(rawPathname);
  const segs = pathname === '/' ? [] : pathname.slice(1).split('/');

  for (const def of V2_ROUTE_DEFS) {
    const patternSegs = def.path === '/' ? [] : def.path.slice(1).split('/');
    if (patternSegs.length !== segs.length) continue;

    const params: Record<string, string> = {};
    let matched = true;
    for (let i = 0; i < patternSegs.length; i += 1) {
      const p = patternSegs[i];
      const s = segs[i];
      if (p.startsWith(':')) {
        if (!s) {
          matched = false;
          break;
        }
        try {
          params[p.slice(1)] = decodeURIComponent(s);
        } catch {
          params[p.slice(1)] = s;
        }
      } else if (p !== s) {
        matched = false;
        break;
      }
    }
    if (matched) return { def, params };
  }
  return null;
}

/** 解析 /topics/num/:num 参数为正整数 T 号；无效时返回 null。 */
export function parseTopicNumberParam(raw: string | undefined): number | null {
  if (!raw) return null;
  const cleaned = raw.trim().replace(/^T/iu, '');
  if (!/^\d+$/u.test(cleaned)) return null;
  const parsed = Number(cleaned);
  return Number.isSafeInteger(parsed) && parsed >= 1 ? parsed : null;
}
