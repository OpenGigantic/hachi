// Loader and account actions for the Integrations screen:
//   GET /integrations (or /capabilities) and GET /runtime/mcp/inventory
//   PUT /capabilities/{id}/enabled → connect/disconnect toggle (apikey/"none" connectors)
//   POST /integrations/{id}/oauth/start → { authorization_url } (OAuth2 connectors)
//   POST /integrations/{id}/disconnect → disconnect OAuth token
//   POST/DELETE /integrations/{id}/credentials, POST /integrations/{id}/credentials/test
// MCP server calls are in mcpData.ts.

import { apiGet, apiSend, USE_MOCKS } from '../../lib/data/client';
import { registerLoader } from '../../lib/data/live';
import type { Integration, McpServer, McpTool } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import {
  adaptCapability,
  adaptIntegrationStatus,
  adaptMcpServer,
  adaptMcpTools,
  type CredentialFieldSpec,
  type GatewayCapability,
  type GatewayIntegrationStatus,
  type GatewayMcpInventory,
  type GatewayMcpServer,
} from './adapters';
import { useIntegrationsStore } from './store';

/** Response from POST /integrations/{id}/oauth/start */
interface GatewayOAuthStartResponse {
  authorization_url: string;
  message?: string;
}

/** Response from POST /integrations/{id}/disconnect */
interface GatewayDisconnectResponse {
  id: string;
  connected: boolean;
  message?: string;
}

/** Response from POST/DELETE /integrations/{id}/credentials */
interface GatewayCredentialResponse extends GatewayIntegrationStatus {
  id: string;
}

// ============================================================
// Loader: fetch → adapt → hydrate (NEVER throws)
// ============================================================

// Tracks whether this domain has ever received real data from the gateway.
let _hasEverSucceeded = false;

/**
 * Load native integrations and MCP inventory, then hydrate the store.
 *
 * Strategy:
 *   1. Try GET /integrations (connector registry, includes credential_fields).
 *      Falls back to GET /capabilities (legacy, no credential_fields) if that
 *      endpoint is unavailable (older gateway versions).
 *   2. GET /runtime/mcp/inventory for MCP server list.
 */
export async function loadIntegrations(): Promise<void> {
  if (USE_MOCKS) {
    // Keep the seeded fixtures, but mark the screen loaded as the live path does (BB-197).
    useStore.getState().setLoaded('integrations');
    return;
  }

  const { hydrate } = useStore.getState();

  try {
    const [integrationStatuses, mcpInventory] = await Promise.all([
      // Prefer /integrations (has credential_fields); fall back to /capabilities.
      apiGet<(GatewayIntegrationStatus | GatewayCapability)[]>('/integrations').catch(() =>
        apiGet<GatewayCapability[]>('/capabilities'),
      ),
      apiGet<GatewayMcpInventory>('/runtime/mcp/inventory'),
    ]);

    const rawStatuses = Array.isArray(integrationStatuses) ? integrationStatuses : [];
    // Prefer adaptIntegrationStatus (has credential_fields awareness).
    const integrations: Integration[] = rawStatuses.map((raw) =>
      'credential_fields' in raw ? adaptIntegrationStatus(raw) : adaptCapability(raw),
    );

    const rawServers: GatewayMcpServer[] = mcpInventory?.servers ?? [];
    const mcpServers: McpServer[] = rawServers.map(adaptMcpServer);
    const mcpTools: McpTool[] = rawServers.flatMap(adaptMcpTools);

    hydrate({ integrations, mcpServers, mcpTools });
    _hasEverSucceeded = true;
  } catch {
    if (!_hasEverSucceeded) {
      hydrate({ integrations: [], mcpServers: [], mcpTools: [] });
    }
  } finally {
    useStore.getState().setLoaded('integrations');
  }
}

// Self-register so bootstrapLiveData() picks this loader up automatically.
registerLoader('integrations', loadIntegrations);

// ============================================================
// Mutation wrappers: OAuth connect / disconnect
// ============================================================

/**
 * Start an OAuth2 flow for the given connector.
 *
 * Contract (CONTRACT-OAUTH):
 *   POST /integrations/{id}/oauth/start → { authorization_url: string }
 *   May return 400/409 with { message } if client credentials aren't configured.
 *
 * Opens `authorization_url` in a popup window, waits for the popup to signal
 * completion (via a postMessage from the callback page, or popup close), then
 * re-runs the integrations loader to refresh real status from the gateway.
 *
 * @throws Error if the backend returns 400/409 (not configured) or on network error.
 */
export async function startIntegrationOAuth(id: string): Promise<void> {
  if (USE_MOCKS) return;

  const { authorization_url } = await apiSend<GatewayOAuthStartResponse>(
    'POST',
    `/integrations/${id}/oauth/start`,
  );

  await new Promise<void>((resolve, reject) => {
    // Open the OAuth provider page in a 600×700 popup.
    const width = 600;
    const height = 700;
    const left = Math.round(window.screenX + (window.outerWidth - width) / 2);
    const top = Math.round(window.screenY + (window.outerHeight - height) / 2);
    const popup = window.open(
      authorization_url,
      `hachi_oauth_${id}`,
      `width=${width},height=${height},left=${left},top=${top},toolbar=no,menubar=no`,
    );

    if (!popup) {
      reject(new Error('Popup was blocked. Allow popups for this site and try again.'));
      return;
    }

    // Capture as non-null reference so closures below can use it safely.
    const openedPopup: Window = popup;

    // Listen for a postMessage from the callback page (backend renders a tiny
    // HTML page that calls window.opener.postMessage({ type: "hachi_oauth_done" }, ...)).
    // SECURITY: reject any message whose origin differs from this app's own origin
    // so a malicious third-party popup cannot spoof the "hachi_oauth_done" signal.
    function onMessage(ev: MessageEvent) {
      if (
        ev.origin !== window.location.origin ||
        ev.source !== openedPopup ||
        !ev.data ||
        typeof ev.data !== 'object' ||
        !('type' in ev.data) ||
        ev.data.type !== 'hachi_oauth_done'
      ) {
        return;
      }
      cleanup();
      openedPopup.close();
      resolve();
    }

    // Fallback: poll for popup close (handles cases where the callback page
    // doesn't postMessage back, e.g. same-origin redirects).
    let pollInterval: ReturnType<typeof setInterval> | null = null;
    pollInterval = setInterval(() => {
      if (openedPopup.closed) {
        cleanup();
        resolve();
      }
    }, 500);

    function cleanup() {
      window.removeEventListener('message', onMessage);
      if (pollInterval !== null) clearInterval(pollInterval);
    }

    window.addEventListener('message', onMessage);
  });

  // Refresh the integrations list so the new connected=true status shows.
  await loadIntegrations();
}

/**
 * Submit apikey credentials for a connector.
 *
 * Contract (CONTRACT-APIKEY-CREDS):
 *   POST /integrations/{id}/credentials
 *   Body: { fields: { [key]: value } }
 *   Response: updated connector status with configured/connected flags.
 *
 * On success, reloads the integrations list.
 *
 * @throws ApiError on network failure or backend validation error.
 */
export async function submitCredentials(id: string, fields: Record<string, string>): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<GatewayCredentialResponse>('POST', `/integrations/${id}/credentials`, { fields });
  await loadIntegrations();
}

/**
 * Clear stored apikey credentials for a connector.
 *
 * Contract (CONTRACT-APIKEY-CREDS):
 *   DELETE /integrations/{id}/credentials
 *   Response: updated connector status with configured=false.
 *
 * On success, reloads the integrations list.
 *
 * @throws ApiError on network failure or backend error.
 */
export async function clearCredentials(id: string): Promise<void> {
  if (USE_MOCKS) return;
  await apiSend<GatewayCredentialResponse>('DELETE', `/integrations/${id}/credentials`);
  await loadIntegrations();
}

/** Show the connected state at once, before the gateway confirms it. */
function markConnected(id: string): void {
  const { integrations, hydrate, showToast } = useStore.getState();
  hydrate({
    integrations: integrations.map((i) => {
      if (i.id !== id || i.status === 'connected') return i;
      if (i.status === 'degraded') {
        return {
          ...i,
          status: 'connected',
          risky: false,
          can: i.can.replace(' · broad access', ''),
        };
      }
      return {
        ...i,
        status: 'connected',
        can: i.name === 'Notion' ? 'read & update pages' : i.can,
      };
    }),
  });
  showToast('Connected. Hachi can reach it now', 'success');
}

/** Show the disconnected state at once, before the gateway confirms it. */
function markDisconnected(id: string): void {
  const { integrations, hydrate, showToast } = useStore.getState();
  hydrate({
    integrations: integrations.map((i) =>
      i.id === id ? { ...i, status: 'none', can: 'not connected', risky: false } : i,
    ),
  });
  showToast('Disconnected', 'success');
}

/**
 * "Connect" an integration.
 *
 * - For oauth2 connectors: calls startIntegrationOAuth().
 * - For apikey connectors WITH credential_fields: caller should open a CredentialDialog
 *   (this function signals that by returning "needs_credentials"). The integration list
 *   item in the store carries the credential_fields schema.
 * - For apikey/"none" connectors without credential_fields: calls PUT /capabilities/{id}/enabled
 *   with { enabled: true } (optimistic update).
 *
 * Returns false if already in-flight (prevents double-click duplicates).
 * Returns "needs_credentials" when the connector needs a credential dialog.
 */
export async function connectIntegration(
  id: string,
  authType?: 'oauth2' | 'apikey' | 'none',
  credentialFields?: CredentialFieldSpec[],
): Promise<boolean | 'needs_credentials'> {
  if (useIntegrationsStore.getState().connectStatus[id] === 'loading') return false;

  if (USE_MOCKS) {
    markConnected(id);
    return true;
  }

  // Apikey connectors with declared credential fields need a credential dialog.
  // Signal the caller to open the dialog instead of making a network call here.
  if (authType === 'apikey' && credentialFields && credentialFields.length > 0) {
    return 'needs_credentials';
  }

  useIntegrationsStore.getState().setConnectStatus(id, 'loading');

  try {
    if (authType === 'oauth2') {
      await startIntegrationOAuth(id);
    } else {
      markConnected(id);
      await apiSend<{ id: string; enabled: boolean; configured: boolean }>(
        'PUT',
        `/capabilities/${id}/enabled`,
        { enabled: true },
      );
      await loadIntegrations();
    }
    useIntegrationsStore.getState().setConnectStatus(id, 'idle');
    return true;
  } catch {
    useIntegrationsStore.getState().setConnectStatus(id, 'error');
    return false;
  }
}

/**
 * "Disconnect" an integration.
 *
 * - For oauth2 connectors: calls POST /integrations/{id}/disconnect to remove the token.
 * - For apikey connectors WITH credential_fields: calls DELETE /integrations/{id}/credentials.
 * - For apikey/"none" connectors without credential_fields: calls
 *   PUT /capabilities/{id}/enabled with { enabled: false }.
 *
 * Returns false if already in-flight.
 */
export async function disconnectIntegration(
  id: string,
  authType?: 'oauth2' | 'apikey' | 'none',
  credentialFields?: CredentialFieldSpec[],
): Promise<boolean> {
  if (useIntegrationsStore.getState().disconnectStatus[id] === 'loading') return false;

  if (USE_MOCKS) {
    markDisconnected(id);
    return true;
  }

  useIntegrationsStore.getState().setDisconnectStatus(id, 'loading');

  try {
    if (authType === 'oauth2') {
      await apiSend<GatewayDisconnectResponse>('POST', `/integrations/${id}/disconnect`);
      await loadIntegrations();
    } else if (authType === 'apikey' && credentialFields && credentialFields.length > 0) {
      await clearCredentials(id); // calls DELETE /integrations/{id}/credentials + reload
    } else {
      markDisconnected(id);
      await apiSend<{ id: string; enabled: boolean; configured: boolean }>(
        'PUT',
        `/capabilities/${id}/enabled`,
        { enabled: false },
      );
      await loadIntegrations();
    }
    useIntegrationsStore.getState().setDisconnectStatus(id, 'idle');
    return true;
  } catch {
    useIntegrationsStore.getState().setDisconnectStatus(id, 'error');
    return false;
  }
}

/** Response from POST /integrations/{id}/credentials/test (C-CREDTEST). */
export interface CredentialTestResult {
  ok: boolean;
  message: string;
}

/**
 * Test stored credentials for an apikey connector without saving them.
 *
 * Contract (C-CREDTEST):
 *   POST /integrations/{id}/credentials/test → { ok: boolean, message: string }
 *
 * Degrades gracefully on 404 (endpoint not yet deployed): returns null so the
 * caller can hide/disable the test button.
 *
 * @throws ApiError on other network/server errors (caller should show the message).
 */
export async function testCredentials(id: string): Promise<CredentialTestResult | null> {
  if (USE_MOCKS) return { ok: true, message: 'Mock: credentials look good' };
  try {
    return await apiSend<CredentialTestResult>('POST', `/integrations/${id}/credentials/test`);
  } catch (err) {
    // 404 → endpoint not deployed yet → signal "not available"
    if (typeof err === 'object' && err !== null && 'status' in err && err.status === 404) {
      return null;
    }
    throw err;
  }
}
