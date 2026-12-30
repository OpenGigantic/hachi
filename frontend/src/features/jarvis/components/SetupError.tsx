import { Disclosure } from '../../../components/ui/Disclosure';
import type { Failure } from '../useStreamRun';
import styles from './SetupError.module.css';

export interface SetupErrorProps {
  summary: string;
  failure?: Failure;
}

/** What went wrong in one line, with the raw error a click away. */
export function SetupError({ summary, failure }: SetupErrorProps) {
  return (
    <div className={styles.error}>
      <p role="alert">{summary}</p>
      {failure?.details && (
        <Disclosure label="Details">
          <span className={styles.details}>{failure.details}</span>
        </Disclosure>
      )}
    </div>
  );
}
