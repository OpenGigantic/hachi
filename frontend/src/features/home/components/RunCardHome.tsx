// RunCardHome: one running task on the Home screen, with its status, progress, and spend.

import { statusMeta } from '../../../lib/ui/status';
import { fmtUSD } from '../../../lib/ui/format';
import styles from './RunCardHome.module.css';

// ---- DoingNow run card ----

interface RunCardHomeProps {
  title: string;
  status: string;
  progress: number;
  meta?: string;
  spent: number;
  budget: number;
  onClick: () => void;
}

export function RunCardHome({
  title,
  status,
  progress,
  meta,
  spent,
  budget,
  onClick,
}: RunCardHomeProps) {
  const sm = statusMeta(status);
  const pct = Math.round(progress * 100);

  return (
    // biome-ignore lint/a11y/useSemanticElements: the card holds block-level rows, and a native button would bring its own layout and font styles
    <div
      className={['hachi-runcard-home', styles.card].filter(Boolean).join(' ')}
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onClick();
        }
      }}
    >
      {/* title + status pill */}
      <div className={styles.header}>
        <span className={styles.title}>{title}</span>
        <span className={styles.statusPill} style={{ background: sm.bg, color: sm.fg }}>
          <span className={styles.statusDot} style={{ background: sm.dot }} />
          {sm.text}
        </span>
      </div>

      {/* progress bar */}
      <div className={styles.progressTrack}>
        <div className={styles.progressFill} style={{ width: `${pct}%` }} />
      </div>

      {/* meta + cost */}
      <div className={styles.footer}>
        <span>{meta}</span>
        <span className={styles.cost}>
          spent {fmtUSD(spent)} of {fmtUSD(budget)}
        </span>
      </div>
    </div>
  );
}
