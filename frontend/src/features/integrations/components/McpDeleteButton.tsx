import { type KeyboardEvent, useEffect, useRef, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { useStore } from '../../../lib/store/store';
import { deleteMcpServer } from '../mcpData';
import styles from './McpServerList.module.css';

export type McpDeleteButtonProps = {
  serverName: string;
};

/** Removes a server on the second click; the first one asks to confirm. */
export function McpDeleteButton({ serverName }: McpDeleteButtonProps) {
  const [deleting, setDeleting] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const confirmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    },
    [],
  );

  async function handleDelete() {
    if (!confirmDelete) {
      setConfirmDelete(true);
      // Disarm after 4s so an armed delete doesn't linger if the user walks away
      // without blurring or pressing Escape.
      confirmTimerRef.current = setTimeout(() => setConfirmDelete(false), 4000);
      return;
    }
    if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    setDeleting(true);
    setConfirmDelete(false);
    try {
      await deleteMcpServer(serverName);
      useStore.getState().showToast(`Removed ${serverName}`, 'success');
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Failed to remove MCP server';
      useStore.getState().showToast(message, 'blocked');
      setDeleting(false);
    }
  }

  // Blur and Escape cancel the confirm state. Not mouseleave: a 1px cursor jitter would
  // disarm it, and keyboard and touch users never get that event.
  function handleKeyDown(e: KeyboardEvent<HTMLButtonElement>) {
    if (e.key === 'Escape' && confirmDelete) {
      e.stopPropagation();
      setConfirmDelete(false);
    }
  }

  return (
    <button
      type="button"
      className={styles.delete}
      data-confirm={String(confirmDelete)}
      onClick={handleDelete}
      onBlur={() => setConfirmDelete(false)}
      onKeyDown={handleKeyDown}
      disabled={deleting}
      aria-label={confirmDelete ? `Confirm remove ${serverName}` : `Remove ${serverName}`}
      title={confirmDelete ? 'Click again to confirm removal' : 'Remove server'}
    >
      <Icon name="minus" size={13} />
      {confirmDelete && <span>Remove?</span>}
    </button>
  );
}
