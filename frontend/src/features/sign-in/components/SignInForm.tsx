// SignInForm: says that the page has no valid token, where the token is, and takes it.

import { type FormEvent, useState } from 'react';
import { HachiMark } from '../../../components/brand/HachiMark';
import { Button } from '../../../components/ui/Button';
import { Input } from '../../../components/ui/Input';
import { ApiError, isNetworkError, signIn } from '../../../lib/data/client';
import styles from './SignInForm.module.css';

/** The characters that an HTTP header can carry, without spaces. */
const TOKEN = /^[!-~]+$/;
const REFUSED = "Hachi doesn't accept this token. Copy the whole line from the file.";

/** Take the token out of what was pasted, which can be a link that ends in `#token=…`. */
function readToken(pasted: string): string {
  const text = pasted.trim();
  const fragment = text.split('#')[1];
  return (fragment && new URLSearchParams(fragment).get('token')) || text;
}

function explain(err: unknown): string {
  if (isNetworkError(err)) return "Hachi doesn't answer. Check that hachi serve is running.";
  if (err instanceof ApiError) return err.status === 401 ? REFUSED : err.message;
  return "This browser doesn't let the page keep the token. Allow it to store site data, then try again.";
}

interface SignInFormProps {
  onSignedIn: () => void;
}

export function SignInForm({ onSignedIn }: SignInFormProps) {
  const [pasted, setPasted] = useState('');
  const [error, setError] = useState<string>();
  const [isChecking, setIsChecking] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const token = readToken(pasted);
    if (!token) return setError('Paste the token first.');
    if (!TOKEN.test(token)) return setError(REFUSED);
    setIsChecking(true);
    try {
      await signIn(token);
      onSignedIn();
    } catch (err) {
      setError(explain(err));
    } finally {
      setIsChecking(false);
    }
  }

  return (
    <form className={styles.card} onSubmit={(event) => void submit(event)}>
      <HachiMark size={40} />
      <h1 className={styles.title}>This page isn't signed in</h1>
      <p className={styles.text}>
        Hachi is running, but it needs its access token before it shows or does anything here.
      </p>
      <p className={styles.text}>
        The token is in the file <code>gateway-token</code> on the computer that runs Hachi. Print
        it in a terminal there:
      </p>
      <code className={styles.command}>cat ~/.hachi/gateway-token</code>
      <Input
        label="Access token"
        type="password"
        mono
        value={pasted}
        onChange={(value) => {
          setPasted(value);
          setError(undefined);
        }}
        error={error}
        helperText="This tab keeps it until you close the tab. Another tab asks again."
      />
      <Button type="submit" loading={isChecking}>
        Sign in
      </Button>
      <p className={styles.note}>
        <code>hachi serve</code> also prints the full path, as "Token file". If you set{' '}
        <code>HACHI_GATEWAY_API_TOKEN</code> yourself, use that value. On Windows, the command is{' '}
        <code>type %USERPROFILE%\.hachi\gateway-token</code>. To skip this page next time, start
        Hachi with <code>hachi serve --open</code>.
      </p>
    </form>
  );
}
