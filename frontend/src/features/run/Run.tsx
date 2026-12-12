// ============================================================
// Live run: /run
// RunSurface is the shared presentational layer, driven from the store run
// slice in both mock and live modes. MockRunSimulation keeps its mock-only
// bootstrapping useEffects. LiveRun renders RunSurface when runView is set,
// or a plain empty-state card otherwise.
// ============================================================

import { useNavigate } from '@tanstack/react-router';
import { useEffect, useRef } from 'react';
import { Icon } from '../../components/icons/Icon';
import { useStore } from '../../lib/store/store';
import { RunSurface } from './components/RunSurface';
import styles from './Run.module.css';

function MockRunSimulation() {
  const navigate = useNavigate();

  const runView = useStore((s) => s.runView);
  const openRun = useStore((s) => s.openRun);
  const closeRun = useStore((s) => s.closeRun);

  // If there is no active run, boot one from the first available run in the store.
  const bootedRef = useRef(false);
  useEffect(() => {
    if (bootedRef.current) return;
    bootedRef.current = true;
    if (!runView) {
      openRun(undefined, 'run');
    }
  }, [openRun, runView]);

  // Navigate back on closeRun (runView becomes null after close).
  const didMountRef = useRef(false);
  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      return;
    }
    if (!runView) {
      void navigate({ to: '/' });
    }
  }, [navigate, runView]);

  const handleBack = () => {
    closeRun();
  };

  return <RunSurface onBack={handleBack} />;
}

export function LiveRun() {
  const navigate = useNavigate();
  const dataMode = useStore((s) => s.dataMode);
  const runView = useStore((s) => s.runView);
  const closeRun = useStore((s) => s.closeRun);

  if (dataMode !== 'live') {
    return <MockRunSimulation />;
  }

  if (runView) {
    const handleBack = () => {
      closeRun();
      void navigate({ to: '/' });
    };
    return <RunSurface onBack={handleBack} />;
  }

  return (
    <div className={styles.emptyContainer}>
      <div className={styles.emptyCard}>
        <div className={styles.iconRow}>
          <span className={styles.emptyIcon}>
            <Icon name="terminal" size={22} />
          </span>
          <h1 className={styles.emptyTitle}>No active run</h1>
        </div>

        <p className={styles.emptyBody}>
          Start a task in the conversation and watch Hachi work here: live sub-agent output, the
          pack, and budget as it happens.
        </p>

        <button
          type="button"
          className={['hachi-open-conversation-btn', styles.chatButton].join(' ')}
          onClick={() => void navigate({ to: '/conversation' })}
        >
          <Icon name="message-square" size={15} />
          Open conversation
        </button>
      </div>
    </div>
  );
}
