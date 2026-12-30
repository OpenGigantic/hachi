import { cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { JarvisMeshOrb } from './JarvisMeshOrb';

let frames: FrameRequestCallback[] = [];
let setInView: (isIntersecting: boolean) => void = () => {};

/** Runs up to `count` frames, and returns how many the orb asked for. */
function runFrames(count: number): number {
  let ran = 0;
  while (ran < count) {
    const frame = frames.shift();
    if (!frame) break;
    frame(performance.now());
    ran += 1;
  }
  return ran;
}

beforeEach(() => {
  frames = [];
  // jsdom has no canvas, so every drawing call goes to a function that does nothing.
  const gradient = { addColorStop: () => {} };
  const context = new Proxy({}, { get: () => () => gradient, set: () => true });
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
    context as CanvasRenderingContext2D,
  );
  vi.stubGlobal('requestAnimationFrame', (frame: FrameRequestCallback) => frames.push(frame));
  vi.stubGlobal('cancelAnimationFrame', () => {
    frames = [];
  });
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(notify: (entries: Array<{ isIntersecting: boolean }>) => void) {
        setInView = (isIntersecting) => notify([{ isIntersecting }]);
      }
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('Jarvis orb', () => {
  it('draws one frame while nothing runs', () => {
    render(<JarvisMeshOrb mode="ready" />);
    expect(runFrames(5)).toBe(1);
  });

  it('spins while something runs, but only in view', () => {
    render(<JarvisMeshOrb mode="ready" isAnimated />);
    setInView(true);
    expect(runFrames(5)).toBe(5);

    setInView(false);
    expect(runFrames(5)).toBe(0);
  });

  it('draws one frame when you prefer reduced motion', () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }));
    render(<JarvisMeshOrb mode="ready" isAnimated />);
    expect(runFrames(5)).toBe(1);
  });
});
