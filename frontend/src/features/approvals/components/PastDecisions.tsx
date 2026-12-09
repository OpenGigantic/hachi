import { Icon } from '../../../components/icons/Icon';
import { PendingCard } from '../../../components/ui/PendingCard';
import type { HistoryItem } from '../../../lib/data/types';
import { fmtRelative } from '../../../lib/ui/format';
import styles from './PastDecisions.module.css';

interface HistoryRowProps {
  item: HistoryItem;
}

function HistoryRow({ item }: HistoryRowProps) {
  return (
    <div className={styles.row}>
      <span className={styles.icon} style={{ color: item.color }}>
        <Icon name={item.icon} size={16} />
      </span>
      <div className={styles.text}>
        <div className={styles.request}>{item.request}</div>
        <div className={styles.meta}>
          {item.decision} · {item.ts !== undefined ? fmtRelative(item.ts) : item.when}
        </div>
      </div>
    </div>
  );
}

export interface PastDecisionsProps {
  history: HistoryItem[];
  loaded: boolean;
}

/** The "Past decisions" section. It always renders, with an empty card when there is no history. */
export function PastDecisions({ history, loaded }: PastDecisionsProps) {
  return (
    <div>
      <h2 className={styles.heading}>Past decisions</h2>
      <div className={styles.card}>
        {!loaded ? (
          <PendingCard label="Loading past decisions…" />
        ) : history.length > 0 ? (
          history.map((item) => <HistoryRow key={item.id} item={item} />)
        ) : (
          <div className={styles.empty}>
            No decisions yet. Approvals you resolve will show up here.
          </div>
        )}
      </div>
    </div>
  );
}
