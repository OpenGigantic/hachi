import { useEffect, useState } from 'react';
import { Icon } from '../../components/icons/Icon';
import { useStore } from '../../lib/store/store';
import type { IntegrationExtended } from './adapters';
import { AccountList } from './components/AccountList';
import { AddMcpDialog } from './components/AddMcpDialog';
import { McpServerList } from './components/McpServerList';
import { ToolInventory } from './components/ToolInventory';
import { loadIntegrations } from './data';
import styles from './Integrations.module.css';

/** The Integrations page: connected accounts, MCP servers, and the operator's tool list. */
export function Integrations() {
  const integrations = useStore((s) => s.integrations);
  const operator = useStore((s) => s.operator);
  const [showAddMcp, setShowAddMcp] = useState(false);

  useEffect(() => {
    void loadIntegrations();
  }, []);

  const isFallingBack = integrations.some(
    (integration: Partial<IntegrationExtended>) => integration.fallback_active,
  );

  return (
    <div className={styles.page}>
      <div className={styles.header}>
        <h1 className={styles.title}>Integrations</h1>
        <span className={styles.subtitle}>what Hachi can reach</span>
      </div>

      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.column}>
          {isFallingBack && (
            <div className={styles.fallback} role="status">
              <Icon name="alert" size={15} />
              Using Playwright fallback because Tavily is not reachable. Configure Tavily below to
              restore full web search.
            </div>
          )}
          <AccountList />
          <McpServerList onAdd={() => setShowAddMcp(true)} />
          {operator && <ToolInventory />}
        </div>
      </div>

      {/* Outside the server table so its overflow:hidden doesn't clip the dialog. */}
      {showAddMcp && <AddMcpDialog onClose={() => setShowAddMcp(false)} />}
    </div>
  );
}
