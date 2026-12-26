import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, renderHook } from '@testing-library/react';
import { useStore } from '../store/store';
import { useGatewayHeartbeat } from './useGatewayHeartbeat';

const INITIAL = useStore.getState();
const fetchMock = vi.fn<typeof fetch>();
const onReturn = vi.fn();
let visibility: DocumentVisibilityState = 'visible';

const up = () => fetchMock.mockImplementation(async () => new Response('{}', { status: 200 }));
const down = () => fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));

async function pass(seconds: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(seconds * 1000);
  });
}

function setVisibility(state: DocumentVisibilityState) {
  visibility = state;
  document.dispatchEvent(new Event('visibilitychange'));
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('fetch', fetchMock);
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
  visibility = 'visible';
  up();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockReset();
  onReturn.mockReset();
  useStore.setState(INITIAL, true);
});

describe('The connection state of an idle page (BB-452)', () => {
  it('notices within seconds that the gateway stopped, and that it is back', async () => {
    renderHook(() => useGatewayHeartbeat(true, onReturn));
    await pass(15);
    expect(useStore.getState().reconnecting).toBe(false);

    down();
    await pass(15);
    expect(useStore.getState().reconnecting).toBe(true);
    expect(onReturn).not.toHaveBeenCalled();

    up();
    await pass(5);
    expect(useStore.getState().reconnecting).toBe(false);
    expect(onReturn).toHaveBeenCalledOnce();
  });

  it('asks nothing while the page is hidden, and at once when it is shown again', async () => {
    renderHook(() => useGatewayHeartbeat(true, onReturn));
    setVisibility('hidden');
    await pass(120);
    expect(fetchMock).not.toHaveBeenCalled();

    down();
    setVisibility('visible');
    await pass(0);
    expect(useStore.getState().reconnecting).toBe(true);
  });

  it('asks one question at a time', async () => {
    fetchMock.mockImplementation(() => new Promise(() => undefined));
    renderHook(() => useGatewayHeartbeat(true, onReturn));
    await pass(120);

    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it('stops with the page, and never starts on sample data', async () => {
    const { unmount } = renderHook(() => useGatewayHeartbeat(true, onReturn));
    unmount();
    renderHook(() => useGatewayHeartbeat(false, onReturn));
    await pass(120);

    expect(fetchMock).not.toHaveBeenCalled();
  });
});
