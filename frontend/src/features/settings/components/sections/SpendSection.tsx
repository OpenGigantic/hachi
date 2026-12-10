// SpendSection: per-task and daily spend caps + today's spend bar + breakdown.
// Caps persist live on commit (Enter / blur) via PUT /config/limits.
// FIX 4: breakdown section fetches /spend and /spend/daily for per-model,
// per-modality, per-session, and cumulative data (C-SPEND).

import { useState, useEffect, useRef, useId } from 'react';
import { useStore } from '../../../../lib/store/store';
import { Icon } from '../../../../components/icons/Icon';
import { setLimitsLive } from '../../../../lib/data/domains/config';
import { PanelHeader } from '../panel';
import { apiGet } from '../../../../lib/data/client';
import { EMPTY_VALUE } from '../../../../lib/ui/format';
import styles from './SpendSection.module.css';
import panelStyles from '../panel.module.css';

// ---- C-SPEND contract shapes (backend may not expose all fields yet) ----

interface CSpendModel {
  model: string;
  cost_usd: number;
  input_tokens?: number;
  output_tokens?: number;
}

interface CSpendModalities {
  text?: number;
  voice?: number;
  [key: string]: number | undefined;
}

interface CSpendSession {
  session_id?: string;
  cost_usd?: number;
  turns?: number;
}

interface FeatureCostEntry {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  call_count: number;
}

interface CSpendResponse {
  // per-model breakdown (C-SPEND)
  models?: CSpendModel[];
  // per-feature breakdown (R10)
  by_feature?: Record<string, FeatureCostEntry>;
  // per-modality breakdown (C-SPEND)
  modalities?: CSpendModalities;
  // per-session
  session?: CSpendSession;
  // cumulative all-time
  cumulative_usd?: number;
  // legacy fields still present (don't break existing loading)
  turns?: unknown[];
  tidies?: unknown[];
}

// ---- SpendCapInput ----

interface SpendCapInputProps {
  label: string;
  value: number;
  onCommit: (v: number) => void;
}

function SpendCapInput({ label, value, onCommit }: SpendCapInputProps) {
  const [editing, setEditing] = useState(false);
  const [localVal, setLocalVal] = useState(String(value.toFixed(2)));
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = useId();
  const errorId = `${inputId}-error`;

  useEffect(() => {
    if (editing) {
      setLocalVal(String(value.toFixed(2)));
      setError(null);
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing, value]);

  function commit() {
    const parsed = parseFloat(localVal);
    if (Number.isNaN(parsed) || parsed <= 0) {
      setError('Enter a number greater than $0');
      return;
    }
    setError(null);
    if (parsed !== value) {
      onCommit(parsed);
    }
    setEditing(false);
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Enter') {
      e.preventDefault();
      commit();
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      setEditing(false);
    }
  }

  return (
    <div className={styles.capField}>
      <label htmlFor={inputId} className={styles.capLabel}>
        {label}
      </label>
      {editing ? (
        <>
          <div className={styles.capInputRow}>
            <span className={styles.currencySign}>$</span>
            <input
              id={inputId}
              ref={inputRef}
              type="number"
              min="0.01"
              step="0.01"
              value={localVal}
              onChange={(e) => setLocalVal(e.target.value)}
              onKeyDown={handleKeyDown}
              onBlur={commit}
              required
              aria-invalid={error != null}
              aria-describedby={error ? errorId : undefined}
              className={[styles.capInput, error ? styles.capInputInvalid : styles.capInputValid]
                .filter(Boolean)
                .join(' ')}
            />
          </div>
          {error && (
            <div id={errorId} role="alert" className={styles.capError}>
              {error}
            </div>
          )}
        </>
      ) : (
        <button
          type="button"
          className={['hachi-spend-cap-display-btn', styles.capDisplay].filter(Boolean).join(' ')}
          id={inputId}
          onClick={() => setEditing(true)}
          title="Click to edit"
          style={{ borderRadius: 10, border: '0.5px solid var(--hachi-line)' }}
        >
          ${value.toFixed(2)}
          <span className={styles.editIcon}>
            <Icon name="pencil" size={13} />
          </span>
        </button>
      )}
    </div>
  );
}

// ---- SpendBreakdown ----

interface SpendBreakdownProps {
  data: CSpendResponse | null;
  loading: boolean;
}

function usd(v: number | undefined): string {
  if (v == null) return EMPTY_VALUE;
  return `$${v.toFixed(4)}`;
}

function tok(v: number | undefined): string {
  if (v == null) return EMPTY_VALUE;
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(v);
}

function SpendBreakdown({ data, loading }: SpendBreakdownProps) {
  if (loading) {
    return <div className={styles.breakdownLoading}>Loading breakdown…</div>;
  }

  const models = Array.isArray(data?.models) ? data.models : [];
  const hasModels = models.length > 0;
  const modalities = data?.modalities ?? null;
  const hasModalities = modalities != null && Object.keys(modalities).length > 0;
  const cumulative = data?.cumulative_usd;
  const hasCumulative = typeof cumulative === 'number';
  const session = data?.session ?? null;
  const hasSession = session != null;

  if (!hasModels && !hasModalities && !hasCumulative && !hasSession) {
    return (
      <div className={styles.breakdownEmpty}>
        No breakdown data yet. Start a conversation to see per-model costs.
      </div>
    );
  }

  return (
    <div className={styles.breakdown}>
      {/* Per-model */}
      {hasModels && (
        <div>
          <div className={styles.modelsHeading}>Per model (today)</div>
          <table className={styles.modelsTable}>
            <thead>
              <tr>
                <th className={styles.modelHeader}>Model</th>
                <th className={styles.modelInHeader}>In</th>
                <th className={styles.modelOutHeader}>Out</th>
                <th className={styles.modelCostHeader}>Cost</th>
              </tr>
            </thead>
            <tbody>
              {models.map((row) => (
                <tr key={row.model} className={styles.bodyRow}>
                  <td className={`${styles.cell} ${styles.modelCell}`}>{row.model}</td>
                  <td className={`${styles.cell} ${styles.countCell}`}>{tok(row.input_tokens)}</td>
                  <td className={`${styles.cell} ${styles.countCell}`}>{tok(row.output_tokens)}</td>
                  <td className={`${styles.cell} ${styles.costCell}`}>{usd(row.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Per-feature (R10) */}
      {data?.by_feature && Object.keys(data.by_feature).length > 0 && (
        <div>
          <div className={styles.featuresHeading}>By feature (this session)</div>
          <table className={styles.featuresTable}>
            <thead>
              <tr>
                <th className={styles.featureHeader}>Feature</th>
                <th className={styles.featureTokensHeader}>Tokens</th>
                <th className={styles.featureCallsHeader}>Calls</th>
                <th className={styles.featureCostHeader}>Cost</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.by_feature).map(([feature, entry]) => (
                <tr key={feature} className={styles.bodyRow}>
                  <td className={`${styles.cell} ${styles.featureCell}`}>{feature}</td>
                  <td className={`${styles.cell} ${styles.countCell}`}>
                    {tok(entry.total_tokens)}
                  </td>
                  <td className={`${styles.cell} ${styles.countCell}`}>{entry.call_count}</td>
                  <td className={`${styles.cell} ${styles.costCell}`}>
                    {usd(entry.estimated_cost_usd)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Per-modality */}
      {hasModalities && (
        <div>
          <div className={styles.modalitiesHeading}>By modality (today)</div>
          <div className={styles.modalityList}>
            {Object.entries(modalities ?? {}).map(
              ([key, val]) =>
                val != null && (
                  <div key={key} className={styles.modalityTile}>
                    <span className={styles.modalityName}>{key}</span>
                    <span className={styles.modalityAmount}>{usd(val)}</span>
                  </div>
                ),
            )}
          </div>
        </div>
      )}

      {/* Session + cumulative */}
      {(hasSession || hasCumulative) && (
        <div className={styles.totalsRow}>
          {hasSession && typeof session.cost_usd === 'number' && (
            <div className={styles.sessionTile}>
              <span className={styles.sessionLabel}>This session</span>
              <span className={styles.sessionAmount}>{usd(session.cost_usd)}</span>
              {typeof session.turns === 'number' && (
                <span className={styles.sessionTurns}>
                  {session.turns} turn{session.turns !== 1 ? 's' : ''}
                </span>
              )}
            </div>
          )}
          {hasCumulative && (
            <div className={styles.allTimeTile}>
              <span className={styles.allTimeLabel}>All time</span>
              <span className={styles.allTimeAmount}>{usd(cumulative)}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ---- Main component ----

export default function SpendSection() {
  const spent = useStore((s) => s.spent);
  const budget = useStore((s) => s.budget);
  const taskCap = useStore((s) => s.taskCap);
  const dailyCap = useStore((s) => s.dailyCap);
  const setTaskCap = useStore((s) => s.setTaskCap);
  const setDailyCap = useStore((s) => s.setDailyCap);
  const showToast = useStore((s) => s.showToast);

  // C-SPEND breakdown data fetched locally (not in store).
  const [breakdownData, setBreakdownData] = useState<CSpendResponse | null>(null);
  const [breakdownLoading, setBreakdownLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setBreakdownLoading(true);
    apiGet<CSpendResponse>('/spend')
      .then((data) => {
        if (!cancelled) setBreakdownData(data ?? null);
      })
      .catch(() => {
        if (!cancelled) setBreakdownData(null);
      })
      .finally(() => {
        if (!cancelled) setBreakdownLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function persistLimits() {
    const s = useStore.getState();
    try {
      await setLimitsLive(s.taskCap, s.dailyCap);
      showToast('Spend limits saved', 'success');
    } catch {
      showToast('Could not save limits. Try again', 'blocked');
    }
  }

  function handleTaskCap(v: number) {
    setTaskCap(v);
    void persistLimits();
  }
  function handleDailyCap(v: number) {
    setDailyCap(v);
    void persistLimits();
  }

  const spentStr = `$${Number(spent).toFixed(2)}`;
  const pct = budget > 0 ? Math.min(100, Math.round((spent / budget) * 100)) : 0;

  return (
    <div className={styles.section}>
      <PanelHeader title="Spend" subtitle="Caps and today's running cost." />

      <div className={panelStyles.card}>
        <div className={styles.limitsHeader}>
          <span className={styles.limitsIcon}>
            <Icon name="dollar" size={18} />
          </span>
          <h3 className={panelStyles.sectionHeading}>Spend &amp; limits</h3>
        </div>

        <div className={styles.capRow}>
          <SpendCapInput label="Per-task cap" value={taskCap} onCommit={handleTaskCap} />
          <SpendCapInput label="Daily cap" value={dailyCap} onCommit={handleDailyCap} />
        </div>

        <div className={styles.todayLabel}>Today, against ${dailyCap.toFixed(2)}</div>
        <div className={styles.meter}>
          <div className={styles.meterFill} style={{ width: `${pct}%` }} />
        </div>
        <div className={styles.costSummary}>
          What's costing money: model calls {spentStr} · tools $0.00
        </div>
      </div>

      {/* C-SPEND breakdown */}
      <div className={panelStyles.card}>
        <div className={styles.breakdownHeader}>
          <span className={styles.breakdownIcon}>
            <Icon name="bar-chart" size={17} />
          </span>
          <h3 className={panelStyles.sectionHeading}>Breakdown</h3>
        </div>
        <SpendBreakdown data={breakdownData} loading={breakdownLoading} />
      </div>
    </div>
  );
}
