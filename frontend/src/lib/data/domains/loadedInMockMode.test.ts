// In mock mode every loader that owns a `loaded` flag must still set it, or its
// screen shows its loading message forever over the seeded fixtures (BB-197).
// The review screen's loader is covered in features/review/data.mockMode.test.ts.

import { describe, expect, it, vi } from 'vitest';

const { apiGet, apiSend } = vi.hoisted(() => {
  const refuse = () => Promise.reject(new Error('mock mode must not call the gateway'));
  return { apiGet: vi.fn(refuse), apiSend: vi.fn(refuse) };
});

vi.mock('../client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../client')>();
  return { ...actual, USE_MOCKS: true, apiGet, apiSend };
});

import { useStore } from '../../store/store';
import { loadApprovals } from './approvals';
import { loadIntegrations } from './integrations';
import { loadMemory } from './memory';
import { loadOg } from './og';
import { loadWork } from './work';

const LOADERS = [
  ['approvals', loadApprovals],
  ['integrations', loadIntegrations],
  ['memory', loadMemory],
  ['og', loadOg],
  ['work', loadWork],
] as const;

describe('loaders in mock mode', () => {
  it.each(LOADERS)('the %s loader marks its screen loaded', async (domain, load) => {
    useStore.setState({ loaded: { ...useStore.getState().loaded, [domain]: false } });

    await load();

    expect(useStore.getState().loaded[domain]).toBe(true);
    expect(apiGet).not.toHaveBeenCalled();
    expect(apiSend).not.toHaveBeenCalled();
  });
});
