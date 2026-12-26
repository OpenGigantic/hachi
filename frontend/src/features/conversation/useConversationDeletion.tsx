import { useNavigate } from '@tanstack/react-router';
import { type ReactNode, useState } from 'react';
import type { Session } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import { DeleteConversationDialog } from './components/DeleteConversationDialog';

interface ConversationDeletion {
  /** Opens the dialog, which deletes the conversation if the person confirms. */
  askToDelete: (session: Session) => void;
  /** The dialog, while it is open. It fills the screen, so render it outside of the menu. */
  dialog: ReactNode;
}

/**
 * Lets a list of conversations delete one.
 *
 * `viewedId` is the past conversation that is on screen. Home opens when it is deleted.
 */
export function useConversationDeletion(viewedId: string | undefined): ConversationDeletion {
  const dataMode = useStore((s) => s.dataMode);
  const showToast = useStore((s) => s.showToast);
  const navigate = useNavigate();
  const [session, setSession] = useState<Session | null>(null);

  function askToDelete(asked: Session) {
    if (dataMode !== 'live') {
      showToast('Session deletion is available in live mode only', 'blocked');
      return;
    }
    setSession(asked);
  }

  const dialog = session && (
    <DeleteConversationDialog
      session={session}
      onDeleted={() => {
        if (session.id === viewedId) void navigate({ to: '/', replace: true });
      }}
      onClose={() => setSession(null)}
    />
  );
  return { askToDelete, dialog };
}
