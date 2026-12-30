// The leash screen: loading and empty states, the pending queue, decisions, and the lower sections.

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiGetMock = vi.fn();
const apiSendMock = vi.fn();
const navigateMock = vi.fn();
vi.mock('../../lib/data/client', () => ({
  USE_MOCKS: false,
  apiGet: (path: string, params?: unknown) => apiGetMock(path, params),
  apiSend: (method: string, path: string, body?: unknown) => apiSendMock(method, path, body),
  registerReconnectCallback: vi.fn(),
  isNetworkError: () => false,
  API_BASE: '/api',
  authHeaders: () => ({}),
  ApiError: class ApiError extends Error {},
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigateMock }));

import { useStore } from '../../lib/store/store';
import { Approvals } from './Approvals';

const SHELL = {
  request_id: 'req-a',
  operation: 'shell',
  tool: 'run_command',
  target: 'npm install',
};
const READ = { request_id: 'req-b', operation: 'read', tool: 'read_file', target: 'notes.txt' };

/** Makes the gateway answer GET /approvals and GET /permissions/audit. */
function serve(pending: object[], audit: object[] = []) {
  apiGetMock.mockImplementation((path: string) =>
    Promise.resolve(path === '/approvals' ? { pending } : audit),
  );
}

beforeEach(() => {
  apiGetMock.mockReset();
  apiSendMock.mockReset();
  navigateMock.mockReset();
  apiSendMock.mockResolvedValue({ resolved: true });
  localStorage.clear();
  useStore.setState({
    approvals: [],
    history: [],
    auditLog: [],
    operator: false,
    safety: 'standard',
    loaded: { ...useStore.getState().loaded, approvals: false },
  });
});

afterEach(() => {
  cleanup();
});

describe('Approvals: loading and empty states', () => {
  it('shows loading placeholders until the first load settles', () => {
    apiGetMock.mockReturnValue(new Promise(() => {}));
    render(<Approvals />);

    expect(screen.getByText('Checking the queue…')).toBeTruthy();
    expect(screen.getByText('Loading past decisions…')).toBeTruthy();
    expect(screen.queryByText('Nothing pending')).toBeNull();
  });

  it('shows the empty messages when nothing is pending and nothing is decided', async () => {
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.getByText('you hold it · nothing waiting')).toBeTruthy();
    expect(screen.getByText(/No decisions yet/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Decline all' })).toBeNull();
  });
});

describe('Approvals: pending queue', () => {
  it('lists each pending request with its risk and no Decline all for one request', async () => {
    serve([SHELL]);
    render(<Approvals />);

    const card = await screen.findByRole('group', { name: 'run_command' });
    expect(within(card).getByText('high risk')).toBeTruthy();
    expect(screen.getByText(/you hold it · 1 thing waiting/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Decline all' })).toBeNull();
    expect(screen.queryByText('Nothing pending')).toBeNull();
  });

  it('offers Decline all when more than one request is pending', async () => {
    serve([SHELL, READ]);
    render(<Approvals />);

    await screen.findByRole('group', { name: 'run_command' });
    expect(screen.getByRole('group', { name: 'read_file' })).toBeTruthy();
    expect(screen.getByText(/you hold it · 2 things waiting/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Decline all' })).toBeTruthy();
  });

  it('sends allow_once and removes the card when Allow once is clicked', async () => {
    serve([SHELL]);
    render(<Approvals />);

    const card = await screen.findByRole('group', { name: 'run_command' });
    fireEvent.click(within(card).getByRole('button', { name: 'Allow once' }));

    await waitFor(() =>
      expect(apiSendMock).toHaveBeenCalledWith('POST', '/approvals/req-a', {
        action: 'allow_once',
        rationale: '',
      }),
    );
    expect(screen.queryByRole('group', { name: 'run_command' })).toBeNull();
  });

  it('sends deny and moves focus to the heading when the last card is declined', async () => {
    serve([SHELL]);
    render(<Approvals />);

    const card = await screen.findByRole('group', { name: 'run_command' });
    fireEvent.click(within(card).getByRole('button', { name: 'Decline' }));

    await waitFor(() =>
      expect(apiSendMock).toHaveBeenCalledWith('POST', '/approvals/req-a', {
        action: 'deny',
        rationale: '',
      }),
    );
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'The leash' })),
    );
  });

  it('asks for a second click before Decline all denies every pending request (BB-275)', async () => {
    serve([SHELL, READ]);
    render(<Approvals />);

    await screen.findByRole('group', { name: 'run_command' });
    const declineAll = screen.getByRole('button', { name: 'Decline all' });
    const armedAt = Date.now();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(armedAt);
    fireEvent.click(declineAll);

    expect(declineAll.textContent).toBe('Decline all, confirm');
    expect(declineAll.getAttribute('aria-pressed')).toBe('true');
    expect(apiSendMock).not.toHaveBeenCalled();
    expect(screen.getByRole('group', { name: 'read_file' })).toBeTruthy();

    // The button ignores a second click that lands right after the first.
    clock.mockReturnValue(armedAt + 1000);
    fireEvent.click(declineAll);
    clock.mockRestore();

    await waitFor(() => expect(apiSendMock).toHaveBeenCalledTimes(2));
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/approvals/req-a', {
      action: 'deny',
      rationale: '',
    });
    expect(apiSendMock).toHaveBeenCalledWith('POST', '/approvals/req-b', {
      action: 'deny',
      rationale: '',
    });
  });
});

describe('Approvals: info band', () => {
  it('shows the band, and hides it for good once it is dismissed', async () => {
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.getByRole('status', { name: 'What is the leash?' })).toBeTruthy();

    const dismiss = screen.getByRole('button', { name: 'Dismiss: What is the leash?' });
    expect(dismiss.textContent).toBe('');
    expect(dismiss.querySelector('svg')).not.toBeNull();
    fireEvent.click(dismiss);
    expect(screen.queryByRole('status', { name: 'What is the leash?' })).toBeNull();
    expect(localStorage.getItem('hachi.leash-info-dismissed')).toBe('1');
  });

  it('stays hidden when it was dismissed on an earlier visit', async () => {
    localStorage.setItem('hachi.leash-info-dismissed', '1');
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.queryByRole('status', { name: 'What is the leash?' })).toBeNull();
  });
});

describe('Approvals: runs without a leash check', () => {
  it('lists the actions for the current safety level', async () => {
    useStore.setState({ safety: 'guarded' });
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.getByText('guarded')).toBeTruthy();
    expect(screen.getByText('Reading files inside your project folder')).toBeTruthy();
    expect(screen.getByText('Searching the web to answer a question')).toBeTruthy();
  });

  it('lists more actions at the open level', async () => {
    useStore.setState({ safety: 'open' });
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.getByText('Sending drafts you pre-approved')).toBeTruthy();
  });

  it('opens permission settings from the tighten link', async () => {
    serve([]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    fireEvent.click(screen.getByRole('button', { name: 'Tighten the leash in settings →' }));
    expect(navigateMock).toHaveBeenCalledWith({ to: '/settings', hash: 'permissions' });
  });
});

describe('Approvals: past decisions and audit', () => {
  it('lists past decisions', async () => {
    useStore.setState({
      history: [
        {
          id: 1,
          icon: 'circle-check',
          request: 'Run npm install',
          decision: 'allowed once',
          when: 'just now',
          color: 'var(--hachi-success)',
        },
      ],
    });
    serve([]);
    render(<Approvals />);

    await screen.findByText('Run npm install');
    expect(screen.getByText(/allowed once · just now/)).toBeTruthy();
    expect(screen.queryByText(/No decisions yet/)).toBeNull();
  });

  it('lists the decisions that the gateway remembers, newest first (BB-450)', async () => {
    const decided = (request_id: string, tool: string, decision: string, minutesAgo: number) => ({
      request_id,
      tool,
      decision,
      timestamp: new Date(Date.now() - minutesAgo * 60_000).toISOString(),
    });
    serve(
      [],
      [
        decided('req-1', 'read_file', 'requested', 9),
        decided('req-1', 'read_file', 'deny', 8),
        decided('req-2', 'run_command', 'approve', 3),
      ],
    );
    render(<Approvals />);

    await screen.findByText('run_command');
    const rows = screen.getAllByText(/ago$/).map((row) => row.textContent);
    expect(rows).toEqual(['always allowed · 3m ago', 'declined · 8m ago']);
  });

  it('lists a decision made on this page once after the gateway reports it (BB-450)', async () => {
    serve([SHELL]);
    render(<Approvals />);
    const card = await screen.findByRole('group', { name: 'run_command' });
    fireEvent.click(within(card).getByRole('button', { name: 'Allow once' }));
    cleanup();

    const timestamp = new Date().toISOString();
    serve([], [{ ...SHELL, tool: 'run_command', decision: 'allow_once', timestamp }]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.getAllByText(/allowed once/)).toHaveLength(1);
  });

  it('hides the permission audit unless operator mode is on', async () => {
    serve([], [{ operation: 'shell', target: 'npm install', decision: 'approve' }]);
    render(<Approvals />);

    await screen.findByText('Nothing pending');
    expect(screen.queryByRole('table', { name: 'Permission audit log' })).toBeNull();
  });

  it('shows the permission audit rows in operator mode', async () => {
    useStore.setState({ operator: true });
    serve(
      [],
      [{ operation: 'shell', target: 'npm install', decision: 'approve', reason: 'asks first' }],
    );
    render(<Approvals />);

    const table = await screen.findByRole('table', { name: 'Permission audit log' });
    expect(within(table).getByLabelText('Operation: shell')).toBeTruthy();
    expect(within(table).getByLabelText('Target: npm install')).toBeTruthy();
    expect(within(table).getByLabelText('Decision: allowed')).toBeTruthy();
  });
});
