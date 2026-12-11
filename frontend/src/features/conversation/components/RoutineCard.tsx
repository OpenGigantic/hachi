// RoutineCard: the "create a recurring routine" proposal card rendered
// under a Hachi message.

import React from 'react';
import { useStore } from '../../../lib/store/store';
import { Icon } from '../../../components/icons/Icon';
import type { ChatMessage } from '../../../lib/data/types';
import { fmtUSD } from '../../../lib/ui/format';
import styles from './RoutineCard.module.css';

interface RoutineCardProps {
  routine: NonNullable<ChatMessage['routine']>;
  msgId: number;
}

export const RoutineCard = React.memo(function RoutineCard({ routine, msgId }: RoutineCardProps) {
  const dryRunRoutine = useStore((s) => s.dryRunRoutine);
  const createRoutine = useStore((s) => s.createRoutine);

  const steps = routine.steps ?? [];
  const needs = routine.needs ?? [];
  const created = !!routine.created;
  const notCreated = !created;

  return (
    <div className={styles.card}>
      {/* title row */}
      <div className={styles.titleRow}>
        <span className={styles.titleIcon}>
          <Icon name="repeat" size={18} />
        </span>
        <span className={styles.title}>{routine.title}</span>
      </div>

      {/* trigger */}
      {routine.trigger && (
        <div className={styles.trigger}>
          <Icon name="calendar" size={14} />
          {routine.trigger}
        </div>
      )}

      {/* steps */}
      {steps.length > 0 && (
        <div>
          <div className={styles.stepsLabel}>Steps</div>
          {steps.map((step, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: steps can repeat and the list never reorders
            <div key={i} className={styles.step}>
              <span className={styles.stepDot} />
              {step}
            </div>
          ))}
        </div>
      )}

      {/* footer: needs + cost */}
      <div className={styles.footer}>
        <div className={styles.needs}>
          {needs.map((need, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: needs can repeat and the list never reorders
            <span key={i} className={styles.need}>
              <Icon name="leash" size={12} />
              {need}
            </span>
          ))}
        </div>
        {typeof routine.costPerRun === 'number' && (
          <span className={styles.costPerRun}>{fmtUSD(routine.costPerRun)}/run</span>
        )}
      </div>

      {/* actions (not yet created) */}
      {notCreated && (
        <div className={styles.actions}>
          <button
            type="button"
            className={['hachi-cancel-btn', styles.dryRunButton].filter(Boolean).join(' ')}
            onClick={() => dryRunRoutine(msgId)}
            style={{ background: 'transparent' }}
          >
            <Icon name="play" size={14} />
            Try once (dry run)
          </button>
          <button
            type="button"
            className={['hachi-mcp-submit-btn', styles.createButton].filter(Boolean).join(' ')}
            onClick={() => createRoutine(msgId)}
            style={{
              background: 'var(--hachi-brand-hover)',
              color: 'var(--hachi-canvas)',
              cursor: 'pointer',
            }}
          >
            Create routine
          </button>
        </div>
      )}

      {/* created confirmation */}
      {created && (
        <div className={styles.createdNotice}>
          <Icon name="check" size={15} />
          On watch. Runs weekdays at 8:00
        </div>
      )}
    </div>
  );
});
