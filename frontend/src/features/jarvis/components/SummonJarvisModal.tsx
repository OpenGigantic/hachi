import { useCallback, useEffect, useRef, useState } from 'react';
import { useStore } from '../../../lib/store/store';
import {
  loadJarvisStatus,
  previewJarvisHud,
  requestJarvisPermissions,
  streamJarvisInstall,
  streamJarvisModelPull,
} from '../data';
import { type OnboardingScene, StoryStage } from './StoryStage';
import styles from './SummonJarvisModal.module.css';

const DEFAULT_MODEL_ID = 'mlx-community/Qwen3.5-9B-4bit';

const STEP_LABELS: Array<{ id: OnboardingScene; label: string }> = [
  { id: 'install', label: '1. Install' },
  { id: 'story', label: '2. Models' },
  { id: 'permissions', label: '3. Permissions' },
  { id: 'ready', label: '4. Ready' },
];

export function SummonJarvisModal() {
  const open = useStore((s) => s.jarvisOpen);
  const status = useStore((s) => s.jarvisStatus);
  const setJarvisOpen = useStore((s) => s.setJarvisOpen);
  const showToast = useStore((s) => s.showToast);

  const [scene, setScene] = useState<OnboardingScene>('install');
  const [installProgress, setInstallProgress] = useState(0);
  const [installMessage, setInstallMessage] = useState(
    'Install the signed macOS Hachi Desktop Helper to give Hachi native vision and hands.',
  );
  const [installing, setInstalling] = useState(false);

  const [modelProgress, setModelProgress] = useState(0);
  const [modelMessage, setModelMessage] = useState(
    'Download the local Apple Silicon vision model, or continue with fast cloud planning and local Neural Engine OCR.',
  );
  const [pullingModel, setPullingModel] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const close = useCallback(() => {
    abortRef.current?.abort();
    setJarvisOpen(false);
  }, [setJarvisOpen]);

  // Refresh live status whenever the modal opens and pick the natural initial scene.
  useEffect(() => {
    if (!open) return;
    setErrorText(null);
    let cancelled = false;
    void loadJarvisStatus().then((fresh) => {
      if (cancelled || !fresh) return;
      if (!fresh.installed) {
        setScene('install');
        setInstallProgress(12);
      } else if (!fresh.permissions.all_required_granted) {
        setScene('permissions');
        setInstallProgress(100);
      } else if (!fresh.local_model.installed) {
        setScene('story');
        setInstallProgress(100);
      } else {
        setScene('ready');
        setInstallProgress(100);
        setModelProgress(100);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [open]);

  // Poll macOS permissions while on the permissions step so green checks light up live.
  useEffect(() => {
    if (!open || scene !== 'permissions') return;
    const id = window.setInterval(() => {
      void loadJarvisStatus();
    }, 2500);
    return () => window.clearInterval(id);
  }, [open, scene]);

  // Close on Escape.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        close();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, close]);

  if (!open) return null;

  const perms = status?.permissions;
  const grantedCount =
    (perms?.screen_recording ? 1 : 0) +
    (perms?.accessibility ? 1 : 0) +
    (perms?.microphone_available ? 1 : 0);

  const stageProgress =
    scene === 'install'
      ? status?.installed
        ? 100
        : installProgress
      : scene === 'story'
        ? status?.local_model.installed
          ? 100
          : modelProgress
        : 100;

  async function handleInstall() {
    setErrorText(null);
    setInstalling(true);
    setInstallProgress(8);
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;

    const ok = await streamJarvisInstall(
      (ev) => {
        if (typeof ev.percent === 'number') setInstallProgress(ev.percent);
        if (ev.message) setInstallMessage(ev.message);
        if (ev.event === 'error' && ev.message) setErrorText(ev.message);
      },
      { signal: ac.signal },
    );
    setInstalling(false);
    if (ok) {
      setInstallProgress(100);
      setScene('story');
    } else if (!ac.signal.aborted) {
      setErrorText(
        (prev) =>
          prev ?? 'Could not install Hachi Desktop Helper. Check your network and try again.',
      );
    }
  }

  async function handlePullModel() {
    setErrorText(null);
    setPullingModel(true);
    setModelProgress(4);
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;

    const ok = await streamJarvisModelPull(
      status?.local_model.model_id ?? DEFAULT_MODEL_ID,
      (ev) => {
        if (typeof ev.percent === 'number') setModelProgress(ev.percent);
        if (ev.file) {
          const mb =
            typeof ev.downloaded_mb === 'number' && typeof ev.total_mb === 'number'
              ? ` (${ev.downloaded_mb} MB of ${ev.total_mb} MB)`
              : '';
          setModelMessage(`Downloading ${ev.file}${mb}`);
        } else if (ev.event === 'complete') {
          setModelMessage('Local Apple Silicon vision model is ready.');
        } else if (ev.event === 'error' && ev.error) {
          setErrorText(ev.error);
        }
      },
      ac.signal,
    );
    setPullingModel(false);
    if (ok) {
      setModelProgress(100);
      setScene(status?.permissions.all_required_granted ? 'ready' : 'permissions');
    } else if (!ac.signal.aborted) {
      setErrorText(
        (prev) =>
          prev ?? 'Model download did not complete. You can retry or continue with cloud planning.',
      );
    }
  }

  async function handleOpenPermission(pane: 'screen' | 'accessibility' | 'microphone') {
    setErrorText(null);
    await requestJarvisPermissions({
      requestPrompt: pane === 'screen',
      openSettings: pane,
    });
  }

  async function handlePreviewHud() {
    setPreviewing(true);
    setErrorText(null);
    const res = await previewJarvisHud(4.0);
    setPreviewing(false);
    if (res?.ok) {
      showToast('Liquid Glass takeover preview complete. You hold the leash.', 'success');
    } else {
      setErrorText(res?.detail || 'Could not start the Liquid Glass preview.');
    }
  }

  return (
    <div className={styles.scrim}>
      <button
        type="button"
        className={styles.scrimBackdrop}
        aria-label="Close Jarvis dialog"
        onClick={close}
      />
      <div
        className={styles.dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="jarvis-modal-title"
      >
        <header className={styles.header}>
          <div>
            <h2 id="jarvis-modal-title" className={styles.title}>
              Summon Jarvis for macOS
            </h2>
            <p className={styles.subtitle}>
              Native Apple Silicon computer use with Liquid Glass feedback.
            </p>
          </div>
          <button type="button" className={styles.closeBtn} onClick={close} aria-label="Close">
            Close
          </button>
        </header>

        <nav className={styles.stepper} aria-label="Jarvis setup steps">
          {STEP_LABELS.map((item) => {
            const active = item.id === scene;
            return (
              <button
                key={item.id}
                type="button"
                className={active ? styles.stepActive : styles.stepBtn}
                onClick={() => setScene(item.id)}
              >
                {item.label}
              </button>
            );
          })}
        </nav>

        <StoryStage scene={scene} progress={stageProgress} grantedCount={grantedCount} />

        {errorText && (
          <p className={styles.errorBanner} role="alert">
            {errorText}
          </p>
        )}

        <div className={styles.panel}>
          {scene === 'install' && (
            <>
              <div className={styles.panelCopy}>
                <p className={styles.panelLead}>
                  {status?.installed
                    ? `Hachi Desktop Helper ${status.version ?? ''} is installed on this Mac.`
                    : installMessage}
                </p>
                {installing && (
                  <div
                    className={styles.progressTrack}
                    role="progressbar"
                    aria-label="Install progress"
                    aria-valuenow={installProgress}
                    aria-valuemin={0}
                    aria-valuemax={100}
                  >
                    <div className={styles.progressFill} style={{ width: `${installProgress}%` }} />
                  </div>
                )}
              </div>
              <div className={styles.actions}>
                {status?.installed ? (
                  <>
                    <button
                      type="button"
                      className={styles.secondaryBtn}
                      onClick={() => void handleInstall()}
                      disabled={installing}
                    >
                      Reinstall binary
                    </button>
                    <button
                      type="button"
                      className={styles.primaryBtn}
                      onClick={() => setScene('story')}
                    >
                      Continue to models
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className={styles.primaryBtn}
                    onClick={() => void handleInstall()}
                    disabled={installing}
                  >
                    {installing ? `Installing (${installProgress}%)…` : 'Install Jarvis companion'}
                  </button>
                )}
              </div>
            </>
          )}

          {scene === 'story' && (
            <>
              <div className={styles.panelCopy}>
                <p className={styles.panelLead}>
                  {status?.local_model.installed
                    ? `${status.local_model.model_id} is ready locally (${status.local_model.size_mb} MB).`
                    : modelMessage}
                </p>
                {pullingModel && (
                  <div
                    className={styles.progressTrack}
                    role="progressbar"
                    aria-label="Model download progress"
                    aria-valuenow={modelProgress}
                    aria-valuemin={0}
                    aria-valuemax={100}
                  >
                    <div className={styles.progressFill} style={{ width: `${modelProgress}%` }} />
                  </div>
                )}
              </div>
              <div className={styles.actions}>
                {!status?.local_model.installed && (
                  <button
                    type="button"
                    className={styles.secondaryBtn}
                    onClick={() => setScene('permissions')}
                    disabled={pullingModel}
                  >
                    Skip, use cloud and local OCR
                  </button>
                )}
                {status?.local_model.installed ? (
                  <button
                    type="button"
                    className={styles.primaryBtn}
                    onClick={() => setScene('permissions')}
                  >
                    Continue to permissions
                  </button>
                ) : (
                  <button
                    type="button"
                    className={styles.primaryBtn}
                    onClick={() => void handlePullModel()}
                    disabled={pullingModel}
                  >
                    {pullingModel
                      ? `Downloading (${modelProgress}%)…`
                      : 'Download local vision model'}
                  </button>
                )}
              </div>
            </>
          )}

          {scene === 'permissions' && (
            <>
              <ul className={styles.permList}>
                <li className={styles.permRow}>
                  <div>
                    <span className={styles.permName}>Screen Recording</span>
                    <span className={styles.permDesc}>
                      Lets Jarvis inspect only the windows you approve.
                    </span>
                  </div>
                  <div className={styles.permRight}>
                    <span className={perms?.screen_recording ? styles.pillOk : styles.pillWait}>
                      {perms?.screen_recording ? 'granted' : 'needed'}
                    </span>
                    {!perms?.screen_recording && (
                      <button
                        type="button"
                        className={styles.secondaryBtn}
                        onClick={() => void handleOpenPermission('screen')}
                      >
                        Grant
                      </button>
                    )}
                  </div>
                </li>
                <li className={styles.permRow}>
                  <div>
                    <span className={styles.permName}>Accessibility</span>
                    <span className={styles.permDesc}>
                      Lets Jarvis move the cursor and type while you hold the leash.
                    </span>
                  </div>
                  <div className={styles.permRight}>
                    <span className={perms?.accessibility ? styles.pillOk : styles.pillWait}>
                      {perms?.accessibility ? 'granted' : 'needed'}
                    </span>
                    {!perms?.accessibility && (
                      <button
                        type="button"
                        className={styles.secondaryBtn}
                        onClick={() => void handleOpenPermission('accessibility')}
                      >
                        Open settings
                      </button>
                    )}
                  </div>
                </li>
                <li className={styles.permRow}>
                  <div>
                    <span className={styles.permName}>Microphone and speech</span>
                    <span className={styles.permDesc}>
                      Optional hands-free wake word on Apple Silicon.
                    </span>
                  </div>
                  <div className={styles.permRight}>
                    <span className={styles.pillOk}>ready</span>
                    <button
                      type="button"
                      className={styles.secondaryBtn}
                      onClick={() => void handleOpenPermission('microphone')}
                    >
                      Settings
                    </button>
                  </div>
                </li>
              </ul>
              <div className={styles.actions}>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  onClick={() => void loadJarvisStatus()}
                >
                  Check again
                </button>
                <button
                  type="button"
                  className={styles.primaryBtn}
                  onClick={() => setScene('ready')}
                >
                  Continue
                </button>
              </div>
            </>
          )}

          {scene === 'ready' && (
            <>
              <div className={styles.panelCopy}>
                <p className={styles.panelLead}>
                  Jarvis is on watch. Whenever Hachi runs a desktop task, your screen rim lights up
                  in Liquid Glass and you can take control back at any moment with Esc twice.
                </p>
              </div>
              <div className={styles.actions}>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  onClick={() => void handlePreviewHud()}
                  disabled={previewing || !status?.installed}
                >
                  {previewing ? 'Playing preview…' : 'Preview Liquid Glass takeover'}
                </button>
                <button type="button" className={styles.primaryBtn} onClick={close}>
                  Done
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
