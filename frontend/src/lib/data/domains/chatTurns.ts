// The gateway names each chat turn. A message you send keeps the name of the turn
// it started, so editing it later can rewind the conversation to just before it.

import { useStore } from '../../store/store';
import type { ChatMessage } from '../types';

/** What a send asks of the gateway beyond its prompt. */
export interface TurnSend {
  /** The turn to rewind to just before, which makes the send an edit. */
  rewindTo?: string;
  /**
   * Gets a failed send's error first, and whether the send found its session ended.
   * Returns true when it handled the failure.
   */
  onFailure?: (err: unknown, sessionEnded: boolean) => boolean;
}

/**
 * Record the turn a send ran under on the message that started it.
 *
 * The message is the one before the send's reply. When a history reload has replaced
 * that reply, it is the last message you sent, if it still has the sent text and no turn.
 */
export function bindTurn(
  hachiMsgId: number,
  sentText: string,
  sessionId: string,
  turnId: string | null | undefined,
): void {
  if (!turnId) return;
  const { messages, hydrate } = useStore.getState();
  const sent = sentMessage(messages, hachiMsgId, sentText);
  if (!sent) return;
  hydrate({
    messages: messages.map((m) =>
      m === sent ? { ...m, turn: { sessionId, turnId }, rewindTo: undefined } : m,
    ),
  });
}

function sentMessage(
  messages: ChatMessage[],
  hachiMsgId: number,
  sentText: string,
): ChatMessage | undefined {
  const replyIndex = messages.findIndex((m) => m.id === hachiMsgId);
  if (replyIndex >= 0) {
    const before = messages[replyIndex - 1];
    return before?.role === 'you' ? before : undefined;
  }
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.role === 'you') return !m.turn && m.text === sentText ? m : undefined;
  }
  return undefined;
}

/**
 * Carry the turns of the conversation on screen onto a reloaded copy of it.
 *
 * Only a copy with the same messages you sent, in the same order, gets them: in a
 * different conversation, a position could point at the wrong turn.
 */
export function keepTurns(reloaded: ChatMessage[]): ChatMessage[] {
  const onScreen = useStore.getState().messages.filter((m) => m.role === 'you');
  const sent = reloaded.filter((m) => m.role === 'you');
  const same = onScreen.length === sent.length && onScreen.every((m, i) => m.text === sent[i].text);
  if (!same || !onScreen.some((m) => m.turn)) return reloaded;
  let next = 0;
  return reloaded.map((m) => {
    if (m.role !== 'you') return m;
    const turn = onScreen[next].turn;
    next += 1;
    return turn ? { ...m, turn } : m;
  });
}

/**
 * Give each of your messages the turn of its reply, so that you can edit it.
 *
 * The history has your messages from before the page was opened. A turn that failed isn't
 * saved, so there is nothing to go back to.
 */
export function nameTurns(messages: ChatMessage[], sessionId: string): ChatMessage[] {
  return messages.map((message, index) => {
    const reply = messages[index + 1];
    const turnId = reply?.error ? null : reply?.replyTurn?.id;
    const isNamed = message.role !== 'you' || message.turn !== undefined;
    return isNamed || !turnId ? message : { ...message, turn: { sessionId, turnId } };
  });
}
