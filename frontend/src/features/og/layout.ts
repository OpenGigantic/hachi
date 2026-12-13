// Graph geometry for the OG explorer: where each node of the focused view sits.

import type { OgNode } from '../../lib/data/types';

export const GRAPH_W = 860;
export const GRAPH_H = 460;
// Three columns: the focused node, its dependencies, and their dependencies.
const COL_X = [150, 430, 720];
// Cap nodes shown per tier so the focused view stays readable on large graphs.
const TIER_CAP = 16;

/** A node's radius: 11 for the smallest, growing with its full tokens up to 26. */
export function rOf(n: OgNode, maxFull: number): number {
  return 11 + (n.full / Math.max(1, maxFull)) * 15;
}

/** The graph label for a node: no `.og` suffix, shortened when it would overflow. */
export function shortLabel(name: string, max = 24): string {
  const base = name.replace('.og', '');
  if (base.length <= max) return base;
  return `${base.slice(0, max - 1)}…`;
}

export interface FocusLayout {
  pos: Record<string, { x: number; y: number }>;
  shown: OgNode[];
  edges: [string, string][];
}

/**
 * Focused dependency view (matches the OG Explorer design): the selected node
 * (default: a root) sits on the left, the nodes it depends on form the middle
 * column, and *their* dependencies form the right column: a three-tier,
 * left-to-right graph instead of dumping all N nodes at once. Click any node to
 * re-center on it. A node with no dependencies instead shows the nodes that
 * depend on it, so selecting anything always reveals its neighborhood.
 * Deterministic (no RNG); each tier is distributed evenly down its column.
 */
export function computeFocusedLayout(nodes: OgNode[], centerId: string): FocusLayout {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  let center = byId.get(centerId);
  if (!center) center = nodes.find((n) => n.kind === 'root') ?? nodes[0];
  if (!center) return { pos: {}, shown: [], edges: [] };
  const centerNode = center;

  const depsOf = (id: string): string[] =>
    (byId.get(id)?.deps ?? []).filter((d) => byId.has(d) && d !== id);
  const parentsOf = (id: string): string[] =>
    nodes.filter((n) => n.id !== id && (n.deps ?? []).includes(id)).map((n) => n.id);
  const byFullDesc = (a: string, b: string) => (byId.get(b)?.full ?? 0) - (byId.get(a)?.full ?? 0);

  // Tier 1: the node's dependencies; if it has none (a leaf), the nodes that
  // depend on it, so the view is never a lone dot.
  let tier1 = depsOf(centerNode.id);
  if (tier1.length === 0) tier1 = parentsOf(centerNode.id);
  tier1 = [...new Set(tier1)].sort(byFullDesc).slice(0, TIER_CAP);

  // Tier 2: dependencies of the tier-1 nodes (excluding the center + tier 1).
  const seen = new Set<string>([centerNode.id, ...tier1]);
  const tier2: string[] = [];
  for (const t1 of tier1) {
    for (const d of depsOf(t1)) {
      if (!seen.has(d)) {
        seen.add(d);
        tier2.push(d);
      }
    }
  }
  const tier2Capped = [...new Set(tier2)].sort(byFullDesc).slice(0, TIER_CAP);

  const columns = [[centerNode.id], tier1, tier2Capped];
  const pos: Record<string, { x: number; y: number }> = {};
  columns.forEach((col, ci) => {
    const gap = GRAPH_H / (col.length + 1);
    col.forEach((id, i) => {
      pos[id] = { x: COL_X[ci], y: gap * (i + 1) };
    });
  });

  const shownIds = new Set<string>([centerNode.id, ...tier1, ...tier2Capped]);
  const edges: [string, string][] = [];
  for (const id of shownIds) {
    for (const d of depsOf(id)) {
      if (shownIds.has(d)) edges.push([id, d]);
    }
  }
  const shown = [...shownIds].map((id) => byId.get(id)).filter((n): n is OgNode => n != null);
  return { pos, shown, edges };
}
