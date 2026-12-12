// ApprovalCard: one approval waiting on the leash, shown on the Home screen with a live countdown.

import { LeashPrompt } from '../../../components/brand/LeashPrompt';
import { useCountdown } from '../../../lib/hooks/useCountdown';

type RiskKey = 'low' | 'medium' | 'high';

interface RiskMeta {
  label: string;
  fg: string;
  bg: string;
}

function riskMeta(r: RiskKey | string): RiskMeta {
  const map: Record<string, RiskMeta> = {
    low: { label: 'low risk', fg: 'var(--hachi-success-fg)', bg: 'var(--hachi-success-tint)' },
    medium: { label: 'needs care', fg: 'var(--hachi-working-fg)', bg: 'var(--hachi-working-tint)' },
    high: { label: 'high risk', fg: 'var(--hachi-danger-fg)', bg: 'var(--hachi-danger-tint)' },
  };
  return map[r] || map.medium;
}

// ---- Approval card (needs live countdown per card) ----

interface ApprovalCardProps {
  approval: {
    id: number;
    icon: string;
    request: string;
    why: string;
    risk: string;
    expiresAt: number;
  };
  onAllow: () => void;
  onDecline: () => void;
}

export function ApprovalCard({ approval, onAllow, onDecline }: ApprovalCardProps) {
  const { label: countdownLabel } = useCountdown(approval.expiresAt);
  const rm = riskMeta(approval.risk);

  return (
    <LeashPrompt
      request={approval.request}
      why={approval.why}
      riskPill={rm}
      countdown={approval.expiresAt > 0 ? countdownLabel : null}
      onAllowOnce={onAllow}
      onAlwaysAllow={() => {}}
      onDecline={onDecline}
      headerTestId="approval-header"
      actionsTestId="approval-actions"
    />
  );
}
