/** 负责人资料的弹层（数据约定 v66）：新建专项时连同负责人资料一起填（project_create），专项页随时改资料（lead_profile_set）。
 *  负责人还是这个专项的负责人（docs/glossary.md 负责人资料）；资料只改它叫什么、长什么样、怎么做事、是不是常驻。
 *  服务端的形状检查不过（400）时原样写出它的中文说明，Covey 没办成时写它的原因。 */
import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Shuffle, UserRoundPen } from 'lucide-react';
import { LEAD_PROFILE_LIMITS, PROJECT_CREATE_LIMITS, type SnapshotProject, type SnapshotResponse } from '@shared/api.interface';
import { newOpId, SNAPSHOT_KEY, useWebOps } from '@client/src/hooks/use-workbench';
import { RoleAvatar } from './RoleAvatar';
import { Dialog, Field, charCount } from './Dialog';
import {
  EMPTY_PROFILE, LEAD_AVATARS, createErrors, createPayload, formOf, profileChanges, profileErrors,
  type CreateForm, type FormErrors, type ProfileForm,
} from './leadProfile';
import { leadName } from './room';
import { opWords } from './opWords';
import { useOutboxOp, type OpResult } from './sendOp';
import { canDo } from './webOps';

/** 头像：第一格“自动”（按专项挑一个，同没改资料的专项），后面是内置的 20 个 */
const AvatarPick: React.FC<{ value: string; onChange: (v: string) => void; current?: string }> = ({ value, onChange, current }) => (
  <div className="lp-avs" role="radiogroup" aria-label="头像">
    <button type="button" role="radio" aria-checked={!value} className={`lp-av auto${!value ? ' on' : ''}`} title="自动：按专项挑一个" onClick={() => onChange('')}>
      <Shuffle aria-hidden="true" />
    </button>
    {LEAD_AVATARS.map((a: string) => (
      <button
        type="button"
        role="radio"
        key={a}
        aria-checked={value === a}
        aria-label={`头像 ${a}`}
        className={`lp-av${value === a ? ' on' : ''}${current === a && value !== a ? ' was' : ''}`}
        onClick={() => onChange(a)}
        data-avatar={a}
      >
        <RoleAvatar name={a} size={32} />
      </button>
    ))}
  </div>
);

/** 资料的几项（新建和改资料共用） */
const ProfileFields: React.FC<{
  f: ProfileForm;
  set: (patch: Partial<ProfileForm>) => void;
  errors: FormErrors;
  namePlaceholder: string;
  current?: string;
  keyNote?: boolean;
}> = ({ f, set, errors, namePlaceholder, current, keyNote }) => (
  <>
    <div className="lp-row">
      <Field label="负责人名字" htmlFor="lp-name" optional count={{ n: charCount(f.name), max: LEAD_PROFILE_LIMITS.name }} error={errors.name} hint="侧栏、大厅、讨论组里都叫这个名字">
        <input id="lp-name" className="dg-in" value={f.name} maxLength={40} placeholder={namePlaceholder} onChange={(e) => set({ name: e.target.value })} />
      </Field>
    </div>
    <Field label="头像" hint={keyNote ? '现在用的是飞书上传的图，网页画不出来；选一个内置头像就换掉' : undefined}>
      <AvatarPick value={f.avatar} onChange={(v: string) => set({ avatar: v })} current={current} />
    </Field>
    <Field label="职责" htmlFor="lp-scope" optional count={{ n: charCount(f.scope), max: LEAD_PROFILE_LIMITS.scope }} error={errors.scope}
      hint="一两句话写它管什么。讨论组里没 @ 人时，按这句判断该不该由它接">
      <textarea id="lp-scope" className="dg-in" rows={2} value={f.scope} placeholder="例如：负责网页工作台的前端，界面、交互和截图验收" onChange={(e) => set({ scope: e.target.value })} />
    </Field>
    <Field label="人设与工作原则" htmlFor="lp-persona" optional count={{ n: charCount(f.persona), max: LEAD_PROFILE_LIMITS.persona }} error={errors.persona}
      hint="它说话和做事的方式，每轮都带给它">
      <textarea id="lp-persona" className="dg-in" rows={4} value={f.persona} placeholder="例如：先给结论再说依据；改动前先查现状；拿不准就问" onChange={(e) => set({ persona: e.target.value })} />
    </Field>
    <label className="lp-standing">
      <span className="lp-st-t">
        <b>常驻</b>
        <span>没有固定终点：没事做时也开着，不因空闲收起，整理专项不合并它</span>
      </span>
      <button type="button" role="switch" aria-checked={f.standing} className={`lp-sw${f.standing ? ' on' : ''}`} onClick={() => set({ standing: !f.standing })} aria-label="常驻">
        <i />
      </button>
    </label>
  </>
);

/** 回执那一行：没发出去（400）写服务端原话，没办成写原因 */
const said = (r: OpResult): string => (r.phase === 'unsent' ? r.message : opWords(r.phase, r.message));

/** 新建专项：专项名、目标，加负责人资料。建好了跳到新专项（回执里没有专项 id：按名字在新快照里找） */
export const NewLeadDialog: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const qc = useQueryClient();
  const nav = useNavigate();
  const op = useOutboxOp();
  const [f, setF] = useState<CreateForm>({ ...EMPTY_PROFILE, project: '', goal: '' });
  const [tried, setTried] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');
  const errors: FormErrors = createErrors(f);
  const bad: boolean = Object.keys(errors).length > 0;
  const set = (patch: Partial<CreateForm>): void => {
    setErr('');
    setF((cur: CreateForm) => ({ ...cur, ...patch }));
  };
  const submit = async (): Promise<void> => {
    setTried(true);
    if (bad || op.busy) return;
    const before = new Set<string>((qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)?.projects ?? []).map((p: SnapshotProject) => p.key));
    const payload = createPayload(f);
    const r: OpResult = await op.run({ op_id: newOpId(), kind: 'project_create', payload: { ...payload } }, true);
    if (r.phase !== 'done') {
      setErr(said(r));
      return;
    }
    toast.success(said(r));
    onClose();
    if (r.settled) await r.settled;
    const got: SnapshotProject | undefined = (qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)?.projects ?? [])
      .filter((p: SnapshotProject) => !before.has(p.key)).find((p: SnapshotProject) => p.title === payload.name);
    if (got) nav(`/projects/${encodeURIComponent(got.key)}`);
  };
  const shown: FormErrors = tried ? errors : { ...(errors.name ? { name: errors.name } : {}) };
  return (
    <Dialog
      title="新建负责人"
      sub="建一个专项，由这位负责人负责：它在私聊里有专项卡，可以开话题、派活"
      onClose={onClose}
      busy={op.busy}
      testid="new-lead-dialog"
      foot={(
        <>
          <span className={`dg-say${err ? ' bad' : ''}`} role={err ? 'alert' : 'status'}>{err || (op.busy ? op.line : '')}</span>
          <button type="button" className="btn sm txt" onClick={onClose} disabled={op.busy}>取消</button>
          <button type="button" className="btn sm pri" onClick={() => void submit()} disabled={op.busy || (tried && bad)} data-testid="new-lead-submit">新建</button>
        </>
      )}
    >
      <Field label="专项名" htmlFor="lp-project" count={{ n: charCount(f.project), max: PROJECT_CREATE_LIMITS.name }} error={shown.project}>
        <input id="lp-project" className="dg-in" value={f.project} maxLength={80} placeholder="例如：网页工作台" onChange={(e) => set({ project: e.target.value })} />
      </Field>
      <Field label="目标" htmlFor="lp-goal" optional count={{ n: charCount(f.goal), max: PROJECT_CREATE_LIMITS.goal }} error={shown.goal} hint="做成什么样算完；常驻专项可以不写">
        <textarea id="lp-goal" className="dg-in" rows={2} value={f.goal} onChange={(e) => set({ goal: e.target.value })} />
      </Field>
      <ProfileFields f={f} set={set} errors={shown} namePlaceholder={f.project.trim() ? `不填就叫“${leadName(f.project.trim())}”` : '不填就叫“专项名 负责人”'} />
    </Dialog>
  );
};

/** 改负责人资料：只发改了的几项（清空的文字＝恢复默认） */
export const LeadProfileDialog: React.FC<{ p: SnapshotProject; onClose: () => void }> = ({ p, onClose }) => {
  const op = useOutboxOp();
  const start: ProfileForm = useMemo(() => formOf(p), [p]);
  const [f, setF] = useState<ProfileForm>(start);
  const [err, setErr] = useState<string>('');
  const errors: FormErrors = profileErrors(f);
  const changes = profileChanges(start, f);
  const set = (patch: Partial<ProfileForm>): void => {
    setErr('');
    setF((cur: ProfileForm) => ({ ...cur, ...patch }));
  };
  const submit = async (): Promise<void> => {
    if (!changes || Object.keys(errors).length || op.busy) return;
    const r: OpResult = await op.run({ op_id: newOpId(), kind: 'lead_profile_set', project_key: p.key, payload: { profile: changes } }, true);
    if (r.phase !== 'done') {
      setErr(said(r));
      return;
    }
    toast.success(said(r));
    onClose();
  };
  const imageKey: boolean = !!p.lead_profile?.avatar.startsWith('img_');
  return (
    <Dialog
      title="负责人资料"
      sub={<>专项「{p.title}」的负责人：名字、头像、职责、人设和常驻随时能改，下一轮起生效</>}
      onClose={onClose}
      busy={op.busy}
      testid="lead-profile-dialog"
      foot={(
        <>
          <span className={`dg-say${err ? ' bad' : ''}`} role={err ? 'alert' : 'status'}>{err || (op.busy ? op.line : changes ? '' : '还没改什么')}</span>
          <button type="button" className="btn sm txt" onClick={onClose} disabled={op.busy}>取消</button>
          <button type="button" className="btn sm pri" onClick={() => void submit()} disabled={op.busy || !changes || Object.keys(errors).length > 0} data-testid="lead-profile-save">保存</button>
        </>
      )}
    >
      <ProfileFields f={f} set={set} errors={errors} namePlaceholder={`不填就叫“${leadName(p.title)}”`} current={p.avatar} keyNote={imageKey} />
    </Dialog>
  );
};

/** 专项页、负责人对话页的「资料」：Covey 认 lead_profile_set 才画 */
export const LeadProfileButton: React.FC<{ p: SnapshotProject; compact?: boolean }> = ({ p, compact }) => {
  const ops = useWebOps();
  const [open, setOpen] = useState<boolean>(false);
  if (!canDo(ops, 'lead_profile_set')) return null;
  return (
    <>
      <button type="button" className="btn sm lp-btn" onClick={() => setOpen(true)} title="改负责人的名字、头像、职责、人设和常驻" data-testid="lead-profile-open">
        <UserRoundPen aria-hidden="true" />
        {compact ? null : <span>资料</span>}
      </button>
      {open ? <LeadProfileDialog p={p} onClose={() => setOpen(false)} /> : null}
    </>
  );
};
