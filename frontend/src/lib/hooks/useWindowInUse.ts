import { useSyncExternalStore } from 'react';

/** Return whether the window is on the screen and has the keyboard focus. */
export function useWindowInUse(): boolean {
  return useSyncExternalStore(subscribe, isInUse);
}

function isInUse(): boolean {
  return document.visibilityState === 'visible' && document.hasFocus();
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener('focus', onChange);
  window.addEventListener('blur', onChange);
  document.addEventListener('visibilitychange', onChange);
  return () => {
    window.removeEventListener('focus', onChange);
    window.removeEventListener('blur', onChange);
    document.removeEventListener('visibilitychange', onChange);
  };
}
