import '@testing-library/jest-dom/vitest';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import type { Approval, FinishedTask, Routine, Run } from '../../lib/data/types';
import { useStore } from '../../lib/store/store';
import { ActivityPanel } from './ActivityPanel';

const navigate = vi.hoisted(() => vi.fn());
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigate,
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => (
    <a href={to} className={className}>
      {children}
    </a>
  ),
}));

const INITIAL = useStore.getState();

function approval(id: number, risk: Approval['risk'] = 'medium'): Approval {
  return {
    id,
    icon: 'mail',
    request: `Hachi wants to do task ${id}`,
    why: `because of ${id}`,
    action: `run thing ${id}`,
    op: 'o',
    policy: 'p',
    touches: [`~/folder-${id}/`, `${id} files`],
    risk,
    scope: 's',
    expiresAt: Date.now() + 95_000,
    totalMs: 95_000,
  };
}

function run(id: number, status: Run['status'] = 'working'): Run {
  return {
    id,
    title: `Run ${id}`,
    status,
    progress: 0.42,
    spent: 0.03,
    budget: 1,
    meta: `meta ${id}`,
  };
}

function routine(id: number, paused = false): Routine {
  return {
    id,
    title: `Routine ${id}`,
    schedule: 'weekdays 8:00',
    next: 'tomorrow 8:00',
    cost: 0.04,
    paused,
  };
}

function done(id: number): FinishedTask {
  return { id, title: `Finished ${id}`, note: 'n', when: `${id} min ago`, cost: 0.02 };
}

const decisions = { onAllowOnce: vi.fn(), onAlwaysAllow: vi.fn(), onDecline: vi.fn() };
const openRun = vi.fn();

function show(state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  useStore.setState({
    approvals: [],
    runs: [],
    routines: [],
    finished: [],
    streaming: false,
    openRun,
    ...state,
  });
  render(<ActivityPanel id="activity" {...decisions} />);
  return screen.getByRole('complementary', { name: 'Activity' });
}

beforeEach(() => {
  navigate.mockClear();
  openRun.mockClear();
  for (const fn of Object.values(decisions)) fn.mockClear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  useStore.setState(INITIAL, true);
});

describe('ActivityPanel sections', () => {
  it('says there is nothing yet when every section is empty', () => {
    const panel = show();

    expect(panel).toHaveTextContent('Nothing yet.');
    expect(within(panel).queryAllByRole('heading', { level: 3 })).toEqual([]);
  });

  it('shows only the sections that have something in them', () => {
    show({ runs: [run(1)], finished: [done(1)] });

    const headings = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    expect(headings).toEqual(['Doing now', 'Finished recently']);
    expect(screen.queryByText(/Nothing yet/)).toBeNull();
  });
});

describe('ActivityPanel status', () => {
  it.each([
    ['Needs you', { approvals: [approval(1)], runs: [run(2)] }],
    ['Needs you', { runs: [run(2, 'blocked')] }],
    ['Working', { runs: [run(2)] }],
    ['Working', { streaming: true }],
    ['On watch', {}],
  ])('says %s (BB-272)', (text, state) => {
    show(state);

    expect(
      screen.getByRole('heading', { level: 2, name: 'Activity' }).parentElement,
    ).toHaveTextContent(text);
  });
});

describe('ActivityPanel approvals', () => {
  it('lists the first three, counts them all, and links to the rest (BB-86)', () => {
    show({ approvals: [1, 2, 3, 4].map((id) => approval(id)) });

    const section = screen.getByRole('region', { name: 'Needs you 4' });
    expect(within(section).getAllByRole('button', { name: /^Allow once:/ })).toHaveLength(3);
    expect(within(section).getByRole('link', { name: 'See all' })).toHaveAttribute(
      'href',
      '/approvals',
    );
  });

  it('has no See all link with three or fewer', () => {
    show({ approvals: [approval(1), approval(2)] });

    expect(screen.queryByRole('link', { name: 'See all' })).toBeNull();
  });

  it('allows and declines the approval you act on', () => {
    show({ approvals: [approval(1), approval(2)] });

    fireEvent.click(screen.getByRole('button', { name: 'Allow once: Hachi wants to do task 2' }));
    fireEvent.click(screen.getByRole('button', { name: 'Decline: Hachi wants to do task 1' }));

    expect(decisions.onAllowOnce).toHaveBeenCalledWith(2);
    expect(decisions.onDecline).toHaveBeenCalledWith(1);
  });

  it.each([
    ['medium', false],
    ['high', true],
  ] as const)('weights the decisions as the leash card does for %s risk (BB-85)', (risk, solid) => {
    show({ approvals: [approval(1, risk)] });
    const decline = screen.getByRole('button', { name: /^Decline: / });
    const allow = screen.getByRole('button', { name: /^Allow once: / });

    expect(decline.compareDocumentPosition(allow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(decline.classList.contains('hachi-leash-decline-high-btn')).toBe(solid);
    expect(allow.className).not.toContain('high');
  });

  it('names each approval with its risk for screen readers', () => {
    show({ approvals: [approval(1, 'high')] });

    expect(
      screen.getByRole('button', { name: 'Hachi wants to do task 1, high risk' }),
    ).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows why Hachi asks, the action, the paths it touches, and the time left (BB-259)', () => {
    show({ approvals: [approval(1)] });
    const line = screen.getByRole('button', { name: /^Hachi wants to do task 1/ });

    fireEvent.click(line);

    expect(line).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('because of 1')).toBeVisible();
    expect(screen.getByText('run thing 1')).toBeVisible();
    const touches = within(screen.getByRole('list', { name: 'Touches' })).getAllByRole('listitem');
    expect(touches.map((li) => li.textContent)).toEqual(['~/folder-1/', '1 files']);
    expect(screen.getByText(/^Expires in /)).toBeVisible();
  });

  it('always allows only after you confirm', () => {
    show({ approvals: [approval(1)] });
    fireEvent.click(screen.getByRole('button', { name: /^Hachi wants to do task 1/ }));
    vi.useFakeTimers();
    const always = screen.getByRole('button', { name: /^Always allow: / });

    fireEvent.click(always);
    expect(decisions.onAlwaysAllow).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    fireEvent.click(always);

    expect(decisions.onAlwaysAllow).toHaveBeenCalledWith(1);
  });
});

describe('ActivityPanel runs', () => {
  it('shows each run with its progress and opens it', () => {
    show({ runs: [run(7)] });
    const card = screen.getByRole('button', { name: /^Run 7/ });

    expect(card).toHaveTextContent('42%');
    expect(card).toHaveTextContent('meta 7');
    fireEvent.click(card);

    expect(openRun).toHaveBeenCalledWith(7, 'conversation');
    expect(navigate).toHaveBeenCalledWith({ to: '/run' });
  });

  it('lists three and opens the rest on Work', () => {
    show({ runs: [1, 2, 3, 4].map((id) => run(id)) });
    const section = screen.getByRole('region', { name: 'Doing now' });

    expect(within(section).getAllByRole('button', { name: /^Run / })).toHaveLength(3);
    fireEvent.click(within(section).getByRole('button', { name: 'See all' }));

    expect(useStore.getState().workFilter).toBe('active');
    expect(navigate).toHaveBeenCalledWith({ to: '/work' });
  });
});

describe('ActivityPanel routines and finished work', () => {
  it('lists routines with their next run, or paused', () => {
    show({ routines: [routine(1), routine(2, true)] });
    const rows = within(screen.getByRole('region', { name: 'On watch' })).getAllByRole('listitem');

    expect(rows.map((r) => r.textContent)).toEqual(['Routine 1tomorrow 8:00', 'Routine 2paused']);
  });

  it('opens Work to manage routines', () => {
    show({ routines: [routine(1)] });

    fireEvent.click(screen.getByRole('button', { name: 'Manage' }));

    expect(useStore.getState().workFilter).toBe('routines');
    expect(navigate).toHaveBeenCalledWith({ to: '/work' });
  });

  it('lists the two latest finished tasks and opens the rest on Work', () => {
    show({ finished: [done(1), done(2), done(3)] });
    const section = screen.getByRole('region', { name: 'Finished recently' });

    expect(
      within(section)
        .getAllByRole('listitem')
        .map((r) => r.textContent),
    ).toEqual(['Finished 11 min ago', 'Finished 22 min ago']);
    fireEvent.click(within(section).getByRole('button', { name: 'See all' }));

    expect(useStore.getState().workFilter).toBe('history');
  });
});
