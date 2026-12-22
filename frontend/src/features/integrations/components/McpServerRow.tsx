import { useState } from 'react';
import { Switch } from '../../../components/ui/Switch';
import type { McpServer } from '../../../lib/data/types';
import { useStore } from '../../../lib/store/store';
import { EMPTY_VALUE } from '../../../lib/ui/format';
import type { McpServerExtended } from '../adapters';
import { disableMcpServer, enableMcpServer } from '../mcpData';
import { McpDeleteButton } from './McpDeleteButton';
import styles from './McpServerList.module.css';
import { StatusChip } from './StatusChip';

export type McpServerRowProps = {
  server: McpServer;
  isLast: boolean;
};

export function McpServerRow({ server, isLast }: McpServerRowProps) {
  const extended: Partial<McpServerExtended> = server;
  // Default true for an older gateway that doesn't send the field.
  const isEnabled = extended.enabled ?? true;
  const [toggling, setToggling] = useState(false);

  async function handleToggle(next: boolean) {
    if (toggling) return;
    setToggling(true);
    try {
      if (next) {
        await enableMcpServer(server.name);
      } else {
        await disableMcpServer(server.name);
      }
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Failed to update MCP server';
      useStore.getState().showToast(message, 'blocked');
    } finally {
      setToggling(false);
    }
  }

  const rowClass = [styles.row, isLast && styles.last, !isEnabled && styles.disabled]
    .filter(Boolean)
    .join(' ');
  const toggleLabel = isEnabled ? 'Disable server' : 'Enable server';

  return (
    <div className={rowClass}>
      <div className={styles.name}>
        <div className={styles.serverName}>{server.name}</div>
        {server.err && <div className={styles.serverError}>{server.err}</div>}
      </div>
      <span className={styles.status}>
        <StatusChip status={server.status} size="row" />
      </span>
      <span className={styles.tools}>{server.tools === 0 ? EMPTY_VALUE : server.tools}</span>
      <span className={styles.transport}>{server.transport}</span>
      <span className={styles.uptime}>{server.uptime}</span>
      {/* Fixed column as wide as the switch and its header (BB-17). */}
      <span className={styles.enabled} title={toggleLabel}>
        <Switch
          checked={isEnabled}
          onChange={handleToggle}
          disabled={toggling}
          ariaLabel={toggleLabel}
        />
      </span>
      <McpDeleteButton serverName={server.name} />
    </div>
  );
}
