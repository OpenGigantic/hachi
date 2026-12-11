// KennelCard: one skill pack you can add from the kennel.

import { useStore } from '../../../lib/store/store';
import { Icon } from '../../../components/icons/Icon';
import type { KennelItem } from '../../../lib/data/types';
import styles from './KennelCard.module.css';

export function KennelCard({ k }: { k: KennelItem }) {
  const addSkill = useStore((s) => s.addSkill);

  return (
    <div className={styles.card}>
      {/* header row */}
      <div className={styles.header}>
        <span className={styles.icon}>
          <Icon name={k.icon} size={17} />
        </span>
        <span className={styles.name}>{k.name}</span>
      </div>

      {/* description */}
      <div className={styles.description}>{k.desc}</div>

      {/* add button */}
      <button
        type="button"
        className={['hachi-kennel-add-btn', styles.addButton].filter(Boolean).join(' ')}
        onClick={() => addSkill(k.id)}
      >
        Add
      </button>
    </div>
  );
}
