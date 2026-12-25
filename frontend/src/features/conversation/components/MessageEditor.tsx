// MessageEditor: edits one of your sent messages in place. Sending replaces that
// message and everything after it; the box's description tells screen readers so.

import { type FormEvent, type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { Button } from '../../../components/ui/Button';
import { useAutoGrow } from '../useAutoGrow';
import styles from './MessageEditor.module.css';

interface MessageEditorProps {
  initialText: string;
  onSend: (text: string) => void;
  onCancel: () => void;
}

export function MessageEditor({ initialText, onSend, onCancel }: MessageEditorProps) {
  const [text, setText] = useState(initialText);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const hintId = useId();
  const edited = text.trim();
  // An unchanged message would only run its turn again, and a slash command runs no
  // turn, so it can't replace one.
  const canSend = edited.length > 0 && edited !== initialText.trim() && !edited.startsWith('/');

  // Focus the box with the caret at the end, the way the composer opens.
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }, []);

  useAutoGrow(boxRef, text);

  function send() {
    if (canSend) onSend(edited);
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    send();
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      onCancel();
    } else if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  return (
    <form className={styles.editor} aria-label="Edit message" onSubmit={handleSubmit}>
      <textarea
        ref={boxRef}
        className={styles.input}
        aria-label="Edited message"
        aria-describedby={hintId}
        rows={1}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={handleKeyDown}
      />
      <p id={hintId} className="hachi-sr-only">
        Hachi removes this message and everything after it from the conversation. Anything it
        already did or saved to memory stays.
      </p>
      <div className={styles.buttons}>
        <Button variant="ghost" size="sm" className="hachi-ghost-icon-btn-bg" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={!canSend}>
          Send
        </Button>
      </div>
    </form>
  );
}
