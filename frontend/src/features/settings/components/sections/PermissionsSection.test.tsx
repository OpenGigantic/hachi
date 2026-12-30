// T14: Safety radiogroup must commit only on activation (Space/Enter/click), not on arrow navigation.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { useStore } from '../../../../lib/store/store';

vi.mock('../../../../components/icons/Icon', () => ({ Icon: () => null }));
vi.mock('../../../../components/ui/Switch', () => ({ Switch: () => null }));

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
    grantedAccess: undefined,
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

describe('PermissionsSection safety notice (BB-1427)', () => {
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

describe('PermissionsSection folders and commands (BB-631)', () => {
  const guided = {
    folders: ['/work'],
    commands: ['git'],
    all_folders: false,
    all_commands: false,
    runs_commands: true,
  };

  async function show(grantedAccess: typeof guided | undefined) {
    useStore.setState({
      configLoaded: true,
      grantedAccess,
      allowedFolders: grantedAccess?.folders ?? [],
      allowedCommands: grantedAccess?.commands ?? [],
    });
    const { default: PermissionsSection } = await import('./PermissionsSection');
    render(<PermissionsSection />);
  }

  it('offers to remove each folder and command that is granted', async () => {
    await show(guided);

    expect(screen.getByRole('button', { name: 'Remove /work' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove git' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Add a folder' })).toBeTruthy();
  });

  it('says that everything is allowed instead of showing an empty list', async () => {
    const open = { ...guided, folders: [], commands: [], all_folders: true, all_commands: true };
    await show(open);

    expect(screen.getByText('Every folder, except the blocked ones.')).toBeTruthy();
    expect(screen.getByText('Every command, except the blocked ones.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add a folder' })).toBeNull();
  });

  it('sends a folder as it was typed, and a command without spaces around it (BB-662)', async () => {
    const send = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(() => Promise.resolve(new Response('{"ok":true}')));
    await show(guided);

    fireEvent.click(screen.getByRole('button', { name: 'Add a folder' }));
    const folder = screen.getByPlaceholderText('~/path/to/folder');
    fireEvent.change(folder, { target: { value: '/data/trail ' } });
    fireEvent.submit(folder);
    fireEvent.click(screen.getByRole('button', { name: 'Add a command' }));
    fireEvent.change(screen.getByPlaceholderText('command name'), { target: { value: ' uname ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));

    const sent = send.mock.calls.map(([, request]) => String(request?.body));
    expect(sent).toEqual(['{"path":"/data/trail "}', '{"command":"uname"}']);
    send.mockRestore();
  });

  it.each(['Cancel', 'Escape'])('closes the form with %s, and adds nothing', async (way) => {
    const send = vi.spyOn(globalThis, 'fetch');
    await show(guided);
    fireEvent.click(screen.getByRole('button', { name: 'Add a folder' }));
    const folder = screen.getByRole('textbox', { name: 'Add a folder' });
    fireEvent.change(folder, { target: { value: '/data' } });

    if (way === 'Cancel') fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    else fireEvent.keyDown(folder, { key: 'Escape' });

    expect(screen.queryByRole('textbox')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Add a folder' }));
    expect(send).not.toHaveBeenCalled();
    send.mockRestore();
  });

  it('says when Hachi runs no commands, and when nothing is loaded', async () => {
    await show({ ...guided, commands: [], runs_commands: false });
    expect(screen.getByText("Hachi can't run commands at this safety level.")).toBeTruthy();

    cleanup();
    await show(undefined);
    expect(screen.getAllByText('Not loaded.')).toHaveLength(2);
  });
});
