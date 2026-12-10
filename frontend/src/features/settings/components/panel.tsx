// Shared style tokens and small presentational helpers for the Settings area.
// Keeps the sectioned Settings panels visually consistent (card / heading /
// input / select / label) without each file re-declaring the same objects.

import type React from 'react';
import styles from './panel.module.css';

/**
 * Panel header shown at the top of each Settings section.
 * Renders as an <h2> (the shell owns the single <h1> "Settings").
 */
export function PanelHeader({
  title,
  subtitle,
  right,
}: {
  title: string;
  subtitle?: string;
  right?: React.ReactNode;
}) {
  return (
    <div className={styles.panelHeader}>
      <div className={styles.panelHeaderText}>
        <h2 className={styles.panelTitle}>{title}</h2>
        {subtitle && <div className={styles.panelSubtitle}>{subtitle}</div>}
      </div>
      {right && <div className={styles.panelActions}>{right}</div>}
    </div>
  );
}

/** Inline toast/banner used inside section panels (errors and confirmations). */
export function Banner({ message, type }: { message: string; type: 'success' | 'error' }) {
  return (
    <div
      className={[styles.banner, type === 'success' ? styles.bannerSuccess : styles.bannerError]
        .filter(Boolean)
        .join(' ')}
    >
      {message}
    </div>
  );
}
