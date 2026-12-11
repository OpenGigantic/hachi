import { Icon } from '../../../components/icons/Icon';
import type { SourceEditor } from '../useSourceEditor';
import styles from './EditControls.module.css';

interface EditControlsProps {
  editor: SourceEditor;
  hasTarget: boolean;
}

/** Edit while the viewer is read-only; Cancel and Save while you edit. */
export function EditControls({ editor, hasTarget }: EditControlsProps) {
  return editor.active ? (
    <div className={styles.editing}>
      <button
        type="button"
        className={['hachi-ghost-icon-btn-bg', styles.cancelButton].filter(Boolean).join(' ')}
        onClick={editor.cancel}
        title="Discard edits and return to read-only view"
      >
        Cancel
      </button>
      <button
        type="button"
        className={['hachi-mcp-submit-btn', styles.saveButton].filter(Boolean).join(' ')}
        onClick={() => void editor.save()}
        disabled={editor.isSaving}
        title="Save edited content to the gateway (POST /authoring/targets/{name}/source)"
      >
        <Icon name="check" size={12} />
        {editor.isSaving ? 'Saving…' : 'Save'}
      </button>
    </div>
  ) : (
    <button
      type="button"
      className={['hachi-ghost-icon-btn-bg', styles.editButton].filter(Boolean).join(' ')}
      onClick={editor.open}
      disabled={!hasTarget}
      title="Switch to manual edit mode: type directly and save to the gateway"
    >
      <Icon name="file-code" size={12} />
      Edit
    </button>
  );
}
