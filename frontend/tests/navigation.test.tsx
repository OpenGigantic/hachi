import '@testing-library/jest-dom/vitest';
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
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

// Home's component loads as its own chunk; under a full parallel test run that alone
// can pass Testing Library's default one-second wait.
const HOME_LOADED = { timeout: 5000 };

function runCommand(name: string) {
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  fireEvent.click(screen.getByRole('option', { name }));
}

describe('Command destinations', () => {
  it('does not open search behind the setup dialog', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    runCommand('Re-run setup');
    const close = screen.getByRole('button', { name: 'Close setup wizard' });
    fireEvent.keyDown(close, { key: 'k', ctrlKey: true });
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).toBeNull();
    expect(close).toHaveFocus();
  });

  it('opens the run screen instead of starting a hidden watch', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    runCommand('Watch a live run');
    expect(await screen.findByRole('button', { name: 'Stop' })).toBeEnabled();
  });

  it('opens the spend controls even from another settings section', async () => {
    visit('/settings');
    const menu = await screen.findByRole('navigation', { name: 'Settings sections' });
    fireEvent.click(within(menu).getByRole('link', { name: 'Permissions' }));
    await screen.findByRole('heading', { name: 'Permissions', level: 1 });
    runCommand('Tighten a spend limit');
    expect(await screen.findByRole('link', { name: 'Spending', current: 'page' })).toBeVisible();
    expect(await screen.findByText('Daily cap')).toBeVisible();
  });

  it('finds a section of the settings by its name', async () => {
    visit('/settings');
    await screen.findByRole('heading', { name: 'General', level: 1 });
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.queryByRole('option', { name: 'Settings: Voice' })).toBeNull();
    fireEvent.change(screen.getByRole('combobox', { name: 'Search commands' }), {
      target: { value: 'voice' },
    });
    fireEvent.click(screen.getByRole('option', { name: 'Settings: Voice' }));
    expect(await screen.findByRole('heading', { name: 'Voice', level: 1 })).toBeVisible();
  });

  it('opens the active Work tab in view when following the sidebar budget', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    fireEvent.click(screen.getByRole('button', { name: /Today's budget/ }));
    const tab = await screen.findByRole('tab', { name: 'Spend', selected: true });
    expect(vi.mocked(HTMLElement.prototype.scrollIntoView).mock.contexts).toContain(tab);
  });
});

describe('Settings', () => {
  it.each([
    ['/settings', 'General'],
    ['/settings#permissions', 'Permissions'],
    ['/settings#spend', 'Spending'],
    ['/settings/models', 'Models'],
  ])('opens %s on %s', async (address, title) => {
    visit(address);

    expect(await screen.findByRole('heading', { name: title, level: 1 })).toBeVisible();
    expect(screen.getByRole('link', { name: title, current: 'page' })).toBeVisible();
  });

  it('replaces the app menu with its own, and leads back to the chat', async () => {
    visit('/settings');
    await screen.findByRole('navigation', { name: 'Settings sections' });
    expect(screen.queryByRole('navigation', { name: 'Main' })).toBeNull();

    fireEvent.click(screen.getByRole('link', { name: 'Back to chat' }));

    expect(
      await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED),
    ).toBeVisible();
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeVisible();
  });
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
    expect(await screen.findByText(/Viewing a past conversation/, {}, HOME_LOADED)).toBeVisible();
    expect(
      screen.getByRole('button', { name: 'Reply to Priya about Q3: switch conversation' }),
    ).toBeVisible();
  });
});

describe('Conversation', () => {
  it('shows the welcome message from the top on a short screen', async () => {
    vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(640);
    const scrollTop = vi.spyOn(Element.prototype, 'scrollTop', 'set');
    visit('/');
    await screen.findByRole('heading', { name: 'What would you like to do?' });
    await new Promise(requestAnimationFrame);
    expect(scrollTop).not.toHaveBeenCalledWith(640);
  });

  it('keeps starter tasks separate from an unsent draft', async () => {
    visit('/');
    const box = await screen.findByRole('textbox', { name: 'Message Hachi' });
    const starter = { name: 'Create a routine' };
    expect(screen.getByRole('button', starter)).toBeVisible();
    fireEvent.change(box, { target: { value: 'My unfinished message' } });
    expect(screen.queryByRole('button', starter)).toBeNull();
    fireEvent.change(box, { target: { value: '' } });
    expect(screen.getByRole('button', starter)).toBeVisible();
  });

  it('does not offer starter tasks when viewing a read-only conversation', async () => {
    visit('/?session=s2');
    await screen.findByText(/Viewing a past conversation/, {}, HOME_LOADED);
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
    visit('/?session=s2');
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
    visit('/?session=missing');
    await screen.findByText(/Session not found/);
    expect(await screen.findByRole('textbox', { name: 'Message Hachi' })).toBeVisible();
    expect(screen.queryByText(/Viewing a past conversation/)).toBeNull();
  });

  it('starts an editable conversation with New chat while reading history', async () => {
    visit('/?session=s2');
    await screen.findByText(/Viewing a past conversation/, {}, HOME_LOADED);
    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
    expect(await screen.findByRole('textbox', { name: 'Message Hachi' })).toBeVisible();
    expect(screen.queryByText(/Viewing a past conversation/)).toBeNull();
  });

  it('opens another conversation from the picker while reading history', async () => {
    visit('/?session=s2');
    await screen.findByText(/Viewing a past conversation/, {}, HOME_LOADED);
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
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    expect(screen.queryByRole('button', { name: 'Create a routine' })).toBeNull();
  });

  it('shows a pending decision on the dog, with no status line in the header', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    const label = 'Hachi is blocked and needs you';
    expect(screen.getByRole('img', { name: label })).toBeVisible();
    expect(within(screen.getByRole('main')).queryByText(label)).toBeNull();
    expect(screen.queryByText('Hachi is on watch')).toBeNull();
  });

  it('closes recent sessions on a second press and restores focus on Escape', async () => {
    visit('/');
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
    visit('/');
    const trigger = await screen.findByTitle(/switch conversation/);
    expect(screen.getByRole('button', { name: 'New chat' })).toBeVisible();

    fireEvent.click(trigger);
    const recent = screen.getByRole('group', { name: 'Recent sessions' });

    expect(within(recent).queryByRole('button', { name: /^New (chat|conversation)$/ })).toBeNull();
    expect(within(recent).getAllByRole('button')[0]).toHaveFocus();
  });

  it('titles a new chat New chat without repeating the button name', async () => {
    visit('/');
    await screen.findByTitle(/switch conversation/);

    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));

    const trigger = await screen.findByRole('button', { name: 'New chat: switch conversation' });
    expect(trigger).toHaveTextContent('New chat');
    expect(screen.getAllByRole('button', { name: 'New chat' })).toHaveLength(1);
  });
});

it('lets you open Home directly from an empty Review', async () => {
  visit('/review');
  const main = within(await screen.findByRole('main'));
  const link = await main.findByRole('link', { name: 'Start a conversation' });
  expect(link).toHaveAttribute('href', '/');
});

describe('Home', () => {
  const TOUR = 'Give me a quick tour of what you can do';

  it('lists Home as the current page in the sidebar', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
    const nav = within(screen.getByRole('navigation', { name: 'Main' }));

    expect(nav.getByRole('link', { name: 'Home' })).toHaveAttribute('aria-current', 'page');
    expect(nav.queryByRole('link', { name: 'Today' })).toBeNull();
    expect(nav.queryByRole('link', { name: 'Conversation' })).toBeNull();
  });

  it('welcomes you on a first visit and starts the tour', async () => {
    const startTask = vi.fn();
    useStore.setState({ sessions: [], startTask });
    visit('/');

    expect(
      await screen.findByRole('heading', { name: 'Welcome. Hachi is ready' }, HOME_LOADED),
    ).toBeVisible();
    expect(screen.getByText(/^Ask for anything below\./)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Take a quick tour' }));

    expect(startTask).toHaveBeenCalledWith(TOUR);
  });

  it('opens setup from the first-visit welcome', async () => {
    useStore.setState({ sessions: [] });
    visit('/');

    fireEvent.click(await screen.findByRole('button', { name: 'Connect your apps' }, HOME_LOADED));

    expect(screen.getByRole('button', { name: 'Close setup wizard' })).toBeVisible();
  });

  it.each([
    ['Hachi replies', { streaming: true }],
    ['a draft waits', { composer: 'half a thought' }],
  ])('holds the first-visit task starters back while %s (BB-292)', async (_, state) => {
    useStore.setState({ sessions: [], ...state });
    visit('/');

    expect(
      await screen.findByRole('button', { name: 'Connect your apps' }, HOME_LOADED),
    ).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Take a quick tour' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Create a routine' })).toBeNull();
  });

  it('asks what to do on a later empty chat, and holds its starters back while Hachi replies (BB-292)', async () => {
    visit('/');
    expect(
      await screen.findByRole('heading', { name: 'What would you like to do?' }, HOME_LOADED),
    ).toBeVisible();
    expect(screen.getByRole('button', { name: 'Create a routine' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Connect your apps' })).toBeNull();

    act(() => useStore.setState({ streaming: true }));

    expect(screen.queryByRole('button', { name: 'Create a routine' })).toBeNull();
  });

  it('does not welcome you as new before your conversations have loaded', async () => {
    useStore.setState({ sessions: [], loaded: { ...useStore.getState().loaded, sessions: false } });
    visit('/');

    expect(
      await screen.findByRole('heading', { name: 'What would you like to do?' }, HOME_LOADED),
    ).toBeVisible();
  });

  it('opens a /conversation link to a past session on Home', async () => {
    vi.mocked(loadSessionMessages).mockResolvedValueOnce([
      { id: 2, role: 'hachi', text: 'Archived reply', cards: [] },
    ]);
    visit('/conversation?session=s2');

    expect(await screen.findByText('Archived reply', {}, HOME_LOADED)).toBeVisible();
    expect(screen.getByText(/Viewing a past conversation/)).toBeVisible();
  });

  it('offers Home in the command palette', async () => {
    visit('/');
    await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);

    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });

    expect(screen.getByRole('option', { name: 'Go to Home' })).toBeVisible();
    expect(screen.queryByRole('option', { name: 'Go to Today' })).toBeNull();
    expect(screen.queryByRole('option', { name: 'Go to Conversation' })).toBeNull();
  });
});

it('marks the document while the chat is on the page, for styles outside the chat', async () => {
  visit('/');
  await screen.findByRole('textbox', { name: 'Message Hachi' }, HOME_LOADED);
  expect(document.documentElement).toHaveAttribute('data-chat');

  fireEvent.click(screen.getByRole('button', { name: /Today's budget/ }));
  await screen.findByRole('tab', { name: 'Spend', selected: true });

  expect(document.documentElement).not.toHaveAttribute('data-chat');
});
