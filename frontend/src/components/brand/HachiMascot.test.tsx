import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HachiMascot, type MascotState } from './HachiMascot';

afterEach(cleanup);

function stillDrawing(state: MascotState) {
  const { container } = render(<HachiMascot state={state} reduceMotion />);
  return Array.from(container.querySelectorAll('path'), (path) => path.getAttribute('d'));
}

it('distinguishes work from watch without motion or decorative cues', () => {
  expect(stillDrawing('working')).not.toEqual(stillDrawing('on-watch'));
});

describe('the mascot at rest', () => {
  let isFocused: boolean;

  beforeEach(() => {
    vi.useFakeTimers();
    isFocused = true;
    vi.spyOn(document, 'hasFocus').mockImplementation(() => isFocused);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const isBlinking = () => document.querySelector('[data-blink="true"]') !== null;

  /** Return how often the eyes shut in a minute. */
  function blinksInAMinute(): number {
    let blinks = 0;
    let wasShut = isBlinking();
    for (let ms = 0; ms < 60_000; ms += 50) {
      act(() => vi.advanceTimersByTime(50));
      if (isBlinking() && !wasShut) blinks += 1;
      wasShut = isBlinking();
    }
    return blinks;
  }

  function setFocus(next: boolean) {
    isFocused = next;
    act(() => void window.dispatchEvent(new Event(next ? 'focus' : 'blur')));
  }

  it('blinks now and then while its eyes are open', () => {
    const { rerender } = render(<HachiMascot state="on-watch" />);
    expect(blinksInAMinute()).toBeGreaterThan(3);
    expect(blinksInAMinute()).toBeLessThan(12);

    rerender(<HachiMascot state="done" />);
    expect(blinksInAMinute()).toBe(0);
  });

  it('keeps still while you use another window, and goes on when you come back', () => {
    const { container } = render(<HachiMascot state="on-watch" />);
    const mascot = container.firstElementChild;
    expect(mascot?.getAttribute('data-paused')).toBeNull();

    setFocus(false);
    expect(mascot?.getAttribute('data-paused')).toBe('true');
    expect(blinksInAMinute()).toBe(0);

    setFocus(true);
    expect(mascot?.getAttribute('data-paused')).toBeNull();
    expect(blinksInAMinute()).toBeGreaterThan(3);
  });

  it('never moves when it is asked not to', () => {
    render(<HachiMascot state="on-watch" reduceMotion />);
    expect(blinksInAMinute()).toBe(0);
  });

  it('starts to breathe again at each change of state', () => {
    const { container, rerender } = render(<HachiMascot state="on-watch" />);
    const first = container.querySelector('svg');
    rerender(<HachiMascot state="on-watch" />);
    expect(container.querySelector('svg')).toBe(first);

    // An animation that has run its cycles starts again only on a new element.
    rerender(<HachiMascot state="working" />);
    expect(container.querySelector('svg')).not.toBe(first);
  });
});
