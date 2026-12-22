// ============================================================
// Chat recovery helpers: turn gateway failures into user-facing
// messages and transcript patches without growing chat.ts.
// ============================================================

import { ApiError, isNetworkError } from '../client';
import type { ChatMessage, Session } from '../types';

/** Return a user-facing message for a failed prompt submission. */
export function promptFailureMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 401) {
    return (
      'Authentication failed. Open the URL that hachi serve --open printed, ' +
      'or copy the token from the gateway token file.'
    );
  }
  if (err instanceof ApiError && err.code === 'provider_unavailable' && err.message) {
    return err.message;
  }
  if (isNetworkError(err)) {
    return 'Cannot reach the gateway. Check that hachi serve is running.';
  }
  if (err instanceof ApiError && err.message) {
    return err.message;
  }
  return 'Send failed. Please try again.';
}

export interface RecoveryStore {
  messages: ChatMessage[];
  sessions: Session[];
  hydrate(patch: { streaming?: boolean; messages?: ChatMessage[]; sessions?: Session[] }): void;
  setReconnecting(value: boolean): void;
  showToast(message: string, tone: 'info' | 'blocked'): void;
}

export interface PromptFailureState {
  message: string;
  messages: ChatMessage[];
  reconnecting: boolean;
}

/** Build the transcript and connection state for a failed prompt. */
export function promptFailureState(
  messages: ChatMessage[],
  hachiMsgId: number,
  err: unknown,
): PromptFailureState {
  const message = promptFailureMessage(err);
  const providerUnavailable = err instanceof ApiError && err.code === 'provider_unavailable';
  return {
    message,
    messages: failedPromptMessages(messages, hachiMsgId, message),
    reconnecting: isNetworkError(err) && !providerUnavailable,
  };
}

/** Apply the failed-prompt state to *store* and return the message shown. */
export function applyPromptFailure(store: RecoveryStore, hachiMsgId: number, err: unknown): string {
  const failure = promptFailureState(store.messages, hachiMsgId, err);
  store.setReconnecting(failure.reconnecting);
  store.hydrate({ streaming: false, messages: failure.messages });
  store.showToast(failure.message, 'blocked');
  return failure.message;
}

/** Say in the assistant bubble why the turn failed, after the text it already has. */
export function failedPromptMessages(
  messages: ChatMessage[],
  hachiMsgId: number,
  message: string,
): ChatMessage[] {
  return messages.map((m) => {
    if (m.id !== hachiMsgId) return m;
    return m.text === ''
      ? { ...m, text: message, error: true }
      : { ...m, text: withNotice(m.text, message) };
  });
}

/** Return *text* with *notice* as its last paragraph. A notice of another type is ignored. */
export function withNotice(text: string, notice: unknown): string {
  if (typeof notice !== 'string' || !notice) return text;
  return text ? `${text}\n\n${notice}` : notice;
}

/** Say in the assistant bubble why the turn ended without an answer, if it did. */
export function endedTurnMessages(
  messages: ChatMessage[],
  hachiMsgId: number | null,
  notice: unknown,
): ChatMessage[] {
  return messages.map((m) =>
    m.id === hachiMsgId ? { ...m, text: withNotice(m.text, notice) } : m,
  );
}

const REOPEN_DELAY_MS = 1000;

/**
 * Open the event stream of a turn, and open it again each time it ends before the turn does.
 * The gateway ends a stream that has been quiet for a while (BB-374).
 */
export async function followTurn(open: () => Promise<void>, isRunning: () => boolean) {
  await open();
  while (isRunning()) {
    await new Promise((resolve) => setTimeout(resolve, REOPEN_DELAY_MS));
    if (isRunning()) await open();
  }
}

/** Return the message shown when the active session is gone. */
export function resetSessionText(isExpired: boolean): string {
  return isExpired
    ? 'Session refreshed. Please send your message again.'
    : 'Connection reset. Please send your message again.';
}

export interface SessionResetState {
  message: string;
  messages: ChatMessage[];
  sessions: Session[];
}

/** Build the transcript and session list for a lost gateway session. */
export function sessionResetState(
  messages: ChatMessage[],
  sessions: Session[],
  hachiMsgId: number,
  isExpired: boolean,
): SessionResetState {
  const message = resetSessionText(isExpired);
  return {
    message,
    messages: failedPromptMessages(messages, hachiMsgId, message),
    sessions: sessions.map((s) => ({ ...s, active: false })),
  };
}

/** Apply the lost-session state to *store* and return the message shown. */
export function applySessionReset(
  store: RecoveryStore,
  hachiMsgId: number,
  isExpired: boolean,
): string {
  const reset = sessionResetState(store.messages, store.sessions, hachiMsgId, isExpired);
  store.hydrate({
    streaming: false,
    sessions: reset.sessions,
    messages: reset.messages,
  });
  return reset.message;
}

/** Fill the assistant bubble from a successful session-expiry retry. */
export function retriedPromptMessages(
  messages: ChatMessage[],
  hachiMsgId: number,
  response: string,
  fallback: string,
): ChatMessage[] {
  return messages.map((m) =>
    m.id === hachiMsgId && m.text === fallback && response
      ? { ...m, text: response, error: false }
      : m,
  );
}
