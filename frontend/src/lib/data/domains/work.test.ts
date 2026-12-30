// Regression tests for BB-36: the Work screen's "Run now" action on a routine
// must call the gateway (POST /schedules/{id}/run-now), and say what it answered.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// ── Mock the HTTP client so we control the gateway response ───────────────
const apiGetMock = vi.fn();
const apiSendMock = vi.fn();
vi.mock('../client', () => ({
  USE_MOCKS: false,
  apiGet: (path: string, params?: unknown, signal?: unknown) => apiGetMock(path, params, signal),
  apiSend: (method: string, path: string, body?: unknown) => apiSendMock(method, path, body),
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
  API_BASE: '/api',
  authHeaders: () => ({}),
  ApiError: class ApiError extends Error {},
}));

import { cancelDurableRunLive, loadWork, runRoutineNowLive, wakeDurableRunLive } from './work';
import { useStore } from '../../store/store';

const SCHEDULE_A = {
  schedule_id: 'sched-aaa',
  name: 'daily-summary',
  task: 'summarize',
  kind: 'cron' as const,
  cron: '0 9 * * *',
  timezone: 'utc',
  enabled: true,
  created_at: '2026-07-01T00:00:00Z',
  last_run: null,
  next_run: '2026-07-05T09:00:00Z',
};

beforeEach(() => {
  apiGetMock.mockReset();
  apiSendMock.mockReset();
  useStore.getState().hydrate({ routines: [], selectedWork: null, toasts: [] });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('the label of a routine (BB-773)', () => {
  it.each([
    ['local', 'every day at 09:00'],
    ['utc', 'every day at 09:00 UTC'],
  ])('says when its time is in UTC: %s', async (timezone, label) => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/schedules')
        return Promise.resolve({ schedules: [{ ...SCHEDULE_A, timezone }] });
      return Promise.resolve(path === '/runs' ? { runs: [] } : []);
    });

    await loadWork();

    expect(useStore.getState().routines[0].schedule).toBe(label);
  });
});

describe('runRoutineNowLive: POST /schedules/{id}/run-now (BB-36)', () => {
  it('calls the gateway run-now route for a routine loaded from GET /schedules', async () => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/jobs/active') return Promise.resolve([]);
      if (path === '/jobs/failed') return Promise.resolve([]);
      if (path === '/schedules') return Promise.resolve({ schedules: [SCHEDULE_A] });
      if (path === '/runs') return Promise.resolve({ runs: [] });
      return Promise.resolve(undefined);
    });

    await loadWork();
    const routine = useStore.getState().routines.find((r) => r.title === 'daily-summary');
    expect(routine).toBeDefined();

    apiSendMock.mockResolvedValueOnce({ ok: true, schedule_id: 'sched-aaa' });

    const dispatched = await runRoutineNowLive(routine!.id);

    expect(dispatched).toBe(true);
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/schedules/sched-aaa/run-now', undefined);
  });

  it.each([
    ['refuses', () => Promise.resolve({ ok: false, detail: 'It is running already.' })],
    ['is away', () => Promise.reject(new Error('gateway down'))],
  ])('keeps the panel open and says why when the gateway %s (BB-1499)', async (_case, answer) => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/schedules') return Promise.resolve({ schedules: [SCHEDULE_A] });
      return Promise.resolve(path === '/runs' ? { runs: [] } : []);
    });
    await loadWork();
    const routine = useStore.getState().routines.find((r) => r.title === 'daily-summary')!;
    useStore.getState().hydrate({ selectedWork: { id: routine.id } as never });
    apiSendMock.mockImplementationOnce(answer);

    const dispatched = await runRoutineNowLive(routine.id);

    expect(dispatched).toBe(false);
    expect(useStore.getState().selectedWork).toEqual({ id: routine.id });
    const messages = useStore.getState().toasts.map((toast) => toast.message);
    expect(messages.at(-1)).toContain('Could not run it now.');
    expect(messages).not.toContain('Running now. Hachi is working');
  });

  it('returns false and skips the network call for an id with no known schedule mapping (fixture)', async () => {
    // No loadWork() call, so _scheduleIdMap has no entry for an arbitrary id.
    const dispatched = await runRoutineNowLive(999999);
    expect(dispatched).toBe(false);
    expect(apiSendMock).not.toHaveBeenCalled();
  });
});

describe('loadWork durable run placement and control actions (BB-240)', () => {
  it('excludes completed durable runs from Active and keeps them in History', async () => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/jobs/active') return Promise.resolve([]);
      if (path === '/jobs/failed') return Promise.resolve([]);
      if (path === '/schedules') return Promise.resolve({ schedules: [] });
      if (path === '/runs') {
        return Promise.resolve({
          runs: [
            {
              run_id: 'run-wait-1111',
              session_id: 'sess-1',
              status: 'waiting',
              wait_kind: 'webhook',
              updated_at: '2026-12-18T10:00:00Z',
            },
            {
              run_id: 'run-work-2222',
              session_id: 'sess-1',
              status: 'running',
              updated_at: '2026-12-18T10:01:00Z',
            },
            {
              run_id: 'run-done-3333',
              session_id: 'sess-1',
              status: 'completed',
              updated_at: '2026-12-18T10:02:00Z',
            },
            {
              run_id: 'run-fail-4444',
              session_id: 'sess-1',
              status: 'failed',
              updated_at: '2026-12-18T10:03:00Z',
            },
            {
              run_id: 'run-canc-5555',
              session_id: 'sess-1',
              status: 'cancelled',
              updated_at: '2026-12-18T10:04:00Z',
            },
          ],
        });
      }
      return Promise.resolve(undefined);
    });

    await loadWork();
    const state = useStore.getState();

    expect(state.runs.map((r) => r.title)).toEqual(['Run run-wait', 'Run run-work']);
    expect(state.finished.map((f) => f.title)).toEqual(['Run run-done']);
    expect(state.failed.map((f) => f.title)).toEqual(['Run run-fail', 'Run run-canc']);

    const waitingRun = state.runs.find((r) => r.title === 'Run run-wait');
    expect(waitingRun).toBeDefined();
    if (!waitingRun) return;

    apiGetMock.mockResolvedValueOnce({
      run_id: 'run-wait-1111',
      session_id: 'sess-1',
      status: 'waiting',
      updated_at: '2026-12-18T10:00:00Z',
    });
    apiSendMock.mockResolvedValueOnce({ status: 'waking', run_id: 'run-wait-1111' });
    expect(await wakeDurableRunLive(waitingRun.id)).toBe(true);
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/runs/run-wait-1111/wake', {
      source: 'web',
      result: {},
    });

    apiSendMock.mockResolvedValueOnce({ run_id: 'run-wait-1111', status: 'cancelled' });
    expect(await cancelDurableRunLive(waitingRun.id)).toBe(true);
    expect(apiSendMock).toHaveBeenCalledWith('DELETE', '/runs/run-wait-1111', undefined);
  });
});

describe('loadWork: why a durable run was cut off (BB-681)', () => {
  it('keeps the reason of a run that waits again and of one that was cancelled', async () => {
    const run = { session_id: 's1', updated_at: '2026-12-24T09:00:00Z' };
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/runs') {
        return Promise.resolve({
          runs: [
            { ...run, run_id: 'r1', status: 'waiting', detail: 'The task was stopped.' },
            { ...run, run_id: 'r2', status: 'waiting', detail: '' },
            { ...run, run_id: 'r3', status: 'cancelled', detail: 'Its chat was closed.' },
          ],
        });
      }
      return Promise.resolve(path === '/schedules' ? { schedules: [] } : []);
    });

    await loadWork();

    const state = useStore.getState();
    expect(state.runs.map((r) => r.problem)).toEqual(['The task was stopped.', undefined]);
    expect(state.failed.map((f) => f.error)).toEqual(['Its chat was closed.']);
  });
});

describe('loadWork: run budgets (BB-1403)', () => {
  it('gives jobs and durable runs no budget, because the gateway reports none', async () => {
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/jobs/active') {
        return Promise.resolve([
          { job_id: 'j1', kind: 'embed', label: 'Embed', status: 'running' },
        ]);
      }
      if (path === '/runs') {
        const updated_at = '2026-12-23T09:00:00Z';
        return Promise.resolve({
          runs: [{ run_id: 'r1', session_id: 's1', status: 'waiting', updated_at }],
        });
      }
      return Promise.resolve(path === '/schedules' ? { schedules: [] } : []);
    });

    await loadWork();

    expect(useStore.getState().runs.map((r) => [r.title, r.budget])).toEqual([
      ['Embed', undefined],
      ['Run r1', undefined],
    ]);
  });
});

describe('loadWork: a task that was woken (BB-742)', () => {
  it('shows the task once, although its wake is a job too', async () => {
    const updated_at = '2026-12-24T09:00:00Z';
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/jobs/active') {
        return Promise.resolve([
          { job_id: 'j1', kind: 'generic', label: 'wake:7f98ead7', status: 'running' },
          { job_id: 'j2', kind: 'generic', label: 'wake:00000000', status: 'running' },
        ]);
      }
      if (path === '/runs') {
        const run_id = '7f98ead7-1111-4222-8333-444455556666';
        const canceled = '00000000-1111-4222-8333-444455556666';
        return Promise.resolve({
          runs: [
            { run_id, session_id: 's1', status: 'running', updated_at },
            { run_id: canceled, session_id: 's1', status: 'cancelled', updated_at },
          ],
        });
      }
      return Promise.resolve(path === '/schedules' ? { schedules: [] } : []);
    });

    await loadWork();

    // The second run was canceled, so its job is the only sign that its turn still ends.
    expect(useStore.getState().runs.map((r) => r.title)).toEqual(['wake:00000000', 'Run 7f98ead7']);
  });
});

describe('loadWork: the last runs of a routine (BB-410)', () => {
  it('says why a run did not complete, and leaves out the one that goes on', async () => {
    const run = { started_at: '2026-07-04T09:00:00Z', detail: '', cost_usd: 0.02 };
    const runs = [
      { ...run, outcome: 'running', cost_usd: null },
      { ...run, outcome: 'refused', detail: 'send_email: It sends data out.' },
      { ...run, outcome: 'interrupted', cost_usd: null },
      { ...run, outcome: 'completed' },
    ];
    apiGetMock.mockImplementation((path: string) => {
      if (path === '/schedules') return Promise.resolve({ schedules: [{ ...SCHEDULE_A, runs }] });
      return Promise.resolve(path === '/runs' ? { runs: [] } : []);
    });

    await loadWork();

    const history = useStore.getState().routines[0].runHistory;
    expect(history?.map(({ ok, problem, cost }) => ({ ok, problem, cost }))).toEqual([
      { ok: false, problem: 'send_email: It sends data out.', cost: 0.02 },
      { ok: false, problem: 'interrupted', cost: null },
      { ok: true, problem: undefined, cost: 0.02 },
    ]);
  });
});
