// Gateway shapes for integrations and the MCP inventory, and the pure functions that turn
// them into UI types.

import type { Integration, McpServer, McpTool } from '../../lib/data/types';
import { EMPTY_VALUE } from '../../lib/ui/format';

// ============================================================
// Raw gateway shapes (mirror Python dicts exactly)
// ============================================================

/**
 * A single credential field descriptor from the connector registry.
 * Returned by GET /integrations so the UI can render the correct form.
 */
export interface CredentialFieldSpec {
  /** Storage key used in the vault (e.g. "telegram_bot_token"). */
  key: string;
  /** Human-readable label for the form field. */
  label: string;
  /** When true the UI should use a password input. */
  secret: boolean;
  /** Example value shown as placeholder text. */
  placeholder: string;
  /** When true the field is not required for configured=true status. */
  optional: boolean;
  /** Short description shown below the field. */
  help_text?: string;
}

/** Raw capability entry from GET /capabilities */
export interface GatewayCapability {
  id: string;
  kind?: string; // always "native_integration", but tolerate omission
  enabled?: boolean;
  configured?: boolean;
  connected?: boolean; // real OAuth token present
  auth_type?: 'oauth2' | 'apikey' | 'none';
  secret_ref?: string | null;
}

/** Raw connector status entry from GET /integrations */
export interface GatewayIntegrationStatus {
  id: string;
  name?: string;
  category?: string;
  auth_type?: 'oauth2' | 'apikey' | 'none';
  configured?: boolean;
  connected?: boolean;
  status?: string;
  credential_fields?: CredentialFieldSpec[];
  /** Where the credential was loaded from (C-CREDSOURCE). */
  source?: 'vault' | 'env' | 'gh' | null;
  /** Whether the local gh CLI is installed and logged in (GitHub only). */
  gh_cli?: { installed: boolean; authenticated: boolean };
  /** True on Tavily when no provider for web search is set up (C-SEARCHFALLBACK). */
  fallback_active?: boolean;
}

/** Raw MCP server entry inside GET /runtime/mcp/inventory */
export interface GatewayMcpServer {
  name?: string;
  status?: string;
  tool_count?: number;
  tools?: string[];
  transport?: string; // "stdio" | "sse" | "http"
  uptime?: string;
  err?: string;
  /** Whether the server is enabled (new field from backend contract). */
  enabled?: boolean;
}

/** Raw response from GET /runtime/mcp/inventory */
export interface GatewayMcpInventory {
  server_count?: number;
  total_tool_count?: number;
  servers?: GatewayMcpServer[];
}

/**
 * McpServer extended with the `enabled` field from the backend inventory contract.
 * The base McpServer type (types.ts) does not carry this field; keep the extension
 * here so types.ts remains a pure UI-shape and this domain owns the transport contract.
 */
export interface McpServerExtended extends McpServer {
  /** Whether the server is currently enabled. Defaults to true when absent. */
  enabled: boolean;
}

// ============================================================
// Extended Integration type with OAuth fields
// ============================================================

/**
 * Integration shape extended with OAuth/auth fields.
 * These are inline types (not touching schema.d.ts).
 */
export interface IntegrationExtended extends Integration {
  auth_type: 'oauth2' | 'apikey' | 'none';
  /** True when a real token is stored for this connector. */
  connected: boolean;
  /** True when the admin has configured client credentials for OAuth, or when
   * all required apikey credential fields are present in the vault / env. */
  configured: boolean;
  /**
   * Field descriptors for apikey connectors.  Empty array for OAuth2 / none connectors.
   * Returned by GET /integrations so the UI can render a dynamic credential form.
   */
  credential_fields: CredentialFieldSpec[];
  /**
   * Where the credential was loaded from (C-CREDSOURCE).
   * "vault" = user saved via credential dialog, "env" = set in env vars,
   * "gh" = the local gh CLI login, null = not yet configured.
   */
  source?: 'vault' | 'env' | 'gh' | null;
  /** Whether the local gh CLI is installed and logged in (GitHub only). */
  gh_cli?: { installed: boolean; authenticated: boolean };
  /** True on Tavily when no provider for web search is set up (C-SEARCHFALLBACK). */
  fallback_active?: boolean;
}

// ============================================================
// Pure adapters: gateway shape → UI types
// ============================================================

/**
 * Derive a human-readable name from a capability id (e.g. "google" → "Google").
 * Handles common compound ids like "google_calendar" → "Google Calendar".
 */
function prettyName(id: string): string {
  return id.replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase());
}

/**
 * Map capability id → short description of what it can do.
 * Falls back to a generic string for unknown ids, because the adapter must never throw.
 */
function capabilityDescription(id: string): string {
  const descriptions: Record<string, string> = {
    google: 'Read Gmail, Calendar, Drive',
    gmail: 'Read and send email',
    google_calendar: 'Read and create calendar events',
    google_drive: 'Read and write Drive files',
    slack: 'Send messages, read channels',
    notion: 'Read and write Notion pages',
    github: 'Browse repos, issues, and PRs; gated writes',
    gitlab: 'Read GitLab projects, files, and MRs',
    linear: 'Create and update issues',
    telegram: 'Send Telegram messages',
    discord: 'Send Discord messages',
    whatsapp: 'Send WhatsApp messages',
    tavily: 'Web search via Tavily',
  };
  return descriptions[id.toLowerCase()] ?? 'Access external service';
}

/**
 * Heuristic: mark a capability as risky when it includes broad or destructive scopes.
 * Keeps it simple: this is a UI hint, not a security gate.
 */
function isRisky(id: string): boolean {
  const riskyIds = new Set(['github', 'google_drive', 'google']);
  return riskyIds.has(id.toLowerCase());
}

/**
 * Derive an icon name from the capability id.
 * Falls back to "plug" so the UI always has something to render.
 */
function iconFromId(id: string): string {
  const icons: Record<string, string> = {
    google: 'google',
    gmail: 'mail',
    google_calendar: 'calendar',
    google_drive: 'folder',
    slack: 'slack',
    notion: 'notion',
    github: 'github',
    gitlab: 'gitlab',
    linear: 'linear',
    telegram: 'telegram',
    discord: 'discord',
    whatsapp: 'whatsapp',
    tavily: 'globe',
  };
  return icons[id.toLowerCase()] ?? 'plug';
}

/**
 * Adapt a raw GatewayCapability → UI IntegrationExtended.
 *
 * Status mapping:
 *   If auth_type === "oauth2": use `connected` field for real token presence.
 *   If auth_type === "apikey": use `configured` field (vault/env creds present).
 *   Otherwise: configured && enabled → "connected", configured && !enabled → "degraded".
 */
export function adaptCapability(raw: GatewayCapability): IntegrationExtended {
  const enabled = Boolean(raw.enabled);
  const configured = Boolean(raw.configured);
  const connected = Boolean(raw.connected);
  const authType: IntegrationExtended['auth_type'] = raw.auth_type ?? 'none';

  let status: Integration['status'];
  if (authType === 'oauth2') {
    status = connected ? 'connected' : 'none';
  } else if (authType === 'apikey') {
    // For apikey connectors, configured = all required creds present.
    status = configured ? 'connected' : 'none';
  } else {
    status = configured && enabled ? 'connected' : configured && !enabled ? 'degraded' : 'none';
  }

  return {
    id: raw.id ?? 'unknown',
    icon: iconFromId(raw.id ?? ''),
    name: prettyName(raw.id ?? 'unknown'),
    can: capabilityDescription(raw.id ?? ''),
    status,
    risky: isRisky(raw.id ?? ''),
    auth_type: authType,
    connected,
    configured,
    credential_fields: [], // capabilities endpoint doesn't return these
  };
}

/**
 * Adapt a raw GatewayIntegrationStatus → UI IntegrationExtended.
 *
 * Used for the GET /integrations response which includes credential_fields.
 */
export function adaptIntegrationStatus(raw: GatewayIntegrationStatus): IntegrationExtended {
  const configured = Boolean(raw.configured);
  const connected = Boolean(raw.connected);
  const authType: IntegrationExtended['auth_type'] = raw.auth_type ?? 'none';

  let status: Integration['status'];
  if (authType === 'oauth2') {
    status = connected ? 'connected' : 'none';
  } else if (authType === 'apikey') {
    status = configured ? 'connected' : 'none';
  } else {
    status = 'none';
  }

  return {
    id: raw.id ?? 'unknown',
    icon: iconFromId(raw.id ?? ''),
    name: raw.name ? prettyName(raw.id ?? raw.name) : prettyName(raw.id ?? 'unknown'),
    can: capabilityDescription(raw.id ?? ''),
    status,
    risky: isRisky(raw.id ?? ''),
    auth_type: authType,
    connected,
    configured,
    credential_fields: Array.isArray(raw.credential_fields) ? raw.credential_fields : [],
    source: raw.source ?? null,
    gh_cli: raw.gh_cli,
    fallback_active: raw.fallback_active ?? false,
  };
}

/**
 * Adapt a raw GatewayMcpServer → UI McpServer.
 * Gateway status values ("connected", "starting", "blocked", etc.) are mapped
 * to the UI's allowed literal union; unknown values fall back to "starting".
 */
export function adaptMcpServer(raw: GatewayMcpServer): McpServerExtended {
  const rawStatus = (raw.status ?? '').toLowerCase();
  const statusMap: Record<string, McpServer['status']> = {
    connected: 'connected',
    ready: 'connected',
    running: 'connected',
    starting: 'starting',
    loading: 'loading',
    initialising: 'loading', // prose: ignore[spelling] (gateway status value)
    initializing: 'loading',
    // BB-16: backend statuses that mean "registered but not running this
    // session". These must NOT fall through to the "starting" default (a
    // misleading orange "starting…" that never resolves). They're idle, not
    // booting. "pending" renders as "needs restart".
    pending_restart: 'pending',
    stopped: 'pending',
    pending: 'pending',
    blocked: 'blocked',
    failed: 'blocked',
    error: 'blocked',
  };
  const status: McpServer['status'] = statusMap[rawStatus] ?? 'starting';

  return {
    name: raw.name ?? 'unknown',
    status,
    tools: raw.tool_count ?? 0,
    transport: raw.transport ?? EMPTY_VALUE,
    uptime: raw.uptime ?? EMPTY_VALUE,
    err: raw.err,
    enabled: raw.enabled ?? true,
  };
}

/**
 * Expand a single GatewayMcpServer's tools array → UI McpTool[].
 * The gateway provides tool names only (no argument schemas), so args is always [].
 */
export function adaptMcpTools(raw: GatewayMcpServer): McpTool[] {
  const serverName = raw.name ?? 'unknown';
  return (raw.tools ?? []).map((toolName) => ({
    name: toolName,
    server: serverName,
    args: [],
  }));
}
