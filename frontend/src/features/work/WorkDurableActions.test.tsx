import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as workDomain from '../../lib/data/domains/work';
import { useStore } from '../../lib/store/store';
import { Work } from '../../routes/work';

// Regression guard for BB-240: durable run Wake and Cancel actions belong on
// active durable runs, while terminal durable runs in Needs attention must not
// show waiting-only wake or no-op cancel controls.

vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-router')>();
  return {
    ...actual,
    useNavigate: () => () => undefined,
  };
});

vi.mock('../../lib/data/domains/work', () => ({
  loadWork: vi.fn(() => Promise.resolve()),
  pauseRoutineLive: vi.fn(() => Promise.resolve()),
  deleteRoutineLive: vi.fn(() => Promise.resolve()),
  isDurableRun: vi.fn(() => false),
  wakeDurableRunLive: vi.fn(() => Promise.resolve(true)),
  cancelDurableRunLive: vi.fn(() => Promise.resolve(true)),
  runRoutineNowLive: vi.fn(() => Promise.resolve(false)),
}));

vi.mock('../../lib/data/domains/spend', () => ({
  loadSpend: vi.fn(() => Promise.resolve()),
}));

vi.mock('../../lib/data/domains/operator', () => ({
  loadOperator: vi.fn(() => Promise.resolve()),
}));

const INITIAL = useStore.getState();

describe('Work durable run inspector actions (BB-240)', () => {
  afterEach(() => {
    cleanup();
    useStore.setState(INITIAL, true);
    vi.clearAllMocks();
  });

  it('offers Wake run and Cancel run on a waiting durable run and wakes on click', async () => {
    vi.mocked(workDomain.isDurableRun).mockImplementation((id) => id === 5001);
    useStore.setState({
      dataMode: 'live',
      workFilter: 'active',
      selectedWork: null,
      runs: [
        {
          id: 5001,
          title: 'Run wait1234',
          status: 'blocked',
          progress: 0,
          spent: 0,
          budget: 1.0,
          meta: 'durable/waiting',
          owner: 'webhook',
          when: '10:00',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /Run wait1234/i }));

    const wakeBtn = screen.getByRole('button', { name: 'Wake run' });
    const cancelBtn = screen.getByRole('button', { name: 'Cancel run' });
    expect(wakeBtn).toBeTruthy();
    expect(cancelBtn).toBeTruthy();

    fireEvent.click(wakeBtn);
    await waitFor(() => {
      expect(workDomain.wakeDurableRunLive).toHaveBeenCalledWith(5001);
    });
  });

  it('says why a run waits again after an attempt was cut off (BB-681)', () => {
    useStore.setState({
      dataMode: 'live',
      workFilter: 'active',
      selectedWork: null,
      runs: [
        {
          id: 5001,
          title: 'Run wait1234',
          status: 'blocked',
          progress: 0,
          spent: 0,
          meta: 'durable/waiting',
          problem: 'The task was stopped before it was finished.',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /Run wait1234/i }));

    expect(screen.getByText('The task was stopped before it was finished.')).toBeTruthy();
  });

  it('cancels an active durable run when Cancel run is clicked', async () => {
    vi.mocked(workDomain.isDurableRun).mockImplementation((id) => id === 5001);
    useStore.setState({
      dataMode: 'live',
      workFilter: 'active',
      selectedWork: null,
      runs: [
        {
          id: 5001,
          title: 'Run wait1234',
          status: 'blocked',
          progress: 0,
          spent: 0,
          budget: 1.0,
          meta: 'durable/waiting',
          owner: 'webhook',
          when: '10:00',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /Run wait1234/i }));

    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }));
    await waitFor(() => {
      expect(workDomain.cancelDurableRunLive).toHaveBeenCalledWith(5001);
    });
  });

  it('offers Cancel run without Wake run on a running durable run in Active', () => {
    vi.mocked(workDomain.isDurableRun).mockImplementation((id) => id === 5002);
    useStore.setState({
      dataMode: 'live',
      workFilter: 'active',
      selectedWork: null,
      runs: [
        {
          id: 5002,
          title: 'Run live5678',
          status: 'working',
          progress: 0.5,
          spent: 0,
          budget: 1.0,
          meta: 'durable/running',
          owner: 'runtime',
          when: '10:01',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /Run live5678/i }));

    expect(screen.getByRole('button', { name: 'Cancel run' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Wake run' })).toBeNull();
  });

  it('hides Wake/Retry and Cancel run on terminal durable runs in Needs attention', () => {
    vi.mocked(workDomain.isDurableRun).mockImplementation((id) => id === 5003);
    useStore.setState({
      dataMode: 'live',
      workFilter: 'needs',
      selectedWork: null,
      failed: [
        {
          id: 5003,
          title: 'Run fail9999',
          status: 'failed',
          owner: 'runtime',
          when: '10:02',
          cost: 0,
          error: 'Durable run failed',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /Run fail9999/i }));

    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Wake run' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull();
  });

  it('keeps Retry for non-durable failed tasks in Needs attention', () => {
    vi.mocked(workDomain.isDurableRun).mockReturnValue(false);
    useStore.setState({
      dataMode: 'live',
      workFilter: 'needs',
      selectedWork: null,
      failed: [
        {
          id: 5004,
          title: 'nightly-sync',
          status: 'blocked',
          owner: 'job',
          when: '10:03',
          cost: 0,
          error: 'timeout',
        },
      ],
      loaded: { ...useStore.getState().loaded, work: true },
    });

    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: /nightly-sync/i }));

    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull();
  });
});
