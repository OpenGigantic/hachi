// usePresence: lets a panel slide in and out instead of appearing and vanishing. It
// mounts the panel closed and opens it a frame later, so the open styles transition in,
// and keeps it mounted while it slides away.

import { useEffect, useState } from 'react';

export interface Presence {
  /** Whether to render the panel: open, or still sliding away. */
  isPresent: boolean;
  /** Whether the panel is in place; while false it is sliding in or out. */
  isShown: boolean;
}

/**
 * @param isOpen Whether the panel should be open.
 * @param exitMs How long it takes to slide away, as its CSS transition does.
 */
export function usePresence(isOpen: boolean, exitMs: number): Presence {
  // Something open from the start shows at once, so a page load doesn't animate it.
  const [isMounted, setIsMounted] = useState(isOpen);
  const [isEntered, setIsEntered] = useState(isOpen);

  useEffect(() => {
    if (isOpen) {
      setIsMounted(true);
      // Two frames: the first paints the closed styles, the second starts the transition.
      let inner = 0;
      const outer = requestAnimationFrame(() => {
        inner = requestAnimationFrame(() => setIsEntered(true));
      });
      return () => {
        cancelAnimationFrame(outer);
        cancelAnimationFrame(inner);
      };
    }
    setIsEntered(false);
    const timer = window.setTimeout(() => setIsMounted(false), exitMs);
    return () => window.clearTimeout(timer);
  }, [isOpen, exitMs]);

  return { isPresent: isOpen || isMounted, isShown: isOpen && isEntered };
}
