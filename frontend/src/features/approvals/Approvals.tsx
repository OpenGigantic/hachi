import { useNavigate } from '@tanstack/react-router';
import { type CSSProperties, useEffect, useRef } from 'react';
import { HachiMascot } from '../../components/brand/HachiMascot';
import { ConfirmButton } from '../../components/ui/ConfirmButton';
import { PendingCard } from '../../components/ui/PendingCard';
import { useStore } from '../../lib/store/store';
import styles from './Approvals.module.css';
import { ApprovalCard } from './components/ApprovalCard';
import { LeashInfoBand } from './components/LeashInfoBand';
import { PastDecisions } from './components/PastDecisions';
import { PermissionAudit } from './components/PermissionAudit';
import { UncheckedActions } from './components/UncheckedActions';
import {
  allowAlways,
  approve,
  decline,
  declineAll as declineAllMutation,
  loadApprovals,
} from './data';

/**
 * The Decline all button's shape and color. ConfirmButton styles itself inline, so a
 * class can't set these. The background is left out so the armed tint shows.
 */
const DECLINE_ALL_STYLE: CSSProperties = {
  height: 36,
  padding: '0 14px',
  color: 'var(--hachi-trust)',
  border: '1px solid var(--hachi-trust)',
  borderRadius: 'var(--radius-md)',
};

/** The leash screen: the pending queue, what runs unchecked, past decisions, and the audit log. */
export function Approvals() {
  const navigate = useNavigate();
  const approvals = useStore((s) => s.approvals);
  const history = useStore((s) => s.history);
  const auditLog = useStore((s) => s.auditLog);
  const operator = useStore((s) => s.operator);
  const loadedApprovals = useStore((s) => s.loaded.approvals);
  const safety = useStore((s) => s.safety);

  const queueRef = useRef<HTMLDivElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const prevLengthRef = useRef(approvals.length);

  // After a card is resolved and removed, move focus to the next card's first
  // action button. When the queue is now empty, focus the heading.
  useEffect(() => {
    if (approvals.length < prevLengthRef.current) {
      const firstButton = queueRef.current?.querySelector<HTMLButtonElement>('button');
      if (firstButton) {
        firstButton.focus();
      } else {
        headingRef.current?.focus();
      }
    }
    prevLengthRef.current = approvals.length;
  }, [approvals.length]);

  // Refresh gateway data each time the screen mounts.
  useEffect(() => {
    void loadApprovals();
  }, []);

  const pendingCount = approvals.length;
  const pendingCountLabel =
    pendingCount === 0 ? 'nothing' : pendingCount === 1 ? '1 thing' : `${pendingCount} things`;

  return (
    <div className={styles.screen}>
      <div className={styles.header}>
        <h1 ref={headingRef} tabIndex={-1} className={styles.title}>
          The leash
        </h1>
        <span className={styles.subtitle}>you hold it · {pendingCountLabel} waiting</span>
        <div className={styles.spacer} />
        {pendingCount > 1 && (
          <ConfirmButton
            label="Decline all"
            confirmLabel="Decline all, confirm"
            onConfirm={() => {
              void declineAllMutation();
            }}
            tone="neutral"
            ariaLabel="Decline all"
            style={DECLINE_ALL_STYLE}
          />
        )}
      </div>

      <div className={`${styles.body} hachi-scroll`}>
        <div className={styles.content}>
          <LeashInfoBand />

          {pendingCount > 0 && (
            <div ref={queueRef} className={styles.queue}>
              {approvals.map((a) => (
                <ApprovalCard
                  key={a.id}
                  approval={a}
                  onAllowOnce={() => {
                    void approve(a.id);
                  }}
                  onAlwaysAllow={() => {
                    void allowAlways(a.id);
                  }}
                  onDecline={() => {
                    void decline(a.id);
                  }}
                />
              ))}
            </div>
          )}

          {!loadedApprovals ? (
            <PendingCard label="Checking the queue…" />
          ) : pendingCount === 0 ? (
            <div className={styles.empty}>
              <HachiMascot state="done" pose="lying" reduceMotion />
              <div className={styles.emptyTitle}>Nothing pending</div>
              <div className={styles.emptyText}>
                Hachi is on watch. It will ask here before doing anything risky.
              </div>
            </div>
          ) : null}

          <UncheckedActions
            safety={safety}
            onOpenSettings={() => navigate({ to: '/settings/permissions' })}
          />
          <PastDecisions history={history} loaded={loadedApprovals} />
          {operator && <PermissionAudit entries={auditLog} />}
        </div>
      </div>
    </div>
  );
}
