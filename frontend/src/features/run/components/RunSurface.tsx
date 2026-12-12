import { memo } from 'react';
import { LeashPrompt } from '../../../components/brand/LeashPrompt';
import { Icon } from '../../../components/icons/Icon';
import { Terminal } from '../../../components/ui/Terminal';
import { useFocusTrap } from '../../../lib/hooks/useFocusTrap';
import { useStore } from '../../../lib/store/store';
import { fmtUSD } from '../../../lib/ui/format';
import { statusMeta } from '../../../lib/ui/status';
import styles from './RunSurface.module.css';

function stepMeta(state: string): { icon: string; color: string } {
  const map: Record<string, { icon: string; color: string }> = {
    done: { icon: 'circle-check', color: 'var(--hachi-success)' },
    working: { icon: 'play', color: 'var(--hachi-working)' },
    failed: { icon: 'circle-alert', color: 'var(--hachi-danger)' },
    pending: { icon: 'minus', color: 'var(--hachi-muted)' },
  };
  return map[state] ?? map.pending;
}

function packMeta(status: string): { dot: string; text: string; fg: string } {
  if (status === 'done') {
    return { dot: 'var(--hachi-success)', text: 'done', fg: 'var(--hachi-success-fg)' };
  }
  if (status === 'working') {
    return { dot: 'var(--hachi-working)', text: 'on it', fg: 'var(--hachi-working-fg)' };
  }
  return { dot: 'var(--hachi-line)', text: 'queued', fg: 'var(--hachi-muted)' };
}

const RunOutputTerminal = memo(function RunOutputTerminal() {
  const runLines = useStore((s) => s.runLines);
  const runDone = useStore((s) => s.runDone);
  return (
    <Terminal lines={runLines} prompt="" streaming={!runDone} style={{ height: '100%', flex: 1 }} />
  );
});

export interface RunSurfaceProps {
  /** Called by the back-button click handler */
  onBack: () => void;
}

export function RunSurface({ onBack }: RunSurfaceProps) {
  const runView = useStore((s) => s.runView);
  const runDone = useStore((s) => s.runDone);
  const runLeash = useStore((s) => s.runLeash);
  const runSpent = useStore((s) => s.runSpent);
  const runPack = useStore((s) => s.runPack);
  const runSteps = useStore((s) => s.runSteps);

  const stopRun = useStore((s) => s.stopRun);
  const runAllowLeash = useStore((s) => s.runAllowLeash);
  const runAlwaysAllow = useStore((s) => s.runAlwaysAllow);
  const runDenyLeash = useStore((s) => s.runDenyLeash);

  const runPhase: 'working' | 'done' | 'blocked' = runDone
    ? 'done'
    : runLeash
      ? 'blocked'
      : 'working';

  const rsm = statusMeta(runPhase);

  const statusText = runDone
    ? 'Hachi is resting'
    : runLeash
      ? 'Hachi is blocked and needs you'
      : 'Hachi is working';

  const spentStr = fmtUSD(runSpent);
  const budgetStr = fmtUSD(runView?.budget ?? 1.0);
  const canStop = !runDone && !runLeash;

  const onit = runPack.filter((p) => p.status === 'working').length;
  const packLabel = runDone
    ? `${runPack.length} rested`
    : onit > 0
      ? `${onit} on it`
      : 'spinning up';

  const title = runView?.title ?? 'Live run';

  const steps = runSteps.map((stp) => {
    const mm = stepMeta(stp.state);
    return {
      label: stp.label,
      icon: mm.icon,
      color: mm.color,
      textColor: stp.state === 'pending' ? 'var(--hachi-muted)' : 'var(--hachi-ink)',
    };
  });

  const pack = runPack.map((p) => {
    const m = packMeta(p.status);
    return {
      id: p.id,
      name: p.name,
      task: p.task,
      dot: m.dot,
      statusText: m.text,
      statusFg: m.fg,
      tokens: (p.tokens ?? 0).toLocaleString(),
      hasTokens: (p.tokens ?? 0) > 0,
    };
  });

  const hasLeash = !!runLeash;
  const leashTrapRef = useFocusTrap<HTMLDivElement>(hasLeash);
  const hasPlan = steps.length > 0;

  return (
    <div className={styles.page}>
      <div className={['hachi-run-header', styles.header].join(' ')}>
        <button
          type="button"
          className={['hachi-ghost-icon-btn-bg', styles.backButton].join(' ')}
          onClick={onBack}
          aria-label="Back"
        >
          <Icon name="chevron-left" size={18} />
        </button>

        <h1 className={styles.title}>{title}</h1>

        <span className={styles.pill} style={{ background: rsm.bg, color: rsm.fg }}>
          <span className={styles.pillDot} style={{ background: rsm.dot }} />
          {rsm.text}
        </span>

        <div className={styles.statusText}>
          <span>{statusText}</span>
        </div>

        <div className={styles.spacer} />

        <span className={styles.budget}>
          spent {spentStr} of {budgetStr}
        </span>

        {canStop && (
          <button
            type="button"
            className={['hachi-stop-run-btn', styles.stopButton].join(' ')}
            onClick={stopRun}
          >
            <Icon name="stop" size={15} />
            Stop
          </button>
        )}
      </div>

      <div className={['hachi-run-body', styles.body].join(' ')}>
        <div className={['hachi-scroll', 'hachi-run-left', styles.leftPanel].join(' ')}>
          {hasPlan && (
            <div>
              <div className={styles.sectionLabel}>Plan</div>
              <div className={styles.stepList}>
                {steps.map((stp) => (
                  <div key={stp.label} className={styles.stepRow}>
                    <span className={styles.stepIcon} style={{ color: stp.color }}>
                      <Icon name={stp.icon} size={16} />
                    </span>
                    <span className={styles.stepLabel} style={{ color: stp.textColor }}>
                      {stp.label}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div>
            <div className={styles.packHeader}>
              <span className={styles.packHeaderIcon}>
                <Icon name="paw" size={15} />
              </span>
              <span className={styles.packHeaderLabel}>The pack · {packLabel}</span>
            </div>

            <div className={styles.packList}>
              {pack.map((p) => (
                <div key={p.id} className={styles.packCard}>
                  <span className={styles.packDot} style={{ background: p.dot }} />
                  <div className={styles.packMain}>
                    <div className={styles.packNameRow}>
                      <span className={styles.packName}>{p.name}</span>
                      {p.hasTokens && <span className={styles.packTokens}>{p.tokens} tok</span>}
                    </div>
                    <div className={styles.packTask}>{p.task}</div>
                  </div>
                  <span className={styles.packStatus} style={{ color: p.statusFg }}>
                    {p.statusText}
                  </span>
                </div>
              ))}
            </div>

            <div className={styles.disclaimer}>
              <Icon name="shield" size={13} />
              <span>Sub-agents share your leash. They ask before anything risky too.</span>
            </div>
          </div>
        </div>

        <div className={styles.rightPanel}>
          <div className={styles.outputHeader}>
            <span className={styles.outputHeaderIcon}>
              <Icon name="terminal" size={15} />
            </span>
            <span className={styles.outputHeaderLabel}>Live output</span>
          </div>

          <div className={['hachi-run-output', styles.outputWrapper].join(' ')}>
            <RunOutputTerminal />
          </div>

          {hasLeash && runLeash && (
            <div
              ref={leashTrapRef}
              role="alertdialog"
              aria-modal="true"
              aria-label={runLeash.request}
              className={styles.leashOverlay}
            >
              <div className={styles.leashPrompt}>
                <LeashPrompt
                  request={runLeash.request}
                  action={runLeash.action}
                  why={runLeash.why}
                  onAllowOnce={runAllowLeash}
                  onAlwaysAllow={runAlwaysAllow}
                  onDecline={runDenyLeash}
                />
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
