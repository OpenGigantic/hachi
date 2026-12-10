// Settings shell: /settings
//
// A sectioned settings area: a side menu (vertical rail on desktop, a horizontal
// tab strip on mobile) switches between focused panels. Each section is a
// self-contained component that reads/writes the store and gateway directly, so
// every change saves on its own. There is no page-level "Save".

import { useEffect, useState } from 'react';
import { loadConfig } from '../../lib/data/domains/config';
import { useIsMobile } from '../../lib/hooks/useMediaQuery';
import { SettingsNav, SETTINGS_SECTIONS } from './components/SettingsNav';
import GeneralSection from './components/sections/GeneralSection';
import PermissionsSection from './components/sections/PermissionsSection';
import SpendSection from './components/sections/SpendSection';
import ProviderSettings from './components/ProviderSettings';
import VoiceSettings from './components/VoiceSettings';
import styles from './Settings.module.css';

const VALID_SECTIONS = new Set(SETTINGS_SECTIONS.map((s) => s.key));

function initialSection(): string {
  if (typeof window === 'undefined') return 'general';
  const hash = window.location.hash.replace('#', '');
  return VALID_SECTIONS.has(hash) ? hash : 'general';
}

function renderSection(section: string) {
  switch (section) {
    case 'permissions':
      return <PermissionsSection />;
    case 'spend':
      return <SpendSection />;
    case 'models':
      return <ProviderSettings />;
    case 'voice':
      return <VoiceSettings />;
    default:
      return <GeneralSection />;
  }
}

export function Settings() {
  const isMobile = useIsMobile();
  const [section, setSection] = useState<string>(initialSection);

  // Load config from gateway on mount (idempotent; also runs on app boot).
  useEffect(() => {
    void loadConfig();
  }, []);

  function selectSection(key: string) {
    setSection(key);
    if (typeof window !== 'undefined') {
      window.history.replaceState(null, '', `#${key}`);
    }
  }

  const header = (
    <div className={styles.header}>
      <h1 className={styles.title}>Settings</h1>
    </div>
  );

  if (isMobile) {
    return (
      <div className={styles.mobilePage}>
        {header}
        <div className={['hachi-scroll', styles.mobileScroll].filter(Boolean).join(' ')}>
          <div className={styles.mobileNav}>
            <SettingsNav active={section} onSelect={selectSection} orientation="horizontal" />
          </div>
          <div className={styles.mobileBody}>{renderSection(section)}</div>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      {header}
      <div className={styles.body}>
        <aside className={['hachi-scroll', styles.rail].filter(Boolean).join(' ')}>
          <SettingsNav active={section} onSelect={selectSection} orientation="vertical" />
        </aside>
        <div className={['hachi-scroll', styles.content].filter(Boolean).join(' ')}>
          <div className={styles.sectionColumn}>{renderSection(section)}</div>
        </div>
      </div>
    </div>
  );
}
