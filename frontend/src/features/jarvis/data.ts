import { apiGet, apiSend } from '../../lib/data/client';
import { streamSSE } from '../../lib/data/sse';
import { useStore } from '../../lib/store/store';
import type {
  JarvisPermissions,
  JarvisPreviewResult,
  JarvisSettingsPane,
  JarvisStatus,
} from './store';

export interface JarvisInstallProgress {
  event: string;
  stage?: string;
  percent?: number;
  message?: string;
  binary_path?: string;
  version?: string;
}

export interface JarvisModelProgress {
  event: string;
  model_id?: string;
  file?: string;
  percent?: number;
  downloaded_mb?: number;
  total_mb?: number;
  size_mb?: number;
  cached?: boolean;
  error?: string;
}

export async function loadJarvisStatus(signal?: AbortSignal): Promise<JarvisStatus | null> {
  try {
    const status = await apiGet<JarvisStatus>('/jarvis/status', undefined, signal);
    useStore.getState().hydrate({ jarvisStatus: status });
    return status;
  } catch {
    return null;
  }
}

export async function streamJarvisInstall(
  onProgress: (ev: JarvisInstallProgress) => void,
  opts?: { version?: string; archiveUrl?: string; signal?: AbortSignal },
): Promise<boolean> {
  let completed = false;
  let failed = false;
  const payload: Record<string, string> = {};
  if (opts?.version) payload.version = opts.version;
  if (opts?.archiveUrl) payload.archive_url = opts.archiveUrl;

  await streamSSE(
    '/jarvis/install/stream',
    {
      onMessage(msg) {
        try {
          const parsed = JSON.parse(msg.data) as JarvisInstallProgress;
          onProgress(parsed);
          if (parsed.event === 'complete') completed = true;
          if (parsed.event === 'error') failed = true;
        } catch {
          /* ignore malformed SSE frames */
        }
      },
      onError() {
        failed = true;
      },
    },
    { method: 'POST', body: payload, signal: opts?.signal },
  );

  if (completed && !failed) {
    await loadJarvisStatus();
    return true;
  }
  return false;
}

export async function requestJarvisPermissions(opts?: {
  requestPrompt?: boolean;
  openSettings?: JarvisSettingsPane;
}): Promise<JarvisPermissions | null> {
  try {
    const perms = await apiSend<JarvisPermissions>('POST', '/jarvis/permissions', {
      request_prompt: opts?.requestPrompt ?? true,
      open_settings: opts?.openSettings ?? null,
    });
    const current = useStore.getState().jarvisStatus;
    if (current) {
      useStore.getState().hydrate({
        jarvisStatus: { ...current, permissions: perms },
      });
    }
    return perms;
  } catch {
    return null;
  }
}

export async function streamJarvisModelPull(
  modelId: string,
  onProgress: (ev: JarvisModelProgress) => void,
  signal?: AbortSignal,
): Promise<boolean> {
  let completed = false;
  let failed = false;

  await streamSSE(
    '/jarvis/models/pull/stream',
    {
      onMessage(msg) {
        try {
          const parsed = JSON.parse(msg.data) as JarvisModelProgress;
          onProgress(parsed);
          if (parsed.event === 'complete') completed = true;
          if (parsed.event === 'error') failed = true;
        } catch {
          /* ignore malformed SSE frames */
        }
      },
      onError() {
        failed = true;
      },
    },
    {
      method: 'POST',
      body: { model_id: modelId },
      signal,
      idleTimeoutMs: 10 * 60 * 1000,
    },
  );

  if (completed && !failed) {
    await loadJarvisStatus();
    return true;
  }
  return false;
}

export async function previewJarvisHud(seconds = 4.0): Promise<JarvisPreviewResult | null> {
  try {
    return await apiSend<JarvisPreviewResult>('POST', '/jarvis/preview-hud', { seconds });
  } catch {
    return null;
  }
}
