// ============================================================
// Hachi Web App: OG explorer domain loader
// Endpoint: GET /og/graph → { nodes: GatewayOgNode[] } → OgNode[]
// ============================================================

import { apiGet, USE_MOCKS } from '../client';
import { registerLoader } from '../live';
import { useStore } from '../../store/store';
import type { OgNode } from '../types';

// ---- Gateway shape ----

interface GatewayOgNode {
  id: string;
  name: string;
  kind?: string;
  index?: number;
  dense?: number;
  full?: number;
  deps?: string[];
}

interface GatewayOgGraph {
  nodes: GatewayOgNode[];
}

// ---- Pure adapter ----

function adaptOgNode(raw: GatewayOgNode): OgNode {
  const validKinds = new Set<OgNode['kind']>(['root', 'skill', 'leaf']);
  const kind: OgNode['kind'] = validKinds.has(raw.kind as OgNode['kind'])
    ? (raw.kind as OgNode['kind'])
    : 'skill';

  return {
    id: raw.id ?? '',
    name: raw.name ?? '',
    kind,
    index: raw.index ?? 0,
    dense: raw.dense ?? 0,
    full: raw.full ?? 0,
    deps: raw.deps ?? [],
  };
}

// ---- Loader ----

// Tracks whether this domain has ever received real data from the gateway.
// In live mode: until the first successful fetch, seeded fixtures must NOT be
// shown, so on failure we clear the slice instead of leaving them in place.
let _hasEverSucceeded = false;
// In-flight guard: coalesces concurrent calls so bootstrapLiveData + the
// on-navigate useEffect don't double-fetch on mount. Resets after completion.
let _inFlight: Promise<void> | null = null;

export async function loadOg(): Promise<void> {
  if (USE_MOCKS) {
    // Keep the seeded fixtures, but mark the screen loaded as the live path does (BB-197).
    useStore.getState().setLoaded('og');
    return;
  }
  if (_inFlight) return _inFlight;
  _inFlight = (async () => {
    try {
      const raw = await apiGet<GatewayOgGraph>('/og/graph');
      const ogNodes: OgNode[] = (raw.nodes ?? []).map(adaptOgNode);
      useStore.getState().hydrate({ ogNodes });
      _hasEverSucceeded = true;
    } catch {
      if (!_hasEverSucceeded) {
        // First-load failure: clear seeded fixtures so we never present
        // fabricated OG graph as if it were real gateway data.
        useStore.getState().hydrate({ ogNodes: [] });
      }
      // Reconnecting flag is now managed centrally by client.ts via the
      // registered callback, so no per-domain setReconnecting calls needed.
    } finally {
      // BB-209: either way the first load has ended, so the screen can tell an
      // empty index from one that is still loading.
      useStore.getState().setLoaded('og');
    }
  })().finally(() => {
    _inFlight = null;
  });
  return _inFlight;
}

registerLoader('og', loadOg);
