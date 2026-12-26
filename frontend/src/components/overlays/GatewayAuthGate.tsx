// ============================================================
// GatewayAuthGate: sign-in screen for a tab without the gateway token.
// Shown when the gateway answers 401 unauthorized, so the user can paste
// the token from ~/.hachi/gateway-token instead of opening a new tab.
// ============================================================

import type { FormEvent } from 'react';
import { useState, useSyncExternalStore } from 'react';
import { isAuthRequired, setGatewayToken, subscribeAuthRequired } from '../../lib/data/client';
import { HachiMark } from '../brand/HachiMark';
import { Button } from '../ui/Button';
import { Input } from '../ui/Input';
import styles from './GatewayAuthGate.module.css';

/** The characters that an HTTP header can carry, without spaces. */
const TOKEN = /^[!-~]+$/;

export const REFUSED_TOKEN = "Hachi doesn't accept this token. Copy the whole line from the file.";

export interface GatewayAuthGateProps {
  /** Called after the token is stored; defaults to reloading the page. */
  onSignedIn?: () => void;
  /** Checks the stored token before that, and returns the reason when it can't be used. */
  checkToken?: () => Promise<string | undefined>;
}

/** Take the token out of what was pasted, which can be a link that ends in `#token=…`. */
function readToken(pasted: string): string {
  const text = pasted.trim();
  const fragment = text.split('#')[1];
  return (fragment && new URLSearchParams(fragment).get('token')) || text;
}

export function GatewayAuthGate({
  onSignedIn = () => window.location.reload(),
  checkToken,
}: GatewayAuthGateProps = {}) {
  const authRequired = useSyncExternalStore(subscribeAuthRequired, isAuthRequired);
  const [pasted, setPasted] = useState('');
  const [error, setError] = useState<string>();
  const [isChecking, setIsChecking] = useState(false);

  if (!authRequired) return null;

  const token = readToken(pasted);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token || isChecking) return;
    if (!TOKEN.test(token)) return setError(REFUSED_TOKEN);
    setGatewayToken(token);
    if (checkToken) {
      setIsChecking(true);
      const problem = await checkToken();
      setIsChecking(false);
      if (problem) return setError(problem);
    }
    onSignedIn();
  }

  return (
    <main className={styles.page}>
      <form className={styles.card} onSubmit={(event) => void handleSubmit(event)}>
        <span className={styles.mark}>
          <HachiMark size={40} />
        </span>
        <h1 className={styles.title}>Sign in to the gateway</h1>
        <p className={styles.body}>
          This tab does not have the gateway token. Copy the token from{' '}
          <code>~/.hachi/gateway-token</code> and paste it here, or run{' '}
          <code>hachi serve --open</code> to open a signed-in tab.
        </p>
        <Input
          label="Gateway token"
          type="password"
          mono
          value={pasted}
          onChange={(value) => {
            setPasted(value);
            setError(undefined);
          }}
          error={error}
          helperText="This tab keeps it until you close the tab. Another tab asks again."
          placeholder="Paste the token"
          required
        />
        <Button type="submit" disabled={!token} loading={isChecking}>
          Sign in
        </Button>
        <p className={styles.body}>
          <code>hachi serve</code> also prints the full path, as "Token file". If you set{' '}
          <code>HACHI_GATEWAY_API_TOKEN</code> yourself, use that value.
        </p>
      </form>
    </main>
  );
}
