// useGatewayHeartbeat: keeps the connection state true on a page that sends no requests.

import { useEffect } from 'react';
import { checkGateway } from '../data/client';

const CHECK_MS = 10_000;
/** While the gateway is away, a person waits for it to come back. */
const RETRY_MS = 3_000;

/**
 * Ask the gateway now and then whether it is there, while the page is visible.
 *
 * Every request sets the reconnecting flag, so an idle page only has to send one.
 *
 * @param isLive - Whether the page talks to a gateway at all.
 * @param onReturn - Called when the gateway answers again after it was away. Pass a stable function.
 */
export function useGatewayHeartbeat(isLive: boolean, onReturn: () => void): void {
  useEffect(() => {
    if (!isLive) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let isThere = true;
    let isAsking = false;
    let isOver = false;

    const plan = () => {
      clearTimeout(timer);
      if (isOver || document.visibilityState !== 'visible') return;
      timer = setTimeout(() => void ask(), isThere ? CHECK_MS : RETRY_MS);
    };
    const ask = async () => {
      if (isAsking) return;
      isAsking = true;
      const wasThere = isThere;
      isThere = await checkGateway();
      isAsking = false;
      if (isOver) return;
      if (isThere && !wasThere) onReturn();
      plan();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') void ask();
      else clearTimeout(timer);
    };

    plan();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      isOver = true;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [isLive, onReturn]);
}
