// MCP server registration and lifecycle calls. Each one reloads the inventory.

import { apiSend, USE_MOCKS } from '../../lib/data/client';
import { loadIntegrations } from './data';

// ============================================================
// MCP server registration: stdio + sse + http transports
// ============================================================

/** Allowed launcher commands for stdio transport (mirrors Python ALLOWED_MCP_COMMANDS). */
export const ALLOWED_MCP_COMMANDS = ['npx', 'uvx', 'python', 'python3', 'node', 'uv'] as const;
export type McpCommand = (typeof ALLOWED_MCP_COMMANDS)[number];

/** MCP transport types supported by the register endpoint. */
export type McpTransport = 'stdio' | 'sse' | 'http';

/**
 * Input shape for adding a new MCP server.
 * Transport determines which fields are required:
 *   - stdio: command + args (env_vars optional)
 *   - sse / http: url (headers optional)
 */
export interface AddMcpServerInput {
  /** Slug identifier, e.g. "github". Letters, digits, hyphens, underscores only. */
  name: string;
  /** Transport type. Defaults to "stdio". */
  transport: McpTransport;
  // --- stdio fields ---
  /** Launcher command. Required when transport === "stdio". */
  command?: McpCommand;
  /** Package / script arguments. Required when transport === "stdio". */
  args?: string;
  /** Optional plain (non-secret) env vars. Keys must not look like secrets. */
  envVars?: Record<string, string>;
  // --- sse / http fields ---
  /** Endpoint URL. Required when transport === "sse" or "http". */
  url?: string;
  /** Optional request headers (key → value). */
  headers?: Record<string, string>;
}

/** Validation result returned before hitting the network. */
export type McpValidationResult =
  | { ok: true }
  | { ok: false; field: keyof AddMcpServerInput | 'envVars'; message: string };

/** Client-side validation mirroring Python backend constraints. */
export function validateMcpServerInput(input: AddMcpServerInput): McpValidationResult {
  if (!input.name.trim()) {
    return { ok: false, field: 'name', message: 'Name is required.' };
  }
  if (!/^[\w-]+$/.test(input.name)) {
    return {
      ok: false,
      field: 'name',
      message: 'Use letters, digits, hyphens, and underscores only.',
    };
  }

  if (input.transport === 'stdio') {
    if (!input.command || !ALLOWED_MCP_COMMANDS.includes(input.command)) {
      return {
        ok: false,
        field: 'command',
        message: `Command must be one of: ${ALLOWED_MCP_COMMANDS.join(', ')}.`,
      };
    }
    if (!input.args?.trim()) {
      return { ok: false, field: 'args', message: 'Args are required for stdio transport.' };
    }
    if (/[;&|><`]|\$[({]|&&|\|\|/.test(input.args)) {
      return {
        ok: false,
        field: 'args',
        message: 'Args must not contain shell metacharacters (; & | > < ` ${ $(  && ||).',
      };
    }
    // BB-18: secret-looking env keys are NO LONGER rejected here. addMcpServer
    // transparently stores their values via POST /runtime/secrets and references
    // them as secret:<name>, so the raw value never reaches settings.toml. (The
    // old hard rejection made it impossible to register a server that needs an
    // API key from this dialog.)
  } else {
    // sse or http
    if (!input.url?.trim()) {
      return { ok: false, field: 'url', message: 'URL is required for SSE / HTTP transport.' };
    }
    try {
      new URL(input.url.trim());
    } catch {
      return {
        ok: false,
        field: 'url',
        message: 'Enter a valid URL (e.g. https://example.com/mcp).',
      };
    }
  }

  return { ok: true };
}

/** Raw response from POST /runtime/mcp/register */
interface GatewayMcpRegisterResponse {
  name: string;
  message?: string;
}

// ============================================================
// BB-18: transparent secret handling for MCP registration
//
// The backend rejects raw secret-looking env/header values (they would land in
// settings.toml) and instead wants the value stored via POST /runtime/secrets
// and referenced as secret:<name>. Rather than make the user do that two-step
// dance, addMcpServer detects secret-looking keys, stores their values first,
// and rewrites the register payload to use secret:<name> refs.
// ============================================================

/** Keys whose values are treated as secrets. Mirrors the gateway's _SECRET_PATTERNS. */
const MCP_SECRET_KEY_PATTERNS = [
  'key',
  'token',
  'secret',
  'password',
  'passwd',
  'credential',
  'private',
  'auth',
  'bearer',
  'apikey',
  'api_key',
];

/** True when an env/header key name looks like it carries a secret value. */
export function looksLikeMcpSecretKey(key: string): boolean {
  const lower = key.toLowerCase();
  return MCP_SECRET_KEY_PATTERNS.some((p) => lower.includes(p));
}

/** Coerce an arbitrary string into the gateway's secret-name charset (^[\w.\-]+$). */
function sanitizeSecretName(raw: string): string {
  return raw.replace(/[^\w.-]/g, '_');
}

/**
 * Store a single user-managed secret via POST /runtime/secrets (stored under the
 * reserved cred:<name> namespace server-side; the value is never returned).
 */
export async function storeSecret(name: string, value: string): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<{ ok: boolean; name: string }>('POST', '/runtime/secrets', { name, value });
}

/**
 * Split an env/header map into the payload-safe map (secret-looking raw values
 * replaced with secret:<name> refs) and the list of secrets to store first.
 *
 * Values already in `secret:<name>` form pass through untouched (the user is
 * referencing an existing credential). Non-secret keys pass through as-is.
 *
 * Pure + exported for unit testing.
 */
export function extractMcpSecrets(
  serverName: string,
  scope: 'env' | 'header',
  pairs: Record<string, string>,
): {
  sanitized: Record<string, string>;
  secrets: { name: string; value: string }[];
} {
  const sanitized: Record<string, string> = {};
  const secrets: { name: string; value: string }[] = [];
  for (const [k, v] of Object.entries(pairs)) {
    if (typeof v === 'string' && v.startsWith('secret:')) {
      sanitized[k] = v; // already a reference, so leave it
    } else if (v && looksLikeMcpSecretKey(k)) {
      const name = sanitizeSecretName(`mcp_${serverName}_${scope}_${k}`);
      secrets.push({ name, value: v });
      sanitized[k] = `secret:${name}`;
    } else {
      sanitized[k] = v;
    }
  }
  return { sanitized, secrets };
}

/**
 * Register a new MCP server via POST /runtime/mcp/register.
 *
 * Payload (CONTRACT-MCP):
 * {
 *   name, transport: "stdio"|"sse"|"http",
 *   command?, args?, env_vars?,   // stdio only
 *   url?, headers?                // sse/http only
 * }
 *
 * On success, reloads the MCP inventory so the new server appears in the list
 * immediately (the backend hot-reloads on register).
 *
 * @throws ApiError on network failure or backend error.
 */
export async function addMcpServer(input: AddMcpServerInput): Promise<void> {
  if (USE_MOCKS) return;

  const payload: Record<string, unknown> = {
    name: input.name,
    transport: input.transport,
  };

  // BB-18: transparently store secret-looking env/header values and reference
  // them as secret:<name> so registration succeeds without the user manually
  // pre-storing the credential (the raw value never lands in settings.toml).
  const pendingSecrets: { name: string; value: string }[] = [];

  if (input.transport === 'stdio') {
    payload.command = input.command;
    payload.args = input.args;
    const { sanitized, secrets } = extractMcpSecrets(input.name, 'env', input.envVars ?? {});
    pendingSecrets.push(...secrets);
    payload.env_vars = sanitized;
  } else {
    payload.url = input.url;
    if (input.headers && Object.keys(input.headers).length > 0) {
      const { sanitized, secrets } = extractMcpSecrets(input.name, 'header', input.headers);
      pendingSecrets.push(...secrets);
      payload.headers = sanitized;
    }
  }

  // Store every detected secret BEFORE registering so the secret:<name> refs in
  // the payload resolve server-side (the backend verifies cred:<name> exists).
  for (const s of pendingSecrets) {
    await storeSecret(s.name, s.value);
  }

  await apiSend<GatewayMcpRegisterResponse>('POST', '/runtime/mcp/register', payload);

  // Reload inventory so the newly registered server appears (backend hot-reloads).
  await loadIntegrations();
}

// ============================================================
// MCP server lifecycle controls: enable / disable / delete
// ============================================================

/** Shared response shape for enable / disable / delete endpoints. */
interface GatewayMcpOkResponse {
  ok: boolean;
}

/**
 * Enable a registered MCP server.
 *
 * Contract: POST /runtime/mcp/{name}/enable → { "ok": true }
 * On success, reloads the MCP inventory.
 *
 * @throws ApiError on network failure or 404 (unknown server).
 */
export async function enableMcpServer(name: string): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<GatewayMcpOkResponse>('POST', `/runtime/mcp/${encodeURIComponent(name)}/enable`);
  await loadIntegrations();
}

/**
 * Disable a registered MCP server (keeps its registration, just stops routing calls to it).
 *
 * Contract: POST /runtime/mcp/{name}/disable → { "ok": true }
 * On success, reloads the MCP inventory.
 *
 * @throws ApiError on network failure or 404 (unknown server).
 */
export async function disableMcpServer(name: string): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<GatewayMcpOkResponse>('POST', `/runtime/mcp/${encodeURIComponent(name)}/disable`);
  await loadIntegrations();
}

/**
 * Permanently delete a registered MCP server.
 *
 * Contract: DELETE /runtime/mcp/{name} → { "ok": true }
 * On success, reloads the MCP inventory so the row disappears.
 *
 * @throws ApiError on network failure or 404 (unknown server).
 */
export async function deleteMcpServer(name: string): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<GatewayMcpOkResponse>('DELETE', `/runtime/mcp/${encodeURIComponent(name)}`);
  await loadIntegrations();
}
