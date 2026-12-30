// A page that can't be fetched while the gateway is away used to stay broken (BB-1464).

import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { checkGateway } from '../../lib/data/client';
import { PageError } from './PageError';

vi.mock('../../lib/data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/data/client')>()),
  checkGateway: vi.fn(),
}));

const reload = vi.fn();

function show(message: string) {
  return render(<PageError error={new Error(message)} reset={vi.fn()} />);
}

describe('a page that failed', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('location', { reload });
    sessionStorage.clear();
    reload.mockClear();
    vi.mocked(checkGateway).mockReset().mockResolvedValue(false);
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it.each([
    'Unable to preload CSS for /assets/memory-BJL8dWy4.css',
    'Failed to fetch dynamically imported module: http://127.0.0.1:8787/assets/memory.js',
    'Importing a module script failed.',
  ])('loads again once Hachi is back: %s', async (message) => {
    show(message);
    await act(() => vi.advanceTimersByTimeAsync(3_000));
    expect(reload).not.toHaveBeenCalled();

    vi.mocked(checkGateway).mockResolvedValue(true);
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('fetches the scripts of the page anew first, because WebKit remembers that they failed', async () => {
    const order: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (href: string, options: RequestInit) => {
        order.push(`${new URL(href).pathname} ${options.cache}`);
        throw new TypeError('Load failed');
      }),
    );
    reload.mockImplementationOnce(() => order.push('reload'));
    vi.mocked(checkGateway).mockResolvedValue(true);
    const link = document.createElement('link');
    link.rel = 'modulepreload';
    link.href = 'http://127.0.0.1:8787/assets/OgExplainer.js';
    document.head.append(link);

    show('Importing a module script failed.');
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    link.remove();

    expect(order).toEqual(['/assets/OgExplainer.js reload', 'reload']);
  });

  it('does not load again and again when the page keeps failing', async () => {
    vi.mocked(checkGateway).mockResolvedValue(true);
    const first = show('Unable to preload CSS for /assets/gone.css');
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    first.unmount();

    show('Unable to preload CSS for /assets/gone.css');
    await act(() => vi.advanceTimersByTimeAsync(5_000));

    expect(reload).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Load again' })).toBeTruthy();
  });

  it('leaves an error in the page itself to you', async () => {
    vi.mocked(checkGateway).mockResolvedValue(true);
    show("Cannot read properties of undefined (reading 'map')");
    await act(() => vi.advanceTimersByTimeAsync(5_000));

    expect(reload).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain("This page didn't load");
  });
});
