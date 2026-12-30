// Regression tests for BB-15: the permission/safety tier must NOT revert to
// "standard" when the (slow, external) /models call fails. /config is the source
// of truth for safety and is fetched independently of /models.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// ── Mock the HTTP client so we control /config and /models independently ──────
const apiGetMock = vi.fn();
const apiSendMock = vi.fn();
vi.mock('../client', () => ({
  USE_MOCKS: false,
  apiGet: (path: string, params?: unknown, signal?: unknown) => apiGetMock(path, params, signal),
  apiSend: (...args: unknown[]) => apiSendMock(...args),
  // store.ts calls this at module-load to wire the reconnecting flag.
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
  API_BASE: '/api',
  authHeaders: () => ({}),
  ApiError: class ApiError extends Error {},
}));

// loadConfig calls loadDailySpend(). Stub it so no real network happens.
vi.mock('./spend', () => ({ loadDailySpend: vi.fn().mockResolvedValue(undefined) }));

import {
  addCommandLive,
  addFolderLive,
  loadConfig,
  getAvailableModels,
  removeFolderLive,
  removeCommandLive,
  setAskRuleLive,
  setSafetyLive,
  toggleOpToolLive,
} from './config';
import { useStore } from '../../store/store';

const CONFIG_OPEN = {
  permissions: { tier: 'unrestricted', ask_before: {} },
  provider: { kind: 'anthropic', model: 'claude-haiku-4-5' },
};

const MODELS_OK = [
  { id: 'claude-haiku-4-5', label: 'Haiku', provider: 'anthropic', recommended: true },
];

beforeEach(() => {
  apiGetMock.mockReset();
  // Start from a known store state.
  useStore.getState().hydrate({ safety: 'standard', configLoaded: false });
});

afterEach(() => {
  vi.clearAllMocks();
});

// NOTE: loadConfig keeps a module-level `_hasEverSucceeded` flag that gates the
// first-load fallback. The "config fails" case must run BEFORE any success case,
// so it is declared first (vitest preserves declaration order within a file).
describe('loadConfig: safety tier resilience (BB-15)', () => {
  it('falls back to standard only when /config itself fails on first load', async () => {
    apiGetMock.mockImplementation(() => Promise.reject(new Error('gateway down')));

    await loadConfig();

    // /config never succeeded → safe default is acceptable here.
    expect(useStore.getState().safety).toBe('standard');
    expect(useStore.getState().configLoaded).toBe(true);
    // The level isn't known, so it mustn't look like the one in force (BB-1427).
    expect(useStore.getState().safetyNotice).toMatch(/is unknown/);
  });

  it('keeps the /config tier when /models REJECTS (no revert to standard)', async () => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/config') return Promise.resolve(CONFIG_OPEN);
      if (path === '/models') return Promise.reject(new Error('provider 503'));
      return Promise.resolve(undefined);
    });

    await loadConfig();

    // The whole point: a failed /models must not wipe the permission tier.
    expect(useStore.getState().safety).toBe('open');
    expect(useStore.getState().configLoaded).toBe(true);
  });

  it('hydrates models when both succeed', async () => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/config') return Promise.resolve(CONFIG_OPEN);
      if (path === '/models') return Promise.resolve(MODELS_OK);
      return Promise.resolve(undefined);
    });

    await loadConfig();

    expect(useStore.getState().safety).toBe('open');
    expect(getAvailableModels()).toHaveLength(1);
  });
});

describe('the safety level in force (BB-1427)', () => {
  const NOTICE = 'settings.toml says guided and device-permissions.og says sandbox.';

  function answerWith(permissions: Record<string, unknown>) {
    apiGetMock.mockImplementation((path: string) =>
      Promise.resolve(path === '/config' ? { permissions } : []),
    );
  }

  function lastToast() {
    return useStore.getState().toasts.at(-1)?.message;
  }

  it('keeps the reason why the level differs from the saved one', async () => {
    answerWith({ tier: 'sandbox', tier_notice: NOTICE });
    await loadConfig();
    expect(useStore.getState().safetyNotice).toBe(NOTICE);

    answerWith({ tier: 'sandbox', tier_notice: null });
    await loadConfig();
    expect(useStore.getState().safetyNotice).toBeNull();
  });

  it('confirms a level that took effect', async () => {
    apiSendMock.mockResolvedValue({});
    answerWith({ tier: 'guided', tier_notice: null });

    await setSafetyLive('standard');

    expect(useStore.getState().safety).toBe('standard');
    expect(lastToast()).toBe('Safety level updated');
  });

  it('says so when a stricter level still applies after a change', async () => {
    apiSendMock.mockResolvedValue({});
    answerWith({ tier: 'sandbox', tier_notice: NOTICE });

    await setSafetyLive('standard');

    expect(useStore.getState().safety).toBe('guarded');
    expect(lastToast()).toBe('Saved, but a stricter safety level still applies.');
  });
});

// ---- T2 / BB-78: permission removals must persist to the gateway (BB-78) ----

describe('removeFolderLive: persist to gateway (BB-78)', () => {
  beforeEach(() => {
    apiSendMock.mockReset();
    useStore.getState().hydrate({ allowedFolders: ['/home/user/projects', '/tmp'] });
  });

  it('removes folder from store on 200', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    await removeFolderLive('/home/user/projects');
    expect(useStore.getState().allowedFolders).not.toContain('/home/user/projects');
  });

  it('says so when the file had no such folder (BB-768)', async () => {
    const granted = {
      folders: ['/tmp'],
      commands: [],
      all_folders: false,
      all_commands: false,
      runs_commands: true,
    };
    apiSendMock.mockResolvedValue({ ok: true, path: '/Tmp', modified: false, granted });
    await removeFolderLive('/Tmp');
    expect(useStore.getState().allowedFolders).toEqual(['/tmp']);
    expect(useStore.getState().toasts.at(-1)?.message).toBe('That folder was not on the list.');
  });

  it('keeps folder in store on failure', async () => {
    apiSendMock.mockRejectedValue(new Error('server error'));
    await removeFolderLive('/home/user/projects');
    expect(useStore.getState().allowedFolders).toContain('/home/user/projects');
  });
});

describe('removeCommandLive: persist to gateway (BB-78)', () => {
  beforeEach(() => {
    apiSendMock.mockReset();
    useStore.getState().hydrate({ allowedCommands: ['npm', 'git'] });
  });

  it('removes command from store on 200', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    await removeCommandLive('npm');
    expect(useStore.getState().allowedCommands).not.toContain('npm');
  });

  it('keeps command in store on failure', async () => {
    apiSendMock.mockRejectedValue(new Error('server error'));
    await removeCommandLive('npm');
    expect(useStore.getState().allowedCommands).toContain('npm');
  });
});

describe('toggleOpToolLive: persist to gateway (BB-78)', () => {
  beforeEach(() => {
    apiSendMock.mockReset();
    useStore.getState().hydrate({
      opTools: [{ id: 'shell', label: 'Shell', scope: 'approved folders', on: true }],
    });
  });

  it('flips op tool in store on 200', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    await toggleOpToolLive('shell');
    expect(useStore.getState().opTools.find((t) => t.id === 'shell')?.on).toBe(false);
  });

  it('keeps op tool unchanged on failure', async () => {
    apiSendMock.mockRejectedValue(new Error('server error'));
    await toggleOpToolLive('shell');
    expect(useStore.getState().opTools.find((t) => t.id === 'shell')?.on).toBe(true);
  });
});

describe('the folders and commands in force (BB-631)', () => {
  const granted = (folders: string[], commands: string[]) => ({
    folders,
    commands,
    all_folders: false,
    all_commands: false,
    runs_commands: true,
  });

  beforeEach(() => {
    apiSendMock.mockReset();
    useStore.getState().hydrate({
      allowedFolders: [],
      allowedCommands: [],
      grantedAccess: undefined,
    });
  });

  it('are loaded with the settings', async () => {
    const permissions = { tier: 'guided', granted: granted(['/work'], ['git']) };
    apiGetMock.mockImplementation((path: string) =>
      Promise.resolve(path === '/config' ? { permissions } : []),
    );

    await loadConfig();

    expect(useStore.getState().allowedFolders).toEqual(['/work']);
    expect(useStore.getState().allowedCommands).toEqual(['git']);
    expect(useStore.getState().grantedAccess?.runs_commands).toBe(true);
  });

  it('are the ones that the gateway saved, also when it wrote them another way', async () => {
    apiSendMock.mockResolvedValue({ ok: true, granted: granted(['/home/ada/work'], ['git']) });

    await addFolderLive('~/work');
    expect(useStore.getState().allowedFolders).toEqual(['/home/ada/work']);

    apiSendMock.mockResolvedValue({ ok: true, granted: granted(['/work'], ['git', 'npm']) });
    await addCommandLive('npm');
    await removeCommandLive('ls');
    expect(useStore.getState().allowedCommands).toEqual(['git', 'npm']);
  });
});

describe('a change that is saved but does not reach an open chat (BB-758)', () => {
  const SAID = "The change is saved, but 1 open chat couldn't restart with it.";
  const granted = {
    folders: [],
    commands: [],
    all_folders: false,
    all_commands: false,
    runs_commands: true,
  };

  beforeEach(() => {
    const answer = Object.assign(new Error(SAID), { status: 503, code: 'service_unavailable' });
    const permissions = { tier: 'sandbox', granted, ask_before: { delete_files: false } };
    apiSendMock.mockReset().mockRejectedValue(answer);
    apiGetMock.mockImplementation((path: string) =>
      Promise.resolve(path === '/config' ? { permissions } : []),
    );
    useStore.getState().hydrate({
      safety: 'open',
      allowedFolders: ['/work'],
      allowedCommands: ['git'],
    });
  });

  it.each([
    ['a folder', () => removeFolderLive('/work')],
    ['a command', () => removeCommandLive('git')],
    ['a tier', () => setSafetyLive('guarded')],
    ['a question', () => setAskRuleLive('delete_files', false)],
  ])('says so, and shows what is saved: %s', async (_what, change) => {
    await change();

    expect(useStore.getState().toasts.at(-1)?.message).toBe(SAID);
    expect(useStore.getState().safety).toBe('guarded');
    expect(useStore.getState().allowedFolders).toEqual([]);
    expect(useStore.getState().allowedCommands).toEqual([]);
    const { askRules } = useStore.getState();
    expect(askRules.find((rule) => rule.id === 'delete_files')?.on).toBe(false);
  });
});
