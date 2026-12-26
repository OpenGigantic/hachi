// Spend caps as the gateway reports them.

import type { components } from './schema';

/** Today's spending, every cap in force, and the variables that some of them come from. */
export type DailySpend = components['schemas']['DailySpendResponse'];

/**
 * A spend cap in US dollars.
 * `null` means no cap is set, and `undefined` means the gateway hasn't reported it.
 */
export type SpendCap = number | null | undefined;

/** Read a cap from a gateway response, where 0 or less also means that no cap is set. */
export function adaptSpendCap(raw: SpendCap): SpendCap {
  return typeof raw === 'number' && raw <= 0 ? null : raw;
}

/**
 * Say which caps are in force besides the two that the Spend page can change, such as
 * "50000 tokens per conversation (from HACHI_MAX_SESSION_TOKENS)".
 */
export function describeOtherCaps(today: DailySpend): string[] {
  const { max_session_cost_usd, max_session_tokens, max_turn_tokens } = today.caps;
  const others: [string, number | null | undefined, string][] = [
    ['max_session_cost_usd', max_session_cost_usd, `$${max_session_cost_usd} per conversation`],
    ['max_session_tokens', max_session_tokens, `${max_session_tokens} tokens per conversation`],
    ['max_turn_tokens', max_turn_tokens, `${max_turn_tokens} tokens per task`],
  ];
  return others.flatMap(([name, value, text]) => {
    if (!value) return [];
    const variable = today.cap_variables[name];
    return [variable ? `${text} (from ${variable})` : text];
  });
}
