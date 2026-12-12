// Session state for the UI.
//
// The access token lives in memory only: a reload asks for a new one. The
// refresh token goes in sessionStorage, which dies with the tab, so a laptop
// left open is not a stolen session. Nothing goes in localStorage.

export type Role = 'admin' | 'customer' | 'auditor';
export type SessionUser = { id: string; email: string; role: Role };
type Tokens = { access_token: string; refresh_token: string; expires_in: number; user: SessionUser };

const REFRESH_KEY = 'ledgerline.refresh';

let accessToken: string | null = null;
let currentUser: SessionUser | null = null;

export const getAccessToken = () => accessToken;
export const getUser = () => currentUser;

export function setSession(tokens: Tokens) {
  accessToken = tokens.access_token;
  currentUser = tokens.user;
  try { sessionStorage.setItem(REFRESH_KEY, tokens.refresh_token); } catch { /* private mode */ }
}

export function setUser(user: SessionUser) { currentUser = user; }

export function getRefreshToken(): string | null {
  try { return sessionStorage.getItem(REFRESH_KEY); } catch { return null; }
}

export function clearSession() {
  accessToken = null;
  currentUser = null;
  try { sessionStorage.removeItem(REFRESH_KEY); } catch { /* ignore */ }
}

export const canSeeAudit = (role?: Role) => role === 'admin' || role === 'auditor';
export const canWrite = (role?: Role) => role === 'admin' || role === 'customer';
export const isAdmin = (role?: Role) => role === 'admin';
