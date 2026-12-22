/**
 * 零飞书认证客户端：覆盖 WebAuthn Passkey（注册/登录）、一次性配对码、
 * 4 位去歧义审批码、本地主密码及设备会话查询与吊销。
 */
import {
  API_PREFIX,
  type ApprovalRequestResponse,
  type ApprovalStatusResponse,
  type AuthCapabilities,
  type AuthDevice,
  type AuthMeResponse,
} from '@v2/shared';
import { HubRequestError, type HubClient } from './hubClient';

const AUTH_PREFIX = `${API_PREFIX}/auth`;

function abortError(): Error {
  const err = new Error('已取消等待审批');
  err.name = 'AbortError';
  return err;
}

function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(abortError());
  return new Promise((resolve, reject) => {
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(abortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, Math.max(0, ms));
    if (signal) {
      signal.addEventListener('abort', onAbort, { once: true });
    }
  });
}

export function base64UrlToBytes(input: string): Uint8Array<ArrayBuffer> {
  const cleaned = input.replace(/\s+/gu, '').replace(/=+$/u, '').replace(/-/gu, '+').replace(/_/gu, '/');
  if (cleaned.length % 4 === 1) {
    throw new Error('无效的 Base64URL 编码');
  }
  const pad = cleaned.length % 4 === 0 ? '' : '='.repeat(4 - (cleaned.length % 4));
  const binary = atob(`${cleaned}${pad}`);
  const buffer = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(buffer);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function bytesToBase64Url(input: ArrayBuffer | ArrayBufferView): string {
  const bytes = ArrayBuffer.isView(input)
    ? new Uint8Array(input.buffer, input.byteOffset, input.byteLength)
    : new Uint8Array(input);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/gu, '-').replace(/\//gu, '_').replace(/=+$/u, '');
}

/** 从 /pair?token=<code> 查询串提取一次性配对令牌。 */
export function extractPairTokenFromSearch(search: string): string | null {
  const params = new URLSearchParams(search.startsWith('?') ? search : `?${search}`);
  const token = params.get('token')?.trim();
  return token ? token : null;
}

export function isWebAuthnAvailable(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.PublicKeyCredential !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    Boolean(navigator.credentials) &&
    typeof navigator.credentials.get === 'function' &&
    typeof navigator.credentials.create === 'function'
  );
}

interface RawDescriptor {
  type: PublicKeyCredentialType;
  id: string;
  transports?: AuthenticatorTransport[];
}

export interface PasskeyLoginOptionsPayload {
  challenge: string;
  rpId?: string;
  timeout?: number;
  userVerification?: UserVerificationRequirement;
  allowCredentials?: RawDescriptor[];
}

export interface PasskeyRegisterOptionsPayload {
  challenge: string;
  rp: { name: string; id?: string };
  user: { id: string; name: string; displayName: string };
  pubKeyCredParams: PublicKeyCredentialParameters[];
  timeout?: number;
  attestation?: AttestationConveyancePreference;
  authenticatorSelection?: AuthenticatorSelectionCriteria;
  excludeCredentials?: RawDescriptor[];
}

export interface AuthSessionResult {
  ok: boolean;
  device_id: string;
  label?: string;
}

export interface WaitForApprovalOptions {
  signal?: AbortSignal;
  expiresAt?: number;
  intervalMs?: number;
  maxConsecutiveErrors?: number;
  maxBackoffMs?: number;
}

export interface AuthClient {
  getMe(signal?: AbortSignal): Promise<AuthMeResponse>;
  getCapabilities(signal?: AbortSignal): Promise<AuthCapabilities>;
  loginWithPasskey(deviceLabel?: string): Promise<AuthSessionResult>;
  registerPasskey(label?: string): Promise<{ ok: boolean; cred_id: string }>;
  loginWithPairToken(token: string, deviceLabel?: string): Promise<AuthSessionResult>;
  requestApprovalCode(deviceLabel?: string): Promise<ApprovalRequestResponse>;
  pollApprovalStatus(requestId: string, signal?: AbortSignal): Promise<ApprovalStatusResponse>;
  waitForApproval(requestId: string, opts?: WaitForApprovalOptions): Promise<ApprovalStatusResponse>;
  loginWithPassword(password: string, deviceLabel?: string): Promise<AuthSessionResult>;
  listDevices(signal?: AbortSignal): Promise<AuthDevice[]>;
  revokeDevice(deviceId: string): Promise<{ ok: boolean }>;
  logout(): Promise<{ ok: boolean }>;
  logoutAll(): Promise<{ ok: boolean }>;
}

function decodeDescriptors(list?: RawDescriptor[]): PublicKeyCredentialDescriptor[] | undefined {
  if (!list || list.length === 0) return undefined;
  return list.map((item) => ({
    type: item.type,
    id: base64UrlToBytes(item.id),
    transports: item.transports,
  }));
}

export function createAuthClient(hub: HubClient): AuthClient {
  return {
    getMe(signal?: AbortSignal): Promise<AuthMeResponse> {
      return hub.request<AuthMeResponse>(`${AUTH_PREFIX}/me`, {
        method: 'GET',
        signal,
      });
    },

    getCapabilities(signal?: AbortSignal): Promise<AuthCapabilities> {
      return hub.request<AuthCapabilities>(`${AUTH_PREFIX}/capabilities`, {
        method: 'GET',
        signal,
      });
    },

    async loginWithPasskey(deviceLabel?: string): Promise<AuthSessionResult> {
      if (!isWebAuthnAvailable()) {
        throw new Error('当前浏览器不支持通行密钥（WebAuthn），请改用配对码或审批码登录');
      }
      const opts = await hub.request<PasskeyLoginOptionsPayload>(
        `${AUTH_PREFIX}/passkey/login/options`,
        { method: 'POST', body: {} },
      );

      const publicKey: PublicKeyCredentialRequestOptions = {
        challenge: base64UrlToBytes(opts.challenge),
        rpId: opts.rpId,
        timeout: opts.timeout ?? 60_000,
        userVerification: opts.userVerification ?? 'required',
        allowCredentials: decodeDescriptors(opts.allowCredentials),
      };

      const credential = (await navigator.credentials.get({
        publicKey,
      })) as PublicKeyCredential | null;
      if (!credential) {
        throw new Error('已取消通行密钥验证');
      }
      const response = credential.response as AuthenticatorAssertionResponse;
      return hub.request<AuthSessionResult>(`${AUTH_PREFIX}/passkey/login/verify`, {
        method: 'POST',
        body: {
          id: credential.id,
          rawId: bytesToBase64Url(credential.rawId),
          type: credential.type,
          label: deviceLabel,
          response: {
            clientDataJSON: bytesToBase64Url(response.clientDataJSON),
            authenticatorData: bytesToBase64Url(response.authenticatorData),
            signature: bytesToBase64Url(response.signature),
            userHandle: response.userHandle ? bytesToBase64Url(response.userHandle) : null,
          },
        },
      });
    },

    async registerPasskey(label?: string): Promise<{ ok: boolean; cred_id: string }> {
      if (!isWebAuthnAvailable()) {
        throw new Error('当前浏览器不支持绑定通行密钥（WebAuthn）');
      }
      const opts = await hub.request<PasskeyRegisterOptionsPayload>(
        `${AUTH_PREFIX}/passkey/register/options`,
        { method: 'POST', body: { label } },
      );

      const publicKey: PublicKeyCredentialCreationOptions = {
        challenge: base64UrlToBytes(opts.challenge),
        rp: opts.rp,
        user: {
          id: base64UrlToBytes(opts.user.id),
          name: opts.user.name,
          displayName: opts.user.displayName,
        },
        pubKeyCredParams: opts.pubKeyCredParams,
        timeout: opts.timeout ?? 60_000,
        attestation: opts.attestation ?? 'none',
        authenticatorSelection: opts.authenticatorSelection ?? {
          userVerification: 'required',
          residentKey: 'preferred',
        },
        excludeCredentials: decodeDescriptors(opts.excludeCredentials),
      };

      const credential = (await navigator.credentials.create({
        publicKey,
      })) as PublicKeyCredential | null;
      if (!credential) {
        throw new Error('已取消通行密钥绑定');
      }
      const response = credential.response as AuthenticatorAttestationResponse;
      const transports =
        typeof response.getTransports === 'function' ? response.getTransports() : undefined;

      return hub.request<{ ok: boolean; cred_id: string }>(
        `${AUTH_PREFIX}/passkey/register/verify`,
        {
          method: 'POST',
          body: {
            id: credential.id,
            rawId: bytesToBase64Url(credential.rawId),
            type: credential.type,
            label,
            transports,
            response: {
              clientDataJSON: bytesToBase64Url(response.clientDataJSON),
              attestationObject: bytesToBase64Url(response.attestationObject),
            },
          },
        },
      );
    },

    loginWithPairToken(token: string, deviceLabel?: string): Promise<AuthSessionResult> {
      const cleaned = token.trim();
      if (!cleaned) {
        return Promise.reject(new Error('请输入有效的配对码'));
      }
      return hub.request<AuthSessionResult>(`${AUTH_PREFIX}/pair`, {
        method: 'POST',
        body: { token: cleaned, label: deviceLabel },
      });
    },

    requestApprovalCode(deviceLabel?: string): Promise<ApprovalRequestResponse> {
      return hub.request<ApprovalRequestResponse>(`${AUTH_PREFIX}/approval/request`, {
        method: 'POST',
        body: { label: deviceLabel },
      });
    },

    async pollApprovalStatus(
      requestId: string,
      signal?: AbortSignal,
    ): Promise<ApprovalStatusResponse> {
      const cleaned = requestId.trim();
      if (!cleaned) {
        throw new Error('无效的审批请求编号');
      }
      return hub.request<ApprovalStatusResponse>(
        `${AUTH_PREFIX}/approval/${encodeURIComponent(cleaned)}`,
        { method: 'GET', signal },
      );
    },

    async waitForApproval(
      requestId: string,
      opts: WaitForApprovalOptions = {},
    ): Promise<ApprovalStatusResponse> {
      const cleaned = requestId.trim();
      if (!cleaned) {
        throw new Error('无效的审批请求编号');
      }
      const intervalMs = Math.max(100, opts.intervalMs ?? 1_500);
      const maxErrors = Math.max(1, opts.maxConsecutiveErrors ?? 5);
      const maxBackoffMs = Math.max(intervalMs, opts.maxBackoffMs ?? 10_000);
      const expiresAtMs =
        opts.expiresAt !== undefined && Number.isFinite(opts.expiresAt)
          ? opts.expiresAt < 1e12
            ? opts.expiresAt * 1000
            : opts.expiresAt
          : undefined;

      let consecutiveErrors = 0;

      for (;;) {
        if (opts.signal?.aborted) throw abortError();
        if (expiresAtMs !== undefined && Date.now() >= expiresAtMs) {
          return { request_id: cleaned, status: 'expired' };
        }

        try {
          const status = await hub.request<ApprovalStatusResponse>(
            `${AUTH_PREFIX}/approval/${encodeURIComponent(cleaned)}`,
            { method: 'GET', signal: opts.signal },
          );
          consecutiveErrors = 0;
          if (status.status !== 'pending') {
            return status;
          }
          const remaining =
            expiresAtMs !== undefined ? Math.max(0, expiresAtMs - Date.now()) : intervalMs;
          if (expiresAtMs !== undefined && remaining <= 0) {
            return { request_id: cleaned, status: 'expired' };
          }
          await sleepAbortable(Math.min(intervalMs, remaining), opts.signal);
        } catch (err) {
          if (opts.signal?.aborted || (err instanceof Error && err.name === 'AbortError')) {
            throw err;
          }
          if (err instanceof HubRequestError && (err.status === 404 || err.status === 410)) {
            return { request_id: cleaned, status: 'expired' };
          }
          if (
            err instanceof HubRequestError &&
            (err.status === 400 || err.status === 401 || err.status === 403)
          ) {
            throw err;
          }
          consecutiveErrors += 1;
          if (consecutiveErrors >= maxErrors) {
            throw err;
          }
          const fallbackDelay = Math.min(
            maxBackoffMs,
            intervalMs * Math.pow(2, consecutiveErrors - 1),
          );
          const delay =
            err instanceof HubRequestError &&
            err.status === 429 &&
            err.retryAfterMs !== undefined
              ? Math.max(intervalMs, err.retryAfterMs)
              : fallbackDelay;
          const remaining =
            expiresAtMs !== undefined ? Math.max(0, expiresAtMs - Date.now()) : delay;
          if (expiresAtMs !== undefined && remaining <= 0) {
            return { request_id: cleaned, status: 'expired' };
          }
          await sleepAbortable(Math.min(delay, remaining), opts.signal);
        }
      }
    },

    loginWithPassword(password: string, deviceLabel?: string): Promise<AuthSessionResult> {
      if (!password) {
        return Promise.reject(new Error('请输入主密码'));
      }
      return hub.request<AuthSessionResult>(`${AUTH_PREFIX}/password`, {
        method: 'POST',
        body: { password, label: deviceLabel },
      });
    },

    async listDevices(signal?: AbortSignal): Promise<AuthDevice[]> {
      const res = await hub.request<{ devices?: AuthDevice[] }>(`${AUTH_PREFIX}/devices`, {
        method: 'GET',
        signal,
      });
      return Array.isArray(res?.devices) ? res.devices : [];
    },

    revokeDevice(deviceId: string): Promise<{ ok: boolean }> {
      return hub.request<{ ok: boolean }>(
        `${AUTH_PREFIX}/devices/${encodeURIComponent(deviceId)}`,
        { method: 'DELETE' },
      );
    },

    logout(): Promise<{ ok: boolean }> {
      return hub.request<{ ok: boolean }>(`${AUTH_PREFIX}/logout`, { method: 'POST', body: {} });
    },

    logoutAll(): Promise<{ ok: boolean }> {
      return hub.request<{ ok: boolean }>(`${AUTH_PREFIX}/logout-all`, {
        method: 'POST',
        body: {},
      });
    },
  };
}
