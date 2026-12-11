import { Icon } from '../../../components/icons/Icon';
import styles from './NoTargets.module.css';

/** Shown in place of the editor when the gateway lists no targets. */
export function NoTargets() {
  return (
    <div className={styles.root}>
      <span className={styles.icon}>
        <Icon name="folder" size={32} />
      </span>
      <div className={styles.title}>No .og targets found</div>
      <div className={styles.hint}>
        Connect to a running Hachi gateway to load your brain, skill, and config targets.
      </div>
    </div>
  );
}
