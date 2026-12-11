// DoingNow: what Hachi is running now, on the Home screen.
// Before your first session it shows the first-run welcome instead.

import { useNavigate } from '@tanstack/react-router';
import { useStore } from '../../../lib/store/store';
import { FirstRunPanel } from './FirstRunPanel';
import { RunCardHome } from './RunCardHome';
import { Section } from './Section';
import styles from './DoingNow.module.css';

export function DoingNow() {
  const navigate = useNavigate();
  const runs = useStore((s) => s.runs);
  const sessions = useStore((s) => s.sessions);
  const startTask = useStore((s) => s.startTask);
  const openRun = useStore((s) => s.openRun);
  const openSetup = useStore((s) => s.openSetup);

  // first-run: no sessions yet
  const isFirstRun = sessions.length === 0;
  const hasDoing = runs.length > 0;

  return (
    <Section title="What Hachi is doing now">
      {hasDoing && (
        <div className={styles.runGrid}>
          {runs.map((r) => (
            <RunCardHome
              key={r.id}
              title={r.title}
              status={r.status}
              progress={r.progress}
              meta={r.meta}
              spent={r.spent}
              budget={r.budget}
              onClick={() => {
                openRun(r.id, 'home');
                navigate({ to: '/run' });
              }}
            />
          ))}
        </div>
      )}

      {!hasDoing && !isFirstRun && (
        <div className={styles.nothingRunning}>Nothing running right now.</div>
      )}

      {/* First-run guidance panel */}
      {!hasDoing && isFirstRun && (
        <FirstRunPanel
          onSetup={openSetup}
          onStart={() => {
            startTask('Give me a quick tour of what you can do');
            navigate({ to: '/conversation' });
          }}
        />
      )}
    </Section>
  );
}
