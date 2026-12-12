// ============================================================
// OG explorer: /og
// How Hachi reads its .og skills: the graph of nodes, what each pass costs,
// and how each node connects. The layout math is in layout.ts, the parts in ./components.
// ============================================================

import { useEffect, useState } from 'react';
import { OgExplainer } from '../../components/ui/OgExplainer';
import { loadOg } from '../../lib/data/domains/og';
import { useStore } from '../../lib/store/store';
import { DetailPanel } from './components/DetailPanel';
import { GraphCard } from './components/GraphCard';
import { GraphStats } from './components/GraphStats';
import { useStartNode } from './useStartNode';
import styles from './OgExplorer.module.css';

const OG_WHY =
  'LLM context is expensive. Loading 30-token index passes for 50 skill nodes costs ~1 500 tokens; loading full files would cost ~50 000+. The agent reads deeper (dense → full) only when it confirms a node is relevant.';

export function OgExplorer() {
  const ogNodes = useStore((s) => s.ogNodes);
  const ogSel = useStore((s) => s.ogSel);
  const ogView = useStore((s) => s.ogView);
  const setOgSel = useStore((s) => s.setOgSel);
  const setOgView = useStore((s) => s.setOgView);
  // HACHI-016: distinguish disconnected vs. connected-but-empty skill index
  const reconnecting = useStore((s) => s.reconnecting);
  // BB-209: and both from a first load that hasn't ended yet
  const loaded = useStore((s) => s.loaded.og);

  // fetch live data on mount (idempotent; bootstrapLiveData also fires on app mount)
  useEffect(() => {
    void loadOg();
  }, []);

  useStartNode(ogNodes, ogSel, setOgSel);

  // hover is screen-local (store.setOgHover is a no-op shim per contract)
  const [ogHover, setOgHover] = useState<string | null>(null);

  // selected node (fallback to first)
  const dn = ogNodes.find((n) => n.id === ogSel) ?? ogNodes[0];

  return (
    <div className={styles.root}>
      {/* header */}
      <div className={styles.header}>
        <h1 className={styles.title}>OG explorer</h1>
        <span className={styles.subtitle}>how Hachi reads only what a task needs</span>
      </div>

      {/* scrollable body */}
      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.column}>
          {/* .og explainer banner */}
          <OgExplainer
            headline=".og three-pass reading"
            body="loads only the index (~30 tokens) on first pass, so Hachi avoids paying for full skill files on every turn."
            whyTooltip={OG_WHY}
          />

          {/* description */}
          <div className={styles.lead}>
            The .og library is an object graph, read in three passes (index, then dense, then full),
            so Hachi loads only what a task needs instead of whole files.
          </div>

          {/* stat cards */}
          <GraphStats nodes={ogNodes} loaded={loaded} />

          {/* main two-column area */}
          <div className={styles.panels}>
            {/* left: graph / tree panel */}
            <GraphCard
              nodes={ogNodes}
              ogSel={ogSel}
              ogView={ogView}
              ogHover={ogHover}
              loaded={loaded}
              reconnecting={reconnecting}
              setOgSel={setOgSel}
              setOgView={setOgView}
              setOgHover={setOgHover}
            />

            {/* right: detail panels */}
            {dn && (
              <div className={styles.details}>
                <DetailPanel dn={dn} nodes={ogNodes} setOgSel={setOgSel} />
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
