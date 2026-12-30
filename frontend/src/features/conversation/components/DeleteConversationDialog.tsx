import { useState } from 'react';
import { ConfirmDialog } from '../../../components/ui/ConfirmDialog';
import { Disclosure } from '../../../components/ui/Disclosure';
import { Switch } from '../../../components/ui/Switch';
import type { Session } from '../../../lib/data/types';
import { useLoaded } from '../../../lib/hooks/useLoaded';
import { useStore } from '../../../lib/store/store';
import { deleteConversation, loadTaughtFacts } from '../data';
import styles from './DeleteConversationDialog.module.css';

interface DeleteConversationDialogProps {
  session: Session;
  onDeleted: () => void;
  onClose: () => void;
}

/** Says what a conversation taught Hachi, and deletes it if the person confirms. */
export function DeleteConversationDialog({
  session,
  onDeleted,
  onClose,
}: DeleteConversationDialogProps) {
  const taught = useLoaded(() => loadTaughtFacts(session.id));
  const [forgetsFacts, setForgetsFacts] = useState(false);
  const facts = taught.status === 'ready' ? taught.value : [];
  const isOne = facts.length === 1;

  return (
    <ConfirmDialog
      title="Delete this conversation?"
      confirmLabel="Delete"
      busyLabel="Deleting…"
      isReady={taught.status !== 'loading'}
      onConfirm={async () => {
        await deleteConversation(session.id, forgetsFacts);
        useStore
          .getState()
          .showToast(
            forgetsFacts ? 'Conversation deleted, and its facts forgotten' : 'Conversation deleted',
            'success',
          );
        onDeleted();
      }}
      onClose={onClose}
    >
      <p className={styles.name}>{session.title}</p>
      <p>
        Hachi deletes its messages and what it made from them, such as its summary. This can't be
        undone.
      </p>
      <div aria-live="polite" className={styles.learned}>
        {taught.status === 'loading' && (
          <p className={styles.note}>Checking what Hachi learned from it…</p>
        )}
        {taught.status === 'failed' && (
          <p className={styles.note}>
            Hachi couldn't check what it learned from this conversation. It keeps any facts.
          </p>
        )}
        {facts.length > 0 && (
          <p>
            Hachi learned {isOne ? '1 fact' : `${facts.length} facts`} only from this conversation,
            and keeps {isOne ? 'it' : 'them'} unless you choose otherwise.
          </p>
        )}
      </div>
      {facts.length > 0 && (
        <>
          <Disclosure label={isOne ? 'Show the fact' : 'Show the facts'}>
            <ul>
              {facts.map((fact) => (
                <li key={fact.id} className={styles.fact}>
                  {fact.text}
                </li>
              ))}
            </ul>
          </Disclosure>
          <Switch
            checked={forgetsFacts}
            onChange={setForgetsFacts}
            label={isOne ? 'Also forget this fact' : `Also forget these ${facts.length} facts`}
          />
        </>
      )}
    </ConfirmDialog>
  );
}
