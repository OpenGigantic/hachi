import { Fragment } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { OgNode } from '../../../lib/data/types';
import { OG_KIND_ICON } from '../nodeKinds';
import styles from './TreePanel.module.css';

interface TreePanelProps {
  nodes: OgNode[];
  ogSel: string;
  setOgSel: (id: string) => void;
}

const GROUPS = [
  { kind: 'root' as const, title: 'Roots' },
  { kind: 'skill' as const, title: 'Skills' },
  { kind: 'leaf' as const, title: 'Leaves' },
];

function groupsOf(nodes: OgNode[]) {
  return GROUPS.map(({ kind, title }) => ({
    title,
    nodes: nodes.filter((n) => n.kind === kind).sort((a, b) => a.name.localeCompare(b.name)),
  })).filter((group) => group.nodes.length > 0);
}

/** Every node as a flat list grouped by kind, with its full size. */
export function TreePanel({ nodes, ogSel, setOgSel }: TreePanelProps) {
  return (
    <div className={styles.tree}>
      {groupsOf(nodes).map((group) => (
        <Fragment key={group.title}>
          <p className={styles.heading}>{group.title}</p>
          {group.nodes.map((n) => {
            const isSel = ogSel === n.id;

            return (
              // biome-ignore lint/a11y/useSemanticElements: a native button would bring its own font, alignment, and padding to the row
              <div
                key={n.id}
                className={['hachi-og-tree-row', styles.row].filter(Boolean).join(' ')}
                role="button"
                tabIndex={0}
                aria-current={isSel ? 'true' : undefined}
                onClick={() => setOgSel(n.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setOgSel(n.id);
                  }
                }}
              >
                <span className={styles.kindIcon}>
                  <Icon name={OG_KIND_ICON[n.kind] ?? 'file'} size={13} />
                </span>
                {/* BB-210: a long name ends in an ellipsis, so the token count stays in view. */}
                <span className={styles.name}>{n.name}</span>
                <span className={styles.size}>{n.full}t</span>
              </div>
            );
          })}
        </Fragment>
      ))}
    </div>
  );
}
