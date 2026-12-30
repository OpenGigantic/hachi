import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useStore } from '../../store/store';

const notice = 'The task was stopped before it was finished.';

type Event = [string, Record<string, unknown>];

/** A gateway that keeps one event log, and streams what follows the reader's cursor. */
function fakeGateway({ interruptStatus = 200, interrupted = true } = {}) {
  const log: string[] = [];
  const readers = new Set<{ next: number; send: (frame: string) => void }>();
  const interrupts: string[] = [];
  const catchUp = () => {
    for (const reader of readers) {
      for (; reader.next < log.length; reader.next += 1) reader.send(log[reader.next] ?? '');
    }
  };
  const add = (...events: Event[]) => {
    for (const [event_type, payload] of events) {
      const data = JSON.stringify({ event_type, payload });
      log.push(`id: ${log.length + 1}\nevent: ${event_type}\ndata: ${data}\n\n`);
    }
    catchUp();
  };
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json' },
    });

  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://gateway.test');
    if (url.pathname.endsWith('/stream')) {
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => {
          const reader = {
            next: Number(url.searchParams.get('after')),
            send: (frame: string) => controller.enqueue(new TextEncoder().encode(frame)),
          };
          readers.add(reader);
          init?.signal?.addEventListener('abort', () => {
            readers.delete(reader);
            controller.error(new DOMException('aborted', 'AbortError'));
          });
          catchUp();
        },
      });
      return new Response(body);
    }
    if (url.pathname.endsWith('/interrupt')) {
      interrupts.push(url.pathname);
      return interruptStatus === 200
        ? json({ interrupted })
        : json({ code: 'internal', message: 'The gateway is busy.' }, interruptStatus);
    }
    if (url.pathname.endsWith('/messages')) return new Promise<Response>(() => {});
    if (url.pathname.endsWith('/sessions')) return json({ session_id: 's1' });
    return json([]);
  });
  return { add, interrupts, isStreaming: () => readers.size > 0 };
}

const replies = () =>
  useStore
    .getState()
    .messages.filter((m) => m.role === 'hachi')
    .map((m) => m.text);

/** Send a message, and wait until the page follows its turn. */
async function send(text: string, gateway: ReturnType<typeof fakeGateway>) {
  useStore.getState().sendMessage(text);
  await vi.waitFor(() => expect(gateway.isStreaming()).toBe(true));
}

describe('Stop in a conversation (BB-375)', () => {
  beforeEach(() => {
    sessionStorage.clear();
    useStore.setState({ dataMode: 'live', streaming: false, messages: [] });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('says in the reply that the turn was stopped', async () => {
    const gateway = fakeGateway();
    await send('do it', gateway);

    useStore.getState().stopStreaming();
    gateway.add(['session.chat.completed', { outcome: 'cancelled', notice }]);

    await vi.waitFor(() => expect(replies()).toEqual([notice]));
    expect(gateway.interrupts).toHaveLength(1);
  });

  it('does not end the next turn with the end of the stopped one', async () => {
    const gateway = fakeGateway();
    await send('do it', gateway);

    useStore.getState().stopStreaming();
    await send('do something else', gateway);
    gateway.add(
      ['text.stream.delta', { text: 'late' }],
      ['session.chat.completed', { outcome: 'cancelled', notice }],
      ['session.chat.started', {}],
      ['text.stream.delta', { text: 'Done.' }],
      ['session.chat.completed', { outcome: 'finished' }],
    );

    await vi.waitFor(() => expect(replies().at(-1)).toBe('Done.'));
    expect(useStore.getState().streaming).toBe(false);
  });

  it.each([
    ['refuses', { interruptStatus: 503 }, 'The gateway is busy.'],
    [
      'has no such turn',
      { interrupted: false },
      "The gateway doesn't run this conversation anymore.",
    ],
  ])('says so when the gateway %s', async (_case, answer, reason) => {
    const gateway = fakeGateway(answer);
    await send('do it', gateway);

    useStore.getState().stopStreaming();

    await vi.waitFor(() =>
      expect(
        useStore
          .getState()
          .toasts.map((t) => t.message)
          .join(),
      ).toContain(`Could not stop the task. ${reason}`),
    );
  });
});
