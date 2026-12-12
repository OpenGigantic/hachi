import type { OgNode } from '../../../lib/data/types';
import { EMPTY_VALUE } from '../../../lib/ui/format';
import { StatCard } from './StatCard';
import styles from './GraphStats.module.css';

interface GraphStatsProps {
  nodes: OgNode[];
  /** False until the first load ends; the cards show no figures until then (BB-209). */
  loaded: boolean;
}

/** The four stat cards: node count, full size, index-pass cost, and tokens avoided. */
export function GraphStats({ nodes, loaded }: GraphStatsProps) {
  // computed stats
  const totalFull = nodes.reduce((a, n) => a + n.full, 0);
  const totalIndex = nodes.reduce((a, n) => a + n.index, 0);
  const ogStats = !loaded
    ? { nodes: EMPTY_VALUE, fullK: EMPTY_VALUE, indexCost: EMPTY_VALUE, avoidedPct: EMPTY_VALUE }
    : {
        nodes: nodes.length,
        fullK: `${(totalFull / 1000).toFixed(1)}K`,
        indexCost: totalIndex,
        // guard against NaN when ogNodes is empty (totalFull === 0)
        avoidedPct: totalFull > 0 ? `${Math.round((1 - totalIndex / totalFull) * 100)}%` : '0%',
      };

  return (
    <div className={styles.grid}>
      <StatCard icon="network" label="Nodes" value={ogStats.nodes} />
      <StatCard icon="hash" label="If fully loaded" value={ogStats.fullK} />
      <StatCard
        icon="zap"
        label="Index-pass cost"
        value={ogStats.indexCost}
        valueColor="var(--hachi-trust)"
      />
      <StatCard
        icon="sparkles"
        label="Tokens avoided"
        value={ogStats.avoidedPct}
        valueColor="var(--hachi-success)"
      />
    </div>
  );
}
