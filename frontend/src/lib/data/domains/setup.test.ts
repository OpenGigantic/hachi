// Running the setup wizard again must not replace a provider that is already set up (BB-621).

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../store/store';
import { apiGet, apiSend } from '../client';
import { applySetup, loadSetup, validateKey } from './setup';

vi.mock('../client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../client')>()),
  USE_MOCKS: false,
  apiGet: vi.fn(),
  apiSend: vi.fn(() => Promise.resolve({ ok: true })),
}));

const ANSWERS = { safety: 'guarded', routine: false, google: false, channel: false } as const;

/** Load what the gateway says about the saved provider, then finish the wizard with *key*. */
async function finish(provider: object | null, key: string, env = {}) {
  vi.mocked(apiGet).mockResolvedValue({
    state: {},
    needs_setup: false,
    provider,
    environment: env,
  });
  await loadSetup();
  await applySetup({ ...ANSWERS, key });
  expect(apiSend).toHaveBeenCalledTimes(1);
  return vi.mocked(apiSend).mock.calls[0];
}
const planWith = (answers: object) => [
  'POST',
  '/setup/apply',
  { plan: expect.objectContaining({ answers }) },
];

describe('setup with a provider that is already there (BB-621)', () => {
  beforeEach(() => vi.clearAllMocks());

  const ownServer = { kind: 'openai-compatible', model: 'mine', needs_key: false };

  it('leaves the provider out when the person typed no key', async () => {
    const sent = await finish(ownServer, '', { anthropic_env: true });
    expect(sent).toEqual(planWith({ permission_tier: 'sandbox' }));
  });

  it('lets the person pass the key step when the saved provider works', async () => {
    await finish(ownServer, '');
    expect(useStore.getState().setup.keyAlreadySet).toBe(true);
    vi.clearAllMocks();
    await finish({ ...ownServer, needs_key: true }, '', { anthropic_env: true });
    expect(useStore.getState().setup.keyAlreadySet).toBe(false);
  });

  it('switches to Claude at its own address when the person typed a Claude key', async () => {
    const sent = await finish(ownServer, 'sk-ant-new');
    expect(sent).toEqual(
      planWith({
        permission_tier: 'sandbox',
        provider: {
          kind: 'anthropic',
          model: 'claude-haiku-5-5',
          base_url: null,
          api_key_env: 'ANTHROPIC_API_KEY',
          api_key: 'sk-ant-new',
        },
      }),
    );
  });

  it('keeps the Claude model when the person only replaces the key', async () => {
    const claude = { kind: 'anthropic', model: 'claude-opus-5-6', needs_key: false };
    const sent = await finish(claude, 'sk-ant-new');
    expect(sent).toEqual(
      planWith({
        permission_tier: 'sandbox',
        provider: {
          kind: 'anthropic',
          base_url: null,
          api_key_env: 'ANTHROPIC_API_KEY',
          api_key: 'sk-ant-new',
        },
      }),
    );
  });

  it('still sets up Claude with a key from the environment when nothing is saved', async () => {
    const sent = await finish(null, '', { anthropic_env: true });
    expect(sent).toEqual(
      planWith(
        expect.objectContaining({ provider: expect.objectContaining({ kind: 'anthropic' }) }),
      ),
    );
  });
});

describe('the check of a Claude key (BB-636)', () => {
  const KEY = `sk-ant-${'x'.repeat(100)}`;
  const answerWith = (answer: object) => vi.mocked(apiSend).mockResolvedValueOnce(answer);

  beforeEach(() => vi.clearAllMocks());

  it('asks Anthropic through the gateway, with only the typed key', async () => {
    answerWith({ ok: true, detail: 'Connected', models: ['claude-haiku-5-5'] });

    expect(await validateKey(` ${KEY} `)).toEqual({ status: 'valid' });
    expect(apiSend).toHaveBeenCalledWith('POST', '/config/providers/probe', {
      kind: 'anthropic',
      api_key: KEY,
    });
  });

  it.each(['HTTP 401', 'HTTP 403'])('says that the key was refused on %s', async (detail) => {
    answerWith({ ok: false, detail, models: [] });

    expect((await validateKey(KEY)).status).toBe('invalid');
  });

  it.each(['HTTP 529', 'timed out'])('says that the key is not checked on %s', async (detail) => {
    answerWith({ ok: false, detail, models: [] });

    const result = await validateKey(KEY);

    expect(result).toEqual({ status: 'network-error', message: expect.stringContaining(detail) });
  });

  it('says that the key is not checked when the gateway is away', async () => {
    vi.mocked(apiSend).mockRejectedValueOnce(new Error('Failed to fetch'));

    expect((await validateKey(KEY)).status).toBe('network-error');
  });
});

describe('a setup that was not saved (BB-636)', () => {
  const answers = { ...ANSWERS, key: '' };

  beforeEach(() => vi.clearAllMocks());

  it('is reported, and a saved one is confirmed', async () => {
    vi.mocked(apiSend).mockRejectedValueOnce(new Error('Failed to fetch'));

    expect(await applySetup(answers)).toBe(false);
    expect(useStore.getState().toasts.at(-1)?.message).toMatch(/Setup was not saved/);
    expect(await applySetup(answers)).toBe(true);
  });

  it('names the key to fix when the settings file is broken', async () => {
    const refusal = Object.assign(new Error('settings.toml: line 3'), { code: 'invalid_settings' });
    vi.mocked(apiSend).mockRejectedValueOnce(refusal);

    await applySetup(answers);

    expect(useStore.getState().toasts.at(-1)?.message).toBe('settings.toml: line 3');
  });
});
