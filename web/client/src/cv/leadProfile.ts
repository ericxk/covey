/** 负责人资料（数据约定 v66，docs/web.md）：名字、头像、职责、人设、常驻怎么显示，网页上新建专项和改资料的表单怎么校验、发什么。
 *  纯函数，单测在 scripts/lead-profile.test.mjs。负责人还是专项的负责人，资料只改它叫什么、长什么样、怎么做事（docs/glossary.md 负责人资料）。 */
import {
  LEAD_PROFILE_LIMITS,
  PROJECT_CREATE_LIMITS,
  type LeadProfile,
  type ProjectCreatePayload,
  type SnapshotProject,
} from '@shared/api.interface';

/** 内置的 20 个负责人头像（同 covey/core/avatars.py 的 POOL；单测核对两边一致） */
export const LEAD_AVATARS: readonly string[] = [
  'G-1', 'G-2', 'G-3', 'G-6', 'G-7', 'G-9',
  'M-2', 'M-3', 'M-5', 'M-9', 'M-11', 'M-12',
  'sea-crab', 'sea-jellyfish', 'sea-octopus', 'sea-puffer', 'sea-sponge', 'sea-starfish', 'sea-turtle', 'sea-whale',
];

/** 负责人在侧栏、工作标签、讨论组里的名字：起了名字用名字，没起用专项名 */
export const leadLabel = (p: Pick<SnapshotProject, 'title' | 'lead_profile'>): string => p.lead_profile?.name.trim() || p.title;

/** 负责人自己起了名字 */
export const hasOwnName = (p: Pick<SnapshotProject, 'lead_profile'>): boolean => !!p.lead_profile?.name.trim();

/** 常驻专项：负责人资料里打开了常驻 */
export const isStanding = (p: Pick<SnapshotProject, 'lead_profile'>): boolean => !!p.lead_profile?.standing;

/** 表单里的几项（文字原样，发之前再理） */
export interface ProfileForm {
  name: string;
  avatar: string;
  scope: string;
  persona: string;
  standing: boolean;
}

/** 新建专项的表单：专项名、目标，再加负责人资料 */
export interface CreateForm extends ProfileForm {
  project: string;
  goal: string;
}

export const EMPTY_PROFILE: ProfileForm = { name: '', avatar: '', scope: '', persona: '', standing: false };

/** 改资料的表单从专项现在的资料起：没有资料（旧 Covey）就是空的，头像是专项现在的头像 */
export function formOf(p: Pick<SnapshotProject, 'avatar' | 'lead_profile'>): ProfileForm {
  const lp: LeadProfile | undefined = p.lead_profile;
  return {
    name: lp?.name ?? '',
    avatar: lp?.avatar || p.avatar || '',
    scope: lp?.scope ?? '',
    persona: lp?.persona ?? '',
    standing: !!lp?.standing,
  };
}

const chars = (s: string): number => Array.from(s).length;
/** 名字、职责这类一行字：空白并成一个空格（同服务端 workbench.discussions.ts 的 oneLine） */
const oneLine = (s: string): string => s.split(/\s+/u).filter(Boolean).join(' ');

/** 每一项的问题（没有问题的项不在里面）：页面在那一项下面写出来，有问题时保存钮点不了 */
export type FormErrors = Partial<Record<keyof CreateForm, string>>;

export function profileErrors(f: ProfileForm): FormErrors {
  const out: FormErrors = {};
  if (/[「」\n\r\t]/u.test(f.name.trim())) out.name = '名字里不能有「」或换行';
  else if (chars(oneLine(f.name)) > LEAD_PROFILE_LIMITS.name) out.name = `名字最多 ${LEAD_PROFILE_LIMITS.name} 个字`;
  if (chars(oneLine(f.scope)) > LEAD_PROFILE_LIMITS.scope) out.scope = `职责最多 ${LEAD_PROFILE_LIMITS.scope} 个字`;
  if (chars(f.persona.trim()) > LEAD_PROFILE_LIMITS.persona) out.persona = `人设与工作原则最多 ${LEAD_PROFILE_LIMITS.persona} 个字`;
  return out;
}

export function createErrors(f: CreateForm): FormErrors {
  const out: FormErrors = profileErrors(f);
  const name: string = oneLine(f.project);
  if (!name) out.project = '专项名要填';
  else if (chars(name) > PROJECT_CREATE_LIMITS.name) out.project = `专项名最多 ${PROJECT_CREATE_LIMITS.name} 个字`;
  if (chars(f.goal.trim()) > PROJECT_CREATE_LIMITS.goal) out.goal = `目标最多 ${PROJECT_CREATE_LIMITS.goal} 个字`;
  return out;
}

const tidy = (f: ProfileForm): ProfileForm => ({
  name: oneLine(f.name),
  avatar: f.avatar.trim(),
  scope: oneLine(f.scope),
  persona: f.persona.trim(),
  standing: f.standing,
});

/** project_create 的 payload：资料只带填了的几项（常驻只在打开时带） */
export function createPayload(f: CreateForm): ProjectCreatePayload {
  const t: ProfileForm = tidy(f);
  const profile: Partial<LeadProfile> = {
    ...(t.name ? { name: t.name } : {}),
    ...(t.avatar ? { avatar: t.avatar } : {}),
    ...(t.scope ? { scope: t.scope } : {}),
    ...(t.persona ? { persona: t.persona } : {}),
    ...(t.standing ? { standing: true } : {}),
  };
  const goal: string = f.goal.trim();
  return { name: oneLine(f.project), ...(goal ? { goal } : {}), ...(Object.keys(profile).length ? { profile } : {}) };
}

/** lead_profile_set 的 profile：只带和改之前不一样的几项（文字清空＝恢复默认，发空串）；什么都没改是 null */
export function profileChanges(before: ProfileForm, after: ProfileForm): Partial<LeadProfile> | null {
  const a: ProfileForm = tidy(before);
  const b: ProfileForm = tidy(after);
  const out: Partial<LeadProfile> = {};
  for (const k of ['name', 'avatar', 'scope', 'persona'] as const) {
    if (a[k] !== b[k]) out[k] = b[k];
  }
  if (a.standing !== b.standing) out.standing = b.standing;
  return Object.keys(out).length ? out : null;
}
