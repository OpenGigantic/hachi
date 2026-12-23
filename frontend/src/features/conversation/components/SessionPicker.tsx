// SessionPicker: the "recent sessions" dropdown in the
// conversation header.

import { type RefObject, useEffect, useRef } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { Session } from '../../../lib/data/types';
import styles from './SessionPicker.module.css';

interface SessionPickerProps {
  triggerRef: RefObject<HTMLButtonElement>;
  sessions: Session[];
  activeId: string | null;
  onSwitch: (id: string) => void;
  onNew: () => void;
  /** Asks for confirmation, so it doesn't delete right away. */
  onDelete: (session: Session) => void;
  onCleanupEmpty: () => void;
  onClose: () => void;
}

export function SessionPicker({
  triggerRef,
  sessions,
  activeId,
  onSwitch,
  onNew,
  onDelete,
  onCleanupEmpty,
  onClose,
}: SessionPickerProps) {
  const ref = useRef<HTMLDivElement>(null);
  const newButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    newButton.current?.focus();
  }, []);

  // Close on outside click
  useEffect(() => {
    function handler(e: MouseEvent) {
      if (!(e.target instanceof Node) || triggerRef.current?.contains(e.target)) return;
      if (!ref.current?.contains(e.target)) onClose();
    }
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [onClose, triggerRef]);

  // Close on Escape
  useEffect(() => {
    function handler(e: KeyboardEvent) {
      if (e.key !== 'Escape' || e.isComposing) return;
      onClose();
      triggerRef.current?.focus();
    }
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [onClose, triggerRef]);

  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is for form controls and brings its own border and padding; this groups the session buttons
    <div
      id="recent-sessions"
      ref={ref}
      role="group"
      aria-label="Recent sessions"
      className={styles.menu}
    >
      {/* New conversation row */}
      <button
        ref={newButton}
        type="button"
        className={['hachi-ghost-icon-btn-bg', styles.newButton].filter(Boolean).join(' ')}
        onClick={() => {
          onNew();
          onClose();
        }}
      >
        <Icon name="plus" size={14} />
        New conversation
      </button>

      {/* Session list: filter out empty unnamed sessions (0 turns, no title) */}
      {sessions.filter(
        (s) => s.active || !(s.turns === 0 && (s.title === 'Unnamed session' || !s.title)),
      ).length === 0 && <div className={styles.empty}>No recent sessions</div>}
      {sessions
        .filter((s) => s.active || !(s.turns === 0 && (s.title === 'Unnamed session' || !s.title)))
        .map((s) => {
          const isActive = s.id === activeId;
          return (
            <div
              key={s.id}
              className={[
                styles.sessionRow,
                isActive ? styles.sessionRowActive : styles.sessionRowIdle,
              ]
                .filter(Boolean)
                .join(' ')}
            >
              <button
                type="button"
                aria-current={isActive ? 'true' : undefined}
                onClick={() => {
                  onSwitch(s.id);
                  onClose();
                }}
                className={styles.sessionButton}
              >
                <span
                  className={[
                    styles.sessionIcon,
                    isActive ? styles.sessionIconActive : styles.sessionIconIdle,
                  ]
                    .filter(Boolean)
                    .join(' ')}
                >
                  <Icon name={isActive ? 'circle-check' : 'message-square'} size={14} />
                </span>
                <div className={styles.sessionText}>
                  <div
                    className={[
                      styles.sessionTitle,
                      isActive ? styles.sessionTitleActive : styles.sessionTitleIdle,
                    ]
                      .filter(Boolean)
                      .join(' ')}
                  >
                    {s.title}
                  </div>
                  <div className={styles.sessionMeta}>
                    {s.date}
                    {s.turns ? ` · ${s.turns} turn${s.turns !== 1 ? 's' : ''}` : ''}
                  </div>
                </div>
              </button>
              <button
                type="button"
                className={styles.deleteButton}
                aria-label={`Delete ${s.title}`}
                onClick={() => {
                  onClose();
                  triggerRef.current?.focus();
                  onDelete(s);
                }}
              >
                <Icon name="trash" size={15} />
              </button>
            </div>
          );
        })}

      {/* FIX 3: Clean up empty sessions affordance */}
      <button
        type="button"
        className={['hachi-ghost-icon-btn-bg', styles.cleanupButton].filter(Boolean).join(' ')}
        onClick={() => {
          onCleanupEmpty();
          onClose();
        }}
      >
        <Icon name="trash" size={12} />
        Clean up empty sessions
      </button>
    </div>
  );
}
