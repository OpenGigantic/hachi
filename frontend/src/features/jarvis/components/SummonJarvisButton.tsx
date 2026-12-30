import { useEffect } from 'react';
import { isMac } from '../../../lib/ui/platform';
import { useStore } from '../../../lib/store/store';
import { loadJarvisStatus } from '../data';
import styles from './SummonJarvisButton.module.css';

export interface SummonJarvisButtonProps {
  onBeforeOpen?: () => void;
}

/**
 * macOS-only Sidebar trigger that opens the Jarvis summoning & onboarding overlay.
 * Renders nothing on non-macOS browsers so Windows/Linux users see no dead control.
 */
export function SummonJarvisButton({ onBeforeOpen }: SummonJarvisButtonProps) {
  const status = useStore((s) => s.jarvisStatus);
  const setJarvisOpen = useStore((s) => s.setJarvisOpen);
  const dataMode = useStore((s) => s.dataMode);

  const macClient = isMac();

  useEffect(() => {
    if (!macClient || dataMode !== 'live') return;
    void loadJarvisStatus();
  }, [macClient, dataMode]);

  if (!macClient) return null;
  if (status && !status.supported) return null;

  const ready = Boolean(status?.installed && status.permissions.all_required_granted);
  const installed = Boolean(status?.installed);

  const handleClick = () => {
    onBeforeOpen?.();
    setJarvisOpen(true);
  };

  return (
    <button
      type="button"
      className={ready ? styles.buttonReady : styles.button}
      onClick={handleClick}
      aria-label={ready ? 'Jarvis on watch' : 'Summon Jarvis'}
    >
      <span className={styles.orbGlyph} aria-hidden="true">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
          <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="1.2" opacity="0.85" />
          <ellipse
            cx="12"
            cy="12"
            rx="4.5"
            ry="9"
            stroke="currentColor"
            strokeWidth="1"
            opacity="0.7"
          />
          <ellipse
            cx="12"
            cy="12"
            rx="9"
            ry="4.2"
            stroke="currentColor"
            strokeWidth="1"
            opacity="0.7"
          />
          <circle cx="12" cy="12" r="2.2" fill="currentColor" />
        </svg>
      </span>
      <span className={styles.copy}>
        <span className={styles.label}>{ready ? 'Jarvis' : 'Summon Jarvis'}</span>
        <span className={styles.meta}>
          {ready ? 'on watch' : installed ? 'finish setup' : 'macOS desktop use'}
        </span>
      </span>
      <span className={ready ? styles.dotReady : styles.dotIdle} aria-hidden="true" />
    </button>
  );
}
