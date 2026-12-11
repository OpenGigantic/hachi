import { Icon } from '../../../components/icons/Icon';
import type { AuthTarget } from '../../../lib/data/types';
import styles from './TargetList.module.css';

const AUTH_KIND_ICON: Record<AuthTarget['kind'], string> = {
  brain: 'brain',
  config: 'settings',
  skill: 'file-code',
};

interface TargetListProps {
  targets: AuthTarget[];
  selected: string;
  onSelect: (name: string) => void;
}

/** The editable targets, with the selected one marked and a dot on each unsaved one. */
export function TargetList({ targets, selected, onSelect }: TargetListProps) {
  return (
    <div className={styles.card}>
      <div className={styles.heading}>
        <Icon name="folder" size={15} />
        Targets
      </div>

      <div className={styles.rows}>
        {targets.map((t) => {
          const isSelected = t.name === selected;

          return (
            // biome-ignore lint/a11y/useSemanticElements: a native button would bring its own font, alignment, and padding to the row
            <div
              key={t.name}
              className={['hachi-auth-target-row', styles.row].filter(Boolean).join(' ')}
              role="button"
              tabIndex={0}
              aria-current={isSelected ? 'true' : undefined}
              onClick={() => onSelect(t.name)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelect(t.name);
                }
              }}
            >
              <span className={styles.kindIcon}>
                <Icon name={AUTH_KIND_ICON[t.kind] ?? 'file-code'} size={13} />
              </span>
              <span className={styles.name}>{t.name}</span>
              {t.dirty && <span className={styles.dirtyDot} />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
