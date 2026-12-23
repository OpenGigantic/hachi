import { ApiError, apiGet, apiSend } from '../../lib/data/client';
import {
  loadSessionMessages,
  loadSessions,
  newSessionLive,
  readLiveSessionId,
} from '../../lib/data/domains/chat';
import type { components } from '../../lib/data/schema';
import { capMessages, useStore } from '../../lib/store/store';
import { initialHistory } from './store';

/** A fact that only one conversation taught Hachi. */
export type TaughtFact = components['schemas']['TaughtFactItem'];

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
  const liveId = readLiveSessionId();
  if (liveId === null || liveId === sessionId) return liveId !== null;
  try {
    const live = await apiGet<{ session_id?: string }>(sessionPath(liveId));
    return live.session_id === sessionId;
  } catch {
    return false; // The gateway has nothing under this id, so none in the list is open.
  }
}
