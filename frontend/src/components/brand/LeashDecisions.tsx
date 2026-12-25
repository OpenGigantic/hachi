// LeashDecisions: the Decline and Allow once buttons of an approval, weighted so the
// choice that bypasses the leash is never the louder one (BB-85). Both are outlined;
// for a high-risk request, Decline turns solid, making the safe default dominant.
// The full LeashPrompt card and the activity panel's compact approvals share them.

import type { CSSProperties } from 'react';

/** Lets each decision share a wrapping row and keep its full label (BB-267). */
export const LEASH_ACTION_SIZE: CSSProperties = { flex: '1 1 30%', minWidth: 'max-content' };

interface LeashDecisionsProps {
  highRisk: boolean;
  onDecline: () => void;
  onAllowOnce: () => void;
  /** 36px buttons for a list of approvals, in place of the card's 44px. */
  compact?: boolean;
  /** What the decision is about, named with each button when several sit together. */
  subject?: string;
}

export function LeashDecisions({
  highRisk,
  onDecline,
  onAllowOnce,
  compact = false,
  subject,
}: LeashDecisionsProps) {
  // Resting backgrounds live in the interactive.css classes, so hover can change them (BB-76).
  const size: CSSProperties = {
    ...LEASH_ACTION_SIZE,
    height: compact ? 36 : 44,
    padding: '0 14px',
    borderRadius: 'var(--radius-md, 10px)',
    fontFamily: 'var(--font-body, Inter, system-ui, sans-serif)',
    fontSize: compact ? 13 : 14,
    fontWeight: 500,
    cursor: 'pointer',
  };

  return (
    <>
      <button
        type="button"
        className={highRisk ? 'hachi-leash-decline-high-btn' : 'hachi-leash-decline-btn'}
        aria-label={subject ? `Decline: ${subject}` : undefined}
        onClick={onDecline}
        style={{
          ...size,
          border: highRisk ? '0.5px solid transparent' : '1.5px solid var(--hachi-trust, #2F4B7C)',
          color: highRisk ? undefined : 'var(--hachi-trust, #2F4B7C)',
          transition: highRisk
            ? 'opacity var(--dur-fast, 120ms) var(--ease, cubic-bezier(.2,.7,.3,1))'
            : 'background var(--dur-fast, 120ms) var(--ease, cubic-bezier(.2,.7,.3,1))',
        }}
      >
        Decline
      </button>
      <button
        type="button"
        className="hachi-leash-allow-once-btn"
        aria-label={subject ? `Allow once: ${subject}` : undefined}
        onClick={onAllowOnce}
        style={{
          ...size,
          border: '1.5px solid var(--hachi-brand, #C94230)',
          color: 'var(--hachi-brand, #C94230)',
          transition: 'background var(--dur-fast, 120ms) var(--ease, cubic-bezier(.2,.7,.3,1))',
        }}
      >
        Allow once
      </button>
    </>
  );
}
