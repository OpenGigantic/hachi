// SignInGate: shows the app only to a page that may use the gateway. A page without a valid
// token gets the sign-in form instead, because everything else on it would be empty or wrong.

import { type ReactNode, useSyncExternalStore } from 'react';
import { GatewayAuthGate, REFUSED_TOKEN } from '../../components/overlays/GatewayAuthGate';
import {
  ApiError,
  checkGatewayToken,
  getGatewayAccess,
  isNetworkError,
  subscribeAuthRequired,
  USE_MOCKS,
} from '../../lib/data/client';
import styles from './SignInGate.module.css';

interface SignInGateProps {
  /** Called when the gateway has accepted a token and the tab holds it. */
  onSignedIn: () => void;
  children: ReactNode;
}

export function SignInGate({ onSignedIn, children }: SignInGateProps) {
  const access = useSyncExternalStore(subscribeAuthRequired, getGatewayAccess);

  if (USE_MOCKS || access === 'open') return children;
  if (access === 'signed-out') {
    return <GatewayAuthGate checkToken={findProblem} onSignedIn={onSignedIn} />;
  }
  return (
    <main className={styles.page}>
      <p role="status" className={styles.waiting}>
        Connecting to Hachi on your machine…
      </p>
    </main>
  );
}

/** Return why the gateway doesn't let the page in with the stored token, if it doesn't. */
async function findProblem(): Promise<string | undefined> {
  try {
    await checkGatewayToken();
    return undefined;
  } catch (err) {
    return explain(err);
  }
}

function explain(err: unknown): string {
  if (isNetworkError(err)) return "Hachi doesn't answer. Check that hachi serve is running.";
  if (err instanceof ApiError) return err.status === 401 ? REFUSED_TOKEN : err.message;
  return "This browser doesn't let the page keep the token. Allow it to store site data, then try again.";
}
