// RecentConversations: the phone menu's list of conversations. A phone has no room for
// the conversation header's picker, so switching conversations happens here.

import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { useConversationDeletion } from '../../features/conversation/useConversationDeletion';
import type { Session } from '../../lib/data/types';
import { Icon } from '../icons/Icon';
import { useStore } from '../../lib/store/store';
import { listedSessions } from '../../lib/ui/sessions';
import styles from './RecentConversations.module.css';

/** How many conversations show before "Show all". */
const SHOWN = 5;

export interface RecentConversationsProps {
  /** Called when a conversation, or the question whether to delete one, opens over the menu. */
  onOpen: () => void;
}

export function RecentConversations({ onOpen }: RecentConversationsProps) {
  const sessions = useStore((s) => s.sessions);
  const switchSession = useStore((s) => s.switchSession);
  const navigate = useNavigate();
  const location = useLocation();
  const [isShowingAll, setIsShowingAll] = useState(false);
  const listRef = useRef<HTMLUListElement>(null);
  const titleId = useId();

  // "Show all" goes away, so focus moves to the first conversation it revealed.
  useEffect(() => {
    if (isShowingAll)
      listRef.current?.querySelectorAll('li')[SHOWN]?.querySelector('button')?.focus();
  }, [isShowingAll]);

  const viewing = location.pathname === '/' ? location.search.session : undefined;
  const { askToDelete, dialog } = useConversationDeletion(viewing);

  const listed = listedSessions(sessions);
  const currentId = viewing ?? listed.find((s) => s.active)?.id;
  const shown = isShowingAll ? listed : listed.slice(0, SHOWN);

  function open(id: string) {
    switchSession(id);
    void navigate({ to: '/' });
    onOpen();
  }

  function remove(session: Session) {
    onOpen(); // The menu gives the focus to its button, and the dialog gives it back there.
    askToDelete(session);
  }

  return (
    <>
      {listed.length > 0 && (
        <section aria-labelledby={titleId} className={styles.section}>
          <h2 id={titleId} className={styles.title}>
            Recent conversations
          </h2>
          <ul ref={listRef} className={styles.list}>
            {shown.map((s) => (
              <li key={s.id} className={styles.row}>
                <button
                  type="button"
                  className={styles.item}
                  aria-current={s.id === currentId ? 'true' : undefined}
                  onClick={() => open(s.id)}
                >
                  <Icon name="message-square" size={18} />
                  <span className={styles.label}>{s.title}</span>
                </button>
                <button
                  type="button"
                  className={styles.deleteButton}
                  aria-label={`Delete ${s.title}`}
                  onClick={() => remove(s)}
                >
                  <Icon name="trash" size={16} />
                </button>
              </li>
            ))}
            {!isShowingAll && listed.length > SHOWN && (
              <li className={styles.row}>
                <button type="button" className={styles.item} onClick={() => setIsShowingAll(true)}>
                  <Icon name="chevron-down" size={18} />
                  <span className={styles.label}>Show all</span>
                </button>
              </li>
            )}
          </ul>
        </section>
      )}
      {/* Outside of the menu, which would hide it and cut it off. */}
      {dialog && createPortal(dialog, document.body)}
    </>
  );
}
