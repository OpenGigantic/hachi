// SignInGate: shows the app only to a page that may use the gateway. A page without a valid
// token gets the sign-in form instead, because everything else on it would be empty or wrong.

import type { ReactNode } from 'react';
import { USE_MOCKS } from '../../lib/data/client';
import { SignInForm } from './components/SignInForm';
import styles from './SignInGate.module.css';
import { useSignIn } from './store';

interface SignInGateProps {
  /** Called when the gateway has accepted a token and the tab holds it. */
  onSignedIn: () => void;
  children: ReactNode;
}

export function SignInGate({ onSignedIn, children }: SignInGateProps) {
  const status = useSignIn((s) => s.status);

  if (USE_MOCKS || status === 'open') return children;
  return (
    <main className={styles.page}>
      {status === 'signed-out' ? (
        <SignInForm onSignedIn={onSignedIn} />
      ) : (
        <p role="status" className={styles.waiting}>
          Connecting to Hachi on your machine…
        </p>
      )}
    </main>
  );
}
