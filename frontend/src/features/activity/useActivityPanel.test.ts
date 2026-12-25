import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';
import { sessions } from '../../lib/data/fixtures';
import { useStore } from '../../lib/store/store';
import { ACTIVITY_OPEN_KEY, useActivityPanel } from './useActivityPanel';

const INITIAL = useStore.getState();

beforeEach(() => {
  localStorage.removeItem(ACTIVITY_OPEN_KEY);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.removeItem(ACTIVITY_OPEN_KEY);
  useStore.setState(INITIAL, true);
});

describe('useActivityPanel', () => {
  it('starts open once you have a conversation', () => {
    useStore.setState({ sessions });

    expect(renderHook(() => useActivityPanel()).result.current.open).toBe(true);
  });

  it('starts closed before your first conversation', () => {
    useStore.setState({ sessions: [] });

    expect(renderHook(() => useActivityPanel()).result.current.open).toBe(false);
  });

  it('remembers that you closed it', () => {
    useStore.setState({ sessions });
    const first = renderHook(() => useActivityPanel());

    act(() => first.result.current.toggle());

    expect(first.result.current.open).toBe(false);
    expect(localStorage.getItem(ACTIVITY_OPEN_KEY)).toBe('0');
    expect(renderHook(() => useActivityPanel()).result.current.open).toBe(false);
  });

  it('saves the open default once conversations load, so the next load opens at once', () => {
    useStore.setState({ sessions: [] });
    const hook = renderHook(() => useActivityPanel());
    expect(hook.result.current.open).toBe(false);

    act(() => useStore.setState({ sessions }));

    expect(hook.result.current.open).toBe(true);
    expect(localStorage.getItem(ACTIVITY_OPEN_KEY)).toBe('1');
    useStore.setState({ sessions: [] });
    expect(renderHook(() => useActivityPanel()).result.current.open).toBe(true);
  });

  it('keeps your choice over the first-visit default', () => {
    localStorage.setItem(ACTIVITY_OPEN_KEY, '1');
    useStore.setState({ sessions: [] });

    expect(renderHook(() => useActivityPanel()).result.current.open).toBe(true);
  });

  it('still toggles when the browser refuses storage', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied');
    });
    useStore.setState({ sessions });
    const hook = renderHook(() => useActivityPanel());

    expect(hook.result.current.open).toBe(true);
    act(() => hook.result.current.toggle());
    expect(hook.result.current.open).toBe(false);
  });
});
