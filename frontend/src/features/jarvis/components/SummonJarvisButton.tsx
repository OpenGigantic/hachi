import { useStore } from '../../../lib/store/store';
import { isMac } from '../../../lib/ui/platform';
import styles from './SummonJarvisButton.module.css';

export interface SummonJarvisButtonProps {
  onBeforeOpen?: () => void;
}

/** Opens the preview of Jarvis. Only a Mac shows it, because Jarvis is an app for macOS. */
export function SummonJarvisButton({ onBeforeOpen }: SummonJarvisButtonProps) {
  const setJarvisOpen = useStore((s) => s.setJarvisOpen);
  if (!isMac()) return null;

  const handleClick = () => {
    onBeforeOpen?.();
    setJarvisOpen(true);
  };

  return (
    <button
      type="button"
      className={styles.button}
      onClick={handleClick}
      aria-label="Summon Jarvis, coming soon"
    >
      <span className={styles.icon} aria-hidden="true">
        <svg
          viewBox="0 0 24 24"
          width="18"
          height="18"
          fill="none"
          stroke="currentColor"
          aria-hidden="true"
        >
          <circle cx="12" cy="12" r="9" />
          <ellipse cx="12" cy="12" rx="4.5" ry="9" />
          <ellipse cx="12" cy="12" rx="9" ry="4.2" />
          <circle cx="12" cy="12" r="2.2" fill="currentColor" />
        </svg>
      </span>
      <span className={styles.label}>Summon Jarvis</span>
      <span className={styles.progress}>soon</span>
    </button>
  );
}
