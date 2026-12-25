// ActivityToggle: the activity panel's control in the conversation header. While the
// panel is closed it also shows what's live: approvals that need you and tasks running.

import { useRef } from 'react';
import { Icon } from '../../components/icons/Icon';
import { useStore } from '../../lib/store/store';
import { needsYou } from './needsYou';
import styles from './ActivityToggle.module.css';

interface ActivityToggleProps {
  open: boolean;
  onToggle: () => void;
  /** The id of the panel this shows and hides. */
  controls: string;
}

export function ActivityToggle({ open, onToggle, controls }: ActivityToggleProps) {
  const waiting = useStore((s) => s.approvals.length);
  const running = useStore((s) => s.runs.length);
  const toggleRef = useRef<HTMLButtonElement>(null);

  // A count opens the panel and then disappears, so focus moves to the toggle that
  // stays, instead of falling to the page.
  function openFromCount() {
    onToggle();
    toggleRef.current?.focus();
  }

  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is for form fields and brings its own border and padding; this groups three buttons
    <div role="group" aria-label="Activity" className={styles.group}>
      {!open && waiting > 0 && (
        <button
          type="button"
          className={[styles.chip, styles.chipWaiting].join(' ')}
          aria-label={`${needsYou(waiting)}. Open activity`}
          onClick={openFromCount}
        >
          <Icon name="leash" size={16} />
          <span aria-hidden="true">{waiting}</span>
        </button>
      )}
      {!open && running > 0 && (
        <button
          type="button"
          className={[styles.chip, styles.chipRunning].join(' ')}
          aria-label={`${running} running. Open activity`}
          onClick={openFromCount}
        >
          <Icon name="activity" size={16} />
          <span aria-hidden="true">{running}</span>
        </button>
      )}
      <button
        ref={toggleRef}
        type="button"
        className={styles.toggle}
        aria-label="Activity panel"
        aria-expanded={open}
        aria-controls={open ? controls : undefined}
        title={open ? 'Close activity' : 'Open activity'}
        onClick={onToggle}
      >
        <Icon name="panel-right" size={18} />
      </button>
    </div>
  );
}
