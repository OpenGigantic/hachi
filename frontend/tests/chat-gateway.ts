// A gateway in memory for tests of the chat. It keeps one event log per conversation, as the
// real one does: a stream sends what follows its reader's cursor, and turns go on without one.

import { vi } from 'vitest';

type Payload = Record<string, unknown>;

/** A request that sent a message, and has no answer until the test gives one. */
interface Sent {
  sessionId: string;
  prompt: string;
  key: string;
  attachmentIds: string[];
  answer: (body: object, status?: number) => void;
  /** Break the connection. */
  drop: () => void;
}

interface Reader {
  sessionId: string;
  after: number;
  send: (frame: string) => void;
  drop: () => void;
}

interface GatewayEvent {
  sequence: number;
  event_type: string;
  payload: Payload;
  time: string;
  turn_id: string | null;
}

const LIVE = 10_000_000;

export class ChatGateway {
  readonly sent: Sent[] = [];
  readonly decisions: string[] = [];
  readonly interrupts: string[] = [];
  /** The conversations that `GET /sessions` lists, with the newest first. */
  listed: { id: string; title: string }[] = [];
  isDown = false;
  private readonly logs = new Map<string, GatewayEvent[]>();
  private readonly readers = new Set<Reader>();
  private sessions = 0;

  constructor() {
    vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) =>
      this.answer(new URL(String(input), 'http://gateway.test'), init),
    );
  }

  /** Return how many streams are open for a conversation. */
  streams(sessionId: string): number {
    return [...this.readers].filter((reader) => reader.sessionId === sessionId).length;
  }

  /** Save a finished turn from before the gateway started. */
  save(sessionId: string, turnId: string, question: string, answer: string): void {
    const add = (type: string, payload: Payload) =>
      this.add(sessionId, this.log(sessionId).length + 1, type, payload, turnId);
    add('session.turn.started', { user_text: question });
    add('text.stream.delta', { text: answer });
    add('session.chat.completed', {});
  }

  /** Report something about a turn, or about the conversation if *turnId* is null. */
  emit(sessionId: string, turnId: string | null, type: string, payload: Payload = {}): void {
    const last = this.log(sessionId).at(-1)?.sequence ?? 0;
    this.add(sessionId, Math.max(last, LIVE) + 1, type, payload, turnId);
  }

  /** Start the turn of a message from this page, or of one from elsewhere. */
  start(sessionId: string, turnId: string, message: Sent | string): void {
    const isOwn = typeof message !== 'string';
    this.emit(sessionId, turnId, 'session.chat.started', {
      user_input: isOwn ? message.prompt : message,
      request_id: isOwn ? message.key : null,
    });
  }

  say(sessionId: string, turnId: string, ...texts: string[]): void {
    for (const text of texts) this.emit(sessionId, turnId, 'text.stream.delta', { text });
  }

  end(sessionId: string, turnId: string): void {
    this.emit(sessionId, turnId, 'session.chat.completed');
  }

  /** Break all open streams, as a crash does. */
  dropStreams(): void {
    for (const reader of [...this.readers]) reader.drop();
  }

  private log(sessionId: string): GatewayEvent[] {
    const log = this.logs.get(sessionId) ?? [];
    this.logs.set(sessionId, log);
    return log;
  }

  private add(id: string, sequence: number, type: string, payload: Payload, turn: string | null) {
    const time = new Date().toISOString();
    this.log(id).push({ sequence, event_type: type, payload, time, turn_id: turn });
    for (const reader of this.readers) if (reader.sessionId === id) this.catchUp(reader);
  }

  private catchUp(reader: Reader): void {
    for (const event of this.log(reader.sessionId)) {
      if (event.sequence <= reader.after) continue;
      reader.after = event.sequence;
      reader.send(
        `id: ${event.sequence}\nevent: ${event.event_type}\ndata: ${JSON.stringify(event)}\n\n`,
      );
    }
  }

  private async answer(url: URL, init?: RequestInit): Promise<Response> {
    if (this.isDown) throw new TypeError('Failed to fetch');
    const [, sessionId = '', part = ''] =
      /\/sessions(?:\/([^/]+))?(?:\/([^/]+))?$/.exec(url.pathname) ?? [];
    const after = Number(url.searchParams.get('after'));
    if (part === 'stream') return this.stream(sessionId, after, init?.signal ?? null);
    if (part === 'events') {
      const events = this.log(sessionId).filter((event) => event.sequence > after);
      return json({
        session_id: sessionId,
        events,
        next_sequence: events.at(-1)?.sequence ?? after,
      });
    }
    if (part === 'messages' && init?.method === 'POST') return this.receive(sessionId, init);
    if (part === 'interrupt') {
      this.interrupts.push(sessionId);
      return json({ interrupted: true });
    }
    const request = /\/approvals\/([^/]+)$/.exec(url.pathname)?.[1];
    if (request) {
      this.decisions.push(`${JSON.parse(String(init?.body)).action} ${request}`);
      return json({ resolved: true });
    }
    if (url.pathname.endsWith('/sessions')) {
      if (init?.method !== 'POST') return json(this.listed);
      this.sessions += 1;
      return json({ session_id: `live-${this.sessions}` });
    }
    if (sessionId) return json({ session_id: sessionId });
    if (url.pathname.endsWith('/approvals')) return json({ pending: [] });
    return json(url.pathname.endsWith('/config') ? { configured: false } : []);
  }

  private receive(sessionId: string, init: RequestInit): Promise<Response> {
    const { prompt, idempotency_key: key, attachment_ids } = JSON.parse(String(init.body));
    return new Promise((resolve, reject) => {
      init.signal?.addEventListener('abort', () =>
        reject(new DOMException('aborted', 'AbortError')),
      );
      this.sent.push({
        sessionId,
        prompt,
        key,
        attachmentIds: attachment_ids,
        answer: (body, status = 200) => resolve(json(body, status)),
        drop: () => reject(new TypeError('Failed to fetch')),
      });
    });
  }

  private stream(sessionId: string, after: number, signal: AbortSignal | null): Response {
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        const leave = (error: Error) => {
          this.readers.delete(reader);
          controller.error(error);
        };
        const reader: Reader = {
          sessionId,
          after,
          send: (frame) => controller.enqueue(new TextEncoder().encode(frame)),
          drop: () => leave(new TypeError('network error')),
        };
        this.readers.add(reader);
        signal?.addEventListener('abort', () => leave(new DOMException('aborted', 'AbortError')));
        this.catchUp(reader);
      },
    });
    return new Response(body);
  }
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}
