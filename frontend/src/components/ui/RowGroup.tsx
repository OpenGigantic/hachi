import { type ReactNode, useId } from 'react';
import styles from './RowGroup.module.css';

export interface RowGroupProps {
  title?: string;
  /** What the rows have in common, when the title doesn't say enough. */
  note?: ReactNode;
  children: ReactNode;
}

/** Rows that belong together, with a line between them. */
export function RowGroup({ title, note, children }: RowGroupProps) {
  const titleId = useId();
  return (
    <section className={styles.group} aria-labelledby={title ? titleId : undefined}>
      {title && (
        <h2 id={titleId} className={styles.title}>
          {title}
        </h2>
      )}
      {note && <div className={styles.note}>{note}</div>}
      <div className={styles.rows}>{children}</div>
    </section>
  );
}
