import styles from './ModeToggle.module.css';
interface ModeToggleProps {
  isDiff: boolean;
  onChange: (mode: 'diff' | 'source') => void;
}

/** Switches the viewer between the diff and the resulting source. */
export function ModeToggle({ isDiff, onChange }: ModeToggleProps) {
  return (
    <div className={styles.toggle}>
      <button
        type="button"
        aria-pressed={isDiff}
        onClick={() => onChange('diff')}
        title="Show unified diff: added lines (+) and removed lines (−) against the current saved state"
        className={`${styles.option} ${isDiff ? styles.active : styles.inactive}`}
      >
        Diff
      </button>
      <button
        type="button"
        aria-pressed={!isDiff}
        onClick={() => onChange('source')}
        title="Show the resulting file after the patch is applied. Deleted lines are hidden"
        className={`${styles.option} ${isDiff ? styles.inactive : styles.active}`}
      >
        Source
      </button>
    </div>
  );
}
