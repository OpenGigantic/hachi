// ============================================================
// Review screen: /review   (eval loop)
// Lists agent interaction turns; lets the user rate each thumbs-up/down
// with optional notes, wired to:
//   GET  /interactions
//   PUT  /interactions/{id}/rating
// ============================================================

import { useEffect } from 'react';
import { useStore } from '../../lib/store/store';
import { Icon } from '../../components/icons/Icon';
import type { AgentInteraction } from '../../lib/data/types';
import { loadInteractions } from './data';
import { PendingCard } from '../../components/ui/PendingCard';
import { InteractionCard } from './components/InteractionCard';
import styles from './Review.module.css';
// ---- main screen ----

export function Review() {
  const interactions = useStore((s) => s.interactions) as AgentInteraction[];
  const loadedReview = useStore((s) => s.loaded.review);

  useEffect(() => {
    void loadInteractions();
  }, []);

  return (
    <div className={styles.page}>
      {/* header bar */}
      <div className={styles.header}>
        <h1 className={styles.title}>Review</h1>
        <span className={styles.subtitle}>rate each turn to improve Hachi</span>
        <div className={styles.spacer} />
        <span className={styles.turnCount}>
          {interactions.length} turn{interactions.length !== 1 ? 's' : ''}
        </span>
      </div>

      {/* scrollable body */}
      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.list}>
          {!loadedReview ? (
            <PendingCard label="Loading interactions…" />
          ) : interactions.length === 0 ? (
            <div className={styles.empty}>
              <div className={styles.emptyIcon}>
                <Icon name="eye" size={28} />
              </div>
              No interactions to review yet. Start a conversation with Hachi.
            </div>
          ) : (
            interactions.map((ix) => <InteractionCard key={ix.id} ix={ix} />)
          )}
        </div>
      </div>
    </div>
  );
}
