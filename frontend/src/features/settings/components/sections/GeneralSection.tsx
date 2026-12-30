// GeneralSection: Mode (operator) + Appearance & account (theme, re-run setup).
// Carried over from the previous single-scroll Settings page; behavior is
// unchanged, just grouped under the "General" panel.

import { useState, useEffect, useId } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useStore } from '../../../../lib/store/store';
import { Icon } from '../../../../components/icons/Icon';
import { SegmentedControl } from '../../../../components/ui/SegmentedControl';
import { Switch } from '../../../../components/ui/Switch';
import type { Theme } from '../../../../lib/ui/theme';
import { setTierLive, type WizardTier } from '../../../../lib/data/domains/setup';
import { PanelHeader } from '../panel';
import styles from './GeneralSection.module.css';
import panelStyles from '../panel.module.css';

const TIER_OPTIONS: { k: WizardTier; name: string; desc: string }[] = [
  { k: 'lightning', name: 'Lightning', desc: 'The shortest setup: provider and safety.' },
  {
    k: 'recommended',
    name: 'Recommended',
    desc: 'Provider, safety, and memory.',
  },
  { k: 'enhanced', name: 'Enhanced', desc: 'Also integrations, such as Google and Slack.' },
  { k: 'power', name: 'Power', desc: 'Every step, including the advanced controls.' },
];

const THEME_OPTIONS: { value: Theme; label: string }[] = [
  { value: 'dark', label: 'Dark' },
  { value: 'light', label: 'Light' },
  { value: 'auto', label: 'Same as system' },
];

function SetupButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      className={['hachi-setup-btn', styles.setupButton].filter(Boolean).join(' ')}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

export default function GeneralSection() {
  const navigate = useNavigate();
  const operator = useStore((s) => s.operator);
  const operatorId = useId();
  const toggleOperator = useStore((s) => s.toggleOperator);
  const theme = useStore((s) => s.theme);
  const setTheme = useStore((s) => s.setTheme);
  const openSetup = useStore((s) => s.openSetup);
  const tier = useStore((s) => s.setup.tier);

  // Pin the chosen tier locally so a concurrent loadSetup re-hydration can't
  // briefly revert the selection while the apply round-trip is in flight.
  const [pendingTier, setPendingTier] = useState<WizardTier | null>(null);
  // Keyboard cursor: set on arrow-key navigation, cleared on commit or blur-out.
  const [highlighted, setHighlighted] = useState<WizardTier | null>(null);
  useEffect(() => {
    if (pendingTier !== null && tier === pendingTier) setPendingTier(null);
  }, [tier, pendingTier]);
  const effectiveTier = pendingTier ?? tier;
  function handleSetTier(t: WizardTier) {
    setPendingTier(t);
    void setTierLive(t);
  }

  return (
    <div className={styles.section}>
      <PanelHeader title="General" subtitle="How Hachi looks and behaves day to day." />

      {/* Mode */}
      <div className={panelStyles.card}>
        <h3 className={styles.modeHeading}>Task details</h3>
        <div className={styles.modeRow}>
          <span className={styles.modeIcon}>
            <Icon name="cpu" size={17} />
          </span>
          <div className={styles.modeText}>
            <label className={styles.modeLabel} htmlFor={operatorId}>
              Operator view
            </label>
            <div className={styles.modeDescription}>
              Show tool signatures and advanced controls, and expand action cards by default.
            </div>
          </div>
          <Switch id={operatorId} checked={operator} onChange={toggleOperator} />
        </div>
      </div>

      {/* Setup tier */}
      <div className={panelStyles.card}>
        <h3 className={styles.tierHeading}>Setup tier</h3>
        <div className={styles.tierIntro}>
          Which steps your setup covers. A tier turns nothing on or off: every one has memory,
          integrations, and the advanced controls. This is separate from the safety leash in
          Permissions.
        </div>
        <div
          role="radiogroup"
          aria-label="Setup tier"
          className={styles.tierOptions}
          onKeyDown={(e) => {
            const ARROW = new Set([
              'ArrowDown',
              'ArrowUp',
              'ArrowRight',
              'ArrowLeft',
              'Home',
              'End',
            ]);
            if (ARROW.has(e.key)) {
              e.preventDefault();
              const current = highlighted ?? effectiveTier;
              const idx = TIER_OPTIONS.findIndex((opt) => opt.k === current);
              let nextIdx: number;
              if (e.key === 'Home') nextIdx = 0;
              else if (e.key === 'End') nextIdx = TIER_OPTIONS.length - 1;
              else {
                const dir = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : -1;
                nextIdx = (idx + dir + TIER_OPTIONS.length) % TIER_OPTIONS.length;
              }
              const next = TIER_OPTIONS[nextIdx];
              const container = e.currentTarget;
              setHighlighted(next.k);
              requestAnimationFrame(() => {
                (
                  container?.querySelector(`[data-tier="${next.k}"]`) as HTMLElement | null
                )?.focus();
              });
            } else if ((e.key === 'Enter' || e.key === ' ') && highlighted !== null) {
              e.preventDefault();
              handleSetTier(highlighted);
              setHighlighted(null);
            }
          }}
          onBlur={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
              setHighlighted(null);
            }
          }}
        >
          {TIER_OPTIONS.map((opt) => {
            const committed = effectiveTier === opt.k;
            const isFocused = highlighted === opt.k;
            return (
              // biome-ignore lint/a11y/useSemanticElements: a button with role radio gives the roving focus and arrow keys the group handles; a native radio would change the markup and styling
              <button
                type="button"
                key={opt.k}
                data-tier={opt.k}
                role="radio"
                aria-checked={committed}
                tabIndex={highlighted !== null ? (isFocused ? 0 : -1) : committed ? 0 : -1}
                onClick={() => {
                  handleSetTier(opt.k);
                  setHighlighted(null);
                }}
                className={[
                  styles.tierOption,
                  committed ? styles.tierOptionSelected : styles.tierOptionUnselected,
                ]
                  .filter(Boolean)
                  .join(' ')}
                style={{
                  background: committed
                    ? 'var(--hachi-trust-tint)'
                    : isFocused
                      ? 'var(--hachi-cream)'
                      : 'var(--hachi-canvas)',
                }}
              >
                <span
                  aria-hidden="true"
                  className={[styles.radio, committed ? styles.radioOn : styles.radioOff]
                    .filter(Boolean)
                    .join(' ')}
                  style={{
                    borderRadius: '50%',
                    border: `2px solid ${committed ? 'var(--hachi-trust)' : 'var(--hachi-line)'}`,
                  }}
                />
                <div className={styles.tierText}>
                  <div className={styles.tierName}>{opt.name}</div>
                  <div className={styles.tierDescription}>{opt.desc}</div>
                </div>
              </button>
            );
          })}
        </div>
        {(effectiveTier === 'enhanced' || effectiveTier === 'power') && (
          <button
            type="button"
            onClick={() => void navigate({ to: '/integrations' })}
            className={styles.integrationsLink}
          >
            <Icon name="plug" size={15} />
            Connect Google, Slack and more in Integrations →
          </button>
        )}
      </div>

      {/* Appearance & account */}
      <div className={panelStyles.card}>
        <h3 className={styles.appearanceHeading}>Appearance &amp; account</h3>

        <div className={styles.themeRow}>
          <span className={styles.themeIcon}>
            <Icon name="moon" size={17} />
          </span>
          <span className={styles.themeLabel}>Theme</span>
          <SegmentedControl
            label="Theme"
            options={THEME_OPTIONS}
            value={theme}
            onChange={setTheme}
          />
        </div>

        <div className={styles.setupRow}>
          <span className={styles.setupIcon}>
            <Icon name="sparkles" size={17} />
          </span>
          <div className={styles.setupLabel}>Re-run the setup wizard</div>
          <SetupButton onClick={openSetup}>Run setup</SetupButton>
        </div>
      </div>
    </div>
  );
}
