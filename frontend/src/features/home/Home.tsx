// ============================================================
// Home screen ("Today"): /
// Prototype markup: Hachi Web App.dc.html lines 87–211
// Logic: lines 2189–2201 (renderVals home section)
// Sub-components live in ./components (no entrance animation per contract §2).
// ============================================================

import { useStore } from '../../lib/store/store';
import { DoingNow } from './components/DoingNow';
import { FinishedRecently } from './components/FinishedRecently';
import { NeedsYou } from './components/NeedsYou';
import { OnWatch } from './components/OnWatch';
import { StartCard } from './components/StartCard';
import styles from './Home.module.css';

// ============================================================
// Home component
// ============================================================

export function Home() {
  // store slices
  const runs = useStore((s) => s.runs);
  const streaming = useStore((s) => s.streaming);

  // computed
  const working = runs.some((r) => r.status === 'working') || streaming;
  const hachiText = working ? 'Hachi is working' : 'Hachi is on watch';

  return (
    <div className={styles.root}>
      {/* header */}
      <div className={styles.header}>
        <h1 className={styles.title}>Today</h1>
        <span className={styles.statusText}>{hachiText}</span>
      </div>

      {/* scrollable body */}
      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.column}>
          {/* ---- Start something ---- */}
          <StartCard />

          {/* ---- What needs you ---- */}
          <NeedsYou />

          {/* ---- Doing now ---- */}
          <DoingNow />

          {/* ---- On watch + Finished recently : two columns ---- */}
          <div className={styles.twoColumns}>
            <OnWatch />
            <FinishedRecently />
          </div>
        </div>
      </div>
    </div>
  );
}
