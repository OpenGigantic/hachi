import { Icon } from '../../../components/icons/Icon';
import type { OgNode } from '../../../lib/data/types';
import { NodeChip } from './NodeChip';
import styles from './ConnectionsCard.module.css';

interface ConnectionsCardProps {
  dn: OgNode;
  nodes: OgNode[];
  setOgSel: (id: string) => void;
}

/** The nodes the selected node depends on, and the nodes that use it. */
export function ConnectionsCard({ dn, nodes, setOgSel }: ConnectionsCardProps) {
  const nodeById = (id: string) => nodes.find((n) => n.id === id);

  const deps = (dn.deps ?? []).map((d) => nodeById(d)).filter((d): d is OgNode => Boolean(d));

  const usedBy = nodes.filter((n) => (n.deps ?? []).includes(dn.id));

  return (
    <div className={styles.card}>
      <div className={styles.header}>
        <span className={styles.headerIcon}>
          <Icon name="network" size={16} />
        </span>
        <span className={styles.title}>Connections</span>
      </div>

      <div className={styles.dependsLabel}>Depends on</div>

      {deps.length > 0 ? (
        <div className={styles.chips}>
          {deps.map((d) => (
            <NodeChip key={d.id} node={d} showIndex setOgSel={setOgSel} />
          ))}
        </div>
      ) : (
        <div className={styles.leafNote}>Leaf node with no dependencies. Cheapest to load.</div>
      )}

      {usedBy.length > 0 && (
        <>
          <div className={styles.usedByLabel}>Used by</div>
          <div className={styles.chips}>
            {usedBy.map((u) => (
              <NodeChip key={u.id} node={u} setOgSel={setOgSel} />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
