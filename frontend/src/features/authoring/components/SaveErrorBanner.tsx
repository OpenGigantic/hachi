import { Icon } from '../../../components/icons/Icon';
import styles from './SaveErrorBanner.module.css';

interface SaveErrorBannerProps {
  message: string;
  onDismiss: () => void;
}

/** Why the manual edit didn't save, with a button to dismiss it. */
export function SaveErrorBanner({ message, onDismiss }: SaveErrorBannerProps) {
  return (
    <div className={styles.banner}>
      <Icon name="x" size={14} />
      <span className={styles.message}>{message}</span>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className={styles.dismissButton}
      >
        <Icon name="x" size={12} />
      </button>
    </div>
  );
}
