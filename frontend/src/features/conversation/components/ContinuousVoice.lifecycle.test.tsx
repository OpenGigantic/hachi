import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ContinuousVoice from './ContinuousVoice';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function audioDevices() {
  let finishResume: () => void = () => {};
  const suspended = new Promise<void>((resolve) => {
    finishResume = resolve;
  });
  const resume = vi.fn(() => suspended);
  const stopTrack = vi.fn();
  const startRecorder = vi.fn();
  vi.stubGlobal(
    'requestAnimationFrame',
    vi.fn(() => 1),
  );
  vi.stubGlobal('cancelAnimationFrame', vi.fn());
  vi.stubGlobal(
    'AudioContext',
    class {
      state = 'suspended';
      resume = resume;
      close = async () => {};
      createAnalyser = () => ({ fftSize: 0 });
      createMediaStreamSource = () => ({ connect: () => {} });
    },
  );
  vi.stubGlobal(
    'MediaRecorder',
    class {
      state = 'inactive';
      start = startRecorder;
      static isTypeSupported = () => true;
    },
  );
  const stream = { getTracks: () => [{ readyState: 'live', stop: stopTrack }] };
  const getUserMedia = vi.fn<() => Promise<typeof stream>>().mockResolvedValue(stream);
  const mediaDevices = { getUserMedia };
  const restore = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices');
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: mediaDevices });
  return {
    finishResume,
    getUserMedia,
    stream,
    resume,
    startRecorder,
    stopTrack,
    restore: () => {
      if (restore) Object.defineProperty(navigator, 'mediaDevices', restore);
      else Reflect.deleteProperty(navigator, 'mediaDevices');
    },
  };
}

function voice(open: boolean) {
  return (
    <ContinuousVoice
      open={open}
      gatewayReady
      streaming={false}
      assistantText=""
      onTranscript={() => {}}
      onClose={() => {}}
    />
  );
}

describe('Continuous voice while the microphone resumes', () => {
  it('does not start recording after the overlay closes', async () => {
    const devices = audioDevices();
    try {
      const { rerender } = render(voice(true));
      await act(async () => {});
      expect(devices.resume).toHaveBeenCalledOnce();
      rerender(voice(false));
      await act(async () => devices.finishResume());
      expect(devices.stopTrack).toHaveBeenCalledOnce();
      expect(devices.startRecorder).not.toHaveBeenCalled();
    } finally {
      devices.restore();
    }
  });

  it('stops the stream if permission resolves after the overlay closes', async () => {
    const devices = audioDevices();
    try {
      let allowMicrophone: () => void = () => {};
      devices.getUserMedia.mockReturnValueOnce(
        new Promise((resolve) => {
          allowMicrophone = () => resolve(devices.stream);
        }),
      );
      const { rerender } = render(voice(true));
      rerender(voice(false));
      await act(async () => allowMicrophone());
      expect(devices.stopTrack).toHaveBeenCalledOnce();
      expect(devices.resume).not.toHaveBeenCalled();
      expect(devices.startRecorder).not.toHaveBeenCalled();
    } finally {
      devices.restore();
    }
  });

  it('shows a microphone error for the current request', async () => {
    const devices = audioDevices();
    try {
      devices.getUserMedia.mockRejectedValueOnce(new DOMException('', 'NotAllowedError'));
      render(voice(true));
      expect(await screen.findByText('Microphone access denied')).toBeTruthy();
      expect(devices.startRecorder).not.toHaveBeenCalled();
    } finally {
      devices.restore();
    }
  });

  it('only starts one recorder when the overlay reopens during resume', async () => {
    const devices = audioDevices();
    try {
      const { rerender } = render(voice(true));
      await act(async () => {});
      rerender(voice(false));
      rerender(voice(true));
      await act(async () => {});
      expect(devices.resume).toHaveBeenCalledTimes(2);
      await act(async () => devices.finishResume());
      expect(devices.startRecorder).toHaveBeenCalledOnce();
    } finally {
      devices.restore();
    }
  });

  it('says the browser cannot record sound when it has no MediaRecorder', async () => {
    const devices = audioDevices();
    try {
      vi.stubGlobal('MediaRecorder', undefined);
      render(voice(true));
      expect(await screen.findByText("This browser can't record sound")).toBeTruthy();
      expect(devices.getUserMedia).not.toHaveBeenCalled();
    } finally {
      devices.restore();
    }
  });

  it('does not start recording while muted, and starts after unmuting', async () => {
    const devices = audioDevices();
    try {
      render(voice(true));
      await act(async () => {});
      expect(devices.resume).toHaveBeenCalledOnce();
      fireEvent.click(screen.getByRole('button', { name: 'Mute' }));
      await act(async () => devices.finishResume());
      expect(devices.startRecorder).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Resume listening' }));
      await act(async () => {});
      expect(devices.startRecorder).toHaveBeenCalledOnce();
    } finally {
      devices.restore();
    }
  });
});
