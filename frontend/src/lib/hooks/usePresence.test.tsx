import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import { usePresence } from './usePresence';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function Panel({ isOpen }: { isOpen: boolean }) {
  const { isPresent, isShown } = usePresence(isOpen, 300);
  return isPresent ? <output>{isShown ? 'shown' : 'sliding'}</output> : null;
}

/** Runs the two animation frames the hook waits for before it opens. */
function nextFrames() {
  act(() => {
    vi.advanceTimersByTime(40);
  });
}

describe('usePresence', () => {
  it('mounts closed, then opens a frame later so the opening can animate', () => {
    vi.useFakeTimers();
    const { rerender } = render(<Panel isOpen={false} />);
    expect(screen.queryByRole('status')).toBeNull();

    rerender(<Panel isOpen />);
    expect(screen.getByRole('status').textContent).toBe('sliding');

    nextFrames();
    expect(screen.getByRole('status').textContent).toBe('shown');
  });

  it('stays while it slides away, then unmounts', () => {
    vi.useFakeTimers();
    const { rerender } = render(<Panel isOpen />);

    rerender(<Panel isOpen={false} />);
    expect(screen.getByRole('status').textContent).toBe('sliding');

    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('shows at once when it is open from the start', () => {
    render(<Panel isOpen />);

    expect(screen.getByRole('status').textContent).toBe('shown');
  });
});
