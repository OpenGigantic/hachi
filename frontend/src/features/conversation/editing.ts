import type { ChatMessage } from '../../lib/data/types';

/** What the conversation view knows when it decides whether a message can be edited. */
export interface EditView {
  /** The gateway session this tab sends to. */
  liveSessionId: string | null;
  /** Whether Hachi is replying now. */
  streaming: boolean;
  /** Whether the view shows a read-only past conversation. */
  isPastSession: boolean;
}

/**
 * Whether you can edit a message: one you sent in this tab's live session, so the
 * gateway can rewind to its turn. An edit resends only text, so a message with
 * attachments would lose them, and can't be edited.
 */
export function canEditMessage(message: ChatMessage, view: EditView): boolean {
  return (
    message.role === 'you' &&
    !view.isPastSession &&
    !view.streaming &&
    message.turn !== undefined &&
    message.turn.sessionId === view.liveSessionId &&
    !message.attachments?.length
  );
}
