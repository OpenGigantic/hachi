// InteractionCard: one agent turn on the review screen, with its rating controls.

import { useState } from 'react';
import { Icon } from '../../../components/icons/Icon';
import { Markdown } from '../../../components/ui/Markdown';
import type { AgentInteraction } from '../../../lib/data/types';
import { rateInteraction } from '../data';
import { describeRecalled } from '../recalled';
import { extractInjectedAttachments } from '../../../lib/data/domains/chat';
import { fmtUSD, fmtTokens, EMPTY_VALUE } from '../../../lib/ui/format';
import styles from './InteractionCard.module.css';

// ---- sub-component: a single interaction card ----

export function InteractionCard({ ix }: { ix: AgentInteraction }) {
  const [notesOpen, setNotesOpen] = useState(false);
  const [notesValue, setNotesValue] = useState(ix.notes ?? '');

  async function handleRate(r: 'up' | 'down') {
    await rateInteraction(ix.id, r, notesValue.trim() || undefined);
  }

  return (
    <div className={styles.card}>
      {/* meta row */}
      <div className={styles.meta}>
        <span className={styles.timestamp}>{ix.tsHuman}</span>
        {ix.modelUsed && (
          <>
            <span className={styles.modelSeparator}>·</span>
            <span>{ix.modelUsed}</span>
          </>
        )}
        {ix.tokenCost != null && (
          <>
            <span className={styles.costSeparator}>·</span>
            <span className={styles.cost}>
              {ix.tokenCost != null ? fmtUSD(ix.tokenCost) : EMPTY_VALUE}
            </span>
          </>
        )}
        {ix.tokens != null && (
          <>
            <span className={styles.tokensSeparator}>·</span>
            <span className={styles.tokens}>
              {ix.tokens != null ? fmtTokens(ix.tokens) : EMPTY_VALUE} tok
            </span>
          </>
        )}
        <div className={styles.spacer} />
        {/* current rating badge */}
        {ix.rating === 'up' && (
          <span className={styles.badgeUp}>
            <Icon name="arrow-up" size={13} />
            thumbs up
          </span>
        )}
        {ix.rating === 'down' && (
          <span className={styles.badgeDown}>
            <Icon name="arrow-up" size={13} style={{ transform: 'rotate(180deg)' }} />
            thumbs down
          </span>
        )}
      </div>

      {/* user input */}
      {ix.userInput && (
        <div>
          <div className={styles.promptLabel}>You</div>
          <div className={styles.prompt}>{extractInjectedAttachments(ix.userInput).text}</div>
        </div>
      )}

      {/* agent output */}
      {ix.agentOutput && (
        <div>
          <div className={styles.responseLabel}>Hachi</div>
          <div className={['hachi-scroll', styles.response].filter(Boolean).join(' ')}>
            <Markdown text={ix.agentOutput} />
          </div>
        </div>
      )}

      {/* tool calls + memory hits (string lists) */}
      {(ix.toolCalls.length > 0 || ix.memoryHits.length > 0) && (
        <div className={styles.chips}>
          {ix.toolCalls.map((tc, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: entries can repeat (the same tool twice) and the list never reorders
            <span key={i} className={styles.toolChip}>
              <Icon name="terminal" size={11} />
              {tc}
            </span>
          ))}
          {describeRecalled(ix.memoryHits).map((mh, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: entries can repeat (the same tool twice) and the list never reorders
            <span key={i} className={styles.memoryChip}>
              <Icon name="memory" size={11} />
              {mh}
            </span>
          ))}
        </div>
      )}

      {/* rating row */}
      <div className={styles.ratingRow}>
        <button
          type="button"
          className={[
            'hachi-rating-btn',
            styles.goodButton,
            ix.rating === 'up' ? styles.goodButtonPressed : styles.goodButtonIdle,
          ]
            .filter(Boolean)
            .join(' ')}
          aria-label="Thumbs up"
          aria-pressed={ix.rating === 'up'}
          onClick={() => void handleRate('up')}
          style={{ background: ix.rating === 'up' ? 'var(--hachi-trust-tint)' : undefined }}
        >
          <Icon name="arrow-up" size={13} />
          Good
        </button>

        <button
          type="button"
          className={[
            'hachi-rating-btn',
            styles.poorButton,
            ix.rating === 'down' ? styles.poorButtonPressed : styles.poorButtonIdle,
          ]
            .filter(Boolean)
            .join(' ')}
          aria-label="Thumbs down"
          aria-pressed={ix.rating === 'down'}
          onClick={() => void handleRate('down')}
          style={{
            background:
              ix.rating === 'down'
                ? 'color-mix(in srgb, var(--hachi-danger, #c0392b) 10%, transparent)'
                : undefined,
          }}
        >
          <Icon name="arrow-up" size={13} style={{ transform: 'rotate(180deg)' }} />
          Poor
        </button>

        {/* notes toggle */}
        <button
          type="button"
          onClick={() => setNotesOpen((v) => !v)}
          className={[
            styles.notesToggle,
            notesOpen ? styles.notesToggleOpen : styles.notesToggleClosed,
          ]
            .filter(Boolean)
            .join(' ')}
          aria-expanded={notesOpen}
        >
          <Icon name="pencil" size={12} />
          {ix.notes ? 'Edit note' : 'Add note'}
        </button>

        {ix.notes && !notesOpen && <span className={styles.notePreview}>{ix.notes}</span>}
      </div>

      {/* notes input */}
      {notesOpen && (
        <div className={styles.notesEditor}>
          <textarea
            value={notesValue}
            onChange={(e) => setNotesValue(e.target.value)}
            placeholder="Add a note about this turn…"
            aria-label="Add a note about this turn"
            rows={2}
            className={styles.notesInput}
          />
          <button
            type="button"
            onClick={() => {
              // Save with the current rating (or "up" if unrated) + note.
              void rateInteraction(ix.id, ix.rating ?? 'up', notesValue.trim() || undefined);
              setNotesOpen(false);
            }}
            className={styles.saveButton}
          >
            Save
          </button>
        </div>
      )}
    </div>
  );
}
