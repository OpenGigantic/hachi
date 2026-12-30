// BB-373: a cap that Hachi can't enforce makes the gateway refuse the settings file.
// The page must say which file and key to fix, not that saving failed.

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const { apiGet, apiSend, ApiError } = vi.hoisted(() => {
  class ApiError extends Error {
    constructor(
      message: string,
      public status: number,
      public code?: string,
    ) {
      super(message);
    }
  }
  return { apiGet: vi.fn(), apiSend: vi.fn(), ApiError };
});
vi.mock('../client', () => ({
  USE_MOCKS: false,
  apiGet,
  apiSend,
  ApiError,
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
}));
vi.mock('./spend', () => ({ loadDailySpend: vi.fn().mockResolvedValue(undefined) }));

import { useStore } from '../../store/store';
import { loadConfig, setSpendCapLive } from './config';

const MESSAGE =
  "Hachi can't use your settings file. /home/ada/settings.toml:\n  limits.max_turn_cost_usd: The cap must be a finite number.";

beforeEach(() => {
  const refusal = new ApiError(MESSAGE, 500, 'invalid_settings');
  apiGet.mockRejectedValue(refusal);
  apiSend.mockRejectedValue(refusal);
  useStore.getState().hydrate({ dailyCap: 2, toasts: [] });
});

afterEach(() => {
  vi.clearAllMocks();
});

it('names the file and the key when the settings load', async () => {
  await loadConfig();

  expect(useStore.getState().toasts.map((toast) => toast.message)).toEqual([MESSAGE]);
});

it('names the file and the key when a cap is saved, and keeps the old cap', async () => {
  await setSpendCapLive('dailyCap', 5);

  expect(useStore.getState().toasts.map((toast) => toast.message)).toEqual([MESSAGE]);
  expect(useStore.getState().dailyCap).toBe(2);
});

it('keeps the reason for the page until the file can be read again (BB-639)', async () => {
  await loadConfig();
  expect(useStore.getState().settingsProblem).toBe(MESSAGE);

  apiGet.mockResolvedValue({});
  await loadConfig();
  expect(useStore.getState().settingsProblem).toBeNull();
});
