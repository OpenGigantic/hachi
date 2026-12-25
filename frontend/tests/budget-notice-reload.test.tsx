// The spending cap notice has to outlive the app's own reloads. The gateway sends it
// once, live, and never lists it in the history it rebuilds from the saved messages.

import '@testing-library/jest-dom/vitest';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { SSEHandlers } from '../src/lib/data/sse';

const NOTICE =
  "Your daily spending cap can't stop this model, because Hachi has no price for model-x.";

interface GatewayEvent {
  event_type: string;
  payload: Record<string, unknown>;
  time: string;
}

const gateway = vi.hoisted(() => ({
  /** Rebuilt history by saved session id, newest conversation first. */
  saved: new Map<string, unknown[]>(),
  /** What the open stream sends for the next turn. */
  live: [] as unknown[],
  historyReads: [] as string[],
  clock: 0,
}));

vi.mock('../src/lib/data/client', async (original) => ({
  ...(await original<typeof import('../src/lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: vi.fn(async (path: string) => {
    if (path === '/sessions') {
      return [...gateway.saved.keys()].map((id) => ({ id, title: `Title of ${id}` }));
    }
    const id = /^\/sessions\/(.+)\/events$/.exec(path)?.[1];
    if (id === undefined) return path === '/voice/config' ? { configured: false } : {};
    gateway.historyReads.push(id);
    const events = (gateway.saved.get(id) ?? []).map((event, index) => ({
      ...(event as GatewayEvent),
      sequence: index + 1,
    }));
    return { session_id: id, events, next_sequence: events.length };
  }),
  apiSend: vi.fn(async () => ({ session_id: 'gateway-uuid', response: '' })),
}));

vi.mock('../src/lib/data/sse', () => ({
  streamSSE: vi.fn(async (_path: string, handlers: SSEHandlers) => {
    for (const event of gateway.live.splice(0)) {
      const { event_type } = event as GatewayEvent;
      handlers.onMessage({ id: '', event: event_type, data: JSON.stringify(event) });
    }
    handlers.onClose?.();
  }),
}));

vi.mock('@tanstack/react-router', async (original) => ({
  ...(await original<typeof import('@tanstack/react-router')>()),
  useSearch: () => ({}),
  useNavigate: () => vi.fn(),
}));

function at(event_type: string, payload: Record<string, unknown>): GatewayEvent {
  gateway.clock += 1000;
  return { event_type, payload, time: new Date(gateway.clock).toISOString() };
}

/** Load the app from scratch, the way a page load does, and return its store. */
async function openPage() {
  cleanup();
  vi.resetModules();
  const { useStore } = await import('../src/lib/store/store');
  const { Conversation } = await import('../src/features/conversation/Conversation');
  render(<Conversation />);
  return useStore;
}

type Store = Awaited<ReturnType<typeof openPage>>;

/** Save a finished turn. The gateway saves both messages when the turn ends. */
function saveTurn(sessionId: string, prompt: string, reply: string) {
  const turn = [
    at('session.turn.started', { user_text: prompt }),
    at('text.stream.delta', { text: reply }),
    at('session.chat.completed', { model: 'model-x' }),
  ];
  gateway.saved.set(sessionId, [...(gateway.saved.get(sessionId) ?? []), ...turn]);
}

/** Send a prompt, and answer it live before the gateway saves the turn. */
async function takeTurn(
  store: Store,
  sessionId: string,
  { prompt, reply, notice }: { prompt: string; reply: string; notice?: string },
) {
  const stamp = { session_id: sessionId, trace_id: 't1' };
  gateway.live = [
    at('session.chat.started', { ...stamp, prompt_preview: prompt }),
    ...(notice ? [at('budget.unenforced', { ...stamp, message: notice })] : []),
    at('text.stream.delta', { ...stamp, text: reply }),
    at('session.chat.completed', { ...stamp, model: 'model-x' }),
  ];
  saveTurn(sessionId, prompt, reply);
  await act(async () => {
    store.getState().startTask(prompt);
  });
  await waitFor(() => expect(store.getState().streaming).toBe(false));
}

async function historyReadOf(sessionId: string) {
  await waitFor(() => expect(gateway.historyReads).toContain(sessionId));
  await act(async () => {});
}

/** Find a reply in the transcript, and not its copy in the screen reader announcement. */
async function findReply(text: string): Promise<HTMLElement> {
  return waitFor(() => {
    const matches = screen.getAllByText(text);
    const reply = matches.map((el) => el.closest<HTMLElement>('[class*="hachiMessage"]'));
    const shown = reply.find((el) => el !== null);
    if (!shown) throw new Error(`the transcript has no reply "${text}"`);
    return shown;
  });
}

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  Object.assign(gateway, { live: [], historyReads: [], clock: Date.UTC(2026, 11, 23) });
  gateway.saved.clear();
  HTMLElement.prototype.scrollIntoView = vi.fn();
});

afterEach(cleanup);

it('stays on its reply when the app reloads the conversation after the first turn', async () => {
  const store = await openPage();
  await takeTurn(store, 'saved-1', { prompt: 'hello', reply: 'First answer.', notice: NOTICE });
  await historyReadOf('saved-1');

  expect(screen.getAllByText(NOTICE)).toHaveLength(1);
  expect(within(await findReply('First answer.')).getByText(NOTICE)).toBeVisible();
});

it('stays on the reply it arrived with when the same prompt was sent before and after', async () => {
  saveTurn('saved-1', 'continue', 'Earlier answer.');
  const store = await openPage();
  await findReply('Earlier answer.');
  await takeTurn(store, 'saved-1', { prompt: 'continue', reply: 'New answer.', notice: NOTICE });
  await takeTurn(store, 'saved-1', { prompt: 'continue', reply: 'Later answer.' });

  gateway.historyReads = [];
  await act(async () => store.getState().switchSession('saved-1'));
  await historyReadOf('saved-1');

  expect(screen.getAllByText(NOTICE)).toHaveLength(1);
  expect(within(await findReply('New answer.')).getByText(NOTICE)).toBeVisible();
});

it('does not follow the user to another conversation, and is there when they return', async () => {
  const store = await openPage();
  await takeTurn(store, 'saved-1', { prompt: 'hello', reply: 'First answer.', notice: NOTICE });
  await historyReadOf('saved-1');
  saveTurn('saved-2', 'hello', 'Answer from elsewhere.');

  await act(async () => store.getState().switchSession('saved-2'));
  await findReply('Answer from elsewhere.');
  expect(screen.queryByText(NOTICE)).toBeNull();

  await act(async () => store.getState().switchSession('saved-1'));
  await findReply('First answer.');
  expect(screen.getAllByText(NOTICE)).toHaveLength(1);
});

it('is still there after a page refresh in the same tab', async () => {
  const store = await openPage();
  await takeTurn(store, 'saved-1', { prompt: 'hello', reply: 'First answer.', notice: NOTICE });
  await historyReadOf('saved-1');

  await openPage();
  await findReply('First answer.');
  expect(screen.getAllByText(NOTICE)).toHaveLength(1);
});
