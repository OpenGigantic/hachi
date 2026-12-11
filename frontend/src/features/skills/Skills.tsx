// ============================================================
// Skills screen: "The library"   route /skills
// Source: prototype lines 800–844 (markup), 2106–2107 (handlers),
//         2320–2325 (renderVals)
// ============================================================

import { useEffect } from 'react';
import { useStore } from '../../lib/store/store';
import { Icon } from '../../components/icons/Icon';
import { loadSkills, loadKennel } from '../../lib/data/domains/skills';
import { OgExplainer } from '../../components/ui/OgExplainer';
import { KennelCard } from './components/KennelCard';
import { SkillCard } from './components/SkillCard';
import styles from './Skills.module.css';

export function Skills() {
  const skills = useStore((s) => s.skills);
  const kennel = useStore((s) => s.kennel);
  const operator = useStore((s) => s.operator);
  const openKennelBrowse = useStore((s) => s.openKennelBrowse);

  useEffect(() => {
    void loadSkills();
    void loadKennel();
  }, []);

  return (
    <div className={styles.page}>
      {/* ---- top bar ---- */}
      <div className={styles.header}>
        <h1 className={styles.title}>The library</h1>
        <span className={styles.subtitle}>what Hachi can do</span>
        <div className={styles.spacer} />
        {/* Browse the kennel: wired to openKennelBrowse */}
        <button
          type="button"
          className={['hachi-browse-kennel-btn', styles.browseButton].filter(Boolean).join(' ')}
          onClick={openKennelBrowse}
          aria-label="Browse the kennel"
        >
          <Icon name="skills" size={15} />
          Browse the kennel
        </button>
      </div>

      {/* ---- scrollable body ---- */}
      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.content}>
          {/* E6-T1: .og explainer panel (dismissible, localStorage) */}
          <OgExplainer
            headline="What is a .og skill file?"
            body={
              <>
                Skills are stored as <code className={styles.code}>.og</code> (ObjectGraph) files.
                Hachi reads them in three passes (first a short routing index, then summaries, then
                full content only when needed), so it uses far fewer tokens than loading a whole
                document. You can browse, add, and remove skills from the kennel below.
              </>
            }
          />

          {/* ---- Installed section ---- */}
          <section>
            <h2 className={styles.installedHeading}>Installed</h2>

            {skills.length === 0 ? (
              /* empty state */
              <div className={styles.emptyState}>
                <span>No skills installed yet.</span>
                <button
                  type="button"
                  className={['hachi-browse-kennel-btn', styles.emptyBrowseButton]
                    .filter(Boolean)
                    .join(' ')}
                  onClick={openKennelBrowse}
                  style={{ background: 'var(--hachi-brand)' }}
                >
                  Browse the kennel
                </button>
              </div>
            ) : (
              <div className={styles.installedGrid}>
                {skills.map((sk) => (
                  <SkillCard key={sk.id} sk={sk} operator={operator} />
                ))}
              </div>
            )}
          </section>

          {/* Only render "From the kennel" section when there are items */}
          {kennel.length > 0 && (
            <section>
              <h2 className={styles.kennelHeading}>From the kennel</h2>
              <div className={styles.kennelGrid}>
                {kennel.map((k) => (
                  <KennelCard key={k.id} k={k} />
                ))}
              </div>
            </section>
          )}
        </div>
      </div>
    </div>
  );
}
