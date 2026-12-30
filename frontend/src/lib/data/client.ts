// ============================================================
// Hachi web app: HTTP client (foundation)
// Single entry point for all gateway calls. Shaped to the gateway
// OpenAPI (openapi/hachi-openapi.json).
//
// Connectivity model
// ------------------
// In dev, requests go to `/api/...` and Vite proxies them to the gateway
// (default http://127.0.0.1:8787), injecting `Authorization: Bearer <token>`
// from the HACHI_GATEWAY_TOKEN env var. This sidesteps CORS and keeps the
// token out of client JS. See vite.config.ts.
//
// In prod / direct mode, set VITE_HACHI_GATEWAY_URL to the gateway origin and
// optionally VITE_HACHI_TOKEN to attach the bearer header from the browser.
//
// `hachi serve` hosts the UI on the gateway itself, so no proxy injects the
// header there. It opens the page at `#token=<token>` instead, and
// captureTokenFromUrlHash() stores that token for the tab and drops the fragment.
//
// Mocks
// -----
// VITE_HACHI_USE_MOCKS=true forces every wired domain to keep its seeded
// fixtures instead of hitting the network (offline UI work). Gap domains
// (Memory, OG, Authoring, Spend, .og skill list) have no endpoint yet and
// always behave as mock regardless of this flag; see DATA_GAPS below.
// ============================================================

import { noteChange } from './dedupe';

const env = import.meta.env as Record<string, string | undefined>;

/** Base path/origin for every gateway call. Defaults to the proxied `/api`. */
export const API_BASE: string = (env.VITE_HACHI_GATEWAY_URL || '/api').replace(/\/$/, '');

/** When true, wired domains keep fixtures instead of calling the gateway. */
export const USE_MOCKS: boolean = String(env.VITE_HACHI_USE_MOCKS).toLowerCase() === 'true';

/** Optional bearer token for direct (non-proxied) mode. Dev proxy injects its own. */
const DIRECT_TOKEN: string | undefined = env.VITE_HACHI_TOKEN || undefined;

/** The one route that the UI calls without needing a token. */
const HEALTH_PATH = '/health';

/** sessionStorage key for the token `hachi serve` handed to the page. */
const TOKEN_STORAGE_KEY = 'hachi.gatewayToken';

/** Read the token captured from the URL fragment, if this tab has one. */
function storedToken(): string | undefined {
  try {
    return sessionStorage.getItem(TOKEN_STORAGE_KEY) ?? undefined;
  } catch {
    // Private browsing or storage disabled: the tab runs without a token.
    return undefined;
  }
}

/** Store a gateway bearer token for this tab. */
export function setGatewayToken(token: string): void {
  const trimmed = token.trim();
  if (!trimmed) return;
  try {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, trimmed);
  } catch {
    // Private browsing or storage disabled: the tab runs without a token.
  }
}

/**
 * Take the gateway bearer token out of the URL fragment.
 *
 * `hachi serve` opens the UI at `#token=<token>`. A fragment is never sent to the
 * server or in the `Referer` header, and removing it here keeps the token out of
 * the address bar and out of the history entry the page was opened with.
 */
export function captureTokenFromUrlHash(): void {
  const fragment = window.location.hash.replace(/^#/, '');
  if (!fragment) return;
  const token = new URLSearchParams(fragment).get('token');
  if (!token) return;
  setGatewayToken(token);
  window.history.replaceState(null, '', window.location.pathname + window.location.search);
}

/**
 * Check a token with the gateway, and keep it for this tab when the gateway accepts it.
 *
 * Throws the ApiError of the answer when it doesn't, and the browser's own error when
 * the page may not store anything.
 */
export async function signIn(token: string): Promise<void> {
  await request('GET', '/capabilities', { headers: { Authorization: `Bearer ${token}` } });
  sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
}

/**
 * Capture the gateway token from the URL fragment now and on later hash changes.
 *
 * `hachi serve --open` can navigate an already-open tab to `#token=<token>`,
 * which is a same-document navigation that does not reload the page.
 *
 * Returns a function that removes the listener.
 */
export function watchTokenFromUrlHash(): () => void {
  captureTokenFromUrlHash();
  window.addEventListener('hashchange', captureTokenFromUrlHash);
  return () => window.removeEventListener('hashchange', captureTokenFromUrlHash);
}

/** True once the gateway has rejected this tab's bearer token. */
let _authRequired = false;
const _authListeners = new Set<() => void>();

/** Subscribe to gateway sign-in changes; returns an unsubscribe function. */
export function subscribeAuthRequired(listener: () => void): () => void {
  _authListeners.add(listener);
  return () => {
    _authListeners.delete(listener);
  };
}

/** Whether the gateway has rejected this tab's bearer token. */
export function isAuthRequired(): boolean {
  return _authRequired;
}

function markAuthRequired(): void {
  if (_authRequired) return;
  _authRequired = true;
  for (const listener of _authListeners) listener();
}

/**
 * Domains the UI renders but the gateway does not yet expose. These screens
 * stay on mock data behind a visible flag. Keep this list in sync with the
 * "preview" badges in the routes so the gap is visible, not hidden.
 */
// All formerly-listed gaps are now wired to real gateway endpoints
// (see docs/web/backend-api-gaps.md §1–6). Kept as an (empty) export so
// any `DATA_GAPS.includes(...)` call sites and the `DataGap` type stay valid.
export const DATA_GAPS = [] as const;
export type DataGap = (typeof DATA_GAPS)[number] | string;

export class ApiError extends Error {
  status: number;
  code?: string;
  details?: unknown;
  constructor(message: string, status: number, code?: string, details?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

/**
 * Returns true when the error is a real network failure or a gateway-down
 * proxy error.
 *
 * Two cases:
 *  1. fetch() itself rejected (status 0, code "network_error"): connection
 *     refused, DNS failure, offline, or CORS preflight rejection.
 *  2. A proxy sits between the browser and the gateway (the Vite proxy in
 *     dev, nginx in the container). When the gateway process is DOWN the
 *     proxy returns 502/503/504. The server was technically reachable (the
 *     proxy) but the real backend is absent. We treat these proxy error codes
 *     as connectivity loss so the reconnecting indicator fires correctly. A
 *     500 from a live gateway with a JSON error body is NOT caught here (it
 *     has a readable ApiError message instead). Neither is a 503 the gateway
 *     sent itself: its error body carries a `code`, a proxy's does not (BB-263).
 */
export function isNetworkError(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false;
  if (err.status === 0 && err.code === 'network_error') return true;
  return isGatewayDownStatus(err.status) && err.code === undefined;
}

/** True for the statuses a proxy answers with when the gateway behind it is unreachable. */
function isGatewayDownStatus(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

/**
 * True when the gateway answered that the page has no valid token. A model provider that
 * refuses an API key also ends in a 401, with another code.
 */
export function isSignedOut(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401 && err.code === 'unauthorized';
}

function buildUrl(path: string, params?: Record<string, unknown>): string {
  const base = path.startsWith('/') ? API_BASE + path : `${API_BASE}/${path}`;
  if (!params) return base;
  const usp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null) continue;
    usp.append(k, String(v));
  }
  const qs = usp.toString();
  return qs ? `${base}?${qs}` : base;
}

export function authHeaders(extra?: HeadersInit): HeadersInit {
  const headers: Record<string, string> = {};
  if (extra) Object.assign(headers, extra as Record<string, string>);
  // Direct mode only: the dev proxy injects auth server-side. The token from the
  // URL fragment wins, because it is the one the running gateway issued.
  const token = storedToken() ?? DIRECT_TOKEN;
  if (token && !('Authorization' in headers)) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

async function parseError(res: Response, method: string, path: string): Promise<ApiError> {
  let code: string | undefined;
  let message = `API ${method} ${path} → ${res.status}`;
  let details: unknown;
  try {
    const body = await res.json();
    // Gateway ErrorResponse: { code, message, details }
    if (body && typeof body === 'object') {
      code = (body as Record<string, unknown>).code as string | undefined;
      const m = (body as Record<string, unknown>).message;
      if (typeof m === 'string' && m) message = m;
      details = (body as Record<string, unknown>).details;
    }
  } catch {
    /* non-JSON error body: keep the generic message */
  }
  return new ApiError(message, res.status, code, details);
}

// Module-level callback registered by the store to avoid a circular import.
// client.ts → store.ts → client.ts would be a cycle; instead the store
// calls registerReconnectCallback() at startup to inject setReconnecting.
type ReconnectCallback = (v: boolean) => void;
let _setReconnecting: ReconnectCallback | null = null;

/**
 * Register the store's setReconnecting action so the HTTP client can flip the
 * reconnecting flag centrally. Called once at app startup (from bootstrap or
 * __root.tsx). If never called, the flag is not updated from here.
 */
export function registerReconnectCallback(cb: ReconnectCallback): void {
  _setReconnecting = cb;
}

type SignInCallback = (isSignedOut: boolean) => void;
let _reportSignIn: SignInCallback | null = null;

/** Register what learns from each answer of a protected route whether the page is signed in. */
export function registerSignInCallback(cb: SignInCallback): void {
  _reportSignIn = cb;
}

interface RequestOptions {
  body?: unknown;
  params?: Record<string, unknown>;
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

async function request<T>(method: string, path: string, opts?: RequestOptions): Promise<T> {
  try {
    return await send<T>(method, path, opts);
  } finally {
    if (method !== 'GET') noteChange();
  }
}

async function send<T>(method: string, path: string, opts?: RequestOptions): Promise<T> {
  const headers = authHeaders(
    opts?.body !== undefined ? { 'Content-Type': 'application/json' } : opts?.headers,
  );

  let res: Response;
  try {
    res = await fetch(buildUrl(path, opts?.params), {
      method,
      headers,
      body: opts?.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts?.signal,
    });
  } catch (fetchErr) {
    // fetch() rejected: the server is unreachable (connection refused,
    // DNS failure, offline, CORS preflight rejection). Signal reconnecting.
    _setReconnecting?.(true);
    _reportSignIn?.(false);
    const msg = fetchErr instanceof Error ? fetchErr.message : 'Network error';
    throw new ApiError(msg, 0, 'network_error');
  }

  if (!res.ok) {
    const err = await parseError(res, method, path);
    if (err.status === 401 && err.code === 'unauthorized') markAuthRequired();
    // The gateway answered unless a proxy in front of it reported it unreachable (BB-263).
    _setReconnecting?.(isNetworkError(err));
    _reportSignIn?.(isSignedOut(err));
    throw err;
  }
  _setReconnecting?.(false);
  // Anyone may ask for the health, so its answer says nothing about the token.
  if (path !== HEALTH_PATH) _reportSignIn?.(false);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export function apiGet<T>(
  path: string,
  params?: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<T> {
  return request<T>('GET', path, { params, signal });
}

export function apiSend<T>(
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  return request<T>(method, path, { body, signal });
}

/**
 * Fetch the scripts of this page anew.
 *
 * WebKit remembers that a script failed to load, also after a reload, until this is done.
 */
export async function refetchScripts(): Promise<void> {
  const scripts = document.querySelectorAll<HTMLLinkElement>('link[rel="modulepreload"]');
  await Promise.allSettled(Array.from(scripts, ({ href }) => fetch(href, { cache: 'reload' })));
}

/** Ask the gateway whether it is there, and return the answer. It also sets the reconnecting flag. */
export async function checkGateway(): Promise<boolean> {
  try {
    await request('GET', HEALTH_PATH);
    return true;
  } catch (err) {
    return !isNetworkError(err);
  }
}
