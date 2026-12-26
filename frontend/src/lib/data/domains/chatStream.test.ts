import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { type SSEHandlers, streamSSE } from '../sse';
import { ConversationStream } from './chatStream';
import type { TurnEvent } from './chatTranscript';

vi.mock('../sse', () => ({ streamSSE: vi.fn() }));

interface Connection {
  after: unknown;
  handlers: SSEHandlers;
  end: () => void;
}

let connections: Connection[];
let batches: TurnEvent[][];
let isWaiting: boolean;
const onLost = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  connections = [];
  batches = [];
  isWaiting = false;
  onLost.mockReset();
  vi.mocked(streamSSE).mockImplementation(
    (_path, handlers, options) =>
      new Promise<void>((resolve) => {
        connections.push({ after: options?.params?.after, handlers, end: resolve });
        options?.signal?.addEventListener('abort', () => resolve());
      }),
  );
});
afterEach(() => {
  vi.useRealTimers();
});

function follow(isWatched: boolean): ConversationStream {
  const stream = new ConversationStream('s1', 7, isWatched, {
    onEvents: (events) => batches.push(events),
    onOpen: () => {},
    onLost,
    isWaiting: () => isWaiting,
  });
  stream.open();
  return stream;
}

function send(connection: Connection | undefined, id: number, type: string, text = '') {
  const data = JSON.stringify({ event_type: type, turn_id: 't1', payload: { text } });
  connection?.handlers.onMessage({ id: String(id), event: type, data });
}

describe('ConversationStream', () => {
  it('delivers the text of one frame at once, before the event that follows it', () => {
    follow(true);
    for (let id = 8; id < 108; id += 1) send(connections[0], id, 'text.stream.delta', 'a');
    expect(batches).toEqual([]);
    vi.advanceTimersByTime(20);
    expect(batches).toHaveLength(1);
    expect(batches[0]).toMatchObject([{ payload: { text: 'a'.repeat(100) } }]);

    send(connections[0], 108, 'text.stream.delta', 'b');
    send(connections[0], 109, 'session.chat.completed');
    expect(batches[1]).toMatchObject([
      { payload: { text: 'b' } },
      { event_type: 'session.chat.completed' },
    ]);
  });

  it('goes on after the last event when the gateway ends the connection', async () => {
    follow(true);
    send(connections[0], 12, 'session.chat.completed');
    connections[0]?.end();
    await vi.advanceTimersByTimeAsync(1500);

    expect(connections.map(({ after }) => after)).toEqual([7, 12]);
    expect(onLost).not.toHaveBeenCalled();
  });

  it('waits longer each time that the gateway cannot be reached', async () => {
    follow(true);
    for (let i = 0; i < 6; i += 1) {
      connections.at(-1)?.handlers.onError?.(new TypeError('Failed to fetch'));
      connections.at(-1)?.end();
      await vi.advanceTimersByTimeAsync(5000);
    }

    expect(onLost.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(connections.length).toBeLessThan(6);
  });

  it('takes nothing from a connection that another one has replaced', () => {
    const stream = follow(true);
    stream.open();
    send(connections[0], 8, 'session.chat.completed');

    expect(batches).toEqual([]);
    expect(connections).toHaveLength(2);
  });

  it('stays open unwatched only while something is waited for', async () => {
    isWaiting = true;
    const stream = follow(true);
    stream.setWatched(false);
    send(connections[0], 8, 'session.chat.completed');
    expect(batches).toHaveLength(1);

    isWaiting = false;
    stream.setWatched(false);
    send(connections[0], 9, 'session.chat.completed');
    expect(batches).toHaveLength(1);

    stream.setWatched(true);
    expect(connections.map(({ after }) => after)).toEqual([7, 8]);
  });
});
