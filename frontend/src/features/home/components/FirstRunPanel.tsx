// FirstRunPanel: the Home screen's welcome, shown before the first session.

import { Icon } from '../../../components/icons/Icon';
import { HachiMark } from '../../../components/brand/HachiMark';
import styles from './FirstRunPanel.module.css';

// ---- FirstRunPanel: shown when sessions.length === 0 ----

interface FirstRunPanelProps {
  onStart: () => void;
  onSetup: () => void;
}

export function FirstRunPanel({ onStart, onSetup }: FirstRunPanelProps) {
  return (
    <div className={styles.panel}>
      <HachiMark size={40} />
      <div>
        <div className={styles.title}>Welcome. Hachi is ready</div>
        <div className={styles.description}>
          Give Hachi a task and watch it work. Connect integrations to unlock more capabilities.
        </div>
      </div>

      <div className={styles.actions}>
        <button
          type="button"
          className={['hachi-mcp-submit-btn', styles.startButton].filter(Boolean).join(' ')}
          onClick={onStart}
        >
          <Icon name="arrow-up" size={15} />
          Start your first task
        </button>
        <button
          type="button"
          className={['hachi-first-run-setup-btn', styles.setupButton].filter(Boolean).join(' ')}
          onClick={onSetup}
        >
          <Icon name="settings" size={15} />
          Connect integrations
        </button>
      </div>
    </div>
  );
}
