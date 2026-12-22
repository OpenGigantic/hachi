// Spend caps as the gateway reports them.

/**
 * A spend cap in US dollars.
 * `null` means no cap is set, and `undefined` means the gateway hasn't reported it.
 */
export type SpendCap = number | null | undefined;

/** Read a cap from a gateway response, where 0 or less also means that no cap is set. */
export function adaptSpendCap(raw: SpendCap): SpendCap {
  return typeof raw === 'number' && raw <= 0 ? null : raw;
}
