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

export interface GatewayAuthGateProps {
  /** Called after the token is stored; defaults to reloading the page. */
  onSignedIn?: () => void;
}

export function GatewayAuthGate({
  onSignedIn = () => window.location.reload(),
}: GatewayAuthGateProps = {}) {
  const authRequired = useSyncExternalStore(subscribeAuthRequired, isAuthRequired);
  const [token, setToken] = useState('');

  if (!authRequired) return null;

  const trimmed = token.trim();

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!trimmed) return;
    setGatewayToken(trimmed);
    onSignedIn();
  }

  return (
    <main className={styles.page}>
      <form className={styles.card} onSubmit={handleSubmit}>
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
          value={token}
          onChange={setToken}
          placeholder="Paste the token"
          required
        />
        <Button type="submit" disabled={!trimmed}>
          Sign in
        </Button>
      </form>
    </main>
  );
}
