// ============================================================
// Authoring screen: /authoring
// Edit Hachi's own .og and config files: generate a patch, review the diff,
// then apply or reject it, or edit the source by hand.
// The state lives in the use* hooks next to this file, the parts in ./components.
// ============================================================

import { OgExplainer } from '../../components/ui/OgExplainer';
import { useStore } from '../../lib/store/store';
import type { DiffLine } from '../../lib/data/types';
import { revertAuthoring } from '../../lib/data/domains/authoring';
import { useAuthoringTargets } from './useAuthoringTargets';
import { usePatchDraft } from './usePatchDraft';
import { useSourceEditor } from './useSourceEditor';
import { GeneratePanel } from './components/GeneratePanel';
import { NoTargets } from './components/NoTargets';
import { PatchSummary } from './components/PatchSummary';
import { SaveErrorBanner } from './components/SaveErrorBanner';
import { SourceViewer } from './components/SourceViewer';
import { TargetList } from './components/TargetList';
import styles from './Authoring.module.css';

const AUTHORING_WHY =
  'Pass 1 reads only the index (~30 tokens) to route to the right node. Pass 2 reads dense summaries. Pass 3 reads full content only when needed. Most queries never reach it.';

// ---- Authoring screen ----
export function Authoring() {
  const authTargets = useStore((s) => s.authTargets);
  const authSource = useStore((s) => s.authSource);
  const authSel = useStore((s) => s.authSel);
  const authMode = useStore((s) => s.authMode);
  const authAppliedTarget = useStore((s) => s.authAppliedTarget);
  const authApplied = authAppliedTarget === authSel;

  const selectAuthTarget = useStore((s) => s.selectAuthTarget);
  const setAuthMode = useStore((s) => s.setAuthMode);

  const sourceFetchError = useAuthoringTargets();
  const draft = usePatchDraft(authSel);

  // Compute visible diff lines:
  // If a generated diff exists, show it; otherwise fall back to authSource
  const activeDiff: DiffLine[] = draft.diff !== null ? draft.diff : authSource;
  const isDiff = authMode === 'diff';
  const visibleLines: DiffLine[] = activeDiff.filter(
    (l) => !(authMode === 'source' && l[0] === 'del'),
  );

  // Derive diff summary counts from the active diff
  const addCount = activeDiff.filter((l) => l[0] === 'add').length;
  const delCount = activeDiff.filter((l) => l[0] === 'del').length;
  const hasDiff = addCount > 0 || delCount > 0;

  // Derive plain-text source from authSource for the editor seed.
  // authSource holds DiffLine[] (neutral "" rows when not in diff state).
  const plainSource = authSource.map((l) => l[1]).join('\n');
  const editor = useSourceEditor(authSel, plainSource);

  return (
    <div className={styles.root}>
      {/* Header */}
      <div className={styles.header}>
        <h1 className={styles.title}>Authoring</h1>
        <span className={styles.subtitle}>
          edit Hachi's own brain, and review every change first
        </span>
      </div>

      {/* Scrollable body */}
      <div className={['hachi-scroll', styles.body].filter(Boolean).join(' ')}>
        <div className={styles.column}>
          {/* E6-T1: .og explainer panel */}
          <OgExplainer
            headline=""
            body={
              <>
                Skills use the <strong className={styles.ogFormat}>.og</strong> format: a 3-pass
                graph that cuts token usage by up to 70 % vs. loading entire files.
              </>
            }
            whyTooltip={AUTHORING_WHY}
          />

          {/* Lead copy */}
          <div className={styles.lead}>
            Generate a patch, review the diff, then apply or reject. Nothing is written silently.
            You hold the leash here too.
          </div>

          {/* Empty / loading state when no targets */}
          {authTargets.length === 0 ? (
            <NoTargets />
          ) : (
            /* Two-column layout */
            <div className={styles.grid}>
              {/* ---- Left: targets list ---- */}
              <TargetList targets={authTargets} selected={authSel} onSelect={selectAuthTarget} />

              {/* ---- Right: viewer + generate panel ---- */}
              <div className={styles.rightColumn}>
                {/* Diff / Source viewer */}
                <SourceViewer
                  target={authSel}
                  isDiff={isDiff}
                  onModeChange={setAuthMode}
                  editor={editor}
                  lines={visibleLines}
                  fetchError={sourceFetchError}
                  isGenerating={draft.isGenerating}
                />

                {/* Save error banner (edit mode) */}
                {editor.saveError && (
                  <SaveErrorBanner message={editor.saveError} onDismiss={editor.dismissError} />
                )}

                {/* Generate patch panel */}
                <GeneratePanel draft={draft} hasTarget={Boolean(authSel)}>
                  <PatchSummary
                    target={authSel}
                    applied={authApplied}
                    hasDiff={hasDiff}
                    addCount={addCount}
                    delCount={delCount}
                    onRevert={() => {
                      if (authSel) void revertAuthoring(authSel);
                    }}
                    onReject={draft.reject}
                    onApply={draft.apply}
                  />
                </GeneratePanel>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
