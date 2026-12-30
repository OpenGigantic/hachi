import { Button } from '../../../components/ui/Button';
import { loadConfig } from '../../../lib/data/domains/config';
import styles from './UnreadableSettings.module.css';

export interface UnreadableSettingsProps {
  problem: string;
}

/** Stands in for a section whose values are in a settings file that can't be read. */
export function UnreadableSettings({ problem }: UnreadableSettingsProps) {
  return (
    <div role="alert" className={styles.problem}>
      <h1 className={styles.title}>Your settings can&apos;t be shown</h1>
      <p className={styles.detail}>{problem}</p>
      <p>Fix the file, then try again. Hachi didn&apos;t change it.</p>
      <Button variant="secondary" onClick={() => void loadConfig()}>
        Try again
      </Button>
    </div>
  );
}
