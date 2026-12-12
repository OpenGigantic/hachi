import styles from './PassRow.module.css';
interface PassRowProps {
  label: string;
  tokens: number;
  note: string;
  color: string;
  /** The index pass, which Hachi always reads, is drawn in the brand color. */
  first?: boolean;
}

/** One of the three reading passes: its name, its token cost, and when Hachi reads it. */
export function PassRow({ label, tokens, note, color, first = false }: PassRowProps) {
  return (
    <div className={[styles.row, first ? styles.first : styles.rest].filter(Boolean).join(' ')}>
      <div className={styles.label}>{label}</div>
      <div className={styles.value} style={{ color }}>
        {tokens}
        {/* The space and the word stay two text nodes: one merged node puts the glyphs a subpixel off. */}
        <span className={styles.unit}> {'tok'}</span>
      </div>
      <div className={styles.note}>{note}</div>
    </div>
  );
}
