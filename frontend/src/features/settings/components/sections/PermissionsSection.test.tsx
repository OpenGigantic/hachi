// T14: Safety radiogroup must commit only on activation (Space/Enter/click), not on arrow navigation.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';

vi.mock('../../../../components/icons/Icon', () => ({ Icon: () => null }));
vi.mock('../../../../components/ui/Switch', () => ({ Switch: () => null }));
vi.mock('../panel', () => ({
  PanelHeader: () => null,
  cardStyle: {},
  sectionHeadingStyle: {},
}));

const mockSetSafetyLive = vi.fn((_level: unknown) => Promise.resolve());
vi.mock('../../../../lib/data/domains/config', async (importOriginal) => {
  const orig = await importOriginal<typeof import('../../../../lib/data/domains/config')>();
  return {
    ...orig,
    setSafetyLive: (level: Parameters<typeof orig.setSafetyLive>[0]) => mockSetSafetyLive(level),
  };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.setState({
    safety: 'standard',
    safetyNotice: null,
    configLoaded: false,
    askRules: [],
    allowedFolders: [],
    allowedCommands: [],
    opTools: [],
    operator: false,
  });
});

describe('PermissionsSection: Ask before…', () => {
  it('says what the rules add to the safety level and what they miss', async () => {
    const { default: PermissionsSection } = await import('./PermissionsSection');
    render(<PermissionsSection />);

    expect(screen.getByText(/refuses when nobody can answer/)).toBeTruthy();
    expect(screen.getByText(/can't tell what another program does/)).toBeTruthy();
    expect(screen.getByText(/always stops at its spending cap/)).toBeTruthy();
  });
});

describe('PermissionsSection safety radiogroup: WAI-ARIA commit on activation', () => {
  async function setup() {
    useStore.setState({
      safety: 'guarded',
      configLoaded: true,
      askRules: [],
      allowedFolders: [],
      allowedCommands: [],
      opTools: [],
    });
    const { default: PermissionsSection } = await import('./PermissionsSection');
    render(<PermissionsSection />);
    return screen.getByRole('radiogroup', { name: 'Safety level' });
  }

  it('does not call setSafetyLive when arrow keys move the cursor', async () => {
    const group = await setup();
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    expect(mockSetSafetyLive).not.toHaveBeenCalled();
  });

  it('calls setSafetyLive exactly once with the final value after ArrowDown×2 + Enter', async () => {
    const group = await setup();
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'ArrowDown' });
    fireEvent.keyDown(group, { key: 'Enter' });
    expect(mockSetSafetyLive).toHaveBeenCalledTimes(1);
    expect(mockSetSafetyLive).toHaveBeenCalledWith('open');
  });

  it('commits immediately on click without requiring Enter', async () => {
    await setup();
    fireEvent.click(screen.getByRole('radio', { name: /Standard/i }));
    expect(mockSetSafetyLive).toHaveBeenCalledTimes(1);
    expect(mockSetSafetyLive).toHaveBeenCalledWith('standard');
  });
});

describe('PermissionsSection level descriptions (BB-372)', () => {
  async function show() {
    useStore.setState({ safety: 'guarded', configLoaded: true });
    const { default: PermissionsSection } = await import('./PermissionsSection');
    render(<PermissionsSection />);
  }

  it('says that the guarded level is read-only and never asks', async () => {
    await show();

    const guarded = screen.getByRole('radio', { name: /Guarded/ });
    expect(guarded.textContent).toContain('read-only');
    expect(guarded.textContent).not.toContain('asks before');
  });

  it('says that a new level also applies to open chats', async () => {
    await show();

    expect(screen.queryByText(/next time Hachi starts/)).toBeNull();
    expect(screen.getByText(/applies to open chats/)).toBeTruthy();
  });
});

describe('PermissionsSection safety notice (BB-369)', () => {
  async function show(safetyNotice: string | null) {
    useStore.setState({ safety: 'guarded', safetyNotice, configLoaded: true });
    const { default: PermissionsSection } = await import('./PermissionsSection');
    render(<PermissionsSection />);
  }

  it('explains next to the levels why a stricter one applies', async () => {
    await show('settings.toml says guided and device-permissions.og says sandbox.');

    expect(screen.getByRole('status').textContent).toContain('settings.toml says guided');
  });

  it('shows no notice when the saved level is the one in force', async () => {
    await show(null);

    expect(screen.queryByRole('status')).toBeNull();
  });
});
