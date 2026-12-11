import type { DiffLine } from '../../../lib/data/types';
import { tokenize } from '../ogSyntax';
import styles from './CodeLine.module.css';

// ---- diff-line row colors ----
function diffRowStyle(type: '' | 'add' | 'del', isDiff: boolean) {
  if (isDiff && type === 'add') {
    return {
      bg: 'rgba(63,157,107,0.18)',
      gutColor: 'var(--hachi-success-fg)',
      barColor: 'var(--hachi-success)',
    };
  }
  if (isDiff && type === 'del') {
    return {
      bg: 'rgba(192,57,43,0.18)',
      gutColor: 'var(--hachi-danger-fg)',
      barColor: 'var(--hachi-danger)',
    };
  }
  return { bg: 'transparent', gutColor: 'var(--hachi-muted)', barColor: 'transparent' };
}

interface CodeLineProps {
  line: DiffLine;
  /** The line's position among the shown lines, numbered from 0. */
  index: number;
  isDiff: boolean;
}

/** One highlighted line: its number or diff mark, a color bar, and the code. */
export function CodeLine({ line, index, isDiff }: CodeLineProps) {
  const type = line[0];
  const lineText = line[1];
  const { bg, gutColor, barColor } = diffRowStyle(type, isDiff);
  const gutter =
    isDiff && type === 'add' ? '+' : isDiff && type === 'del' ? '−' : String(index + 1);
  const parts = tokenize(lineText);

  return (
    <div className={styles.line} style={{ background: bg }}>
      {/* Gutter */}
      <span className={styles.gutter} style={{ color: gutColor }}>
        {gutter}
      </span>
      {/* Color bar */}
      <span className={styles.bar} style={{ background: barColor }} />
      {/* Code tokens: overflow-hidden, no wrap */}
      <span className={styles.code}>
        {parts.map((p, pi) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: tokens can repeat, and a line's tokens never reorder
          <span key={pi} style={{ color: p.color }}>
            {p.text}
          </span>
        ))}
      </span>
    </div>
  );
}
