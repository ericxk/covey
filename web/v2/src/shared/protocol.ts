/**
 * Shared HTTP/WebSocket protocol constants, DTOs and error codes mirrored from covey/hub/protocol.py
 * and frozen in Covey 2.0 Appendix A.
 */

export const API_VERSION = 1 as const;
export const API_PREFIX = '/api/v1' as const;
export const BOOTSTRAP_PATH = `${API_PREFIX}/bootstrap` as const;
export const OPS_PATH = `${API_PREFIX}/ops` as const;
export const WS_PATH = `${API_PREFIX}/ws` as const;
export const BROWSER_WS_PATH = `${API_PREFIX}/browser/ws` as const;
export const BLOBS_PATH = `${API_PREFIX}/blobs` as const;
export const UPLOADS_PATH = `${API_PREFIX}/uploads` as const;

export const SESSION_COOKIE = 'covey_hub_session' as const;
export const CSRF_HEADER = 'X-Covey-CSRF' as const;
export const CSRF_VALUE = '1' as const;
export const OP_ID_HEADER = 'X-Covey-Op-Id' as const;

export const CLIENT_OP_SCOPE = 'web_op' as const;
export const OP_ID_PATTERN = /^[A-Za-z0-9_-]{8,64}$/u;
export const QUESTION_TOKEN_PATTERN = /^[0-9A-Za-z_-]{6,128}$/u;

export const WS_CLOSE_GOING_AWAY = 1001 as const;
export const WS_CLOSE_SLOW_CONSUMER = 4008 as const;
export const WS_CLOSE_REPLACED = 4009 as const;
export const WS_CLOSE_SSO_EXPIRED = 4401 as const;

export const WS_ENTITY_TYPES = [
  'topic',
  'topic_desk',
  'project',
  'turn',
  'question',
  'checkpoint',
  'page_op',
  'timer',
  'account',
  'memory',
  'plugin',
] as const;

export type WsEntityType = (typeof WS_ENTITY_TYPES)[number];

export const WS_RESYNC_REASONS = [
  'generation_changed',
  'cursor_expired',
  'slow_consumer',
] as const;

export type WsResyncReason = (typeof WS_RESYNC_REASONS)[number];

export const HUB_ERROR_CODES = [
  'unauthorized',
  'forbidden',
  'csrf_invalid',
  'origin_invalid',
  'not_found',
  'bad_request',
  'op_id_missing',
  'op_id_conflict',
  'rev_conflict',
  'unsupported_op',
  'generation_changed',
  'cursor_expired',
  'slow_consumer',
  'devbox_offline',
  'hub_unavailable',
  'rate_limited',
  'internal_error',
] as const;

export type HubErrorCode = (typeof HUB_ERROR_CODES)[number];

/** Covey 2.0 第一步允许提交的 4 类写操作（撤回排队走 stop + job_id）。 */
export const STEP1_WRITE_OPS = ['say', 'stop', 'recover', 'answer'] as const;

export type Step1WriteOpKind = (typeof STEP1_WRITE_OPS)[number];

export const HUB_WRITE_OPS = [
  'say',
  'launch',
  'answer',
  'stop',
  'queue_edit',
  'recover',
  'switch',
  'revisit_cancel',
  'bg_stop',
  'owner_send_act',
  'seen',
  'mark_unseen',
  'dismiss',
  'topic_pin',
  'topic_rename',
  'topic_move',
  'topic_autonomy',
  'topic_desk',
  'topic_custody',
  'sidebar_prefs',
  'room_read',
  'branch_distill',
  'branch_merge',
  'branch_discard',
  'project_update',
  'project_lifecycle',
  'group_op',
  'tidy_op',
  'memory_edit',
  'memory_undo',
  'settings',
  'upgrade',
  'quota_op',
  'schedule_op',
  'usage_report_dm',
  'browser_op',
  'share_doc',
  'note_write',
  'plugin_write',
] as const;

export type HubWriteOpKind = (typeof HUB_WRITE_OPS)[number];

export interface HubOpTarget {
  topic_id?: string | null;
  project_id?: string | null;
  job_id?: string | null;
}

export interface HubOpRequest {
  kind: HubWriteOpKind;
  target: HubOpTarget;
  expect_rev?: number;
  payload: Record<string, unknown>;
}

export interface HubOpResponse {
  op_id: string;
  ok: boolean;
  result?: Record<string, unknown>;
  generation: string;
  seq: number;
}

export interface HubApiError {
  code: HubErrorCode;
  message: string;
  detail?: {
    reason?: WsResyncReason;
    generation?: string;
    min_seq?: number;
    head_seq?: number;
  };
}

export type WsClientFrame =
  | {
      t: 'hello';
      bot_id?: string;
      generation: string;
      after_seq: number;
      client_rev: string;
      subscriptions?: string[];
    }
  | { t: 'sub'; channel: string; after_step_seq?: number; fold_work?: boolean }
  | { t: 'unsub'; channel: string }
  | { t: 'ping'; ts: number }
  | { t: 'pong'; ts: number };

export type WsServerFrame =
  | {
      t: 'hello_ok';
      bot_id?: string;
      generation: string;
      head_seq: number;
      min_seq: number;
      server_time: number;
    }
  | {
      t: 'resync_required';
      bot_id?: string;
      reason: WsResyncReason;
      generation: string;
      head_seq: number;
    }
  | {
      t: 'bridge';
      bot_id?: string;
      online: boolean;
      at?: number | null;
      version?: string | null;
      copy_ok_at?: number | null;
      reconcile_ok_at?: number | null;
      reconcile_ms?: number | null;
      reconcile_degraded?: boolean;
    }
  | {
      t: 'delta';
      bot_id?: string;
      generation: string;
      seq: number;
      entity: WsEntityType;
      id: string;
      op: 'upsert' | 'delete';
      rev: number;
      patch?: Record<string, unknown>;
    }
  | { t: 'turn_live'; topic_id: string; job_key: string; track: number; live_state: Record<string, unknown> }
  | {
      t: 'turn_step';
      bot_id?: string;
      job_key: string;
      step_seq: number;
      kind: 'tool' | 'thought' | 'stage' | 'note';
      status: 'running' | 'done' | 'failed';
      payload: Record<string, unknown>;
      ts?: number;
    }
  | { t: 'hub_restarting'; grace_seconds: number; reason: string }
  | { t: 'ping'; ts: number }
  | { t: 'pong'; ts: number };
