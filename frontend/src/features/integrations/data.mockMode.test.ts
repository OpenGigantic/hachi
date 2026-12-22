// In mock mode the integrations loader must still mark the Integrations screen loaded,
// or it shows "Loading integrations…" forever (BB-197).

import { describe, expect, it, vi } from 'vitest';

const { apiGet, apiSend } = vi.hoisted(() => {
  const refuse = () => Promise.reject(new Error('mock mode must not call the gateway'));
  return { apiGet: vi.fn(refuse), apiSend: vi.fn(refuse) };
});

vi.mock('../../lib/data/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/data/client')>();
  return { ...actual, USE_MOCKS: true, apiGet, apiSend };
});

import { useStore } from '../../lib/store/store';
import { loadIntegrations } from './data';

describe('loadIntegrations in mock mode', () => {
  it('marks the integrations screen loaded', async () => {
    useStore.setState({ loaded: { ...useStore.getState().loaded, integrations: false } });

    await loadIntegrations();

    expect(useStore.getState().loaded.integrations).toBe(true);
    expect(apiGet).not.toHaveBeenCalled();
    expect(apiSend).not.toHaveBeenCalled();
  });
});
