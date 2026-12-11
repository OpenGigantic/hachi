// SessionPicker: the "recent sessions" dropdown in the
// conversation header.

import { useEffect, useRef } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { ConfirmButton } from '../../../components/ui/ConfirmButton';
import type { Session } from '../../../lib/data/types';
import styles from './SessionPicker.module.css';

interface SessionPickerProps {
  sessions: Session[];
  activeId: string | null;
  onSwitch: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onCleanupEmpty: () => void;
  onClose: () => void;
}

export function SessionPicker({
  sessions,
  activeId,
  onSwitch,
  onNew,
  onDelete,
  onCleanupEmpty,
  onClose,
}: SessionPickerProps) {
  const ref = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    function handler(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    }
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [onClose]);

  // Close on Escape
  useEffect(() => {
    function handler(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose();
    }
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [onClose]);

  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is for form controls and brings its own border and padding; this groups the session buttons
    <div ref={ref} role="group" aria-label="Recent sessions" className={styles.menu}>
      {/* New conversation row */}
      <button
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
              <ConfirmButton
                label="Delete"
                confirmLabel="Delete?"
                onConfirm={() => onDelete(s.id)}
                tone="danger"
                icon="trash"
                ariaLabel={`Delete ${s.title}`}
                style={{ flexShrink: 0 }}
              />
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
