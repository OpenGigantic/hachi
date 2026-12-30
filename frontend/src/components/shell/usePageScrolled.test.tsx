import { Profiler } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { usePageScrolled } from './usePageScrolled';

afterEach(cleanup);

function Shell({ path }: { path: string }) {
  const isScrolled = usePageScrolled('page', path);
  return (
    <>
      <output>{isScrolled ? 'scrolled' : 'at top'}</output>
      <div id="page">
        <div data-testid="feed" />
        <div data-testid="tabs" />
      </div>
      <div data-testid="menu" />
    </>
  );
}

/** Gives `el` a size jsdom doesn't compute, then scrolls it to `top`. */
function scroll(el: HTMLElement, top: number, { tall = true } = {}) {
  Object.defineProperty(el, 'clientHeight', { configurable: true, value: 400 });
  Object.defineProperty(el, 'scrollHeight', { configurable: true, value: tall ? 1200 : 400 });
  act(() => {
    el.scrollTop = top;
    fireEvent.scroll(el);
  });
}

describe('usePageScrolled', () => {
  it('turns on when the page scrolls down and off back at its top', () => {
    render(<Shell path="/" />);
    expect(screen.getByRole('status').textContent).toBe('at top');

    scroll(screen.getByTestId('feed'), 120);
    expect(screen.getByRole('status').textContent).toBe('scrolled');

    scroll(screen.getByTestId('feed'), 0);
    expect(screen.getByRole('status').textContent).toBe('at top');
  });

  it('ignores scrolling outside the page', () => {
    render(<Shell path="/" />);

    scroll(screen.getByTestId('menu'), 120);

    expect(screen.getByRole('status').textContent).toBe('at top');
  });

  it('ignores a row that scrolls sideways inside a scrolled page', () => {
    render(<Shell path="/" />);
    scroll(screen.getByTestId('feed'), 120);

    scroll(screen.getByTestId('tabs'), 0, { tall: false });

    expect(screen.getByRole('status').textContent).toBe('scrolled');
  });

  it('renders again only when the page leaves its top or comes back to it', () => {
    const onRender = vi.fn();
    render(
      <Profiler id="shell" onRender={onRender}>
        <Shell path="/" />
      </Profiler>,
    );
    scroll(screen.getByTestId('feed'), 40);
    scroll(screen.getByTestId('feed'), 60); // React looks once more after a change.
    onRender.mockClear();

    for (const top of [80, 120, 160]) scroll(screen.getByTestId('feed'), top);
    expect(onRender).not.toHaveBeenCalled();

    scroll(screen.getByTestId('feed'), 0);
    expect(onRender).toHaveBeenCalledOnce();
  });

  it('starts a new page at its top', () => {
    const { rerender } = render(<Shell path="/" />);
    scroll(screen.getByTestId('feed'), 120);

    rerender(<Shell path="/work" />);

    expect(screen.getByRole('status').textContent).toBe('at top');
  });
});
