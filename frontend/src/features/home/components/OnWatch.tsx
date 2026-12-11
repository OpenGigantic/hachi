// OnWatch: the routines Hachi runs on a schedule, on the Home screen, with a link to manage them on Work.

import { useNavigate } from '@tanstack/react-router';
import { useStore } from '../../../lib/store/store';
import { fmtUSD } from '../../../lib/ui/format';
import { ListCard } from './ListCard';
import { ListRow } from './ListRow';
import { Section } from './Section';
import styles from './OnWatch.module.css';

export function OnWatch() {
  const navigate = useNavigate();
  const routines = useStore((s) => s.routines);

  return (
    <Section title="On watch">
      <ListCard
        items={routines}
        emptyText="No routines on watch yet."
        renderRow={(w) => (
          <ListRow
            icon="repeat"
            tone="trust"
            title={w.title}
            detail={
              <>
                {w.schedule} · next {w.next}
              </>
            }
            cost={<>{fmtUSD(w.cost)}/run</>}
          />
        )}
        footer={
          <button
            type="button"
            className={['hachi-ghost-icon-btn-bg', styles.manageButton].filter(Boolean).join(' ')}
            onClick={() => navigate({ to: '/work' })}
          >
            Manage routines →
          </button>
        }
      />
    </Section>
  );
}
