import styles from './NothingHere.module.css';

interface NothingHereProps {
  onStartTask: () => void;
  onSetUpRoutine: () => void;
}

/** What the Work page shows while there are no tasks and no routines. */
export function NothingHere({ onStartTask, onSetUpRoutine }: NothingHereProps) {
  return (
    <div className={styles.empty}>
      Nothing here yet.{' '}
      <button type="button" className={styles.link} onClick={onStartTask}>
        Start a task
      </button>{' '}
      or{' '}
      <button type="button" className={styles.link} onClick={onSetUpRoutine}>
        set up a routine
      </button>
      .
    </div>
  );
}
