import '@testing-library/jest-dom/vitest';
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadSessionMessages } from '../src/lib/data/domains/chat';
import { useStore } from '../src/lib/store/store';
import { routeTree } from '../src/routeTree.gen';

vi.mock('../src/lib/data/client', async (original) => ({
  ...(await original<typeof import('../src/lib/data/client')>()),
  USE_MOCKS: true,
  apiGet: vi.fn().mockResolvedValue({}),
}));
vi.mock('../src/lib/data/domains/voice', async (original) => ({
  ...(await original<typeof import('../src/lib/data/domains/voice')>()),
  getVoiceConfig: vi.fn().mockResolvedValue({ configured: false }),
}));
vi.mock('../src/lib/data/domains/chat', async (original) => ({
  ...(await original<typeof import('../src/lib/data/domains/chat')>()),
  loadSessionMessages: vi.fn().mockResolvedValue([]),
}));

const scroll = HTMLElement.prototype.scrollIntoView;

beforeEach(() => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal('scrollTo', vi.fn());
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
});

afterEach(() => {
  cleanup();
  useStore.getState().closeRun();
  useStore.setState(useStore.getInitialState(), true);
  localStorage.removeItem('hachi.palette.recents');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  HTMLElement.prototype.scrollIntoView = scroll;
});

function visit(path: string) {
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = createRouter({ routeTree, history });
  render(<RouterProvider router={router} />);
}

function runCommand(name: string) {
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  fireEvent.click(screen.getByRole('option', { name }));
}

describe('Command destinations', () => {
  it('does not open search behind the setup dialog', async () => {
    visit('/');
    await screen.findByRole('heading', { name: 'Today' });
    runCommand('Re-run setup');
    const close = screen.getByRole('button', { name: 'Close setup wizard' });
    fireEvent.keyDown(close, { key: 'k', ctrlKey: true });
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).toBeNull();
    expect(close).toHaveFocus();
  });

  it('opens the run screen instead of starting a hidden watch', async () => {
    visit('/');
    await screen.findByRole('heading', { name: 'Today' });
    runCommand('Watch a live run');
    expect(await screen.findByRole('button', { name: 'Stop' })).toBeEnabled();
  });

  it('opens the spend controls even from another settings section', async () => {
    visit('/settings');
    fireEvent.click(await screen.findByRole('button', { name: 'Permissions' }));
    await screen.findByRole('button', { name: 'Permissions', current: 'page' });
    runCommand('Tighten a spend limit');
    expect(await screen.findByRole('button', { name: 'Spend', current: 'page' })).toBeVisible();
    expect(screen.getByText('Daily cap')).toBeVisible();
  });

  it('opens the active Work tab in view when following the sidebar budget', async () => {
    visit('/');
    await screen.findByRole('heading', { name: 'Today' });
    fireEvent.click(screen.getByRole('button', { name: /Today's budget/ }));
    const tab = await screen.findByRole('tab', { name: 'Spend', selected: true });
    expect(vi.mocked(HTMLElement.prototype.scrollIntoView).mock.contexts).toContain(tab);
  });
});

it('keeps the settings sections above the form when a tablet already has a sidebar', async () => {
  vi.stubGlobal('matchMedia', (query: string) => {
    const width = /max-width:\s*([\d.]+)(px|rem)/.exec(query);
    return {
      matches: width && Number(width[1]) * (width[2] === 'rem' ? 16 : 1) >= 800,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    };
  });
  visit('/settings#permissions');
  const selected = await screen.findByRole('button', { name: 'Permissions', current: 'page' });
  expect(screen.getByRole('navigation', { name: 'Main' })).toBeVisible();
  expect(selected.closest('aside')).toBeNull();
});

describe('Memory', () => {
  it('submits a recall question from the keyboard and skips blank questions', async () => {
    visit('/memory');
    const input = await screen.findByRole('textbox', { name: 'Ask memory anything' });
    const form = screen.getByRole('form', { name: 'Ask memory anything' });
    const submit = within(form).getByRole('button', { name: 'Recall' });
    fireEvent.change(input, { target: { value: '  ' } });
    expect(submit).toBeDisabled();
    fireEvent.change(input, { target: { value: 'Which model do I use?' } });
    expect(submit).toBeEnabled();
    fireEvent.submit(form);
    expect(await screen.findByText('Closest matches')).toBeVisible();
    fireEvent.change(input, { target: { value: 'Another question' } });
    expect(screen.queryByText('Closest matches')).toBeNull();
  });

  it('labels a history link with the conversation it opens for reading', async () => {
    visit('/memory');
    fireEvent.click(await screen.findByRole('button', { name: 'Audit and history' }));
    fireEvent.click(screen.getByRole('button', { name: 'View Reply to Priya about Q3' }));
    expect(
      await screen.findByText(/Viewing a past conversation/, {}, { timeout: 5000 }),
    ).toBeVisible();
    expect(
      screen.getByRole('button', { name: 'Reply to Priya about Q3: switch conversation' }),
    ).toBeVisible();
  });
});

describe('Conversation', () => {
  it('shows the welcome message from the top on a short screen', async () => {
    vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(640);
    const scrollTop = vi.spyOn(Element.prototype, 'scrollTop', 'set');
    visit('/conversation');
    await screen.findByRole('heading', { name: 'What would you like to do?' });
    await new Promise(requestAnimationFrame);
    expect(scrollTop).not.toHaveBeenCalledWith(640);
  });

  it('keeps starter tasks separate from an unsent draft', async () => {
    visit('/conversation');
    const box = await screen.findByRole('textbox', { name: 'Message Hachi' });
    const starter = { name: 'Create a routine' };
    expect(screen.getByRole('button', starter)).toBeVisible();
    fireEvent.change(box, { target: { value: 'My unfinished message' } });
    expect(screen.queryByRole('button', starter)).toBeNull();
    fireEvent.change(box, { target: { value: '' } });
    expect(screen.getByRole('button', starter)).toBeVisible();
  });

  it('does not offer starter tasks when viewing a read-only conversation', async () => {
    visit('/conversation?session=s2');
    await screen.findByText(/Viewing a past conversation/);
    expect(screen.queryByRole('button', { name: 'Create a routine' })).toBeNull();
  });

  it('keeps the past transcript separate from the current conversation', async () => {
    useStore.setState({
      messages: [{ id: 1, role: 'you', text: 'Current message', cards: [] }],
      lastUsedModel: 'active-model',
    });
    vi.mocked(loadSessionMessages).mockResolvedValueOnce([
      { id: 2, role: 'hachi', text: 'Archived reply', cards: [] },
    ]);
    visit('/conversation?session=s2');
    await screen.findByText('Archived reply');
    expect(screen.queryByText(/active-model/)).toBeNull();
    expect(screen.queryByText('Current message')).toBeNull();
    expect(
      screen.getByRole('button', { name: 'Reply to Priya about Q3: switch conversation' }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Back to current conversation' }));
    await screen.findByRole('textbox', { name: 'Message Hachi' });
    expect(screen.getByText('Current message')).toBeVisible();
    expect(screen.queryByText('Archived reply')).toBeNull();
  });

  it('returns to the composer when the requested conversation is missing', async () => {
    vi.mocked(loadSessionMessages).mockResolvedValueOnce(null);
    visit('/conversation?session=missing');
    await screen.findByText(/Session not found/);
    expect(await screen.findByRole('textbox', { name: 'Message Hachi' })).toBeVisible();
    expect(screen.queryByText(/Viewing a past conversation/)).toBeNull();
  });

  it('starts an editable conversation with New chat while reading history', async () => {
    visit('/conversation?session=s2');
    await screen.findByText(/Viewing a past conversation/);
    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
    expect(await screen.findByRole('textbox', { name: 'Message Hachi' })).toBeVisible();
    expect(screen.queryByText(/Viewing a past conversation/)).toBeNull();
  });

  it('opens another conversation from the picker while reading history', async () => {
    visit('/conversation?session=s2');
    await screen.findByText(/Viewing a past conversation/);
    fireEvent.click(screen.getByTitle(/switch conversation/));
    const recent = screen.getByRole('group', { name: 'Recent sessions' });
    fireEvent.click(within(recent).getByRole('button', { name: /^Tidy up the Downloads folder/ }));
    expect(await screen.findByRole('textbox', { name: 'Message Hachi' })).toBeVisible();
    expect(screen.queryByText(/Viewing a past conversation/)).toBeNull();
    expect(
      screen.getByRole('button', { name: 'Tidy up the Downloads folder: switch conversation' }),
    ).toBeVisible();
  });

  it('does not offer to send a file with an unrelated starter', async () => {
    useStore.setState({
      pendingAttachments: [{ fileId: 'a1', name: 'a.txt', mediaType: 'text/plain', size: 1 }],
    });
    visit('/conversation');
    await screen.findByRole('textbox', { name: 'Message Hachi' });
    expect(screen.queryByRole('button', { name: 'Create a routine' })).toBeNull();
  });

  it('shows a pending decision on the dog, with no status line in the header', async () => {
    visit('/conversation');
    await screen.findByRole('textbox', { name: 'Message Hachi' });
    const label = 'Hachi is blocked and needs you';
    expect(screen.getByRole('img', { name: label })).toBeVisible();
    expect(within(screen.getByRole('main')).queryByText(label)).toBeNull();
    expect(screen.queryByText('Hachi is on watch')).toBeNull();
  });

  it('closes recent sessions on a second press and restores focus on Escape', async () => {
    visit('/conversation');
    const trigger = await screen.findByTitle(/switch conversation/);
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    fireEvent.mouseDown(trigger);
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(trigger);
    const cleanUp = screen.getByRole('button', { name: 'Clean up empty sessions' });
    cleanUp.focus();
    fireEvent.keyDown(cleanUp, { key: 'Escape' });
    expect(trigger).toHaveFocus();
  });

  it('offers New chat in the header and opens recent sessions on the first one', async () => {
    visit('/conversation');
    const trigger = await screen.findByTitle(/switch conversation/);
    expect(screen.getByRole('button', { name: 'New chat' })).toBeVisible();

    fireEvent.click(trigger);
    const recent = screen.getByRole('group', { name: 'Recent sessions' });

    expect(within(recent).queryByRole('button', { name: /^New (chat|conversation)$/ })).toBeNull();
    expect(within(recent).getAllByRole('button')[0]).toHaveFocus();
  });

  it('titles a new chat New chat without repeating the button name', async () => {
    visit('/conversation');
    await screen.findByTitle(/switch conversation/);

    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));

    const trigger = await screen.findByRole('button', { name: 'New chat: switch conversation' });
    expect(trigger).toHaveTextContent('New chat');
    expect(screen.getAllByRole('button', { name: 'New chat' })).toHaveLength(1);
  });
});

it('lets you open Conversation directly from an empty Review', async () => {
  visit('/review');
  const main = within(await screen.findByRole('main'));
  const link = await main.findByRole('link', { name: 'Start a conversation' });
  expect(link).toHaveAttribute('href', '/conversation');
});
