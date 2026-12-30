// BB-1497: "Retry" asks the gateway to run a failed routine again, and says whether it did.

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/data/client';
import { useStore } from '../../lib/store/store';
import { Work } from '../../routes/work';

const { apiGet, apiSend } = vi.hoisted(() => ({ apiGet: vi.fn(), apiSend: vi.fn() }));

vi.mock('../../lib/data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet,
  apiSend,
}));

vi.mock('@tanstack/react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@tanstack/react-router')>()),
  useNavigate: () => () => undefined,
}));

const SCHEDULE = {
  schedule_id: 'a1b2c3',
  name: 'Daily report',
  task: 'Write the report',
  kind: 'cron',
  cron: '0 8 * * *',
  timezone: 'local',
  enabled: true,
  created_at: '2026-12-01T08:00:00Z',
};

const FAILURE = {
  job_id: 'schedule:a1b2c3:0f0f0f0f',
  kind: 'schedule',
  label: 'Daily report',
  attempt: 0,
  error: 'The model refused the request.',
  duration_seconds: 1,
  timestamp: '2026-12-30T08:00:00Z',
};

const INITIAL = useStore.getState();

/** Open the details of a failed job on the Work page, with what the gateway lists. */
async function openFailure(failure: typeof FAILURE, schedules: (typeof SCHEDULE)[]) {
  const answers: Record<string, unknown> = {
    '/jobs/active': [],
    '/jobs/failed': [failure],
    '/schedules': { schedules },
    '/runs': { runs: [] },
  };
  apiGet.mockImplementation((path: string) =>
    path in answers ? Promise.resolve(answers[path]) : Promise.reject(new Error('not here')),
  );
  render(<Work />);
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(failure.label) }));
}

const toasts = () => useStore.getState().toasts.map(({ message }) => message);

describe('Retry on a failed job (BB-1497)', () => {
  beforeEach(() => {
    useStore.setState({ dataMode: 'live', workFilter: 'needs', failed: [], runs: [], toasts: [] });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
    useStore.setState(INITIAL, true);
  });

  it('runs the routine again, and says so once the gateway has agreed', async () => {
    let agree: (answer: unknown) => void = () => undefined;
    apiSend.mockReturnValue(
      new Promise((resolve) => {
        agree = resolve;
      }),
    );
    await openFailure(FAILURE, [SCHEDULE]);

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(apiSend).toHaveBeenCalledWith('POST', '/schedules/a1b2c3/run-now');
    expect(toasts()).toEqual([]);
    agree({ ok: true, schedule_id: 'a1b2c3' });
    await waitFor(() => expect(toasts()).toEqual(['Retrying. Hachi is working']));
    expect(useStore.getState().selectedWork).toBeNull();
    expect(useStore.getState().runs).toEqual([]); // Only what the gateway lists.
  });

  it.each([
    [
      'the gateway refuses',
      () => Promise.resolve({ ok: false, detail: 'This schedule is running already.' }),
      'Could not try it again. This schedule is running already.',
    ],
    [
      'the gateway is gone',
      () => Promise.reject(new ApiError('Failed to fetch', 0, 'network_error')),
      'Could not try it again. Cannot reach the gateway. Check that hachi serve is running.',
    ],
  ])('says why it did not start when %s', async (_case, answer, message) => {
    apiSend.mockImplementation(answer);
    await openFailure(FAILURE, [SCHEDULE]);

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => expect(toasts()).toEqual([message]));
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(useStore.getState().failed).toHaveLength(1);
  });

  it.each([
    ['a routine that was deleted', FAILURE, /This routine was deleted/],
    [
      'a job that is no routine',
      { ...FAILURE, job_id: 'j1', kind: 'background', label: 'title_generation' },
      /Hachi can't run this job again/,
    ],
  ])('offers no Retry for %s, and says why', async (_case, failure, note) => {
    await openFailure(failure, []);

    expect(screen.getByText(note)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });
});
