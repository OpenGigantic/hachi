import { useEffect } from 'react';
import { loadJarvisStatus } from './data';

const PAUSE_MS = 2500;

/**
 * While `isActive`, loads the status again and again, so a permission that you grant in
 * System Settings shows up. Checks never overlap, and stop while the page is hidden.
 */
export function usePermissionChecks(isActive: boolean): void {
  useEffect(() => {
    if (!isActive) return;
    const stopped = new AbortController();
    let timer: number | undefined;
    let isChecking = false;

    async function check() {
      isChecking = true;
      await loadJarvisStatus(stopped.signal);
      isChecking = false;
      scheduleNext();
    }

    function scheduleNext() {
      if (stopped.signal.aborted || document.hidden) return;
      timer = window.setTimeout(() => void check(), PAUSE_MS);
    }

    function onVisibilityChange() {
      window.clearTimeout(timer);
      if (!document.hidden && !isChecking) void check();
    }

    scheduleNext();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      stopped.abort();
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [isActive]);
}
