import { Icon } from '../../../components/icons/Icon';
import type { DiffLine } from '../../../lib/data/types';
import { CodeLine } from './CodeLine';
import styles from './CodeView.module.css';

interface CodeViewProps {
  lines: DiffLine[];
  isDiff: boolean;
  fetchError: string | null;
  isGenerating: boolean;
}

/** The read-only code: the fetch error, a placeholder, or the highlighted lines. */
export function CodeView({ lines, isDiff, fetchError, isGenerating }: CodeViewProps) {
  return (
    <div className={['hachi-scroll', styles.view].filter(Boolean).join(' ')}>
      {/* HACHI-019: surface source-fetch errors inline instead of swallowing them */}
      {fetchError ? (
        <div className={styles.error}>
          <Icon name="x" size={14} />
          <span>{fetchError}</span>
        </div>
      ) : lines.length === 0 ? (
        <div className={styles.placeholder}>
          {isGenerating ? 'Generating…' : 'Select a target to view its source.'}
        </div>
      ) : (
        lines.map((l, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: lines have no ids, and a line's place in the file is what identifies it
          <CodeLine key={i} line={l} index={i} isDiff={isDiff} />
        ))
      )}
    </div>
  );
}
