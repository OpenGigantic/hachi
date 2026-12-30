import { type FocusEvent, type KeyboardEvent, useState } from 'react';
import styles from './ChoiceList.module.css';

export interface ChoiceListProps<Value extends string> {
  /** Names the choice for screen readers. */
  label: string;
  options: readonly { value: Value; name: string; description: string }[];
  value: Value;
  onChange: (value: Value) => void;
}

/** Where a key moves to from a position in a list, or null for a key that doesn't move. */
function nextIndex(key: string, index: number, count: number): number | null {
  switch (key) {
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    case 'ArrowDown':
    case 'ArrowRight':
      return (index + 1) % count;
    case 'ArrowUp':
    case 'ArrowLeft':
      return (index - 1 + count) % count;
    default:
      return null;
  }
}

/**
 * One choice out of a few that need a sentence each.
 *
 * The arrow keys only move, and Enter, Space, or a click chooses, because a choice takes
 * effect at once.
 */
export function ChoiceList<Value extends string>({
  label,
  options,
  value,
  onChange,
}: ChoiceListProps<Value>) {
  const [highlighted, setHighlighted] = useState<Value | null>(null);
  const reachable = highlighted ?? value;

  function choose(next: Value) {
    setHighlighted(null);
    onChange(next);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const index = options.findIndex((option) => option.value === reachable);
    const next = nextIndex(event.key, index, options.length);
    if (next !== null) {
      event.preventDefault();
      setHighlighted(options[next].value);
      event.currentTarget.querySelectorAll<HTMLButtonElement>('[role=radio]')[next]?.focus();
    } else if ((event.key === 'Enter' || event.key === ' ') && highlighted !== null) {
      event.preventDefault();
      choose(highlighted);
    }
  }

  function handleBlur(event: FocusEvent<HTMLDivElement>) {
    if (!event.currentTarget.contains(event.relatedTarget)) setHighlighted(null);
  }

  return (
    <div>
      <div
        role="radiogroup"
        aria-label={label}
        className={styles.list}
        onKeyDown={handleKeyDown}
        onBlur={handleBlur}
      >
        {options.map((option) => (
          // biome-ignore lint/a11y/useSemanticElements: the arrow keys choose at once on a native radio
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={option.value === value}
            tabIndex={option.value === reachable ? 0 : -1}
            data-highlighted={option.value === highlighted || undefined}
            className={styles.option}
            onClick={() => choose(option.value)}
          >
            <span className={styles.mark} aria-hidden="true" />
            <span className={styles.text}>
              <span className={styles.name}>{option.name}</span>
              <span className={styles.description}>{option.description}</span>
            </span>
          </button>
        ))}
      </div>
      {highlighted !== null && highlighted !== value && (
        <p role="status" className={styles.hint}>
          Press Enter to choose the highlighted option.
        </p>
      )}
    </div>
  );
}
