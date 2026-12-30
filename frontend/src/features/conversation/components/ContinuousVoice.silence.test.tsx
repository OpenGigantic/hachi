// When an utterance counts as finished: after the same silence on every screen.

import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ContinuousVoice from './ContinuousVoice';

/** Half a second of speech, in milliseconds. */
const SPEECH = 500;

let now: number;
let isLoud: boolean;
let drawFrame: FrameRequestCallback | undefined;
const stopRecorder = vi.fn();
const mediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices');

beforeEach(async () => {
  now = 1000;
  isLoud = false;
  drawFrame = undefined;
  stopRecorder.mockReset();
  let isFirst = true;
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    if (isFirst) {
      isFirst = false;
      callback(now); // WebKit can draw before React has rendered (BB-1485).
    } else {
      drawFrame = callback;
    }
    return 1;
  });
  vi.stubGlobal('cancelAnimationFrame', () => {
    drawFrame = undefined;
  });
  vi.stubGlobal(
    'AudioContext',
    class {
      state = 'running';
      close = async () => {};
      createMediaStreamSource = () => ({ connect: () => {} });
      createAnalyser = () => ({
        fftSize: 0,
        frequencyBinCount: 4,
        getByteTimeDomainData: (data: Uint8Array) => data.fill(isLoud ? 200 : 128),
      });
    },
  );
  vi.stubGlobal(
    'MediaRecorder',
    class {
      state = 'inactive';
      static isTypeSupported = () => true;
      start = () => {
        this.state = 'recording';
      };
      stop = () => {
        this.state = 'inactive';
        stopRecorder();
      };
    },
  );
  const stream = { getTracks: () => [{ readyState: 'live', stop: () => {} }] };
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: async () => stream },
  });
  render(
    <ContinuousVoice
      open
      gatewayReady
      streaming={false}
      assistantText=""
      onTranscript={() => {}}
      onClose={() => {}}
    />,
  );
  await act(async () => {});
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  if (mediaDevices) Object.defineProperty(navigator, 'mediaDevices', mediaDevices);
  else Reflect.deleteProperty(navigator, 'mediaDevices');
});

function nextFrame(after: number) {
  now += after;
  const draw = drawFrame;
  drawFrame = undefined;
  draw?.(now);
}

/** Speak, then be quiet, and return how long it takes until the utterance is finished. */
function silenceUntilStop(frame: number): number {
  isLoud = true;
  for (let spoken = 0; spoken < SPEECH; spoken += frame) nextFrame(frame);
  isLoud = false;
  let quiet = 0;
  while (stopRecorder.mock.calls.length === 0 && quiet < 5000) {
    nextFrame(frame);
    quiet += frame;
  }
  return quiet;
}

describe('the silence that ends an utterance (BB-1468)', () => {
  it.each([30, 60, 120, 240])('is as long on a screen of %i Hz', (rate) => {
    const frame = 1000 / rate;

    const quiet = silenceUntilStop(frame);

    // 25 frames at 60 Hz, or up to a frame more on a slower screen.
    expect(quiet).toBeGreaterThan(400);
    expect(quiet).toBeLessThanOrEqual(410 + frame);
  });

  it('does not count the time in which the page was hidden', () => {
    isLoud = true;
    for (let i = 0; i < 30; i += 1) nextFrame(16);
    isLoud = false;

    nextFrame(4000); // A hidden page gets no frames, and may have missed speech.
    expect(stopRecorder).not.toHaveBeenCalled();

    for (let i = 0; i < 30; i += 1) nextFrame(16);
    expect(stopRecorder).toHaveBeenCalledOnce();
  });
});
