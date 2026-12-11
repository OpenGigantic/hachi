import { useEffect, useState } from 'react';
import { useStore } from '../../lib/store/store';
import { loadAuthoring, loadAuthoringSource } from '../../lib/data/domains/authoring';

/**
 * Load the authoring targets, keep the selection on a live target, and fetch the
 * selected target's source.
 *
 * Returns:
 *   The error from fetching the selected target's source, or null.
 */
export function useAuthoringTargets(): string | null {
  const authTargets = useStore((s) => s.authTargets);
  const authSel = useStore((s) => s.authSel);
  const selectAuthTarget = useStore((s) => s.selectAuthTarget);

  // HACHI-019: inline source-fetch error (surfaces 400 / not-found errors instead of swallowing them)
  const [sourceFetchError, setSourceFetchError] = useState<string | null>(null);

  // Load targets list on mount (and refresh on navigate).
  // HACHI-019: after targets arrive, if the current authSel is not in the live set,
  // switch to the first live target (or clear) so we never auto-fetch a phantom target.
  useEffect(() => {
    void loadAuthoring().then(() => {
      const targets = useStore.getState().authTargets;
      if (targets.length === 0) return;
      const currentSel = useStore.getState().authSel;
      const inLiveSet = targets.some((t) => t.name === currentSel);
      if (!inLiveSet) {
        selectAuthTarget(targets[0].name);
      }
    });
  }, [selectAuthTarget]);

  // When the selected target changes, fetch its source.
  // Guard: only fetch when authSel is in the live targets set.
  // Surface any fetch error inline instead of silently swallowing it.
  useEffect(() => {
    if (!authSel) return;
    setSourceFetchError(null);
    // If targets have loaded and this sel is not in the live set, skip the fetch.
    if (authTargets.length > 0 && !authTargets.some((t) => t.name === authSel)) {
      return;
    }
    // BB-202: an error that arrives after the selection moved on is the old target's.
    let current = true;
    void loadAuthoringSource(authSel).then((result) => {
      if (current && result.fetchError) {
        setSourceFetchError(result.fetchError);
      }
    });
    return () => {
      current = false;
    };
  }, [authSel, authTargets]);

  // Clear the error when the selected target changes, even to no target.
  // biome-ignore lint/correctness/useExhaustiveDependencies: authSel is the trigger, not an input.
  useEffect(() => {
    setSourceFetchError(null);
  }, [authSel]);

  return sourceFetchError;
}
