// ============================================================
// GovernanceBar: persistent status strip shown on every route.
// Shows: safety posture · connection status. Today's spend lives in the sidebar's
// budget widget, so the bar doesn't repeat it.
// ============================================================

import { useStore } from '../../lib/store/store';
import type { SafetyLevel } from '../../lib/data/types';
import styles from './GovernanceBar.module.css';

interface PostureMeta {
  label: string;
  dot: string;
  fg: string;
}

function postureMeta(level: SafetyLevel): PostureMeta {
  const map: Record<SafetyLevel, PostureMeta> = {
    guarded: { label: 'guarded', dot: 'var(--hachi-success)', fg: 'var(--hachi-success-fg)' },
    standard: { label: 'standard', dot: 'var(--hachi-trust)', fg: 'var(--hachi-trust)' },
    open: { label: 'open', dot: 'var(--hachi-working)', fg: 'var(--hachi-working-fg)' },
  };
  return map[level] ?? map.standard;
}

export function GovernanceBar() {
  const safety = useStore((s) => s.safety);
  const safetyNotice = useStore((s) => s.safetyNotice);
  const reconnecting = useStore((s) => s.reconnecting);
  const operator = useStore((s) => s.operator);

  const pm = postureMeta(safety);

  return (
    <div
      className="hachi-governance-bar"
      style={{
        flexShrink: 0,
        height: '28px',
        background: 'var(--hachi-canvas)',
        borderTop: '0.5px solid var(--hachi-line)',
        display: 'flex',
        alignItems: 'center',
        gap: '16px',
        padding: '0 16px',
        fontFamily: 'var(--font-mono)',
        fontSize: '12px',
        color: 'var(--hachi-muted)',
        userSelect: 'none',
      }}
    >
      {/* Governance posture */}
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', flexShrink: 0 }}>
        <span
          style={{
            width: '6px',
            height: '6px',
            borderRadius: '50%',
            background: pm.dot,
            flexShrink: 0,
          }}
        />
        <span style={{ color: pm.fg, fontWeight: 500 }}>{pm.label}</span>
      </span>

      {safetyNotice && (
        <span role="status" title={safetyNotice} className={styles.notice}>
          {safetyNotice}
        </span>
      )}

      {operator && (
        <>
          <span
            style={{ width: '1px', height: '12px', background: 'var(--hachi-line)', flexShrink: 0 }}
          />
          <span style={{ color: 'var(--hachi-muted)', flexShrink: 0 }}>operator</span>
        </>
      )}

      <span style={{ flex: 1 }} />

      {/* Connection status */}
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', flexShrink: 0 }}>
        {reconnecting ? (
          <>
            <span
              style={{
                width: '6px',
                height: '6px',
                borderRadius: '50%',
                background: 'var(--hachi-working)',
                flexShrink: 0,
                animation: 'hachi-pulse 1.2s ease-in-out infinite',
              }}
            />
            <span style={{ color: 'var(--hachi-working-fg)' }}>reconnecting</span>
          </>
        ) : (
          <>
            <span
              style={{
                width: '6px',
                height: '6px',
                borderRadius: '50%',
                background: 'var(--hachi-success)',
                flexShrink: 0,
              }}
            />
            <span>connected</span>
          </>
        )}
      </span>
    </div>
  );
}
