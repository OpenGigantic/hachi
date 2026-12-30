import { useEffect } from 'react';
import { loadSetup } from '../../lib/data/domains/setup';
import { useStore } from '../../lib/store/store';

/**
 * Open the setup when Hachi starts without the key that its provider needs.
 *
 * Until it has one, Hachi can't answer anything. The desktop app starts it that way on a new
 * computer, where there is no terminal that could ask.
 */
export function useSetupWithoutKey(isLive: boolean): void {
  useEffect(() => {
    if (isLive) void openSetupWithoutKey();
  }, [isLive]);
}

async function openSetupWithoutKey(): Promise<void> {
  await loadSetup();
  const { setup, openSetup } = useStore.getState();
  if (setup.isNeeded) openSetup();
}
