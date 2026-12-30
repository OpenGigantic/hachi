// T14: Tier radiogroup must commit only on activation (Space/Enter/click), not on arrow navigation.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, fireEvent } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';

vi.mock('../../../../components/icons/Icon', () => ({ Icon: () => null }));
vi.mock('../panel', () => ({
  PanelHeader: () => null,
  cardStyle: {},
  sectionHeadingStyle: {},
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));

const mockSetTierLive = vi.fn((_tier: unknown) => Promise.resolve());
vi.mock('../../../../lib/data/domains/setup', async (importOriginal) => {
  const orig = await importOriginal<typeof import('../../../../lib/data/domains/setup')>();
  return {
    ...orig,
    setTierLive: (tier: Parameters<typeof orig.setTierLive>[0]) => mockSetTierLive(tier),
  };
});

// jsdom doesn't implement matchMedia
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (_q: string) => ({
    matches: false,
    addEventListener: () => {},
    removeEventListener: () => {},
  }),
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.getState().setTheme('auto');
  useStore.setState({
    operator: false,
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
      isNeeded: false,
      tier: 'lightning',
      completed: false,
    },
  });
});

describe('General settings switches', () => {
  it('toggles operator view and dark mode by clicking their visible labels', async () => {
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);

    for (const name of ['Operator view', 'Dark mode']) {
      const control = screen.getByRole('switch', { name });
      fireEvent.click(screen.getByText(name));
      expect(control).toHaveProperty('checked', true);
    }
  });
});

describe('Dark mode switch', () => {
  it('follows the system while the settings are open (BB-1475)', async () => {
    const usual = window.matchMedia;
    let isDark = false;
    type Listener = (event: { matches: boolean }) => void;
    const listeners = new Set<Listener>();
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: () => ({
        get matches() {
          return isDark;
        },
        addEventListener: (_type: string, listener: Listener) => listeners.add(listener),
        removeEventListener: (_type: string, listener: Listener) => listeners.delete(listener),
      }),
    });
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);
    const control = screen.getByRole('switch', { name: 'Dark mode' });
    expect(control).toHaveProperty('checked', false);

    act(() => {
      isDark = true;
      for (const listener of listeners) listener({ matches: true });
    });

    expect(control).toHaveProperty('checked', true);
    window.matchMedia = usual;
  });
});

describe('GeneralSection tier radiogroup: WAI-ARIA commit on activation', () => {
  async function setup() {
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
        isNeeded: false,
        tier: 'lightning',
        completed: false,
      },
    });
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);
    return screen.getByRole('radiogroup', { name: 'Setup tier' });
  }

  it('does not call setTierLive when arrow keys move the cursor', async () => {
    const group = await setup();
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    expect(mockSetTierLive).not.toHaveBeenCalled();
  });

  it('calls setTierLive exactly once with the final value after ArrowDown×2 + Enter', async () => {
    const group = await setup();
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'Enter' });
    expect(mockSetTierLive).toHaveBeenCalledTimes(1);
    expect(mockSetTierLive).toHaveBeenCalledWith('enhanced');
  });

  it('commits immediately on click without requiring Enter', async () => {
    await setup();
    fireEvent.click(screen.getByRole('radio', { name: /Recommended/i }));
    expect(mockSetTierLive).toHaveBeenCalledTimes(1);
    expect(mockSetTierLive).toHaveBeenCalledWith('recommended');
  });
});

describe('GeneralSection setup tier text (BB-637)', () => {
  it('says that a tier turns nothing on or off', async () => {
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);

    expect(screen.getByText(/A tier turns nothing on or off/)).toBeTruthy();
    expect(screen.queryByText(/unlock/)).toBeNull();
    expect(screen.queryByText(/Adds memory/)).toBeNull();
  });
});
