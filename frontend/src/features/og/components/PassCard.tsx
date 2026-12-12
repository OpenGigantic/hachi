import { Icon } from '../../../components/icons/Icon';
import type { OgNode } from '../../../lib/data/types';
import { OG_COLOR, OG_KIND_ICON } from '../nodeKinds';
import { PassRow } from './PassRow';
import { SavingsBar } from './SavingsBar';
import styles from './PassCard.module.css';

interface PassCardProps {
  dn: OgNode;
}

/** The selected node's name and kind, its three reading passes, and what the index pass saves. */
export function PassCard({ dn }: PassCardProps) {
  const kindColor = OG_COLOR[dn.kind] ?? 'var(--hachi-muted)';
  const kindIcon = OG_KIND_ICON[dn.kind] ?? 'file';

  return (
    <div className={styles.card}>
      {/* header */}
      <div className={styles.header}>
        <span className={styles.kindIcon}>
          <Icon name={kindIcon} size={16} />
        </span>
        {/* BB-210: a long name wraps, so the kind pill keeps its place in the card. */}
        <span className={styles.name}>{dn.name}</span>
        <span className={styles.kindPill} style={{ color: kindColor }}>
          <span className={styles.kindDot} style={{ background: kindColor }} />
          {dn.kind}
        </span>
      </div>

      <div className={styles.title}>Three-pass read</div>

      <div className={styles.passes}>
        {/* pass 1: index */}
        <PassRow
          label="1 · Index"
          tokens={dn.index}
          note="Signature + summary. Loaded first, for routing."
          color="var(--hachi-brand)"
          first
        />

        {/* pass 2: dense */}
        <PassRow
          label="2 · Dense"
          tokens={dn.dense}
          note="Compressed body. Loaded when the node is selected."
          color="var(--hachi-working)"
        />

        {/* pass 3: full */}
        <PassRow
          label="3 · Full"
          tokens={dn.full}
          note="Complete source. Loaded only if the task drills in."
          color="var(--hachi-ink)"
        />
      </div>

      {/* savings bar */}
      <SavingsBar dn={dn} />
    </div>
  );
}
