// TurnActivitySummary: live "Working..." / "Worked for XXs" header and
// collapsible tool-activity list rendered above a Hachi reply.

import { memo, useEffect, useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { ChatMessage } from '../../../lib/data/types';
import { ActionCardRow } from './ActionCardRow';
import styles from './TurnActivitySummary.module.css';

interface TurnActivitySummaryProps {
  msg: ChatMessage;
  isStreaming: boolean;
  operator: boolean;
}

/** Format an elapsed duration in milliseconds as "41s", "1m 12s", or "<1s". */
export function formatWorkedDuration(ms: number): string {
  const clamped = Math.max(0, ms);
  if (clamped < 1000) return '<1s';
  const totalSeconds = Math.round(clamped / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

export const TurnActivitySummary = memo(function TurnActivitySummary({
  msg,
  isStreaming,
  operator,
}: TurnActivitySummaryProps) {
  const [now, setNow] = useState(() => Date.now());
  const [expanded, setExpanded] = useState(true);

  const startedAt = msg.replyTurn?.startedAt;
  const endedAt = msg.replyTurn?.endedAt;
  const hasCards = msg.cards.length > 0;

  useEffect(() => {
    if (!isStreaming || startedAt === undefined) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [isStreaming, startedAt]);

  const elapsedMs =
    startedAt !== undefined
      ? Math.max(0, (isStreaming ? now : (endedAt ?? now)) - startedAt)
      : undefined;

  const activeCard = msg.cards.find((card) => card.status === 'working');
  const shouldRender =
    hasCards ||
    (isStreaming && startedAt !== undefined) ||
    (!isStreaming && elapsedMs !== undefined && elapsedMs >= 1000);

  if (!shouldRender) return null;

  const stepLabel =
    msg.cards.length === 1 ? '1 step' : msg.cards.length > 1 ? `${msg.cards.length} steps` : '';

  const headline = isStreaming
    ? elapsedMs !== undefined
      ? `Working · ${formatWorkedDuration(elapsedMs)}`
      : 'Working'
    : elapsedMs !== undefined
      ? `Worked for ${formatWorkedDuration(elapsedMs)}`
      : stepLabel || 'Activity';

  const metaSuffix = !isStreaming && elapsedMs !== undefined && stepLabel ? ` · ${stepLabel}` : '';

  return (
    <section className={styles.summary} aria-label="Turn activity">
      {hasCards ? (
        <button
          type="button"
          className={styles.toggle}
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          {isStreaming && <span className={styles.liveDot} aria-hidden="true" />}
          <span>
            {headline}
            {metaSuffix}
          </span>
          {isStreaming && activeCard && (
            <span className={styles.activeTool}>· {activeCard.title}</span>
          )}
          <span className={styles.chevron} style={{ transform: `rotate(${expanded ? 90 : 0}deg)` }}>
            <Icon name="chevron-right" size={13} />
          </span>
        </button>
      ) : (
        <span className={styles.staticLabel}>
          {isStreaming && <span className={styles.liveDot} aria-hidden="true" />}
          {headline}
        </span>
      )}

      {hasCards && expanded && (
        <div className={styles.cards}>
          {msg.cards.map((card) => (
            <ActionCardRow key={card.key} card={card} msgId={msg.id} operator={operator} />
          ))}
        </div>
      )}
    </section>
  );
});
