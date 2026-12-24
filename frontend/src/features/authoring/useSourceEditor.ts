import { useEffect, useState } from 'react';
import { saveAuthoringSource } from '../../lib/data/domains/authoring';

/** Manual edit of the selected target's source, saved to the gateway. */
export interface SourceEditor {
  active: boolean;
  content: string;
  setContent: (content: string) => void;
  isSaving: boolean;
  saveError: string | null;
  dismissError: () => void;
  open: () => void;
  cancel: () => void;
  save: () => Promise<void>;
}

/**
 * Hold the manual edit of `target`, and close it when the target changes.
 *
 * Args:
 *   target: The selected target's name.
 *   source: The target's current source, which seeds the editor when it opens.
 */
export function useSourceEditor(target: string, source: string): SourceEditor {
  // Edit mode state (manual edit, saved to the gateway)
  const [editMode, setEditMode] = useState(false);
  const [editContent, setEditContent] = useState('');
  // What the edit started from. The source can be loaded again while the editor is open.
  const [original, setOriginal] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  function enterEditMode() {
    setEditContent(source);
    setOriginal(source);
    setSaveError(null);
    setEditMode(true);
  }

  function cancelEditMode() {
    setEditMode(false);
    setSaveError(null);
  }

  async function handleSave() {
    if (!target || isSaving) return;
    setIsSaving(true);
    setSaveError(null);
    const result = await saveAuthoringSource(target, editContent, original);
    setIsSaving(false);
    if (result.ok) {
      setEditMode(false);
    } else {
      if (result.isSaved) setOriginal(editContent); // The next save starts from this text.
      setSaveError(result.message ?? 'Save failed.');
    }
  }

  // Exit edit mode when the selected target changes
  // biome-ignore lint/correctness/useExhaustiveDependencies: target is the trigger, not an input.
  useEffect(() => {
    setEditMode(false);
    setSaveError(null);
  }, [target]);

  return {
    active: editMode,
    content: editContent,
    setContent: setEditContent,
    isSaving,
    saveError,
    dismissError: () => setSaveError(null),
    open: enterEditMode,
    cancel: cancelEditMode,
    save: handleSave,
  };
}
