import type { ReactNode } from 'react';
import styles from './Row.module.css';

export interface RowProps {
  label: string;
  note?: ReactNode;
  /** The id of the row's control, so a click on the label uses it. */
  htmlFor?: string;
  /** Shows the label as code, for a path or a command. */
  isCode?: boolean;
  /** The control or the value at the end of the row. */
  children?: ReactNode;
}

/** One line of a page: what it is on the left, and its control on the right. */
export function Row({ label, note, htmlFor, isCode = false, children }: RowProps) {
  const labelClass = isCode ? styles.code : styles.label;
  return (
    <div className={styles.row}>
      <div className={styles.text}>
        {htmlFor ? (
          <label className={labelClass} htmlFor={htmlFor}>
            {label}
          </label>
        ) : (
          <span className={labelClass}>{label}</span>
        )}
        {note && <span className={styles.note}>{note}</span>}
      </div>
      {children}
    </div>
  );
}
