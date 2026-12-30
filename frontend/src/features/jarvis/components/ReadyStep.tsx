import { isGranted, REQUIRED_PERMISSIONS } from '../steps';
import type { JarvisPermissions } from '../store';
import type { Failure } from '../useStreamRun';
import { SetupError } from './SetupError';
import { StoryStage } from './StoryStage';

export interface ReadyStepProps {
  permissions: JarvisPermissions;
  isPreviewing: boolean;
  previewFailure: Failure | null;
}

const LIST = new Intl.ListFormat('en', { type: 'conjunction' });

export function ReadyStep({ permissions, isPreviewing, previewFailure }: ReadyStepProps) {
  const missing = REQUIRED_PERMISSIONS.filter((permission) => !isGranted(permissions, permission));
  const names = LIST.format(missing.map((permission) => permission.name));

  return (
    <>
      {previewFailure && (
        <SetupError summary="Jarvis couldn't play the preview." failure={previewFailure} />
      )}
      <StoryStage step="ready" isRunning={isPreviewing} />
      <p>
        {names
          ? `Jarvis is installed, but it can't act yet. It still needs ${names}.`
          : 'Jarvis is on watch. Hold the Right Option key and say what to do. Press Esc twice to take control back.'}
      </p>
    </>
  );
}
