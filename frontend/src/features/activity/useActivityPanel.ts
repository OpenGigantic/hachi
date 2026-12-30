import { useCallback, useEffect, useState } from 'react';
import { useStore } from '../../lib/store/store';

/** localStorage key that remembers whether you left the activity panel open. */
export const ACTIVITY_OPEN_KEY = 'hachi.activity.open';

/** The id the panel carries, so the toggle that shows it can point at it. */
export const ACTIVITY_PANEL_ID = 'hachi-activity';

export interface ActivityPanelState {
  open: boolean;
  toggle: () => void;
}

/**
 * Whether the activity panel is open, remembered in this browser.
 *
 * Until you open or close it once, it starts open, except before your first
 * conversation, when there is nothing to show yet. Conversations load after the
 * first paint, so once there are some the open default is saved: later loads then
 * open the panel at once, instead of opening it and sliding the chat over.
 */
export function useActivityPanel(): ActivityPanelState {
  const hasSessions = useStore((s) => s.sessions.length > 0);
  const [chosen, setChosen] = useState<boolean | null>(readChoice);
  const open = chosen ?? hasSessions;

  useEffect(() => {
    if (chosen === null && hasSessions) {
      setChosen(true);
      saveChoice(true);
    }
  }, [chosen, hasSessions]);

  const toggle = useCallback(() => {
    const next = !open;
    setChosen(next);
    saveChoice(next);
  }, [open]);

  return { open, toggle };
}

// localStorage throws in some private browsing modes; the panel then just
// forgets your choice when the page reloads.
function readChoice(): boolean | null {
  try {
    const saved = localStorage.getItem(ACTIVITY_OPEN_KEY);
    return saved === null ? null : saved === '1';
  } catch {
    return null;
  }
}

function saveChoice(open: boolean): void {
  try {
    localStorage.setItem(ACTIVITY_OPEN_KEY, open ? '1' : '0');
  } catch {
    // Not saved; the choice still holds until the page reloads.
  }
}
