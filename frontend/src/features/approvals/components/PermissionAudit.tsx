import type { AuditEntry } from '../../../lib/data/types';
import styles from './PermissionAudit.module.css';

const DECISION_COLOR: Record<string, string> = {
  allowed: 'var(--hachi-success)',
  'allowed once': 'var(--hachi-trust)',
  declined: 'var(--hachi-danger)',
  automatic: 'var(--hachi-muted)',
};

/** Pairs each entry with a key built from its fields and its occurrence count. */
function withKeys(entries: AuditEntry[]): { key: string; entry: AuditEntry }[] {
  const seen = new Map<string, number>();
  return entries.map((entry) => {
    const base = [entry.ts, entry.op, entry.target, entry.policy, entry.decision].join('|');
    const occurrence = (seen.get(base) ?? 0) + 1;
    seen.set(base, occurrence);
    return { key: `${base}#${occurrence}`, entry };
  });
}

interface AuditRowProps {
  entry: AuditEntry;
}

function AuditRow({ entry }: AuditRowProps) {
  const decisionColor = DECISION_COLOR[entry.decision] ?? 'var(--hachi-muted)';
  return (
    <tr className={styles.row}>
      <td aria-label={`Time: ${entry.ts}`} className={`${styles.cell} ${styles.time}`}>
        {entry.ts}
      </td>
      <td aria-label={`Operation: ${entry.op}`} className={`${styles.cell} ${styles.operation}`}>
        {entry.op}
      </td>
      <td aria-label={`Target: ${entry.target}`} className={`${styles.cell} ${styles.target}`}>
        {entry.target}
      </td>
      <td aria-label={`Policy: ${entry.policy}`} className={`${styles.cell} ${styles.policy}`}>
        {entry.policy}
      </td>
      <td
        aria-label={`Decision: ${entry.decision}`}
        className={`${styles.cell} ${styles.decision}`}
        style={{ color: decisionColor }}
      >
        {entry.decision}
      </td>
    </tr>
  );
}

export interface PermissionAuditProps {
  entries: AuditEntry[];
}

/** The operator-only permission audit table. */
export function PermissionAudit({ entries }: PermissionAuditProps) {
  return (
    <div>
      <div className={styles.header}>
        <h2 className={styles.heading}>Permission audit</h2>
        <span className={styles.badge}>operator</span>
      </div>
      <div className={styles.tableWrap}>
        <table aria-label="Permission audit log" className={styles.table}>
          <tbody>
            {withKeys(entries).map(({ key, entry }) => (
              <AuditRow key={key} entry={entry} />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
