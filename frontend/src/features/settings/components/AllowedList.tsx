import { useState } from 'react';
import { Button } from '../../../components/ui/Button';
import { Row } from '../../../components/ui/Row';
import { RowGroup } from '../../../components/ui/RowGroup';
import styles from './AllowedList.module.css';

const ALLOWED = 'Hachi may use these without asking. A change also counts in open chats.';

export interface AllowedListProps {
  title: string;
  items: readonly string[];
  /** What the list can't show, such as that everything is allowed. Then nothing can be added. */
  note: string | null;
  addLabel: string;
  placeholder: string;
  /** Gets the text as typed, because spaces can be part of a folder's name. */
  onAdd: (value: string) => void;
  onRemove: (value: string) => void;
}

function focusElement(element: HTMLElement | null) {
  element?.focus();
}

/** Things that Hachi may use without asking: remove one, or add another. */
export function AllowedList({
  title,
  items,
  note,
  addLabel,
  placeholder,
  onAdd,
  onRemove,
}: AllowedListProps) {
  const [isAdding, setIsAdding] = useState(false);
  const [wasAdding, setWasAdding] = useState(false);
  const [draft, setDraft] = useState('');

  function close() {
    setIsAdding(false);
    setWasAdding(true);
    setDraft('');
  }

  function add() {
    if (!draft.trim()) return;
    onAdd(draft);
    close();
  }

  return (
    <RowGroup title={title} note={note ?? ALLOWED}>
      {items.map((item) => (
        <Row key={item} label={item} isCode>
          <Button
            variant="secondary"
            size="sm"
            aria-label={`Remove ${item}`}
            onClick={() => onRemove(item)}
          >
            Remove
          </Button>
        </Row>
      ))}
      {note === null && (
        <div className={styles.add}>
          {isAdding ? (
            <form
              className={styles.form}
              onSubmit={(event) => {
                event.preventDefault();
                add();
              }}
            >
              <input
                // biome-ignore lint/a11y/noAutofocus: you just pressed the button that opens this field
                autoFocus
                className={styles.field}
                aria-label={addLabel}
                placeholder={placeholder}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Escape') close();
                }}
              />
              <Button type="submit" size="sm" disabled={!draft.trim()}>
                Add
              </Button>
              <Button variant="ghost" size="sm" onClick={close}>
                Cancel
              </Button>
            </form>
          ) : (
            <Button
              // The form had the focus, and it is gone.
              ref={wasAdding ? focusElement : undefined}
              variant="secondary"
              size="sm"
              onClick={() => setIsAdding(true)}
            >
              {addLabel}
            </Button>
          )}
        </div>
      )}
    </RowGroup>
  );
}
