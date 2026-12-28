import { type ReactNode, useId, useState } from 'react';
import { Icon } from '../icons/Icon';
import styles from './Disclosure.module.css';

export interface DisclosureProps {
  label: string;
  /** What the label is about, for screen readers, where several buttons share a label. */
  subject?: string;
  /** Mounted only while it is open, so it can load what it shows. */
  children: ReactNode;
}

/** A button that shows and hides more detail below it. */
export function Disclosure({ label, subject, children }: DisclosureProps) {
  const [isOpen, setIsOpen] = useState(false);
  const panelId = useId();

  return (
    <div>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={isOpen}
        aria-controls={isOpen ? panelId : undefined}
        aria-label={subject ? `${label}: ${subject}` : undefined}
        onClick={() => setIsOpen((wasOpen) => !wasOpen)}
      >
        {label}
        <Icon name="chevron-down" size={14} />
      </button>
      {isOpen && (
        <div id={panelId} className={styles.panel} aria-live="polite">
          {children}
        </div>
      )}
    </div>
  );
}
