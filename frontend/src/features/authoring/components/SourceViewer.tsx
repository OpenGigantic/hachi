import { Icon } from '../../../components/icons/Icon';
import type { DiffLine } from '../../../lib/data/types';
import type { SourceEditor } from '../useSourceEditor';
import { CodeView } from './CodeView';
import { EditControls } from './EditControls';
import { ModeToggle } from './ModeToggle';
import styles from './SourceViewer.module.css';

interface SourceViewerProps {
  target: string;
  isDiff: boolean;
  onModeChange: (mode: 'diff' | 'source') => void;
  editor: SourceEditor;
  lines: DiffLine[];
  fetchError: string | null;
  isGenerating: boolean;
}

/** The selected target's code, as a diff or as source, or in the manual editor. */
export function SourceViewer({
  target,
  isDiff,
  onModeChange,
  editor,
  lines,
  fetchError,
  isGenerating,
}: SourceViewerProps) {
  return (
    <div className={styles.viewer}>
      {/* Viewer header */}
      <div className={styles.header}>
        <span className={styles.fileIcon}>
          <Icon name="file-code" size={15} />
        </span>
        {/* Shrinks with an ellipsis, so a long name can't push the buttons out (BB-204). */}
        <span className={styles.fileName}>{target}</span>

        {/* Diff / Source toggle (hidden in edit mode) */}
        {!editor.active && <ModeToggle isDiff={isDiff} onChange={onModeChange} />}

        {/* Edit / Save / Cancel buttons */}
        <EditControls editor={editor} hasTarget={Boolean(target)} />
      </div>

      {/* Code viewer / edit textarea */}
      {editor.active ? (
        <textarea
          value={editor.content}
          onChange={(e) => editor.setContent(e.target.value)}
          spellCheck={false}
          aria-label="Source editor"
          className={styles.editor}
        />
      ) : (
        <CodeView
          lines={lines}
          isDiff={isDiff}
          fetchError={fetchError}
          isGenerating={isGenerating}
        />
      )}
    </div>
  );
}
