// ============================================================
// Hachi Web App: approvals feature data (approvals + permission audit)
// Wires: GET /approvals, POST /approvals/{request_id}, GET /permissions/audit
// ============================================================

import { invalidate } from '../../lib/data/cache';
import { apiGet, apiSend, USE_MOCKS } from '../../lib/data/client';
import { registerLoader } from '../../lib/data/live';
import type { Approval, AuditEntry, HistoryItem, InContextLeash } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import { EMPTY_VALUE } from '../../lib/ui/format';

// ============================================================
// 1. Raw gateway shapes (mirror Python dicts exactly)
// ============================================================

interface GatewayPendingApproval {
  request_id: string;
  operation?: string;
  tool?: string;
  target?: string;
  reason?: string;
  policy_summary?: string;
}

interface GatewayApprovalsResponse {
  pending: GatewayPendingApproval[];
}

interface GatewayApprovalActionResponse {
  resolved: boolean;
}

interface GatewayPermissionAudit {
  request_id?: string;
  timestamp?: string;
  operation?: string;
  tool?: string;
  target?: string;
  decision?: string;
  reason?: string;
}

// ============================================================
// 2. Stable numeric-id mapping (gateway uses string request_id)
//    Module-level: survives across re-renders, stays stable per session.
// ============================================================

/** gateway request_id string → stable UI numeric id */
const _idByRequestId = new Map<string, number>();
let _idCounter = 1000; // start above fixture ids (1, 2, …)

function stableNumericId(requestId: string): number {
  const existing = _idByRequestId.get(requestId);
  if (existing !== undefined) return existing;
  const n = ++_idCounter;
  _idByRequestId.set(requestId, n);
  return n;
}

/** Inverse lookup: UI numeric id → gateway request_id (for POST URL) */
function requestIdForUiId(uiId: number): string | undefined {
  for (const [rid, nid] of _idByRequestId) {
    if (nid === uiId) return rid;
  }
  return undefined;
}

// ============================================================
// 3. Risk heuristic: derive "low" | "medium" | "high" from operation/tool
// ============================================================

function deriveRisk(operation: string, tool: string): Approval['risk'] {
  const combined = `${operation} ${tool}`.toLowerCase();
  if (/shell|network|delete|rm |exec|subprocess|send_email|post|write_file|trash/.test(combined)) {
    return 'high';
  }
  if (/write|update|patch|modify|create|upload|send/.test(combined)) {
    return 'medium';
  }
  return 'low';
}

// ============================================================
// 4. Icon picker: derive an icon name from the operation/tool string
// ============================================================

function deriveIcon(operation: string, tool: string): string {
  const combined = `${operation} ${tool}`.toLowerCase();
  if (/mail|email|gmail/.test(combined)) return 'mail';
  if (/shell|exec|terminal|command/.test(combined)) return 'terminal';
  if (/file|read|write|patch/.test(combined)) return 'file';
  if (/network|http|fetch|url|api/.test(combined)) return 'globe';
  if (/delete|rm |trash|remove/.test(combined)) return 'trash';
  if (/calendar/.test(combined)) return 'calendar';
  if (/slack|message|chat/.test(combined)) return 'message-square';
  if (/search/.test(combined)) return 'search';
  return 'shield';
}

// ============================================================
// 5. Adapters: gateway shape → UI types (pure, total)
// ============================================================

function adaptApproval(raw: GatewayPendingApproval): Approval {
  const operation = raw.operation ?? 'unknown';
  const tool = raw.tool ?? '';
  const target = raw.target ?? '';

  // The gateway's PermissionRequest model (src/hachi/core/security/_permissions.py) has no
  // expiry/timeout/ttl/expires_at field. The 180 s server-side timeout is enforced
  // via threading.Event.wait() and never communicated to the client. We cannot
  // fabricate a meaningful countdown. expiresAt=0 / totalMs=0 signals "no expiry
  // sent", which the ApprovalCard uses to hide the countdown bar entirely rather
  // than show a misleading 0/0 display.
  return {
    id: stableNumericId(raw.request_id),
    icon: deriveIcon(operation, tool),
    request: `${tool || operation}`,
    why: raw.reason ?? 'Hachi needs this to continue',
    action: `${tool || operation} → ${target}`,
    op: operation,
    policy: raw.policy_summary ?? 'asks first',
    touches: target ? [target] : [],
    risk: deriveRisk(operation, tool),
    scope: operation,
    expiresAt: 0, // no server-sent expiry, so the countdown bar is hidden (see comment above)
    totalMs: 0,
  };
}

const DECISION_LABELS: Record<string, AuditEntry['decision']> = {
  approve: 'allowed',
  allow_once: 'allowed once',
  deny: 'declined',
};

function adaptAuditEntry(raw: GatewayPermissionAudit): AuditEntry {
  const decision = raw.decision ?? 'automatic';
  return {
    ts: raw.timestamp ? new Date(raw.timestamp).toLocaleTimeString('en-GB') : EMPTY_VALUE,
    op: raw.operation ?? raw.tool ?? 'unknown',
    target: raw.target ?? '',
    policy: raw.reason ?? raw.operation ?? '',
    decision: DECISION_LABELS[decision] ?? decision,
  };
}

/** Read the decision about a request, or nothing from an entry that only asks. */
function adaptDecision(raw: GatewayPermissionAudit): HistoryItem[] {
  if (!raw.request_id || !raw.timestamp || raw.decision === 'requested') return [];
  const { decision } = adaptAuditEntry(raw);
  const isDeclined = decision === 'declined';
  return [
    {
      id: stableNumericId(raw.request_id),
      icon: isDeclined ? 'x' : 'circle-check',
      request: raw.tool || raw.operation || 'unknown',
      decision: decision === 'allowed' ? 'always allowed' : decision,
      when: '',
      ts: Date.parse(raw.timestamp),
      color: isDeclined ? 'var(--hachi-danger)' : 'var(--hachi-success)',
    },
  ];
}

/** Put the gateway's decisions together with those of this page that it doesn't have. */
function mergeHistory(audit: GatewayPermissionAudit[], shown: HistoryItem[]): HistoryItem[] {
  const recorded = audit.flatMap(adaptDecision);
  const ids = new Set(recorded.map((item) => item.id));
  const own = shown.filter((item) => !ids.has(item.id));
  return [...own, ...recorded].sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
}

// ============================================================
// 6. Loader: fetch both endpoints → hydrate → never throw
// ============================================================

// Tracks whether this domain has ever received real data from the gateway.
// In live mode: until the first successful fetch, fixtures must NOT be shown,
// so on failure we clear the slice instead of leaving seeded fixtures in place.
let _hasEverSucceeded = false;

export async function loadApprovals(): Promise<void> {
  if (USE_MOCKS) {
    // Keep the seeded fixtures, but mark the screen loaded as the live path does (BB-197).
    useStore.getState().setLoaded('approvals');
    return;
  }

  try {
    const [approvalsRes, auditRes] = await Promise.all([
      apiGet<GatewayApprovalsResponse>('/approvals'),
      apiGet<GatewayPermissionAudit[]>('/permissions/audit', { limit: 50 }),
    ]);

    const approvals: Approval[] = (approvalsRes.pending ?? []).map(adaptApproval);
    const audit = Array.isArray(auditRes) ? auditRes : [];
    const auditLog: AuditEntry[] = audit.map(adaptAuditEntry).reverse();
    const history = mergeHistory(audit, useStore.getState().history);

    useStore.getState().hydrate({ approvals, auditLog, history });
    _hasEverSucceeded = true;
  } catch {
    if (!_hasEverSucceeded) {
      // First-load failure: clear fixtures so we never show fabricated data as real.
      useStore.getState().hydrate({ approvals: [], auditLog: [] });
    }
    // Reconnecting flag is now managed centrally by client.ts via the
    // registered callback, so no per-domain setReconnecting calls needed here.
  } finally {
    useStore.getState().setLoaded('approvals');
  }
}

// Self-register on import so bootstrapLiveData() picks it up
registerLoader('approvals', loadApprovals);

// ============================================================
// 7. Mutation wrappers
//    Each does the optimistic store update first, then POSTs to gateway.
//    The optimistic update is unconditional; gateway call is skipped on mocks.
// ============================================================

async function postDecision(
  uiId: number,
  action: 'approve' | 'deny' | 'allow_once',
  rationale?: string,
): Promise<void> {
  if (!USE_MOCKS) {
    const requestId = requestIdForUiId(uiId);
    if (requestId) {
      try {
        await apiSend<GatewayApprovalActionResponse>('POST', `/approvals/${requestId}`, {
          action,
          rationale: rationale ?? '',
        });
      } catch {
        // Network errors are surfaced centrally via client.ts reconnect callback.
      }
    }
    // If requestId is unknown (e.g. fixture item), skip the POST. The
    // store action has already updated the UI optimistically.
  }
  // Mark the approvals domain stale so a revisit to /approvals refetches
  // the updated pending list rather than showing the now-stale snapshot.
  invalidate('approvals');
}

/**
 * Allow the request once (maps to "allow_once" on the gateway).
 * Optimistic: calls store.allowApproval immediately.
 */
export async function approve(id: number): Promise<void> {
  useStore.getState().allowApproval(id);
  await postDecision(id, 'allow_once');
}

/**
 * Always allow this operation (maps to "approve" on the gateway).
 * Optimistic: calls store.alwaysApproval immediately.
 */
export async function allowAlways(id: number): Promise<void> {
  useStore.getState().alwaysApproval(id);
  await postDecision(id, 'approve');
}

/**
 * Decline the request (maps to "deny" on the gateway).
 * Optimistic: calls store.declineApproval immediately.
 */
export async function decline(id: number, reason?: string): Promise<void> {
  useStore.getState().declineApproval(id, reason);
  await postDecision(id, 'deny', reason);
}

/**
 * Decline all pending requests.
 * Optimistic: calls store.declineAll immediately, then fires individual POSTs.
 */
export async function declineAll(): Promise<void> {
  // Snapshot the current ids before the store action clears them
  const ids = useStore.getState().approvals.map((a) => a.id);
  useStore.getState().declineAll();
  // Fire individual denies in parallel; failures are soft (reconnecting flag)
  await Promise.allSettled(ids.map((id) => postDecision(id, 'deny')));
}

// ============================================================
// 8. In-context leash
//    The chat shows a request as soon as "permission.requested" arrives. The
//    event carries the same fields as an entry of GET /approvals.
// ============================================================

/**
 * Read the request in a "permission.requested" event, or null if the event has no
 * request_id to answer. Pass the `id` it returns to `approve` or `decline`.
 */
export function approvalFromEvent(payload: Record<string, unknown>): Approval | null {
  const text = (key: string) => {
    const value = payload[key];
    return typeof value === 'string' && value ? value : undefined;
  };
  const requestId = text('request_id');
  if (!requestId) return null;
  return adaptApproval({
    request_id: requestId,
    operation: text('operation'),
    tool: text('tool'),
    target: text('target'),
    reason: text('reason'),
    policy_summary: text('policy_summary'),
  });
}

/** Show the request in a "permission.requested" event under a chat message, and return it. */
export function openLeash(payload: Record<string, unknown>, msgId: number): InContextLeash | null {
  const approval = approvalFromEvent(payload);
  if (!approval) return null;
  const { id: approvalId, request, action, why } = approval;
  const inContext = { msgId, approvalId, request, action, why };
  useStore.getState().hydrate({ inContext });
  return inContext;
}

/** Close the chat's request if a "permission.decided" event says it was answered or timed out. */
export function closeDecidedLeash(payload: Record<string, unknown>): void {
  const { inContext, hydrate } = useStore.getState();
  if (inContext?.approvalId === approvalFromEvent(payload)?.id) hydrate({ inContext: null });
}

// ============================================================
// 9. Real-time Leash sync
//    chat.ts calls loadApprovals() on the SSE `permission.requested` and
//    `permission.decided` events so the Leash screen mirrors the authoritative
//    /approvals registry (real request_ids → cards remain approvable). No
//    synthetic-id entries are created. The /approvals registry is authoritative,
//    which keeps the approve/deny POST (/approvals/{request_id}) working.
// ============================================================
