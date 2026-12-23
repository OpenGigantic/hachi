// Running the setup wizard again must not replace a provider that is already set up (BB-621).

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../store/store';
import { apiGet, apiSend } from '../client';
import { applySetup, loadSetup } from './setup';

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
