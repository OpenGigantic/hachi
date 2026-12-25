import { afterEach, describe, expect, it, vi } from 'vitest';

const { apiGet } = vi.hoisted(() => ({ apiGet: vi.fn() }));

vi.mock('../client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../client')>();
  return { ...actual, USE_MOCKS: false, apiGet };
});

import { useStore } from '../../store/store';
import { loadStatus } from './status';

const INITIAL = useStore.getState();

afterEach(() => {
  apiGet.mockReset();
  useStore.setState(INITIAL, true);
});

describe('loadStatus', () => {
  it('hydrates gatewayVersion from GET /status', async () => {
    apiGet.mockResolvedValueOnce({
      service: 'Hachi Gateway',
      version: '0.4.0',
      health: '/health',
      readiness: '/readiness',
      docs: '/docs',
    });

    await loadStatus();

    expect(apiGet).toHaveBeenCalledWith('/status');
    expect(useStore.getState().gatewayVersion).toBe('0.4.0');
  });

  it('ignores blank version strings and degrades silently on network failure', async () => {
    apiGet.mockResolvedValueOnce({
      service: 'Hachi Gateway',
      version: '   ',
      health: '/health',
      readiness: '/readiness',
      docs: '/docs',
    });
    await loadStatus();
    expect(useStore.getState().gatewayVersion).toBeNull();

    apiGet.mockRejectedValueOnce(new Error('gateway offline'));
    await expect(loadStatus()).resolves.toBeUndefined();
    expect(useStore.getState().gatewayVersion).toBeNull();
  });
});
