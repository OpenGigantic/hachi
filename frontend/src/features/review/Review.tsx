// ============================================================
// Review screen: /review   (eval loop)
// Lists agent interaction turns; lets the user rate each thumbs-up/down
// with optional notes, wired to:
//   GET  /interactions
//   PUT  /interactions/{id}/rating
// ============================================================

import { Link } from '@tanstack/react-router';
import { useEffect } from 'react';
import { useStore } from '../../lib/store/store';
import { Icon } from '../../components/icons/Icon';
import { loadInteractions } from './data';
import { PendingCard } from '../../components/ui/PendingCard';
import { InteractionCard } from './components/InteractionCard';
import styles from './Review.module.css';
// ---- main screen ----

export function Review() {
  const interactions = useStore((s) => s.interactions);
  const loadedReview = useStore((s) => s.loaded.review);

  useEffect(() => {
    void loadInteractions();
  }, []);

  return (
    <div className={styles.page}>
      {/* header bar */}
      <div className={styles.header}>
        <h1 className={styles.title}>Review</h1>
        <span className={styles.subtitle}>Rate Hachi’s replies</span>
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
              <h2 className={styles.emptyTitle}>Nothing to review yet</h2>
              <p>After Hachi replies, you can rate the answer and leave a note here.</p>
              <Link to="/" className={styles.start}>
                Start a conversation
                <Icon name="arrow-right" size={16} />
              </Link>
            </div>
          ) : (
            interactions.map((ix) => <InteractionCard key={ix.id} ix={ix} />)
          )}
        </div>
      </div>
    </div>
  );
}
