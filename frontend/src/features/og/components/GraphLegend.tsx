import styles from './GraphLegend.module.css';
/** The key under the graph: the color of each node kind, and what label and size mean. */
export function GraphLegend() {
  return (
    <div className={styles.legend}>
      <span className={styles.item}>
        <span className={styles.swatchRoot} />
        root (brain)
      </span>
      <span className={styles.item}>
        <span className={styles.swatchSkill} />
        skill
      </span>
      <span className={styles.item}>
        <span className={styles.swatchLeaf} />
        leaf
      </span>
      <span className={styles.key}>label = index-pass tokens · size = full size</span>
    </div>
  );
}
