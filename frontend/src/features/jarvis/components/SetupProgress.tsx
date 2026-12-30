import styles from './SetupProgress.module.css';

export interface SetupProgressProps {
  label: string;
  /** From 0 to 100. */
  percent: number;
  /** What it is working on, cut to one line. */
  text: string;
  /** The uncut `text`, shown on hover. */
  title?: string;
  amount: string;
}

export function SetupProgress({ label, percent, text, title, amount }: SetupProgressProps) {
  return (
    <div className={styles.progress}>
      <div
        className={styles.track}
        role="progressbar"
        aria-label={label}
        aria-valuenow={Math.round(percent)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div className={styles.fill} style={{ width: `${percent}%` }} />
      </div>
      <div className={styles.line}>
        <span className={styles.text} title={title}>
          {text}
        </span>
        <span className={styles.amount}>{amount}</span>
      </div>
    </div>
  );
}
