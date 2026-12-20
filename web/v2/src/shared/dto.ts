/**
 * Covey v2 REST/Store 业务实体与认证/推送 DTO 定义。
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
  updated_at: number;
  rev: number;
  summary?: string;
  failure_reason?: string;
  last_job_key?: string | null;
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

export interface TurnEntity {
  id: string;
  job_key: string;
  topic_id: string;
  track: number;
  status: string;
  live_state?: TurnLiveState | null;
  tool_step_count?: number;
  started_at: number;
  finished_at?: number | null;
  rev: number;
}

export interface TurnStepEntity {
  job_key: string;
  step_seq: number;
  kind: 'tool' | 'thought' | 'stage' | 'note';
  status: 'running' | 'done' | 'failed';
  payload: Record<string, unknown>;
}

export interface QuestionEntity {
  id: string;
  token: string;
  topic_id: string;
  project_id: string | null;
  title: string;
  summary?: string;
  status: 'open' | 'answered' | 'expired' | 'cancelled';
  source_topics?: number[];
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
  generation: string;
  head_seq: number;
  min_seq?: number;
  hub_rev?: string;
  me?: {
    device_id?: string;
    label?: string;
  };
  auth_caps?: AuthCapabilities;
  sidebar_prefs?: SidebarPrefs;
  desk_topics?: TopicEntity[];
  topic_desks?: TopicDeskEntity[];
  projects_summary?: ProjectEntity[];
  pending_questions?: QuestionEntity[];
  active_runs?: TurnEntity[];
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
