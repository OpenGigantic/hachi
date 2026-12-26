// startTaskLive carries an edit's rewind, records the turn each send ran under, and
// lets the caller handle a failed send. The network is mocked at src/lib/data.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const net = vi.hoisted(() => ({ apiGet: vi.fn(), apiSend: vi.fn(), streamSSE: vi.fn() }));

vi.mock('../client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../client')>()),
  USE_MOCKS: false,
  apiGet: net.apiGet,
  apiSend: net.apiSend,
}));
vi.mock('../sse', () => ({ streamSSE: net.streamSSE }));

import { ApiError } from '../client';
import { useStore } from '../../store/store';
import type { ChatMessage } from '../types';
import {
  getLiveSessionId,
  loadConversationHistory,
  startTaskLive,
  switchSessionLive,
} from './chat';

const question: ChatMessage = { id: 1, role: 'you', text: 'q1', cards: [] };
const pending: ChatMessage = { id: 2, role: 'hachi', text: '', cards: [] };

function gatewayReplies(messageReply: () => unknown): void {
  net.apiSend.mockImplementation(async (_method: string, path: string) =>
    path === '/sessions' ? { accepted: true, session_id: 'gw-1' } : messageReply(),
  );
}

function sentBody(): unknown {
  const call = net.apiSend.mock.calls.find(([, path]) => path === '/sessions/gw-1/messages');
  return call?.[2];
}

beforeEach(() => {
  net.streamSSE.mockResolvedValue(undefined);
  gatewayReplies(() => ({ session_id: 'gw-1', response: 'reply', turn_id: '0123abcd' }));
  useStore.setState({ dataMode: 'live', streaming: true, messages: [question, pending] });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('startTaskLive', () => {
  it('sends the turn an edit replaces with its prompt', async () => {
    await startTaskLive('q1 edited', 2, [], { rewindTo: 'aaaa0001' });

    await vi.waitFor(() => expect(sentBody()).toBeDefined());
    expect(sentBody()).toMatchObject({ prompt: 'q1 edited', rewind_to_turn_id: 'aaaa0001' });
  });

  it('records the turn the gateway ran on the message you sent', async () => {
    await startTaskLive('q1', 2);

    await vi.waitFor(() =>
      expect(useStore.getState().messages[0].turn).toEqual({
        sessionId: 'gw-1',
        turnId: '0123abcd',
      }),
    );
    expect(getLiveSessionId()).toBe('gw-1');
  });

  it('leaves a failed send to the caller when the caller handles it', async () => {
    gatewayReplies(() => {
      throw new ApiError('Hachi can’t go back to that message anymore.', 409, 'turn_not_found');
    });
    const onFailure = vi
      .fn<(err: unknown, sessionEnded: boolean) => boolean>()
      .mockReturnValue(true);

    await startTaskLive('q1 edited', 2, [], { rewindTo: 'aaaa0001', onFailure });

    expect(onFailure).toHaveBeenCalledWith(expect.any(ApiError), false);
    expect(useStore.getState().messages[1].text).toBe('');
  });

  it('drops an ended session before the caller handles the failure, and resends nothing', async () => {
    gatewayReplies(() => {
      throw new ApiError("Session 'gw-1' is no longer active.", 410, 'session_expired');
    });
    const onFailure = vi
      .fn<(err: unknown, sessionEnded: boolean) => boolean>()
      .mockReturnValue(true);

    await startTaskLive('q1 edited', 2, [], { rewindTo: 'aaaa0001', onFailure });

    expect(onFailure).toHaveBeenCalledWith(expect.any(ApiError), true);
    expect(getLiveSessionId()).toBeNull();
    const sends = net.apiSend.mock.calls.filter(([, path]) => String(path).endsWith('/messages'));
    expect(sends).toHaveLength(1);
  });

  it('shows the usual error when the caller leaves a failure to it', async () => {
    gatewayReplies(() => {
      throw new ApiError('Something broke', 500);
    });

    await startTaskLive('q1', 2, [], { onFailure: () => false });

    await vi.waitFor(() =>
      expect(useStore.getState().messages[1].text).toBe('Something went wrong. Please try again.'),
    );
  });
});

describe('loadConversationHistory', () => {
  it('keeps the turns of the conversation on screen when its history reloads', async () => {
    const turn = { sessionId: 'gw-1', turnId: '0123abcd' };
    useStore.setState({
      streaming: false,
      sessions: [{ id: 'st-1', title: 'q1', turns: 1, model: 'm', date: 'today', active: true }],
      messages: [
        { ...question, turn },
        { ...pending, text: 'reply' },
      ],
    });
    net.apiGet.mockResolvedValue({
      session_id: 'st-1',
      next_sequence: 3,
      events: [
        { sequence: 1, event_type: 'session.turn.started', payload: { user_text: 'q1' }, time: '' },
        { sequence: 2, event_type: 'text.stream.delta', payload: { text: 'reply' }, time: '' },
        { sequence: 3, event_type: 'session.chat.completed', payload: {}, time: '' },
      ],
    });

    await loadConversationHistory();

    const [sent, reply] = useStore.getState().messages;
    expect(reply.text).toBe('reply');
    expect(sent.turn).toEqual(turn);
  });

  it('names the turns of a conversation from before the page was opened', async () => {
    useStore.setState({ streaming: false, messages: [], sessions: [] });
    const events = ['0123abcd', '4567ef01'].flatMap((turn_id, index) => [
      { event_type: 'session.turn.started', payload: { user_text: `q${index}` }, turn_id },
      { event_type: 'text.stream.delta', payload: { text: `reply ${index}` }, turn_id },
      { event_type: 'session.chat.completed', payload: {}, turn_id },
    ]);
    net.apiGet.mockResolvedValue({
      session_id: 'st-2',
      next_sequence: events.length,
      events: events.map((event, index) => ({ ...event, sequence: index + 1, time: '' })),
    });

    await switchSessionLive('st-2');

    const { messages } = useStore.getState();
    expect(messages.map((message) => message.turn)).toEqual([
      { sessionId: 'st-2', turnId: '0123abcd' },
      undefined,
      { sessionId: 'st-2', turnId: '4567ef01' },
      undefined,
    ]);
    expect(getLiveSessionId()).toBe('st-2');
  });
});
