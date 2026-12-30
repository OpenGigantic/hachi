import type { ErrorComponentProps } from '@tanstack/react-router';
import { useEffect } from 'react';
import { checkGateway, refetchScripts } from '../../lib/data/client';
import { Button } from '../ui/Button';
import { Disclosure } from '../ui/Disclosure';
import styles from './PageError.module.css';

const CHECK_MS = 1_000;
/** A page that fails again right after it was loaded again needs a person. */
const LOOP_MS = 15_000;
const RELOADED_AT_KEY = 'hachi.pageReloadedAt';

/** What Vite, Chrome, Safari, and Firefox say when a part of the app can't be fetched. */
const LOAD_ERROR =
  /unable to preload|failed to fetch dynamically|importing a module script|error loading dynamically/i;

/**
 * Takes the place of a page that failed.
 *
 * Each page is fetched when you first open it, which fails while Hachi starts again. This then
 * loads the page once Hachi answers.
 */
export function PageError({ error }: ErrorComponentProps) {
  const isWaiting = LOAD_ERROR.test(error.message) && !wasJustReloaded();

  useEffect(() => {
    if (!isWaiting) return;
    let isOver = false;
    const timer = setInterval(async () => {
      if ((await checkGateway()) && !isOver) await reload();
    }, CHECK_MS);
    return () => {
      isOver = true;
      clearInterval(timer);
    };
  }, [isWaiting]);

  return (
    <div className={styles.page} role="alert">
      <h1 className={styles.title}>This page didn't load</h1>
      <p className={styles.text}>
        {isWaiting
          ? 'Hachi is away for a moment. The page loads by itself once Hachi is back.'
          : 'Load it again. If that does not help, look at the log of Hachi.'}
      </p>
      <Button onClick={() => void reload()}>Load again</Button>
      <Disclosure label="Details">{error.message}</Disclosure>
    </div>
  );
}

async function reload(): Promise<void> {
  sessionStorage.setItem(RELOADED_AT_KEY, String(Date.now()));
  await refetchScripts();
  window.location.reload();
}

function wasJustReloaded(): boolean {
  return Date.now() - Number(sessionStorage.getItem(RELOADED_AT_KEY)) < LOOP_MS;
}
