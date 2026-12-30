import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiGet } from '../../lib/data/client';
import { useStore } from '../../lib/store/store';
import { useSetupWithoutKey } from './useSetupWithoutKey';

vi.mock('../../lib/data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: vi.fn(),
}));

/** Answer `GET /setup` as the gateway does. It names no provider while it has no key. */
function gatewayAnswers({ hasKey }: { hasKey: boolean }) {
  vi.mocked(apiGet).mockResolvedValue({
    state: { setup_version: 1, selected_tier: 'lightning', completed_steps: ['provider'] },
    needs_setup: !hasKey,
    provider: hasKey ? { kind: 'anthropic', model: 'a-model', needs_key: false } : null,
    environment: { anthropic_env: false },
  });
}

describe('starting without a provider key', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useStore.getState().closeSetup();
  });

  it('opens the setup', async () => {
    gatewayAnswers({ hasKey: false });
    renderHook(() => useSetupWithoutKey(true));
    await waitFor(() => expect(useStore.getState().setup.open).toBe(true));
  });

  it('leaves the setup closed when the provider works', async () => {
    gatewayAnswers({ hasKey: true });
    renderHook(() => useSetupWithoutKey(true));
    await waitFor(() => expect(useStore.getState().setup.savedProvider?.kind).toBe('anthropic'));
    expect(useStore.getState().setup.open).toBe(false);
  });

  it('asks the gateway nothing before you are signed in', () => {
    renderHook(() => useSetupWithoutKey(false));
    expect(apiGet).not.toHaveBeenCalled();
  });
});
