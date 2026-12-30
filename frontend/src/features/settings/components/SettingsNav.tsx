import { Link } from '@tanstack/react-router';
import { Icon } from '../../../components/icons/Icon';
import { revealTab } from '../../../lib/ui/revealTab';
import { SETTINGS_SECTIONS } from '../../../lib/ui/settingsSections';
import styles from './SettingsNav.module.css';

const GROUPS = [...new Set(SETTINGS_SECTIONS.map((section) => section.group))];

export interface SettingsNavProps {
  /** The address of the section that is open. */
  activePath: string | undefined;
}

/** The way back and the menu of the settings: a column, or a strip on a phone. */
export function SettingsNav({ activePath }: SettingsNavProps) {
  return (
    <div className={styles.menu}>
      <Link to="/" className={`${styles.item} ${styles.back}`}>
        <Icon name="chevron-left" />
        Back to chat
      </Link>
      <nav aria-label="Settings sections" className={`hachi-scroll ${styles.sections}`}>
        {GROUPS.map((group) => (
          <div key={group} className={styles.group}>
            <p className={styles.groupName}>{group}</p>
            {SETTINGS_SECTIONS.filter((section) => section.group === group).map((section) => (
              <Link
                key={section.path}
                ref={section.path === activePath ? revealTab : undefined}
                to={section.path}
                replace
                className={styles.item}
              >
                <span className={styles.icon}>
                  <Icon name={section.icon} />
                </span>
                {section.label}
              </Link>
            ))}
          </div>
        ))}
      </nav>
    </div>
  );
}
