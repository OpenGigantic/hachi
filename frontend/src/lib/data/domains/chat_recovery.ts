// ============================================================
// Chat recovery helpers: turn gateway failures into user-facing
// messages and transcript patches without growing chat.ts.
// ============================================================

import { ApiError, isNetworkError } from '../client';
import type { ChatMessage, Session } from '../types';
import { withNotice } from './chatTranscript';

export const GATEWAY_UNREACHABLE = 'Cannot reach the gateway. Check that hachi serve is running.';

/** Return a user-facing message for a failed prompt submission. */
export function promptFailureMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 401 && err.code === 'unauthorized') {
    return (
      'Authentication failed. Sign in with the token from the gateway token file, ' +
      'or run hachi serve --open.'
    );
  }
  if (err instanceof ApiError && err.code === 'provider_unavailable' && err.message) {
    return err.message;
  }
  if (isNetworkError(err)) {
    return GATEWAY_UNREACHABLE;
  }
  if (err instanceof ApiError && err.status >= 500 && !err.code) {
    return 'Something went wrong. Please try again.'; // The gateway names each failure it knows.
  }
  if (err instanceof ApiError && err.message) {
    return err.message;
  }
  return 'Send failed. Please try again.';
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
