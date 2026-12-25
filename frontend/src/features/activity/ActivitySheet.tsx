// ActivitySheet: the activity panel on a phone, as a dialog that slides in over the
// screen. It renders outside the app, which goes inert behind it like behind search, so
// a screen reader can't wander out of it. Focus goes back to the button that opened it.

import { type KeyboardEvent, useEffect } from 'react';
import { createPortal } from 'react-dom';
import { useFocusTrap } from '../../lib/hooks/useFocusTrap';
import { usePresence } from '../../lib/hooks/usePresence';
import { useStore } from '../../lib/store/store';
import { SLIDE_MS } from '../../lib/ui/motion';
import { ActivityPanel, type ActivityPanelProps } from './ActivityPanel';
import styles from './ActivitySheet.module.css';

export interface ActivitySheetProps extends ActivityPanelProps {
  /** Whether the sheet is open; it stays on screen while it slides away. Defaults to true. */
  isOpen?: boolean;
  onClose: () => void;
}

export function ActivitySheet({ isOpen = true, onClose, ...panel }: ActivitySheetProps) {
  const { isPresent, isShown } = usePresence(isOpen, SLIDE_MS);
  const trapRef = useFocusTrap<HTMLDivElement>(isOpen);
  const setActivitySheetOpen = useStore((s) => s.setActivitySheetOpen);

  // The root layout makes the app inert while this is set; closing, or leaving the page
  // for one the sheet links to, clears it.
  useEffect(() => {
    if (!isOpen) return;
    setActivitySheetOpen(true);
    return () => setActivitySheetOpen(false);
  }, [isOpen, setActivitySheetOpen]);

  // Clearing the flag in the same update that closes the sheet lets focus return to
  // the app once it stops being inert (BB-268).
  function close() {
    setActivitySheetOpen(false);
    onClose();
  }

  function closeOnEscape(e: KeyboardEvent) {
    if (!isOpen || e.key !== 'Escape' || e.nativeEvent.isComposing) return;
    e.stopPropagation();
    close();
  }

  if (!isPresent) return null;

  return createPortal(
    <div
      ref={trapRef}
      id={panel.id}
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${panel.id}-title`}
      // While it slides away, it's already gone for assistive tech.
      aria-hidden={isOpen ? undefined : true}
      data-shown={isShown ? 'true' : 'false'}
      // A tap on text inside keeps focus in the dialog, so Escape and Tab still work.
      tabIndex={-1}
      className={styles.sheet}
      onKeyDown={closeOnEscape}
    >
      <ActivityPanel {...panel} onClose={close} />
    </div>,
    document.body,
  );
}
