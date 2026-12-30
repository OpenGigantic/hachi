import { Icon } from '../../../components/icons/Icon';
import { PendingCard } from '../../../components/ui/PendingCard';
import { useStore } from '../../../lib/store/store';
import styles from './AccountList.module.css';
import { IntegrationCard } from './IntegrationCard';
import section from './section.module.css';

function AccountCards() {
  const integrations = useStore((s) => s.integrations);
  const isLoaded = useStore((s) => s.loaded.integrations);

  if (!isLoaded) return <PendingCard label="Loading integrations…" />;
  if (integrations.length === 0) {
    return (
      <div className={section.panel}>
        <div className={styles.empty}>
          <Icon name="plug" size={32} className={styles.emptyIcon} />
          <div className={styles.emptyTitle}>No accounts connected yet</div>
          <div className={styles.emptyText}>Connect an account to let Hachi reach your tools.</div>
        </div>
      </div>
    );
  }
  return (
    <div className={styles.grid}>
      {integrations.map((integration) => (
        <IntegrationCard key={integration.id} integration={integration} />
      ))}
    </div>
  );
}

export function AccountList() {
  return (
    <div>
      <h2 className={section.heading}>Your accounts</h2>
      <AccountCards />
    </div>
  );
}
