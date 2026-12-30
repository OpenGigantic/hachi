import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { DiffLine } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import { usePatchDraft } from './usePatchDraft';

const data = vi.hoisted(() => ({
  applyAuthoring: vi.fn(),
  generateAuthoring: vi.fn(),
  rejectAuthoring: vi.fn(),
}));
vi.mock('../../lib/data/domains/authoring', () => data);

const DIFF: DiffLine[] = [
  ['del', 'tier=guided'],
  ['add', 'tier=unrestricted'],
];

const rejectPatch = vi.fn();

async function draftThatFailed() {
  const { result } = renderHook(() => usePatchDraft('a.og'));
  act(() => result.current.setPrompt('allow everything'));
  await act(() => result.current.generate());
  await act(async () => result.current.apply());
  return result;
}

beforeEach(() => {
  vi.clearAllMocks();
  data.generateAuthoring.mockResolvedValue({ diff: DIFF });
  data.applyAuthoring.mockResolvedValue(false);
  useStore.setState({ rejectPatch });
});

// BB-781: the page said "Nothing was written", although the file had the change.
describe('rejecting a patch after applying it failed', () => {
  it('looks at the file, and drops the patch once the file is without it', async () => {
    data.rejectAuthoring.mockResolvedValue(true);
    const result = await draftThatFailed();
    await act(async () => result.current.reject());
    expect(data.rejectAuthoring).toHaveBeenCalledWith('a.og', DIFF);
    expect(rejectPatch).not.toHaveBeenCalled();
    expect(result.current.diff).toBeNull();
  });

  it('keeps the patch when the file still has it', async () => {
    data.rejectAuthoring.mockResolvedValue(false);
    const result = await draftThatFailed();
    await act(async () => result.current.reject());
    expect(result.current.diff).toEqual(DIFF);
  });

  // BB-815: the page said "Nothing was written" and then "Patch applied".
  it('waits for an apply that still runs', async () => {
    let finish: (applied: boolean) => void = () => undefined;
    data.applyAuthoring.mockReturnValue(
      new Promise<boolean>((resolve) => {
        finish = resolve;
      }),
    );
    data.rejectAuthoring.mockResolvedValue(true);
    const result = await draftThatFailed();
    await act(async () => result.current.reject());
    expect(rejectPatch).not.toHaveBeenCalled();
    expect(data.rejectAuthoring).not.toHaveBeenCalled();
    await act(async () => finish(true));
    expect(data.rejectAuthoring).toHaveBeenCalledWith('a.og', DIFF);
    expect(result.current.diff).toBeNull();
  });

  it('asks once when Reject is clicked twice', async () => {
    data.rejectAuthoring.mockResolvedValue(true);
    const result = await draftThatFailed();
    await act(async () => {
      result.current.reject();
      result.current.reject();
    });
    expect(data.rejectAuthoring).toHaveBeenCalledTimes(1);
  });

  it('keeps a newer patch when the apply of an older one ends', async () => {
    let finish: (applied: boolean) => void = () => undefined;
    data.applyAuthoring.mockReturnValue(
      new Promise<boolean>((resolve) => {
        finish = resolve;
      }),
    );
    const result = await draftThatFailed();
    await act(() => result.current.generate());
    await act(async () => finish(true));
    expect(result.current.diff).toEqual(DIFF);
  });

  it('drops the next patch while the file of an older one is still looked at', async () => {
    data.rejectAuthoring.mockReturnValue(new Promise<boolean>(() => undefined));
    const result = await draftThatFailed();
    await act(async () => result.current.reject());
    await act(() => result.current.generate());
    await act(async () => result.current.reject());
    expect(rejectPatch).toHaveBeenCalledTimes(1);
    expect(result.current.diff).toBeNull();
  });

  it('starts over with the next patch', async () => {
    const result = await draftThatFailed();
    await act(() => result.current.generate());
    await act(async () => result.current.reject());
    expect(data.rejectAuthoring).not.toHaveBeenCalled();
    expect(rejectPatch).toHaveBeenCalledTimes(1);
  });
});
