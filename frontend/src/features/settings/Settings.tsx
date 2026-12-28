// Settings shell: /settings
//
// A sectioned settings area: a side menu (vertical rail on desktop, a horizontal
// tab strip on phones and tablets) switches between focused panels. Each section is a
// self-contained component that reads/writes the store and gateway directly, so
// every change saves on its own. There is no page-level "Save".

import { useLocation, useNavigate } from '@tanstack/react-router';
import { useEffect } from 'react';
import { loadConfig } from '../../lib/data/domains/config';
import { Button } from '../../components/ui/Button';
import { useMediaQuery } from '../../lib/hooks/useMediaQuery';
import { useStore } from '../../lib/store/store';
import { SettingsNav, SETTINGS_SECTIONS } from './components/SettingsNav';
import GeneralSection from './components/sections/GeneralSection';
import PermissionsSection from './components/sections/PermissionsSection';
import SpendSection from './components/sections/SpendSection';
import ProviderSettings from './components/ProviderSettings';
import VoiceSettings from './components/VoiceSettings';
import styles from './Settings.module.css';

const VALID_SECTIONS = new Set(SETTINGS_SECTIONS.map((s) => s.key));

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

/** Stands in for a section whose values are in a settings file that can't be read. */
function UnreadableSettings({ problem }: { problem: string }) {
  return (
    <div role="alert" className={styles.problem}>
      <h2 className={styles.problemTitle}>Your settings can&apos;t be shown</h2>
      <p className={styles.problemDetail}>{problem}</p>
      <p>Fix the file, then try again. Hachi didn&apos;t change it.</p>
      <Button variant="secondary" onClick={() => void loadConfig()}>
        Try again
      </Button>
    </div>
  );
}

export function Settings() {
  const isCompact = useMediaQuery('(max-width: 64rem)');
  const navigate = useNavigate();
  const hash = useLocation({ select: (location) => location.hash });
  const section = VALID_SECTIONS.has(hash) ? hash : 'general';
  const problem = useStore((s) => s.settingsProblem);
  const content =
    problem && section !== 'general' ? (
      <UnreadableSettings problem={problem} />
    ) : (
      renderSection(section)
    );

  // Load config from gateway on mount (idempotent; also runs on app boot).
  useEffect(() => {
    void loadConfig();
  }, []);

  function selectSection(key: string) {
    void navigate({ hash: key, replace: true });
  }

  const header = (
    <div className={styles.header}>
      <h1 className={styles.title}>Settings</h1>
    </div>
  );

  if (isCompact) {
    return (
      <div className={styles.mobilePage}>
        {header}
        <div className={['hachi-scroll', styles.mobileScroll].filter(Boolean).join(' ')}>
          <div className={styles.mobileNav}>
            <SettingsNav active={section} onSelect={selectSection} orientation="horizontal" />
          </div>
          <div className={styles.mobileBody}>{content}</div>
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
          <div className={styles.sectionColumn}>{content}</div>
        </div>
      </div>
    </div>
  );
}
