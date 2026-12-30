import { useEffect, useState } from 'react';

/** The time between two blinks. */
const REST_MS = 7000;
const CLOSED_MS = 140;

/** Return whether the eyes are shut, which they are for a moment every few seconds. */
export function useBlink(isAwake: boolean): boolean {
  const [isShut, setIsShut] = useState(false);

  useEffect(() => {
    if (!isAwake) return;
    const timer = setTimeout(() => setIsShut(!isShut), isShut ? CLOSED_MS : REST_MS);
    return () => clearTimeout(timer);
  }, [isAwake, isShut]);

  return isAwake && isShut;
}
