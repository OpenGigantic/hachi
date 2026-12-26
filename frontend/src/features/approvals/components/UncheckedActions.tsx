import { Icon } from '../../../components/icons/Icon';
import styles from './UncheckedActions.module.css';

// The gateway has no canonical list, so these are typical actions for each safety level.
const UNCHECKED_BY_LEVEL: Record<string, string[]> = {
  guarded: [
    'Reading files inside your project folder',
    'Searching the web to answer a question',
    'Reading your calendar and inbox (not sending)',
  ],
  standard: [
    'Reading files inside your project folder',
    'Searching the web to answer a question',
    'Reading your calendar and inbox (not sending)',
  ],
  open: [
    'Reading files inside your project folder',
    'Searching the web to answer a question',
    'Reading your calendar and inbox (not sending)',
    'Running shell commands in folders you approved',
    'Sending drafts you pre-approved',
  ],
};

function uncheckedActionsFor(level: string): string[] {
  return UNCHECKED_BY_LEVEL[level] ?? UNCHECKED_BY_LEVEL.standard;
}

export interface UncheckedActionsProps {
  safety: string;
  onOpenSettings: () => void;
}

/** The "Runs without a leash check" section for the current safety level. */
export function UncheckedActions({ safety, onOpenSettings }: UncheckedActionsProps) {
  return (
    <div>
      <h2 className={styles.heading}>Runs without a leash check</h2>
      <div className={styles.card}>
        <div className={styles.intro}>
          Typical for the <strong className={styles.level}>{safety}</strong> level. These run
          without asking, unless a rule under "Ask before…" in the settings covers them.
        </div>
        {uncheckedActionsFor(safety).map((action) => (
          <div key={action} className={styles.item}>
            <span className={styles.check}>
              <Icon name="check" size={15} />
            </span>
            {action}
          </div>
        ))}
        <button type="button" className={styles.settingsLink} onClick={onOpenSettings}>
          Tighten the leash in settings →
        </button>
      </div>
    </div>
  );
}
