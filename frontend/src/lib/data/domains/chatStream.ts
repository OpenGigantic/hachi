// The event stream of one conversation: a single connection, opened again when it ends.

import { isNetworkError } from '../client';
import { type SSEMessage, streamSSE } from '../sse';
import type { TurnEvent } from './chatTranscript';

const TEXT = 'text.stream.delta';
const REOPEN_DELAY_MS = 1000;
const REOPEN_DELAY_MAX_MS = 15_000;
// A tab in the background gets no animation frames.
const FLUSH_DELAY_MAX_MS = 200;

export interface StreamReader {
  /** Takes events in their order. Text arrives once per frame, and everything else at once. */
  onEvents: (events: TurnEvent[]) => void;
  /** The connection works again. */
  onOpen: () => void;
  /** The connection broke, or there is none. The stream goes on trying. */
  onLost: () => void;
  /** Return whether events are still to come for something that was asked. */
  isWaiting: () => boolean;
}

/**
 * Follows a conversation from one event on, while somebody looks at it or waits for an answer.
 *
 * The gateway ends a stream that has been quiet for a while (BB-374). It keeps the events, so
 * nothing is missed until the next connection asks for what comes after the last one.
 */
export class ConversationStream {
  private connection: AbortController | null = null;
  /** Events with text that arrived since the last frame. */
  private waiting: TurnEvent[] = [];
  private frame = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private readonly sessionId: string,
    private cursor: number,
    private isWatched: boolean,
    private readonly reader: StreamReader,
  ) {}

  /** Connect, in place of the connection there is, which can be dead without a sign. */
  open(): void {
    this.connection?.abort();
    this.connection = new AbortController();
    void this.follow(this.connection.signal);
  }

  close(): void {
    this.flush();
    this.connection?.abort();
    this.connection = null;
  }

  /** Say whether somebody looks at the conversation. A browser allows few open connections. */
  setWatched(isWatched: boolean): void {
    this.isWatched = isWatched;
    if (!this.isNeeded()) this.close();
    else if (!this.connection) this.open();
  }

  private isNeeded(): boolean {
    return this.isWatched || this.reader.isWaiting();
  }

  private async follow(signal: AbortSignal): Promise<void> {
    let delay = REOPEN_DELAY_MS;
    do {
      const isLost = await this.read(signal);
      if (signal.aborted) return;
      this.flush();
      if (isLost) this.reader.onLost();
      delay = isLost ? Math.min(delay * 2, REOPEN_DELAY_MAX_MS) : REOPEN_DELAY_MS;
      await new Promise((resolve) => setTimeout(resolve, delay));
      if (signal.aborted) return;
    } while (this.isNeeded());
    this.connection = null;
  }

  /** Read one connection to its end, and return whether it broke. */
  private async read(signal: AbortSignal): Promise<boolean> {
    let isLost = false;
    await streamSSE(
      `/sessions/${encodeURIComponent(this.sessionId)}/stream`,
      {
        onOpen: this.reader.onOpen,
        onMessage: (message) => {
          if (!signal.aborted) this.receive(message);
        },
        onError: (error) => {
          isLost = error instanceof TypeError || isNetworkError(error);
        },
      },
      { params: { after: this.cursor }, signal },
    );
    return isLost;
  }

  private receive({ id, event, data }: SSEMessage): void {
    this.cursor = Math.max(this.cursor, Number(id) || 0);
    let parsed: TurnEvent;
    try {
      parsed = JSON.parse(data);
    } catch {
      return;
    }
    const next = { ...parsed, event_type: parsed.event_type ?? event };
    if (next.event_type !== TEXT) {
      this.waiting.push(next);
      this.flush();
      return;
    }
    const last = this.waiting.at(-1);
    if (last && last.turn_id === next.turn_id) {
      const text = `${last.payload?.text ?? ''}${next.payload?.text ?? ''}`;
      this.waiting = [
        ...this.waiting.slice(0, -1),
        { ...next, payload: { ...next.payload, text } },
      ];
    } else {
      this.waiting.push(next);
    }
    this.schedule();
  }

  private schedule(): void {
    if (this.timer !== undefined) return;
    this.timer = setTimeout(this.flush, FLUSH_DELAY_MAX_MS);
    this.frame = requestAnimationFrame(this.flush);
  }

  private readonly flush = (): void => {
    clearTimeout(this.timer);
    this.timer = undefined;
    cancelAnimationFrame(this.frame);
    const events = this.waiting;
    this.waiting = [];
    if (events.length > 0) this.reader.onEvents(events);
  };
}
