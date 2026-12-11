// NeedsYou: the approvals waiting on the leash, on the Home screen.
// It shows the first three and links to the Approvals screen for the rest.

import { useNavigate } from '@tanstack/react-router';
import { useStore } from '../../../lib/store/store';
import { Icon } from '../../../components/icons/Icon';
import { ApprovalCard } from './ApprovalCard';
import styles from './NeedsYou.module.css';

export function NeedsYou() {
  const navigate = useNavigate();
  const approvals = useStore((s) => s.approvals);
  const allowApproval = useStore((s) => s.allowApproval);
  const declineApproval = useStore((s) => s.declineApproval);

  const pendingCount = approvals.length;
  if (pendingCount === 0) return null;
  const pendingCountStr = pendingCount === 1 ? '1 thing' : `${pendingCount} things`;

  return (
    <div>
      <div className={styles.heading}>
        <span className={styles.leashIcon}>
          <Icon name="leash" size={17} />
        </span>
        <h2 className={styles.title}>What needs you</h2>
        <span className={styles.count}>{pendingCountStr} waiting on the leash</span>
      </div>

      <div className={styles.list}>
        {approvals.slice(0, 3).map((a) => (
          <ApprovalCard
            key={a.id}
            approval={a}
            onAllow={() => allowApproval(a.id)}
            onDecline={() => declineApproval(a.id)}
          />
        ))}
        {approvals.length > 3 && (
          <button
            type="button"
            className="hachi-more-approvals-link"
            onClick={() => navigate({ to: '/approvals' })}
          >
            + {approvals.length - 3} more waiting on the leash →
          </button>
        )}
      </div>
    </div>
  );
}
