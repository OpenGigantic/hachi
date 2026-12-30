// ActivityPanel: what Hachi is doing, beside the conversation. Each section is a plain
// heading over one list, and a section with nothing in it doesn't show.

import { type ReactNode, useState } from 'react';
import { Link, useNavigate } from '@tanstack/react-router';
import { Icon } from '../../components/icons/Icon';
import { RoundIconButton } from '../../components/ui/RoundIconButton';
import { useHachiStatus } from '../../lib/hooks/useHachiStatus';
import { useStore } from '../../lib/store/store';
import { statusMeta } from '../../lib/ui/status';
import { ApprovalItem } from './components/ApprovalItem';
import styles from './ActivityPanel.module.css';

/** How many items each section lists; the rest are a link away. */
const SHOWN = { approvals: 3, runs: 3, routines: 3, finished: 2 };

const STATUS_TEXT = { blocked: 'Needs you', working: 'Working', 'on-watch': 'On watch' };

export interface ActivityPanelProps {
  id: string;
  onAllowOnce: (id: number) => void;
  onAlwaysAllow: (id: number) => void;
  onDecline: (id: number) => void;
  /** Given when the panel fills a phone screen inside ActivitySheet: it adds a close
   * button and sizes its items for a finger. */
  onClose?: () => void;
}

export function ActivityPanel({
  id,
  onAllowOnce,
  onAlwaysAllow,
  onDecline,
  onClose,
}: ActivityPanelProps) {
  const navigate = useNavigate();
  const { state } = useHachiStatus();
  const approvals = useStore((s) => s.approvals);
  const runs = useStore((s) => s.runs);
  const routines = useStore((s) => s.routines);
  const finished = useStore((s) => s.finished);
  const openRun = useStore((s) => s.openRun);
  const setWorkFilter = useStore((s) => s.setWorkFilter);
  const isEmpty = approvals.length + runs.length + routines.length + finished.length === 0;
  const [isScrolled, setIsScrolled] = useState(false);

  function workLink(label: string, filter: string) {
    return (
      <button
        type="button"
        className={styles.link}
        onClick={() => {
          setWorkFilter(filter);
          void navigate({ to: '/work' });
        }}
      >
        {label}
      </button>
    );
  }

  // Inside the sheet's dialog the panel is no landmark of its own; the dialog has its name.
  const Root = onClose ? 'div' : 'aside';

  return (
    <Root
      id={onClose ? undefined : id}
      aria-labelledby={onClose ? undefined : `${id}-title`}
      className={onClose ? [styles.panel, styles.sheet].join(' ') : styles.panel}
    >
      <div className={styles.head} data-scrolled={onClose && isScrolled ? 'true' : undefined}>
        <h2 id={`${id}-title`} className={styles.title}>
          Activity
        </h2>
        <span className={styles.status}>
          <span
            className={styles.statusDot}
            style={{ background: statusMeta(state).dot }}
            aria-hidden="true"
          />
          {STATUS_TEXT[state]}
        </span>
        {onClose && (
          <span className={styles.close}>
            <RoundIconButton icon="x" label="Close activity" onClick={onClose} />
          </span>
        )}
      </div>

      <div
        className={styles.body}
        onScroll={onClose ? (e) => setIsScrolled(e.currentTarget.scrollTop > 0) : undefined}
      >
        {isEmpty && (
          <p className={styles.empty}>
            Nothing yet. What Hachi works on, watches and finishes shows up here.
          </p>
        )}

        {approvals.length > 0 && (
          <PanelSection
            id={`${id}-needs`}
            title={
              <>
                Needs you <span className={styles.count}>{approvals.length}</span>
              </>
            }
            action={
              approvals.length > SHOWN.approvals && (
                <Link to="/approvals" className={styles.link}>
                  See all
                </Link>
              )
            }
          >
            {approvals.slice(0, SHOWN.approvals).map((a) => (
              <ApprovalItem
                key={a.id}
                approval={a}
                onAllowOnce={() => onAllowOnce(a.id)}
                onAlwaysAllow={() => onAlwaysAllow(a.id)}
                onDecline={() => onDecline(a.id)}
                isTouch={Boolean(onClose)}
              />
            ))}
          </PanelSection>
        )}

        {runs.length > 0 && (
          <PanelSection
            id={`${id}-doing`}
            title="Doing now"
            action={runs.length > SHOWN.runs && workLink('See all', 'active')}
          >
            {runs.slice(0, SHOWN.runs).map((r) => {
              const pct = Math.round(r.progress * 100);
              return (
                <button
                  key={r.id}
                  type="button"
                  className={styles.run}
                  onClick={() => {
                    openRun(r.id, 'conversation');
                    void navigate({ to: '/run' });
                  }}
                >
                  <span className={styles.runTop}>
                    <span className={styles.truncate}>{r.title}</span>
                    <span className={styles.percent} style={{ color: statusMeta(r.status).fg }}>
                      {pct}%
                    </span>
                  </span>
                  <span className={styles.track} aria-hidden="true">
                    <span
                      className={styles.fill}
                      style={{ width: `${pct}%`, background: statusMeta(r.status).dot }}
                    />
                  </span>
                  {r.meta && <span className={styles.meta}>{r.meta}</span>}
                </button>
              );
            })}
          </PanelSection>
        )}

        {routines.length > 0 && (
          <PanelSection id={`${id}-watch`} title="On watch" action={workLink('Manage', 'routines')}>
            <ul className={styles.list}>
              {routines.slice(0, SHOWN.routines).map((r) => (
                <li key={r.id} className={styles.row}>
                  <span className={styles.truncate}>{r.title}</span>
                  <span className={styles.rowMeta}>{r.paused ? 'paused' : r.next}</span>
                </li>
              ))}
            </ul>
          </PanelSection>
        )}

        {finished.length > 0 && (
          <PanelSection
            id={`${id}-done`}
            title="Finished recently"
            action={workLink('See all', 'history')}
          >
            <ul className={styles.list}>
              {finished.slice(0, SHOWN.finished).map((f) => (
                <li key={f.id} className={styles.row}>
                  <span className={styles.done} aria-hidden="true">
                    <Icon name="check" size={14} />
                  </span>
                  <span className={styles.truncate}>{f.title}</span>
                  <span className={styles.rowMeta}>{f.when}</span>
                </li>
              ))}
            </ul>
          </PanelSection>
        )}
      </div>
    </Root>
  );
}

interface PanelSectionProps {
  id: string;
  title: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}

/** One section of the panel: its heading, an optional link beside it, and its items. */
function PanelSection({ id, title, action, children }: PanelSectionProps) {
  return (
    <section className={styles.section} aria-labelledby={id}>
      <div className={styles.sectionHead}>
        <h3 id={id} className={styles.sectionTitle}>
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}
