import { Icon } from '../../../components/icons/Icon';
import styles from './WorkTaskActions.module.css';

interface WorkTaskActionsProps {
  itemId: number;
  kind: 'task' | 'routine' | 'finished' | 'failed';
  meta?: string;
  isDurableRun: boolean;
  /** Why a failed task can't be tried again, if it can't. */
  noRetry?: string;
  onRetry: (id: number) => void;
  onWakeRun: (id: number) => void;
  onCancelRun: (id: number) => void;
  onWatchLive: (id: number) => void;
}

export function WorkTaskActions({
  itemId,
  kind,
  meta,
  isDurableRun,
  noRetry,
  onRetry,
  onWakeRun,
  onCancelRun,
  onWatchLive,
}: WorkTaskActionsProps) {
  if (kind === 'failed') {
    if (isDurableRun) {
      return (
        <p className={styles.terminalNote}>
          This durable run has ended and cannot be woken or cancelled.
        </p>
      );
    }
    if (noRetry) return <p className={styles.terminalNote}>{noRetry}</p>;
    return (
      <button
        type="button"
        className={['hachi-retry-btn', styles.primaryAction].join(' ')}
        onClick={() => onRetry(itemId)}
      >
        <Icon name="refresh" size={15} />
        Retry
      </button>
    );
  }

  if (kind !== 'task') return null;

  const isWaitingDurable = isDurableRun && meta === 'durable/waiting';

  return (
    <>
      {isWaitingDurable ? (
        <button
          type="button"
          className={['hachi-retry-btn', styles.primaryAction].join(' ')}
          onClick={() => onWakeRun(itemId)}
        >
          <Icon name="play" size={15} />
          Wake run
        </button>
      ) : (
        <button
          type="button"
          className={['hachi-retry-btn', styles.primaryAction].join(' ')}
          onClick={() => onWatchLive(itemId)}
        >
          <Icon name="eye" size={15} />
          Watch live
        </button>
      )}
      {isDurableRun && (
        <button
          type="button"
          className={['hachi-danger-outline-btn', styles.dangerOutlineAction].join(' ')}
          onClick={() => onCancelRun(itemId)}
        >
          <Icon name="stop" size={14} />
          Cancel run
        </button>
      )}
    </>
  );
}
