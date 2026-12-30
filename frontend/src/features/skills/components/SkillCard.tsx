// SkillCard: one installed skill in the library.

import { useState, useEffect, useRef } from 'react';
import { useStore } from '../../../lib/store/store';
import { Icon } from '../../../components/icons/Icon';
import type { Skill } from '../../../lib/data/types';
import styles from './SkillCard.module.css';

// ---- local hover-state helpers (not in store) ----------------
export function SkillCard({ sk, operator }: { sk: Skill; operator: boolean }) {
  const removeSkill = useStore((s) => s.removeSkill);
  // The gateway can't remove a skill, so only the demo offers it (BB-1501).
  const canRemove = useStore((s) => s.dataMode !== 'live');
  const [confirmRemove, setConfirmRemove] = useState(false);
  const confirmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    },
    [],
  );
  function handleRemoveClick() {
    if (!confirmRemove) {
      setConfirmRemove(true);
      confirmTimerRef.current = setTimeout(() => setConfirmRemove(false), 4000);
      return;
    }
    if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current);
    setConfirmRemove(false);
    removeSkill(sk.id);
  }

  return (
    <div className={styles.card}>
      {/* header row */}
      <div className={styles.header}>
        <span className={styles.icon}>
          <Icon name={sk.icon} size={18} />
        </span>
        <span className={styles.name}>{sk.name}</span>
        {operator && (
          <button
            type="button"
            className={['hachi-ghost-icon-btn-bg', styles.editButton].filter(Boolean).join(' ')}
            disabled
            aria-disabled="true"
            title="Skill editing is coming soon"
            style={{ background: 'transparent' }}
            aria-label={`Edit ${sk.name} (coming soon)`}
          >
            <Icon name="pencil" size={15} />
          </button>
        )}
      </div>

      {/* description */}
      <div className={styles.description}>{sk.desc}</div>

      {/* usage row */}
      <div className={styles.usage}>
        <span>
          used {sk.uses} · {sk.lastUsed}
        </span>
        {sk.stale && !canRemove && <span>not used in 90 days</span>}
        {sk.stale && canRemove && (
          <button
            type="button"
            className={['hachi-underline-on-hover', styles.removeButton].filter(Boolean).join(' ')}
            onClick={handleRemoveClick}
            onBlur={() => setConfirmRemove(false)}
            onKeyDown={(e) => {
              if (e.key === 'Escape' && confirmRemove) {
                e.stopPropagation();
                setConfirmRemove(false);
              }
            }}
            aria-label={
              confirmRemove
                ? `Confirm remove ${sk.name} skill`
                : `Remove ${sk.name} skill (not used in 90 days)`
            }
            style={{ textDecoration: confirmRemove ? 'underline' : undefined }}
          >
            {confirmRemove ? 'Click again to confirm removal' : 'not used in 90 days. Remove?'}
          </button>
        )}
      </div>
    </div>
  );
}
