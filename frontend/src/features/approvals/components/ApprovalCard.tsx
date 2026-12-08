import { useEffect, useRef, useState } from 'react';
import { LeashPrompt } from '../../../components/brand/LeashPrompt';
import type { Approval } from '../../../lib/data/types';
import { useCountdown } from '../../../lib/hooks/useCountdown';
import styles from './ApprovalCard.module.css';

interface RiskMeta {
  label: string;
  fg: string;
  bg: string;
  cd: string;
}

const RISK_META: Record<string, RiskMeta> = {
  low: {
    label: 'low risk',
    fg: 'var(--hachi-success-fg)',
    bg: 'var(--hachi-success-tint)',
    cd: 'var(--hachi-success)',
  },
  medium: {
    label: 'needs care',
    fg: 'var(--hachi-working-fg)',
    bg: 'var(--hachi-working-tint)',
    cd: 'var(--hachi-working)',
  },
  high: {
    label: 'high risk',
    fg: 'var(--hachi-danger-fg)',
    bg: 'var(--hachi-danger-tint)',
    cd: 'var(--hachi-danger)',
  },
};

function riskMeta(risk: string): RiskMeta {
  return RISK_META[risk] ?? RISK_META.medium;
}

export interface ApprovalCardProps {
  approval: Approval;
  onAllowOnce: () => void;
  onAlwaysAllow: () => void;
  onDecline: () => void;
}

/** One pending approval with a live countdown and a screen reader announcement. */
export function ApprovalCard({
  approval,
  onAllowOnce,
  onAlwaysAllow,
  onDecline,
}: ApprovalCardProps) {
  const { ms, label: countdownLabel } = useCountdown(approval.expiresAt);
  const rm = riskMeta(approval.risk);
  const cdPct = Math.max(0, Math.min(100, (ms / approval.totalMs) * 100));

  // The announcement fires only at the 30 s and 10 s thresholds, never every second.
  const lastAnnounced = useRef<number | null>(null);
  const [announcement, setAnnouncement] = useState('');
  useEffect(() => {
    const secs = Math.ceil(ms / 1000);
    if (secs <= 10 && lastAnnounced.current !== 10) {
      lastAnnounced.current = 10;
      setAnnouncement('Approval auto-declines in 10 seconds');
    } else if (secs <= 30 && secs > 10 && lastAnnounced.current !== 30) {
      lastAnnounced.current = 30;
      setAnnouncement('Approval auto-declines in 30 seconds');
    }
  }, [ms]);

  return (
    <>
      <span aria-live="polite" className={styles.liveRegion}>
        {announcement}
      </span>
      <LeashPrompt
        request={approval.request}
        why={approval.why}
        action={approval.action}
        riskPill={rm}
        touches={approval.touches}
        countdown={approval.totalMs > 0 ? countdownLabel : null}
        countdownBar={approval.totalMs > 0 ? { pct: cdPct, color: rm.cd } : undefined}
        onAllowOnce={onAllowOnce}
        onAlwaysAllow={onAlwaysAllow}
        onDecline={onDecline}
      />
    </>
  );
}
