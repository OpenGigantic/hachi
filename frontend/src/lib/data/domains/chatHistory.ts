// What was said in a conversation before the page followed it.

import type { ChatMessage } from '../types';
import { apiGet } from '../client';
import { withBudgetNotices } from './budget_notice';
import { applyTurnEvents, type TurnEvent } from './chatTranscript';

const PAGE_SIZE = 500;
const PAGES_MAX = 40;
const EVENTS_MAX = 5000;

/** The events of a conversation, and the number of the last one. */
export interface History {
  events: TurnEvent[];
  lastSeq: number;
}

interface EventsPage {
  events?: TurnEvent[];
  next_sequence?: number;
}

/**
 * Read the events of a conversation from its start. A running turn's events so far come last.
 *
 * Throws what the gateway answers for a conversation that it doesn't have.
 */
export async function loadHistory(sessionId: string): Promise<History> {
  let events: TurnEvent[] = [];
  let after = 0;
  for (let page = 0; page < PAGES_MAX; page += 1) {
    const answer = await apiGet<EventsPage | TurnEvent[]>(
      `/sessions/${encodeURIComponent(sessionId)}/events`,
      { after, limit: PAGE_SIZE },
    );
    const batch = Array.isArray(answer) ? answer : (answer.events ?? []);
    events = [...events, ...batch].slice(-EVENTS_MAX);
    const last = lastSequence(batch, after);
    if (batch.length < PAGE_SIZE || last <= after) {
      return { events: withBudgetNotices(sessionId, events), lastSeq: last };
    }
    after = last;
  }
  return { events: withBudgetNotices(sessionId, events), lastSeq: after };
}

function lastSequence(events: TurnEvent[], after: number): number {
  return events.reduce((last, { sequence = 0 }) => Math.max(last, sequence), after);
}

/** Build the messages of a conversation from its events. */
export function reconstructMessagesFromEvents(events: TurnEvent[]): {
  messages: ChatMessage[];
  lastSeq: number;
} {
  return { messages: applyTurnEvents([], events), lastSeq: lastSequence(events, 0) };
}
