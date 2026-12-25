// ============================================================
// Hachi Web App: Gateway status / version loader
//
// Wires: GET /status -> store.gatewayVersion (displayed in Sidebar)
// ============================================================

import { USE_MOCKS, apiGet } from '../client';
import { dedupe } from '../dedupe';
import { registerLoader } from '../live';
import type { components } from '../schema.d.ts';
import { useStore } from '../../store/store';

type StatusResponse = components['schemas']['StatusResponse'];

export async function loadStatus(): Promise<void> {
  return dedupe('status', _loadStatusImpl);
}

async function _loadStatusImpl(): Promise<void> {
  if (USE_MOCKS) return;
  try {
    const raw = await apiGet<StatusResponse>('/status');
    const version = typeof raw.version === 'string' ? raw.version.trim() : '';
    if (version !== '') {
      useStore.getState().hydrate({ gatewayVersion: version });
    }
  } catch {
    // Non-fatal; leave gatewayVersion at its previous value.
  }
}

registerLoader('status', loadStatus);
