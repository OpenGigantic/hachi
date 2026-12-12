import { Icon } from '../../../components/icons/Icon';
import type { OgNode } from '../../../lib/data/types';
import styles from './NodeChip.module.css';

interface NodeChipProps {
  node: OgNode;
  /** Adds the node's index tokens after its name. */
  showIndex?: boolean;
  setOgSel: (id: string) => void;
}

/** A connected node as a button that moves the selection to it. */
export function NodeChip({ node, showIndex = false, setOgSel }: NodeChipProps) {
  return (
    <button
      type="button"
      className={['hachi-og-chip', styles.chip].filter(Boolean).join(' ')}
      onClick={() => setOgSel(node.id)}
    >
      <Icon name="network" size={12} />
      {node.name}
      {showIndex && (
        <>
          {' '}
          <span className={styles.index}>{node.index}t</span>
        </>
      )}
    </button>
  );
}
