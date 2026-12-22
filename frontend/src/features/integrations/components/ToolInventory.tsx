import type { McpTool } from '../../../lib/data/types';
import { useStore } from '../../../lib/store/store';
import section from './section.module.css';
import styles from './ToolInventory.module.css';

type McpToolRowProps = {
  tool: McpTool;
};

function McpToolRow({ tool }: McpToolRowProps) {
  const hasArgs = tool.args.length > 0;
  return (
    <div className={styles.tool}>
      <div className={[styles.toolHead, hasArgs && styles.withArgs].filter(Boolean).join(' ')}>
        <span className={styles.toolName}>{tool.name}</span>
        <span className={styles.server}>{tool.server}</span>
      </div>
      {hasArgs && (
        <div className={styles.args}>
          {tool.args.map(([name, type]) => (
            <span key={name} className={styles.arg}>
              <span className={styles.argName}>{name}</span>: {type}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/** Every tool the MCP servers offer. Shown in operator view. */
export function ToolInventory() {
  const mcpTools = useStore((s) => s.mcpTools);
  return (
    <div>
      <div className={styles.headingRow}>
        <h2 className={section.heading}>Tool inventory</h2>
        <span className={styles.badge}>operator</span>
      </div>
      <div className={[section.panel, styles.list].filter(Boolean).join(' ')}>
        {mcpTools.length === 0 ? (
          <div className={styles.empty}>No tools in inventory.</div>
        ) : (
          mcpTools.map((tool) => <McpToolRow key={tool.name} tool={tool} />)
        )}
      </div>
    </div>
  );
}
