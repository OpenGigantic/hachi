import type { OgNode } from '../../../lib/data/types';
import { ConnectionsCard } from './ConnectionsCard';
import { PassCard } from './PassCard';

interface DetailPanelProps {
  dn: OgNode;
  nodes: OgNode[];
  setOgSel: (id: string) => void;
}

/** The cards beside the graph about the selected node. */
export function DetailPanel({ dn, nodes, setOgSel }: DetailPanelProps) {
  return (
    <>
      {/* three-pass card */}
      <PassCard dn={dn} />

      {/* connections card */}
      <ConnectionsCard dn={dn} nodes={nodes} setOgSel={setOgSel} />
    </>
  );
}
