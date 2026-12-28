import { useEffect, useRef, useState } from 'react';
import { useStore } from '../../lib/store/store';
import type { DiffLine } from '../../lib/data/types';
import {
  applyAuthoring,
  generateAuthoring,
  rejectAuthoring,
} from '../../lib/data/domains/authoring';

/** The patch you draft for the selected target: the prompt, the generated diff, and its error. */
export interface PatchDraft {
  prompt: string;
  setPrompt: (prompt: string) => void;
  /** The generated diff, or null when there is none to review. */
  diff: DiffLine[] | null;
  error: string | null;
  dismissError: () => void;
  isGenerating: boolean;
  generate: () => Promise<void>;
  reject: () => void;
  apply: () => void;
}

/**
 * Hold the patch drafted for `target`, and start over when the target changes.
 *
 * Args:
 *   target: The selected target's name.
 */
export function usePatchDraft(target: string): PatchDraft {
  const rejectPatch = useStore((s) => s.rejectPatch);

  // LOCAL: prompt input and generated diff state
  const [prompt, setPrompt] = useState('');
  const [generatedDiff, setGeneratedDiff] = useState<DiffLine[] | null>(null);
  const [generateError, setGenerateError] = useState<string | null>(null);
  const [isGenerating, setIsGenerating] = useState(false);
  // Counts targets and patches, so a call that ends late can tell whether its patch is still here.
  const draftFor = useRef(0);
  // Whether applying this draft failed. The file can have the change all the same.
  const hasFailed = useRef(false);
  // The apply that still runs. The gateway writes the file before it answers.
  const applying = useRef<Promise<void> | null>(null);
  // The draft that is being rejected, by its number in draftFor.
  const rejecting = useRef<number | null>(null);

  // Reset prompt and stale patch when the selected target changes.
  // Clearing generatedDiff prevents a prior target's diff from appearing under
  // the new target's name and being accidentally applied.
  // biome-ignore lint/correctness/useExhaustiveDependencies: target is the trigger, not an input.
  useEffect(() => {
    draftFor.current += 1;
    hasFailed.current = false;
    applying.current = null;
    setPrompt('');
    setGeneratedDiff(null);
    setGenerateError(null);
    setIsGenerating(false);
  }, [target]);

  // Handle Generate button click
  async function generate() {
    if (!target || !prompt.trim() || isGenerating) return;
    setIsGenerating(true);
    setGenerateError(null);
    setGeneratedDiff(null);
    hasFailed.current = false;
    applying.current = null;
    draftFor.current += 1;
    const draft = draftFor.current;
    const result = await generateAuthoring(target, prompt.trim());
    // BB-202: the target changed while this generated, so the result is the old
    // target's; showing it would let Apply act on the new target.
    if (draft !== draftFor.current) return;
    setIsGenerating(false);
    if (result.error) {
      setGenerateError(result.error);
    } else {
      setGeneratedDiff(result.diff);
    }
  }

  return {
    prompt,
    setPrompt,
    diff: generatedDiff,
    error: generateError,
    dismissError: () => setGenerateError(null),
    isGenerating,
    generate,
    reject: () => {
      if (rejecting.current === draftFor.current) return;
      if ((applying.current || hasFailed.current) && generatedDiff) {
        const draft = draftFor.current;
        rejecting.current = draft;
        void Promise.resolve(applying.current)
          .then(() => rejectAuthoring(target, generatedDiff))
          .then((rejected) => {
            if (rejected && draft === draftFor.current) setGeneratedDiff(null);
          })
          .finally(() => {
            if (rejecting.current === draft) rejecting.current = null;
          });
        return;
      }
      rejectPatch();
      setGeneratedDiff(null);
      setGenerateError(null);
    },
    apply: () => {
      if (!target) return;
      const draft = draftFor.current;
      // BB-202: once the target has changed, the diff on screen is the new target's.
      // BB-203: a failed apply keeps the patch, which the gateway still holds, to retry.
      applying.current = applyAuthoring(target).then((applied) => {
        if (draft !== draftFor.current) return;
        applying.current = null;
        hasFailed.current = !applied;
        if (applied) setGeneratedDiff(null);
      });
    },
  };
}
