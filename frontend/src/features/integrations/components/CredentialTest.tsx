import { useEffect, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { CredentialTestResult } from '../data';
import { testCredentials } from '../data';
import styles from './CredentialTest.module.css';
import dialog from './dialog.module.css';

export type CredentialTestProps = {
  connectorId: string;
  disabled: boolean;
};

/** The "Test connection" button, hidden when the gateway has no test endpoint. */
export function CredentialTest({ connectorId, disabled }: CredentialTestProps) {
  // null: not tested or unavailable.
  const [testResult, setTestResult] = useState<CredentialTestResult | null | 'testing'>(null);
  const [testAvailable, setTestAvailable] = useState<boolean | null>(null);

  // Probe once on open: a 404 hides the button.
  useEffect(() => {
    let cancelled = false;
    testCredentials(connectorId)
      .then((result) => {
        if (cancelled) return;
        setTestAvailable(result !== null);
      })
      .catch(() => {
        if (!cancelled) setTestAvailable(true); // any other error means the endpoint exists
      });
    return () => {
      cancelled = true;
    };
  }, [connectorId]);

  async function handleTest() {
    setTestResult('testing');
    try {
      const result = await testCredentials(connectorId);
      if (result === null) setTestAvailable(false);
      setTestResult(result);
    } catch (err: unknown) {
      setTestResult({ ok: false, message: err instanceof Error ? err.message : 'Test failed' });
    }
  }

  if (!testAvailable) return null;
  const isTesting = testResult === 'testing';

  return (
    <div className={styles.test}>
      <button
        type="button"
        onClick={() => void handleTest()}
        disabled={disabled || isTesting}
        className={styles.button}
      >
        <Icon name="zap" size={13} />
        {isTesting ? 'Testing…' : 'Test connection'}
      </button>
      {testResult !== null && testResult !== 'testing' && (
        <div
          className={[styles.result, testResult.ok ? styles.ok : styles.failed]
            .filter(Boolean)
            .join(' ')}
          role="status"
        >
          <Icon name={testResult.ok ? 'check' : 'alert'} size={13} className={dialog.alignedIcon} />
          {testResult.message}
        </div>
      )}
    </div>
  );
}
