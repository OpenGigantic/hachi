// ============================================================
// Hachi Web App: Memory domain loader
//
// Endpoints:
//   GET  /memory              → GatewayMemory → memGroups, blocked, proposed
//   GET  /memory/recall       → GatewayRecallHit[] → recall
//   POST /memory/facts        → add a fact; body: { group, text }; returns { id }
//   DELETE /memory/facts/{id} → delete the fact that an edit replaced; returns { ok }
//
// features/memory/data.ts deletes a fact for good and reads where it came from.
// Edits use two requests. Confirm the replacement before removing the original.
// ============================================================

import { apiGet, apiSend, USE_MOCKS } from '../client';
import { registerLoader } from '../live';
import { invalidate } from '../cache';
import { useStore } from '../../store/store';
import type { MemGroup, BlockedItem, ProposedChange, RecallHit } from '../types';

// ---- Gateway shapes ----

interface GatewayFact {
  id?: string;
  text?: string;
  source?: string;
}

interface GatewayMemGroup {
  id?: string;
  title?: string;
  facts?: GatewayFact[];
}

interface GatewayBlockedItem {
  id?: string;
  text?: string;
  reason?: string;
}

interface GatewayProposedChange {
  from?: string;
  to?: string;
}

interface GatewayMemory {
  groups?: GatewayMemGroup[];
  blocked?: GatewayBlockedItem[];
  proposed?: GatewayProposedChange | null;
}

interface GatewayRecallHit {
  fact?: string;
  score?: string | number;
  src?: string;
}

// ---- Pure adapters ----

function adaptFact(raw: GatewayFact): MemGroup['facts'][number] {
  return {
    id: raw.id ?? '',
    text: raw.text ?? '',
    source: raw.source ?? '',
  };
}

function adaptMemGroup(raw: GatewayMemGroup): MemGroup {
  return {
    id: raw.id ?? '',
    title: raw.title ?? '',
    facts: (raw.facts ?? []).map(adaptFact),
  };
}

function adaptBlockedItem(raw: GatewayBlockedItem): BlockedItem {
  return {
    id: raw.id ?? '',
    text: raw.text ?? '',
    reason: raw.reason ?? '',
  };
}

function adaptProposed(raw: GatewayProposedChange | null | undefined): ProposedChange | null {
  if (!raw) return null;
  return {
    from: raw.from ?? '',
    to: raw.to ?? '',
  };
}

function adaptRecallHit(raw: GatewayRecallHit): RecallHit {
  // score may be a number from the gateway but the UI type expects string
  const score = raw.score === undefined || raw.score === null ? '' : String(raw.score);
  return {
    fact: raw.fact ?? '',
    score,
    src: raw.src ?? '',
  };
}

// ---- Loaders ----

// Tracks whether this domain has ever received real data from the gateway.
// In live mode: until the first successful fetch, seeded fixtures must NOT be
// shown, so on failure we clear the slices instead of leaving them in place.
let _hasEverSucceeded = false;
// In-flight guard: concurrent calls coalesce into the running promise so
// bootstrapLiveData + the on-navigate useEffect don't double-fetch on mount.
// Resets to null on completion so subsequent navigations get a fresh fetch.
let _inFlight: Promise<void> | null = null;

/** Load memory groups, blocked items, and proposed change from the gateway. */
export async function loadMemory(): Promise<void> {
  if (USE_MOCKS) {
    // Keep the seeded fixtures, but mark the screen loaded as the live path does (BB-197).
    useStore.getState().setLoaded('memory');
    return;
  }
  if (_inFlight) return _inFlight;
  _inFlight = (async () => {
    try {
      const raw = await apiGet<GatewayMemory>('/memory');
      useStore.getState().hydrate({
        memGroups: (raw.groups ?? []).map(adaptMemGroup),
        blocked: (raw.blocked ?? []).map(adaptBlockedItem),
        proposed: adaptProposed(raw.proposed),
      });
      _hasEverSucceeded = true;
    } catch {
      if (!_hasEverSucceeded) {
        // First-load failure: clear seeded fixtures so we never present
        // fabricated memory as if it were real gateway data.
        useStore.getState().hydrate({ memGroups: [], blocked: [], proposed: null });
      }
      // Reconnecting flag is now managed centrally by client.ts via the
      // registered callback, so no per-domain setReconnecting calls needed here.
    } finally {
      useStore.getState().setLoaded('memory');
    }
  })().finally(() => {
    _inFlight = null;
  });
  return _inFlight;
}

/**
 * Run a semantic recall search against the gateway and hydrate the store's
 * `recall` slice with the results.
 */
export async function recallMemory(query: string): Promise<boolean> {
  if (USE_MOCKS) return true; // keep seeded fixtures
  try {
    const raw = await apiGet<GatewayRecallHit[]>('/memory/recall', {
      query,
      top_k: 8,
    });
    useStore.getState().hydrate({
      recall: (raw ?? []).map(adaptRecallHit),
    });
    return true;
  } catch {
    // Clear both fixture hits and answers to earlier questions (BB-321).
    useStore.getState().hydrate({ recall: [] });
    useStore.getState().showToast('Could not search memory. Try again.', 'blocked');
    // Reconnecting flag managed centrally by client.ts.
    return false;
  }
}

registerLoader('memory', loadMemory);

// ============================================================
// Mutation wrappers: POST /memory/facts, and DELETE for the fact that an edit replaced
// ============================================================

interface GatewayFactAddResponse {
  id?: string;
  error?: string;
}

interface GatewayFactDeleteResponse {
  ok?: boolean;
}

async function writeFact(groupId: string, text: string): Promise<string> {
  if (!text.trim()) throw new Error('Fact text cannot be empty');
  const raw = await apiSend<GatewayFactAddResponse>('POST', '/memory/facts', {
    group: groupId,
    text: text.trim(),
  });
  if (!raw?.id || raw.error) throw new Error(raw?.error || 'Failed to save fact');
  if (raw.id.startsWith('BLOCKED:') || raw.id === 'LIMIT_REACHED') {
    throw new Error(
      raw.id === 'LIMIT_REACHED' ? 'Memory limit reached' : `Blocked: ${raw.id.slice(8)}`,
    );
  }
  return raw.id;
}

export async function addFact(groupId: string, text: string): Promise<void> {
  if (USE_MOCKS) return;
  await writeFact(groupId, text);
  invalidate('memory');
  await loadMemory();
}

/** Keep the original until the gateway confirms a distinct replacement. */
export async function saveFact(groupId: string, factId: string, newText: string): Promise<void> {
  if (USE_MOCKS) return;
  const savedId = await writeFact(groupId, newText);
  try {
    // Content-based IDs can be identical. Temporary IDs exist only in the editor.
    if (savedId !== factId && !factId.startsWith('fn')) {
      const result = await apiSend<GatewayFactDeleteResponse>('DELETE', `/memory/facts/${factId}`);
      if (!result?.ok) throw new Error('The original fact was not removed');
    }
  } finally {
    invalidate('memory');
    await loadMemory();
  }
}
