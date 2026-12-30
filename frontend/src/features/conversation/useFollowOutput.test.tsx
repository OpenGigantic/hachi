import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useFollowOutput } from './useFollowOutput';

const VIEW = 500;
let height: number;
let resize: () => void;

/** A transcript in a view of 500 pixels. jsdom has no layout, so the test sets the height. */
function Transcript() {
  const { scrollRef, contentRef, isAway, onScroll, jumpToEnd } = useFollowOutput(false);
  return (
    <>
      <div ref={scrollRef} onScroll={onScroll} role="log">
        <div ref={contentRef} />
      </div>
      {isAway && (
        <button type="button" onClick={jumpToEnd}>
          To the end
        </button>
      )}
    </>
  );
}

function grow(by: number) {
  height += by;
  act(() => resize());
}

function scrollTo(top: number) {
  const log = screen.getByRole('log');
  log.scrollTop = top;
  fireEvent.scroll(log);
}

/** Return how much is below the view. */
const below = () => height - VIEW - screen.getByRole('log').scrollTop;

beforeEach(() => {
  height = 0;
  let top = 0;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(callback: () => void) {
        resize = callback;
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(() => height);
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(VIEW);
  vi.spyOn(HTMLElement.prototype, 'scrollTop', 'get').mockImplementation(() => top);
  vi.spyOn(HTMLElement.prototype, 'scrollTop', 'set').mockImplementation((next) => {
    top = Math.max(0, Math.min(next, height - VIEW));
  });
  render(<Transcript />);
  grow(2000);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('useFollowOutput (BB-464)', () => {
  it('keeps the end in view when something tall appears, such as an approval request', () => {
    expect(below()).toBe(0);
    grow(400);

    expect(below()).toBe(0);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('does not take growth for the reader scrolling up', () => {
    height += 400;
    fireEvent.scroll(screen.getByRole('log')); // From an earlier change, before the layout.
    act(() => resize());

    expect(below()).toBe(0);
  });

  it('does not take a request that goes away for the reader scrolling up', () => {
    grow(400);
    height -= 400;
    scrollTo(height - VIEW); // The browser moves the view up, because there is less to show.
    act(() => resize());
    grow(600);

    expect(below()).toBe(0);
  });

  it('leaves a reader who scrolled up where they are, and offers the way back', () => {
    scrollTo(900);
    grow(400);
    expect(screen.getByRole('log').scrollTop).toBe(900);

    fireEvent.click(screen.getByRole('button', { name: 'To the end' }));
    expect(below()).toBe(0);
    grow(400);
    expect(below()).toBe(0);
  });

  it('lets go at the first small step up, and follows again at the end', () => {
    scrollTo(1450);
    grow(30);
    expect(below()).toBe(80);
    scrollTo(1530);
    grow(400);

    expect(below()).toBe(0);
  });

  it('does not take a move of less than a pixel for the reader scrolling up (BB-1470)', () => {
    scrollTo(1499.4); // Fonts that arrive change the heights by fractions.
    grow(25);

    expect(below()).toBe(0);
  });

  it('lets go of a slow scroll up, of one pixel at a time', () => {
    for (const top of [1499, 1498, 1497]) scrollTo(top);
    grow(400);

    expect(screen.getByRole('log').scrollTop).toBe(1497);
  });
});
