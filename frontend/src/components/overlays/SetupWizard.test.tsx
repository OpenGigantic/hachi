// T6 / BB-82: Setup wizard key gate, Skip semantics, and openSetup step preservation.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SetupWizard } from './SetupWizard';
import { applySetup, validateKey } from '../../lib/data/domains/setup';
import { useStore } from '../../lib/store/store';

vi.mock('../../lib/data/domains/setup', () => ({
  loadSetup: vi.fn().mockResolvedValue(undefined),
  applySetup: vi.fn().mockResolvedValue(undefined),
  validateKey: vi.fn().mockResolvedValue({ status: 'idle' }),
}));

vi.mock('../../lib/data/client', () => ({
  USE_MOCKS: false,
  apiGet: vi.fn().mockResolvedValue(undefined),
  apiSend: vi.fn().mockResolvedValue(undefined),
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
  API_BASE: '/api',
  authHeaders: () => ({}),
  ApiError: class ApiError extends Error {},
}));

vi.mock('../../lib/data/sse', () => ({ streamSSE: vi.fn() }));

vi.mock('../../lib/notifications', () => ({
  ensureNotificationPermission: vi.fn(),
  notifyApprovalPending: vi.fn(),
}));

vi.mock('../../lib/hooks/useFocusTrap', () => ({
  useFocusTrap: () => ({ current: null }),
}));

type SetupState = {
  open: boolean;
  step: number;
  key: string;
  safety: 'guarded' | 'standard' | 'open';
  routine: boolean;
  google: boolean;
  channel: boolean;
  mode: 'onboard' | 'edit-provider';
  keyAlreadySet: boolean;
  tier: 'lightning' | 'recommended' | 'enhanced' | 'power';
  completed: boolean;
  savedProvider?: { kind: string; model: string; needsKey: boolean } | null;
};

function setupAt(overrides: Partial<SetupState> = {}) {
  const base: SetupState = {
    open: true,
    step: 1,
    key: '',
    safety: 'standard',
    routine: true,
    google: false,
    channel: false,
    mode: 'onboard',
    keyAlreadySet: false,
    tier: 'lightning',
    completed: false,
    ...overrides,
  };
  useStore.setState({ setup: base } as Parameters<typeof useStore.setState>[0]);
}

afterEach(() => {
  cleanup();
  useStore.setState({
    setup: {
      open: false,
      step: 0,
      key: '',
      safety: 'standard',
      routine: true,
      google: false,
      channel: false,
      mode: 'onboard',
      keyAlreadySet: false,
      tier: 'lightning',
      completed: false,
    },
  } as Parameters<typeof useStore.setState>[0]);
});

it('moves keyboard focus with the selected safety option during setup', () => {
  setupAt({ step: 2 });
  render(<SetupWizard />);
  const current = screen.getByRole('radio', { checked: true });
  current.focus();
  fireEvent.keyDown(current, { key: 'ArrowUp' });
  const next = screen.getByRole('radio', { checked: true });
  expect(next).not.toBe(current);
  expect(document.activeElement).toBe(next);
});

// ---- T6 / BB-82: Next gate on key step ----

describe('SetupWizard: key step gate (BB-82)', () => {
  it('Next button is disabled when key is empty and no key pre-configured', () => {
    setupAt({ keyAlreadySet: false, key: '' });
    render(<SetupWizard />);
    const btn = screen.getByRole('button', { name: /^next$/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
  });

  it('Next button is enabled when keyAlreadySet=true (existing key qualifies)', () => {
    setupAt({ keyAlreadySet: true, key: '' });
    render(<SetupWizard />);
    const btn = screen.getByRole('button', { name: /^next$/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
  });

  it('Next button is not disabled on non-key steps', () => {
    setupAt({ step: 2 });
    render(<SetupWizard />);
    const btn = screen.getByRole('button', { name: /^next$/i }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
  });
});

describe('SetupWizard: a provider that is already there (BB-621)', () => {
  const savedProvider = { kind: 'openai-compatible', model: 'mine', needsKey: false };
  const showKeyStep = (over: Partial<SetupState>) => {
    setupAt(over);
    render(<SetupWizard />);
  };

  it('names the saved provider and says that it stays', () => {
    showKeyStep({ keyAlreadySet: true, savedProvider });
    expect(screen.getByText('openai-compatible · mine')).toBeTruthy();
    expect(screen.queryByText('Anthropic · Claude')).toBeNull();
    expect(screen.queryByText(/key configured/)).toBeNull();
    expect(screen.getByText(/Hachi keeps using this provider/)).toBeTruthy();
  });

  it('says that the key of the saved provider is missing', () => {
    showKeyStep({ keyAlreadySet: false, savedProvider: { ...savedProvider, needsKey: true } });
    expect(screen.getByText(/The key of this provider is missing/)).toBeTruthy();
  });

  it('names Claude once the person types a key for it', () => {
    showKeyStep({ keyAlreadySet: true, savedProvider, key: 'sk-ant-new' });
    expect(screen.getByText('Anthropic · Claude')).toBeTruthy();
  });

  it('forgets the typed key when the setup ends, so the next one starts without it', () => {
    setupAt({ step: 4, key: 'sk-ant-old' });
    useStore.getState().setupNext();
    expect(useStore.getState().setup.key).toBe('');
  });
});

// ---- T6 / BB-82: Skip advances a step; Set up later closes ----

describe('SetupWizard: safety level descriptions (BB-372)', () => {
  it('says that the guarded level is read-only and never asks', () => {
    setupAt({ step: 2, keyAlreadySet: true });
    render(<SetupWizard />);

    const guarded = screen.getByRole('radio', { name: /Guarded/ });
    expect(guarded.textContent).toContain('read-only');
    expect(guarded.textContent).not.toContain('asks before');
  });
});

describe('SetupWizard: Skip and Set-up-later (BB-82)', () => {
  it('Skip button is hidden on KEY_STEP when keyAlreadySet=false', () => {
    setupAt({ step: 1, keyAlreadySet: false });
    render(<SetupWizard />);
    expect(screen.queryByRole('button', { name: /^skip$/i })).toBeNull();
  });

  it('Skip button is visible on KEY_STEP when keyAlreadySet=true', () => {
    setupAt({ step: 1, keyAlreadySet: true });
    render(<SetupWizard />);
    expect(screen.getByRole('button', { name: /^skip$/i })).toBeTruthy();
  });

  it('"Set up later" button is present on KEY_STEP', () => {
    setupAt({ step: 1, keyAlreadySet: false });
    render(<SetupWizard />);
    expect(screen.getByRole('button', { name: /set up later/i })).toBeTruthy();
  });

  it('"Set up later" is not present on non-key steps', () => {
    setupAt({ step: 2 });
    render(<SetupWizard />);
    expect(screen.queryByRole('button', { name: /set up later/i })).toBeNull();
  });
});

// ---- T6 / BB-82: openSetup preserves step progress ----

describe('SetupWizard: openSetup step preservation (BB-82)', () => {
  beforeEach(() => {
    useStore.setState({
      setup: {
        open: false,
        step: 0,
        key: '',
        safety: 'standard',
        routine: true,
        google: false,
        channel: false,
        mode: 'onboard',
        keyAlreadySet: false,
        tier: 'lightning',
        completed: false,
      },
    } as Parameters<typeof useStore.setState>[0]);
  });

  it('openSetup preserves step when wizard was partially completed (step>0, not done)', () => {
    useStore.setState({
      setup: {
        open: false,
        step: 2,
        key: '',
        safety: 'standard',
        routine: true,
        google: false,
        channel: false,
        mode: 'onboard',
        keyAlreadySet: false,
        tier: 'lightning',
        completed: false,
      },
    } as Parameters<typeof useStore.setState>[0]);
    useStore.getState().openSetup();
    expect(useStore.getState().setup.step).toBe(2);
    expect(useStore.getState().setup.open).toBe(true);
  });

  it('openSetup resets to step 0 when wizard was fully completed', () => {
    useStore.setState({
      setup: {
        open: false,
        step: 4,
        key: '',
        safety: 'standard',
        routine: true,
        google: false,
        channel: false,
        mode: 'onboard',
        keyAlreadySet: false,
        tier: 'lightning',
        completed: true,
      },
    } as Parameters<typeof useStore.setState>[0]);
    useStore.getState().openSetup();
    expect(useStore.getState().setup.step).toBe(0);
  });

  it('openSetup resets to step 0 when wizard was at step 0 and closed', () => {
    useStore.setState({
      setup: {
        open: false,
        step: 0,
        key: '',
        safety: 'standard',
        routine: true,
        google: false,
        channel: false,
        mode: 'onboard',
        keyAlreadySet: false,
        tier: 'lightning',
        completed: false,
      },
    } as Parameters<typeof useStore.setState>[0]);
    useStore.getState().openSetup();
    expect(useStore.getState().setup.step).toBe(0);
  });

  it('openSetup starts from the safety level in force, not from standard (BB-1427)', () => {
    const { setup } = useStore.getState();
    useStore.setState({
      safety: 'guarded',
      setup: { ...setup, step: 0, completed: false, safety: 'standard' },
    });

    useStore.getState().openSetup();

    expect(useStore.getState().setup.safety).toBe('guarded');
  });

  it('openSetup keeps the level already picked in a setup that was left halfway (BB-1427)', () => {
    const { setup } = useStore.getState();
    useStore.setState({
      safety: 'open',
      setup: { ...setup, step: 3, completed: false, safety: 'guarded' },
    });

    useStore.getState().openSetup();

    expect(useStore.getState().setup.safety).toBe('guarded');
  });

  it('setupNext on the final step sets completed=true', () => {
    useStore.setState({
      setup: {
        open: true,
        step: 4,
        key: '',
        safety: 'standard',
        routine: false,
        google: false,
        channel: false,
        mode: 'onboard',
        keyAlreadySet: false,
        tier: 'lightning',
        completed: false,
      },
    } as Parameters<typeof useStore.setState>[0]);
    useStore.getState().setupNext();
    expect(useStore.getState().setup.completed).toBe(true);
    expect(useStore.getState().setup.open).toBe(false);
  });
});

describe('SetupWizard: what was checked and saved (BB-636)', () => {
  const savedProvider = { kind: 'openai-compatible', model: 'mine', needsKey: false };
  const button = (name: RegExp) => screen.getByRole<HTMLButtonElement>('button', { name });

  /** Type a key in the key step, and check it with this result. */
  async function check(result: Awaited<ReturnType<typeof validateKey>>, over = {}) {
    vi.mocked(validateKey).mockResolvedValueOnce(result);
    setupAt({ key: 'sk-ant-new', ...over });
    render(<SetupWizard />);
    fireEvent.click(button(/^validate$/i));
    await screen.findByText(/^(Refused|Not checked)$/);
  }

  it('lets a person go on with a key that could not be checked', async () => {
    await check({ status: 'network-error', message: 'Not checked' });
    expect(button(/^next$/i).disabled).toBe(false);
  });

  it('never goes on with a refused key, also when another provider works', async () => {
    const saved = { keyAlreadySet: true, savedProvider };
    await check({ status: 'invalid', message: 'Refused' }, saved);
    expect(button(/^next$/i).disabled).toBe(true);
  });

  it('forgets the typed key on Skip, which keeps the saved provider', () => {
    setupAt({ key: 'sk-ant-new', keyAlreadySet: true, savedProvider });
    render(<SetupWizard />);
    fireEvent.click(button(/^skip$/i));
    expect(useStore.getState().setup).toMatchObject({ step: 2, key: '' });
  });

  it('stays open with the answers until the setup is saved', async () => {
    vi.mocked(applySetup).mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    setupAt({ step: 4, key: 'sk-ant-new' });
    render(<SetupWizard />);

    fireEvent.click(button(/^finish$/i));
    await waitFor(() => expect(button(/^finish$/i).disabled).toBe(false));
    expect(useStore.getState().setup).toMatchObject({ open: true, key: 'sk-ant-new' });

    fireEvent.click(button(/^finish$/i));
    await waitFor(() => expect(useStore.getState().setup.open).toBe(false));
  });
});

describe('the first routine (BB-1500)', () => {
  async function finish(routine: boolean, composer = '') {
    vi.mocked(applySetup).mockResolvedValueOnce(true);
    useStore.setState({ composer, toasts: [] });
    setupAt({ step: 4, routine });
    render(<SetupWizard />);
    fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
    await waitFor(() => expect(useStore.getState().setup.open).toBe(false));
  }

  it('is ready to send in the message box after setup', async () => {
    await finish(true);

    expect(useStore.getState().composer).toMatch(/^Every weekday at 8:00/);
  });

  it('is left out when you switch it off', async () => {
    await finish(false);

    expect(useStore.getState().composer).toBe('');
  });

  it('does not replace what you were writing, and says so', async () => {
    await finish(true, 'My own message');

    expect(useStore.getState().composer).toBe('My own message');
    expect(useStore.getState().toasts.at(-1)?.message).toContain('Your message box has a draft');
  });
});
