// Regression tests for BB-202: a target's source that arrives after the
// selection moved on must not replace the source on screen, or the editor opens
// on the old target's text and Save writes it into the new target.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiGetMock = vi.fn();
const apiSendMock = vi.fn();
vi.mock('../client', () => ({
  USE_MOCKS: false,
  apiGet: (path: string) => apiGetMock(path),
  apiSend: (method: string, path: string, body?: unknown) => apiSendMock(method, path, body),
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
  API_BASE: '/api',
  authHeaders: () => ({}),
  ApiError: class ApiError extends Error {
    constructor(
      message: string,
      readonly status: number,
    ) {
      super(message);
    }
  },
}));

import { ApiError } from '../client';
import {
  applyAuthoring,
  loadAuthoringSource,
  rejectAuthoring,
  revertAuthoring,
  saveAuthoringSource,
} from './authoring';
import { useStore } from '../../store/store';
import type { AuthTarget, DiffLine } from '../types';

const INITIAL = useStore.getState();

const TARGETS: AuthTarget[] = [
  { name: 'a.og', path: 'a.og', kind: 'skill', dirty: false },
  { name: 'b.og', path: 'b.og', kind: 'skill', dirty: false },
];

const B_SOURCE: DiffLine[] = [['', 'node b']];

/** A promise the test settles by hand, to answer a request after the selection moved. */
function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

beforeEach(() => {
  apiGetMock.mockReset();
  apiSendMock.mockReset();
  useStore.setState({ authTargets: TARGETS, authSel: 'a.og', authSource: [] });
});

afterEach(() => {
  useStore.setState(INITIAL, true);
});

describe('loadAuthoringSource (BB-202)', () => {
  it("shows the selected target's source", async () => {
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a\n  pass: 3' });
    await loadAuthoringSource('a.og');
    expect(useStore.getState().authSource).toEqual([
      ['', 'node a'],
      ['', '  pass: 3'],
    ]);
  });

  it('keeps the source on screen when the answer is for a target you left', async () => {
    const slow = deferred<{ name: string; source: string }>();
    apiGetMock.mockReturnValue(slow.promise);
    const loading = loadAuthoringSource('a.og');
    useStore.setState({ authSel: 'b.og', authSource: B_SOURCE });
    slow.resolve({ name: 'a.og', source: 'node a' });
    const result = await loading;
    expect(useStore.getState().authSource).toEqual(B_SOURCE);
    expect(result.source).toBe('node a');
  });

  it('keeps the source on screen when a save finishes after you switched targets', async () => {
    const slow = deferred<{ ok: boolean }>();
    apiSendMock.mockReturnValue(slow.promise);
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a, edited' });
    const saving = saveAuthoringSource('a.og', 'node a, edited', 'node a');
    useStore.setState({ authSel: 'b.og', authSource: B_SOURCE });
    slow.resolve({ ok: true });
    expect(await saving).toEqual({ ok: true });
    expect(useStore.getState().authSource).toEqual(B_SOURCE);
  });
});

describe('applyAuthoring and revertAuthoring (BB-202)', () => {
  it('marks the target the patch was applied to, even after you switched', async () => {
    const slow = deferred<{ ok: boolean; reindexed_ms: number }>();
    apiSendMock.mockReturnValue(slow.promise);
    apiGetMock.mockResolvedValue([]);
    const applying = applyAuthoring('a.og');
    useStore.setState({ authSel: 'b.og' });
    slow.resolve({ ok: true, reindexed_ms: 5 });
    await applying;
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/authoring/targets/a.og/apply', {});
    expect(useStore.getState().authAppliedTarget).toBe('a.og');
  });

  it('leaves another target applied when a revert finishes', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    apiGetMock.mockResolvedValue([]);
    useStore.setState({ authSel: 'b.og', authAppliedTarget: 'b.og' });
    await revertAuthoring('a.og');
    expect(useStore.getState().authAppliedTarget).toBe('b.og');
  });

  it('clears the applied mark of the target it reverted', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    apiGetMock.mockResolvedValue([]);
    useStore.setState({ authSel: 'b.og', authAppliedTarget: 'a.og' });
    await revertAuthoring('a.og');
    expect(useStore.getState().authAppliedTarget).toBeNull();
  });
});

describe('applyAuthoring result (BB-203)', () => {
  it('reports success', async () => {
    apiSendMock.mockResolvedValue({ ok: true, reindexed_ms: 5 });
    apiGetMock.mockResolvedValue([]);
    expect(await applyAuthoring('a.og')).toBe(true);
  });

  it('reports a failure and leaves the target unapplied', async () => {
    apiSendMock.mockRejectedValue(new Error('No pending proposal'));
    expect(await applyAuthoring('a.og')).toBe(false);
    expect(useStore.getState().authAppliedTarget).toBeNull();
  });
});

// BB-781: the gateway can write a patch and then fail, when an open chat can't restart.
describe('rejectAuthoring', () => {
  const PATCH: DiffLine[] = [
    ['', 'node a'],
    ['del', 'tier=guided'],
    ['add', 'tier=unrestricted'],
  ];

  it('takes back a patch that reached the file', async () => {
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    apiSendMock.mockResolvedValue({ ok: true });
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/authoring/targets/a.og/revert', {});
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      'Rejected. The change was already in the file, and Hachi took it back',
    );
  });

  it('does not call a patch applied after taking it back', async () => {
    useStore.setState({ authAppliedTarget: 'a.og' });
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    apiSendMock.mockResolvedValue({ ok: true });
    await rejectAuthoring('a.og', PATCH);
    expect(useStore.getState().authAppliedTarget).toBeNull();
  });

  it('changes nothing when the patch never reached the file', async () => {
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(apiSendMock).not.toHaveBeenCalled();
    expect(useStore.getState().toasts.at(-1)?.message).toBe('Rejected. Nothing was written');
  });

  it('says so when the file is restored, but a chat could not restart', async () => {
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    apiSendMock.mockRejectedValue(new ApiError('The change is saved, but 1 open chat...', 503));
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      "Rejected, and the file is as before. An open chat couldn't restart, so restart Hachi",
    );
  });

  it('does not say that nothing was written when the file has a third text', async () => {
    const source = 'node a\ntier=unrestricted\nedited=yes\n';
    apiGetMock.mockResolvedValue({ name: 'a.og', source });
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(apiSendMock).not.toHaveBeenCalled();
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      'The file has changed since then, so Hachi left it as it is. Check it for this change',
    );
  });

  it('puts the old text back when Hachi was restarted since', async () => {
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    apiSendMock
      .mockRejectedValueOnce(new ApiError('Nothing to revert.', 400))
      .mockResolvedValue({ ok: true });
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(apiSendMock).toHaveBeenLastCalledWith('POST', '/authoring/targets/a.og/source', {
      content: 'node a\ntier=guided\n',
      original: 'node a\ntier=unrestricted\n',
    });
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      'Rejected. The change was already in the file, and Hachi took it back',
    );
  });

  // BB-815: any other text counted as the old one.
  it('does not say that the file is as before when somebody else changed it', async () => {
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=unrestricted\nedited=yes\n' });
    apiSendMock.mockRejectedValue(new ApiError('This file changed since.', 409));
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      'The file has changed since then, so Hachi left it as it is. Check it for this change',
    );
  });

  it('does not make up a reason when only the answer was lost', async () => {
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'node a\ntier=unrestricted\n' })
      .mockResolvedValue({ name: 'a.og', source: 'node a\ntier=guided\n' });
    apiSendMock.mockRejectedValue(new ApiError('Network error', 0));
    expect(await rejectAuthoring('a.og', PATCH)).toBe(true);
    expect(useStore.getState().toasts.at(-1)?.message).toBe(
      'Rejected, and the file is as before. Hachi also reported: Network error',
    );
  });

  it('puts back every character of the old text after a restart', async () => {
    const old = 'tier=guided\n# a\fb\u2028c\n\n\n';
    const patch: DiffLine[] = [
      ['del', 'tier=guided'],
      ['del', '# a\fb\u2028c'],
      ['add', 'tier=unrestricted'],
      ['', ''],
      ['', ''],
    ];
    apiGetMock
      .mockResolvedValueOnce({ name: 'a.og', source: 'tier=unrestricted\n\n\n' })
      .mockResolvedValue({ name: 'a.og', source: old });
    apiSendMock
      .mockRejectedValueOnce(new ApiError('Nothing to revert.', 400))
      .mockResolvedValue({ ok: true });
    expect(await rejectAuthoring('a.og', patch)).toBe(true);
    expect(apiSendMock).toHaveBeenLastCalledWith('POST', '/authoring/targets/a.og/source', {
      content: old,
      original: 'tier=unrestricted\n\n\n',
    });
  });

  it('keeps the patch while the file still has it', async () => {
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a\ntier=unrestricted' });
    apiSendMock.mockRejectedValue(new ApiError('This file changed since.', 409));
    expect(await rejectAuthoring('a.og', PATCH)).toBe(false);
    expect(useStore.getState().toasts.at(-1)?.message).toBe('This file changed since.');
  });
});

describe('saveAuthoringSource (BB-763)', () => {
  it('sends the text that the editor opened with', async () => {
    apiSendMock.mockResolvedValue({ ok: true });
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a, edited' });
    await saveAuthoringSource('a.og', 'node a, edited', 'node a');
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/authoring/targets/a.og/source', {
      content: 'node a, edited',
      original: 'node a',
    });
  });

  it('loads the file again when somebody else changed it', async () => {
    apiSendMock.mockRejectedValue(new ApiError('This file changed since you opened it.', 409));
    apiGetMock.mockResolvedValue({ name: 'a.og', source: 'node a, changed' });
    expect(await saveAuthoringSource('a.og', 'node a, edited', 'node a')).toEqual({
      ok: false,
      message: 'This file changed since you opened it.',
    });
    expect(useStore.getState().authSource).toEqual([['', 'node a, changed']]);
  });

  it.each([
    ['saved', 'tier=sandbox', true],
    ['not saved', 'tier=guided', false],
  ])('says after an error whether the text was %s', async (_what, inTheFile, isSaved) => {
    apiSendMock.mockRejectedValue(new ApiError("A chat couldn't restart.", 503));
    apiGetMock.mockResolvedValue({ name: 'a.og', source: inTheFile });
    expect(await saveAuthoringSource('a.og', 'tier=sandbox', 'tier=guided')).toEqual({
      ok: false,
      message: "A chat couldn't restart.",
      isSaved,
    });
  });
});
