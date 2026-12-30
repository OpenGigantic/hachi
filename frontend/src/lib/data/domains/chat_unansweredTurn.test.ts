import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { reconstructMessagesFromEvents, startTaskLive } from './chat';
import { useStore } from '../../store/store';

const notice = 'The model sent an empty reply. Send the message again.';
// Each test has its own bubble, because the stream of the last one can close late.
let bubbleId = 9001;

type Event = [string, Record<string, unknown>];

/** A gateway that answers one prompt, and streams the given events first. */
function fakeGateway(answer: { status: number; body: unknown }, ...events: Event[]) {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json' },
    });
  let streamed!: () => void;
  const wasStreamed = new Promise<void>((resolve) => {
    streamed = resolve;
  });

  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/stream')) {
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => {
          for (const [event_type, payload] of events) {
            controller.enqueue(
              new TextEncoder().encode(
                `event: ${event_type}\ndata: ${JSON.stringify({ event_type, payload })}\n\n`,
              ),
            );
          }
          streamed();
        },
      });
      return new Response(body);
    }
    if (url.endsWith('/messages')) {
      await wasStreamed;
      // The page reads the events before the answer, as it does when the turn takes time.
      await new Promise((resolve) => setTimeout(resolve, 20));
      return json(answer.body, answer.status);
    }
    if (url.endsWith('/sessions')) return json({ session_id: 's1' });
    return json([]);
  });
}

/** Send one prompt, and return Hachi's bubble once the turn is over. */
async function bubbleAfterTurn() {
  startTaskLive('do it', bubbleId);
  await vi.waitFor(() => expect(useStore.getState().streaming).toBe(false), { timeout: 4000 });
  return useStore.getState().messages.find((m) => m.id === bubbleId);
}

describe('a turn that ended without an answer (BB-374)', () => {
  beforeEach(() => {
    bubbleId += 10;
    useStore.setState({
      dataMode: 'live',
      streaming: true,
      messages: [
        { id: bubbleId - 1, role: 'you', text: 'do it', cards: [] },
        { id: bubbleId, role: 'hachi', text: '', cards: [] },
      ],
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('says why when the stream reports the end of the turn', async () => {
    fakeGateway({ status: 200, body: { response: '', outcome: 'empty', notice } }, [
      'session.chat.completed',
      { outcome: 'empty', notice },
    ]);

    expect((await bubbleAfterTurn())?.text).toBe(notice);
  });

  it('says why after the text that was streamed', async () => {
    fakeGateway(
      { status: 200, body: { response: '[MARKER] why', outcome: 'step_limit', notice } },
      ['text.stream.delta', { text: 'I will look.' }],
      ['session.chat.completed', { outcome: 'step_limit', notice }],
    );

    expect((await bubbleAfterTurn())?.text).toBe(`I will look.\n\n${notice}`);
  });

  it('replaces the start of an answer that the model declined to finish (BB-650)', async () => {
    fakeGateway(
      { status: 200, body: { response: '[DECLINED]', outcome: 'declined', notice } },
      ['text.stream.delta', { text: 'First, take a' }],
      ['session.chat.completed', { outcome: 'declined', notice }],
    );

    expect((await bubbleAfterTurn())?.text).toBe(notice);
  });

  it('replaces it too when only the answer to the message reports the end', async () => {
    fakeGateway({ status: 200, body: { response: '[DECLINED]', outcome: 'declined', notice } }, [
      'text.stream.delta',
      { text: 'First, take a' },
    ]);

    expect((await bubbleAfterTurn())?.text).toBe(notice);
  });

  it('says why when only the answer to the message reports it', async () => {
    fakeGateway({
      status: 200,
      body: { response: '[MARKER] why', outcome: 'spending_limit', notice },
    });

    expect((await bubbleAfterTurn())?.text).toBe(notice);
  });

  it('shows the message of the gateway when the turn fails', async () => {
    const message = 'The model server refused the key.';
    fakeGateway({ status: 502, body: { code: 'provider_error', message } });

    expect(await bubbleAfterTurn()).toMatchObject({ text: message, error: true });
    expect(useStore.getState().runLines.at(-1)?.text).toBe(message);
    expect(useStore.getState().runStreaming).toBe(false);
  });

  it('keeps the streamed text of a turn that fails, and says why', async () => {
    const message = 'The model server refused the key.';
    fakeGateway({ status: 502, body: { code: 'provider_error', message } }, [
      'text.stream.delta',
      { text: 'I will look.' },
    ]);

    expect((await bubbleAfterTurn())?.text).toBe(`I will look.\n\n${message}`);
  });

  it('says why in a conversation that is loaded again', () => {
    const { messages } = reconstructMessagesFromEvents([
      { sequence: 1, event_type: 'session.turn.started', payload: { user_text: 'do it' } },
      { sequence: 2, event_type: 'text.stream.delta', payload: { text: '' } },
      { sequence: 3, event_type: 'session.chat.completed', payload: { outcome: 'empty', notice } },
    ]);

    expect(messages.at(-1)?.text).toBe(notice);
  });
});

describe('a turn that stays quiet until the gateway ends the stream (BB-374)', () => {
  beforeEach(() => {
    bubbleId += 10;
    useStore.setState({
      dataMode: 'live',
      streaming: true,
      messages: [{ id: bubbleId, role: 'hachi', text: '', cards: [] }],
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** A gateway whose first stream ends early, and whose second one has *events*. */
  function quietGateway(answer: { status: number; body: unknown }, ...events: Event[]) {
    let streams = 0;
    fakeGateway(answer, ...events);
    const answerRest = globalThis.fetch;
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).includes('/stream')) return answerRest(input, init);
      streams += 1;
      return streams === 1 ? new Response(': connected\n\n') : answerRest(input, init);
    });
  }

  it('shows the answer that comes later', async () => {
    quietGateway(
      { status: 200, body: { response: 'Done.', outcome: 'finished' } },
      ['text.stream.delta', { text: 'Done.' }],
      ['session.chat.completed', { outcome: 'finished' }],
    );

    expect((await bubbleAfterTurn())?.text).toBe('Done.');
  });

  it('says why it fails later', async () => {
    const message = 'The model server did not start answering.';
    quietGateway({ status: 503, body: { code: 'provider_error', message } });

    expect(await bubbleAfterTurn()).toMatchObject({ text: message, error: true });
  });
});

describe('sending a failed message again', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('clears the error of the failed try', () => {
    vi.stubGlobal('fetch', () => new Promise<Response>(() => {}));
    useStore.setState({
      dataMode: 'live',
      messages: [
        { id: 9000, role: 'you', text: 'do it', cards: [] },
        { id: 9001, role: 'hachi', text: 'It failed.', error: true, cards: [] },
      ],
    });

    useStore.getState().retryLastMessage();

    expect(useStore.getState().messages.at(-1)).toMatchObject({ text: '', error: false });
  });
});
