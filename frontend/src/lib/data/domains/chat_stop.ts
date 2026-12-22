// ============================================================
// Stop: end the running turn in the gateway, and keep its last events
// out of the turn that follows (BB-375).
// ============================================================

import { apiSend } from '../client';
import type { components } from '../schema';
import { promptFailureMessage } from './chat_recovery';

let stoppedMsgId: number | null = null;

/**
 * Ask the gateway to stop the turn that fills the bubble *msgId*.
 * The turn's event stream stays open, because it reports how the turn ended.
 */
export function requestStop(
  sessionId: string,
  msgId: number | null,
  onError: (message: string) => void,
): void {
  stoppedMsgId = msgId;
  const fail = (reason: string) => onError(`Could not stop the task. ${reason}`);
  apiSend<components['schemas']['SessionInterruptResponse']>(
    'POST',
    `/sessions/${sessionId}/interrupt`,
  ).then(
    ({ interrupted }) => {
      if (!interrupted) fail("The gateway doesn't run this conversation anymore.");
    },
    (err: unknown) => fail(promptFailureMessage(err)),
  );
}

/**
 * Tell whether an event is the text or the end of a stopped turn, while the bubble *msgId* waits
 * for a later one. Both can arrive after the next message was sent.
 * Approval requests always pass, because an unseen one would block the turn.
 */
export function isFromStoppedTurn(eventType: string, msgId: number | null): boolean {
  const isStale = stoppedMsgId !== null && stoppedMsgId !== msgId;
  if (eventType === 'text.stream.delta') return isStale;
  if (eventType === 'session.chat.started') stoppedMsgId = null;
  if (eventType !== 'session.chat.completed') return false;
  stoppedMsgId = null;
  return isStale;
}
