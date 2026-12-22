import { Icon } from '../../../components/icons/Icon';
import { useStore } from '../../../lib/store/store';
import { McpServerRow } from './McpServerRow';
import styles from './McpServerList.module.css';
import section from './section.module.css';

export type McpServerListProps = {
  onAdd: () => void;
};

export function McpServerList({ onAdd }: McpServerListProps) {
  const mcpServers = useStore((s) => s.mcpServers);

  return (
    <div>
      <h2 className={section.heading}>MCP servers: tools Hachi can call</h2>
      <div className={[section.panel, styles.table].filter(Boolean).join(' ')}>
        <div className={styles.header}>
          <span className={styles.name}>Server</span>
          <span className={styles.status}>Status</span>
          <span className={styles.tools}>Tools</span>
          <span className={styles.transport}>Transport</span>
          <span className={styles.uptime}>Uptime</span>
          <span className={styles.enabled}>Enabled</span>
          <span className={styles.spacer} />
        </div>

        {mcpServers.length === 0 ? (
          <div className={styles.empty}>No MCP servers configured.</div>
        ) : (
          mcpServers.map((server, index) => (
            <McpServerRow
              key={server.name}
              server={server}
              isLast={index === mcpServers.length - 1}
            />
          ))
        )}

        <button
          type="button"
          className={['hachi-ghost-icon-btn-bg', styles.add].filter(Boolean).join(' ')}
          onClick={onAdd}
          aria-label="Add MCP server"
        >
          <Icon name="plus" size={15} />
          Add MCP server
        </button>
      </div>
    </div>
  );
}
