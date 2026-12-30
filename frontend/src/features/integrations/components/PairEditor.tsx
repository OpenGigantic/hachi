import type { KeyboardEvent } from 'react';
import dialog from './dialog.module.css';
import styles from './PairEditor.module.css';

export type PairEditorProps = {
  title: string;
  hint: string;
  pairs: Record<string, string>;
  /** How a saved pair reads, for example `KEY=value`. */
  separator: string;
  error?: string;
  keyText: string;
  valueText: string;
  keyPlaceholder: string;
  keyLabel: string;
  valueLabel: string;
  addLabel: string;
  removeLabel: string;
  disabled: boolean;
  onKeyText: (text: string) => void;
  onValueText: (text: string) => void;
  onKeyKeyDown?: (e: KeyboardEvent<HTMLInputElement>) => void;
  onAdd: () => void;
  onRemove: (key: string) => void;
};

/** A list of key and value pairs with a row to add one. */
export function PairEditor(props: PairEditorProps) {
  const { pairs, keyText, disabled } = props;
  const isKeyEmpty = !keyText.trim();
  const entries = Object.entries(pairs);

  return (
    <div className={dialog.field}>
      <span className={dialog.label}>{props.title}</span>
      <span className={[dialog.help, styles.hint].filter(Boolean).join(' ')}>{props.hint}</span>

      {entries.length > 0 && (
        <div className={styles.pairs}>
          {entries.map(([key, value]) => (
            <div key={key} className={styles.pair}>
              <span className={styles.pairText}>
                {key}
                {props.separator}
                {value}
              </span>
              <button
                type="button"
                onClick={() => props.onRemove(key)}
                disabled={disabled}
                aria-label={`${props.removeLabel} ${key}`}
                className={styles.remove}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}

      {props.error && (
        <span className={dialog.error} role="alert">
          {props.error}
        </span>
      )}

      <div className={styles.entry}>
        <input
          type="text"
          value={keyText}
          onChange={(e) => props.onKeyText(e.target.value)}
          onKeyDown={props.onKeyKeyDown}
          placeholder={props.keyPlaceholder}
          disabled={disabled}
          aria-label={props.keyLabel}
          className={[dialog.input, dialog.mono, styles.key].filter(Boolean).join(' ')}
          autoComplete="off"
          spellCheck={false}
        />
        <input
          type="text"
          value={props.valueText}
          onChange={(e) => props.onValueText(e.target.value)}
          placeholder="value"
          disabled={disabled}
          aria-label={props.valueLabel}
          className={[dialog.input, dialog.mono, styles.value].filter(Boolean).join(' ')}
          autoComplete="off"
          spellCheck={false}
        />
        <button
          type="button"
          onClick={props.onAdd}
          disabled={disabled || isKeyEmpty}
          aria-label={props.addLabel}
          className={[styles.add, isKeyEmpty && styles.emptyKey].filter(Boolean).join(' ')}
        >
          Add
        </button>
      </div>
    </div>
  );
}
