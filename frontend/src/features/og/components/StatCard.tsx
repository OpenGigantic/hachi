import { Icon } from '../../../components/icons/Icon';
import styles from './StatCard.module.css';

interface StatCardProps {
  icon: string;
  label: string;
  value: string | number;
  valueColor?: string;
}

/** One figure about the whole graph, under an icon and a label. */
export function StatCard({ icon, label, value, valueColor }: StatCardProps) {
  return (
    <div className={styles.card}>
      <div className={styles.label}>
        <Icon name={icon} size={14} />
        {label}
      </div>
      <div className={styles.value} style={{ color: valueColor ?? 'var(--hachi-ink)' }}>
        {value}
      </div>
    </div>
  );
}
