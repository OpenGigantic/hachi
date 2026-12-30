// Where a fact came from, and forgetting it, on the real Memory route with a fake gateway.

import '@testing-library/jest-dom/vitest';
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/data/client';
import { useStore } from '../../lib/store/store';
import { useSignIn } from '../sign-in/store';
import { routeTree } from '../../routeTree.gen';

const get = vi.hoisted(() => vi.fn());
const send = vi.hoisted(() => vi.fn());
vi.mock('../../lib/data/client', async (original) => ({
  ...(await original<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: get,
  apiSend: send,
}));
vi.mock('../../lib/data/sse', () => ({ streamSSE: vi.fn(async () => {}) }));

const PUNE = { id: 'profile:pref-1', text: 'The user lives in Pune.', source: 'preference' };
const DOG = { id: 'profile:fact-2', text: 'The user has a dog.', source: 'fact' };
const SAID = {
  session_id: 'saved-1',
  said_at: '2026-10-28T12:00:00Z',
  text: 'I moved to Pune last month.',
};
const SOURCES = '/memory/facts/profile%3Apref-1/sources';

// The home route loads as its own chunk; under a full parallel test run that alone
// can pass Testing Library's default one-second wait.
const HOME_LOADED = { timeout: 5000 };

let facts: (typeof PUNE & { redacted?: boolean })[];
let sources: () => Promise<{ items: object[] }>;

beforeEach(() => {
  facts = [PUNE, DOG];
  sources = async () => ({ items: [SAID] });
  useSignIn.setState({ status: 'open' }); // The fake gateway has accepted the page.
  vi.stubGlobal('scrollTo', vi.fn());
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  get.mockReset();
  get.mockImplementation(async (path: string) => {
    if (path === '/memory') return { groups: [{ id: 'user_profile', title: 'About you', facts }] };
    if (path === SOURCES) return sources();
    if (path === '/sessions/saved-1/messages') {
      return { messages: [{ role: 'user', content: SAID.text }] };
    }
    return path === '/voice/config' ? { configured: false } : [];
  });
  send.mockReset();
  send.mockImplementation(async (method: string, path: string) => {
    if (method === 'DELETE') {
      facts = facts.filter((fact) => !path.includes(encodeURIComponent(fact.id)));
    }
    return { ok: true, kept_messages: 1, id: 'profile:new' };
  });
});

afterEach(() => {
  cleanup();
  useStore.setState(useStore.getInitialState(), true);
  vi.unstubAllGlobals();
});

async function openMemory() {
  const history = createMemoryHistory({ initialEntries: ['/memory'] });
  render(<RouterProvider router={createRouter({ routeTree, history })} />);
  return screen.findByRole('button', { name: `Why Hachi knows this: ${PUNE.text}` });
}

async function openDeleteDialog() {
  await openMemory();
  const [button] = screen.getAllByRole('button', { name: 'Delete fact' });
  button.focus();
  fireEvent.click(button);
  const dialog = screen.getByRole('dialog', { name: 'Delete this fact?' });
  await waitFor(() => expect(within(dialog).queryByText(/^Checking/)).toBeNull());
  return within(dialog);
}

const cardText = () => screen.queryByText(PUNE.text, { ignore: '[role=dialog] *' });

describe('where a fact came from', () => {
  it('asks the gateway only when the person opens it', async () => {
    const toggle = await openMemory();
    expect(get.mock.calls.filter(([path]) => String(path).includes('/sources'))).toEqual([]);
    fireEvent.click(toggle);
    expect(await screen.findByText('You said this on 28 October 2026')).toBeVisible();
    expect(screen.getByText(SAID.text)).toBeVisible();
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(get.mock.calls.filter(([path]) => String(path).includes('/sources'))).toHaveLength(1);
  });

  it('links to the conversation of the message', async () => {
    fireEvent.click(await openMemory());
    fireEvent.click(await screen.findByRole('link', { name: 'Open the conversation' }));
    expect(await screen.findByText(/Viewing a past conversation/, {}, HOME_LOADED)).toBeVisible();
    expect(await screen.findByText(SAID.text)).toBeVisible();
  });

  it('lists every message, in the order of the gateway', async () => {
    const later = { ...SAID, said_at: '2026-11-02T12:00:00Z', text: 'Still in Pune.' };
    sources = async () => ({ items: [SAID, later] });
    fireEvent.click(await openMemory());
    await screen.findByText(later.text);
    const said = screen.getAllByText(/^You said this on/).map((line) => line.textContent);
    expect(said).toEqual(['You said this on 28 October 2026', 'You said this on 2 November 2026']);
  });

  it('says so when the message is in another caller’s conversation', async () => {
    sources = async () => ({ items: [{ ...SAID, text: null }] });
    fireEvent.click(await openMemory());
    expect(await screen.findByText(/another app or person started/)).toHaveTextContent(
      '28 October 2026',
    );
    expect(screen.queryByRole('link', { name: 'Open the conversation' })).toBeNull();
  });

  it('says that the message is not known when the list is empty', async () => {
    sources = async () => ({ items: [] });
    fireEvent.click(await openMemory());
    expect(await screen.findByText(/doesn't know which message this came from/)).toBeVisible();
  });

  it('loads again after a failure when it is opened again', async () => {
    sources = () => Promise.reject(new Error('offline'));
    const toggle = await openMemory();
    fireEvent.click(toggle);
    expect(await screen.findByText(/This didn't load/)).toBeVisible();
    sources = async () => ({ items: [SAID] });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(await screen.findByText(SAID.text)).toBeVisible();
  });
});

describe('deleting a fact', () => {
  it('says what happens and keeps the messages unless the person asks', async () => {
    const dialog = await openDeleteDialog();
    expect(dialog.getByText(/stops using the message it came from/)).toHaveTextContent(
      'That message stays readable in its conversation.',
    );
    expect(dialog.getByRole('switch', { name: /This can't be undone/ })).not.toBeChecked();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(cardText()).toBeNull());
    expect(send.mock.calls).toEqual([['DELETE', '/memory/facts/profile%3Apref-1']]);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByText(DOG.text)).toBeVisible();
    expect(screen.getByText('Fact forgotten')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Memory' })).toHaveFocus();
  });

  it('erases the messages when the person turns that on, and offers no undo', async () => {
    const dialog = await openDeleteDialog();
    fireEvent.click(dialog.getByRole('switch', { name: /erase the text of that message/ }));
    expect(dialog.queryByText(/stays readable/)).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText(/its messages erased/)).toBeVisible();
    expect(send.mock.calls).toEqual([
      ['DELETE', '/memory/facts/profile%3Apref-1?erase_messages=true'],
    ]);
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
  });

  it('offers neither undo nor an edit for a fact with a hidden secret', async () => {
    // Both would save the placeholder in place of the secret (BB-1503).
    facts = [{ ...PUNE, redacted: true }, DOG];
    const dialog = await openDeleteDialog();
    expect(screen.getAllByRole('button', { name: 'Edit fact', hidden: true })).toHaveLength(1);
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Fact forgotten')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
  });

  it('saves the fact again on undo', async () => {
    const dialog = await openDeleteDialog();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
    await waitFor(() =>
      expect(send).toHaveBeenLastCalledWith('POST', '/memory/facts', {
        group: 'user_profile',
        text: PUNE.text,
      }),
    );
  });

  it('does not offer to erase messages when none is known', async () => {
    sources = async () => ({ items: [] });
    const dialog = await openDeleteDialog();
    expect(dialog.getByText(/doesn't know which message/)).toBeVisible();
    expect(dialog.queryByRole('switch')).toBeNull();
    expect(dialog.getByRole('button', { name: 'Delete' })).toBeEnabled();
  });

  it('does not offer to erase messages that are in another caller’s conversation', async () => {
    sources = async () => ({ items: [SAID, { ...SAID, text: null }] });
    const dialog = await openDeleteDialog();
    expect(dialog.getByText(/can't erase the text here/)).toBeVisible();
    expect(dialog.queryByRole('switch')).toBeNull();
  });

  it('can still delete the fact when its messages did not load', async () => {
    sources = () => Promise.reject(new Error('offline'));
    const dialog = await openDeleteDialog();
    expect(dialog.queryByRole('switch')).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(cardText()).toBeNull());
  });

  it.each([
    [
      'the gateway refuses to erase the messages',
      () => Promise.reject(new ApiError('access denied', 403, 'forbidden')),
      /Nothing was erased or forgotten/,
    ],
    [
      'the gateway answers that nothing was deleted',
      () => Promise.resolve({ ok: false, error: 'no such fact' }),
      /wasn't deleted: no such fact/,
    ],
    [
      'the gateway is out of reach',
      () => Promise.reject(new ApiError('Failed to fetch', 0, 'network_error')),
      /couldn't confirm/,
    ],
  ])('keeps the fact and shows the error when %s', async (_case, answer, message) => {
    const dialog = await openDeleteDialog();
    send.mockImplementationOnce(answer);
    const confirm = dialog.getByRole('button', { name: 'Delete' });
    confirm.focus();
    fireEvent.click(confirm);
    expect(await dialog.findByText(message)).toBeVisible();
    expect(dialog.getByRole('alert')).toHaveTextContent(message);
    expect(dialog.getByRole('button', { name: 'Delete' })).toHaveFocus();
    fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
    expect(cardText()).toBeVisible();
    expect(screen.queryByText(/Fact forgotten/)).toBeNull();
  });

  it('returns the focus to the button when the person cancels with Escape', async () => {
    await openDeleteDialog();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Delete fact' })[0]).toHaveFocus();
    expect(send).not.toHaveBeenCalled();
  });

  it('stays open while the deletion runs', async () => {
    const dialog = await openDeleteDialog();
    let finish = (_answer: object) => {};
    send.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }));
    const busy = await dialog.findByRole('button', { name: 'Deleting…' });
    fireEvent.click(busy);
    fireEvent.keyDown(busy, { key: 'Escape' });
    expect(screen.getByRole('dialog')).toBeVisible();
    expect(dialog.getByRole('switch')).toBeDisabled();
    expect(cardText()).toBeVisible();
    expect(send).toHaveBeenCalledTimes(1);
    finish({ ok: true });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});
