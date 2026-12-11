import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { useStore } from '../../lib/store/store';
import type {
  Approval,
  FinishedTask,
  Integration,
  Routine,
  Run,
  Session,
} from '../../lib/data/types';
import { Home } from './Home';

// Pins what the Home screen shows and does, so moving its sections into their own
// components can't change it.

const navigate = vi.hoisted(() => vi.fn());
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigate }));

const INITIAL = useStore.getState();

const session: Session = {
  id: 's1',
  title: 'Earlier',
  turns: 2,
  model: 'm',
  date: 'today',
  active: false,
};

function approval(id: number): Approval {
  return {
    id,
    icon: 'mail',
    request: `Hachi wants to do task ${id}`,
    why: `because ${id}`,
    action: 'a',
    op: 'o',
    policy: 'p',
    touches: [],
    risk: 'medium',
    scope: 's',
    expiresAt: Date.now() + 60_000,
    totalMs: 60_000,
  };
}

function run(id: number, status: Run['status'] = 'working'): Run {
  return {
    id,
    title: `Run ${id}`,
    status,
    progress: 0.5,
    spent: 0.25,
    budget: 2,
    meta: `meta ${id}`,
  };
}

const routine: Routine = {
  id: 20,
  title: 'Morning briefing',
  schedule: 'weekdays 8:00',
  next: 'tomorrow 8:00',
  cost: 0.04,
  paused: false,
};

const done: FinishedTask = {
  id: 30,
  title: 'Tidied the downloads folder',
  note: 'moved 41 files',
  when: '2h ago',
  cost: 0.12,
};

function google(status: Integration['status']): Integration {
  return { id: 'i1', icon: 'mail', name: 'Google', can: 'c', status, risky: false };
}

const actions = {
  startTask: vi.fn(),
  allowApproval: vi.fn(),
  declineApproval: vi.fn(),
  openRun: vi.fn(),
  openSetup: vi.fn(),
};

function show(state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  useStore.setState({
    homeInput: '',
    approvals: [],
    runs: [],
    routines: [],
    finished: [],
    streaming: false,
    sessions: [session],
    integrations: [google('connected')],
    ...actions,
    ...state,
  });
  return render(<Home />);
}

beforeEach(() => {
  navigate.mockClear();
  for (const fn of Object.values(actions)) fn.mockClear();
});

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('Home header', () => {
  it('says Hachi is on watch when nothing is working', () => {
    show({ runs: [run(1, 'on-watch')] });
    expect(screen.getByRole('heading', { level: 1, name: 'Today' })).toBeTruthy();
    expect(screen.getByText('Hachi is on watch')).toBeTruthy();
  });

  it('says Hachi is working while a run works', () => {
    show({ runs: [run(1, 'working')] });
    expect(screen.getByText('Hachi is working')).toBeTruthy();
  });

  it('says Hachi is working while a reply streams', () => {
    show({ streaming: true });
    expect(screen.getByText('Hachi is working')).toBeTruthy();
  });
});

describe('Home ask form', () => {
  it('writes what you type to the store', () => {
    show();
    fireEvent.change(screen.getByPlaceholderText('Ask Hachi to do something…'), {
      target: { value: 'Plan my week' },
    });
    expect(useStore.getState().homeInput).toBe('Plan my week');
  });

  it('ignores a blank draft', () => {
    show({ homeInput: '   ' });
    fireEvent.click(screen.getByRole('button', { name: 'Ask Hachi' }));
    expect(actions.startTask).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('starts the task with the draft as typed and opens the conversation', () => {
    show({ homeInput: '  Plan my week ' });
    fireEvent.click(screen.getByRole('button', { name: 'Ask Hachi' }));
    expect(actions.startTask).toHaveBeenCalledWith('  Plan my week ');
    expect(navigate).toHaveBeenCalledWith({ to: '/conversation' });
  });
});

describe('Home starters', () => {
  const labels = () =>
    ['Summarize my inbox', 'Set up a morning briefing', "Check this week's PRs"].filter(
      (l) => screen.queryByRole('button', { name: l }) !== null,
    );

  it('shows every starter while Google is connected', () => {
    show({ integrations: [google('connected')] });
    expect(labels()).toEqual([
      'Summarize my inbox',
      'Set up a morning briefing',
      "Check this week's PRs",
    ]);
  });

  it('keeps the Google starters while Google is degraded', () => {
    show({ integrations: [google('degraded')] });
    expect(labels()).toHaveLength(3);
  });

  it('shows only the starter that needs no integration without Google', () => {
    show({ integrations: [google('none')] });
    expect(labels()).toEqual(["Check this week's PRs"]);
    cleanup();
    show({ integrations: [] });
    expect(labels()).toEqual(["Check this week's PRs"]);
  });

  it.each([
    ['Summarize my inbox', 'Summarize my inbox and flag anything urgent'],
    [
      'Set up a morning briefing',
      'Every weekday at 8, summarize my inbox and message me the urgent ones',
    ],
    ["Check this week's PRs", "Summarize this week's pull requests"],
  ])('%s starts its task and opens the conversation', (label, prompt) => {
    show();
    fireEvent.click(screen.getByRole('button', { name: label }));
    expect(actions.startTask).toHaveBeenCalledWith(prompt);
    expect(navigate).toHaveBeenCalledWith({ to: '/conversation' });
  });
});

describe('Home approvals', () => {
  it('hides the section with nothing waiting', () => {
    show();
    expect(screen.queryByRole('heading', { name: 'What needs you' })).toBeNull();
  });

  it('counts one waiting thing in the singular', () => {
    show({ approvals: [approval(1)] });
    expect(screen.getByRole('heading', { name: 'What needs you' })).toBeTruthy();
    expect(screen.getByText('1 thing waiting on the leash')).toBeTruthy();
  });

  it('shows the first three and links to the rest', () => {
    show({ approvals: [1, 2, 3, 4, 5].map(approval) });
    expect(screen.getByText('5 things waiting on the leash')).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Hachi wants to do task 3' })).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Hachi wants to do task 4' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '+ 2 more waiting on the leash →' }));
    expect(navigate).toHaveBeenCalledWith({ to: '/approvals' });
  });

  it('has no more link with three or fewer', () => {
    show({ approvals: [1, 2, 3].map(approval) });
    expect(screen.queryByRole('button', { name: /more waiting on the leash/ })).toBeNull();
  });

  it('allows and declines the card you act on', () => {
    show({ approvals: [approval(1), approval(2)] });
    const second = within(screen.getByRole('group', { name: 'Hachi wants to do task 2' }));
    fireEvent.click(second.getByRole('button', { name: /Allow once/ }));
    expect(actions.allowApproval).toHaveBeenCalledWith(2);
    const first = within(screen.getByRole('group', { name: 'Hachi wants to do task 1' }));
    fireEvent.click(first.getByRole('button', { name: /Decline/ }));
    expect(actions.declineApproval).toHaveBeenCalledWith(1);
  });
});

describe('Home runs', () => {
  it('opens a run from its card by click or by keyboard', () => {
    show({ runs: [run(1), run(2)] });
    fireEvent.click(screen.getByText('Run 2'));
    expect(actions.openRun).toHaveBeenCalledWith(2, 'home');
    expect(navigate).toHaveBeenCalledWith({ to: '/run' });

    const card = screen.getByText('Run 1').closest('[role="button"]');
    if (!card) throw new Error('run card has no button role');
    fireEvent.keyDown(card, { key: 'Enter' });
    fireEvent.keyDown(card, { key: ' ' });
    fireEvent.keyDown(card, { key: 'a' });
    expect(actions.openRun).toHaveBeenCalledTimes(3);
    expect(actions.openRun).toHaveBeenLastCalledWith(1, 'home');
  });

  it('shows the run meta and spend', () => {
    show({ runs: [run(1)] });
    expect(screen.getByText('meta 1')).toBeTruthy();
    expect(screen.getByText('spent $0.25 of $2.00')).toBeTruthy();
  });

  it('says nothing is running once you have sessions', () => {
    show();
    expect(screen.getByText('Nothing running right now.')).toBeTruthy();
    expect(screen.queryByText('Welcome. Hachi is ready')).toBeNull();
  });

  it('shows the runs, not the welcome, on a first run that already has runs', () => {
    show({ sessions: [], runs: [run(1)] });
    expect(screen.getByText('Run 1')).toBeTruthy();
    expect(screen.queryByText('Welcome. Hachi is ready')).toBeNull();
  });
});

describe('Home first run', () => {
  it('welcomes you before the first session', () => {
    show({ sessions: [] });
    expect(screen.getByText('Welcome. Hachi is ready')).toBeTruthy();
    expect(screen.queryByText('Nothing running right now.')).toBeNull();
  });

  it('starts a tour from the welcome', () => {
    show({ sessions: [] });
    fireEvent.click(screen.getByRole('button', { name: 'Start your first task' }));
    expect(actions.startTask).toHaveBeenCalledWith('Give me a quick tour of what you can do');
    expect(navigate).toHaveBeenCalledWith({ to: '/conversation' });
  });

  it('opens setup from the welcome', () => {
    show({ sessions: [] });
    fireEvent.click(screen.getByRole('button', { name: 'Connect integrations' }));
    expect(actions.openSetup).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });
});

describe('Home routines and finished work', () => {
  it('says so when the lists are empty', () => {
    show();
    expect(screen.getByText('No routines on watch yet.')).toBeTruthy();
    expect(screen.getByText('Nothing finished yet today.')).toBeTruthy();
  });

  it('lists routines and finished tasks with their details and cost', () => {
    show({ routines: [routine], finished: [done] });
    expect(screen.getByText('Morning briefing')).toBeTruthy();
    expect(screen.getByText('weekdays 8:00 · next tomorrow 8:00')).toBeTruthy();
    expect(screen.getByText('$0.04/run')).toBeTruthy();
    expect(screen.getByText('Tidied the downloads folder')).toBeTruthy();
    expect(screen.getByText('moved 41 files · 2h ago')).toBeTruthy();
    expect(screen.getByText('$0.12')).toBeTruthy();
    expect(screen.queryByText('No routines on watch yet.')).toBeNull();
    expect(screen.queryByText('Nothing finished yet today.')).toBeNull();
  });

  it('opens Work to manage routines', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Manage routines →' }));
    expect(navigate).toHaveBeenCalledWith({ to: '/work' });
  });
});
