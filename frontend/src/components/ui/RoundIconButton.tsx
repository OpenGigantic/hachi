// RoundIconButton: an icon button sized for a thumb, a 44px target painted as a 32px
// circle, with an optional count on it.

import { forwardRef } from 'react';
import { Icon } from '../icons/Icon';
import styles from './RoundIconButton.module.css';

export interface RoundIconButtonProps {
  icon: string;
  label: string;
  onClick: () => void;
  /** A count shown on the button, such as decisions waiting; hidden at zero. */
  badge?: number;
  isExpanded?: boolean;
  controls?: string;
  opensDialog?: boolean;
}

export const RoundIconButton = forwardRef<HTMLButtonElement, RoundIconButtonProps>(
  function RoundIconButton(
    { icon, label, onClick, badge, isExpanded, controls, opensDialog },
    ref,
  ) {
    return (
      <button
        ref={ref}
        type="button"
        className={styles.button}
        aria-label={label}
        aria-expanded={isExpanded}
        aria-controls={controls}
        aria-haspopup={opensDialog ? 'dialog' : undefined}
        onClick={(e) => {
          // Safari doesn't focus a button you tap, and a dialog gives focus back to
          // whatever had it when it opened.
          e.currentTarget.focus();
          onClick();
        }}
      >
        <Icon name={icon} size={18} />
        {badge !== undefined && badge > 0 && (
          <span className={styles.badge} aria-hidden="true">
            {badge}
          </span>
        )}
      </button>
    );
  },
);
