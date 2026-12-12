import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../lib/store/store';
import { LiveRun } from './Run';

const navigateMock = vi.fn();

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
}));

vi.mock('../../components/icons/Icon', () => ({
  Icon: () => null,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  useStore.setState({
    dataMode: 'mock',
    runView: null,
    runDone: false,
    runLeash: null,
    runSpent: 0,
    runPack: [],
    runSteps: [],
    runLines: [],
  });
});

describe('LiveRun', () => {
  it('renders empty state in live mode when no run is active', () => {
    useStore.setState({ dataMode: 'live', runView: null });
    render(<LiveRun />);

    expect(screen.getByRole('heading', { name: 'No active run' })).toBeTruthy();
    const button = screen.getByRole('button', { name: 'Open conversation' });
    fireEvent.click(button);
    expect(navigateMock).toHaveBeenCalledWith({ to: '/conversation' });
  });

  it('renders an active run in live mode and stops it on click', () => {
    const stopRun = vi.fn();
    useStore.setState({
      dataMode: 'live',
      runView: {
        id: 1,
        title: 'Summarize inbox',
        status: 'working',
        progress: 0.5,
        spent: 0.42,
        budget: 2.5,
      },
      runDone: false,
      runLeash: null,
      runSpent: 0.42,
      runPack: [
        {
          id: 'p1',
          name: 'reader',
          role: 'Email scanner',
          task: 'Scan recent threads',
          status: 'working',
          tokens: 1200,
        },
      ],
      runSteps: [{ label: 'Fetch messages', state: 'done' }],
      runLines: [{ tone: 'dim', text: 'Starting run' }],
      stopRun,
    });

    render(<LiveRun />);

    expect(screen.getByRole('heading', { name: 'Summarize inbox' })).toBeTruthy();
    expect(screen.getByText('Hachi is working')).toBeTruthy();
    expect(screen.getByText('spent $0.42 of $2.50')).toBeTruthy();
    expect(screen.getByText('Fetch messages')).toBeTruthy();
    expect(screen.getByText('reader')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(stopRun).toHaveBeenCalledTimes(1);
  });

  it('renders the leash alertdialog when blocked', () => {
    const runAllowLeash = vi.fn();
    useStore.setState({
      dataMode: 'live',
      runView: {
        id: 2,
        title: 'Send update',
        status: 'blocked',
        progress: 0.5,
        spent: 0.1,
        budget: 1.0,
      },
      runDone: false,
      runLeash: {
        request: 'Send email to team',
        action: 'gmail.send',
        why: 'Need approval before sending',
      },
      runAllowLeash,
    });

    render(<LiveRun />);

    expect(screen.getByRole('alertdialog', { name: 'Send email to team' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));
    expect(runAllowLeash).toHaveBeenCalledTimes(1);
  });
});
