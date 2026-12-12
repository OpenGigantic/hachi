import { Icon } from '../../../components/icons/Icon';
import styles from './PatchSummary.module.css';

interface PatchSummaryProps {
  target: string;
  applied: boolean;
  hasDiff: boolean;
  addCount: number;
  delCount: number;
  onRevert: () => void;
  onReject: () => void;
  onApply: () => void;
}

/** The patch's size and its actions: Reject and Apply, or Revert once it's applied. */
export function PatchSummary({
  target,
  applied,
  hasDiff,
  addCount,
  delCount,
  onRevert,
  onReject,
  onApply,
}: PatchSummaryProps) {
  return (
    <>
      {/* Patch summary row: only shown when a diff exists */}
      {(hasDiff || applied) && (
        <div className={styles.summary}>
          {/* Applied badge */}
          {applied && (
            <span className={styles.appliedBadge}>
              <span className={styles.appliedDot} />
              applied
            </span>
          )}

          {/* Derived diff summary */}
          <span className={styles.summaryText}>
            {hasDiff ? `+${addCount} −${delCount} lines · ${target ?? ''}` : (target ?? '')}
          </span>

          {/* Action buttons */}
          <div className={styles.actions}>
            {applied ? (
              <button
                type="button"
                onClick={onRevert}
                className={['hachi-auth-revert-btn', styles.revertButton].filter(Boolean).join(' ')}
              >
                <Icon name="refresh" size={13} />
                Revert
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className={['hachi-cancel-btn', styles.rejectButton].filter(Boolean).join(' ')}
                  onClick={onReject}
                >
                  <Icon name="x" size={13} />
                  Reject
                </button>
                <button
                  type="button"
                  className={['hachi-mcp-submit-btn', styles.applyButton].filter(Boolean).join(' ')}
                  onClick={onApply}
                >
                  <Icon name="check" size={13} />
                  Apply patch
                </button>
              </>
            )}
          </div>
        </div>
      )}

      {/* Post-apply confirmation line */}
      {applied && (
        <div className={styles.appliedNote}>
          <Icon name="check" size={14} />
          Written to ~/.hachi/skills/{target} &middot; skill re-indexed
        </div>
      )}
    </>
  );
}
