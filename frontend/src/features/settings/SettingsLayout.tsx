import { useLocation } from '@tanstack/react-router';
import { type ReactNode, useEffect } from 'react';
import { loadConfig } from '../../lib/data/domains/config';
import { useStore } from '../../lib/store/store';
import { SETTINGS_PAGE_ID, SETTINGS_SECTIONS } from '../../lib/ui/settingsSections';
import { SettingsNav } from './components/SettingsNav';
import { UnreadableSettings } from './components/UnreadableSettings';
import styles from './SettingsLayout.module.css';

export interface SettingsLayoutProps {
  /** The section that the address names. */
  children: ReactNode;
}

/** The settings: a menu of the sections, and the one that is open. Each change saves on its own. */
export function SettingsLayout({ children }: SettingsLayoutProps) {
  const path = useLocation({ select: (location) => location.pathname });
  const problem = useStore((s) => s.settingsProblem);
  const section = SETTINGS_SECTIONS.find((entry) => path.startsWith(entry.path));

  useEffect(() => {
    void loadConfig();
  }, []);

  return (
    <div className={styles.layout}>
      <SettingsNav activePath={section?.path} />
      {/* The key starts each section at its top. */}
      <div
        key={section?.path}
        id={SETTINGS_PAGE_ID}
        tabIndex={-1}
        className={`hachi-scroll ${styles.page}`}
      >
        <div className={styles.column}>
          {problem && section?.needsSettingsFile ? (
            <UnreadableSettings problem={problem} />
          ) : (
            children
          )}
        </div>
      </div>
    </div>
  );
}
