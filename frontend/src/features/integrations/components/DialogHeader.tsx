import { Icon } from '../../../components/icons/Icon';
import styles from './dialog.module.css';

export type DialogHeaderProps = {
  titleId: string;
  title: string;
  subtitle: string;
  isBusy: boolean;
  onClose: () => void;
};

export function DialogHeader({ titleId, title, subtitle, isBusy, onClose }: DialogHeaderProps) {
  return (
    <div className={styles.head}>
      <div>
        <div id={titleId} className={styles.title}>
          {title}
        </div>
        <div className={styles.subtitle}>{subtitle}</div>
      </div>
      <button
        type="button"
        onClick={isBusy ? undefined : onClose}
        disabled={isBusy}
        aria-label="Close dialog"
        className={styles.close}
      >
        <Icon name="x" size={16} />
      </button>
    </div>
  );
}
