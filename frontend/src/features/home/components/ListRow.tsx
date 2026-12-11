// ListRow: one row in a Home list: an icon, a title over a detail line, and a cost.

import type { ReactNode } from 'react';
import { Icon } from '../../../components/icons/Icon';
import styles from './ListRow.module.css';

const TONE = { trust: styles.trust, success: styles.success };

interface ListRowProps {
  icon: string;
  tone: keyof typeof TONE;
  title: string;
  detail: ReactNode;
  cost: ReactNode;
}

export function ListRow({ icon, tone, title, detail, cost }: ListRowProps) {
  return (
    <div className={styles.row}>
      <span className={`${styles.icon} ${TONE[tone]}`}>
        <Icon name={icon} size={17} />
      </span>
      <div className={styles.text}>
        <div className={styles.title}>{title}</div>
        <div className={styles.detail}>{detail}</div>
      </div>
      <span className={styles.cost}>{cost}</span>
    </div>
  );
}
