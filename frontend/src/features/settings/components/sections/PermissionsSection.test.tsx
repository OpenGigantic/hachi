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
