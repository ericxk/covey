/**
 * Covey v2 REST/Store 业务实体与认证/推送 DTO 定义（对齐 Covey 2.0 附录 A 冻结契约）。
 */

import type { ToneKey } from './look';

export type CustodyMode = 'owner' | 'lead';

export type TurnLiveStage =
  | 'queued'
  | 'starting'
  | 'waiting_model'
  | 'streaming'
  | 'tool_running'
  | 'waiting_user'
  | 'settling';

export interface TurnLiveState {
  stage: TurnLiveStage;
  stage_since: number;
  started_at: number;
  quiet_warn_seconds?: number;
  auto_stop_seconds?: number;
  label?: string;
}

export interface BridgeStatus {
  online: boolean;
  at: number | null;
  version?: string | null;
  copy_ok_at?: number | null;
  reconcile_ok_at?: number | null;
  reconcile_ms?: number | null;
  reconcile_degraded?: boolean;
}

export interface TopicLinks {
  feishu?: string | null;
  old_page?: string | null;
}

export interface ContextBreakdownItemDto {
  key: string;
  tokens: number;
  pct: number;
  residual?: boolean;
}

export interface ContextBreakdownDto {
  estimated?: boolean;
  total?: number;
  items?: readonly ContextBreakdownItemDto[];
}

export interface TurnUsageDto {
  input?: number;
  output?: number;
  cache_read?: number;
  total?: number;
}

export interface TurnContextDto {
  used?: number;
  limit?: number;
}

export interface TurnArtifactDto {
  name: string;
  key?: string;
  path?: string;
  link?: string | null;
  size?: number | null;
  error?: string | null;
  uploading?: boolean;
}

export interface TurnDeliveryDto {
  commit?: string | null;
  deployed?: string | null;
  verified?: string | null;
}

export interface TopicAutonomyDto {
  mode?: string | null;
  updated_at?: number | null;
}

export interface TopicEffectiveAutonomyDto {
  level?: string | null;
  source?: string | null;
  from?: string | null;
  mode?: string | null;
  explicit?: boolean | null;
  why?: string | null;
  label?: string | null;
  words?: string | null;
}

export interface TopicSessionDto {
  mode?: string | null;
  threshold?: number | null;
  turns?: number | null;
  compactions?: number | null;
  tokens?: number | null;
  window?: number | null;
  breakdown?: ContextBreakdownDto | null;
}

export interface TopicRepoDto {
  name: string;
  mode?: string | null;
  branch?: string | null;
  worktree_tail?: string | null;
}

export interface TopicEntity {
  id: string;
  number: number | null;
  title: string;
  tone: ToneKey;
  project_id: string | null;
  custody: CustodyMode;
  pinned_at: number | null;
  unread: boolean;
  dismissed: boolean;
  retired?: boolean;
  updated_at: number;
  rev: number;
  summary?: string;
  failure_reason?: string;
  last_job_key?: string | null;
  links?: TopicLinks | null;
  autonomy?: string | TopicAutonomyDto | null;
  effective_autonomy?: TopicEffectiveAutonomyDto | null;
  session?: TopicSessionDto | null;
  repos?: readonly TopicRepoDto[] | null;
}

export interface TopicDeskEntity {
  id: string;
  topic_id: string;
  in_desk: boolean;
  custody: CustodyMode;
  unread: boolean;
  closed: boolean;
  updated_at: number;
  rev: number;
}

export interface ProjectEntity {
  id: string;
  title: string;
  mode: 'project' | 'group';
  status: 'active' | 'paused' | 'finished' | 'archived';
  tone: ToneKey;
  avatar?: string | null;
  lead_attention?: string | null;
  pending_count: number;
  running_count: number;
  updated_at: number;
  rev: number;
}

export interface CheckpointPlanStep {
  title: string;
  status: 'todo' | 'doing' | 'done';
}

export interface CheckpointEntity {
  id: string;
  job_key: string;
  topic_id: string;
  phase: string;
  next_step?: string | null;
  requires_user?: boolean;
  plan?: readonly CheckpointPlanStep[];
  artifacts?: readonly string[] | null;
  updated_at: number;
  rev: number;
}

export type PageOpState = 'accepted' | 'running' | 'done' | 'failed' | 'expired' | 'uncertain';

export interface PageOpEntity {
  id: string;
  op_id: string;
  n: number;
  kind: string;
  topic_id: string;
  payload: Record<string, unknown>;
  state: PageOpState;
  message?: string | null;
  created_at: number;
  updated_at: number;
  finished_at?: number | null;
  rev: number;
}

export interface TurnEntity {
  id: string;
  job_key: string;
  job_id?: number | string | null;
  topic_id: string;
  track: number;
  status: string;
  execution_status?: string;
  merged_into_job_id?: number | string | null;
  never_started?: boolean;
  retry_of?: number | string | null;
  op_id?: string | null;
  backend?: string | null;
  model?: string | null;
  effort?: string | null;
  context_tokens?: number | null;
  context_window?: number | null;
  context?: TurnContextDto | null;
  usage?: TurnUsageDto | null;
  context_breakdown?: ContextBreakdownDto | null;
  artifacts?: readonly TurnArtifactDto[] | null;
  delivery?: TurnDeliveryDto | null;
  live_state?: TurnLiveState | null;
  tool_step_count?: number;
  created_at?: number;
  started_at: number;
  finished_at?: number | null;
  updated_at?: number;
  user_text?: string;
  text?: string;
  status_message?: string | null;
  failure_reason?: string | null;
  checkpoint?: CheckpointEntity | null;
  rev: number;
}

export interface TurnStepEntity {
  job_key: string;
  step_seq: number;
  kind: 'tool' | 'thought' | 'stage' | 'note';
  status: 'running' | 'done' | 'failed';
  payload: Record<string, unknown>;
  ts?: number;
}

export type QuestionStatus =
  | 'open'
  | 'held'
  | 'submitting'
  | 'uncertain'
  | 'answered'
  | 'cancelled'
  | 'expired';

export interface QuestionOptionDto {
  id?: string;
  label: string;
  description?: string;
  recommended?: boolean;
  cost_if_not?: string;
}

export interface QuestionDecisionPackDto {
  background?: string;
  evidence?: string;
  cost?: string;
  plan_title?: string;
  plan_url?: string;
}

export interface QuestionSubItemDto {
  id?: string;
  header?: string;
  question: string;
  context?: string;
  multiple?: boolean;
  must_owner?: boolean;
  kind?: string;
  options?: readonly QuestionOptionDto[];
  decision_pack?: QuestionDecisionPackDto;
}

export interface QuestionAutoControl {
  state: string;
  state_label?: string;
  can_stop?: boolean;
  can_override?: boolean;
  stopped_at?: number;
  overridden_at?: number;
  override_token?: string;
}

export interface QuestionEntity {
  id: string;
  token: string;
  topic_id: string;
  project_id: string | null;
  origin?: string;
  triage_state?: string;
  job_key?: string | null;
  job_id?: number | string | null;
  title: string;
  summary?: string;
  status: QuestionStatus;
  source_topics?: readonly number[];
  questions?: readonly QuestionSubItemDto[];
  delegatable?: boolean;
  aside_offered?: boolean;
  restorable?: boolean;
  auto_advance_at?: number | null;
  auto_advance_mode?: string | null;
  auto_advance_level?: string | null;
  auto_advance_label?: string | null;
  auto_advance_hint?: string | null;
  auto_advance_holdable?: boolean;
  auto_control?: QuestionAutoControl | null;
  answer_text?: string | null;
  answered_at?: number | null;
  closed_by?: string | null;
  continuation_job_id?: number | string | null;
  created_at: number;
  rev: number;
}

export interface TimerEntity {
  id: string;
  kind: 'revisit' | 'schedule' | 'bg';
  topic_id?: string | null;
  title: string;
  next_at?: number | null;
  status: string;
  rev: number;
}

export interface AccountEntity {
  id: string;
  harness: string;
  provider: string;
  label: string;
  status: string;
  rev: number;
}

export interface MemoryEntity {
  id: string;
  kind: 'rule' | 'note' | 'decision';
  scope: 'global' | 'project' | 'topic';
  title: string;
  rev: number;
}

export interface PluginEntity {
  id: string;
  name: string;
  status: string;
  panels?: Array<{ id: string; title: string }>;
  rev: number;
}

export interface AuthMeResponse {
  authenticated: boolean;
  device_id: string;
  label: string;
  expires_at: number;
}

export interface AuthCapabilities {
  authenticated: boolean;
  passkey_supported: boolean;
  cryptography_available: boolean;
  webpush_available: boolean;
  password_enabled: boolean;
  pair_enabled: boolean;
  approval_code_enabled: boolean;
  device_id?: string;
  owner_label?: string;
}

export interface AuthDevice {
  device_id: string;
  label: string;
  ua_summary: string;
  created_at: number;
  last_used_at: number;
  expires_at: number;
  current?: boolean;
}

export interface ApprovalRequestResponse {
  request_id: string;
  code: string;
  expires_at: number;
}

export interface ApprovalStatusResponse {
  request_id: string;
  status: 'pending' | 'approved' | 'expired' | 'denied';
  device_id?: string;
}

export interface SidebarPrefs {
  collapsed_projects?: string[];
  show_custody_children?: boolean;
  filter?: string;
}

export interface BootstrapPayload {
  bot_id?: string;
  generation: string;
  head_seq: number;
  min_seq?: number;
  hub_rev?: string;
  server_time?: number;
  me?: {
    device_id?: string;
    label?: string;
  };
  bridge?: BridgeStatus | null;
  auth_caps?: AuthCapabilities;
  sidebar_prefs?: SidebarPrefs;
  desk_topics?: TopicEntity[];
  topic_desks?: TopicDeskEntity[];
  projects_summary?: ProjectEntity[];
  pending_questions?: QuestionEntity[];
  active_runs?: TurnEntity[];
  checkpoints?: CheckpointEntity[];
  page_ops?: PageOpEntity[];
  timers?: TimerEntity[];
  accounts?: AccountEntity[];
  memories?: MemoryEntity[];
  plugins?: PluginEntity[];
  badges?: {
    waiting?: number;
    stopped?: number;
    unread?: number;
  };
}

export interface TopicTurnsResponse {
  items: TurnEntity[];
  checkpoints?: CheckpointEntity[];
  questions?: QuestionEntity[];
  has_more?: boolean;
}

export interface TurnStepsResponse {
  job_key?: string;
  items: TurnStepEntity[];
  has_more?: boolean;
}

export interface SearchResultItem {
  kind: 'topic' | 'project' | 'turn' | 'question';
  id: string;
  title: string;
  snippet?: string;
  number?: number | null;
  tone?: ToneKey;
  project_id?: string | null;
  updated_at?: number;
}

export interface SearchResponse {
  items: SearchResultItem[];
  next_cursor?: string | null;
}

export interface PushSubscriptionRecord {
  id: string;
  endpoint: string;
  platform: string;
  label?: string;
  created_at: number;
}
