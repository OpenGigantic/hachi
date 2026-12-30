import { Link } from '@tanstack/react-router';
import { Disclosure } from '../../../components/ui/Disclosure';
import { extractInjectedAttachments } from '../../../lib/data/domains/chat';
import type { Fact } from '../../../lib/data/types';
import { useLoaded } from '../../../lib/hooks/useLoaded';
import { fmtLongDate } from '../../../lib/ui/format';
import { type FactSource, loadFactSources } from '../data';
import styles from './FactOrigin.module.css';

/** Shows which messages taught Hachi a fact, once the person asks for it. */
export function FactOrigin({ fact }: { fact: Fact }) {
  return (
    <Disclosure label="Why Hachi knows this" subject={fact.text}>
      <SourceMessages factId={fact.id} />
    </Disclosure>
  );
}

function SourceMessages({ factId }: { factId: string }) {
  const sources = useLoaded(() => loadFactSources(factId));
  if (sources.status === 'loading') {
    return <p className={styles.note}>Looking for the message…</p>;
  }
  if (sources.status === 'failed') {
    return <p className={styles.error}>This didn't load. Close it and open it again to retry.</p>;
  }
  if (sources.value.length === 0) {
    return (
      <p className={styles.note}>
        Hachi doesn't know which message this came from. That's normal for a fact that you added
        yourself, or that an older version of Hachi saved.
      </p>
    );
  }
  return (
    <ul>
      {sources.value.map((source) => (
        <li key={`${source.session_id} ${source.said_at}`}>
          <SourceMessage source={source} />
        </li>
      ))}
    </ul>
  );
}

function SourceMessage({ source }: { source: FactSource }) {
  const date = fmtLongDate(Date.parse(source.said_at));
  if (source.text === null) {
    return (
      <p className={styles.note}>
        This was said on {date}, in a conversation that another app or person started. You can't
        read it here.
      </p>
    );
  }
  return (
    <>
      <p className={styles.note}>You said this on {date}</p>
      <blockquote className={styles.message}>
        {extractInjectedAttachments(source.text).text}
      </blockquote>
      <Link to="/conversation" search={{ session: source.session_id }} className={styles.link}>
        Open the conversation
      </Link>
    </>
  );
}
