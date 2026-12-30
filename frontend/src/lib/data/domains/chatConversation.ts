// The conversation that the chat shows, or a new one before its first message.

import { apiSend } from '../client';
import type { InContextLeash } from '../types';
import { type History, loadHistory } from './chatHistory';
import { ConversationStream, type StreamReader } from './chatStream';
import { namesTurns } from './chatTranscript';

/** What the chat does with the news of its conversation. */
export interface ConversationReader extends StreamReader {
  onHistory: (history: History) => void;
  /** The gateway has no history for the conversation, or can't be reached. */
  onHistoryMissing: () => void;
}

/**
 * One conversation, from when it is opened until another one takes its place.
 *
 * It has one stream, which starts after the saved history. A conversation has two ids, and
 * the gateway takes either: the one it was started with, and the one it is saved under.
 */
export class Conversation {
  /** The id for requests, or null before the first message. */
  id: string | null;
  /** The id in the list of conversations, once an event has named it. */
  savedId: string | null = null;
  /** The approval requests that wait for an answer, oldest first. */
  requests: InContextLeash[] = [];
  private isClosed = false;
  private isWatched = false;
  private stream: ConversationStream | null = null;
  private creation: Promise<string> | null = null;
  private history: Promise<void> | null = null;

  constructor(
    id: string | null,
    private readonly reader: ConversationReader,
  ) {
    this.id = id;
  }

  isKnownAs(sessionId: string): boolean {
    return sessionId === this.id || sessionId === this.savedId;
  }

  /** Return the id for requests, and start the conversation in the gateway if it has none. */
  async start(): Promise<string> {
    if (this.id) return this.id;
    this.creation ??= createSession();
    try {
      this.id = await this.creation;
    } finally {
      this.creation = null;
    }
    this.stream ??= this.streamAfter(0);
    return this.id;
  }

  /** Follow the events, with a new connection, because the old one can be dead. */
  follow(): void {
    if (this.isClosed) return;
    if (this.stream) this.stream.open();
    else void this.readHistory();
  }

  /** Follow the events if this is the conversation with that id, and return whether it is. */
  followIfKnownAs(sessionId: string): boolean {
    const isKnown = this.isKnownAs(sessionId);
    if (isKnown) this.follow();
    return isKnown;
  }

  /**
   * Read what was said before, once, and follow what comes after it.
   *
   * A conversation that started on this page has had all of its events. Its history is only
   * of use if it comes from a gateway whose events don't name their turns.
   */
  readHistory(): Promise<void> {
    if (this.id) this.history ??= this.loadHistory(this.savedId ?? this.id);
    return this.history ?? Promise.resolve();
  }

  private async loadHistory(sessionId: string): Promise<void> {
    let history: History | null = null;
    try {
      history = await loadHistory(sessionId);
    } catch {
      if (!this.isClosed && !this.stream) this.reader.onHistoryMissing();
    }
    if (this.isClosed) return;
    if (history && !(this.stream && namesTurns(history.events))) this.reader.onHistory(history);
    if (this.stream) return;
    this.stream = this.streamAfter(history?.lastSeq ?? 0);
    this.stream.open();
  }

  private streamAfter(sequence: number): ConversationStream {
    return new ConversationStream(this.id ?? '', sequence, this.isWatched, this.reader);
  }

  /** Say whether the conversation is on the screen. */
  setWatched(isWatched: boolean): void {
    this.isWatched = isWatched;
    this.stream?.setWatched(isWatched);
  }

  /** Close the stream if nobody looks at the conversation and nothing is waited for. */
  rest(): void {
    this.setWatched(this.isWatched);
  }

  /** Stop following the conversation. Its turns go on in the gateway. */
  close(): void {
    this.isClosed = true;
    this.stream?.close();
  }
}

interface SessionCreateResponse {
  session_id: string;
}

async function createSession(): Promise<string> {
  const { session_id } = await apiSend<SessionCreateResponse>('POST', '/sessions', {
    client_id: 'web',
    surface: 'web',
    protocol_version: '1.0',
    capabilities: [],
  });
  return session_id;
}
