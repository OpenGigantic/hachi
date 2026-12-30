import type { SpendCap } from '../../lib/data/spendCap';
import { fmtDailyCap, fmtUSD, TODAY_SPEND_NOT_LOADED } from '../../lib/ui/format';
import { HachiMark } from '../brand/HachiMark';

export interface BudgetWidgetProps {
  spent: number | undefined;
  budget: SpendCap;
  onClick: () => void;
}

function BudgetBar({ spent, cap }: { spent: number; cap: number }) {
  const pct = Math.min(100, (spent / cap) * 100);
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
      aria-label={`Budget used: ${fmtUSD(spent)} of ${fmtUSD(cap)}`}
      style={{
        height: '4px',
        borderRadius: '999px',
        background: 'var(--hachi-line)',
        overflow: 'hidden',
      }}
    >
      <div
        style={{
          width: `${pct}%`,
          height: '100%',
          background: 'var(--hachi-trust)',
          borderRadius: '999px',
          transition: 'width var(--dur-slow) var(--ease)',
        }}
      />
    </div>
  );
}

export function BudgetWidget({ spent, budget, onClick }: BudgetWidgetProps) {
  const isLoaded = spent !== undefined && budget !== undefined;
  let label = TODAY_SPEND_NOT_LOADED;
  if (isLoaded) {
    label =
      budget === null
        ? `Today's spend: ${fmtUSD(spent)}, no daily cap`
        : `Today's budget: ${fmtUSD(spent)} spent of ${fmtUSD(budget)}`;
  }

  return (
    <button
      type="button"
      className="hachi-budget-widget"
      onClick={onClick}
      aria-label={label}
      style={{
        textAlign: 'left',
        background: 'var(--hachi-cream)',
        borderRadius: '10px',
        padding: '12px 14px',
        cursor: 'pointer',
        font: 'inherit',
        width: '100%',
        transition: 'border-color var(--dur) var(--ease)',
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'baseline',
          gap: '6px',
          marginBottom: '8px',
        }}
      >
        {isLoaded && (
          <span
            style={{
              fontFamily: 'var(--font-display)',
              fontWeight: '500',
              fontSize: '22px',
              color: 'var(--hachi-ink)',
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            {fmtUSD(spent)}
          </span>
        )}
        <span style={{ fontSize: '13px', color: 'var(--hachi-muted)' }}>
          {isLoaded ? fmtDailyCap(budget) : TODAY_SPEND_NOT_LOADED}
        </span>
      </div>
      {isLoaded && budget !== null && <BudgetBar spent={spent} cap={budget} />}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '7px',
          marginTop: '10px',
          fontSize: '13px',
          color: 'var(--hachi-muted)',
        }}
      >
        <HachiMark size={15} variant="knockout" />
        you hold the leash
      </div>
    </button>
  );
}
