// BB-1498: "Watch live" shows the task that was chosen, not the last one of the chat.

import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { startTaskLive, switchSessionLive } from '../../lib/data/domains/chat';
import { loadWork } from '../../lib/data/domains/work';
import type { SSEHandlers } from '../../lib/data/sse';
import { useStore } from '../../lib/store/store';
import { LiveRun } from './Run';

const { apiGet, apiSend, streamSSE } = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiSend: vi.fn(),
  streamSSE: vi.fn(),
}));

vi.mock('../../lib/data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet,
  apiSend,
}));

vi.mock('../../lib/data/sse', () => ({ streamSSE }));

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => () => undefined }));

const WOKEN = { run_id: '7f98ead7-1111', updated_at: '2026-12-30T09:00:00Z', detail: '' };
const INITIAL = useStore.getState();

let status = 'running';
let sequence = 10;

/** Let the gateway list one woken task of a conversation. */
async function listWokenTask(sessionId: string): Promise<number> {
  apiGet.mockImplementation(async (path: string) => {
    const run = { ...WOKEN, session_id: sessionId, status };
    if (path === '/runs') return { runs: [run] };
    if (path === `/runs/${WOKEN.run_id}`) return run;
    if (path === '/schedules') return { schedules: [] };
    if (path.endsWith('/events')) return { events: [] };
    return [];
  });
  await loadWork();
  return useStore.getState().runs[0].id;
}

/** Send an event of the woken turn, which no message from this page asked for. */
function receive(event_type: string, payload: Record<string, unknown> = {}): void {
  const [, handlers] = streamSSE.mock.lastCall as [string, SSEHandlers];
  sequence += 1;
  const data = JSON.stringify({ event_type, payload, turn_id: 'woken-turn' });
  act(() => handlers.onMessage({ id: String(sequence), event: event_type, data }));
}

describe('Watch live on a woken task (BB-1498)', () => {
  beforeEach(async () => {
    status = 'running';
    streamSSE.mockReturnValue(new Promise(() => undefined));
    apiGet.mockResolvedValue([]);
    apiSend.mockResolvedValue({ turn_id: 'first-turn', response: 'It waits.' });
    useStore.setState({ dataMode: 'live', messages: [], runView: null, toasts: [] });
    await switchSessionLive('chat-1');
    // The last task of the chat is over.
    const reply = { id: 7, role: 'hachi' as const, text: '', cards: [], routine: null };
    useStore.setState({ messages: [reply] });
    await startTaskLive('Book the trip', 7);
    expect(useStore.getState()).toMatchObject({ runDone: true });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
    useStore.setState(INITIAL, true);
  });

  it('follows the task from its start to its end', async () => {
    const id = await listWokenTask('chat-1');
    streamSSE.mockClear();

    useStore.getState().openRun(id, 'work');
    render(<LiveRun />);

    expect(screen.getByRole('heading', { name: 'Run 7f98ead7' })).toBeTruthy();
    expect(screen.getByText('Hachi is working')).toBeTruthy();
    expect(streamSSE.mock.lastCall?.[0]).toBe('/sessions/chat-1/stream');
    receive('session.chat.started', { request_id: null, user_input: 'Go on' });
    receive('tool.call.started', { name: 'book_trip' });
    expect(screen.getByRole('log').textContent).toContain('book_trip');
    expect(screen.getByText('Hachi is working')).toBeTruthy();
    receive('session.chat.completed');
    expect(screen.getByText('Hachi is resting')).toBeTruthy();
  });

  it('opens the conversation of a task from another chat, so that Stop ends that task', async () => {
    const id = await listWokenTask('chat-2');

    useStore.getState().openRun(id, 'work');
    render(<LiveRun />);
    await waitFor(() => expect(streamSSE.mock.lastCall?.[0]).toBe('/sessions/chat-2/stream'));

    expect(screen.getByRole('heading', { name: 'Run 7f98ead7' })).toBeTruthy();
    act(() => screen.getByRole('button', { name: 'Stop' }).click());
    expect(apiSend).toHaveBeenLastCalledWith('POST', '/sessions/chat-2/interrupt');
  });

  it('does not say that a task is at work when it has ended since the list was loaded', async () => {
    const id = await listWokenTask('chat-1');
    status = 'completed';

    useStore.getState().openRun(id, 'work');
    render(<LiveRun />);

    expect(await screen.findByText('Hachi is resting')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Run 7f98ead7' })).toBeTruthy();
  });
});
