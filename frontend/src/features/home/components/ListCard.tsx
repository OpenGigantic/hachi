// ListCard: a card of rows on the Home screen, with a note in place of the rows when there are none.

import { Fragment, type ReactNode } from 'react';
import styles from './ListCard.module.css';

interface ListCardProps<T extends { id: number }> {
  items: readonly T[];
  emptyText: string;
  renderRow: (item: T) => ReactNode;
  footer?: ReactNode;
}

export function ListCard<T extends { id: number }>({
  items,
  emptyText,
  renderRow,
  footer,
}: ListCardProps<T>) {
  return (
    <div className={styles.card}>
      {items.length === 0 ? (
        <div className={styles.empty}>{emptyText}</div>
      ) : (
        items.map((item) => <Fragment key={item.id}>{renderRow(item)}</Fragment>)
      )}
      {footer}
    </div>
  );
}
