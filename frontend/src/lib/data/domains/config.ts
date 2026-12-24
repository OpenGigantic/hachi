// ============================================================
// Hachi Web App: config / settings domain
//
// Wires: GET /config, GET /models, PUT /config/provider,
//        POST /config/provider/validate, PUT /config/permissions,
//        PUT /config/memory
//
// Mapping:
//   permissions.tier sandbox  → safety "guarded"
//   permissions.tier guided   → safety "standard"
//   permissions.tier unrestricted → safety "open"
//   provider.kind → provider.name; provider.model → provider.model
//   key always stays "" (never surface secrets)
//   permissions.granted → grantedAccess, allowedFolders, allowedCommands
//   askRules / opTools → keep fixtures (no backing field)
// ============================================================

import { apiGet, apiSend, USE_MOCKS } from '../client';
import { registerLoader } from '../live';
import { dedupe } from '../dedupe';
import { useStore } from '../../store/store';
import { adaptSpendCap } from '../spendCap';
import type { components } from '../schema';
import { loadDailySpend } from './spend';
import type { SafetyLevel, Provider, AskRule, GrantedAccess } from '../types';

type FolderAnswer = components['schemas']['AllowedFolderResponse'];
type CommandAnswer = components['schemas']['AllowedCommandResponse'];

// ---- Local types mirroring the gateway Python dataclasses ----

interface GatewayProviderSettings {
  kind?: string;
  model?: string;
  base_url?: string | null;
  api_key_ref?: string | null;
  api_key_env?: string | null;
}

interface GatewayAskBeforeSettings {
  spend_over_threshold?: boolean;
  network_egress?: boolean;
  delete_files?: boolean;
}

interface GatewayPermissionsSettings {
  /** The tier in force, which can be stricter than the saved one. */
  tier?: 'sandbox' | 'guided' | 'unrestricted';
  tier_notice?: string | null;
  /** What Hachi may use without asking, at the tier in force. */
  granted?: GrantedAccess;
  ask_before?: GatewayAskBeforeSettings;
}

interface GatewayMemorySettings {
  enable_session_history?: boolean;
  enable_semantic_memory?: boolean;
}

interface GatewayLimitsSettings {
  per_task_cap_usd?: number | null;
  daily_cap_usd?: number | null;
}

interface GatewayConfig {
  provider?: GatewayProviderSettings;
  permissions?: GatewayPermissionsSettings;
  memory?: GatewayMemorySettings;
  limits?: GatewayLimitsSettings;
  // other keys exist (meta, agent, capabilities, channels) but are not mapped
  [key: string]: unknown;
}

interface GatewayModel {
  id: string;
  label: string;
  provider: string;
  recommended: boolean;
}

interface ValidateProviderResponse {
  ok: boolean;
  errors: string[];
  warnings: string[];
}

// Module-level model list (not stored in Zustand, which avoids types.ts changes)
let _availableModels: GatewayModel[] = [];

// Tracks whether this domain has ever received real data from the gateway.
// In live mode: until the first successful fetch, seeded fixtures must NOT be
// shown, so on failure we clear the slice instead of leaving them in place.
let _hasEverSucceeded = false;

/** Returns the last fetched model list (empty until loadConfig resolves). */
export function getAvailableModels(): GatewayModel[] {
  return _availableModels;
}

// ---- Adapters ----

/** gateway tier → UI SafetyLevel */
function adaptTier(tier?: string): SafetyLevel {
  if (tier === 'sandbox') return 'guarded';
  if (tier === 'unrestricted') return 'open';
  return 'standard'; // "guided" and fallback
}

/** UI SafetyLevel → gateway tier */
function safetyToTier(level: SafetyLevel): 'sandbox' | 'guided' | 'unrestricted' {
  if (level === 'guarded') return 'sandbox';
  if (level === 'open') return 'unrestricted';
  return 'guided'; // "standard"
}

// "Ask before…" rules. The gateway stores booleans keyed by rule id
// (permissions.ask_before); the human-readable labels live here on the client.
// Order here is the display order in Settings → Permissions & safety.
const ASK_RULE_LABELS: { id: keyof GatewayAskBeforeSettings; label: string }[] = [
  { id: 'spend_over_threshold', label: 'Before spending over the per-task cap on one task' },
  { id: 'network_egress', label: 'Before sending anything outside your machine' },
  { id: 'delete_files', label: 'Before deleting files' },
];

/** gateway permissions.ask_before → UI AskRule[] (defaults to "on" when absent) */
function adaptAskRules(raw?: GatewayAskBeforeSettings): AskRule[] {
  return ASK_RULE_LABELS.map(({ id, label }) => ({
    id,
    label,
    on: raw?.[id] ?? true,
  }));
}

/** gateway provider → UI Provider (never surface secrets) */
function adaptProvider(raw?: GatewayProviderSettings): Provider {
  return {
    name: raw?.kind ?? 'anthropic',
    model: raw?.model ?? 'claude-haiku-5-5',
    key: '', // intentionally blank: never expose secrets to the browser
  };
}

/** Show the folders and commands that are granted now, if the gateway named them. */
function showGranted(granted: GrantedAccess | null | undefined): void {
  if (!granted) return;
  useStore.getState().hydrate({
    grantedAccess: granted,
    allowedFolders: granted.folders,
    allowedCommands: granted.commands,
  });
}

// ---- Loader ----

/**
 * Load effective config + models from the gateway and hydrate the store.
 * Never throws. On error: setReconnecting(true) and leave existing fixtures.
 */
export async function loadConfig(): Promise<void> {
  return dedupe('config', _loadConfigImpl);
}

/**
 * Return the gateway's message when it can't use the settings file, or null for any
 * other error. It names the file and the key to fix (BB-373).
 */
export function settingsRefusal(err: unknown): string | null {
  const isRefusal = err instanceof Error && 'code' in err && err.code === 'invalid_settings';
  return isRefusal ? err.message : null;
}

/**
 * Say why a change of what Hachi may do failed.
 *
 * The gateway also answers with an error when the change is saved but an open chat didn't take
 * it over (BB-758). So its own words are shown, and the page reads again what is saved.
 */
async function reportAccessFailure(err: unknown, otherwise: string): Promise<void> {
  const code = err instanceof Error && 'code' in err ? err.code : undefined;
  const isAnswer = typeof code === 'string' && code !== 'network_error';
  const message = isAnswer && err instanceof Error ? err.message : otherwise;
  useStore.getState().showToast(message, 'blocked');
  if (code === 'service_unavailable') await loadConfig();
}

async function _loadConfigImpl(): Promise<void> {
  if (USE_MOCKS) {
    // In mock mode, fixtures are already seeded, so just mark config as loaded.
    useStore.getState().hydrate({ configLoaded: true });
    return;
  }

  // BB-15: /config and /models are fetched INDEPENDENTLY. /config is the source
  // of truth for the safety tier, provider, and caps and is a cheap local read
  // (~12ms). /models makes a LIVE external provider round-trip (measured ~1.6s)
  // and is flaky: a rate-limit, expired key, network blip, or a fetch aborted
  // on navigation will reject it. Previously both were in one Promise.all and a
  // /models failure dropped into the catch below, which reset safety to
  // "standard", silently reverting the user's permission tier even though
  // /config had the correct value. Decoupling them means a /models failure can
  // only degrade the model dropdown, never the permission tier.
  try {
    const rawConfig = await apiGet<GatewayConfig>('/config');

    // Map config → store slice
    const safety = adaptTier(rawConfig?.permissions?.tier);
    const askRules = adaptAskRules(rawConfig?.permissions?.ask_before);
    const provider = adaptProvider(rawConfig?.provider);

    // `budget` is the denominator in the sidebar and in Settings. Keep it in
    // lockstep with the saved daily cap so the value survives a refresh.
    const dailyCap = adaptSpendCap(rawConfig?.limits?.daily_cap_usd);
    useStore.getState().hydrate({
      safety,
      safetyNotice: rawConfig?.permissions?.tier_notice ?? null,
      askRules,
      provider,
      taskCap: adaptSpendCap(rawConfig?.limits?.per_task_cap_usd),
      dailyCap,
      budget: dailyCap,
      configLoaded: true,
      settingsProblem: null,
    });
    showGranted(rawConfig?.permissions?.granted);

    _hasEverSucceeded = true;
  } catch (err) {
    const refusal = settingsRefusal(err);
    if (refusal) {
      useStore.getState().showToast(refusal, 'blocked');
      useStore.getState().hydrate({ settingsProblem: refusal });
    }
    if (!_hasEverSucceeded) {
      // First-load failure: reset to safe defaults so we never present
      // the fixture provider/safety config as if it were real gateway data.
      useStore.getState().hydrate({
        safety: 'standard',
        safetyNotice: "Hachi's settings didn't load, so the safety level in force is unknown.",
        provider: { name: 'anthropic', model: 'claude-haiku-5-5', key: '' },
        configLoaded: true,
      });
    }
    // Reconnecting flag is now managed centrally by client.ts via the
    // registered callback, so no per-domain setReconnecting calls needed here.
  }

  // Restore today's real accumulated spend from the daily ledger so the spend
  // bar reflects the correct value on every page load. Independent of /config
  // and /models: its own failure must not touch safety.
  try {
    await loadDailySpend();
  } catch {
    /* spend ledger unavailable: the bar degrades, the tier does not */
  }

  // Model list powers ONLY the provider/model dropdown. Fetched last and on its
  // own so its (slow, external) failure leaves every config-derived value intact.
  try {
    const rawModels = await apiGet<GatewayModel[]>('/models');
    _availableModels = Array.isArray(rawModels) ? rawModels : [];
  } catch {
    /* keep the previous model list; the dropdown degrades, not the tier */
  }
}

// Self-register so bootstrapLiveData() picks this up on app mount
registerLoader('config', loadConfig);

// ---- Mutation wrappers ----

/**
 * Update the safety level optimistically, then persist to the gateway.
 * On success, re-reads config from gateway so the store reflects the persisted
 * value (guards against a concurrent loadConfig() overwriting with stale data).
 * On failure, rolls back the optimistic update and shows a toast. The error
 * was previously swallowed silently, causing Open to revert to Standard on the
 * next page load because settings.toml was never updated.
 */
export async function setSafetyLive(level: SafetyLevel): Promise<void> {
  const previous = useStore.getState().safety;
  useStore.getState().setSafety(level);
  if (USE_MOCKS) {
    useStore.getState().showToast('Safety level updated', 'success');
    return;
  }
  try {
    await apiSend<GatewayConfig>('PUT', '/config/permissions', {
      permissions: { tier: safetyToTier(level) },
    });
    // Re-read config to confirm the write landed and clear any stale dedupe
    // result from a concurrent loadConfig() that ran before the PUT committed.
    await loadConfig();
    if (useStore.getState().safety === level) {
      useStore.getState().showToast('Safety level updated', 'success');
    } else {
      useStore.getState().showToast('Saved, but a stricter safety level still applies.', 'blocked');
    }
  } catch (err) {
    useStore.getState().setSafety(previous);
    await reportAccessFailure(err, 'Permissions not saved. Check that Hachi is running.');
  }
}

/**
 * Toggle an "Ask before…" rule optimistically, then persist to the gateway.
 * The rule id IS the gateway ask_before key (see ASK_RULE_LABELS), so we send
 * only the single changed flag. Persisted to settings.toml so it survives reload.
 */
export async function setAskRuleLive(id: string, on: boolean): Promise<void> {
  const previousRules = useStore.getState().askRules;
  // Optimistic update: flip just this rule in the store.
  useStore.getState().hydrate({
    askRules: previousRules.map((r) => (r.id === id ? { ...r, on } : r)),
  });
  const ruleLabel = ASK_RULE_LABELS.find((r) => r.id === id)?.label ?? 'rule';
  if (USE_MOCKS) {
    useStore.getState().showToast(`"${ruleLabel}" updated`, 'success');
    return;
  }
  try {
    await apiSend<GatewayConfig>('PUT', '/config/permissions', {
      permissions: { ask_before: { [id]: on } },
    });
    useStore.getState().showToast(`"${ruleLabel}" updated`, 'success');
  } catch (err) {
    // Roll back the optimistic flip, because a silently-failed write must not look saved.
    useStore.getState().hydrate({ askRules: previousRules });
    const message =
      settingsRefusal(err) ?? `Could not update "${ruleLabel}". Check that Hachi is running.`;
    useStore.getState().showToast(message, 'blocked');
  }
}

/**
 * Update the provider optimistically, then persist to the gateway.
 * Patch is a partial Provider (UI shape); we send only the diff.
 */
export async function setProviderLive(patch: Partial<Provider>): Promise<void> {
  // Optimistic update
  useStore.getState().setProvider(patch);
  if (USE_MOCKS) return;
  try {
    // Map UI fields → gateway fields (never send key; it's always "")
    const gwPatch: Partial<GatewayProviderSettings> = {};
    if (patch.name !== undefined) gwPatch.kind = patch.name;
    if (patch.model !== undefined) gwPatch.model = patch.model;
    await apiSend<GatewayConfig>('PUT', '/config/provider', {
      provider: gwPatch,
    });
  } catch {
    // Network errors surface the reconnecting banner via client.ts callback.
  }
}

/**
 * Save one spend cap via PUT /config/limits, or clear it when `usd` is null.
 *
 * Sends only the cap that changed: the gateway keeps a cap it isn't sent and
 * clears one it is sent as 0. Shows the new cap at once, then reads back what the
 * gateway stored. A failed save puts the previous cap back, because a cap that was
 * never saved protects nobody (BB-349).
 */
export async function setSpendCapLive(
  cap: 'taskCap' | 'dailyCap',
  usd: number | null,
): Promise<void> {
  const store = useStore.getState();
  const showCap = cap === 'taskCap' ? store.setTaskCap : store.setDailyCap;
  const previous = store[cap];
  showCap(usd);
  if (!USE_MOCKS) {
    const saved = usd ?? 0;
    const body: components['schemas']['LimitsRequest'] =
      cap === 'taskCap' ? { per_task_cap_usd: saved } : { daily_cap_usd: saved };
    try {
      await apiSend('PUT', '/config/limits', body);
    } catch (err) {
      showCap(previous);
      store.showToast(settingsRefusal(err) ?? 'Could not save limits. Try again', 'blocked');
      return;
    }
    await loadDailySpend();
  }
  store.showToast('Spend limits saved', 'success');
}

/**
 * Validate a proposed provider config without persisting.
 * Returns { ok, errors, warnings }, or a failed-safe fallback on error.
 */
export async function validateProvider(
  patch: Partial<Provider>,
): Promise<ValidateProviderResponse> {
  if (USE_MOCKS) return { ok: true, errors: [], warnings: [] };
  try {
    const gwPatch: Partial<GatewayProviderSettings> = {};
    if (patch.name !== undefined) gwPatch.kind = patch.name;
    if (patch.model !== undefined) gwPatch.model = patch.model;
    return await apiSend<ValidateProviderResponse>('POST', '/config/provider/validate', {
      provider: gwPatch,
    });
  } catch {
    // Network errors surface the reconnecting banner via client.ts callback.
    return { ok: false, errors: ['Could not reach gateway'], warnings: [] };
  }
}

/**
 * Add an allowed folder path and persist to the gateway.
 * Only adds to the UI list on 2xx; shows an error toast on failure.
 * In mock mode, delegates directly to the store action (no network call).
 */
export async function addFolderLive(path: string): Promise<void> {
  const { addFolderWithPath } = useStore.getState();
  if (USE_MOCKS) {
    addFolderWithPath(path);
    return;
  }
  try {
    const answer = await apiSend<FolderAnswer>('POST', '/config/permissions/folders', { path });
    addFolderWithPath(path);
    showGranted(answer?.granted);
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : 'Failed to add folder. Try again.';
    await reportAccessFailure(err, message);
  }
}

/**
 * Add an allowed command and persist to the gateway.
 * Only adds to the UI list on 2xx; shows an error toast on failure.
 * In mock mode, delegates directly to the store action (no network call).
 */
export async function addCommandLive(command: string): Promise<void> {
  const { addCommandWithText } = useStore.getState();
  if (USE_MOCKS) {
    addCommandWithText(command);
    return;
  }
  try {
    const answer = await apiSend<CommandAnswer>('POST', '/config/permissions/commands', {
      command,
    });
    addCommandWithText(command);
    showGranted(answer?.granted);
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : 'Failed to add command. Try again.';
    await reportAccessFailure(err, message);
  }
}

/**
 * Remove an allowed folder path and persist to the gateway.
 * Only removes from the UI list on 2xx; shows an error toast on failure.
 */
export async function removeFolderLive(path: string): Promise<void> {
  const { removeFolder, showToast } = useStore.getState();
  if (USE_MOCKS) {
    removeFolder(path);
    return;
  }
  try {
    const answer = await apiSend<FolderAnswer>('DELETE', '/config/permissions/folders', { path });
    // BB-768: the list on the page can be older than the file.
    if (answer?.modified === false) showToast('That folder was not on the list.', 'blocked');
    else removeFolder(path);
    showGranted(answer?.granted);
  } catch (err: unknown) {
    await reportAccessFailure(err, 'Could not update permissions. Check that Hachi is running.');
  }
}

/**
 * Remove an allowed command and persist to the gateway.
 * Only removes from the UI list on 2xx; shows an error toast on failure.
 */
export async function removeCommandLive(command: string): Promise<void> {
  const { removeCommand } = useStore.getState();
  if (USE_MOCKS) {
    removeCommand(command);
    return;
  }
  try {
    const answer = await apiSend<CommandAnswer>('DELETE', '/config/permissions/commands', {
      command,
    });
    removeCommand(command);
    showGranted(answer?.granted);
  } catch (err: unknown) {
    await reportAccessFailure(err, 'Could not update permissions. Check that Hachi is running.');
  }
}

/**
 * Toggle an operator tool's enabled state and persist to the gateway.
 * Reads current `on` value, sends PUT with the flipped boolean; only mutates
 * the store on 2xx.
 */
export async function toggleOpToolLive(id: string): Promise<void> {
  const { opTools, toggleOpTool, showToast } = useStore.getState();
  if (USE_MOCKS) {
    toggleOpTool(id);
    return;
  }
  const tool = opTools.find((t) => t.id === id);
  if (!tool) return;
  const enabled = !tool.on;
  try {
    await apiSend<unknown>('PUT', `/capabilities/${id}/enabled`, { enabled });
    toggleOpTool(id);
  } catch {
    showToast('Could not update permissions. Nothing was changed.', 'blocked');
  }
}

/**
 * Toggle memory flags and persist to the gateway.
 */
export async function setMemoryLive(
  patch: Partial<{ enable_session_history: boolean; enable_semantic_memory: boolean }>,
): Promise<void> {
  if (USE_MOCKS) return;
  try {
    await apiSend<GatewayConfig>('PUT', '/config/memory', { memory: patch });
  } catch {
    // Network errors surface the reconnecting banner via client.ts callback.
  }
}
