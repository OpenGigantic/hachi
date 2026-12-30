import { useState } from 'react';
import { ConfirmDialog } from '../../../components/ui/ConfirmDialog';
import { Switch } from '../../../components/ui/Switch';
import { addFact } from '../../../lib/data/domains/memory';
import type { Fact } from '../../../lib/data/types';
import { type Loaded, useLoaded } from '../../../lib/hooks/useLoaded';
import { useStore } from '../../../lib/store/store';
import { type FactSource, forgetFact, loadFactSources } from '../data';
import styles from './ForgetFactDialog.module.css';

interface ForgetFactDialogProps {
  fact: Fact;
  groupId: string;
  onForgotten: () => void;
  onClose: () => void;
}

/** Says what happens to a fact and its messages, and forgets it if the person confirms. */
export function ForgetFactDialog({ fact, groupId, onForgotten, onClose }: ForgetFactDialogProps) {
  const sources = useLoaded(() => loadFactSources(fact.id));
  const [erases, setErases] = useState(false);
  const messages = sources.status === 'ready' ? sources.value : [];

  return (
    <ConfirmDialog
      title="Delete this fact?"
      confirmLabel="Delete"
      busyLabel="Deleting…"
      isReady={sources.status !== 'loading'}
      onConfirm={async () => {
        await forgetFact(fact.id, erases);
        reportForgotten(fact, groupId, erases);
        onForgotten();
      }}
      onClose={onClose}
    >
      <p className={styles.fact}>{fact.text}</p>
      <p aria-live="polite">{describeOutcome(sources, erases)}</p>
      {messages.length > 0 && messages.every((message) => message.text !== null) && (
        <Switch
          checked={erases}
          onChange={setErases}
          label={
            messages.length === 1
              ? "Also erase the text of that message and the answer to it. This can't be undone."
              : "Also erase the text of those messages and the answers to them. This can't be undone."
          }
        />
      )}
      {messages.some((message) => message.text === null) && (
        <p className={styles.note}>
          You can't erase the text here, because another app or person started a conversation that
          this came from.
        </p>
      )}
    </ConfirmDialog>
  );
}

function describeOutcome(sources: Loaded<FactSource[]>, erases: boolean): string {
  if (sources.status === 'loading') return 'Checking which messages this came from…';
  if (sources.status === 'failed') {
    return (
      'Hachi forgets this fact and stops using the messages it came from. They stay readable in ' +
      "their conversation. They didn't load, so you can't choose to erase them now."
    );
  }
  const count = sources.value.length;
  if (count === 0) {
    return (
      "Hachi forgets this fact. It doesn't know which message the fact came from, so if you " +
      'said it in a conversation, Hachi can still find it there.'
    );
  }
  const messages = count === 1 ? 'the message' : `the ${count} messages`;
  const forgets = `Hachi forgets this fact and stops using ${messages} it came from.`;
  if (erases) return forgets;
  return count === 1
    ? `${forgets} That message stays readable in its conversation.`
    : `${forgets} Those messages stay readable in their conversations.`;
}

/** Say what was forgotten. Undo saves the shown text again, so it can't bring back what that lacks. */
function reportForgotten(fact: Fact, groupId: string, erased: boolean): void {
  const { showToast } = useStore.getState();
  if (erased) {
    showToast('Fact forgotten, and its messages erased', 'success');
    return;
  }
  if (fact.redacted) {
    showToast('Fact forgotten', 'success');
    return;
  }
  showToast('Fact forgotten', 'success', {
    label: 'Undo',
    onAction: () => {
      addFact(groupId, fact.text).catch(() =>
        showToast("The fact wasn't saved again. Add it on the Memory screen", 'blocked'),
      );
    },
  });
}
