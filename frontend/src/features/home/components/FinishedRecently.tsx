// FinishedRecently: the tasks Hachi finished recently, on the Home screen.

import { useStore } from '../../../lib/store/store';
import { fmtUSD } from '../../../lib/ui/format';
import { ListCard } from './ListCard';
import { ListRow } from './ListRow';
import { Section } from './Section';

export function FinishedRecently() {
  const finished = useStore((s) => s.finished);

  return (
    <Section title="Finished recently">
      <ListCard
        items={finished}
        emptyText="Nothing finished yet today."
        renderRow={(f) => (
          <ListRow
            icon="circle-check"
            tone="success"
            title={f.title}
            detail={
              <>
                {f.note} · {f.when}
              </>
            }
            cost={fmtUSD(f.cost)}
          />
        )}
      />
    </Section>
  );
}
