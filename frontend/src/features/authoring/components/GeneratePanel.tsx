import type { ReactNode } from 'react';
import { Icon } from '../../../components/icons/Icon';
import type { PatchDraft } from '../usePatchDraft';
import styles from './GeneratePanel.module.css';

interface GeneratePanelProps {
  draft: PatchDraft;
  hasTarget: boolean;
  /** The patch summary, shown under the prompt. */
  children: ReactNode;
}

/** Describe a change, generate a patch for it, and see why generating failed. */
export function GeneratePanel({ draft, hasTarget, children }: GeneratePanelProps) {
  return (
    <div className={styles.panel}>
      {/* Panel header */}
      <div className={styles.heading}>
        <span className={styles.sparkle}>
          <Icon name="sparkles" size={16} />
        </span>
        <span className={styles.headingText}>Generate patch</span>
      </div>

      {/* Prompt row */}
      <div className={styles.promptRow}>
        <input
          value={draft.prompt}
          onChange={(e) => draft.setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) void draft.generate();
          }}
          aria-label="Describe the change you want"
          className={styles.promptInput}
          placeholder="Describe the change you want…"
        />
        <button
          type="button"
          className={['hachi-mcp-submit-btn', styles.generateButton].filter(Boolean).join(' ')}
          onClick={() => void draft.generate()}
          disabled={draft.isGenerating || !hasTarget || !draft.prompt.trim()}
        >
          <Icon name="sparkles" size={14} />
          {draft.isGenerating ? 'Generating…' : 'Generate'}
        </button>
      </div>

      {/* Inline generate error */}
      {draft.error && (
        <div className={styles.error}>
          <Icon name="x" size={14} />
          {draft.error}
          <button
            type="button"
            onClick={draft.dismissError}
            aria-label="Dismiss"
            className={styles.dismissButton}
          >
            <Icon name="x" size={12} />
          </button>
        </div>
      )}

      {children}
    </div>
  );
}
