// SpendSection: per-task and daily spend caps + today's spend bar + breakdown.
// Caps persist live on commit (Enter / blur) via PUT /config/limits.
// FIX 4: breakdown section fetches /spend and /spend/daily for per-model,
// per-modality, per-session, and cumulative data (C-SPEND).

import { useState, useEffect, useRef, useId } from 'react';
import { useStore } from '../../../../lib/store/store';
import { Icon } from '../../../../components/icons/Icon';
import { setSpendCapLive } from '../../../../lib/data/domains/config';
import { PageHeader } from '../../../../components/ui/PageHeader';
import { apiGet } from '../../../../lib/data/client';
import { describeOtherCaps, type SpendCap } from '../../../../lib/data/spendCap';
import {
  EMPTY_VALUE,
  fmtDailyCap,
  fmtUSD,
  TODAY_SPEND_NOT_LOADED,
} from '../../../../lib/ui/format';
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
  // everything spent today
  cumulative_usd?: number;
  // legacy fields still present (don't break existing loading)
  turns?: unknown[];
  tidies?: unknown[];
}

// ---- SpendCapInput ----

interface SpendCapInputProps {
  label: string;
  value: SpendCap;
  /** The environment variable that sets the cap, when the settings have none. */
  variable: string | undefined;
  /** Called with the new cap, or with null to remove it. */
  onCommit: (v: number | null) => void;
}

/** The cap as editable text. It is exact, so opening and leaving the field changes nothing. */
function capInputText(value: SpendCap): string {
  if (value == null) return '';
  const cents = value.toFixed(2);
  return Number(cents) === value ? cents : String(value);
}

function capDisplayText(value: SpendCap): string {
  if (value === undefined) return 'Not loaded';
  return value === null ? 'No cap' : `$${capInputText(value)}`;
}

function SpendCapInput({ label, value, variable, onCommit }: SpendCapInputProps) {
  const [editing, setEditing] = useState(false);
  const [localVal, setLocalVal] = useState(capInputText(value));
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const displayRef = useRef<HTMLButtonElement>(null);
  const inputId = useId();
  const labelId = `${inputId}-label`;
  const errorId = `${inputId}-error`;

  useEffect(() => {
    if (editing) {
      setLocalVal(capInputText(value));
      setError(null);
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing, value]);

  function removeCap() {
    // The Remove button goes away with the cap, so move focus to the value first.
    displayRef.current?.focus();
    onCommit(null);
  }

  function commit() {
    if (localVal === capInputText(value)) {
      setEditing(false);
      return;
    }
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
      <label id={labelId} htmlFor={inputId} className={styles.capLabel}>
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
        <div className={styles.capInputRow}>
          <button
            type="button"
            ref={displayRef}
            className={['hachi-spend-cap-display-btn', styles.capDisplay].filter(Boolean).join(' ')}
            id={inputId}
            aria-labelledby={`${labelId} ${inputId}`}
            onClick={() => setEditing(true)}
            disabled={value === undefined}
            title={value === undefined ? undefined : 'Click to edit'}
          >
            {capDisplayText(value)}
            {value !== undefined && (
              <span className={styles.editIcon}>
                <Icon name="pencil" size={13} />
              </span>
            )}
          </button>
          {value != null && !variable && (
            <button
              type="button"
              className={styles.removeCap}
              onClick={removeCap}
              aria-label={`Remove ${label.toLowerCase()}`}
            >
              Remove
            </button>
          )}
        </div>
      )}
      {value != null && variable && (
        <div className={styles.capSource}>
          Set by the environment variable {variable}, so it can't be removed here. A cap that you
          enter here goes before it.
        </div>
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

  // Without an open conversation, the gateway puts today's total in a row of this name.
  const models = (data?.models ?? []).filter((row) => row.model !== 'durable-ledger');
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
          <div className={styles.modelsHeading}>Per model (latest conversation)</div>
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
          <div className={styles.featuresHeading}>By feature (latest conversation)</div>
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
          <div className={styles.modalitiesHeading}>By modality</div>
          <div className={styles.modalityList}>
            {Object.entries(modalities ?? {}).map(
              ([key, val]) =>
                val != null && (
                  <div key={key} className={styles.modalityTile}>
                    <span className={styles.modalityName}>
                      {key === 'text' ? 'Text (latest conversation)' : `${key} (today)`}
                    </span>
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
              <span className={styles.sessionLabel}>Latest conversation</span>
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
              <span className={styles.allTimeLabel}>Today</span>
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
  const taskCap = useStore((s) => s.taskCap);
  const dailyCap = useStore((s) => s.dailyCap);
  const today = useStore((s) => s.dailySpend);
  const otherCaps = today ? describeOtherCaps(today) : [];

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

  const isTodayLoaded = spent !== undefined && dailyCap !== undefined;

  return (
    <div className={styles.section}>
      <PageHeader title="Spending" intro="Caps and today's running cost." />

      <div className={panelStyles.card}>
        <div className={styles.limitsHeader}>
          <span className={styles.limitsIcon}>
            <Icon name="dollar" size={18} />
          </span>
          <h2 className={panelStyles.sectionHeading}>Spend &amp; limits</h2>
        </div>

        <div className={styles.capRow}>
          <SpendCapInput
            label="Per-task cap"
            value={taskCap}
            variable={today?.cap_variables.max_turn_cost_usd}
            onCommit={(usd) => void setSpendCapLive('taskCap', usd)}
          />
          <SpendCapInput
            label="Daily cap"
            value={dailyCap}
            variable={today?.cap_variables.max_daily_cost_usd}
            onCommit={(usd) => void setSpendCapLive('dailyCap', usd)}
          />
        </div>

        {today?.caps_notice && (
          <div role="alert" className={styles.capError}>
            {today.caps_notice}
          </div>
        )}
        <div className={styles.capHint}>
          {otherCaps.length > 0 && <p>Also in force: {otherCaps.join(', ')}.</p>}
          <p>
            A change counts for new conversations. An open one keeps the caps that it started with.
          </p>
        </div>

        <div className={styles.todayLabel}>
          {isTodayLoaded ? `${fmtUSD(spent)} ${fmtDailyCap(dailyCap)}` : TODAY_SPEND_NOT_LOADED}
        </div>
        {isTodayLoaded && dailyCap !== null && (
          <div className={styles.meter}>
            <div
              className={styles.meterFill}
              style={{ width: `${Math.min(100, Math.round((spent / dailyCap) * 100))}%` }}
            />
          </div>
        )}
        {spent !== undefined && (
          <div className={styles.costSummary}>
            What's costing money: model calls {fmtUSD(spent)} · tools $0.00
          </div>
        )}
      </div>

      {/* C-SPEND breakdown */}
      <div className={panelStyles.card}>
        <div className={styles.breakdownHeader}>
          <span className={styles.breakdownIcon}>
            <Icon name="bar-chart" size={17} />
          </span>
          <h2 className={panelStyles.sectionHeading}>Breakdown</h2>
        </div>
        <SpendBreakdown data={breakdownData} loading={breakdownLoading} />
      </div>
    </div>
  );
}
