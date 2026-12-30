// T14: Tier radiogroup must commit only on activation (Space/Enter/click), not on arrow navigation.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, fireEvent, within } from '@testing-library/react';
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
  it('toggles operator view by clicking its visible label', async () => {
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);

    const control = screen.getByRole('switch', { name: 'Operator view' });
    fireEvent.click(screen.getByText('Operator view'));
    expect(control).toHaveProperty('checked', true);
  });
});

describe('Theme choice', () => {
  it('shows the saved theme, and saves another one you pick', async () => {
    const { default: GeneralSection } = await import('./GeneralSection');
    useStore.getState().setTheme('dark');
    render(<GeneralSection />);
    const group = within(screen.getByRole('group', { name: 'Theme' }));
    expect(group.getByRole('radio', { name: 'Dark' })).toHaveProperty('checked', true);

    fireEvent.click(group.getByRole('radio', { name: 'Light' }));
    expect(useStore.getState().theme).toBe('light');
    expect(group.getByRole('radio', { name: 'Light' })).toHaveProperty('checked', true);
  });

  it('keeps showing "Same as system" when the system changes (BB-1475)', async () => {
    const { default: GeneralSection } = await import('./GeneralSection');
    render(<GeneralSection />);
    const group = within(screen.getByRole('group', { name: 'Theme' }));

    fireEvent.click(group.getByRole('radio', { name: 'Same as system' }));

    expect(useStore.getState().theme).toBe('auto');
    expect(group.getByRole('radio', { name: 'Same as system' })).toHaveProperty('checked', true);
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
