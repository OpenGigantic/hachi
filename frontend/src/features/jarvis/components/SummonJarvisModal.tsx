import { type ReactNode, useCallback, useEffect, useId, useState } from 'react';
import { Modal } from '../../../components/ui/Modal';
import { useStore } from '../../../lib/store/store';
import {
  type JarvisInstallProgress,
  type JarvisModelProgress,
  loadJarvisStatus,
  previewJarvisHud,
  requestJarvisPermissions,
  streamJarvisInstall,
  streamJarvisModelPull,
} from '../data';
import { firstStep, type JarvisStep } from '../steps';
import type { JarvisSettingsPane, JarvisStatus } from '../store';
import { usePermissionChecks } from '../usePermissionChecks';
import { type Failure, useStreamRun } from '../useStreamRun';
import { InstallStep } from './InstallStep';
import { type FooterAction, JarvisSetupLayout } from './JarvisSetupLayout';
import { ModelsStep } from './ModelsStep';
import { PermissionsStep } from './PermissionsStep';
import { ReadyStep } from './ReadyStep';
import { SetupError } from './SetupError';

const DEFAULT_MODEL_ID = 'mlx-community/Qwen3.5-9B-4bit';
const PREVIEW_SECONDS = 4;

interface StepView {
  body: ReactNode;
  primary?: FooterAction;
  secondary?: FooterAction;
}

/** The setup dialog. It stays mounted while closed, so an install or a download goes on. */
export function SummonJarvisModal() {
  const isOpen = useStore((s) => s.jarvisOpen);
  const status = useStore((s) => s.jarvisStatus);
  const setJarvisOpen = useStore((s) => s.setJarvisOpen);
  const showToast = useStore((s) => s.showToast);
  const titleId = useId();

  // Null follows the status, until the first check is back or you pick a step.
  const [chosenStep, setChosenStep] = useState<JarvisStep | null>(null);
  const [check, setCheck] = useState({ isRunning: false, hasFailed: false });
  const [preview, setPreview] = useState<{ isRunning: boolean; failure: Failure | null }>({
    isRunning: false,
    failure: null,
  });
  const install = useStreamRun<JarvisInstallProgress>((onEvent, signal) =>
    streamJarvisInstall(onEvent, { signal }),
  );
  const download = useStreamRun<JarvisModelProgress>((onEvent, signal) =>
    streamJarvisModelPull(status?.local_model.model_id ?? DEFAULT_MODEL_ID, onEvent, signal),
  );

  const checkStatus = useCallback(async (signal?: AbortSignal) => {
    setCheck((prev) => ({ ...prev, isRunning: true }));
    const fresh = await loadJarvisStatus(signal);
    if (signal?.aborted) return;
    setCheck({ isRunning: false, hasFailed: !fresh });
    if (fresh) setChosenStep((prev) => prev ?? firstStep(fresh));
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    const closed = new AbortController();
    void checkStatus(closed.signal);
    return () => closed.abort();
  }, [isOpen, checkStatus]);

  const step = status?.installed ? (chosenStep ?? firstStep(status)) : 'install';
  usePermissionChecks(isOpen && step === 'permissions' && !check.isRunning);

  if (!isOpen) return null;

  function close() {
    // A run that goes on, or ends while the dialog is closed, is what you come back to.
    setChosenStep(install.isRunning ? 'install' : download.isRunning ? 'models' : null);
    setJarvisOpen(false);
  }

  async function runInstall() {
    setChosenStep('install');
    if (await install.start()) setChosenStep((prev) => (prev === 'install' ? 'models' : prev));
  }

  function stopInstall() {
    install.stop();
    void loadJarvisStatus();
  }

  async function playPreview() {
    setPreview({ isRunning: true, failure: null });
    const result = await previewJarvisHud(PREVIEW_SECONDS);
    setPreview({
      isRunning: false,
      failure: result?.ok ? null : { details: result?.detail ?? '' },
    });
    if (result?.ok) {
      showToast('Liquid Glass takeover preview complete. You hold the leash.', 'success');
    }
  }

  function openSettings(pane: JarvisSettingsPane) {
    void requestJarvisPermissions({
      // macOS lists an app under these two only after the app has asked.
      requestPrompt: pane === 'screen' || pane === 'input_monitoring',
      openSettings: pane,
    });
  }

  function uncheckedView(): StepView {
    if (!check.hasFailed) return { body: <p>Checking Jarvis on this Mac.</p> };
    return {
      body: <SetupError summary="Hachi can't check Jarvis, because the gateway doesn't answer." />,
      primary: { label: 'Try again', onClick: () => void checkStatus(), isBusy: check.isRunning },
    };
  }

  function installView(current: JarvisStatus): StepView {
    const body = <InstallStep status={current} install={install} />;
    const start = () => void runInstall();
    if (install.isRunning) {
      return {
        body,
        secondary: { label: 'Stop', onClick: stopInstall },
        primary: { label: 'Installing', onClick: start, isBusy: true },
      };
    }
    if (current.installed) {
      return {
        body,
        // A reinstall would replace the program that runs the download.
        secondary: download.isRunning
          ? undefined
          : { label: install.failure ? 'Try again' : 'Reinstall', onClick: start },
        primary: { label: 'Continue', onClick: () => setChosenStep('models') },
      };
    }
    const label = install.failure ? 'Try again' : 'Install Jarvis companion';
    return { body, primary: { label, onClick: start } };
  }

  function modelsView(current: JarvisStatus): StepView {
    const body = <ModelsStep model={current.local_model} download={download} />;
    const goOn = () => setChosenStep('permissions');
    if (download.isRunning) {
      return {
        body,
        secondary: { label: 'Stop download', onClick: download.stop },
        primary: { label: 'Continue', onClick: goOn },
      };
    }
    if (current.local_model.installed) {
      return { body, primary: { label: 'Continue', onClick: goOn } };
    }
    return {
      body,
      secondary: { label: 'Skip, use cloud and local OCR', onClick: goOn },
      primary: {
        label: download.failure ? 'Try again' : 'Download local vision model',
        onClick: () => void download.start(),
      },
    };
  }

  function readyView({ permissions }: JarvisStatus): StepView {
    return {
      body: (
        <ReadyStep
          permissions={permissions}
          isPreviewing={preview.isRunning}
          previewFailure={preview.failure}
        />
      ),
      secondary: {
        label: preview.isRunning ? 'Playing preview' : 'Preview Liquid Glass takeover',
        onClick: () => void playPreview(),
        isBusy: preview.isRunning,
      },
      primary: permissions.all_required_granted
        ? { label: 'Done', onClick: close }
        : { label: 'Back to permissions', onClick: () => setChosenStep('permissions') },
    };
  }

  function view(): StepView {
    if (!status) return uncheckedView();
    switch (step) {
      case 'install':
        return installView(status);
      case 'models':
        return modelsView(status);
      case 'permissions':
        return {
          body: <PermissionsStep permissions={status.permissions} onOpenSettings={openSettings} />,
          primary: { label: 'Continue', onClick: () => setChosenStep('ready') },
        };
      case 'ready':
        return readyView(status);
    }
  }

  const { body, primary, secondary } = view();
  return (
    <Modal onClose={close} titleId={titleId} width={600}>
      <JarvisSetupLayout
        titleId={titleId}
        step={step}
        isInstalled={status?.installed ?? false}
        onStep={setChosenStep}
        onClose={close}
        primary={primary}
        secondary={secondary}
      >
        {body}
      </JarvisSetupLayout>
    </Modal>
  );
}
