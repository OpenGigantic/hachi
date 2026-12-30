import type { JarvisInstallProgress } from '../data';
import type { JarvisStatus } from '../store';
import type { StreamRun } from '../useStreamRun';
import { SetupError } from './SetupError';
import { SetupProgress } from './SetupProgress';
import { StoryStage } from './StoryStage';

export interface InstallStepProps {
  status: JarvisStatus;
  install: StreamRun<JarvisInstallProgress>;
}

export function InstallStep({ status, install }: InstallStepProps) {
  const percent = install.progress?.percent ?? 0;
  const helper = ['Hachi Desktop Helper', status.version].filter(Boolean).join(' ');

  return (
    <>
      {install.failure && (
        <SetupError
          summary="Hachi couldn't install Jarvis. Check your connection, then try again."
          failure={install.failure}
        />
      )}
      <StoryStage step="install" isRunning={install.isRunning} />
      {install.isRunning ? (
        <SetupProgress
          label="Install progress"
          percent={percent}
          text={install.progress?.message ?? 'Starting.'}
          title={install.progress?.message}
          amount={`${Math.round(percent)}%`}
        />
      ) : (
        <p>
          {status.installed
            ? `${helper} is installed on this Mac.`
            : 'Install the signed macOS Hachi Desktop Helper to give Hachi native vision and hands.'}
        </p>
      )}
    </>
  );
}
