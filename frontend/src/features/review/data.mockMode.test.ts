// In mock mode the interactions loader must still mark the review screen loaded,
// or it shows "Loading interactions…" forever (BB-197).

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
import { loadInteractions } from './data';

describe('loadInteractions in mock mode', () => {
  it('marks the review screen loaded', async () => {
    useStore.setState({ loaded: { ...useStore.getState().loaded, review: false } });

    await loadInteractions();

    expect(useStore.getState().loaded.review).toBe(true);
    expect(apiGet).not.toHaveBeenCalled();
    expect(apiSend).not.toHaveBeenCalled();
  });
});
