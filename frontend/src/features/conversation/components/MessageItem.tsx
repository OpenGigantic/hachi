// MessageItem: renders a single chat turn (you/hachi), including
// attachments, action cards, routine proposals, and the streaming cursor.
// Wrapped in React.memo so that updating the last streaming message text does
// NOT re-render every prior (stable) message in the list.

import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { HachiMark } from '../../../components/brand/HachiMark';
import { Icon } from '../../../components/icons/Icon';
import { Markdown } from '../../../components/ui/Markdown';
import type { ChatMessage } from '../../../lib/data/types';
import { copyText } from '../../../lib/ui/clipboard';
import { fmtRelative } from '../../../lib/ui/format';
import { attMeta } from '../attachments';
import type { TurnRating } from '../data';
import { ActionCardRow } from './ActionCardRow';
import { MessageEditor } from './MessageEditor';
import styles from './MessageItem.module.css';
import { RoutineCard } from './RoutineCard';
import { StreamingCursor } from './StreamingText';
import { TtsButton } from './TtsButton';

interface MessageItemProps {
  msg: ChatMessage;
  isLast: boolean;
  isStreaming: boolean;
  operator: boolean;
  onRetry?: (messageId: number) => void;
  /** Set when you can edit this message; called with the edited text. */
  onEdit?: (messageId: number, text: string) => void;
  /** Current saved rating for this reply's turn, when ratable. */
  rating?: TurnRating | null;
  /** True while a rating save is in flight for this reply. */
  ratingPending?: boolean;
  /** Called with this reply's turn id and rating when the user rates it. */
  onRate?: (turnId: string, rating: TurnRating) => void;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(() => {
    void copyText(text).then((ok) => {
      if (!ok) return;
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [text]);

  return (
    <button
      type="button"
      className={[
        'hachi-ghost-icon-btn-bg',
        styles.iconButton,
        copied ? styles.copyButtonCopied : styles.copyButtonIdle,
      ]
        .filter(Boolean)
        .join(' ')}
      onClick={handleCopy}
      title={copied ? 'Copied!' : 'Copy message'}
      aria-label={copied ? 'Copied!' : 'Copy message'}
    >
      <Icon name={copied ? 'check' : 'copy'} size={16} />
    </button>
  );
}

const ERROR_TEXTS = new Set([
  'Something went wrong. Please try again.',
  'Something went wrong — please try again.', // prose: ignore[em-dash]
]);

export const MessageItem = memo(function MessageItem({
  msg,
  isStreaming,
  operator,
  onRetry,
  onEdit,
  rating,
  ratingPending = false,
  onRate,
}: MessageItemProps) {
  const [editing, setEditing] = useState(false);
  // When Edit stops being offered (Hachi starts replying), the open editor closes for good.
  if (editing && !onEdit) setEditing(false);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef(false);
  // After a cancel, keyboard focus goes back to the Edit button that opened the editor.
  useEffect(() => {
    if (editing || !returnFocusRef.current) return;
    returnFocusRef.current = false;
    editButtonRef.current?.focus();
  }, [editing]);
  const isYou = msg.role === 'you';
  const isHachi = msg.role === 'hachi';
  const showCursor = isStreaming && isHachi;
  // Structural error flag takes precedence; fall back to text match for old persisted messages.
  // Also match the wording used before the style cleanup, for chat errors saved earlier.
  const isError = isHachi && !isStreaming && (msg.error === true || ERROR_TEXTS.has(msg.text));

  if (isYou) {
    const attachments = msg.attachments ?? [];
    const hasAttachments = attachments.length > 0;
    return (
      <div className={styles.userMessage}>
        {/* attachments: chips above the bubble, right-aligned */}
        {hasAttachments && (
          <div className={styles.attachments}>
            {attachments.map((a, i) => {
              const meta = attMeta(a.name, a.mediaType);
              return (
                // biome-ignore lint/suspicious/noArrayIndexKey: two attachments can share a name and the list never reorders
                <div key={i} className={styles.attachmentChip}>
                  <div className={styles.attachmentIcon} style={{ color: meta.tint }}>
                    <Icon name={meta.icon} size={15} />
                  </div>
                  <span className={styles.attachmentName}>{a.name}</span>
                </div>
              );
            })}
          </div>
        )}
        {/* text bubble, then its action row: shown on hover or keyboard focus,
            and always on touch screens. Edit swaps both for an inline editor. */}
        {msg.text &&
          (editing && onEdit ? (
            <MessageEditor
              initialText={msg.text}
              onCancel={() => {
                returnFocusRef.current = true;
                setEditing(false);
              }}
              onSend={(text) => {
                setEditing(false);
                onEdit(msg.id, text);
              }}
            />
          ) : (
            <>
              <div className={styles.userBubble}>
                <Markdown text={msg.text} />
              </div>
              <div className={styles.userActions}>
                <CopyButton text={msg.text} />
                {onEdit && (
                  <button
                    ref={editButtonRef}
                    type="button"
                    className={['hachi-ghost-icon-btn-bg', styles.editButton].join(' ')}
                    onClick={() => setEditing(true)}
                    title="Edit message"
                    aria-label="Edit message"
                  >
                    <Icon name="pencil" size={16} />
                  </button>
                )}
              </div>
            </>
          ))}
      </div>
    );
  }

  if (isHachi) {
    const hasRoutine = !!msg.routine?.title;
    // A turn can fail after Hachi has written something, which is still an answer.
    const reason = isError ? (msg.replyTurn?.notice ?? '') : '';
    const answer = reason ? msg.text.slice(0, -reason.length).trimEnd() : msg.text;
    const rateTurnId = msg.replyTurn?.id ?? null;
    const canRate = Boolean(onRate && rateTurnId);

    return (
      <div className={styles.hachiMessage}>
        {/* Hachi avatar */}
        <div className={styles.avatar}>
          <HachiMark size={22} />
        </div>

        {/* message body */}
        <div className={styles.body}>
          {/* text + blinking cursor */}
          <div
            className={[styles.text, isError && !reason ? styles.textError : styles.textNormal]
              .filter(Boolean)
              .join(' ')}
          >
            {(answer || !reason) && <Markdown text={answer} isStreaming={showCursor} />}
            {reason && <p className={styles.reason}>{reason}</p>}
            {showCursor && <StreamingCursor />}
          </div>

          {/* action row: [Copy] [Listen] [Good] [Bad] · timestamp */}
          {!showCursor && msg.text && !isError && (
            <div className={styles.actions}>
              <CopyButton text={msg.text} />
              <TtsButton text={msg.text} className={styles.iconButton} />
              {canRate && rateTurnId && onRate && (
                <>
                  <button
                    type="button"
                    className={[
                      'hachi-ghost-icon-btn-bg',
                      styles.iconButton,
                      rating === 'up' ? styles.ratingUpActive : styles.copyButtonIdle,
                    ]
                      .filter(Boolean)
                      .join(' ')}
                    disabled={ratingPending}
                    aria-label="Good response"
                    title="Good response"
                    aria-pressed={rating === 'up'}
                    onClick={() => {
                      if (rating !== 'up') onRate(rateTurnId, 'up');
                    }}
                  >
                    <Icon name="thumbs-up" size={16} />
                  </button>
                  <button
                    type="button"
                    className={[
                      'hachi-ghost-icon-btn-bg',
                      styles.iconButton,
                      rating === 'down' ? styles.ratingDownActive : styles.copyButtonIdle,
                    ]
                      .filter(Boolean)
                      .join(' ')}
                    disabled={ratingPending}
                    aria-label="Bad response"
                    title="Bad response"
                    aria-pressed={rating === 'down'}
                    onClick={() => {
                      if (rating !== 'down') onRate(rateTurnId, 'down');
                    }}
                  >
                    <Icon name="thumbs-down" size={16} />
                  </button>
                </>
              )}
              {msg.ts && (
                <time
                  dateTime={new Date(msg.ts).toISOString()}
                  title={new Date(msg.ts).toLocaleString()}
                  className={styles.timestamp}
                >
                  {fmtRelative(msg.ts)}
                </time>
              )}
            </div>
          )}

          {/* retry button on error */}
          {isError && onRetry && (
            <button type="button" className={styles.retryButton} onClick={() => onRetry(msg.id)}>
              <Icon name="repeat" size={13} />
              Retry
            </button>
          )}

          {/* action cards */}
          {msg.cards.map((card) => (
            <ActionCardRow key={card.key} card={card} msgId={msg.id} operator={operator} />
          ))}

          {/* routine proposal card */}
          {hasRoutine && msg.routine && <RoutineCard routine={msg.routine} msgId={msg.id} />}
        </div>
      </div>
    );
  }

  return null;
});
