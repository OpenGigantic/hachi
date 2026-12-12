import styles from './ViewToggle.module.css';

interface ViewToggleProps {
  ogView: 'graph' | 'tree';
  setOgView: (v: 'graph' | 'tree') => void;
}

/** Switches the panel between the graph and the tree. */
export function ViewToggle({ ogView, setOgView }: ViewToggleProps) {
  const isGraph = ogView === 'graph';
  const isTree = ogView === 'tree';

  const tab = (active: boolean) => `${styles.tab} ${active ? styles.active : styles.inactive}`;

  return (
    <div className={styles.toggle}>
      <button
        type="button"
        onClick={() => setOgView('graph')}
        className={tab(isGraph)}
        // BB-213: the active view is shown by color alone; say it to assistive tech too.
        aria-pressed={isGraph}
      >
        Graph
      </button>
      <button
        type="button"
        onClick={() => setOgView('tree')}
        className={tab(isTree)}
        aria-pressed={isTree}
      >
        Tree
      </button>
    </div>
  );
}
