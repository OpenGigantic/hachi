import { ApiError, apiGet, apiSend, USE_MOCKS } from '../../lib/data/client';
import {
  getLiveSessionId,
  loadSessionMessages,
  loadSessions,
  newSessionLive,
  startTaskLive,
} from '../../lib/data/domains/chat';
import { isUnfinished } from '../../lib/data/domains/chatTranscript';
import type { components } from '../../lib/data/schema';
import type { ChatMessage } from '../../lib/data/types';
import { capMessages, nextId, useStore } from '../../lib/store/store';
import { initialHistory } from './store';

/** A fact that only one conversation taught Hachi. */
export type TaughtFact = components['schemas']['TaughtFactItem'];

// Errors that mean the gateway refused the rewind and left the conversation as it was.
const REFUSED = new Set(['turn_not_found', 'memory_busy', 'daily_cap_reached']);
const SESSION_ENDED_MESSAGE =
  "This conversation's session has ended, so Hachi didn't change the message.";

/** Keep the read-only transcript out of the live stream, even if the request finishes late. */
export function openPastConversation(sessionId: string, onUnavailable: () => void): () => void {
  const { hydrate, showToast } = useStore.getState();
  let closed = false;

  void loadSessionMessages(sessionId).then(
    (messages) => {
      if (closed) return;
      if (messages === null) {
        showToast('Session not found. Showing the current conversation', 'info');
        onUnavailable();
        return;
      }
      hydrate({ pastConversation: { sessionId, messages: capMessages(messages) } });
    },
    () => {
      if (closed) return;
      showToast('Could not load session history', 'blocked');
      onUnavailable();
    },
  );

  return () => {
    closed = true;
    hydrate(initialHistory);
  };
}

function sessionPath(sessionId: string): string {
  return `/sessions/${encodeURIComponent(sessionId)}`;
}

/** Return the facts that Hachi would know from nowhere else. */
export async function loadTaughtFacts(sessionId: string): Promise<TaughtFact[]> {
  const { items } = await apiGet<components['schemas']['TaughtFactList']>(
    `${sessionPath(sessionId)}/facts`,
  );
  return items;
}

/**
 * Delete a conversation for good, and start a new one if it was the open one.
 *
 * Throws an error whose message can be shown when the gateway didn't confirm it.
 */
export async function deleteConversation(sessionId: string, forgetsFacts: boolean): Promise<void> {
  const isOpen = await isOpenConversation(sessionId);
  try {
    const query = forgetsFacts ? '?with_facts=true' : '';
    await apiSend<components['schemas']['SessionCloseResponse']>(
      'DELETE',
      sessionPath(sessionId) + query,
    );
  } catch (err) {
    void loadSessions();
    if (err instanceof ApiError && err.code === 'service_unavailable') throw err;
    throw new Error(
      "Hachi couldn't confirm that the conversation was deleted. Check whether it's still in " +
        'the list, and try again.',
    );
  }
  if (isOpen) newSessionLive();
  await loadSessions();
}

/**
 * Return whether messages go to this conversation now.
 *
 * The list has saved ids. A conversation that started in this tab goes by its gateway id,
 * and the gateway knows which saved id belongs to it (BB-472).
 */
async function isOpenConversation(sessionId: string): Promise<boolean> {
  const liveId = getLiveSessionId();
  if (liveId === null || liveId === sessionId) return liveId !== null;
  try {
    const live = await apiGet<{ session_id?: string }>(sessionPath(liveId));
    return live.session_id === sessionId;
  } catch {
    return false; // The gateway has nothing under this id, so none in the list is open.
  }
}

/**
 * Replace one of your messages, and everything after it, with an edited version.
 *
 * The gateway rewinds the conversation to just before the message's turn, then runs
 * the edit as a new turn. If it refuses, the conversation is put back as it was.
 * Resolves once the send and any handling of its failure are done.
 */
export function editMessage(messageId: number, text: string): Promise<void> {
  const { messages, streaming, hydrate } = useStore.getState();
  const index = messages.findIndex((m) => m.id === messageId);
  const turn = index >= 0 ? messages[index].turn : undefined;
  const edited = text.trim();
  const isBusy = streaming || messages.some(isUnfinished);
  if (!turn || isBusy || !edited) return Promise.resolve();

  const youId = nextId();
  const hachiId = nextId();
  hydrate({
    streaming: true,
    inContext: null,
    messages: [
      ...messages.slice(0, index),
      { id: youId, role: 'you', text: edited, cards: [], ts: Date.now(), rewindTo: turn.turnId },
      { id: hachiId, role: 'hachi', text: '', cards: [], ts: Date.now() },
    ],
  });
  return startTaskLive(edited, hachiId, [], {
    rewindTo: turn.turnId,
    onFailure: (err, sessionEnded) => restoreUnchanged(err, sessionEnded, hachiId, messages, index),
  });
}

/**
 * Put the conversation back when the gateway didn't change it: it refused the rewind,
 * or the send found the edit's session ended, which the chat loader decides.
 *
 * A turn the gateway no longer knows can't be rewound to, and neither can older ones,
 * since it forgets the oldest first, so those messages lose Edit.
 * Returns whether this handled the failure; other failures keep the usual error and Retry.
 */
function restoreUnchanged(
  err: unknown,
  sessionEnded: boolean,
  hachiId: number,
  before: ChatMessage[],
  editedIndex: number,
): boolean {
  const refusal = err instanceof ApiError && err.code && REFUSED.has(err.code) ? err : null;
  if (!sessionEnded && !refusal) return false;
  const { messages, hydrate, showToast } = useStore.getState();
  // After a switch to another conversation, leave that one alone.
  if (!messages.some((m) => m.id === hachiId)) return true;
  const restored =
    refusal?.code === 'turn_not_found'
      ? before.map((m, i) => (i <= editedIndex && m.turn ? { ...m, turn: undefined } : m))
      : before;
  hydrate({ messages: restored, streaming: false });
  showToast(refusal ? refusal.message : SESSION_ENDED_MESSAGE, 'blocked');
  return true;
}

/**
 * Fork a saved conversation up to a chosen turn, reload the session list, and switch to it.
 *
 * Returns the new session id on success, or null when the fork failed or mock mode is active.
 */
export async function forkConversation(
  sessionId: string,
  upToTurnId?: string,
): Promise<string | null> {
  const { showToast, switchSession } = useStore.getState();
  if (USE_MOCKS) {
    showToast('Conversation forking is available in live mode only', 'blocked');
    return null;
  }
  try {
    const body: components['schemas']['SessionForkRequest'] = {
      up_to_turn_id: upToTurnId ?? null,
    };
    const forked = await apiSend<components['schemas']['SessionForkResponse']>(
      'POST',
      `${sessionPath(sessionId)}/fork`,
      body,
    );
    await loadSessions();
    switchSession(forked.session_id);
    showToast('Conversation forked', 'success');
    return forked.session_id;
  } catch (err) {
    const detail = err instanceof ApiError && err.message ? err.message : 'Could not fork chat';
    showToast(detail, 'blocked');
    return null;
  }
}
