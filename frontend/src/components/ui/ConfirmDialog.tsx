import { type ReactNode, useId, useState } from 'react';
import { Button } from './Button';
import styles from './ConfirmDialog.module.css';
import { Modal } from './Modal';

export interface ConfirmDialogProps {
  title: string;
  confirmLabel: string;
  /** The label of the confirm button while `onConfirm` runs. */
  busyLabel: string;
  /** Does the work. If it rejects, the dialog stays open and shows the error's message. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** Pass false until the dialog shows everything that the person decides about. */
  isReady?: boolean;
  /** What happens, and any options. The options are locked while `onConfirm` runs. */
  children: ReactNode;
}

/** Asks before something that can't be undone, and says so when it fails. */
export function ConfirmDialog({
  title,
  confirmLabel,
  busyLabel,
  onConfirm,
  onClose,
  isReady = true,
  children,
}: ConfirmDialogProps) {
  const titleId = useId();
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState('');

  async function confirm() {
    if (isBusy) return;
    setIsBusy(true);
    setError('');
    try {
      await onConfirm();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setIsBusy(false);
      return;
    }
    onClose();
  }

  function close() {
    if (!isBusy) onClose();
  }

  return (
    <Modal onClose={close} titleId={titleId}>
      <div className={styles.content}>
        <h2 id={titleId} className={styles.title}>
          {title}
        </h2>
        <fieldset disabled={isBusy} className={styles.body}>
          {children}
        </fieldset>
        <div role="alert">{error && <p className={styles.error}>{error}</p>}</div>
        <div className={styles.actions}>
          <Button variant="secondary" onClick={onClose} disabled={isBusy}>
            Cancel
          </Button>
          {/* Not disabled while busy, because a disabled button would lose the focus. */}
          <Button
            variant="danger"
            onClick={() => void confirm()}
            disabled={!isReady}
            aria-busy={isBusy}
          >
            {isBusy ? busyLabel : confirmLabel}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
