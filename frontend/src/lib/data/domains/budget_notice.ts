// The chat's notice that a dollar cap can't stop spending on the current model.

import type { ActionCard } from '../types';

/** Sent when a dollar cap is set but Hachi has no price for the model. The turn goes on. */
export const BUDGET_UNENFORCED = 'budget.unenforced';

/** Build the card that shows the gateway's message, or no card when it sent none. */
export function budgetNoticeCards(payload: Record<string, unknown>): ActionCard[] {
  const { message } = payload;
  if (typeof message !== 'string' || !message) return [];
  return [
    {
      // Each model has its own message, so a turn that uses two models keeps both.
      key: `${BUDGET_UNENFORCED}-${message}`,
      icon: 'circle-alert',
      title: message,
      status: 'notice',
      cost: 0,
      expanded: false,
    },
  ];
}

// The gateway sends the notice once, live. The history it rebuilds from saved messages
// doesn't have it, so the tab remembers each notice and puts it back into that history.

const STORAGE_KEY = 'hachi.budgetNotices';

interface HistoryEvent {
  event_type?: string;
  payload?: Record<string, unknown>;
  time?: string;
}

interface RememberedNotice {
  sessionId: string;
  time: string;
  message: string;
}

function rememberedNotices(): RememberedNotice[] {
  try {
    return JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? '[]') as RememberedNotice[];
  } catch {
    return []; // storage is disabled
  }
}

/** Remember a live notice until the tab closes. Other events are ignored. */
export function rememberBudgetNotice({ event_type, payload, time }: HistoryEvent): void {
  const { session_id: sessionId, message } = payload ?? {};
  if (event_type !== BUDGET_UNENFORCED || !time) return;
  if (typeof sessionId !== 'string' || typeof message !== 'string') return;
  const notices = rememberedNotices();
  if (notices.some((n) => n.sessionId === sessionId && n.message === message)) return;
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify([...notices, { sessionId, time, message }]));
  } catch {
    // Storage is disabled: the notice stays until the conversation is loaded again.
  }
}

/**
 * Put a conversation's remembered notices back into its rebuilt history.
 *
 * The gateway saves a turn when it ends, so a notice goes to the first turn saved after
 * it. If its own turn was never saved, that is the next turn, or none.
 */
export function withBudgetNotices(sessionId: string, events: HistoryEvent[]): HistoryEvent[] {
  let waiting = rememberedNotices().filter((notice) => notice.sessionId === sessionId);
  return events.flatMap((event) => {
    if (event.event_type !== 'session.turn.started') return [event];
    const savedAt = Date.parse(event.time ?? '');
    const arrived = waiting.filter((notice) => Date.parse(notice.time) <= savedAt);
    waiting = waiting.filter((notice) => !arrived.includes(notice));
    return [
      event,
      ...arrived.map(({ message }) => ({ event_type: BUDGET_UNENFORCED, payload: { message } })),
    ];
  });
}
