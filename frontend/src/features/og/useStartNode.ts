// useStartNode: picks the node the graph centers on when the selection isn't in the graph.

import { useEffect } from 'react';
import type { OgNode } from '../../lib/data/types';

export function useStartNode(
  ogNodes: OgNode[],
  ogSel: string,
  setOgSel: (id: string) => void,
): void {
  // Default the focused graph to the most useful starting node once skills load.
  // Real skill graphs are sparse and often have no single root, so prefer a root
  // node if one exists, else center on the most-connected node for a meaningful
  // (non-empty) neighborhood instead of an isolated dot.
  useEffect(() => {
    if (ogNodes.length > 0 && !ogNodes.some((n) => n.id === ogSel)) {
      const conn = new Map(ogNodes.map((n) => [n.id, n.deps?.length ?? 0]));
      for (const n of ogNodes) {
        for (const d of n.deps ?? []) conn.set(d, (conn.get(d) ?? 0) + 1);
      }
      const start =
        ogNodes.find((n) => n.kind === 'root') ??
        [...ogNodes].sort((a, b) => (conn.get(b.id) ?? 0) - (conn.get(a.id) ?? 0))[0];
      if (start) setOgSel(start.id);
    }
  }, [ogSel, ogNodes, setOgSel]);
}
