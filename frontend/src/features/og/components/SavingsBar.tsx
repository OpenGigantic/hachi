import type { OgNode } from '../../../lib/data/types';
import { EMPTY_VALUE } from '../../../lib/ui/format';
import styles from './SavingsBar.module.css';

interface SavingsBarProps {
  dn: OgNode;
}

/** How much smaller the index pass is than the whole node, as a figure and a bar. */
export function SavingsBar({ dn }: SavingsBarProps) {
  // BB-207: a node with no full content (only a summary) has nothing to compare
  // against, and one whose index pass costs more than its full pass saves nothing.
  const hasFull = dn.full > 0;
  const savedPct = hasFull ? Math.round((1 - dn.index / dn.full) * 100) : 0;
  const saves = hasFull && savedPct >= 0;
  const barWidth = hasFull ? Math.min(100, Math.round((dn.index / dn.full) * 100)) : 0;

  return (
    <div className={styles.savings}>
      <div className={styles.header}>
        <span className={styles.caption}>Index-pass vs the whole node</span>
        <span
          className={[styles.figure, saves ? styles.saves : styles.noSaving]
            .filter(Boolean)
            .join(' ')}
        >
          {hasFull ? (
            <>
              {saves ? '−' : '+'}
              {Math.abs(savedPct)}% tokens
            </>
          ) : (
            EMPTY_VALUE
          )}
        </span>
      </div>
      <div className={styles.track}>
        <div className={styles.fullLabel}>
          <span className={styles.fullText}>vs full: {dn.full} tok</span>
        </div>
        {hasFull && (
          <div className={styles.fill} style={{ width: `${barWidth}%` }}>
            <span className={styles.fillText}>{dn.index}</span>
          </div>
        )}
      </div>
    </div>
  );
}
