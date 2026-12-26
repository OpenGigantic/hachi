// Deleting a conversation from the picker, on the real route with a fake gateway.

import '@testing-library/jest-dom/vitest';
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/data/client';
import { newSessionLive } from '../../lib/data/domains/chat';
import { useStore } from '../../lib/store/store';
import { routeTree } from '../../routeTree.gen';

const get = vi.hoisted(() => vi.fn());
const send = vi.hoisted(() => vi.fn());
vi.mock('../../lib/data/client', async (original) => ({
  ...(await original<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  getGatewayAccess: () => 'open',
  apiGet: get,
  apiSend: send,
}));
// Each turn ends at once.
vi.mock('../../lib/data/sse', () => ({
  streamSSE: vi.fn(async (_path: string, handlers: { onMessage: (message: object) => void }) => {
    const data = JSON.stringify({ event_type: 'session.chat.completed', payload: {} });
    handlers.onMessage({ id: '1', event: 'session.chat.completed', data });
  }),
}));

const PUNE = { id: 'saved-pune', title: 'Moving to Pune', total_turns: 1, ended_at: '' };
const DOG = { id: 'saved-dog', title: 'Bruno the dog', total_turns: 1, ended_at: '2026-10-28' };
const FACTS = [
  { id: 'profile:pref-1', text: 'The user lives in Pune.' },
  { id: 'profile:pref-2', text: 'The user moved in September.' },
];
const SAID: Record<string, string> = {
  'saved-pune': 'I moved to Pune last month.',
  'saved-dog': 'I have a dog called Bruno.',
};

let saved: (typeof PUNE)[];
let nextGatewayId: string;
let taught: () => Promise<{ items: object[] }>;

async function answerGet(path: string): Promise<unknown> {
  if (path === '/sessions') return saved;
  if (path === '/voice/config') return { configured: false };
  if (path.endsWith('/facts')) return taught();
  if (path === '/sessions/gateway-pune') return { session_id: 'saved-pune' };
  const said = SAID[path.split('/')[2]];
  if (path.endsWith('/messages')) return { messages: [{ role: 'user', content: said }] };
  if (path.endsWith('/events')) {
    return {
      events: [{ sequence: 1, event_type: 'session.turn.started', payload: { user_text: said } }],
    };
  }
  return [];
}

async function answerSend(method: string, path: string): Promise<unknown> {
  if (method === 'DELETE') saved = saved.filter((session) => !path.includes(session.id));
  if (path === '/sessions') return { session_id: nextGatewayId };
  if (path === '/sessions/gateway-pune/messages') saved = [PUNE, DOG];
  return { response: 'Noted.' };
}

beforeEach(() => {
  saved = [DOG];
  nextGatewayId = 'gateway-pune';
  taught = async () => ({ items: [] });
  vi.stubGlobal('scrollTo', vi.fn());
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  get.mockReset();
  get.mockImplementation(answerGet);
  send.mockReset();
  send.mockImplementation(answerSend);
});

afterEach(() => {
  cleanup();
  newSessionLive();
  useStore.setState(useStore.getInitialState(), true);
  vi.unstubAllGlobals();
});

function sendMessage(prompt: string) {
  act(() => useStore.getState().startTask(prompt));
}

async function visit(url: string) {
  const history = createMemoryHistory({ initialEntries: [url] });
  render(<RouterProvider router={createRouter({ routeTree, history })} />);
  const trigger = await screen.findByTitle(/switch conversation/);
  await waitFor(() => expect(useStore.getState().sessions).toHaveLength(saved.length));
  return trigger;
}

/** Start the conversation about Pune in this tab, and open the list of conversations. */
async function startConversation(url = '/') {
  const trigger = await visit(url);
  sendMessage(SAID['saved-pune']);
  await waitFor(() => expect(useStore.getState().sessions).toHaveLength(2));
  fireEvent.click(trigger);
  return trigger;
}

async function askToDelete(title: string) {
  const button = screen.getByRole('button', { name: `Delete ${title}` });
  fireEvent.mouseDown(button);
  fireEvent.click(button);
  const dialog = screen.getByRole('dialog', { name: 'Delete this conversation?' });
  await waitFor(() => expect(within(dialog).queryByText(/^Checking/)).toBeNull());
  return within(dialog);
}

const deletions = () => send.mock.calls.filter(([method]) => method === 'DELETE');
const log = () => within(screen.getByRole('main'));

describe('what the dialog says about facts', () => {
  it('says nothing about them when the conversation taught none', async () => {
    await startConversation();
    const dialog = await askToDelete(PUNE.title);
    expect(dialog.getByText(/deletes its messages/)).toHaveTextContent("This can't be undone.");
    expect(dialog.queryByText(/fact/i)).toBeNull();
    expect(dialog.queryByRole('switch')).toBeNull();
    expect(deletions()).toEqual([]);
  });

  it('counts them, shows them on demand, and keeps them unless the person asks', async () => {
    taught = async () => ({ items: FACTS });
    await startConversation();
    const dialog = await askToDelete(PUNE.title);
    expect(dialog.getByText(/learned 2 facts only from this conversation/)).toBeVisible();
    expect(dialog.queryByText(FACTS[0].text)).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: 'Show the facts' }));
    expect(dialog.getAllByRole('listitem').map((item) => item.textContent)).toEqual(
      FACTS.map((fact) => fact.text),
    );
    expect(dialog.getByRole('switch', { name: 'Also forget these 2 facts' })).not.toBeChecked();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Conversation deleted')).toBeVisible();
    expect(deletions()).toEqual([['DELETE', '/sessions/saved-pune']]);
  });

  it('forgets them when the person turns that on', async () => {
    taught = async () => ({ items: FACTS.slice(0, 1) });
    await startConversation();
    const dialog = await askToDelete(PUNE.title);
    fireEvent.click(dialog.getByRole('switch', { name: 'Also forget this fact' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText(/its facts forgotten/)).toBeVisible();
    expect(deletions()).toEqual([['DELETE', '/sessions/saved-pune?with_facts=true']]);
  });

  it('can still delete the conversation when they did not load', async () => {
    taught = () => Promise.reject(new Error('offline'));
    await startConversation();
    const dialog = await askToDelete(PUNE.title);
    expect(dialog.getByText(/couldn't check what it learned/)).toBeVisible();
    expect(dialog.queryByRole('switch')).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Conversation deleted')).toBeVisible();
  });
});

describe('the conversation on screen', () => {
  async function deleteAndSendAnother() {
    expect(await log().findAllByText(SAID['saved-pune'])).not.toEqual([]);
    const dialog = await askToDelete(PUNE.title);
    nextGatewayId = 'gateway-new';
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await screen.findByText('Conversation deleted');
    expect(log().queryAllByText(SAID['saved-pune'])).toEqual([]);
    expect(screen.getByTitle(/switch conversation/)).toHaveTextContent('New chat');
    sendMessage('Where do I live?');
    await waitFor(() =>
      expect(send.mock.lastCall?.[2]).toMatchObject({ prompt: 'Where do I live?' }),
    );
    return send.mock.lastCall?.[1];
  }

  it('goes away with its id when it started in this tab, under its gateway id (BB-472)', async () => {
    await startConversation();
    expect(await deleteAndSendAnother()).toBe('/sessions/gateway-new/messages');
  });

  it('goes away with its id when it was picked from the list, under its saved id', async () => {
    saved = [PUNE, DOG];
    fireEvent.click(await visit('/'));
    const list = within(screen.getByRole('group', { name: 'Recent sessions' }));
    fireEvent.click(list.getByRole('button', { name: /^Moving to Pune/ }));
    fireEvent.click(screen.getByTitle(/switch conversation/));
    expect(await deleteAndSendAnother()).toBe('/sessions/gateway-new/messages');
  });

  it('stays when another one is deleted', async () => {
    await startConversation();
    const dialog = await askToDelete(DOG.title);
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await screen.findByText('Conversation deleted');
    expect(log().getAllByText(SAID['saved-pune']).length).toBeGreaterThan(0);
    sendMessage('And my dog?');
    await waitFor(() => expect(send.mock.lastCall?.[1]).toBe('/sessions/gateway-pune/messages'));
  });

  it('goes away when it is a past one that is open for reading', async () => {
    await startConversation('/?session=saved-dog');
    expect(await screen.findByText(/Viewing a past conversation/)).toBeVisible();
    const dialog = await askToDelete(DOG.title);
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByText(/Viewing a past conversation/)).toBeNull());
    expect(screen.queryByText(SAID['saved-dog'])).toBeNull();
  });
});

describe('on a phone, where the menu has the list (BB-1125)', () => {
  /** Open a page at a phone's width, then its menu. */
  async function openMenu(url: string) {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)',
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    saved = [PUNE, DOG];
    const history = createMemoryHistory({ initialEntries: [url] });
    render(<RouterProvider router={createRouter({ routeTree, history })} />);
    const menu = await screen.findByRole('button', { name: 'Open navigation' });
    await waitFor(() => expect(useStore.getState().sessions).toHaveLength(2));
    fireEvent.click(menu);
    return menu;
  }

  it('asks, deletes, and leaves the focus on the menu button', async () => {
    const menu = await openMenu('/');
    const dialog = await askToDelete(DOG.title);
    expect(menu).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Conversation deleted')).toBeVisible();
    expect(deletions()).toEqual([['DELETE', '/sessions/saved-dog']]);
    expect(menu).toHaveFocus();
    fireEvent.click(menu);
    expect(screen.queryByRole('button', { name: DOG.title })).toBeNull();
    expect(screen.getByRole('button', { name: PUNE.title })).toBeVisible();
  });

  it('keeps the conversation when the person cancels', async () => {
    const menu = await openMenu('/');
    const dialog = await askToDelete(DOG.title);
    fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
    expect(menu).toHaveFocus();
    expect(deletions()).toEqual([]);
  });

  it('leaves the past conversation that is on screen when it is deleted', async () => {
    await openMenu('/?session=saved-dog');
    expect(await screen.findByText(/Viewing a past conversation/)).toBeVisible();
    const dialog = await askToDelete(DOG.title);
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByText(/Viewing a past conversation/)).toBeNull());
  });
});

describe('a deletion that fails', () => {
  it.each([
    [
      new ApiError(
        "The conversation wasn't deleted: database is locked",
        503,
        'service_unavailable',
      ),
      "The conversation wasn't deleted: database is locked",
    ],
    [new ApiError('Failed to fetch', 0, 'network_error'), /couldn't confirm/],
  ])('keeps the conversation and shows why (%s)', async (error, message) => {
    const trigger = await startConversation();
    const dialog = await askToDelete(PUNE.title);
    send.mockRejectedValueOnce(error);
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(dialog.getByRole('alert')).toHaveTextContent(message));
    fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
    expect(trigger).toHaveFocus();
    expect(screen.queryByText(/Conversation deleted/)).toBeNull();
    expect(log().getAllByText(SAID['saved-pune']).length).toBeGreaterThan(0);
    fireEvent.click(trigger);
    expect(screen.getByRole('button', { name: `Delete ${PUNE.title}` })).toBeVisible();
  });
});
