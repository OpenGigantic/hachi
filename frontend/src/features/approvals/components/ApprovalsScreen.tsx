import { useNavigate } from '@tanstack/react-router';
import { useEffect, useRef } from 'react';
import { HachiMark } from '../../../components/brand/HachiMark';
import { PendingCard } from '../../../components/ui/PendingCard';
import { useStore } from '../../../lib/store/store';
import {
  allowAlways,
  approve,
  decline,
  declineAll as declineAllMutation,
  loadApprovals,
} from '../data';
import { ApprovalCard } from './ApprovalCard';
import styles from './ApprovalsScreen.module.css';
import { LeashInfoBand } from './LeashInfoBand';
import { PastDecisions } from './PastDecisions';
import { PermissionAudit } from './PermissionAudit';
import { UncheckedActions } from './UncheckedActions';

/** The leash screen: the pending queue, what runs unchecked, past decisions, and the audit log. */
export function ApprovalsScreen() {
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
  const pendingCountLabel = pendingCount === 1 ? '1 thing' : `${pendingCount} things`;

  return (
    <div className={styles.screen}>
      <div className={styles.header}>
        <h1 ref={headingRef} tabIndex={-1} className={styles.title}>
          The leash
        </h1>
        <span className={styles.subtitle}>you hold it · {pendingCountLabel} waiting</span>
        <div className={styles.spacer} />
        {pendingCount > 1 && (
          <button
            type="button"
            className={styles.declineAll}
            onClick={() => {
              void declineAllMutation();
            }}
          >
            Decline all
          </button>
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
              <HachiMark size={48} />
              <div className={styles.emptyTitle}>Nothing pending</div>
              <div className={styles.emptyText}>
                Hachi is on watch. It will ask here before doing anything risky.
              </div>
            </div>
          ) : null}

          <UncheckedActions safety={safety} onOpenSettings={() => navigate({ to: '/settings' })} />
          <PastDecisions history={history} loaded={loadedApprovals} />
          {operator && <PermissionAudit entries={auditLog} />}
        </div>
      </div>
    </div>
  );
}
