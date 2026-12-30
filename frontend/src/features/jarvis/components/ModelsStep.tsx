import type { JarvisModelProgress } from '../data';
import type { JarvisStatus } from '../store';
import type { StreamRun } from '../useStreamRun';
import { SetupError } from './SetupError';
import { SetupProgress } from './SetupProgress';
import { StoryStage } from './StoryStage';

export interface ModelsStepProps {
  model: JarvisStatus['local_model'];
  download: StreamRun<JarvisModelProgress>;
}

const gigabytes = (megabytes: number) => (megabytes / 1024).toFixed(1);

function DownloadProgress({ progress }: { progress: JarvisModelProgress | null }) {
  const { file, percent = 0, downloaded_mb: done, total_mb: total } = progress ?? {};
  return (
    <SetupProgress
      label="Model download progress"
      percent={percent}
      text={file?.split('/').pop() ?? 'Starting.'}
      title={file}
      amount={
        done !== undefined && total !== undefined
          ? `${gigabytes(done)} GB of ${gigabytes(total)} GB`
          : `${Math.round(percent)}%`
      }
    />
  );
}

export function ModelsStep({ model, download }: ModelsStepProps) {
  let text =
    'Download the local Apple Silicon vision model (about 6 GB), or continue with fast cloud planning and local Neural Engine OCR.';
  if (download.isRunning) text = 'The download keeps going if you continue or close this dialog.';
  else if (model.installed)
    text = `${model.model_id} is ready on this Mac (${gigabytes(model.size_mb)} GB).`;

  return (
    <>
      {download.failure && (
        <SetupError
          summary="The model download stopped. Files that finished are kept."
          failure={download.failure}
        />
      )}
      <StoryStage step="models" isRunning={download.isRunning} />
      {download.isRunning && <DownloadProgress progress={download.progress} />}
      <p>{text}</p>
    </>
  );
}
