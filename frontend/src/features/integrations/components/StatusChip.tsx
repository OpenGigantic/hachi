import type { Integration, McpServer } from '../../../lib/data/types';
import styles from './StatusChip.module.css';

const LABELS: Record<Integration['status'] | McpServer['status'], string> = {
  connected: 'connected',
  degraded: 'degraded',
  none: 'not connected',
  loading: 'loading',
  starting: 'starting',
  pending: 'needs restart',
  blocked: "can't reach",
};

export type StatusChipProps = {
  status: Integration['status'] | McpServer['status'];
  /** `card` for an account card, `row` for the smaller chip in the server table. */
  size: 'card' | 'row';
};

export function StatusChip({ status, size }: StatusChipProps) {
  return (
    <span className={[styles.chip, styles[size], styles[status]].filter(Boolean).join(' ')}>
      <span className={styles.dot} />
      {LABELS[status]}
    </span>
  );
}
