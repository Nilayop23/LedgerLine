// Thin typed wrapper over the Ledgerline API. Every number the UI shows comes
// from these calls - the page never keeps its own copy of a balance.

export type Account = {
  id: string; name: string; currency: string; is_system: boolean;
  balance: number; created_at?: string;
};
export type Transfer = {
  id: string; from_account_id: string; to_account_id: string; amount: number;
  status: string; description: string; hold_id: string | null; created_at?: string;
};
export type Entry = {
  entry_id: string; created_at: string; amount: number; direction: 'in' | 'out';
  counterparty_id: string; transfer_id: string; status: string;
  description: string; running_balance: number;
};
export type AuditEvent = {
  seq: number; event_type: string; payload: string; prev_hash: string;
  hash: string; created_at: string;
  // who did it and how they proved it (hash_version 2 rows)
  actor_id?: string | null; actor_role?: string | null;
  auth_method?: string; request_id?: string | null; hash_version?: number;
};
export type TransferDetail = Transfer & {
  entries: { entry_id: string; account_id: string; account_name: string; amount: number }[];
};
export type ScenarioInfo = {
  id: string; title: string; units: string; blurb: string; why: string;
};
export type ScenarioUnit = {
  i: number; label: string; kind: string;
  outcome: 'ok' | 'rejected' | 'error'; ms: number | null; detail: string;
};
export type ScenarioVerdict = { check: string; ok: boolean; detail: string };
export type ScenarioInvariants = {
  entries_sum_minor: number;
  negative_balances: { account: string; balance: number }[];
  audit_chain_valid: boolean;
  transfers_by_status: Record<string, number>;
  transfers_without_two_legs: number;
  duplicate_idempotency_keys: number;
};
export type ScenarioRun = {
  scenario: string; title: string; blurb: string; why: string; interview_line: string;
  ran_at: string; duration_ms: number; units_total: number;
  units: ScenarioUnit[]; counts: Record<string, number>;
  verdicts: ScenarioVerdict[]; invariants: ScenarioInvariants; passed: boolean;
};
export type Metrics = {
  accounts: number; transfers: number; transfers_by_status: Record<string, number>;
  settled_volume_minor: number; held_volume_minor: number; audit_events: number;
  audit_chain_valid: boolean; system_balance_minor: number;
};

import { clearSession, getAccessToken, getRefreshToken, setSession } from './auth';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

type CallOptions = RequestInit & { anonymous?: boolean };

// One refresh attempt per request: a 401 means the access token expired, so we
// trade the refresh token for a new pair and replay the call once. A second 401
// means the session is gone and the UI goes back to the login screen.
async function refreshSession(): Promise<boolean> {
  const refresh = getRefreshToken();
  if (!refresh) return false;
  const res = await fetch('/auth/refresh', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: refresh }),
  });
  if (!res.ok) { clearSession(); return false; }
  setSession(await res.json());
  return true;
}

async function call<T>(path: string, init?: CallOptions): Promise<T> {
  const { anonymous, ...rest } = init ?? {};
  const send = () => {
    const token = anonymous ? null : getAccessToken();
    return fetch(path, {
      ...rest,
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(rest.headers || {}),
      },
    });
  };
  let res = await send();
  if (res.status === 401 && !anonymous && getRefreshToken()) {
    if (await refreshSession()) res = await send();
  }
  // the server stamps every response with the id it also wrote into the audit
  // row, so a receipt on screen can be traced to one line of the chain
  lastRequest = res.headers.get('X-Request-ID');
  const text = await res.text();
  let body: any = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!res.ok) {
    const detail = body && (body.detail ?? body.message);
    throw new ApiError(res.status, typeof detail === 'string' ? detail : `HTTP ${res.status}`);
  }
  return body as T;
}

export type Tokens = {
  access_token: string; refresh_token: string; expires_in: number;
  user: { id: string; email: string; role: 'admin' | 'customer' | 'auditor' };
};

let lastRequest: string | null = null;

export const api = {
  lastRequestId: () => lastRequest ?? '',
  login: (email: string, password: string) =>
    call<Tokens>('/auth/login', {
      method: 'POST', anonymous: true,
      body: JSON.stringify({ email, password }),
    }),
  logout: (refresh: string) =>
    call<{ revoked: boolean }>('/auth/logout', {
      method: 'POST', anonymous: true, body: JSON.stringify({ refresh_token: refresh }),
    }),
  me: () => call<{ id: string; email: string; role: 'admin' | 'customer' | 'auditor' }>('/auth/me'),
  health: () => call<{ status: string; demo_mode: boolean }>('/health', { anonymous: true }),
  metrics: () => call<Metrics>('/metrics'),
  accounts: () => call<{ total: number; items: Account[] }>('/accounts?limit=200'),
  createAccount: (name: string, isSystem = false) =>
    call<Account>('/accounts', {
      method: 'POST',
      body: JSON.stringify({ name, is_system: isSystem }),
    }),
  transfers: (limit = 40) => call<{ total: number; items: Transfer[] }>(`/transfers?limit=${limit}`),
  history: (id: string, limit = 50) =>
    call<{ total: number; items: Entry[] }>(`/accounts/${id}/history?limit=${limit}`),
  transferDetail: (id: string) => call<TransferDetail>(`/transfers/${id}`),
  transfer: (body: { from_account_id: string; to_account_id: string; amount: number;
                     idempotency_key: string; description?: string }) =>
    call<Transfer>('/transfers', { method: 'POST', body: JSON.stringify(body) }),
  hold: (body: { from_account_id: string; to_account_id: string; amount: number;
                 idempotency_key: string; description?: string }) =>
    call<Transfer>('/holds', { method: 'POST', body: JSON.stringify(body) }),
  capture: (holdId: string, body: { amount: number; idempotency_key: string }) =>
    call<Transfer>(`/holds/${holdId}/capture`, { method: 'POST', body: JSON.stringify(body) }),
  voidHold: (holdId: string, key: string) =>
    call<Transfer>(`/holds/${holdId}/void`, { method: 'POST', body: JSON.stringify({ idempotency_key: key }) }),
  audit: (limit = 40) => call<{ total: number; chain_valid: boolean; items: AuditEvent[] }>(`/audit?limit=${limit}`),
  verifyAudit: () => call<{ chain_valid: boolean }>('/audit/verify'),
  scenarios: () => call<{ items: ScenarioInfo[] }>('/demo/scenarios'),
  runScenario: (id: string, units?: number) =>
    call<ScenarioRun>(`/demo/scenarios/${id}${units ? `?units=${units}` : ''}`, { method: 'POST' }),
  seed: () => call<Record<string, number>>('/demo/seed', { method: 'POST' }),
  tamper: () => call<{ tampered_seq: number; chain_valid: boolean }>('/demo/tamper', { method: 'POST' }),
};

export const rupees = (minor: number): string => {
  const sign = minor < 0 ? '-' : '';
  const abs = Math.abs(minor);
  const whole = Math.floor(abs / 100).toLocaleString('en-IN');
  const paise = String(abs % 100).padStart(2, '0');
  return `${sign}Rs ${whole}.${paise}`;
};

export const shortId = (id: string, n = 8): string => (id ? id.slice(0, n) : '');
export const newKey = (prefix = 'ui'): string =>
  `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
