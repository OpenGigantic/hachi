// editMessage runs through the real send path; only the network is mocked, at
// src/lib/data, so the gateway's replies and refusals drive what the store shows.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const net = vi.hoisted(() => ({ apiGet: vi.fn(), apiSend: vi.fn(), streamSSE: vi.fn() }));
const get = net.apiGet;
const send = net.apiSend;

vi.mock('../../lib/data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: net.apiGet,
  apiSend: net.apiSend,
}));
vi.mock('../../lib/data/sse', () => ({ streamSSE: net.streamSSE }));

import { ApiError } from '../../lib/data/client';
import { getLiveSessionId } from '../../lib/data/domains/chat';
import type { ChatMessage } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import { deleteConversation, editMessage, forkConversation, loadTaughtFacts } from './data';

const LEFT = { id: 'other', title: 'Another one', ended_at: '2026-10-28' };

function you(id: number, text: string, turnId?: string): ChatMessage {
  return {
    id,
    role: 'you',
    text,
    cards: [],
    turn: turnId ? { sessionId: 'gw-1', turnId } : undefined,
  };
}

function hachi(id: number, text: string): ChatMessage {
  return { id, role: 'hachi', text, cards: [] };
}

const conversation = [
  you(1, 'q1', 'aaaa0001'),
  hachi(2, 'a1'),
  you(3, 'q2', 'aaaa0002'),
  hachi(4, 'a2'),
  you(5, 'q3', 'aaaa0003'),
  hachi(6, 'a3'),
];

/** Make the gateway answer each message send with *reply*, or throw what it throws. */
function gatewayAnswers(reply: () => unknown): void {
  net.apiSend.mockImplementation(async (_method: string, path: string) =>
    path === '/sessions' ? { accepted: true, session_id: 'gw-1' } : reply(),
  );
}

function sentBody(): unknown {
  return net.apiSend.mock.calls.find(([, path]) => String(path).endsWith('/messages'))?.[2];
}

function texts(): string[][] {
  return useStore.getState().messages.map((m) => [m.role, m.text]);
}

function toastMessages(): string[] {
  return useStore.getState().toasts.map((t) => t.message);
}

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue([LEFT]);
  net.apiSend.mockReset();
  net.apiSend.mockResolvedValue({ closed: true });
  net.streamSSE.mockReset().mockResolvedValue(undefined);
  gatewayAnswers(() => ({
    session_id: 'gw-1',
    response: 'reply to the edit',
    turn_id: 'bbbb0004',
  }));
  useStore.setState({
    sessions: [],
    dataMode: 'live',
    streaming: false,
    composer: 'my draft',
    toasts: [],
    messages: conversation,
  });
});

it('returns what only this conversation taught', async () => {
  const items = [{ id: 'profile:pref-1', text: 'The user lives in Pune.' }];
  get.mockResolvedValue({ items });
  expect(await loadTaughtFacts('a/b')).toEqual(items);
  expect(get).toHaveBeenCalledWith('/sessions/a%2Fb/facts');
});

describe('deleteConversation', () => {
  it('deletes by the saved id and reloads the list', async () => {
    await deleteConversation('a/b', false);
    expect(send.mock.calls).toEqual([['DELETE', '/sessions/a%2Fb']]);
    expect(useStore.getState().sessions.map((session) => session.id)).toEqual(['other']);
  });

  it('passes on what the gateway says about a deletion that failed', async () => {
    const reason = "The conversation wasn't deleted: database is locked";
    send.mockRejectedValue(new ApiError(reason, 503, 'service_unavailable'));
    await expect(deleteConversation('saved', true)).rejects.toThrow(reason);
    expect(send.mock.calls).toEqual([['DELETE', '/sessions/saved?with_facts=true']]);
  });

  it('does not claim that nothing was deleted when it cannot know', async () => {
    send.mockRejectedValue(new ApiError('Failed to fetch', 0, 'network_error'));
    await expect(deleteConversation('saved', false)).rejects.toThrow(/couldn't confirm/);
  });
});

describe('editMessage', () => {
  it('replaces the message and everything after it, then sends the edit as a rewind', async () => {
    editMessage(3, '  q2 edited  ');

    expect(texts()).toEqual([
      ['you', 'q1'],
      ['hachi', 'a1'],
      ['you', 'q2 edited'],
      ['hachi', ''],
    ]);
    expect(useStore.getState().messages[2].rewindTo).toBe('aaaa0002');
    expect(useStore.getState().composer).toBe('my draft');
    await vi.waitFor(() =>
      expect(sentBody()).toMatchObject({ prompt: 'q2 edited', rewind_to_turn_id: 'aaaa0002' }),
    );
    await vi.waitFor(() => expect(texts()[3]).toEqual(['hachi', 'reply to the edit']));
    expect(useStore.getState().messages[2].turn).toEqual({ sessionId: 'gw-1', turnId: 'bbbb0004' });
    expect(useStore.getState().messages[2].rewindTo).toBeUndefined();
  });

  it('does nothing while Hachi is replying', () => {
    useStore.setState({ streaming: true });

    editMessage(3, 'q2 edited');

    expect(useStore.getState().messages).toBe(conversation);
    expect(net.apiSend).not.toHaveBeenCalled();
  });

  it('does nothing for a message Hachi has no turn for', () => {
    const unbound = [you(1, 'q1'), hachi(2, 'a1')];
    useStore.setState({ messages: unbound });

    editMessage(1, 'q1 edited');

    expect(useStore.getState().messages).toBe(unbound);
    expect(net.apiSend).not.toHaveBeenCalled();
  });

  it('puts the conversation back when the gateway is busy, and says why', async () => {
    const busy = 'Hachi is still summarizing earlier messages. Try again in a moment.';
    gatewayAnswers(() => {
      throw new ApiError(busy, 409, 'memory_busy');
    });

    editMessage(3, 'q2 edited');

    await vi.waitFor(() => expect(useStore.getState().messages).toEqual(conversation));
    expect(useStore.getState().streaming).toBe(false);
    expect(toastMessages()).toEqual([busy]);
  });

  it('takes Edit away from messages the gateway can no longer rewind to', async () => {
    gatewayAnswers(() => {
      throw new ApiError("Hachi can't go back to that message anymore.", 409, 'turn_not_found');
    });

    editMessage(3, 'q2 edited');

    await vi.waitFor(() => expect(texts()).toEqual(conversation.map((m) => [m.role, m.text])));
    expect(useStore.getState().messages.map((m) => m.turn?.turnId)).toEqual([
      undefined,
      undefined,
      undefined,
      undefined,
      'aaaa0003',
      undefined,
    ]);
  });

  it.each([
    [
      'session_expired',
      410,
      "Session 'gw-1' is no longer active. Create a new session to continue.",
    ],
    ['unknown_session', 400, "Unknown session_id 'gw-1'"],
  ])(
    'puts the conversation back in plain words when the session ended (%s)',
    async (code, status, text) => {
      gatewayAnswers(() => {
        throw new ApiError(text, status, code);
      });

      editMessage(3, 'q2 edited');

      await vi.waitFor(() => expect(useStore.getState().messages).toEqual(conversation));
      expect(toastMessages()).toEqual([
        "This conversation's session has ended, so Hachi didn't change the message.",
      ]);
      expect(getLiveSessionId()).toBeNull();
    },
  );

  it('puts the conversation back, and resends nothing, when an ended session has no error code', async () => {
    gatewayAnswers(() => {
      throw new ApiError('session_expired', 410);
    });

    editMessage(3, 'q2 edited');

    await vi.waitFor(() => expect(useStore.getState().messages).toEqual(conversation));
    const sends = net.apiSend.mock.calls.filter(([, path]) => String(path).endsWith('/messages'));
    expect(sends).toHaveLength(1);
  });

  it('leaves a gateway error to the usual error and Retry', async () => {
    gatewayAnswers(() => {
      throw new ApiError('Something broke', 500);
    });

    editMessage(3, 'q2 edited');

    await vi.waitFor(() =>
      expect(texts()).toEqual([
        ['you', 'q1'],
        ['hachi', 'a1'],
        ['you', 'q2 edited'],
        ['hachi', 'Something went wrong. Please try again.'],
      ]),
    );
  });

  it('leaves another conversation alone when a refusal arrives after a switch', async () => {
    let refuse: (err: unknown) => void = () => undefined;
    net.apiSend.mockImplementation((_method: string, path: string) =>
      path === '/sessions'
        ? Promise.resolve({ accepted: true, session_id: 'gw-1' })
        : new Promise((_resolve, reject) => {
            refuse = reject;
          }),
    );
    const done = editMessage(3, 'q2 edited');
    await vi.waitFor(() => expect(sentBody()).toBeDefined());
    const other = [you(10, 'another conversation')];
    useStore.setState({ messages: other });

    refuse(new ApiError('No longer there', 409, 'turn_not_found'));
    await done;

    expect(useStore.getState().messages).toBe(other);
  });
});

describe('forkConversation', () => {
  it('posts to /sessions/{id}/fork, reloads sessions, and switches to the fork', async () => {
    const switchSession = vi.fn();
    useStore.setState({ switchSession });
    send.mockResolvedValue({
      session_id: 'forked-1',
      source_session_id: 'a/b',
      title: 'Fork: Chat',
      message_count: 2,
      turn_count: 1,
    });
    get.mockResolvedValue([{ id: 'forked-1', title: 'Fork: Chat', ended_at: null }, LEFT]);

    const created = await forkConversation('a/b', 'aaaa0001');

    expect(created).toBe('forked-1');
    expect(send).toHaveBeenCalledWith('POST', '/sessions/a%2Fb/fork', {
      up_to_turn_id: 'aaaa0001',
    });
    expect(switchSession).toHaveBeenCalledWith('forked-1');
    expect(toastMessages()).toContain('Conversation forked');
  });

  it('reports gateway errors cleanly and returns null', async () => {
    send.mockRejectedValue(new ApiError('Turn not found', 404));

    expect(await forkConversation('sess-1', 'deadbeef')).toBeNull();
    expect(toastMessages()).toContain('Turn not found');
  });
});
