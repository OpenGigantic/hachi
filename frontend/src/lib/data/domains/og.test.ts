// BB-209: the OG explorer can only tell loading from an empty index if the loader
// marks the screen loaded when its first fetch ends, whichever way it ends.

import { beforeEach, describe, expect, it, vi } from 'vitest';

const { apiGet } = vi.hoisted(() => ({ apiGet: vi.fn() }));

vi.mock('../client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../client')>();
  return { ...actual, USE_MOCKS: false, apiGet };
});

import { useStore } from '../../store/store';
import { loadOg } from './og';

function notLoaded() {
  useStore.setState({ loaded: { ...useStore.getState().loaded, og: false } });
}

beforeEach(() => {
  apiGet.mockReset();
});

describe('loadOg', () => {
  it('marks the screen loaded when the first fetch fails, with no nodes', async () => {
    notLoaded();
    apiGet.mockRejectedValueOnce(new Error('gateway unreachable'));

    await loadOg();

    expect(useStore.getState().loaded.og).toBe(true);
    expect(useStore.getState().ogNodes).toEqual([]);
  });

  it('marks the screen loaded when the fetch succeeds, with its nodes', async () => {
    notLoaded();
    apiGet.mockResolvedValueOnce({
      nodes: [{ id: 'brain', name: 'brain', kind: 'root', index: 12, dense: 140, full: 2140 }],
    });

    await loadOg();

    expect(apiGet).toHaveBeenCalledWith('/og/graph');
    expect(useStore.getState().loaded.og).toBe(true);
    expect(useStore.getState().ogNodes.map((n) => n.id)).toEqual(['brain']);
  });
});
