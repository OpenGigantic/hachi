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
